from datetime import timedelta
from unittest.mock import Mock, patch

from allauth.socialaccount.models import SocialApp
from django.contrib.auth import get_user_model
from django.contrib.sites.models import Site
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from jobs.models import Job, JobDailyStat, JobFeaturePurchase, JobSlugRedirect, Organization
from jobs.services.job_service import JobService
from jobs.services.payment_service import PaymentService
from jobs.views.employers import report_token

User = get_user_model()
BROWSER = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 Safari/605.1.15"
DESCRIPTION = "A substantive description of a real remote role with responsibilities and outcomes. " * 4


class EmployerTestBase(TestCase):
    def setUp(self):
        site = Site.objects.get_current()
        for provider, provider_id in (("google", ""), ("openid_connect", "linkedin")):
            app = SocialApp.objects.create(
                provider=provider, provider_id=provider_id, name=(provider_id or provider).title(),
                client_id="x", secret="x",
                settings={"server_url": "https://www.linkedin.com/oauth"} if provider_id else {},
            )
            app.sites.add(site)
        self.org = Organization.objects.create(name="Climate Org")
        self.job = Job.objects.create(
            title="Program Manager", slug="program-manager-climate-org", organization=self.org,
            description=DESCRIPTION, application_url="https://jobs.example.org/apply/1", quality_score=80,
        )


class TrackingTests(EmployerTestBase):
    def test_view_beacon_counts_once_per_visitor_and_ignores_bots(self):
        url = reverse("jobs:job_view_beacon", kwargs={"slug": self.job.slug})
        self.client.post(url, HTTP_USER_AGENT=BROWSER)
        self.client.post(url, HTTP_USER_AGENT=BROWSER)
        self.client.post(url, HTTP_USER_AGENT="Googlebot/2.1")
        self.assertEqual(JobDailyStat.objects.get(job=self.job).views, 1)

    def test_views_from_ai_assistants_are_counted_separately(self):
        from django.core.cache import cache
        cache.clear()
        url = reverse("jobs:job_view_beacon", kwargs={"slug": self.job.slug})
        from django.test import Client
        visits = (("?utm=chatgpt.com", BROWSER), ("?ref=www.perplexity.ai", BROWSER), ("?ref=www.google.com", BROWSER),
                  ("", BROWSER), ("?utm=chatgpt.com", "Googlebot/2.1"))
        for number, (query, agent) in enumerate(visits):
            Client().post(url + query, HTTP_USER_AGENT=agent, REMOTE_ADDR=f"10.0.0.{number}")
        stat = JobDailyStat.objects.get(job=self.job)
        self.assertEqual((stat.views, stat.ai_views), (4, 2))

    def test_employers_see_ai_assistant_views_for_their_roles(self):
        from jobs.services.job_service import JobService
        JobDailyStat.objects.create(job=self.job, date=timezone.localdate(), views=40, ai_views=14)
        with patch.object(JobService, "get_available_jobs", return_value=Job.objects.all()):
            feature = self.client.get(reverse("jobs:feature_job", kwargs={"slug": self.job.slug}))
            job_page = self.client.get(self.job.get_absolute_url())
        self.assertContains(feature, "14 of these views came from people who found this listing through AI assistants")
        self.assertContains(job_page, "14 people found it through ChatGPT and other AI assistants")
        report = self.client.get(reverse("jobs:employer_report", kwargs={"token": report_token(self.org)}))
        self.assertContains(report, "14 of the views came from people who found your roles through AI assistants")

    def test_apply_redirect_without_a_page_view_is_not_counted(self):
        from django.core.cache import cache
        cache.clear()
        url = reverse("jobs:job_apply_redirect", kwargs={"slug": self.job.slug})
        response = self.client.get(url, HTTP_USER_AGENT=BROWSER)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(JobDailyStat.objects.filter(job=self.job, apply_clicks__gt=0).exists())

    def test_apply_redirect_counts_and_sends_to_employer(self):
        from django.core.cache import cache
        cache.clear()
        self.client.post(reverse("jobs:job_view_beacon", kwargs={"slug": self.job.slug}), HTTP_USER_AGENT=BROWSER)
        url = reverse("jobs:job_apply_redirect", kwargs={"slug": self.job.slug})
        response = self.client.get(url, HTTP_USER_AGENT=BROWSER)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith("https://jobs.example.org/apply/1?"))
        self.assertIn("utm_source=remoteimpact", response["Location"])
        self.assertIn("noindex", response["X-Robots-Tag"])
        self.assertEqual(JobDailyStat.objects.get(job=self.job).apply_clicks, 1)

    def test_apply_redirect_refuses_unsafe_destination(self):
        Job.objects.filter(pk=self.job.pk).update(application_url="javascript:alert(1)")
        response = self.client.get(reverse("jobs:job_apply_redirect", kwargs={"slug": self.job.slug}), HTTP_USER_AGENT=BROWSER)
        self.assertEqual(response.status_code, 404)

    def test_job_and_organization_pages_offer_posting_a_role_to_visitors(self):
        self.org.slug = "climate-org"
        self.org.save()
        for url, source in ((self.job.get_absolute_url(), "job_detail_post"), (reverse("jobs:organization_profile", kwargs={"slug": "climate-org"}), "org_profile")):
            response = self.client.get(url)
            self.assertContains(response, f'{reverse("jobs:post_job")}?source={source}')
            self.assertContains(response, f'{reverse("jobs:post_job")}?source=footer')
        signin = self.client.get(f'{reverse("jobs:post_job")}?source=job_detail_post', follow=True)
        self.assertContains(signin, "It costs $99 and stays featured for 30 days")
        self.assertNotContains(self.client.get(reverse("account_login")), "It costs $99")

    def test_detail_page_routes_apply_through_counter(self):
        response = self.client.get(self.job.get_absolute_url())
        self.assertContains(response, reverse("jobs:job_apply_redirect", kwargs={"slug": self.job.slug}))
        self.assertContains(response, reverse("jobs:job_view_beacon", kwargs={"slug": self.job.slug}))

    def test_old_slug_redirects_permanently(self):
        JobSlugRedirect.objects.create(old_slug="program-manager-unknown-organization", job=self.job)
        response = self.client.get("/jobs/program-manager-unknown-organization/")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], self.job.get_absolute_url())


