# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2026 Delta10 B.V.
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models


class PredictionSettings(models.Model):
    use_decisions = models.BooleanField('AI classificatie', default=False)

    class Meta:
        verbose_name = verbose_name_plural = 'Categorievoorspelling'
        constraints = [models.CheckConstraint(condition=models.Q(id=1), name='single_prediction_settings')]

    def clean(self) -> None:
        if self.use_decisions and not settings.LLM_API_URL:
            raise ValidationError({'use_decisions': 'Stel eerst LLM_API_URL in om Decisions te gebruiken.'})

    @classmethod
    def decisions_enabled(cls) -> bool:
        return bool(settings.LLM_API_URL) and cls.objects.filter(use_decisions=True).exists()
