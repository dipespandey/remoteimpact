"""Where applicants may live: one structured answer per job, used by every location filter.

Sources describe remote eligibility in different shapes (Probably Good's location
list, Idealist's remote zone, Climatebase's country list, ATS location text,
"Remote (US)" labels, residency sentences in the description). resolve() reads
them in order of reliability and returns an Eligibility; Job.save() stores it as
Job.eligibility plus the search tokens the filters query.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from django.db.models import Q

from jobs.services.scout_constraints import ALIASES, REGIONS, places

WORLDWIDE, RESTRICTED, UNKNOWN = "worldwide", "restricted", "unknown"
WORLD_WORDS = {"worldwide", "anywhere", "global", "globally", "international", "remote, global", "remote global"}
WORLD_TOKEN = "WORLD"
REGION_NAMES = {key: key.title().replace("Eu", "EU").replace("Eea", "EEA").replace("Emea", "EMEA")
                .replace("Apac", "APAC").replace("Latam", "LATAM") for key in REGIONS}
# Region spellings used by sources and by the job list's region shortcuts.
REGION_ALIASES = {"middle east": {"AE", "SA", "IL", "QA", "BH", "OM", "KW", "JO", "LB", "EG", "IQ", "IR", "SY", "YE", "PS", "TR"},
                  "sub-saharan africa": REGIONS["africa"] - {"DZ", "EG", "LY", "MA", "TN"},
                  "european union": REGIONS["eu"], "asia pacific": REGIONS["apac"], "americas": REGIONS["latin america"] | {"US", "CA"}}


@dataclass(frozen=True)
class Eligibility:
    scope: str
    countries: frozenset = frozenset()
    basis: str = ""
    workplace_label: str = ""

    def as_json(self):
        return {"scope": self.scope, "countries": sorted(self.countries), "basis": self.basis}

    def tokens(self):
        """' US R-NORTH-AMERICA ' style tokens: one per country and per region it touches."""
        if self.scope == WORLDWIDE:
            return f" {WORLD_TOKEN} "
        if self.scope != RESTRICTED:
            return ""
        regions = {f"R-{key.upper().replace(' ', '-')}" for key, members in {**REGIONS, **REGION_ALIASES}.items()
                   if members & self.countries}
        return " " + " ".join(sorted(self.countries) + sorted(regions)) + " "


def place(text):
    """'Remote (US)' -> restricted to US, 'Remote, Global' -> worldwide, 'Remote' -> None (says nothing)."""
    text = str(text or "").strip()
    lowered = re.sub(r"\s+", " ", text.lower())
    rest = re.sub(r"^remote\b\s*[,(:\-–]?\s*", "", lowered).strip(" ()")
    if not rest or rest in {"remote", "flexible", "various", "multiple locations", "tbd", "n/a"}:
        return None
    if rest in WORLD_WORDS or re.fullmatch(r"(remote\s*)?\(?(worldwide|anywhere|global)\)?", rest):
        return Eligibility(WORLDWIDE)
    codes = set()
    for name, members in places(rest, codes=True).items():
        codes |= members
    for name, members in REGION_ALIASES.items():
        if re.search(rf"\b{re.escape(name)}\b", rest):
            codes |= members
    tail = re.search(r",\s*([a-z]{2})\s*$", rest)  # "Zürich, ZH, CH" / "Hackensack, NJ, US"
    if tail and not codes:
        from django_countries import countries
        code = ALIASES.get(tail.group(1), tail.group(1).upper())
        if code in countries:
            codes.add(code)
    return Eligibility(RESTRICTED, frozenset(codes)) if codes else None


REVIEW_REGIONS = {**{key: key for key in REGIONS}, **{key: key for key in REGION_ALIASES}}


def listing_text(job):
    """The plain listing text a review quotes from, whitespace collapsed."""
    from django.utils.html import strip_tags
    from html import unescape
    text = " ".join(unescape(strip_tags(part or "")) for part in (job.description, job.requirements))
    return " ".join(text.split())


def text_hash(job):
    import hashlib
    return hashlib.sha256(listing_text(job).encode()).hexdigest()


def make_review(job, scope, countries=(), regions=(), evidence="", onsite=False, method="manual"):
    """A stored reading of the listing: where applicants may live, with the sentence that says so."""
    from django.utils import timezone
    codes = set(countries)
    for region in regions:
        codes |= {**REGIONS, **REGION_ALIASES}[region]
    return {"version": 1, "scope": scope, "countries": sorted(codes), "evidence": evidence, "onsite": bool(onsite),
            "method": method, "text_hash": text_hash(job), "reviewed_at": timezone.now().isoformat()}


def _from_review(job, raw):
    """A reviewer's reading, trusted only while the listing text is unchanged and the quote is still in it."""
    review = raw.get("eligibility_review")
    if not isinstance(review, dict) or review.get("version") != 1 or review.get("text_hash") != text_hash(job):
        return None
    evidence = " ".join(str(review.get("evidence") or "").split())
    if review.get("scope") == WORLDWIDE and evidence and evidence in listing_text(job):
        return Eligibility(WORLDWIDE, basis="listing review")
    if review.get("scope") == RESTRICTED and review.get("countries") and evidence and evidence in listing_text(job):
        return Eligibility(RESTRICTED, frozenset(review["countries"]), "listing review")
    return None