class FeaturedPlacementTests(EmployerTestBase):
    def _event(self, session_id="cs_feature"):
        return {"id": f"evt_{session_id}", "type": "checkout.session.completed", "data": {"object": {
            "id": session_id, "mode": "payment", "payment_status": "paid", "amount_total": 4900,
            "customer_details": {"email": "hr@climate.example"},
            "metadata": {"product": "feature", "job_id": str(self.job.pk)},
        }}}

    def test_feature_payment_extends_window_once_per_session(self):
        PaymentService.handle_webhook_event(self._event())
        PaymentService.handle_webhook_event(self._event())
        self.job.refresh_from_db()
        self.assertTrue(self.job.is_sponsored)
        self.assertEqual(JobFeaturePurchase.objects.count(), 1)
        self.assertEqual(JobFeaturePurchase.objects.get().purchaser_email, "hr@climate.example")
        self.assertFalse(self.job.is_paid)  # an imported job isn't turned into a paid posting

    def test_second_purchase_stacks(self):
        PaymentService.handle_webhook_event(self._event("cs_a"))
        PaymentService.handle_webhook_event(self._event("cs_b"))
        self.job.refresh_from_db()
        self.assertGreater(self.job.featured_until - timezone.now(), timedelta(days=59))

    def test_featured_job_is_pinned_and_labelled_on_first_page_only(self):
        Job.objects.filter(pk=self.job.pk).update(featured_until=timezone.now() + timedelta(days=5))
        for i in range(25):
            Job.objects.create(title=f"Other {i}", slug=f"other-{i}", organization=self.org, description=DESCRIPTION, quality_score=80)
        first = self.client.get(reverse("jobs:job_list"))
        self.assertEqual([j.pk for j in first.context["sponsored_jobs"]], [self.job.pk])
        self.assertContains(first, "★ Featured")
        second = self.client.get(reverse("jobs:job_list"), {"page": 2})
        self.assertEqual(second.context["sponsored_jobs"], [])

    def test_expired_feature_is_not_pinned(self):
        Job.objects.filter(pk=self.job.pk).update(featured_until=timezone.now() - timedelta(minutes=1))
        response = self.client.get(reverse("jobs:job_list"))
        self.assertEqual(response.context["sponsored_jobs"], [])

    @override_settings(STRIPE_SECRET_KEY="sk_test_example")
    @patch("jobs.services.payment_service.stripe.checkout.Session.create")
    def test_feature_page_starts_checkout(self, create):
        create.return_value = Mock(url="https://checkout.example/feature")
        page = self.client.get(reverse("jobs:feature_job", kwargs={"slug": self.job.slug}))
        self.assertContains(page, "Feature for $49")
        response = self.client.post(reverse("jobs:feature_job", kwargs={"slug": self.job.slug}), {"source": "report"})
        self.assertRedirects(response, "https://checkout.example/feature", fetch_redirect_response=False)
        kwargs = create.call_args.kwargs
        self.assertEqual(kwargs["metadata"]["product"], "feature")
        self.assertEqual(kwargs["line_items"][0]["price_data"]["unit_amount"], 4900)

    @override_settings(STRIPE_SECRET_KEY="sk_test_example")
    @patch("jobs.services.payment_service.stripe.checkout.Session.create")
    def test_feature_checkout_records_where_the_employer_heard_of_us(self, create):
        from jobs.models import EmployerFunnelEvent
        create.return_value = Mock(url="https://checkout.example/feature")
        url = reverse("jobs:feature_job", kwargs={"slug": self.job.slug})
        self.assertContains(self.client.get(url), "How did you hear about Remote Impact?")
        self.client.post(url, {"heard_from": "chatgpt"})
        self.assertEqual(create.call_args.kwargs["metadata"]["acquisition_heard_from"], "chatgpt")
        started = EmployerFunnelEvent.objects.filter(event=EmployerFunnelEvent.Event.CHECKOUT_STARTED).latest("pk")
        self.assertEqual(started.metadata["heard_from"], "chatgpt")
        self.client.post(url, {"heard_from": "<script>"})
        self.assertNotIn("acquisition_heard_from", create.call_args.kwargs["metadata"])


