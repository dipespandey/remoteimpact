from allauth.socialaccount.models import SocialApp
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from jobs.security import SIGNUPS_PER_NETWORK_PER_DAY

CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/124.0.0.0 Safari/537.36")
SAFARI = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
          "Version/16.1 Mobile/15E148 Safari/604.1")


@override_settings(SECURE_SSL_REDIRECT=False, ACCOUNT_RATE_LIMITS={})
class SignupGuardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        for provider, provider_id in (("google", ""), ("openid_connect", "linkedin")):
            app = SocialApp.objects.create(provider=provider, provider_id=provider_id, name=provider, client_id="test",
                                           secret="test", settings={"server_url": "https://www.linkedin.com/oauth"} if provider_id else {})
            app.sites.add(Site.objects.get_current())

    def signup(self, email, ip="203.0.113.9", **headers):
        client = self.client_class()
        return client.post(reverse("account_signup"), {"email": email, "password1": "long-Passphrase-42"},
                           REMOTE_ADDR=ip, **headers)

    def exists(self, email):
        return get_user_model().objects.filter(email=email).exists()

    def test_script_posing_as_chrome_creates_no_account_and_sends_no_mail(self):
        response = self.signup("victim@example.com", HTTP_USER_AGENT=CHROME)
        self.assertContains(response, "create this account")
        self.assertFalse(self.exists("victim@example.com"))
        self.assertEqual(mail.outbox, [])

    def test_real_chrome_and_older_safari_can_sign_up(self):
        self.assertEqual(self.signup("a@example.com", HTTP_USER_AGENT=CHROME, HTTP_SEC_FETCH_SITE="same-origin").status_code, 302)
        self.assertEqual(self.signup("b@example.com", HTTP_USER_AGENT=SAFARI).status_code, 302)
        self.assertTrue(self.exists("a@example.com") and self.exists("b@example.com"))

    def test_one_ipv6_block_shares_a_daily_limit_and_others_are_unaffected(self):
        for n in range(SIGNUPS_PER_NETWORK_PER_DAY):
            self.assertEqual(self.signup(f"u{n}@example.com", ip=f"2001:db8:1:{n}::1").status_code, 302)
        self.assertEqual(self.signup("over@example.com", ip="2001:db8:1:ffff::1").status_code, 200)
        self.assertFalse(self.exists("over@example.com"))
        self.assertEqual(self.signup("other@example.com", ip="2001:db8:2::1").status_code, 302)

    def test_a_mistyped_form_does_not_use_up_the_limit(self):
        for _ in range(SIGNUPS_PER_NETWORK_PER_DAY + 1):
            self.signup("not-an-email")
        self.assertEqual(self.signup("ok@example.com").status_code, 302)