def _from_source(job):
    raw = job.raw_data if isinstance(job.raw_data, dict) else {}
    if job.source == "probablygood" and raw.get("locations"):
        found = [place(entry.get("country") or entry.get("name")) for entry in raw["locations"] if isinstance(entry, dict)]
        found = [e for e in found if e]
        if any(e.scope == WORLDWIDE for e in found):
            return Eligibility(WORLDWIDE, basis="source locations")
        if found:
            return Eligibility(RESTRICTED, frozenset().union(*(e.countries for e in found)), "source locations")
    if job.source == "idealist" and raw.get("remoteZone"):
        if raw["remoteZone"] == "WORLD":
            return Eligibility(WORLDWIDE, basis="source remote zone")
        found = place(raw.get("remoteCountry"))
        if found:
            return Eligibility(RESTRICTED, found.countries, "source remote zone")
    if job.source == "climatebase" and raw.get("countries"):
        found = [place(name) for name in raw["countries"] if isinstance(name, str)]
        codes = frozenset().union(*(e.countries for e in found if e))
        if codes:
            return Eligibility(RESTRICTED, codes, "source countries")
    return None


def resolve(job):
    """The best-supported eligibility for a job (unknown when nothing says)."""
    from jobs.services.job_quality import schema_applicant_countries

    raw = job.raw_data if isinstance(job.raw_data, dict) else {}
    from jobs.services.listing_evidence import field_location
    if label := field_location(job):
        return Eligibility(UNKNOWN, basis="required field work", workplace_label=label)
    if raw.get("location_source_review"):  # checked against the employer's own page; it wins
        found = place(job.location) or place(job.country)
        if found:
            return Eligibility(found.scope, found.countries, "location review")
    found = _from_review(job, raw)
    if found:
        return found
    stated = schema_applicant_countries(job)  # an explicit residency sentence in the listing
    if stated:
        found = place(", ".join(stated)) or place(stated[0])
        if found:
            return Eligibility(RESTRICTED, found.countries, "listing text")
    found = _from_source(job)
    if found:
        return found
    found = place(job.location)
    if found:
        return Eligibility(found.scope, found.countries, "location label")
    country = (job.country or "").strip()
    if country.lower() in WORLD_WORDS:
        # Set only when the source said so: infer_country keeps "Worldwide" for an explicit
        # "worldwide/global/anywhere", and 80,000 Hours and Idealist map their own global tags.
        return Eligibility(WORLDWIDE, basis="country field")
    found = place(country)
    if found:
        return Eligibility(found.scope, found.countries, "country field")
    return Eligibility(UNKNOWN)


# Short names the site already uses in labels such as "Remote (US)".
SHORT_NAMES = {"US": "US", "GB": "UK", "AE": "UAE", "KR": "South Korea", "CZ": "Czechia"}
LABEL_REGIONS = (("eu", "EU"), ("europe", "Europe"), ("north america", "North America"), ("latin america", "Latin America"),
                 ("south america", "South America"), ("africa", "Africa"), ("sub-saharan africa", "Sub-Saharan Africa"),
                 ("middle east", "Middle East"), ("asia", "Asia"), ("apac", "Asia Pacific"), ("emea", "EMEA"))
