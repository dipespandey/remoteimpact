"""Quality scoring and conservative cleanup for active job inventory."""

from __future__ import annotations

from decimal import Decimal

from jobs.services.compensation_parser import extract_annual_salary
from jobs.services.job_enrichment import infer_category_slug
from jobs.services.raw_data_extractor import RawDataExtractor


def normalize_salary(job) -> list[str]:
    """Normalize suspect stored compensation and return changed field names."""
    changed = []
    minimum, maximum = job.salary_min, job.salary_max
    raw = job.raw_data or {}

    review = raw.get('compensation_source_review')
    if isinstance(review, dict) and review.get('version') == 1 and review.get('action') == 'suppress':
        for field in ('salary_min', 'salary_max', 'salary_currency'):
            if getattr(job, field) not in (None, ''):
                setattr(job, field, '' if field == 'salary_currency' else None)
                changed.append(field)
        return changed

    from jobs.services.listing_evidence import pay_correction
    correction = pay_correction(job)
    if correction:
        for field, value in (("salary_min", None), ("salary_max", None), ("salary_currency", "")):
            if getattr(job, field) != value:
                setattr(job, field, value)
                changed.append(field)
        if changed:
            changed.extend(_mark_salary_rejected(job, correction.reason))
        return changed

    if job.source == "idealist":
        period = str(raw.get("salaryPeriod") or "YEAR").upper()
        if period in {'HOUR','DAY','WEEK'}:
            # Keep original rates in raw_data; annual fields cannot assume hours.
            job.salary_min = job.salary_max = None
            changed.extend(['salary_min','salary_max'])
            changed.extend(_mark_salary_rejected(job, f'idealist salaryPeriod={period}; hours unknown'))
            return list(dict.fromkeys(changed))
        multiplier = {"MONTH": 12}.get(period)
        quality = (raw.get("quality_enrichment") or {}).get("salary", {})
        if multiplier and quality.get("method") != "source_period_normalization_v1":
            from jobs.services.job_facts import annual_salary_matches
            already_annual = annual_salary_matches(
                raw.get("job_facts"), job.title, job.organization.name,
                "\n".join((job.description or "", job.requirements or "")),
                minimum, maximum, job.salary_currency,
            )
            if not already_annual:
                if minimum is not None:
                    job.salary_min = minimum * multiplier
                    changed.append("salary_min")
                if maximum is not None:
                    job.salary_max = maximum * multiplier
                    changed.append("salary_max")
            quality_data = dict(raw.get("quality_enrichment") or {})
            quality_data["salary"] = {
                "method": "source_period_normalization_v1",
                "evidence": f"idealist salaryPeriod={period}",
            }
            raw = dict(raw)
            raw["quality_enrichment"] = quality_data
            job.raw_data = raw
            changed.append("raw_data")

    if job.source == "probablygood" and "₹" in str(raw.get("salary_text") or ""):
        if job.salary_currency != "INR":
            job.salary_currency = "INR"
            changed.append("salary_currency")

    if job.source == "80000hours" and job.salary_max and job.salary_max >= 9_000_000:
        job.salary_max = None
        changed.append("salary_max")
    if job.source == "80000hours" and raw.get("salary"):
        source_salary = RawDataExtractor.extract(job.source, raw)
        low, high = source_salary.get("salary_min"), source_salary.get("salary_max")
        currency = source_salary.get("salary_currency")
        if low is not None and high is not None and low <= high:
            if job.salary_min != low:
                job.salary_min = low
                changed.append("salary_min")
            if job.salary_max != high:
                job.salary_max = high
                changed.append("salary_max")
            if currency and job.salary_currency != currency:
                job.salary_currency = currency
                changed.append("salary_currency")

    minimum, maximum = job.salary_min, job.salary_max
    suspect_low = any(value is not None and 0 <= value < 10_000 for value in (minimum, maximum))
    if suspect_low:
        extracted = extract_annual_salary(" ".join((job.requirements or "", job.description or "")))
        if extracted:
            job.salary_min = Decimal(str(extracted["salary_min"]))
            job.salary_max = Decimal(str(extracted["salary_max"]))
            job.salary_currency = extracted["salary_currency"]
            changed.extend(["salary_min", "salary_max", "salary_currency"])
        else:
            job.salary_min = None
            job.salary_max = None
            changed.extend(["salary_min", "salary_max"])
            changed.extend(_mark_salary_rejected(job, "ambiguous or non-annual compensation"))

    if job.salary_min is not None and job.salary_max is not None and job.salary_min > job.salary_max:
        job.salary_min = None
        job.salary_max = None
        changed.extend(["salary_min", "salary_max"])
        changed.extend(_mark_salary_rejected(job, "salary minimum exceeds maximum"))
    if any(
        value is not None
        and (
            value > 10_000_000
            or (job.salary_currency == "USD" and value >= 1_000_000)
        )
        for value in (job.salary_min, job.salary_max)
    ):
        job.salary_min = None
        job.salary_max = None
        changed.extend(["salary_min", "salary_max"])
        changed.extend(_mark_salary_rejected(job, "compensation exceeds sanity ceiling"))
    return list(dict.fromkeys(changed))