class EmployerReportTests(EmployerTestBase):
    def test_report_shows_stats_for_signed_link_only(self):
        JobDailyStat.objects.create(job=self.job, date=timezone.localdate(), views=12, apply_clicks=3)
        response = self.client.get(reverse("jobs:employer_report", kwargs={"token": report_token(self.org)}))
        self.assertContains(response, "Climate Org on Remote Impact")
        self.assertContains(response, "Program Manager")
        self.assertEqual(response.context["total_views"], 12)
        self.assertEqual(response.context["total_clicks"], 3)
        bad = self.client.get(reverse("jobs:employer_report", kwargs={"token": "forged:token"}))
        self.assertEqual(bad.status_code, 404)

    def test_landing_page_renders_prices(self):
        response = self.client.get(reverse("jobs:employers"))
        self.assertContains(response, "$99")
        self.assertContains(response, "$49")
        self.assertEqual(self.client.get("/employers/pricing/").status_code, 301)

    def test_where_to_post_compares_boards_fairly_with_a_checked_date(self):
        response = self.client.get(reverse("jobs:employers_where_to_post"))
        for text in ("Where to post a remote nonprofit or impact job", "Idealist", "$145 per job",
                     "80,000 Hours", "No listing fee", "Remote roles only", "$99 for 30 days",
                     "3 December 2026", "Remote Impact only lists remote roles, so it won't help you there"):
            self.assertContains(response, text)
        self.assertContains(self.client.get(reverse("jobs:employers")), reverse("jobs:employers_where_to_post"))
        self.assertIn("/employers/where-to-post/", self.client.get("/llms.txt").content.decode())

    def test_landing_page_tells_climate_and_ai_safety_employers_what_we_list(self):
        from django.core.cache import cache
        from jobs.models import Category
        cache.clear()
        self.job.category = Category.objects.create(name="Climate & Environment", slug="climate-environment")
        self.job.title = "Senior Software Engineer"
        self.job.save()
        response = self.client.get(reverse("jobs:employers"))
        self.assertEqual(response.context["areas"]["climate"]["engineering_roles"], 1)
        for text in ("Hiring in climate, AI safety or global health",
                     "Where should a climate tech company post a remote engineering job?",
                     "Where should an AI safety organization post a remote job?", "AI Safety Careers"):
            self.assertContains(response, text)
        self.assertIn("It currently lists 1 remote climate and clean-energy roles (1 of them engineering or data roles)",
                      self.client.get("/llms.txt").content.decode())

    def test_landing_page_answers_where_to_post_before_selling(self):
        response = self.client.get(reverse("jobs:employers"))
        self.assertContains(response, "Remote Impact is a job board for remote roles at nonprofits")
        self.assertContains(response, "Where should I post a remote nonprofit job?")
        self.assertContains(response, "Who is Remote Impact not right for?")


