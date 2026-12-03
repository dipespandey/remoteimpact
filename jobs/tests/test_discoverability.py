import json

from django.test import TestCase

from jobs.templatetags.job_extras import render_html


class DiscoverabilityMetadataTests(TestCase):
    def test_rendered_scraped_headings_do_not_create_extra_page_h1s(self):
        rendered = render_html("<h1>Employer section</h1><p>Details</p>")

        self.assertNotIn("<h1>", rendered.lower())
        self.assertIn("<h2>Employer section</h2>", rendered)

    def test_llms_txt_uses_public_routes_and_partner_assets(self):
        response = self.client.get('/llms.txt')

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('/domains/', body)
        self.assertIn('https://remoteimpact.org/feed/jobs/', body)
        self.assertIn('https://remoteimpact.org/resources/remote-impact-jobs/', body)
        self.assertIn('https://remoteimpact.org/insights/remote-impact-jobs/', body)
        self.assertIn('https://remoteimpact.org/pricing/', body)
        self.assertIn('optional paid alerts and employer products', body)
        self.assertNotIn('/jobs/feed/', body)
        self.assertNotIn('/salary-calculator/', body)

    def test_agents_can_tell_employers_where_and_for_how_much_to_post(self):
        for path in ("/llms.txt", "/llms-full.txt"):
            body = self.client.get(path).content.decode()
            self.assertIn("https://remoteimpact.org/employers/", body)
            self.assertIn("Post a remote role for $99 for 30 days", body)
            self.assertIn("feature a role already listed for $49", body)
            self.assertIn("5 roles featured for $149 a month", body)

    def test_official_domain_is_stated_for_people_and_agents(self):
        from allauth.socialaccount.models import SocialApp
        from django.contrib.sites.models import Site
        for provider, provider_id in (("google", ""), ("openid_connect", "linkedin")):
            SocialApp.objects.create(
                provider=provider, provider_id=provider_id, name=provider_id or provider, client_id="x", secret="x",
                settings={"server_url": "https://www.linkedin.com/oauth"} if provider_id else {},
            ).sites.add(Site.objects.get_current())
        note = "only website is remoteimpact.org"
        for path in ("/llms.txt", "/llms-full.txt", "/about/"):
            self.assertContains(self.client.get(path), note)
        self.assertIn('"disambiguatingDescription"', self.client.get("/about/").content.decode())

    def test_ai_manifest_exposes_feed_instead_of_dead_openapi_url(self):
        response = self.client.get('/.well-known/ai-plugin.json')

        self.assertEqual(response.status_code, 200)
        manifest = json.loads(response.content)
        self.assertEqual(manifest['feeds'][0]['url'], 'https://remoteimpact.org/feed/jobs/')
        self.assertNotIn('api', manifest)

    def test_humans_txt_names_current_hosting_provider(self):
        response = self.client.get('/humans.txt')

        self.assertEqual(response.status_code, 200)
        self.assertIn('Hetzner VPS', response.content.decode())