def _mark_salary_rejected(job, evidence: str) -> list[str]:
    raw = dict(job.raw_data or {})
    quality = dict(raw.get("quality_enrichment") or {})
    quality["salary"] = {
        "method": "rejected_non_annual_v1",
        "evidence": evidence,
    }
    raw["quality_enrichment"] = quality
    job.raw_data = raw
    return ["raw_data"]


def score_job(job) -> tuple[int, list[str]]:
    issues = []
    score = 0
    if len((job.description or "").strip()) >= 200:
        score += 25
    else:
        issues.append("thin_description")
    if job.application_url or job.application_email:
        score += 15
    else:
        issues.append("missing_application_destination")
    if job.country:
        score += 10
    else:
        issues.append("missing_country")
    if job.skills:
        score += 15
    else:
        issues.append("missing_skills")
    if job.category_id and job.category.slug != "other":
        score += 10
    else:
        issues.append("generic_category")
    if job.experience_level:
        score += 8
    else:
        issues.append("missing_experience")
    if job.education_level:
        score += 5
    else:
        issues.append("missing_education")
    if job.salary_min is not None or job.salary_max is not None:
        score += 12
    else:
        issues.append("missing_salary")
    # Optional metadata must not compensate for a missing usable description.
    ceiling = 54 if "thin_description" in issues else 100
    return min(score, ceiling), issues


def refresh_job_quality(job) -> bool:
    """Normalize and score a job before it is exposed to public workflows."""
    changed = bool(normalize_salary(job))
    score, issues = score_job(job)
    if job.quality_score != score:
        job.quality_score = score
        changed = True
    if job.quality_issues != issues:
        job.quality_issues = issues
        changed = True
    return changed


def better_category_slug(job) -> str | None:
    if not job.category_id or job.category.slug == "other":
        slug = infer_category_slug(job.title, job.description, job.requirements)
        return slug if slug != "other" else None
    return None


def safe_application_destination(value: str) -> str:
    """Allow only ordinary HTTP(S) links; this does not fetch or verify them."""
    from urllib.parse import urlsplit

    try:
        if not value or any(ord(char) < 32 for char in value):
            return ""
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password:
            return value
    except ValueError:
        pass
    return ""


# Explicit legal residency and work eligibility, not an employer's operating area.
LEGAL_RESIDENCY_CLAUSE = (
    r"\b(?:must|need to)\s+(?:already\s+)?(?:have|hold)\s+"
    r"(?:the\s+)?(?:legal\s+)?right\s+to\s+(?:reside|live)\s+and\s+"
    r"(?:to\s+)?work\s+(?:in|within)\b"
)


