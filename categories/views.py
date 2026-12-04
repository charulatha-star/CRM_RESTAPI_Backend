import calendar
from datetime import date

import requests
from django.db.models import Q
from django.utils.timezone import now
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.permissions import DjangoModelPermissions

from .models import Currency, INRExchangeRateMonth
from .serializers import AedExchangeRateSerializer, CATEGORY_CONFIG, CATEGORY_MODELS, serializer_for


class CategoryModelPermissions(DjangoModelPermissions):
    """Require explicit Django view/add/change/delete permissions for category APIs."""
    perms_map = {
        "GET": ["%(app_label)s.view_%(model_name)s"],
        "OPTIONS": [],
        "HEAD": ["%(app_label)s.view_%(model_name)s"],
        "POST": ["%(app_label)s.add_%(model_name)s"],
        "PUT": ["%(app_label)s.change_%(model_name)s"],
        "PATCH": ["%(app_label)s.change_%(model_name)s"],
        "DELETE": ["%(app_label)s.delete_%(model_name)s"],
    }

    def has_permission(self, request, view):
        if getattr(view, "action", None) == "sync_rates":
            model = view.queryset.model
            return request.user.has_perms([
                f"{model._meta.app_label}.view_{model._meta.model_name}",
                f"{model._meta.app_label}.change_{model._meta.model_name}",
            ])
        return super().has_permission(request, view)


class CategoryViewSet(viewsets.ModelViewSet):
    permission_classes = [IsAuthenticated, IsAdminUser, CategoryModelPermissions]
    serializer_class = None
    queryset = None
    resource = None

    def get_queryset(self):
        queryset = self.queryset
        model = queryset.model
        related = [field.name for field in model._meta.fields if field.is_relation and field.many_to_one]
        if related:
            queryset = queryset.select_related(*related)

        config = CATEGORY_CONFIG[self.resource]
        search = self.request.query_params.get("search", "").strip()
        if search:
            search_q = Q()
            for field in config.get("search", []):
                search_q |= Q(**{f"{field}__icontains": search})
            queryset = queryset.filter(search_q)

        for field in config.get("filters", []):
            value = self.request.query_params.get(field)
            if value not in (None, ""):
                queryset = queryset.filter(**{field: value})
        return queryset

    def perform_destroy(self, instance):
        if not CATEGORY_CONFIG[self.resource].get("delete", False):
            raise PermissionDenied("Deletion is disabled for this category in the existing CRM.")
        super().perform_destroy(instance)


