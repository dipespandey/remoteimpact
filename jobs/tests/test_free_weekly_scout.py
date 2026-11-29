from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from jobs.models import Job, JobAlert, Organization
from jobs.services.email_service import email_service


class FreeWeeklyScoutTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="free", email="free@example.com", password="x")
        org = Organization.objects.create(name="Climate Test", slug="climate-free-weekly")
        self.jobs = [Job.objects.create(title=f"Role {i}", slug=f"free-weekly-{i}", organization=org) for i in range(5)]

    def weekly_run(self):
        with patch("jobs.services.embedding_service.load_for_batch"):
            call_command("send_job_alerts", frequency="weekly", stdout=StringIO())

    @patch.object(JobAlert, "get_matching_jobs")
    def test_free_weekly_scout_emails_top_three_with_pro_offer(self, matches):
        alert = JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="weekly")
        matches.return_value = self.jobs
        with patch.object(email_service, "send_email", return_value=True) as send:
            self.weekly_run()
        self.assertEqual(alert.deliveries.count(), 3)
        html = send.call_args.kwargs["html"]
        self.assertIn("Try Pro Free for 7 Days", html)
        self.assertIn("each Monday", html)

    @patch.object(JobAlert, "get_matching_jobs")
    @patch.object(email_service, "send_job_alert", return_value=True)
    def test_free_member_gets_no_daily_alerts(self, send, matches):
        JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="daily")
        matches.return_value = self.jobs
        with patch("jobs.services.embedding_service.load_for_batch"):
            call_command("send_job_alerts", frequency="daily", stdout=StringIO())
        send.assert_not_called()

    @patch("jobs.views.job_alerts.JobScoutService.get_matches", return_value=[])
    @patch("jobs.views.job_alerts.JobScoutService.parse_intent", return_value={})
    def test_new_free_scout_replaces_the_active_one(self, parse_intent, get_matches):
        self.client.force_login(self.user)
        for brief in ("Remote climate policy roles in Europe", "Remote research roles in global health"):
            self.client.post(reverse("jobs:job_alert_create"), {"intent_text": brief})
        active = JobAlert.objects.filter(user=self.user, is_active=True)
        self.assertEqual([a.intent_text for a in active], ["Remote research roles in global health"])
        self.assertEqual(active.get().frequency, JobAlert.Frequency.WEEKLY)

    def test_free_member_can_turn_an_old_one_time_scout_into_weekly_picks(self):
        old = JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="once", is_active=False)
        other = JobAlert.objects.create(user=self.user, intent_text="Remote data roles", frequency="once", is_active=False)
        self.client.force_login(self.user)
        self.client.post(reverse("jobs:job_alert_toggle", args=[old.pk]))
        self.client.post(reverse("jobs:job_alert_toggle", args=[other.pk]))
        old.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual((old.is_active, old.frequency), (True, JobAlert.Frequency.WEEKLY))
        self.assertFalse(other.is_active)
