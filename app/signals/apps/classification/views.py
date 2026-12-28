# SPDX-License-Identifier: MPL-2.0
# Copyright (C) 2019 - 2023 Gemeente Amsterdam
import functools
import logging

from django.core.exceptions import ValidationError as DjangoCoreValidationError
from drf_spectacular.utils import extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.reverse import reverse
from rest_framework.views import APIView

from signals.apps.api.ml_tool import decisions
from signals.apps.api.ml_tool.client import MLToolClient
from signals.apps.signals.models import Category
import pickle

from rest_framework import status

from signals.apps.classification.models import Classifier, PredictionSettings


@functools.lru_cache(maxsize=2)
def _load_models(classifier_pk):
    classifier = Classifier.objects.get(pk=classifier_pk)
    main_model = pickle.load(classifier.main_model)
    sub_model = pickle.load(classifier.sub_model)
    return main_model, sub_model


@extend_schema(exclude=True)
class MlPredictCategoryView(APIView):
    ml_tool_client = MLToolClient()

    @functools.cached_property
    def default_category_url(self):
        category = Category.objects.select_related('parent').get(slug__iexact='overig', parent__slug__iexact='overig')
        return category.get_absolute_url(request=self.request)

    def get_prediction_old_ml_proxy(self, request):
        # Default empty response
        data = {'hoofdrubriek': [], 'subrubriek': []}

        try:
            response = self.ml_tool_client.predict(text=request.data['text'])
        except DjangoCoreValidationError as e:
            raise ValidationError(e.message, e.code)
        else:
            if response.status_code == 200:
                response_data = response.json()

                for key in data.keys():
                    try:
                        category = Category.objects.get_from_url(url=response_data[key][0][0])
                    except Category.DoesNotExist:
                        category_url = self.default_category_url
                    else:
                        category_url = category.get_absolute_url(request=request)

                    data[key].append([category_url])
                    data[key].append([response_data[key][1][0]])

        return Response(data)

    def get_prediction_new_ml_proxy(self, request, classifier):
        try:
            main_model, sub_model = _load_models(classifier.pk)

            text = request.data['text']

            # Get prediction and probability for the main model
            main_prediction = main_model.predict([text])[0]
            main_proba = main_model.predict_proba([text])[0]
            main_index = list(main_model.classes_).index(main_prediction)
            main_prob = main_proba[main_index]

            # Get prediction and probability for the sub model
            mainsub_prediction = sub_model.predict([text])[0]
            sub_proba = sub_model.predict_proba([text])[0]
            sub_prediction = mainsub_prediction.split('|')[1]
            sub_index = list(sub_model.classes_).index(mainsub_prediction)
            sub_prob = sub_proba[sub_index]

            active_categories = Category.objects.filter(is_active=True)

            try:
                predicted_main_category = active_categories.get(slug=main_prediction, parent__isnull=True)
            except Category.DoesNotExist:
                predicted_main_category = active_categories.get(slug='overig', parent__isnull=True)

            try:
                predicted_sub_category = active_categories.get(slug=sub_prediction, parent__isnull=False, parent__slug=main_prediction)
            except Category.DoesNotExist:
                try:
                    predicted_sub_category = active_categories.get(slug=f'overig-{main_prediction}', parent__isnull=False, parent__slug=main_prediction)
                except Category.DoesNotExist:
                    predicted_sub_category = active_categories.get(slug='overig', parent__isnull=False, parent__slug='overig')

            data = {
                'hoofdrubriek': [
                    [predicted_main_category.get_absolute_url(request)],
                    [main_prob],
                ],
                'subrubriek': [
                    [predicted_sub_category.get_absolute_url(request)],
                    [sub_prob]
                ]
            }
        except Exception as e:
            logging.error(e)
            return Response('Predicting sub and main category went wrong', content_type='application/json', status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        else:
            return Response(status=status.HTTP_200_OK, data=data)

    def post(self, request, *args, **kwargs):
        if PredictionSettings.decisions_enabled():
            text = request.data.get('text', '') if isinstance(request.data, dict) else ''
            (parent_slug, slug), score = decisions.predict(text)
            main_url = reverse('public-maincategory-detail', args=[parent_slug], request=request)
            sub_url = reverse('public-subcategory-detail', args=[parent_slug, slug], request=request)
            return Response({
                'hoofdrubriek': [[main_url], [score]],
                'subrubriek': [[sub_url], [score]],
            })

        try:
            classifier = Classifier.objects.get(is_active=True)
            return self.get_prediction_new_ml_proxy(request, classifier)
        except Classifier.DoesNotExist:
            return self.get_prediction_old_ml_proxy(request)




