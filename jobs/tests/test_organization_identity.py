from io import StringIO

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from jobs.models import Job, Organization, OrganizationClaim, OrganizationRedirect
from jobs.services.importers.common import _get_or_create_org
from jobs.services.organization_identity import display_name, merge, name_key
from jobs.views.employers import report_token

DESCRIPTION = "A substantive description of a real remote role with responsibilities and outcomes. " * 4


def org(name, slug):
    return Organization.objects.create(name=name, slug=slug)


class NameKeyTests(TestCase):
    def test_spellings_of_one_employer_share_a_key(self):
        for names in (("FAR AI", "Far.Ai", "FAR.AI"), ("Clinton Health Access Initiative (CHAI)", "Clinton Health Access Initiative"),
                      ("The Good Food Institute", "Good Food Institute (GFI)"), ("GiveDirectly", "Givedirectly"),
                      ("Trajectory Labs, PBC", "Trajectory Labs"), ("Institute for Law & AI", "Institute for Law and AI"),
                      ("Charité Center for Global Health", "CharitÃ© Center for Global Health"),
                      ("Solana Foundation", "Solana%20Foundation")):
            with self.subTest(names=names):
                self.assertEqual(len({name_key(n) for n in names}), 1)
        self.assertNotEqual(name_key("Future of Life Institute"), name_key("Future of Life Foundation"))

    def test_display_name_prefers_the_clean_spelling(self):
        self.assertEqual(display_name(["Givedirectly", "GiveDirectly"], "Givedirectly"), "GiveDirectly")
        self.assertEqual(display_name(["CharitÃ© Center for Global Health"], "CharitÃ© Center for Global Health"),
                         "Charité Center for Global Health")
        self.assertEqual(display_name(["HEIFER INTERNATIONAL", "Heifer International"], "HEIFER INTERNATIONAL"),
                         "Heifer International")
        self.assertEqual(display_name(["Mary's Meals", "Mary S Meals"], "Mary's Meals"), "Mary's Meals")
        self.assertEqual(display_name(["Future of Life Institute", "The Future of Life Institute"],
                                      "Future of Life Institute"), "Future of Life Institute")
        self.assertEqual(display_name(["Octopus Energy ", "Octoenergy"], "Octopus Energy "), "Octopus Energy")


class ImportMatchingTests(TestCase):
    def test_imports_reuse_the_organization_under_another_spelling(self):
        far = org("FAR AI", "far-ai")
        self.assertEqual(_get_or_create_org("Far.Ai"), far)
        self.assertEqual(_get_or_create_org("FAR.AI"), far)
        self.assertEqual(Organization.objects.count(), 1)

    def test_short_or_known_distinct_names_are_not_matched(self):
        path = org("PATH", "path")
        alight = org("ALIGHT (Alliance to Lead Impact in Global Human Trafficking)", "alight-trafficking")
        self.assertNotEqual(_get_or_create_org("Path"), path)
        self.assertNotEqual(_get_or_create_org("Alight"), alight)


class MergeTests(TestCase):
    def setUp(self):
        self.keeper = org("FAR AI", "far-ai")
        self.dup = org("Far.Ai", "farai")
        self.job = Job.objects.create(title="Research Engineer", slug="research-engineer-farai", organization=self.dup,
                                      description=DESCRIPTION, application_url="https://jobs.ashbyhq.com/far.ai/1")
        OrganizationClaim.objects.create(organization=self.keeper, email="ops@far.ai")
        OrganizationClaim.objects.create(organization=self.dup, email="ops@far.ai")
        OrganizationClaim.objects.create(organization=self.dup, email="hr@far.ai")
        self.member = get_user_model().objects.create_user("member", "m@far.ai", "x")
        self.dup.members.add(self.member)
        self.dup.website = "https://far.ai"
        self.dup.save()

    def test_merge_moves_everything_and_keeps_old_links_working(self):
        old_pk = self.dup.pk
        merge(self.keeper, [self.dup])
        self.assertFalse(Organization.objects.filter(pk=old_pk).exists())
        self.job.refresh_from_db()
        self.keeper.refresh_from_db()
        self.assertEqual(self.job.organization, self.keeper)
        self.assertEqual(sorted(self.keeper.claims.values_list("email", flat=True)), ["hr@far.ai", "ops@far.ai"])
        self.assertIn(self.member, self.keeper.members.all())
        self.assertEqual(self.keeper.website, "https://far.ai")
        self.assertRedirects(self.client.get("/org/farai/"), "/org/far-ai/", status_code=301,
                             fetch_redirect_response=False)
        claim = self.client.get(reverse("jobs:claim_organization", kwargs={"slug": "farai"}))
        self.assertEqual((claim.status_code, claim.url), (301, reverse("jobs:claim_organization", kwargs={"slug": "far-ai"})))
        stale = Organization(pk=old_pk, name="Far.Ai", slug="farai")
        report = self.client.get(reverse("jobs:employer_report", kwargs={"token": report_token(stale)}))
        self.assertEqual(report.url, reverse("jobs:employer_report", kwargs={"token": report_token(self.keeper)}))
        self.assertEqual(OrganizationRedirect.objects.get(old_slug="farai").organization, self.keeper)

    def test_command_dry_runs_then_merges_name_and_hand_checked_groups(self):
        org("Octopus Energy", "octopus-energy")
        org("Octoenergy", "octoenergy")
        org("Future of Life Foundation", "future-of-life-foundation")
        out = StringIO()
        call_command("merge_duplicate_organizations", stdout=out)
        self.assertIn("Would merge 2 organizations into 2.", out.getvalue())
        self.assertEqual(Organization.objects.count(), 5)
        call_command("merge_duplicate_organizations", "--apply", stdout=StringIO())
        survivors = sorted(Organization.objects.values_list("slug", flat=True))
        self.assertEqual(len(survivors), 3)
        self.assertIn("future-of-life-foundation", survivors)
        self.assertIn("octopus-energy", survivors)
        self.assertEqual(Organization.objects.get(slug="octopus-energy").name, "Octopus Energy")
        self.assertIn(Job.objects.get(pk=self.job.pk).organization.slug, survivors)
