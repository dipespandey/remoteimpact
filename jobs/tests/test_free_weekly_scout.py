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

    @patch.object(JobAlert, "get_matching_jobs")
    def test_send_retries_when_the_review_ran_out_of_time(self, matches):
        alert = JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="weekly")

        def first_run_times_out(*args, diagnostics=None, **kwargs):
            if matches.call_count == 1:
                diagnostics["review_incomplete"] = True
                return []
            return self.jobs

        matches.side_effect = first_run_times_out
        with patch.object(email_service, "send_email", return_value=True):
            self.weekly_run()
        self.assertEqual(matches.call_count, 2)
        self.assertEqual(alert.deliveries.count(), 3)

    @patch.object(JobAlert, "get_matching_jobs", return_value=[])
    def test_genuine_no_match_is_not_retried(self, matches):
        JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="weekly")
        with patch.object(email_service, "send_email", return_value=True) as send:
            self.weekly_run()
        self.assertEqual(matches.call_count, 1)
        send.assert_not_called()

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


class FreeScoutManageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="manage", email="manage@example.com", password="x")
        self.client.force_login(self.user)

    def test_free_member_can_open_and_save_the_edit_page(self):
        alert = JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="weekly")
        url = reverse("jobs:job_alert_edit", args=[alert.pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        with patch("jobs.views.job_alerts.JobScoutService.parse_intent", return_value={}):
            response = self.client.post(url, {"name": "Policy", "intent_text": "Remote climate policy roles in Europe or the UK"})
        self.assertRedirects(response, reverse("jobs:job_alerts"), fetch_redirect_response=False)
        alert.refresh_from_db()
        self.assertEqual((alert.intent_text, alert.frequency, alert.is_active),
                         ("Remote climate policy roles in Europe or the UK", "weekly", True))

    def test_member_who_deleted_their_scout_can_start_a_new_one(self):
        from django.utils import timezone
        from jobs.models import AssistantSubscription
        subscription = AssistantSubscription.get_or_create_for_user(self.user)
        subscription.free_job_scout_used_at = timezone.now()
        subscription.save()
        page = self.client.get(reverse("jobs:job_alerts"))
        self.assertContains(page, "Find and email my matches")
        self.assertNotContains(page, "Your free Scout is watching")
        with patch("jobs.views.job_alerts.JobScoutService.parse_intent", return_value={}), \
                patch("jobs.views.job_alerts.JobScoutService.get_matches", return_value=[]):
            self.client.post(reverse("jobs:job_alert_create"), {"intent_text": "Remote climate policy roles in Europe"})
        self.assertTrue(JobAlert.objects.filter(user=self.user, is_active=True).exists())

    def test_free_member_with_an_active_scout_edits_it_instead_of_adding_another(self):
        JobAlert.objects.create(user=self.user, intent_text="Remote climate policy roles", frequency="weekly")
        page = self.client.get(reverse("jobs:job_alerts"))
        self.assertContains(page, "Your free Scout is watching")
        self.client.post(reverse("jobs:job_alert_create"), {"intent_text": "Remote research roles in global health"})
        self.assertEqual(JobAlert.objects.filter(user=self.user).count(), 1)
