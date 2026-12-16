"""Engineering leadership requests should not receive individual-contributor or other-function roles."""
from types import SimpleNamespace

from django.test import TestCase

from jobs.services.job_scout_service import JobScoutService as Scout
from jobs.services.scout_constraints import positive_text
from jobs.services.scout_evidence import role_conflict

BRIEF = (
    "I'm looking for a remote engineering leadership role at a nonprofit: Engineering Manager, Head of Engineering, "
    "Tech Lead or Director of Technology. I'm a senior engineering leader and currently lead a team of six engineers. "
    "Please exclude: roles that require living in the US; Staff or Principal individual-contributor roles; "
    "sales and pre-sales; internships and junior roles; anything that needs a language other than English."
)


class EngineeringLeadershipRequestTests(TestCase):
    def setUp(self):
        self.prefs = Scout._fallback_parse(BRIEF)

    def test_colon_exclusion_list_is_not_part_of_the_request(self):
        kept = positive_text(BRIEF).lower()
        for excluded in ("junior", "internships", "staff or principal", "pre-sales"):
            self.assertNotIn(excluded, kept)
        self.assertIn("engineering leadership", kept)

    def test_excluded_junior_roles_are_not_a_requested_level(self):
        self.assertNotIn("entry", self.prefs["experience_levels"])
        self.assertNotIn("internship", self.prefs["experience_levels"])

    def test_individual_contributor_and_other_function_roles_conflict(self):
        for title in ("Senior Engineer, Payout Network", "Senior / Staff Backend Engineer - HEMS Configuration",
                      "Senior Engineer - Platform & Data Infrastructure", "Head of Security", "Head of Microgrid Controls"):
            with self.subTest(title=title):
                self.assertTrue(role_conflict(SimpleNamespace(title=title), self.prefs, ""))

    def test_engineering_leadership_roles_still_match(self):
        for title in ("Engineering Manager", "Head of Engineering", "Director of Technology", "Tech Lead",
                      "VP of Engineering", "CTO", "Technical Product Manager", "IT Manager"):
            with self.subTest(title=title):
                self.assertFalse(role_conflict(SimpleNamespace(title=title), self.prefs, ""))

    def test_requests_that_also_want_engineer_roles_keep_them(self):
        prefs = Scout._fallback_parse("Remote Senior Backend Engineer or Engineering Manager roles in climate.")
        self.assertFalse(role_conflict(SimpleNamespace(title="Senior Backend Engineer"), prefs, ""))
        plain = Scout._fallback_parse("Remote software engineer roles in climate.")
        self.assertFalse(role_conflict(SimpleNamespace(title="Senior Software Engineer"), plain, ""))
