# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from unittest.mock import patch

import requests
from django.core.exceptions import ImproperlyConfigured
from django.test import override_settings
from rest_framework.response import Response

from signals.apps.classification.models import Classifier
from signals.apps.signals.factories import CategoryFactory
from signals.apps.signals.models import Category
from signals.test.utils import SignalsBaseApiTestCase


@override_settings(LLM_API_URL='https://provider.example/decisions', LLM_MODEL=None)
class TestDecisionsPrediction(SignalsBaseApiTestCase):
    base = 'http://testserver/signals/v1/public/terms/categories'

    def setUp(self):
        CategoryFactory.create(parent__name='Street', name='lamp')
        self.post = self.enterContext(patch('signals.apps.api.ml_tool.decisions.requests.post'))
        self.post.return_value.status_code = 200
        self.post.return_value.json.return_value = {'answers': {'category': {
            'type': 'choice', 'choice': 'street/lamp', 'probabilities': {'street/lamp': 0.87}, 'confidence': 0.66,
        }}}

    def predict(self):
        response = self.client.post('/signals/category/prediction', {'text': 'Broken streetlight'}, format='json')
        self.assertEqual(response.status_code, 200)
        return response.json()

    @property
    def criteria(self):
        return self.post.call_args.kwargs['json']['questions']['category']['criteria']

    def test_active_choices_and_probability(self):
        CategoryFactory.create(parent__name='Street', name='inactive', is_active=False)
        url = f'{self.base}/street'
        with self.assertNumQueries(1):
            prediction = self.predict()
        self.assertEqual(prediction, {
            'hoofdrubriek': [[url], [0.87]],
            'subrubriek': [[f'{url}/sub_categories/lamp'], [0.87]],
        })
        self.assertNotIn('model', self.post.call_args.kwargs['json'])
        self.assertIn('street/lamp', self.criteria)
        self.assertNotIn('street/inactive', self.criteria)

    @override_settings(LLM_MODEL='local')
    def test_category_edits_apply_on_next_request(self):
        self.predict()
        self.assertEqual(self.post.call_args.kwargs['json']['model'], 'local')
        Category.objects.filter(slug='lamp').update(description='Street lighting')
        self.predict()
        self.assertEqual(self.criteria['street/lamp'], 'Street > lamp. Street lighting')

        Category.objects.filter(slug='street').update(is_active=False)
        self.assertEqual(self.predict()['subrubriek'], [[f'{self.base}/overig/sub_categories/overig'], [0.0]])
        self.assertNotIn('street/lamp', self.criteria)

    def test_http_error_uses_original_overig_slugs_without_exposing_response(self):
        Category.objects.filter(slug='overig').update(slug='Overig')
        self.post.return_value.status_code = 503
        self.post.return_value.text = 'private provider error'
        with self.assertLogs('signals.apps.api.ml_tool.decisions', level='WARNING') as logs:
            prediction = self.predict()
        self.assertIn('overig/overig', self.criteria)
        self.assertEqual(prediction['subrubriek'], [[f'{self.base}/Overig/sub_categories/Overig'], [0.0]])
        self.post.return_value.json.assert_not_called()
        self.assertIn('HTTP 503', logs.output[0])
        self.assertNotIn('private provider error', str(logs.output))

    def test_inactive_overig_skips_provider(self):
        Category.objects.filter(slug='overig').update(is_active=False)
        with self.assertRaises(ImproperlyConfigured):
            self.predict()
        self.post.assert_not_called()

    def test_invalid_answer_or_timeout_falls_back_to_overig(self):
        fallback = [[f'{self.base}/overig/sub_categories/overig'], [0.0]]
        for choice, score in [('unknown/slug', 0.99), (None, 0.8), ('street/lamp', True), ('street/lamp', 1.1)]:
            self.post.return_value.json.return_value = {'answers': {'category': {
                'type': 'choice', 'choice': choice, 'probabilities': {choice: score},
            }}}
            self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.return_value.json.return_value = {}
        self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.side_effect = requests.Timeout()
        self.assertEqual(self.predict()['subrubriek'], fallback)

    def test_missing_text_skips_provider(self):
        for body in ({}, []):
            response = self.client.post('/signals/category/prediction', body, format='json')
            self.assertEqual(response.status_code, 400)
        self.post.assert_not_called()

    @override_settings(LLM_API_URL='')
    @patch('signals.apps.classification.views.MlPredictCategoryView.get_prediction_new_ml_proxy')
    def test_decisions_disabled_keeps_active_classifier(self, predict):
        Classifier.objects.create(name='Local', is_active=True)
        predict.return_value = Response({'source': 'classifier'})
        with self.assertNumQueries(1):  # Only the active classifier lookup.
            self.assertEqual(self.predict(), {'source': 'classifier'})
        self.post.assert_not_called()

    @override_settings(LLM_API_URL=None)
    @patch('signals.apps.classification.views.MlPredictCategoryView.ml_tool_client.predict')
    def test_decisions_disabled_keeps_legacy_proxy(self, predict):
        Category.objects.filter(slug='overig').update(slug='Overig')
        unknown = [[f'{self.base}/unknown'], [0.2]]
        predict.return_value.status_code = 200
        predict.return_value.json.return_value = {'hoofdrubriek': unknown, 'subrubriek': unknown}
        self.assertEqual(self.predict()['subrubriek'], [[f'{self.base}/Overig/sub_categories/Overig'], [0.2]])
        self.post.assert_not_called()
