from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import patch

from django.template.loader import render_to_string
from django.test import TestCase, override_settings
from django.utils import timezone

from jobs.models import Job, Organization
from jobs.services.job_scout_service import JobScoutService as Scout
from jobs.services.scout_tiers import groups, tier_for_job
from jobs.services.scout_workflow import bounded_workflow, generate, plan_terms


class ScoutTierTests(TestCase):
    def test_persisted_warnings_stay_in_second_tier(self):
        for reasons in [['Check: salary not listed'], ['Location eligibility needs confirmation'],
                        ['Worth considering: review the differences below']]:
            self.assertEqual(tier_for_job(SimpleNamespace(scout_reasons=reasons)), 'consider')
        self.assertEqual(tier_for_job(SimpleNamespace(scout_reasons=['Uses Python'])), 'good')

    def test_close_matches_are_shown_as_also_found_after_exact_results(self):
        restored = SimpleNamespace(scout_reasons=['Relevant evidence: x', 'Close match, not exact: adjacent function', 'Check: salary not listed'])
        flagged = SimpleNamespace(scout_close_match=True, scout_reasons=[])
        exact = SimpleNamespace(scout_reasons=['Uses Python'])
        self.assertEqual(tier_for_job(restored), 'also')
        tiers = groups([flagged, exact, restored])
        self.assertEqual([tier['key'] for tier in tiers], ['good', 'consider', 'also'])
        self.assertEqual(tiers[2]['heading'], 'We also found these')
        self.assertEqual(tiers[2]['jobs'], [flagged, restored])

    def test_email_lists_close_matches_under_we_also_found_these(self):
        job = SimpleNamespace(title='Finance Associate', organization=SimpleNamespace(name='Test'), location='Remote (US)',
                              salary_min=None, salary_max=None, salary_currency='USD', raw_data={},
                              scout_reasons=['Close match, not exact: finance rather than bookkeeping'],
                              get_job_type_display='Part time', alert_email_url='https://remoteimpact.org/jobs/test/')
        text = render_to_string('emails/job_alert.txt', {'jobs': [job], 'job_count': 1, 'user': SimpleNamespace(first_name='')})
        self.assertIn('We also found these', text)
        self.assertIn('finance rather than bookkeeping', text)
        self.assertNotIn('Worth considering', text)

    def test_groups_keep_exact_results_separate_from_unknown_eligibility(self):
        exact = SimpleNamespace(scout_reasons=['Uses Python'])
        unknown = SimpleNamespace(scout_needs_confirmation=True)
        tiers = groups([unknown, exact])
        self.assertEqual(tiers[0]['jobs'], [exact])
        self.assertEqual(tiers[1]['jobs'], [unknown])

    @override_settings(DEEPSEEK_API_KEY='test', DEEPSEEK_MODEL='test')
    @patch('jobs.services.ai.AIClient')
    def test_planning_reserves_two_provider_calls_for_review(self, client):
        with bounded_workflow({}):
            generate('interpret')
            generate('plan')
            diagnostics = {}
            self.assertEqual(plan_terms({'intent_text': 'unique tier budget test'}, diagnostics, retry=True), [])
            self.assertEqual(diagnostics['refinement'], 'reserved_for_review')
            generate('evidence')
            generate('alternatives')
        self.assertEqual(client.return_value.generate.call_count, 4)

    def test_initial_search_includes_older_still_available_jobs_but_not_closed(self):
        org = Organization.objects.create(name='Fresh source', slug='fresh-source')
        old = Job.objects.create(title='Software Engineer', slug='old-available-engineer', organization=org, source=Job.Source.MANUAL,
                                 posted_at=timezone.now()-timedelta(days=60), last_seen_at=timezone.now())
        closed = Job.objects.create(title='Closed Engineer', slug='closed-engineer', organization=org, source=Job.Source.MANUAL, is_active=False)
        def ranked(qs, *args, **kwargs):
            self.assertIn(old.pk, qs.values_list('pk', flat=True))
            self.assertNotIn(closed.pk, qs.values_list('pk', flat=True))
            return [], []
        with patch.object(Scout, 'parse_intent', return_value={}), patch.object(Scout, '_rank_candidates', side_effect=ranked), \
             patch('jobs.services.scout_close_matches.close_matches', return_value=[]):
            Scout.search_intent('software engineer')

    def test_recurring_search_keeps_last_sent_cutoff(self):
        alert = SimpleNamespace(last_sent_at=timezone.now())
        with patch.object(Scout, 'preferences_for_alert', return_value={}), patch.object(Scout, 'get_matches_for_preferences', return_value=[]) as match:
            Scout.get_matches(alert)
        self.assertFalse(match.call_args.args[0]['_scout_current_inventory'])
        self.assertEqual(match.call_args.kwargs['since'], alert.last_sent_at)

    def test_email_never_calls_unknown_salary_a_strong_match(self):
        job = SimpleNamespace(title='Policy Analyst', organization=SimpleNamespace(name='Test'),
                              location='Europe', salary_min=None, salary_max=None, salary_currency='USD', raw_data={}, scout_reasons=['Check: salary not listed'],
                              get_job_type_display='Full time', alert_email_url='https://remoteimpact.org/jobs/test/')
        text = render_to_string('emails/job_alert.txt', {'jobs':[job], 'job_count':1, 'user':SimpleNamespace(first_name='')})
        self.assertIn('Worth considering', text)
        self.assertNotIn('strong job match', text)
        self.assertNotIn('\nGood matches\n', text)

    def test_alternative_search_preserves_unresolved_constraints_and_required_skills(self):
        from jobs.services.scout_close_matches import loose_preferences
        prefs = {'titles': ['software engineer'], 'required_skills': ['python'],
                 'unresolved_constraints': ['ambiguous timezone'], 'locations': ['Europe'],
                 'exclude_keywords': ['internship'], 'min_salary': 70000}
        loose = loose_preferences(prefs)
        for key in ['required_skills', 'unresolved_constraints', 'locations', 'exclude_keywords', 'min_salary']:
            self.assertEqual(loose[key], prefs[key])

    def test_close_matches_may_come_from_another_sector(self):
        from jobs.models import Category
        from jobs.services.scout_close_matches import loose_preferences
        self.assertNotIn('required_category_slugs', loose_preferences({'required_category_slugs': ['animal-welfare'], 'category_match_mode': 'any'}))
        sector = sorted(Scout.HARD_CATEGORY_SLUGS)[0]
        inside = Category.objects.create(slug=sector, name='Inside')
        outside = Category.objects.create(slug='operations', name='Operations')
        org = Organization.objects.create(name='Sector source', slug='sector-source')
        other = Job.objects.create(title='HR Associate', slug='hr-associate-other-sector', organization=org, category=outside,
                                   source=Job.Source.MANUAL, posted_at=timezone.now(), last_seen_at=timezone.now())
        Job.objects.create(title='Program Officer', slug='program-officer-in-sector', organization=org, category=inside,
                           source=Job.Source.MANUAL, posted_at=timezone.now(), last_seen_at=timezone.now())
        seen = {}
        def close(qs, *args, **kwargs):
            seen['ids'] = set(qs.values_list('pk', flat=True))
            return []
        prefs = {'intent_text': 'Jobs in this sector, focus on HR', 'required_category_slugs': [sector], 'category_slugs': [sector],
                 '_scout_current_inventory': True}
        with patch('jobs.services.scout_close_matches.close_matches', side_effect=close):
            Scout.get_matches_for_preferences(prefs)
        self.assertIn(other.pk, seen['ids'])

    def test_close_match_shortlist_prefers_the_requests_own_phrases(self):
        from jobs.services.scout_close_matches import phrase_ranked
        jobs = [SimpleNamespace(pk=1, title='Executive Director', description='Lead the organization.', requirements='', raw_data={}),
                SimpleNamespace(pk=2, title='HR Business Partner', description='Partner with managers on human resources.', requirements='', raw_data={}),
                SimpleNamespace(pk=3, title='Data Engineer', description='Build pipelines.', requirements='', raw_data={})]
        ranked = phrase_ranked(jobs, ['executive compensation', 'human resources', 'hr', 'focus'])
        self.assertEqual([job.pk for job in ranked], [2])

    def test_open_ended_applications_are_never_inserted_to_fill_either_tier(self):
        from jobs.services.scout_constraints import evaluate_job
        for title in ['Software Engineer "Spontaneous Application"', 'Spontaneous application', 'General application']:
            job = SimpleNamespace(title=title)
            for relaxed in [False, True]:
                self.assertEqual(evaluate_job(job, {}, relaxed=relaxed).reason, 'not_job_opening')

    def test_policy_request_does_not_turn_science_work_into_an_alternative(self):
        from jobs.services.scout_evidence import role_conflict
        prefs = Scout._fallback_parse('Remote climate policy roles in Europe, mid-level, no internships.')
        job = SimpleNamespace(title='Program Scientist, Arctic Stabilization Initiative')
        self.assertTrue(role_conflict(job, prefs, 'Climate research funding and scientific programme management.'))


