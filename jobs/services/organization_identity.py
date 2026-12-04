"""One organization per employer, however each source spells its name.

Sources write "FAR AI", "Far.Ai" and "FAR.AI", or "Clinton Health Access Initiative
(CHAI)", or squash names into "Givedirectly". name_key reduces a name to what
identifies the employer; imports reuse an organization with the same key, and
merge() folds existing duplicates into one row while keeping their old URLs alive.
"""
import re
import unicodedata

from django.db import IntegrityError, transaction

# Shorter keys ("path", "nest", "wr") are too often different employers.
MIN_KEY_LENGTH = 5
# Keys shared by different employers that we have checked by hand.
DISTINCT_EMPLOYERS = {"alight"}

_LEGAL_WORDS = re.compile(r"\b(the|inc|incorporated|llc|ltd|limited|pbc|gmbh|corp|corporation|plc)\b")
_MOJIBAKE = re.compile(r"[ÃÂâÅ]")


def name_key(name):
    """'The Good Food Institute (GFI)' -> 'goodfoodinstitute'."""
    text = _repair(name or "").replace("%20", " ")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    text = re.sub(r"\([^)]*\)", " ", text).replace("&", " and ")
    return re.sub(r"[^a-z0-9]", "", _LEGAL_WORDS.sub(" ", text))


def matchable(key):
    return len(key) >= MIN_KEY_LENGTH and key not in DISTINCT_EMPLOYERS


def existing(name):
    """The organization an import should reuse for this name, or None."""
    from jobs.models import Organization

    exact = Organization.objects.filter(name=name).order_by("id").first()
    if exact or not matchable(key := name_key(name)):
        return exact
    return Organization.objects.filter(name_key=key).order_by("id").first()


def _repair(name):
    """Undo UTF-8 read as Latin-1 ('CharitÃ©' -> 'Charité') when that is what happened."""
    if not _MOJIBAKE.search(name):
        return name
    try:
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def display_name(names, preferred):
    """The cleanest spelling: no encoding damage or %20, words spaced, not all one case."""
    names = [name.strip() for name in names]
    preferred = preferred.strip()
    most_capitals = max(sum(c.isupper() for c in n) for n in names)

    def flaws(name):
        letters = [c for c in name if c.isalpha()]
        squashed = " " not in name and len(name) > 8 and any(" " in other for other in names)
        shouting = len(letters) > 7 and name.isupper()
        # One word written with fewer capitals than another spelling: "Givedirectly" vs "GiveDirectly".
        flattened = " " not in name and sum(c.isupper() for c in name) < most_capitals
        return (bool(_MOJIBAKE.search(name)) + ("%20" in name) + squashed + shouting + name.islower(),
                flattened, name != preferred)
    return _repair(min(names, key=flaws))


def choose_keeper(organizations):
    """Keep the row people rely on: members, claims or a plan first, then the most open roles."""
    from jobs.services.job_service import JobService

    live = set(JobService.get_available_jobs().filter(organization__in=organizations)
               .values_list("organization_id", flat=True))

    def weight(org):
        owned = org.members.exists() or org.claims.exists() or hasattr(org, "subscription")
        return (owned, org.pk in live, org.jobs.count(), -org.pk)
    return max(organizations, key=weight)


@transaction.atomic
def merge(keeper, duplicates):
    """Move everything that points at each duplicate onto keeper, then delete the duplicate."""
    from jobs.models import Organization, OrganizationRedirect

    names = [keeper.name, *(dup.name for dup in duplicates)]
    for dup in duplicates:
        for relation in Organization._meta.related_objects:
            _move(relation, dup, keeper)
        keeper.members.add(*dup.members.all())
        for field in ("website", "homepage_url", "careers_url", "description", "logo", "logo_version",
                      "homepage_source", "impact_statement", "organization_type", "team_size", "founded_year"):
            if not getattr(keeper, field) and getattr(dup, field):
                setattr(keeper, field, getattr(dup, field))
        for flag in ("is_80k_recommended", "is_givewell_top_charity", "is_bcorp_certified"):
            setattr(keeper, flag, getattr(keeper, flag) or getattr(dup, flag))
        if dup.verification_status == Organization.VerificationStatus.VERIFIED:
            keeper.verification_status = dup.verification_status
        OrganizationRedirect.objects.create(old_slug=dup.slug, old_id=dup.pk, organization=keeper)
        dup.delete()
    keeper.name = display_name(names, keeper.name)
    keeper.save()
    return keeper


def _move(relation, dup, keeper):
    model, field = relation.related_model, relation.field.name
    if relation.many_to_many:
        getattr(keeper, relation.get_accessor_name()).add(*getattr(dup, relation.get_accessor_name()).all())
        return
    if relation.one_to_one:
        row = model.objects.filter(**{field: dup}).first()
        if row is None:
            return
        if model.objects.filter(**{field: keeper}).exists():
            if model.__name__ == "OrgSubscription":
                raise ValueError(f"{dup.slug} and {keeper.slug} both have a subscription; merge them by hand")
            row.delete()
        elif model._meta.pk.name == field:  # the organization is this row's primary key
            model.objects.filter(pk=row.pk).update(**{field: keeper})
        else:
            setattr(row, field, keeper)
            row.save(update_fields=[field])
        return
    for row in model.objects.filter(**{field: dup}):
        try:
            with transaction.atomic():
                model.objects.filter(pk=row.pk).update(**{field: keeper})
        except IntegrityError:  # keeper already has the same row (e.g. the same claim email)
            row.delete()
