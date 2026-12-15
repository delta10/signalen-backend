# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
import logging

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from signals.apps.llm_prediction.models import LlmResponse
from signals.apps.signals.models import Category

logger = logging.getLogger(__name__)

FALLBACK_CATEGORY = 'overig/overig'


class DecisionResponse(LlmResponse):
    score: float


def predict(text: str) -> DecisionResponse:
    if not isinstance(text, str) or not text.strip() or len(text) > 3000:
        raise ValidationError('A description of 1 to 3000 characters is required.')

    active_categories = Category.objects.select_related('parent').filter(
        is_active=True, parent__is_active=True
    )
    choices = {
        f'{category.parent.slug}/{category.slug}': (
            f'{category.parent.name} > {category.name}. {category.description or ""}'.strip()
        )
        for category in active_categories
    }
    if FALLBACK_CATEGORY not in choices:
        raise ImproperlyConfigured('Decisions requires an active Overig / Overig category')

    question = {
        'type': 'choice',
        'instructions': f'Choose the best matching subcategory. If none matches, select {FALLBACK_CATEGORY}.',
        'criteria': choices,
    }

    try:
        response = requests.post(
            settings.LLM_API_URL,
            headers={'Authorization': f'Bearer {settings.LLM_API_KEY}'},
            json={'model': settings.LLM_MODEL, 'state': text, 'questions': {'category': question}},
            timeout=(0.5, 30),  # TODO: lower to normal (2.5s) once inference is faster.
            allow_redirects=False,
        )
        if response.status_code != 200:
            raise requests.HTTPError(response=response)

        answer = response.json()['answers']['category']
        choice = answer['choice']
        # The form uses the probability of the selected pair for both category levels.
        score = answer['probabilities'][choice]
        if (
            answer['type'] != 'choice'
            or choice not in choices
            or type(score) not in (int, float)
            or not 0 <= score <= 1
        ):
            raise ValueError('Invalid category decision')
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        reason = type(exc).__name__
        if isinstance(exc, requests.HTTPError) and exc.response is not None:
            reason = f'HTTP {exc.response.status_code}'
        logger.warning('Category decision failed (%s)', reason)
        choice, score = FALLBACK_CATEGORY, 0.0

    main_slug, sub_slug = choice.split('/')
    return DecisionResponse(main_category=main_slug, sub_category=sub_slug, text=text, score=score)
