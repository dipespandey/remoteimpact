from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory, TestCase

from allauth.account.signals import user_signed_up

from jobs.models import ConsumerFunnelEvent
from jobs.middleware import AcquisitionAttributionMiddleware


class AcquisitionAttributionTests(TestCase):
    def test_new_campaign_replaces_old_labels_and_internal_entry_point(self):
        for source in ("new-partner", "old-partner"):
            with self.subTest(source=source):
                request = RequestFactory().get("/jobs/", {"utm_source": source})
                request.session = SessionStore()
                request.session[AcquisitionAttributionMiddleware.SESSION_KEY] = {
                    "utm_source": "old-partner", "utm_medium": "referral",
                    "utm_campaign": "old-launch", "source": "pricing_free",
                }
                AcquisitionAttributionMiddleware(lambda req: None)(request)
                self.assertEqual(request.session[AcquisitionAttributionMiddleware.SESSION_KEY],
                                 {"utm_source": source})

    def test_internal_navigation_preserves_campaign_and_partial_utms_do_not_mix(self):
        request = RequestFactory().get("/alerts/", {"source": "job_detail"})
        request.session = SessionStore()
        original = {"utm_source": "partner", "utm_campaign": "launch"}
        request.session[AcquisitionAttributionMiddleware.SESSION_KEY] = original
        AcquisitionAttributionMiddleware(lambda req: None)(request)
        expected = {**original, "source": "job_detail"}
        self.assertEqual(request.session[AcquisitionAttributionMiddleware.SESSION_KEY], expected)
        request.GET = RequestFactory().get("/jobs/", {"utm_campaign": "unidentified"}).GET
        AcquisitionAttributionMiddleware(lambda req: None)(request)
        self.assertEqual(request.session[AcquisitionAttributionMiddleware.SESSION_KEY], expected)

    def test_campaign_parameters_are_kept_in_session(self):
        request = RequestFactory().get(
            "/jobs/",
            {
                "utm_source": "remote-list",
                "utm_medium": "referral",
                "utm_campaign": "partner-listings",
            },
        )
        request.session = SessionStore()
        response = AcquisitionAttributionMiddleware(lambda req: None)(request)

        self.assertIsNone(response)
        self.assertEqual(
            request.session[AcquisitionAttributionMiddleware.SESSION_KEY],
            {
                "utm_source": "remote-list",
                "utm_medium": "referral",
                "utm_campaign": "partner-listings",
            },
        )

    def test_signup_event_receives_campaign_context(self):
        user = get_user_model().objects.create_user(
            username="attribution-user",
            email="attribution@example.com",
            password="password",
        )
        request = RequestFactory().get("/accounts/signup/")
        request.session = SessionStore()
        request.session[AcquisitionAttributionMiddleware.SESSION_KEY] = {
            "utm_source": "awesome-job-boards",
            "utm_medium": "referral",
            "utm_campaign": "community-lists",
        }

        user_signed_up.send(sender=type(user), request=request, user=user)

        event = ConsumerFunnelEvent.objects.get(
            dedupe_key=f"account-created:{user.pk}"
        )
        self.assertEqual(event.metadata["utm_source"], "awesome-job-boards")
        self.assertEqual(event.metadata["utm_medium"], "referral")
        self.assertEqual(event.metadata["utm_campaign"], "community-lists")


class SignupPageAttributionTests(TestCase):
    def visit(self, path, session, **extra):
        from django.contrib.auth.models import AnonymousUser
        request = RequestFactory().get(path, **extra)
        request.session = session
        request.user = AnonymousUser()
        AcquisitionAttributionMiddleware(lambda req: None)(request)
        return session.get(AcquisitionAttributionMiddleware.SIGNUP_PAGE_KEY)

    def test_records_the_page_a_visitor_left_to_sign_up(self):
        session = SessionStore()
        self.assertIsNone(self.visit("/jobs/", session, HTTP_REFERER="http://testserver/pricing/"))
        self.assertEqual(self.visit("/accounts/login/", session, HTTP_REFERER="http://testserver/jobs/program-lead-example/"),
                         "jobs:job_detail")
        # The Google button on the login page keeps the page they came from.
        self.assertEqual(self.visit("/accounts/google/login/", session, HTTP_REFERER="http://testserver/accounts/login/"),
                         "jobs:job_detail")

    def test_falls_back_to_next_and_ignores_other_sites(self):
        session = SessionStore()
        self.assertEqual(self.visit("/accounts/login/?next=/pricing/", session, HTTP_REFERER="https://chatgpt.com/c/abc"),
                         "jobs:public_pricing")
        self.assertIsNone(self.visit("/accounts/signup/?next=//evil.example/", SessionStore()))

    def test_signup_event_records_the_page_without_a_campaign(self):
        user = get_user_model().objects.create_user(username="page-user", email="page@example.com", password="password")
        request = RequestFactory().get("/accounts/signup/")
        request.session = SessionStore()
        request.session[AcquisitionAttributionMiddleware.SIGNUP_PAGE_KEY] = "jobs:job_detail"

        user_signed_up.send(sender=type(user), request=request, user=user)

        event = ConsumerFunnelEvent.objects.get(dedupe_key=f"account-created:{user.pk}")
        self.assertEqual(event.metadata["signup_from"], "jobs:job_detail")

    def test_email_signup_through_the_site_records_the_page(self):
        from allauth.socialaccount.models import SocialApp
        from django.contrib.sites.models import Site
        for provider, provider_id in (("google", ""), ("openid_connect", "linkedin")):
            SocialApp.objects.create(provider=provider, provider_id=provider_id, name=provider,
                                     client_id="x", secret="y").sites.add(Site.objects.get_current())
        self.client.get("/accounts/signup/", HTTP_REFERER="http://testserver/pricing/")
        self.client.post("/accounts/signup/", {"email": "reader@example.org", "password1": "a-long-Password-77"})
        user = get_user_model().objects.get(email="reader@example.org")
        event = ConsumerFunnelEvent.objects.get(dedupe_key=f"account-created:{user.pk}")
        self.assertEqual(event.metadata["signup_from"], "jobs:public_pricing")
