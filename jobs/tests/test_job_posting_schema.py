import json
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from jobs.models import Job, Organization
from jobs.services.job_quality import job_posting_schema_json


class JobPostingSchemaTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Example Employer", slug="example-employer")

    def schema(self, eligibility=None, raw=None, **fields):
        values = dict(title="Programme Manager", organization=self.org, location="Remote", country="",
                      description="Manage remote impact programmes. " * 20, source="climatebase",
                      application_url="https://example.org/jobs/1", is_active=True, raw_data=raw or {})
        values.update(fields)
        job = Job.objects.create(slug=f"job-{Job.objects.count()}", **values)
        if eligibility is not None:
            Job.objects.filter(pk=job.pk).update(eligibility=eligibility)
            job.refresh_from_db()
        return json.loads(job_posting_schema_json(job, "https://remoteimpact.org"))

    def test_countries_the_source_named_become_applicant_requirements(self):
        data = self.schema({"scope": "restricted", "countries": ["CA", "US"], "basis": "source countries"})
        self.assertEqual(data["applicantLocationRequirements"],
                         [{"@type": "Country", "name": "Canada"}, {"@type": "Country", "name": "United States of America"}])

    def test_a_lone_country_field_or_worldwide_does_not(self):
        self.assertNotIn("applicantLocationRequirements",
                         self.schema({"scope": "restricted", "countries": ["US"], "basis": "country field"}))
        self.assertNotIn("applicantLocationRequirements",
                         self.schema({"scope": "worldwide", "countries": [], "basis": "source locations"}))

    def test_future_source_deadline_becomes_valid_through_and_past_ones_are_left_out(self):
        future = timezone.now() + timedelta(days=20)
        self.assertEqual(self.schema(raw={"closes_at": int(future.timestamp())})["validThrough"][:10], future.date().isoformat())
        self.assertEqual(self.schema(raw={"expiration_date": future.strftime("%Y-%m-%dT%H:%M:%S.000Z")})["validThrough"][:10],
                         future.date().isoformat())
        self.assertNotIn("validThrough", self.schema(raw={"expiration_date": "2026-01-01T00:00:00.000Z"}))

    def test_a_job_board_page_is_not_given_as_the_employer_website(self):
        self.org.website = "https://www.idealist.org/en/nonprofit/abc-example"
        self.org.save()
        self.assertNotIn("sameAs", self.schema()["hiringOrganization"])
        self.org.website = "https://example.org"
        self.org.save()
        self.assertEqual(self.schema()["hiringOrganization"]["sameAs"], "https://example.org")