class InformationalCaveatTierTests(TestCase):
    """Details to confirm on an exact fit do not demote it; doubts about the request still do."""

    def job(self, caveats, score=60, reasons=None, **extra):
        from jobs.services.scout_constraints import CAVEAT_TEXT
        return SimpleNamespace(scout_caveats=caveats, scout_score=score, scout_needs_confirmation=bool(caveats),
                               scout_reasons=reasons if reasons is not None else
                               ['Relevant evidence: x', *[CAVEAT_TEXT[c] for c in caveats]], **extra)

    def test_exact_fit_with_only_details_to_confirm_is_a_good_match(self):
        for caveats in (['location_required'], ['listing_age'],
                        ['location_required', 'listing_age']):
            with self.subTest(caveats=caveats):
                self.assertEqual(tier_for_job(self.job(caveats)), 'good')

    def test_restored_delivery_with_only_details_to_confirm_is_a_good_match(self):
        restored = SimpleNamespace(scout_score=60, scout_reasons=[
            'Relevant evidence: x', 'Location restricted to United States; confirm eligibility',
            'Check: confirm you meet the listing’s hiring-location requirements'])
        self.assertEqual(tier_for_job(restored), 'good')

    def test_low_scoring_fit_with_details_to_confirm_stays_worth_considering(self):
        self.assertEqual(tier_for_job(self.job(['location_required'], score=27)), 'consider')

    def test_doubts_about_the_request_still_mean_worth_considering(self):
        for caveats in (['partial_fit'], ['location_required', 'partial_fit'], ['location_unconfirmed'],
                        ['remote_policy_unconfirmed'], ['worldwide_location_fallback'], ['salary_unlisted'], ['review_seniority'], ['listing_age', 'review_remote']):
            with self.subTest(caveats=caveats):
                self.assertEqual(tier_for_job(self.job(caveats)), 'consider')

    def test_experience_warning_alongside_details_to_confirm_stays_worth_considering(self):
        from jobs.services.scout_constraints import CAVEAT_TEXT
        job = self.job(['listing_age'], reasons=['Relevant evidence: x', 'Required nonprofit experience is not established by your brief',
                                                 CAVEAT_TEXT['listing_age']])
        self.assertEqual(tier_for_job(job), 'consider')

    def test_unexplained_confirmation_flag_stays_worth_considering(self):
        self.assertEqual(tier_for_job(SimpleNamespace(scout_needs_confirmation=True, scout_score=90, scout_reasons=[])), 'consider')
