import calendar
from datetime import date

from rest_framework import serializers

from . import models


CATEGORY_MODELS = {
    "countries": models.Country,
    "ethnicities": models.Ethnicity,
    "payment-terms": models.PaymentTerms,
    "ad-formats": models.AdsFormats,
    "metrics": models.Metrics,
    "media-type-super-categories": models.MediaTypeSuperCategory,
    "media-type-categories": models.MediaTypeCategory,
    "media-type-sub-categories": models.MediaTypeSubCategory,
    "teams": models.Teams,
    "roles": models.Roles,
    "modes-of-payment": models.ModeOfPayment,
    "performance-categories": models.PerformanceCategory,
    "performance-sub-categories": models.PerformanceSubCategory,
    "invoice-bank-details": models.InvoiceBankDetails,
    "invoice-company-addresses": models.InvoiceCompanyAddress,
    "authorized-persons": models.InvoiceAuthorizedPerson,
    "aed-exchange-rate-months": models.AedExchangeRateMonth,
    "aed-exchange-rates": models.AedExchangeRate,
    "currencies": models.Currency,
    "inr-exchange-rates": models.INRExchangeRateMonth,
    "client-types": models.ClientType,
    "client-categories": models.ClientCategory,
    "client-tiers": models.ClientTier,
}

CATEGORY_CONFIG = {
    "countries": {"label": "Countries", "search": ["title", "iso_code_2", "iso_code_3"], "columns": ["id", "title", "iso_code_2", "iso_code_3", "currency_symbols", "is_active", "created_on"], "filters": ["is_active"], "delete": False, "children": ["ethnicities"]},
    "ethnicities": {"label": "Ethnicities", "search": ["title", "country__title"], "columns": ["id", "country", "title", "created_on"], "filters": ["country_id"], "delete": False, "parent": "countries", "parent_field": "country"},
    "payment-terms": {"label": "Payment Terms", "search": ["title"], "columns": ["title", "days", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
    "ad-formats": {"label": "Ad Format", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
    "metrics": {"label": "Metrics", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
    "media-type-super-categories": {"label": "Media Type Super Categories", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False, "children": ["media-type-categories"]},
    "media-type-categories": {"label": "Media Type Categories", "search": ["title", "category__title"], "columns": ["category", "title", "is_active", "created_on"], "filters": ["is_active", "category_id"], "delete": False, "children": ["media-type-sub-categories"], "parent": "media-type-super-categories", "parent_field": "category"},
    "media-type-sub-categories": {"label": "Media Type Sub Categories", "search": ["title", "category__title", "category__category__title"], "columns": ["category", "title", "is_active", "created_on"], "filters": ["is_active", "category_id"], "delete": False, "parent": "media-type-categories", "parent_field": "category"},
    "teams": {"label": "Teams", "search": ["title", "company"], "columns": ["id", "title", "company", "is_active", "created_on"], "filters": ["company", "is_active"], "delete": False, "children": ["roles"]},
    "roles": {"label": "Roles", "search": ["title", "team__title"], "columns": ["id", "title", "team", "is_active", "created_on"], "filters": ["is_active", "team_id"], "delete": True, "parent": "teams", "parent_field": "team"},
    "modes-of-payment": {"label": "Mode of Payment", "search": ["title"], "columns": ["id", "title", "is_active"], "filters": ["is_active"], "delete": False},
    "performance-categories": {"label": "Performance Categories", "search": ["title"], "columns": ["title", "is_active"], "filters": ["is_active"], "delete": False, "children": ["performance-sub-categories"]},
    "performance-sub-categories": {"label": "Performance Sub Categories", "search": ["title", "category__title"], "columns": ["id", "category", "title", "is_active"], "filters": ["is_active", "category_id"], "delete": True, "parent": "performance-categories", "parent_field": "category"},
    "invoice-bank-details": {"label": "Invoice Bank Details", "search": ["bank_name", "nick_name", "account_name", "ifsc_code", "swift_code"], "columns": ["bank_name", "ifsc_code", "swift_code", "account_number", "is_active"], "filters": ["is_active"], "delete": False},
    "invoice-company-addresses": {"label": "Invoice Company Addresses", "search": ["company_name", "city", "state_name", "country"], "columns": ["company_name", "address_line_1", "address_line_2", "city", "state_name", "is_active"], "filters": ["is_active"], "delete": False},
    "authorized-persons": {"label": "Invoice Authorized Persons", "search": ["name"], "columns": ["id", "name", "person_sign", "company_logo_sign"], "filters": [], "delete": False},
    "aed-exchange-rate-months": {"label": "AED Exchange Rate Months", "search": [], "columns": ["month", "year", "created_on"], "filters": ["year", "month"], "delete": False, "children": ["aed-exchange-rates"]},
    "aed-exchange-rates": {"label": "AED Exchange Rates", "search": ["currency__code", "currency__name"], "columns": ["month", "currency", "exchange_rate", "effective_date", "is_active"], "filters": ["month_id", "currency_id", "is_active"], "delete": False, "parent": "aed-exchange-rate-months", "parent_field": "month"},
    "currencies": {"label": "Currency", "search": ["code", "name"], "columns": ["code", "name", "is_active"], "filters": ["is_active"], "delete": False},
    "inr-exchange-rates": {"label": "INR Exchange Rates", "search": ["currency__name", "currency__code"], "columns": ["currency", "year", "month", "rate", "rate_date"], "filters": ["year", "month", "currency_id"], "delete": False, "sync": True},
    "client-types": {"label": "Client Types", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
    "client-categories": {"label": "Client Categories", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
    "client-tiers": {"label": "Client Tiers", "search": ["title"], "columns": ["title", "is_active", "created_on"], "filters": ["is_active"], "delete": False},
}


class CategorySerializer(serializers.ModelSerializer):
    display = serializers.SerializerMethodField()

    class Meta:
        model = models.Country
        fields = "__all__"

    def get_display(self, instance):
        return str(instance)


def serializer_for(model):
    return type(
        f"{model.__name__}ApiSerializer",
        (CategorySerializer,),
        {"Meta": type("Meta", (), {"model": model, "fields": "__all__"})},
    )


class AedExchangeRateSerializer(serializer_for(models.AedExchangeRate)):
    effective_date = serializers.DateField(read_only=True)

    class Meta:
        model = models.AedExchangeRate
        fields = "__all__"

    def _month_end(self, month_obj):
        return date(month_obj.year, month_obj.month, calendar.monthrange(month_obj.year, month_obj.month)[1])

    def create(self, validated_data):
        month_obj = validated_data["month"]
        validated_data["effective_date"] = self._month_end(month_obj)
        return super().create(validated_data)

    def update(self, instance, validated_data):
        month_obj = validated_data.get("month", instance.month)
        validated_data["effective_date"] = self._month_end(month_obj)
        return super().update(instance, validated_data)