class CategoryCatalogView(APIView):
    permission_classes = [IsAuthenticated, IsAdminUser]

    def get(self, request):
        resources = []
        for slug, model in CATEGORY_MODELS.items():
            config = CATEGORY_CONFIG[slug]
            opts = model._meta
            model_name = opts.model_name
            prefix = opts.app_label
            fields = []
            for field in opts.fields:
                if field.auto_created and not field.concrete:
                    continue
                if field.many_to_many:
                    continue
                field_type = field.get_internal_type()
                if field.is_relation and field.many_to_one:
                    kind = "select"
                    related_model = field.remote_field.model
                    related_slug = next((key for key, value in CATEGORY_MODELS.items() if value is related_model), None)
                elif field_type in {"BooleanField"}:
                    kind, related_slug = "boolean", None
                elif field_type in {"DateField", "DateTimeField"}:
                    kind, related_slug = ("datetime" if field_type == "DateTimeField" else "date"), None
                elif field_type in {"ImageField", "FileField"}:
                    kind, related_slug = "file", None
                elif field_type in {"TextField"}:
                    kind, related_slug = "textarea", None
                elif field_type in {"IntegerField", "PositiveIntegerField", "SmallIntegerField", "PositiveSmallIntegerField", "FloatField", "DecimalField"}:
                    kind, related_slug = "number", None
                else:
                    kind, related_slug = "text", None

                read_only = (
                    field.primary_key
                    or getattr(field, "auto_now", False)
                    or getattr(field, "auto_now_add", False)
                    or (slug == "aed-exchange-rates" and field.name == "effective_date")
                )
                choices = [{"value": value, "label": label} for value, label in field.choices] if field.choices else []
                default = None
                if field.has_default() and not callable(field.default):
                    default = field.default
                upload_to = getattr(field, "upload_to", None) if kind == "file" else None
                if callable(upload_to):
                    upload_to = getattr(upload_to, "__name__", "custom_upload_path")
                fields.append({
                    "name": field.name,
                    "label": str(field.verbose_name).replace("_", " ").title(),
                    "kind": kind,
                    "required": not (field.blank or field.null or field.has_default() or read_only),
                    "read_only": read_only,
                    "nullable": field.null,
                    "max_length": getattr(field, "max_length", None),
                    "choices": choices,
                    "default": default,
                    "related_resource": related_slug,
                    "upload_to": upload_to,
                })
            resources.append({
                "slug": slug,
                "label": config["label"],
                "endpoint": f"/api/categories/{slug}/",
                "model": model_name,
                "columns": config["columns"],
                "fields": fields,
                "filters": config.get("filters", []),
                "search_fields": config.get("search", []),
                "can_view": request.user.has_perm(f"{prefix}.view_{model_name}"),
                "can_add": request.user.has_perm(f"{prefix}.add_{model_name}"),
                "can_change": request.user.has_perm(f"{prefix}.change_{model_name}"),
                "can_delete": config.get("delete", False) and request.user.has_perm(f"{prefix}.delete_{model_name}"),
                "delete_locked": not config.get("delete", False),
                "parent": config.get("parent"),
                "parent_field": config.get("parent_field"),
                "children": config.get("children", []),
                "sync": config.get("sync", False),
            })
        return Response({"resources": resources})


class INRExchangeRateViewSet(CategoryViewSet):
    @action(detail=False, methods=["post"], url_path="sync")
    def sync_rates(self, request):
        start_year = 2020
        today = date.today()
        currencies = list(Currency.objects.filter(is_active=True).exclude(code__iexact="INR"))
        created = 0
        updated = 0
        skipped = 0
        errors = []

        for currency in currencies:
            for year in range(start_year, today.year + 1):
                end_month = today.month if year == today.year else 12
                for month in range(1, end_month + 1):
                    rate_date = date(year, month, calendar.monthrange(year, month)[1])
                    try:
                        response = requests.get(
                            f"https://api.frankfurter.app/{rate_date.isoformat()}",
                            params={"from": currency.code, "to": "INR"},
                            timeout=12,
                        )
                        if response.status_code != 200:
                            skipped += 1
                            continue
                        rate = response.json().get("rates", {}).get("INR")
                        if rate is None:
                            skipped += 1
                            continue
                        _, was_created = INRExchangeRateMonth.objects.update_or_create(
                            currency=currency,
                            year=year,
                            month=month,
                            defaults={"rate": rate, "rate_date": rate_date},
                        )
                        created += int(was_created)
                        updated += int(not was_created)
                    except requests.RequestException as exc:
                        errors.append({"currency": currency.code, "year": year, "month": month, "error": str(exc)})
                        skipped += 1
                    except (ValueError, TypeError) as exc:
                        errors.append({"currency": currency.code, "year": year, "month": month, "error": str(exc)})
                        skipped += 1

        return Response({"created": created, "updated": updated, "skipped": skipped, "errors": errors})


def build_category_viewset(slug):
    model = CATEGORY_MODELS[slug]
    serializer = AedExchangeRateSerializer if slug == "aed-exchange-rates" else serializer_for(model)
    return type(
        f"{model.__name__}ViewSet",
        (INRExchangeRateViewSet if slug == "inr-exchange-rates" else CategoryViewSet,),
        {
            "resource": slug,
            "queryset": model.objects.all(),
            "serializer_class": serializer,
            "__module__": __name__,
        },
    )