def schema_applicant_countries(job) -> list[str]:
    """Return only explicit, unambiguous source eligibility countries.

    Contradictory or region/state-specific constraints are omitted rather than
    translated into a falsely complete Country requirement.
    """
    import re
    from django_countries import countries
    from jobs.services.scout_constraints import REGIONS, places, plain_job_field, state_names

    body = " ".join(plain_job_field(job, field) for field in ("description", "requirements"))
    body = re.sub(r"\bU\.S\.(?:A\.)?", "United States", body, flags=re.I)
    positive = []
    legal_residency = False
    for clause in re.split(r"[.!?;\n]", body):
        if not re.search(
            r"remote\s+(?:within|from|in)|(?:must|need to|only)\s+(?:be\s+)?(?:based|reside|located)|"
            r"(?:candidates|applicants)\s+(?:must\s+)?(?:be\s+)?(?:based|reside|located)|"
            + LEGAL_RESIDENCY_CLAUSE,
            clause, re.I,
        ):
            continue
        if re.search(r"\b(?:not|except|excluding|unable|cannot)\b|n't", clause, re.I):
            return []
        found = places(clause)
        if state_names(clause) or any(term in REGIONS for term in found):
            return []
        codes = set().union(*found.values()) if found else set()
        if codes:
            positive.append(codes)
            legal_residency |= bool(re.search(LEGAL_RESIDENCY_CLAUSE, clause, re.I))
    if not positive or any(codes != positive[0] for codes in positive[1:]):
        return []
    selected = positive[0]
    for field in ("country", "location"):
        metadata = places(plain_job_field(job, field), codes=True)
        if any(term in REGIONS for term in metadata) or state_names(plain_job_field(job, field)):
            return []
        offered = set().union(*metadata.values()) if metadata else set()
        if offered and offered != selected:
            # The imported country is a single primary country, not a complete
            # legal eligibility list. An explicit legal list may include it.
            # A location label, or any country outside the list, still conflicts.
            if not (field == "country" and legal_residency and offered <= selected):
                return []
    # Exclusions elsewhere in the source may narrow the positive scope.
    if re.search(r"\b(?:not eligible|cannot hire|unable to hire|excluding|except)\b", body, re.I):
        return []
    return ["Kosovo" if code == "XK" else str(countries.name(code)) for code in sorted(selected)]


EU_COUNTRY_CODES = "AT BE BG HR CY CZ DK EE FI FR DE GR HU IE IT LV LT LU MT NL PL PT RO SK SI ES SE".split()
LABEL_COUNTRY_CODES = {"US": ["US"], "USA": ["US"], "UK": ["GB"], "EU": EU_COUNTRY_CODES}
RESIDENCY_CLAUSE = (
    r"remote\s+(?:within|from|in)|(?:must|need to|only)\s+(?:be\s+)?(?:based|reside|located)|"
    r"(?:candidates|applicants)\s+(?:must\s+)?(?:be\s+)?(?:based|reside|located)|work\s+authori[sz]ation|"
    r"eligible\s+to\s+work|right\s+to\s+work|"
    + LEGAL_RESIDENCY_CLAUSE
)


def label_applicant_countries(job) -> list[str]:
    """Countries from the visible "Remote (US)" style label, when the listing says nothing else about where
    applicants must live. Any residency wording in the text leaves the decision to the strict source rules."""
    import re
    from django_countries import countries
    from jobs.services.scout_constraints import plain_job_field

    match = re.fullmatch(r"\s*remote\s*\(([^)]+)\)\s*", job.location or "", re.I)
    if not match:
        return []
    body = " ".join(plain_job_field(job, field) for field in ("description", "requirements"))
    if re.search(RESIDENCY_CLAUSE, body, re.I):
        return []
    label = match.group(1).strip()
    codes = LABEL_COUNTRY_CODES.get(label.upper())
    if codes is None:
        code = countries.by_name(label)
        codes = [code] if code else []
    return [str(countries.name(code)) for code in codes]


SOURCE_COUNTRY_BASES = {"source countries", "source locations", "source remote zone", "listing review", "location review"}
JOB_BOARD_HOSTS = ("idealist.org", "climatebase.org", "80000hours.org", "probablygood.org", "jobs.probablygood.org",
                   "reliefweb.int", "linkedin.com", "indeed.com")


def source_applicant_countries(job) -> list[str]:
    """Countries from stored eligibility when the source or a listing review named them, not a lone country field."""
    from django_countries import countries

    eligibility = job.eligibility if isinstance(job.eligibility, dict) else {}
    if eligibility.get("scope") != "restricted" or eligibility.get("basis") not in SOURCE_COUNTRY_BASES:
        return []
    return sorted(str(countries.name(code)) for code in eligibility.get("countries") or [] if countries.name(code))


def source_closing_date(raw):
    """A future application deadline the source gave (80,000 Hours closes_at, Climatebase expiration_date)."""
    from datetime import datetime, timezone as dt_timezone
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime

    value = raw.get("closes_at") or raw.get("expiration_date")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        closes = datetime.fromtimestamp(value, tz=dt_timezone.utc)
    elif isinstance(value, str):
        closes = parse_datetime(value.replace("Z", "+00:00"))
    else:
        return None
    if closes is None or timezone.is_naive(closes) or closes <= timezone.now():
        return None
    return closes


