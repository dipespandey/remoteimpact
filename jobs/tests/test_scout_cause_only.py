"""A request that names only a cause has no job function for a listing to be "related work" to."""
import json
from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings

from jobs.services.scout_constraints import extract_constraints
from jobs.services.scout_reranker import rerank
from jobs.services.scout_verification import cause_only_request


def prefs(text, categories, **extra):
    return {**extract_constraints(text), 'titles': [], 'skills': [], 'category_slugs': categories, **extra}


class CauseOnlyRequestTests(SimpleTestCase):
    def test_cause_sector_place_or_level_alone_is_cause_only(self):
        for text, categories in [('Remote climate & environment jobs.', ['climate-environment']),
                                 ('Remote transportation jobs.', ['transportation']),
                                 ('Remote nuclear security jobs.', ['nuclear-security']),
                                 ('Remote ai safety & governance jobs.', ['ai-safety']),
                                 ('Remote impact jobs in climate and social good', ['climate-environment']),
                                 ('Senior animal welfare roles in Europe', ['animal-welfare'])]:
            with self.subTest(text=text):
                self.assertTrue(cause_only_request(prefs(text, categories)))

    def test_any_named_kind_of_work_is_not_cause_only(self):
        cases = [prefs('Remote effective altruism jobs. Focus on Human Resources.', ['effective-altruism']),
                 prefs('Remote ai safety & governance jobs. Focus on operations.', ['ai-safety', 'operations']),
                 prefs('Remote Australia Engagement Lead roles similar to this one', ['other']),
                 prefs('Remote animal welfare jobs. Focus on Project Manager.', ['animal-welfare'], titles=['Project Manager']),
                 prefs('marketing roles in climate', ['climate-environment', 'communications'], skills=['marketing']),
                 prefs('Remote jobs I can do from anywhere', [])]
        for case in cases:
            with self.subTest(text=case['intent_text']):
                self.assertFalse(cause_only_request(case))


class CauseOnlyReviewTests(SimpleTestCase):
    @override_settings(SCOUT_RERANK_ENABLED=True, DEEPSEEK_API_KEY='mock-only')
    @patch('jobs.services.ai.AIClient.generate')
    def test_reviewer_fit_two_is_not_related_work_for_a_cause_only_request(self, generate):
        from jobs.services.scout_tiers import tier_for_job
        generate.return_value = json.dumps({'decisions': [{'id': 1, 'relevant': True, 'fit': 2, 'checks': {
            'function': ['confirmed', 'description', 'Model grid flexibility for utility decarbonisation'],
            'remote': ['confirmed', 'location', 'Remote worldwide']}}]})
        def listing(text):
            return SimpleNamespace(pk=1, title='Energy Analyst', description=text, requirements='', location='Remote worldwide',
                                   country='Worldwide', salary_min=None, salary_max=None, salary_currency='USD', raw_data={},
                                   scout_reasons=[], scout_score=60, job_type='full-time', experience_level='')
        cause = prefs('Remote climate & environment jobs.', ['climate-environment'])
        job = listing('Model grid flexibility for utility decarbonisation.')
        [picked] = rerank([job], cause, [job], {})
        self.assertNotIn('partial_fit', picked.scout_caveats)
        self.assertEqual(tier_for_job(picked), 'good')
        function = prefs('Remote energy analyst jobs.', ['energy'], titles=['energy analyst'])
        other = listing('Model grid flexibility for utility decarbonisation. Variant.')
        [picked] = rerank([other], function, [other], {})
        self.assertIn('partial_fit', picked.scout_caveats)