class PosterOrganizationTests(TestCase):
    def test_poster_cannot_take_over_an_owned_organization(self):
        owner = User.objects.create_user("owner", "owner@example.com", "pw-123456789")
        stranger = User.objects.create_user("stranger", "s@example.com", "pw-123456789")
        org = Organization.objects.create(name="Owned Org", website="https://owned.example", description="Real profile")
        org.members.add(owner)
        job = JobService.create_job({"title": "Role", "organization_name": "Owned Org", "organization_website": "https://evil.example",
                                     "organization_description": "Hijacked", "description": DESCRIPTION, "requirements": "Experience.", "location": "Remote"}, user=stranger)
        self.assertNotEqual(job.organization_id, org.pk)
        org.refresh_from_db()
        self.assertEqual(org.description, "Real profile")
        self.assertEqual(job.job_type, "full-time")

    def test_update_only_fills_missing_organization_fields(self):
        org = Organization.objects.create(name="Imported Org", website="https://imported.example", description="")
        job = Job.objects.create(title="Role", slug="role-imported-org", organization=org, description=DESCRIPTION)
        JobService.update_job(job, {"organization_name": "Imported Org", "organization_website": "https://evil.example",
                                    "organization_description": "Now described"})
        org.refresh_from_db()
        self.assertEqual(org.website, "https://imported.example")
        self.assertEqual(org.description, "Now described")


class PostJobViewCountingTests(TestCase):
    def setUp(self):
        from allauth.socialaccount.models import SocialApp
        from django.contrib.sites.models import Site
        from django.core.cache import cache
        cache.clear()
        for provider, provider_id in (("google", ""), ("openid_connect", "linkedin")):
            SocialApp.objects.create(provider=provider, provider_id=provider_id, name=provider, client_id="x", secret="y").sites.add(Site.objects.get_current())

    def test_bots_are_skipped_and_a_visitor_counts_once_a_day(self):
        from django.contrib.auth import get_user_model
        from jobs.models import EmployerFunnelEvent
        user = get_user_model().objects.create_user("emp", "emp@example.com", "pw")
        self.client.force_login(user)
        browser = {"HTTP_USER_AGENT": "Mozilla/5.0 (Macintosh) Safari/605"}
        self.client.get("/jobs/post/", HTTP_USER_AGENT="Googlebot/2.1")
        self.assertEqual(EmployerFunnelEvent.objects.filter(event="post_job_viewed").count(), 0)
        self.client.get("/jobs/post/?source=employers_hero", **browser)
        self.client.get("/jobs/post/", **browser)
        views = EmployerFunnelEvent.objects.filter(event="post_job_viewed")
        self.assertEqual(views.count(), 1)
        self.assertEqual(views.first().metadata["page"], "post")
        self.assertContains(self.client.get("/jobs/post/", **browser), "How did you hear about Remote Impact?")
