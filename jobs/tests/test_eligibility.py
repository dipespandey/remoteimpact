from django.test import TestCase

from jobs.models import Job, Organization
from jobs.services.eligibility import RESTRICTED, UNKNOWN, WORLDWIDE, place, resolve
from jobs.services.job_service import JobService

DESCRIPTION = "A substantive description of a real remote role with responsibilities and outcomes. " * 4


class PlaceTests(TestCase):
    def test_labels_become_structured_eligibility(self):
        cases = {
            "Remote (US)": {"US"}, "Remote, UK": {"GB"}, "USA": {"US"}, "Remote (Germany)": {"DE"},
            "Hackensack, NJ, US": {"US"}, "Zürich, ZH, CH": {"CH"}, "London, England, GB": {"GB"},
        }
        for label, codes in cases.items():
            with self.subTest(label=label):
                self.assertEqual((place(label).scope, set(place(label).countries)), (RESTRICTED, codes))
        self.assertIn("FR", place("Remote (EU)").countries)
        for label in ("Remote, Global", "Worldwide", "Remote (Anywhere)"):
            self.assertEqual(place(label).scope, WORLDWIDE)
        for label in ("Remote", "", None):
            self.assertIsNone(place(label))


class ResolveTests(TestCase):
    def job(self, **fields):
        org = Organization.objects.get_or_create(name="Org", slug="org")[0]
        defaults = dict(title="Role", organization=org, description=DESCRIPTION, location="Remote", country=None,
                        source="greenhouse", raw_data={})
        defaults.update(fields)
        return Job.objects.create(slug=f"role-{Job.objects.count()}", **defaults)

    def test_each_source_shape_is_read(self):
        pg = self.job(source="probablygood", raw_data={"locations": [
            {"country": "USA", "name": "Remote, USA"}, {"country": "UK", "name": "Remote, UK"}]})
        self.assertEqual(pg.eligibility, {"scope": RESTRICTED, "countries": ["GB", "US"], "basis": "source locations"})
        world = self.job(source="probablygood", raw_data={"locations": [{"country": "USA"}, {"country": "Global"}]})
        self.assertEqual(world.eligibility["scope"], WORLDWIDE)
        idealist = self.job(source="idealist", raw_data={"remoteZone": "COUNTRY", "remoteCountry": "US"})
        self.assertEqual(idealist.eligibility["countries"], ["US"])
        self.assertEqual(self.job(source="idealist", raw_data={"remoteZone": "WORLD"}).eligibility["scope"], WORLDWIDE)
        climate = self.job(source="climatebase", location="USA", raw_data={"countries": ["Switzerland"]})
        self.assertEqual(climate.eligibility["countries"], ["CH"])

    def test_plain_remote_says_nothing_but_a_stored_worldwide_does(self):
        self.assertEqual(self.job(location="Remote", country=None).eligibility["scope"], UNKNOWN)
        self.assertEqual(self.job(location="Remote", country="Worldwide").eligibility["scope"], WORLDWIDE)
        self.assertEqual(self.job(location="Remote", country="Poland").eligibility["countries"], ["PL"])

    def test_residency_sentence_overrides_a_loose_label(self):
        job = self.job(source="probablygood", raw_data={"locations": [{"country": "Global"}]},
                       description=DESCRIPTION + " Candidates must be based in Canada.")
        self.assertEqual(job.eligibility, {"scope": RESTRICTED, "countries": ["CA"], "basis": "listing text"})

    def test_bulk_updates_are_caught_up_by_refresh(self):
        from io import StringIO
        from django.core.management import call_command
        job = self.job(location="Remote")
        Job.objects.filter(pk=job.pk).update(location="Remote (Germany)")
        call_command("refresh_job_eligibility", "--all", stdout=StringIO())
        job.refresh_from_db()
        self.assertEqual(job.eligibility["countries"], ["DE"])
        self.assertIn(" R-EUROPE ", job.eligibility_tokens)

    def test_card_labels_follow_the_eligibility(self):
        south = self.job(source="probablygood", location="Remote (US)", country="USA",
                         raw_data={"locations": [{"country": "South America"}]})
        self.assertEqual(south.location, "Remote (South America)")
        hamburg = self.job(source="climatebase", location="Remote (US)", raw_data={"countries": ["Germany"]})
        self.assertEqual(hamburg.location, "Remote (Germany)")
        two = self.job(source="probablygood", location="Remote", raw_data={"locations": [{"country": "USA"}, {"country": "UK"}]})
        self.assertEqual(two.location, "Remote (UK, US)")
        world = self.job(source="probablygood", location="Remote", raw_data={"locations": [{"country": "Global"}]})
        self.assertEqual(world.location, "Remote (Worldwide)")
        self.assertEqual(self.job(location="Remote", country="Poland").location, "Remote")
        city = self.job(source="climatebase", location="Hackensack, NJ, US", raw_data={"countries": ["United States"]})
        self.assertEqual(city.location, "Hackensack, NJ, US")
        self.assertEqual(self.job(location="Remote (EU)").location, "Remote (EU)")
        zurich = self.job(source="climatebase", location="USA", raw_data={"countries": ["Switzerland"]})
        self.assertEqual(zurich.location, "Switzerland")
        mixed = self.job(source="probablygood", location="Remote (US)",
                         raw_data={"locations": [{"country": "Europe"}, {"country": "USA"}]})
        self.assertEqual(mixed.location, "Remote (Europe, US)")
        self.assertEqual(self.job(location="Remote").location, "Remote")

    def test_a_reviewed_location_wins(self):
        job = self.job(source="probablygood", location="Remote (Canada)", country="Canada",
                       raw_data={"locations": [{"country": "Global"}], "location_source_review": {"version": 1}})
        self.assertEqual((job.location, job.eligibility["countries"]), ("Remote (Canada)", ["CA"]))

    def test_job_type_spellings_are_normalised(self):
        self.assertEqual(self.job(job_type="Full_Time").job_type, "full-time")


class FilterTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Org", slug="org")
        rows = {"us": "Remote (US)", "de": "Remote (Germany)", "eu": "Remote (EU)", "world": "Remote, Global",
                "unknown": "Remote", "kenya": "Remote (Kenya)"}
        self.jobs = {key: Job.objects.create(title=f"Role {key}", slug=f"role-{key}", organization=org,
                                             description=DESCRIPTION, requirements="x", location=label, quality_score=80)
                     for key, label in rows.items()}

    def matching(self, *values):
        from django.http import QueryDict
        query = QueryDict(mutable=True)
        query.setlist("country", list(values))
        found = JobService.get_filtered_jobs(query, collapse_variants=False)
        return {key for key, job in self.jobs.items() if found.filter(pk=job.pk).exists()}

    def test_country_includes_worldwide_and_regions_that_cover_it(self):
        self.assertEqual(self.matching("Germany"), {"de", "eu", "world"})
        self.assertEqual(self.matching("USA"), {"us", "world"})
        self.assertEqual(self.matching("United States"), {"us", "world"})

    def test_roles_for_the_place_come_before_worldwide_ones(self):
        from datetime import timedelta
        from django.http import QueryDict
        from django.utils import timezone
        Job.objects.filter(pk=self.jobs["world"].pk).update(posted_at=timezone.now())
        Job.objects.filter(pk=self.jobs["de"].pk).update(posted_at=timezone.now() - timedelta(days=5))
        query = QueryDict("country=Germany")
        order = [job.pk for job in JobService.get_filtered_jobs(query)]
        self.assertLess(order.index(self.jobs["de"].pk), order.index(self.jobs["world"].pk))
        self.assertLess(order.index(self.jobs["eu"].pk), order.index(self.jobs["world"].pk))
        unfiltered = [job.pk for job in JobService.get_filtered_jobs(QueryDict(""))]
        self.assertLess(unfiltered.index(self.jobs["world"].pk), unfiltered.index(self.jobs["de"].pk))

    def test_region_and_worldwide_selections(self):
        self.assertEqual(self.matching("Europe"), {"de", "eu", "world"})
        self.assertEqual(self.matching("Africa"), {"kenya", "world"})
        self.assertEqual(self.matching("Global"), {"world"})
        self.assertEqual(self.matching("Atlantis"), set())


class ReviewTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Org", slug="org")
        self.job = Job.objects.create(title="Role", slug="role", organization=org, location="Remote",
                                      description=DESCRIPTION + " Candidates must be legally   authorized to work in Canada or Mexico.")

    def apply(self, rows):
        import json, tempfile
        from io import StringIO
        from django.core.management import call_command
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(rows, handle)
        out = StringIO()
        call_command("apply_eligibility_reviews", handle.name, "--apply", stdout=out)
        self.job.refresh_from_db()
        return out.getvalue()

    def test_a_quoted_review_sets_eligibility_and_label(self):
        out = self.apply([{"pk": self.job.pk, "scope": "restricted", "countries": ["CA", "MX"], "regions": [],
                           "evidence": "Candidates must be legally authorized to work in Canada or Mexico.", "onsite": False}])
        self.assertIn("'stored': 1", out)
        self.assertEqual(self.job.eligibility, {"scope": RESTRICTED, "countries": ["CA", "MX"], "basis": "listing review"})
        self.assertEqual(self.job.location, "Remote (Canada, Mexico)")

    def test_a_quote_not_in_the_listing_is_rejected(self):
        out = self.apply([{"pk": self.job.pk, "scope": "worldwide", "countries": [], "regions": [],
                           "evidence": "Work from anywhere in the world."}])
        self.assertIn("'rejected': 1", out)
        self.assertEqual(self.job.eligibility["scope"], UNKNOWN)

    def test_a_changed_listing_ignores_the_old_review(self):
        self.apply([{"pk": self.job.pk, "scope": "restricted", "countries": ["CA"], "regions": ["latin america"],
                     "evidence": "authorized to work in Canada or Mexico."}])
        self.assertIn("BR", self.job.eligibility["countries"])
        self.job.description = DESCRIPTION
        self.job.location = "Remote"
        self.job.save()
        self.assertEqual(self.job.eligibility["scope"], UNKNOWN)
