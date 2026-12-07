"""Conservative corrections when the listing text contradicts indexed fields."""

import re
from dataclasses import dataclass
from decimal import Decimal

from django.utils.html import strip_tags


def clean_text(value):
    from html import unescape
    return " ".join(unescape(strip_tags(str(value or ""))).split())


def listing_body(job):
    description = clean_text(getattr(job, "description", ""))
    requirements = clean_text(getattr(job, "requirements", ""))
    return description if requirements in description else f"{description} {requirements}"


def field_location(job):
    """A required local base AND routine field work, not occasional travel."""
    body = listing_body(job)
    local = re.search(
        r"\b(?:based|located|live|reside)\s+in\s+([^.;:\n]{2,75}?)"
        r"\s+or\s+(?:be\s+)?(?:willing|prepared)\s+to\s+relocate\b",
        body, re.I,
    )
    travel = re.search(
        r"\b(?:travel\s+regularly|regular\s+travel|frequent\s+travel|on[- ]the[- ]ground presence)\b",
        body, re.I,
    )
    if local and travel:
        return f"Field-based ({local[1].strip()}; regular travel)"
    return ""


EOI_TITLE = r"^\s*expression\s+of\s+interest\s*[:—–-]"
EOI_BODY = (
    r"\b(?:building|maintaining)\s+(?:our|a)\s+"
    r"(?:talent\s+)?(?:pipeline|pool)\s+(?:of\s+candidates\s+)?"
    r"for\s+(?:potential|future)\s+(?:full[- ]time\s+|part[- ]time\s+)?(?:roles|openings)\b"
    r"|\b(?:no|not\s+currently\s+any)\s+(?:current|active|open)\s+vacanc(?:y|ies)\b"
)


def is_prospect_pool(title, body=""):
    return bool(re.search(EOI_TITLE, title or "", re.I) or re.search(EOI_BODY, body or "", re.I))


RFP = r"\b(?:rfp\s*/\s*contract opportunity|request for proposals?|rfp)\b"
PROJECT_BUDGET = r"\b(?:total (?:proposed|project) cost|(?:total |maximum )?project budget|all[- ]inclusive budget)\b"
COMMISSION_ONLY = r"\b(?:100\s*%\s*success[- ]based|success[- ]only (?:fee|compensation)|commission[- ]only)\b"
TOTAL_PAY = r"\btotal compensation(?:\s*\([A-Z]{2,15}\))?\s*(?:of|:)"
RFP_TITLE = r"(?:^\s*(?:rfp|request for proposals?)\b|\brfp\s*/\s*contract opportunity\b|[-–—(]\s*(?:rfp|request for proposals?)\b)"
FOREIGN_CURRENCY = r"\b(?:CHF|CAD|AUD|NZD|SGD|HKD|MXN|INR|ZAR|NOK|SEK|DKK)\b"
MONEY = r"[0-9]+(?:[,\u2019'][0-9]{3})*(?:\.[0-9]+)?\s*[kK]?"
RANGE = rf"(?P<low>{MONEY})\s*(?:to|[-–—])\s*(?:[A-Z]{{3}}\s*|\$\s*)?(?P<high>{MONEY})"


def _amount(value):
    token = value.strip().replace(",", "").replace("’", "").replace("'", "")
    return Decimal(token[:-1]) * 1000 if token.lower().endswith("k") else Decimal(token)


def _range(match, symbol):
    low, high = _amount(match["low"]), _amount(match["high"])
    if not 0 < low <= high:
        return ""
    return f"{symbol}{low:,.0f}–{symbol}{high:,.0f}"


@dataclass(frozen=True)
class PayCorrection:
    label: str
    reason: str


