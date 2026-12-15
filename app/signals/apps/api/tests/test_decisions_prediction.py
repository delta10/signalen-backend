# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from unittest.mock import patch

import requests
from django.test import override_settings

from signals.apps.llm_prediction.models import LlmPrediction
from signals.apps.llm_prediction.tasks import predict_signal
from signals.apps.signals.factories import CategoryFactory, SignalFactory
from signals.test.utils import SignalsBaseApiTestCase


@override_settings(LLM_IS_DECISIONS=True, LLM_FOREGROUND_PREDICTION_ENABLED=True, BACKEND_URL='http://testserver')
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

    def test_active_choices_and_probability(self):
        CategoryFactory.create(parent__name='Street', name='inactive', is_active=False)
        url = f'{self.base}/street'
        self.assertEqual(self.predict(), {
            'hoofdrubriek': [[url], [0.87]],
            'subrubriek': [[f'{url}/sub_categories/lamp'], [0.87]],
        })
        choices = self.post.call_args.kwargs['json']['questions']['category']['criteria']
        self.assertIn('street/lamp', choices)
        self.assertNotIn('street/inactive', choices)

    def test_invalid_answer_or_timeout_falls_back_to_overig(self):
        fallback = [[f'{self.base}/overig/sub_categories/overig'], [0.0]]
        self.post.return_value.json.return_value = {'answers': {'category': {
            'type': 'choice', 'choice': 'unknown/slug', 'probabilities': {'unknown/slug': 0.99},
        }}}
        self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.return_value.json.return_value = {}
        self.assertEqual(self.predict()['subrubriek'], fallback)
        self.post.side_effect = requests.Timeout()
        self.assertEqual(self.predict()['subrubriek'], fallback)

    @override_settings(LLM_FOREGROUND_PREDICTION_ENABLED=False)
    def test_background_prediction_uses_decisions(self):
        signal = SignalFactory.create()
        predict_signal(signal.pk)
        prediction = LlmPrediction.objects.get(signal=signal)
        self.assertEqual(prediction.llm_predicted_category, 'street / lamp')
        self.assertEqual(self.post.call_args.kwargs['json']['state'], signal.text)

    @override_settings(LLM_IS_DECISIONS=False)
    @patch('signals.apps.llm_prediction.services.prediction.get_openai_client')
    def test_disabled_decisions_keeps_openai(self, client):
        create = client.return_value.chat.completions.create
        create.return_value.choices[0].message.content = '{"main_category":"Street","sub_category":"Lamp","text":"x"}'
        self.assertEqual(self.predict()['subrubriek'], [[f'{self.base}/street/sub_categories/lamp'], [1.0]])
        create.assert_called_once()
        self.post.assert_not_called()
