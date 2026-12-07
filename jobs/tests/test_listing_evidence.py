from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from jobs.models import Job, Organization
from jobs.services.ats_boards import AtsRef, BoardResult, Posting, check_against_board
from jobs.services.early_careers import opportunities
from jobs.services.job_quality import job_posting_schema_json, normalize_salary, supported_base_salary
from jobs.services.job_service import JobService
from jobs.services.listing_evidence import field_location, is_prospect_pool, pay_correction
from jobs.services.scout_evidence import compensation_display


def job(title="Research Director", description="", **kw):
    fields = dict(title=title, description=description, requirements="", job_type="full-time",
                  salary_min=Decimal("500000"), salary_max=Decimal("500000"), salary_currency="USD",
                  source=Job.Source.LEVER, Source=Job.Source, raw_data={}, organization=SimpleNamespace(name="Example"))
    return SimpleNamespace(**(fields | kw))


class ListingEvidenceTests(SimpleTestCase):
    def test_pay_units_and_roles_are_not_interchanged(self):
        cases = (
            (job("Strategic Planning Consultant – RFP / Contract Opportunity",
                 "The total proposed cost must not exceed $150,000, including expenses."), "project_budget", "$150,000"),
            (job(description="We focus on enterprises generating at least $500K in annual revenue. "
                             "Remuneration: a competitive monthly base salary."), "company_revenue", ""),
            (job(description="100% success-based compensation: 1% fee on closed loan principal. "
                             "A hypothetical fee is MXN $500,000."), "success_fee", "1% success fee"),
            (job("Analytics Engineer Contractor", "The rate for this position is $100-120 per hour."),
             "hourly_contract", "$100–$120 per hour"),
            (job(description="Gross salary per year at 100%: CHF 70,000 to 80,000.",
                 salary_min=Decimal(70000), salary_max=Decimal(80000)), "source_currency", "CHF 70,000"),
            (job(description="Total Compensation (US) of $366,000 – $518,000 comprised of: "
                             "Base Salary: $300,000 – $375,000"), "total_compensation", "US base $300,000"),
        )
        for item, reason, label in cases:
            with self.subTest(reason=reason):
                result = pay_correction(item)
                self.assertEqual(result.reason, reason)
                self.assertIn(label, result.label)
                self.assertEqual(compensation_display(item), result.label)
                self.assertIsNone(supported_base_salary(item))
                normalize_salary(item)
                self.assertIsNone(item.salary_min)
                self.assertIsNone(item.salary_max)
                self.assertFalse(normalize_salary(item))

    def test_annual_base_and_incidental_travel_are_not_discarded(self):
        item = job(description="Annual Salary: $500,000 – $850,000 USD. "
                               "Travel occasionally to team meetings. Managed companies with $500K in annual revenue.",
                   salary_max=Decimal(850000), raw_data={"salaryPeriod": "YEAR", "salaryCurrency": "USD"})
        self.assertIsNone(pay_correction(item))
        self.assertTrue(supported_base_salary(item))
        self.assertFalse(field_location(item))
        self.assertFalse(is_prospect_pool("Recruiting Lead", "Maintain a candidate pipeline for these open roles."))

    def test_editorial_pay_label_expires_and_never_counts_as_salary(self):
        url = "https://example.org/careers/1"
        item = job(application_url=url, raw_data={"compensation_source_review": {
            "version": 1, "action": "suppress", "application_url": url,
            "public_label": "CHF 70,000–80,000 at full-time hours in Switzerland",
            "display_until": "2026-12-21",
        }})
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 7)):
            self.assertIn("CHF", compensation_display(item))
            self.assertIsNone(supported_base_salary(item))
            item.application_url = "https://example.org/careers/2"
            self.assertEqual(compensation_display(item), "")
        item.application_url = url
        with patch("django.utils.timezone.localdate", return_value=date(2026, 12, 22)):
            self.assertEqual(compensation_display(item), "")

    def test_ats_source_title_disambiguates_syndicated_role(self):
        ref = AtsRef("ashby", "employer", "1")
        board = BoardResult("ok", {"1": Posting("remote", "Global", "Expression of Interest: Events Associate")})
        self.assertEqual(check_against_board(ref, board).status, "not_opening")
        self.assertTrue(is_prospect_pool("Events Associate", "We are building our pipeline for potential full-time roles."))

    def test_overdue_review_does_not_hide_explicitly_verified_window(self):
        row = dict(slug="verified", source_url="https://example.com/programme", kind="fellowship",
                   audience="research-ready", funding="paid", mode="mixed", status="open",
                   checked_on="2026-11-01", deadline="2026-12-20", provider_confirmed_window=True)
        with patch("jobs.services.early_careers.registry", return_value=[row, dict(row, provider_confirmed_window=False)]):
            first, second = opportunities(date(2026, 12, 7))
            self.assertEqual(first["status"], "open")
            self.assertTrue(first["review_due"])
            self.assertEqual(second["status"], "check")
            self.assertEqual(opportunities(date(2026, 12, 21))[0]["status"], "closed")


class ListingPublicationTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Example Employer")

    def make_job(self, slug, title, description="", **fields):
        defaults = dict(slug=slug, title=title, description=description, organization=self.org,
                        source=Job.Source.LEVER, posted_at=timezone.now(), last_seen_at=timezone.now(),
                        is_active=True, location="Remote (US)", country="United States")
        return Job.objects.create(**(defaults | fields))

    def test_field_role_has_specific_label_and_no_telecommute_schema(self):
        field = self.make_job("community-engagement", "Community Engagement Manager",
            "Based in Ohio or willing to relocate and prepared to travel regularly across the state.")
        self.assertEqual(field.location, "Field-based (Ohio; regular travel)")
        self.assertEqual(field.eligibility_tokens, "")
        self.assertNotIn("TELECOMMUTE", job_posting_schema_json(field, "https://example.com"))

    def test_not_opening_at_employer_is_not_counted_in_inventory(self):
        self.make_job("prospects", "Events Associate", raw_data={"ats_check": {"status": "not_opening"}})
        self.make_job("expression", "Expression of Interest: Policy Associate")
        self.make_job("opening", "Policy Adviser")
        actual = Job.objects.filter(Job.availability_filter())
        self.assertEqual(list(actual.values_list("slug", flat=True)), ["opening"])

    def test_existing_legacy_budget_is_not_an_annual_salary(self):
        self.make_job("rfp", "Strategy Consultant – RFP", salary_max=Decimal(150000))
        self.make_job("per-hour", "Data Contractor", "The rate is $100–120 per hour.",
                      salary_min=Decimal(300000), salary_max=Decimal(360000))
        self.make_job("annual", "Policy Adviser", salary_min=Decimal(120000), salary_max=Decimal(150000))
        actual = JobService._annual_salary_jobs(Job.objects.all())
        self.assertEqual(list(actual.values_list("slug", flat=True)), ["annual"])