def pay_correction(job):
    """Return an alternative display; this amount is not comparable annual base pay."""
    title = getattr(job, "title", "")
    text = listing_body(job)
    if re.search(RFP_TITLE, title, re.I) or re.search(PROJECT_BUDGET, text, re.I) and re.search(RFP, text, re.I):
        budget = re.search(PROJECT_BUDGET + rf"[^.;]{{0,45}}?\$\s*(?P<cap>{MONEY})", text, re.I)
        label = f"Project budget up to ${_amount(budget['cap']):,.0f}" if budget else "Project budget: see RFP"
        return PayCorrection(label, "project_budget")
    if re.search(COMMISSION_ONLY, text, re.I):
        fee = re.search(r"\b(\d+(?:\.\d+)?)\s*%\s+(?:fee\s+)?(?:on|of)\s+closed loan principal\b", text, re.I)
        label = f"{fee[1]}% success fee on closed loan principal" if fee else "Success-based compensation"
        return PayCorrection(label, "success_fee")
    hourly = re.search(rf"\b(?:rate|pay|compensation)\b[^.;]{{0,45}}?\$\s*{RANGE}\s*(?:per\s+hour|/hr)\b", text, re.I)
    if hourly and (re.search(r"\bcontract(?:or)?\b", title, re.I) or getattr(job, "job_type", "") in {"contract", "freelance"}):
        pay = _range(hourly, "$")
        if pay:
            return PayCorrection(pay + " per hour (contract)", "hourly_contract")
    # Require the salary's actual numerical range to match the non-USD quote.
    # This prevents a foreign-currency reference elsewhere from overriding pay.
    for money in re.finditer(rf"(?P<currency>{FOREIGN_CURRENCY})\s*{RANGE}", text, re.I):
        stored_low, stored_high = getattr(job, "salary_min", None), getattr(job, "salary_max", None)
        low, high = _amount(money["low"]), _amount(money["high"])
        if ((stored_low, stored_high) == (low, high) and getattr(job, "salary_currency", "") == "USD"
                or re.search(r"\b(?:gross salary per year|salary for|annual salary|salary at)\b", text, re.I)
                and re.search(r"\b(?:at 100\s*%|cost of living|employer of record)\b", text, re.I)):
            pay = _range(money, money["currency"].upper() + " ")
            if pay:
                qualifier = " at full-time hours; local terms may differ" if re.search(r"\bat 100\s*%", text, re.I) else ""
                return PayCorrection(pay + qualifier, "source_currency")
    total = re.search(TOTAL_PAY + rf"\s*\$\s*{RANGE}", text, re.I)
    base = re.search(rf"\bbase salary\s*:\s*\$\s*{RANGE}", text, re.I)
    if total and base and _range(total, "$") and _range(base, "$"):
        qualifier = "US " if re.search(r"\(US\)", total[0], re.I) else ""
        return PayCorrection(
            f"{qualifier}base {_range(base, '$')}; total {_range(total, '$')}",
            "total_compensation",
        )
    for revenue in re.finditer(rf"\$\s*(?P<amount>{MONEY})\s+in\s+annual revenue\b", text, re.I):
        amount = _amount(revenue["amount"])
        if (getattr(job, "salary_min", None), getattr(job, "salary_max", None)) in (
            (amount, amount), (amount, None), (None, amount),
        ) and not re.search(rf"\b(?:base|annual) salary\s*:\s*\$\s*{MONEY}", text, re.I):
            return PayCorrection("", "company_revenue")
    return None


def annual_non_base_filter():
    """Conservative SQL guard for legacy rows pending the normal quality pass."""
    from django.db.models import Q
    # Portable regex: no Python-specific groups or word boundaries.
    return (
        Q(title__iregex=r"(^ *(rfp|request for proposals?)([^a-z]|$)|rfp */ *contract opportunity|[-–—(] *(rfp|request for proposals?)([^a-z]|$))")
        | (Q(raw_data__compensation_source_review__action__isnull=False)
           & Q(raw_data__compensation_source_review__action="suppress"))
        | (Q(raw_data__quality_enrichment__salary__method__isnull=False)
           & Q(raw_data__quality_enrichment__salary__method="rejected_non_annual_v1"))
        | Q(description__iregex=r"(100 *% *success[- ]based|commission[- ]only)")
        | (Q(description__icontains="total compensation") & Q(description__icontains="base salary:"))
        | ((Q(job_type__in=["contract", "freelance"]) | Q(title__icontains="contractor"))
           & Q(description__iregex=r"(rate|pay|compensation)[^.;]{0,85} per hour"))
    )


def reviewed_pay_label(job, review):
    """Show a dated source note only on the application destination reviewed."""
    from datetime import date
    from django.utils import timezone

    label = review.get("public_label")
    destination = review.get("application_url")
    if (not isinstance(label, str) or not label.strip() or not destination
            or destination != getattr(job, "application_url", None)):
        return ""
    try:
        expires = date.fromisoformat(review.get("display_until", ""))
    except (TypeError, ValueError):
        return ""
    return clean_text(label)[:180] if expires >= timezone.localdate() else ""