# Bases where the source itself says where applicants may be, so a rewritten label can only make it truer.
# A stored country alone is not that: it can be an office or primary country, and the label feeds the
# structured data's applicantLocationRequirements.
RELABEL_BASES = {"listing review", "listing text", "source locations", "source remote zone", "source countries"}


def country_label(code):
    from django_countries import countries
    return SHORT_NAMES.get(code) or str(countries.name(code)) or code


def area_label(codes):
    """'US', 'UK, Canada', 'EU', 'Europe, US' or 'Africa + 5 countries' for a set of country codes."""
    rest = set(codes)
    regions = {**REGIONS, **REGION_ALIASES}
    names = []
    for key, label in sorted(LABEL_REGIONS, key=lambda item: -len(regions[item[0]])):
        if len(regions[key]) > 3 and regions[key] <= rest:
            names.append(label)
            rest -= regions[key]
    if len(rest) <= 3:
        return ", ".join(names + sorted(country_label(code) for code in rest))
    if not names:
        # Mostly one region: name it rather than count.
        for key, label in sorted(LABEL_REGIONS, key=lambda item: len(regions[item[0]])):
            if rest <= regions[key] and len(rest) * 2 >= len(regions[key]):
                return label
    return ", ".join(names) + f" + {len(rest)} countries" if names else f"{len(rest)} countries"


def display_location(eligibility, current):
    """The card label for a job: what its eligibility says, in the site's "Remote (US)" style.

    Labels the source itself gave (or a reviewed correction) are kept; unknown stays as it was.
    """
    if eligibility.workplace_label:
        return eligibility.workplace_label
    if eligibility.basis not in RELABEL_BASES:
        return current
    said = place(current)
    if said and said.scope == eligibility.scope and said.countries == eligibility.countries:
        return current  # already true, and may carry a city the area label would lose
    remote = not current or current.strip().lower().startswith("remote")
    if eligibility.scope == WORLDWIDE:
        return "Remote (Worldwide)"
    if eligibility.scope != RESTRICTED or not eligibility.countries:
        return current
    area = area_label(eligibility.countries)
    return f"Remote ({area})" if remote else area


def selection_tokens(value):
    """A filter value ('Germany', 'USA', 'Europe', 'Global') as the tokens that satisfy it."""
    lowered = str(value or "").strip().lower()
    if not lowered:
        return set()
    if lowered in WORLD_WORDS or lowered.startswith("global"):
        return {WORLD_TOKEN}
    region = {**REGIONS, **REGION_ALIASES}
    if lowered in region:
        return {f"R-{lowered.upper().replace(' ', '-')}", WORLD_TOKEN}
    found = place(value)
    if found and found.countries:
        return set(found.countries) | {WORLD_TOKEN}
    return set()


def specific_to(values):
    """Jobs restricted to (a region covering) these places rather than open worldwide; None when none apply."""
    tokens = set().union(*(selection_tokens(v) for v in values)) - {WORLD_TOKEN} if values else set()
    q = Q()
    for token in sorted(tokens):
        q |= Q(eligibility_tokens__contains=f" {token} ")
    return q if tokens else None


def available_from(values):
    """Jobs an applicant living in any of these places may apply to (None when no value is recognised)."""
    tokens = set().union(*(selection_tokens(v) for v in values)) if values else set()
    if not tokens:
        return None
    q = Q()
    for token in sorted(tokens):
        q |= Q(eligibility_tokens__contains=f" {token} ")
    return q


def refresh(jobs, batch_size=500):
    """Recompute stored eligibility for rows changed without Job.save() (bulk updates). Returns rows changed."""
    from jobs.models import Job

    changed = []
    total = 0
    fields = ["eligibility", "eligibility_tokens", "location"]
    for job in jobs.only("pk", "location", "country", "description", "requirements", "raw_data", "source",
                         "eligibility", "eligibility_tokens").iterator(chunk_size=batch_size):
        found = resolve(job)
        label = display_location(found, job.location)
        if (job.eligibility, job.eligibility_tokens, job.location) != (found.as_json(), found.tokens(), label):
            job.eligibility, job.eligibility_tokens, job.location = found.as_json(), found.tokens(), label
            changed.append(job)
        if len(changed) >= batch_size:
            Job.objects.bulk_update(changed, fields)
            total += len(changed)
            changed = []
    if changed:
        Job.objects.bulk_update(changed, fields)
        total += len(changed)
    return total
