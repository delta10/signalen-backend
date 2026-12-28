# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
import logging
from functools import lru_cache

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from rest_framework.exceptions import ValidationError

from signals.apps.signals.models import Category

logger = logging.getLogger(__name__)

FALLBACK_CATEGORY = 'overig/overig'


@lru_cache(maxsize=1)
def _prepare_categories(rows):
    # Key the cache by the current rows so edits are visible on the next request.
    slugs = {}
    criteria = {}
    for parent_slug, slug, parent_name, name, description in rows:
        key = f'{parent_slug}/{slug}'.lower()
        slugs[key] = (parent_slug, slug)
        criteria[key] = f'{parent_name} > {name}. {description or ""}'.strip()

    if FALLBACK_CATEGORY not in slugs:
        raise ImproperlyConfigured('Decisions requires an active Overig / Overig category')
    return slugs, criteria


def _parse_decision(response: requests.Response) -> tuple[str, float]:
    answer = response.json()['answers']['category']
    choice = answer['choice']
    if answer['type'] != 'choice' or not isinstance(choice, str):
        raise ValueError('Invalid category decision')

    # The form uses the probability of the selected pair for both category levels.
    score = answer['probabilities'][choice]
    if type(score) not in (int, float) or not 0 <= score <= 1:
        raise ValueError('Invalid category probability')
    return choice.lower(), score


def predict(text: str) -> tuple[tuple[str, str], float]:
    if not isinstance(text, str) or not text.strip() or len(text) > 3000:
        raise ValidationError('A description of 1 to 3000 characters is required.')

    # Loading Category instances also fetches the service level for every row.
    rows = Category.objects.filter(is_active=True, parent__is_active=True).values_list(
        'parent__slug', 'slug', 'parent__name', 'name', 'description'
    )
    slugs, criteria = _prepare_categories(tuple(rows))

    question = {
        'type': 'choice',
        'instructions': f'Choose the best matching subcategory. If none matches, select {FALLBACK_CATEGORY}.',
        'criteria': criteria,
    }

    payload = {'state': text, 'questions': {'category': question}}
    if settings.LLM_MODEL:
        payload['model'] = settings.LLM_MODEL

    try:
        response = requests.post(
            settings.LLM_API_URL,
            headers={'Authorization': f'Bearer {settings.LLM_API_KEY}'},
            json=payload,
            timeout=(0.5, 2.5),
            allow_redirects=False,
        )
        if response.status_code == 200:
            choice, score = _parse_decision(response)
            return slugs[choice], score
        logger.warning('Category decision failed (HTTP %s)', response.status_code)
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.warning('Category decision failed (%s)', type(exc).__name__)

    return slugs[FALLBACK_CATEGORY], 0.0
