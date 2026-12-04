"""Fold organizations that are one employer under several spellings into one row.

Two kinds of group are merged: organizations whose names reduce to the same
name_key, and the hand-checked groups below, which share a website or job board
but are spelled differently. Prints the plan; --apply performs it.
"""
from collections import defaultdict

from django.core.management.base import BaseCommand

from jobs.models import Organization
from jobs.services import organization_identity as identity

# Same employer, different names; checked by hand on 4 Dec 2026 from shared websites and job boards.
LINKED = (
    ("octopus-energy", "octoenergy"),
    ("kairos", "kairos-project"),
    ("kiva", "kivaorg"),
    ("ai-security-institute-aisi", "ai-security-institute", "ai-safety-ideas-aisi"),
    ("solana-foundation-1", "solana-foundation", "solanafoundation"),
    ("institute-for-health-metrics-and-evaluation-ihme",
     "university-of-washington-institute-for-health-metrics-and-evaluation"),
    ("humanity-inclusion", "handicap-international-humanity-inclusion"),
    ("astera", "astera-institute"),
    ("the-agency-fund-1", "the-agency-fund"),
    ("carboncure", "carboncure-technologies"),
    ("ml-alignment-theory-scholars-mats", "mats-research"),
    ("activate-global", "activate"),
    ("metr", "metr-1", "model-evaluation-and-threat-research"),
    ("good-impressions-media", "good-impressions"),
    ("ea-funds", "effective-altruism-funds"),
    ("the-every-company", "everytm", "everya"),
    ("wra-inc", "wra-ca"),
    ("wr", "wr-1"),
    ("horizon-institute-for-public-service", "horizon"),
    ("mercatus-center-at-george-mason-university", "george-mason-university-mercatus-center"),
    ("welfare-footprint-institute", "welfare-footprint-project"),
    ("artificial-intelligence-governance-safety-canada-aigs", "aigs-canada"),
    ("encode", "encode-ai"),
    ("food-system-innovations", "food-systems-innovations"),
    ("heron-ai-security", "heron-program-for-ai-security"),
    ("nonprofit-professionals-advisory-group", "npag"),
    ("securedna", "secure-dna-project"),
    ("scale-army-careers", "scale20army20careers"),
    ("veic", "veic-1"),
)


def duplicate_groups():
    """Lists of organizations that are one employer."""
    parent = {}

    def find(pk):
        while parent.setdefault(pk, pk) != pk:
            parent[pk] = parent[parent[pk]]
            pk = parent[pk]
        return pk

    def union(pks):
        for pk in pks[1:]:
            parent[find(pk)] = find(pks[0])

    by_key = defaultdict(list)
    for pk, key in Organization.objects.exclude(name_key="").values_list("pk", "name_key"):
        if identity.matchable(key):
            by_key[key].append(pk)
    for pks in by_key.values():
        if len(pks) > 1:
            union(pks)
    slugs = dict(Organization.objects.filter(slug__in={s for group in LINKED for s in group})
                 .values_list("slug", "pk"))
    for group in LINKED:
        pks = [slugs[s] for s in group if s in slugs]
        if len(pks) > 1:
            union(pks)
    groups = defaultdict(list)
    for pk in parent:
        groups[find(pk)].append(pk)
    orgs = Organization.objects.in_bulk([pk for pks in groups.values() if len(pks) > 1 for pk in pks])
    return [[orgs[pk] for pk in pks] for pks in groups.values() if len(pks) > 1]


class Command(BaseCommand):
    help = "Merge organizations that are the same employer under different names (dry run unless --apply)."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        groups = duplicate_groups()
        merged = 0
        for group in sorted(groups, key=lambda g: min(o.name for o in g)):
            keeper = identity.choose_keeper(group)
            duplicates = [org for org in group if org.pk != keeper.pk]
            name = identity.display_name([o.name for o in group], keeper.name)
            self.stdout.write(f"{name} ({keeper.slug}) <- " + ", ".join(f"{d.name} ({d.slug})" for d in duplicates))
            if options["apply"]:
                try:
                    identity.merge(keeper, duplicates)
                    merged += len(duplicates)
                except ValueError as error:
                    self.stdout.write(self.style.WARNING(f"  skipped: {error}"))
        verb = "Merged" if options["apply"] else "Would merge"
        self.stdout.write(f"{verb} {merged if options['apply'] else sum(len(g) - 1 for g in groups)} "
                          f"organizations into {len(groups)}.")
