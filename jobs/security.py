"""Validated transport identity and mandatory staff second-factor checks."""
import hashlib
import ipaddress
import logging
import re
import time
from urllib.parse import urlencode

from django.conf import settings
from django.core.cache import cache
from django.shortcuts import redirect
from django.urls import reverse


def client_ip(request):
    return getattr(request, "client_ip", request.META.get("REMOTE_ADDR", "0.0.0.0"))


logger = logging.getLogger(__name__)
SIGNUPS_PER_NETWORK_PER_DAY = 10
CHROME_VERSION = re.compile(r"Chrome/(\d+)")


def looks_like_form_bot(request):
    """True when a POST claims to be Chrome but lacks the Sec-Fetch-Site header Chrome 76+ always sends."""
    version = CHROME_VERSION.search(request.META.get("HTTP_USER_AGENT", ""))
    if version and int(version[1]) >= 80 and not request.META.get("HTTP_SEC_FETCH_SITE"):
        logger.warning("Refused a scripted signup")
        return True
    return False


def client_network(request):
    """The visitor's IPv4 address, or their IPv6 /48: one server can use any address in its block."""
    try:
        address = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return "unknown"
    if address.version == 6:
        return str(ipaddress.ip_network((address, 48), strict=False))
    return str(address)


def signup_quota_exceeded(request):
    key = "signup-network:" + hashlib.sha256(client_network(request).encode()).hexdigest()
    try:
        cache.add(key, 0, 86400)
        return cache.incr(key) > SIGNUPS_PER_NETWORK_PER_DAY
    except Exception:  # noqa: BLE001 - a cache outage must not close signup
        logger.warning("Signup quota unavailable")
        return False


class TrustedProxyMiddleware:
    """Only the loopback proxy may supply our overwritten origin identity header."""
    def __init__(self, get_response):
        self.get_response = get_response
        self.networks = [ipaddress.ip_network(n) for n in settings.TRUSTED_PROXY_CIDRS]

    def __call__(self, request):
        peer = request.META.get("REMOTE_ADDR", "")
        chosen = peer
        try:
            trusted = any(ipaddress.ip_address(peer) in n for n in self.networks)
            supplied = request.META.get("HTTP_X_REMOTEIMPACT_CLIENT_IP", "")
            if trusted and supplied:
                chosen = str(ipaddress.ip_address(supplied))
        except ValueError:
            pass
        request.client_ip = chosen or "0.0.0.0"
        request.META["REMOTE_ADDR"] = request.client_ip
        # Legacy consumers must not see a forged Cloudflare or forwarding header.
        request.META.pop("HTTP_CF_CONNECTING_IP", None)
        request.META.pop("HTTP_X_FORWARDED_FOR", None)
        request.META.pop("HTTP_X_REMOTEIMPACT_CLIENT_IP", None)
        return self.get_response(request)


class StaffMFAMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if (settings.ADMIN_REQUIRE_MFA and request.path.startswith("/admin/")
                and user and user.is_authenticated and user.is_staff):
            from allauth.account.authentication import get_authentication_records
            from allauth.account.models import EmailAddress
            from allauth.mfa.models import Authenticator
            auths = Authenticator.objects.filter(user=user)
            if not auths.filter(type=Authenticator.Type.TOTP).exists():
                target = "account_email" if EmailAddress.objects.filter(user=user, verified=False).exists() else "mfa_activate_totp"
                return redirect(reverse(target))
            recent_ids = [r.get("id") for r in get_authentication_records(request)
                          if r.get("method") == "mfa" and isinstance(r.get("at"), (int, float))
                          and time.time() - settings.ADMIN_MFA_MAX_AGE <= r["at"] <= time.time() + 30]
            if not auths.filter(pk__in=recent_ids).exists():
                return redirect(reverse("mfa_reauthenticate") + "?" + urlencode({"next": request.get_full_path()}))
        return self.get_response(request)