def is_job_board_url(url) -> bool:
    from urllib.parse import urlsplit
    host = (urlsplit(url).hostname or "").lower().removeprefix("www.")
    return any(host == board or host.endswith("." + board) for board in JOB_BOARD_HOSTS)


def _schema_description(job) -> str:
    """Listing text with its paragraph and list breaks kept (strip_tags alone runs sentences together)."""
    import re
    from django.utils.html import strip_tags

    text = job.description or ""
    text = re.sub(r"(?i)<\s*(?:br\s*/?|/p|/li|/h[1-6]|/div|/ul|/ol)\s*>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
    text = strip_tags(text).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    return text



def _omit_unknown_schema_values(value):
    """Omit absent values recursively without deleting meaningful False/zero."""
    if isinstance(value, str):
        clean = value.strip()
        return None if clean.casefold() in {"", "unknown", "n/a", "not specified", "not provided", "null", "none"} else clean
    if isinstance(value, dict):
        result = {key: cleaned for key, item in value.items()
                  if (cleaned := _omit_unknown_schema_values(item)) is not None}
        return result if result and set(result) != {"@type"} else None
    if isinstance(value, list):
        result = [cleaned for item in value if (cleaned := _omit_unknown_schema_values(item)) is not None]
        return result or None
    return value


def _schema_employment_type(job, raw):
    """Database defaults alone are not evidence of an employment arrangement."""
    import re
    mappings = {"full-time": ("FULL_TIME", r"full[\s_-]*time"),
                "part-time": ("PART_TIME", r"part[\s_-]*time"),
                "contract": ("CONTRACTOR", r"contract(?:or)?"),
                "freelance": ("CONTRACTOR", r"freelanc(?:e|er)"),
                "internship": ("INTERN", r"intern(?:ship)?")}
    selected = mappings.get(job.job_type)
    if not selected:
        return None
    if job.source == job.Source.MANUAL:
        return selected[0]
    source_values = [raw.get(key) for key in ("employmentType", "employment_type", "jobType", "job_types", "job_type", "role_tags")]
    api = raw.get("api_response")
    if isinstance(api, dict):
        source_values.extend(api.get(key) for key in ("employmentType", "employment_type", "commitment", "type"))
    evidence = " ".join(str(value) for value in source_values if value)
    evidence += " " + " ".join((job.description or "", job.requirements or ""))
    return selected[0] if re.search(r"\b" + selected[1] + r"\b", evidence, re.I) else None


def _schema_physical_location(raw):
    """Only a source's structured worksite address, never a generic label as a city."""
    from django_countries import countries
    location = raw.get("jobLocation")
    if not isinstance(location, dict):
        return None
    address = location.get("address")
    if not isinstance(address, dict):
        return None
    country = address.get("addressCountry")
    if isinstance(country, dict):
        country = country.get("name")
    if not isinstance(country, str):
        return None
    code = country.upper() if country.upper() in dict(countries) else countries.by_name(country)
    if not code:
        return None
    clean_address = {"@type": "PostalAddress", "addressCountry": code}
    clean_address.update({key: address[key] for key in ("streetAddress", "addressLocality", "addressRegion", "postalCode")
                          if isinstance(address.get(key), str) and address[key].strip()})
    return {"@type": "Place", "address": clean_address}


def supported_base_salary(job):
    """The shared annual-pay evidence gate, without unrelated job schema work."""
    import re

    raw = job.raw_data if isinstance(job.raw_data, dict) else {}
    from jobs.services.listing_evidence import pay_correction
    review = raw.get("compensation_source_review")
    if pay_correction(job) or (isinstance(review, dict) and review.get("action") == "suppress"):
        return None
    salary_meta = (raw.get("quality_enrichment") or {}).get("salary") or {}
    from jobs.services.job_facts import annual_salary_matches
    fact_annual = annual_salary_matches(
        raw.get("job_facts"), job.title, job.organization.name,
        "\n".join((job.description or "", job.requirements or "")),
        job.salary_min, job.salary_max, job.salary_currency,
    )
    annual_evidence = (
        fact_annual or job.source == job.Source.MANUAL
        or str(raw.get("salaryPeriod") or "").upper() == "YEAR"
        or salary_meta.get("method") == "source_period_normalization_v1"
    )
    if not annual_evidence:
        return None
    # Legacy enrichment can retain an annualized estimate for hourly work.
    # The explicit source unit takes precedence over that cached metadata.
    source_period = str(raw.get("salaryPeriod") or raw.get("salary_period") or "").lower()
    if source_period in {"hour", "hourly", "hr", "day", "daily", "week", "weekly", "month", "monthly"}:
        return None
    # A quoted fixed-term total must not be advertised as yearly base salary.
    from jobs.services.term_compensation import quoted_term_compensation
    from django.utils.html import strip_tags
    if quoted_term_compensation(strip_tags(job.description or "")):
        return None
    salary_values = [value for value in (job.salary_min, job.salary_max) if value is not None]
    currency = str(job.salary_currency or "")
    currency_evidence = fact_annual or job.source == job.Source.MANUAL or any(
        str(raw.get(field) or "").upper() == currency for field in ("salaryCurrency", "salary_currency", "currency")
    ) or bool(currency and re.search(r"\b" + re.escape(currency) + r"\b", " ".join((job.description or "", job.requirements or ""))))
    if currency_evidence and annual_evidence and salary_values and all(0 < value <= 10_000_000 for value in salary_values) and re.fullmatch(r"[A-Z]{3}", currency) and not str(salary_meta.get("method", "")).startswith("rejected"):
        if job.salary_min is None or job.salary_max is None or job.salary_min <= job.salary_max:
            value = {"@type": "QuantitativeValue", "unitText": "YEAR"}
            if job.salary_min is not None:
                value["minValue"] = float(job.salary_min)
            if job.salary_max is not None:
                value["maxValue"] = float(job.salary_max)
            return {"@type": "MonetaryAmount", "currency": currency, "value": value}
    return None


def job_posting_schema_json(job, site_url: str) -> str:
    """Serialize source facts without invented expiry, employer identity or geography."""
    import json
    import re

    raw = job.raw_data if isinstance(job.raw_data, dict) else {}
    data = {
        "@context": "https://schema.org", "@type": "JobPosting",
        "title": job.title, "description": _schema_description(job),
        "identifier": {"@type": "PropertyValue", "name": job.organization.name, "value": str(job.pk)} if job.pk is not None else None,
        "url": site_url.rstrip("/") + job.get_absolute_url(),
        "datePosted": job.posted_at.isoformat() if job.posted_at and raw.get("posted_at_basis") != "first_seen" else None,
        "hiringOrganization": {"@type": "Organization", "name": job.organization.name},
        "employmentType": _schema_employment_type(job, raw),
        "directApply": True if job.source == job.Source.MANUAL else None,
    }
    if closes := job.expires_at or source_closing_date(raw):
        data["validThrough"] = closes.isoformat()
    website = safe_application_destination(job.organization.website)
    if website and not is_job_board_url(website):
        data["hiringOrganization"]["sameAs"] = website
    logo = job.organization.logo_src
    if logo:
        logo_url = site_url.rstrip("/") + logo if logo.startswith("/") else logo
        data["hiringOrganization"]["logo"] = safe_application_destination(logo_url)
    # Eligibility must be grounded in positive residency/remote-work source
    # evidence. A normalized country field alone can be a lossy import label.
    remote = bool(re.search(r"\bremote\b", job.location or "", re.I)) and not re.search(r"\bhybrid\b", job.location or "", re.I)
    from jobs.services.listing_evidence import field_location
    if remote and not field_location(job):
        data["jobLocationType"] = "TELECOMMUTE"
        eligible_countries = schema_applicant_countries(job) or label_applicant_countries(job) or source_applicant_countries(job)
        if eligible_countries:
            requirements = [{"@type": "Country", "name": name} for name in eligible_countries]
            data["applicantLocationRequirements"] = requirements[0] if len(requirements) == 1 else requirements
    elif location := _schema_physical_location(raw):
        data["jobLocation"] = location
    if base_salary := supported_base_salary(job):
        data["baseSalary"] = base_salary
    # JSON serialization is necessary: escapejs emits JavaScript escapes (\\u0027
    # is valid, \\x is not JSON), and source text may contain a script terminator.
    return json.dumps(_omit_unknown_schema_values(data), ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def google_job_posting_json(job, site_url: str) -> str:
    """Keep factual JobPosting markup even when optional source facts are unknown.

    Missing remote eligibility may still prevent Google's job enhancement. Do
    not hide the entire posting or invent a country to satisfy that validator.
    Availability is checked by the page view before calling this serializer.
    """
    return job_posting_schema_json(job, site_url)
