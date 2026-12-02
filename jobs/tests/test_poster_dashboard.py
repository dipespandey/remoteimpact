from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from jobs.models import Category, Job, UserProfile
from jobs.tests.test_employer_product import DESCRIPTION, EmployerTestBase


class PosterDashboardTests(EmployerTestBase):
    """Someone who signs up just to post a role lands in a hiring workspace, not account-type onboarding."""

    def setUp(self):
        super().setUp()
        self.poster = get_user_model().objects.create_user(username="poster", email="poster@gmail.com", password="x")
        self.client.force_login(self.poster)

    @patch("jobs.views.jobs.PaymentService.create_checkout_session", return_value="https://checkout.example/session")
    def test_paid_poster_sees_their_role_and_candidates(self, checkout):
        category = Category.objects.create(name="AI Safety", slug="ai-safety")
        response = self.client.post(reverse("jobs:post_job"), {
            "organization_name": self.org.name, "title": "AI Red Teamer", "category": category.pk,
            "job_type": "contract", "description": DESCRIPTION, "requirements": "Clear writing and curiosity.",
            "salary_currency": "USD", "application_url": "https://example.org/apply",
        })
        self.assertRedirects(response, "https://checkout.example/session", fetch_redirect_response=False)
        self.assertEqual(self.poster.profile.account_type, UserProfile.AccountType.EMPLOYER)

        job = Job.objects.get(poster=self.poster)
        Job.objects.filter(pk=job.pk).update(is_paid=True, is_active=True)
        page = self.client.get(reverse("jobs:account"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Hiring workspace")
        self.assertContains(page, reverse("jobs:employer_shortlist", args=[job.slug]))

    def test_employer_without_an_organization_but_with_a_role_is_not_sent_to_onboarding(self):
        UserProfile.objects.create(user=self.poster, account_type=UserProfile.AccountType.EMPLOYER)
        Job.objects.filter(pk=self.job.pk).update(poster=self.poster, is_paid=True)
        self.assertEqual(self.client.get(reverse("jobs:account")).status_code, 200)

    def test_employer_with_nothing_posted_still_sets_up_an_organization(self):
        UserProfile.objects.create(user=self.poster, account_type=UserProfile.AccountType.EMPLOYER)
        self.assertRedirects(self.client.get(reverse("jobs:account")), reverse("jobs:onboarding_employer"),
                             fetch_redirect_response=False)

    def test_existing_posters_without_a_profile_are_backfilled_as_employers(self):
        from importlib import import_module
        from django.apps import apps
        seeker = get_user_model().objects.create_user(username="seeker", email="seeker@example.org", password="x")
        UserProfile.objects.create(user=seeker, account_type=UserProfile.AccountType.SEEKER)
        Job.objects.filter(pk=self.job.pk).update(poster=self.poster)
        Job.objects.create(title="Other", slug="other-role", organization=self.org, poster=seeker)
        import_module("jobs.migrations.0091_profile_for_job_posters").give_posters_an_employer_profile(apps, None)
        self.assertEqual(UserProfile.objects.get(user=self.poster).account_type, UserProfile.AccountType.EMPLOYER)
        self.assertEqual(UserProfile.objects.get(user=seeker).account_type, UserProfile.AccountType.SEEKER)


class SubscriberAccountTests(EmployerTestBase):
    """A Scout member with no profile can still reach their account and billing."""

    def setUp(self):
        super().setUp()
        from django.utils import timezone
        from datetime import timedelta
        from jobs.models import AssistantSubscription
        self.member = get_user_model().objects.create_user(username="pro", email="pro@example.org", password="x")
        subscription = AssistantSubscription.get_or_create_for_user(self.member)
        subscription.is_subscribed = True
        subscription.stripe_subscription_id = "sub_test"
        subscription.expires_at = timezone.now() + timedelta(days=20)
        subscription.save()
        self.client.force_login(self.member)

    def test_pro_member_without_a_profile_sees_manage_billing(self):
        page = self.client.get(reverse("jobs:account"))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, reverse("jobs:pro_billing_portal"))

    def test_scouts_page_links_pro_members_to_billing(self):
        self.assertContains(self.client.get(reverse("jobs:job_alerts")), reverse("jobs:pro_billing_portal"))

    def test_new_account_with_nothing_to_manage_still_picks_a_type(self):
        self.client.force_login(get_user_model().objects.create_user(username="new", email="new@example.org", password="x"))
        self.assertRedirects(self.client.get(reverse("jobs:account")), reverse("jobs:onboarding_select_type"),
                             fetch_redirect_response=False)
