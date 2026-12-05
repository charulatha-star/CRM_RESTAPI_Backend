import json

from django.db.models import Q, Sum
from rest_framework import permissions, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from categories.models import (
    ClientCategory, ClientTier, ClientType, Country, InvoiceAuthorizedPerson,
    InvoiceBankDetails, InvoiceCompanyAddress, PaymentTerms, Roles,
)
from .models import CompanyDetails, CompanyWalletHistory
from .serializers import CompanyDetailsSerializer


class CompanyModelPermissions(permissions.DjangoModelPermissions):
    perms_map = {
        "GET": ["%(app_label)s.view_%(model_name)s"],
        "OPTIONS": [],
        "HEAD": ["%(app_label)s.view_%(model_name)s"],
        "POST": ["%(app_label)s.add_%(model_name)s"],
        "PUT": ["%(app_label)s.change_%(model_name)s"],
        "PATCH": ["%(app_label)s.change_%(model_name)s"],
        "DELETE": ["%(app_label)s.delete_%(model_name)s"],
    }


class CompanyDetailsPagination(PageNumberPagination):
    page_size = 40
    page_size_query_param = "page_size"
    max_page_size = 500

    def paginate_queryset(self, queryset, request, view=None):
        if request.query_params.get("all") == "1":
            return None
        return super().paginate_queryset(queryset, request, view)


class CompanyDetailsViewSet(viewsets.ModelViewSet):
    queryset = CompanyDetails.objects.all()
    serializer_class = CompanyDetailsSerializer
    pagination_class = CompanyDetailsPagination
    permission_classes = [permissions.IsAuthenticated, permissions.IsAdminUser, CompanyModelPermissions]

    def get_serializer(self, *args, **kwargs):
        if "data" in kwargs:
            data = kwargs["data"]
            if hasattr(data, "keys"):
                data = {key: data.get(key) for key in data.keys()}
            for nested_name in ("contacts", "addresses"):
                nested = data.get(nested_name)
                if isinstance(nested, str):
                    try:
                        data[nested_name] = json.loads(nested or "[]")
                    except json.JSONDecodeError:
                        data[nested_name] = nested
            contacts = data.get("contacts")
            if isinstance(contacts, list):
                for index, contact in enumerate(contacts):
                    signature = self.request.FILES.get(f"contact_signature_{index}")
                    if signature:
                        contact["digital_signature"] = signature
            kwargs["data"] = data
        return super().get_serializer(*args, **kwargs)

    def get_queryset(self):
        queryset = CompanyDetails.objects.select_related(
            "country", "billing_currency", "payment_term", "client_type", "client_category", "client_tier",
            "default_contact_person", "default_invoice_address", "default_invoice_bank", "default_authorized_person",
        ).annotate(
            credited_total=Sum("wallet_history__amount", filter=Q(wallet_history__is_credit=True)),
            debited_total=Sum("wallet_history__amount", filter=Q(wallet_history__is_credit=False)),
        )
        search = self.request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(name__icontains=search)
        for parameter, field in (
            ("payment_type", "payment_type"),
            ("payment_term", "payment_term_id"),
            ("country", "country_id"),
            ("client_type", "client_type_id"),
        ):
            value = self.request.query_params.get(parameter)
            if value not in (None, "", "all"):
                queryset = queryset.filter(**{field: value})
        return queryset.order_by("-client_id")

    def perform_destroy(self, instance):
        raise PermissionDenied("Company deletion is disabled in the existing CRM.")

    @action(detail=True, methods=["get"], url_path="wallet-history")
    def wallet_history(self, request, pk=None):
        company = self.get_object()
        history = CompanyWalletHistory.objects.filter(company=company).order_by("-created_on", "-pk")
        credit_filter = request.query_params.get("is_credit")
        if credit_filter in {"true", "false"}:
            history = history.filter(is_credit=(credit_filter == "true"))
        after = request.query_params.get("created_on_after")
        before = request.query_params.get("created_on_before")
        if after:
            history = history.filter(created_on__gte=after)
        if before:
            history = history.filter(created_on__lte=before)
        return Response([{
            "id": row.pk,
            "created_on": row.created_on,
            "description": row.description,
            "amount": row.amount,
            "is_credit": row.is_credit,
        } for row in history])


class CompanyDetailsOptionsView(APIView):
    permission_classes = [permissions.IsAuthenticated, permissions.IsAdminUser]

    @staticmethod
    def simple(queryset):
        return [{"id": row.pk, "label": str(row)} for row in queryset]

    def get(self, request):
        return Response({
            "countries": [{"id": row.pk, "label": row.title, "currency_symbols": row.currency_symbols} for row in Country.objects.all().order_by("title")],
            "payment_terms": self.simple(PaymentTerms.objects.all().order_by("title")),
            "client_types": self.simple(ClientType.objects.all().order_by("title")),
            "client_categories": self.simple(ClientCategory.objects.all().order_by("title")),
            "client_tiers": self.simple(ClientTier.objects.all().order_by("title")),
            "invoice_addresses": self.simple(InvoiceCompanyAddress.objects.all().order_by("company_name")),
            "invoice_banks": self.simple(InvoiceBankDetails.objects.all().order_by("bank_name")),
            "authorized_persons": self.simple(InvoiceAuthorizedPerson.objects.all().order_by("name")),
            "designations": self.simple(Roles.objects.all().order_by("title")),
            "payment_types": [
                {"value": "Pre Payment", "label": "Pre Payment"},
                {"value": "Post Payment", "label": "Post Payment"},
            ],
            "invoice_types": [
                {"value": "single", "label": "Single Invoice"},
                {"value": "multiple", "label": "Multiple Invoice"},
            ],
        })
