from datetime import date, datetime, timedelta
from calendar import monthrange
from pathlib import PurePosixPath, PureWindowsPath
import csv
import io

from django.db.models import Q
from django.db import transaction
from django.http import FileResponse, HttpResponse
from django.core.files.base import ContentFile
from django.template.loader import render_to_string
from django.conf import settings
from django.core.mail import EmailMessage
from django.utils.html import escape
import base64
import os
import subprocess
from django.utils.dateparse import parse_date
from django.utils.text import slugify
from io import BytesIO
import xlsxwriter
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView

from categories.models import AdsFormats, Ethnicity, MediaTypeSubCategory, Metrics, PaymentTerms, PerformanceCategory, PerformanceSubCategory
from company_details.models import CompanyContacts, CompanyDetails
from .models import Campaigns, SubCampaign, InsertionOrders, IODetails, LineItemsReports, LineItemReportingID, ReportingIdReports, LineItemsPerformance
from .serializers import CampaignSerializer, SubCampaignSerializer, InsertionOrderSerializer, LineItemSerializer


def generate_order_id(company):
    prefix = "BT{}{}".format("D" if company.is_domestic else "I", datetime.now().strftime("%y"))
    count = InsertionOrders.objects.filter(order_id__icontains=prefix).count()
    return "{}{:06d}".format(prefix, count + 1)


class StaffAccess(permissions.BasePermission):
    """Keep this module within the staff-only Django admin audience."""
    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or not user.is_staff:
            return False
        model = getattr(getattr(view, "queryset", None), "model", None)
        if model is None or user.is_superuser:
            return True
        action = {"GET": "view", "HEAD": "view", "OPTIONS": None, "POST": "add", "PUT": "change", "PATCH": "change", "DELETE": "delete"}.get(request.method)
        return action is None or user.has_perm(f"{model._meta.app_label}.{action}_{model._meta.model_name}")


class CRMListPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 500


class CRMReadWriteViewSet(viewsets.ModelViewSet):
    permission_classes = [StaffAccess]
    pagination_class = CRMListPagination
    search_fields = ()
    filter_fields = ()
    ordering = ("-id",)
    company_filter_field = None

    def get_queryset(self):
        queryset = self.queryset
        model = queryset.model
        if model in (Campaigns, SubCampaign, InsertionOrders):
            today = date.today()
            queryset.filter(start_date__lte=today, end_date__gte=today).exclude(status__in=("Stopped", "Paused")).update(status="Live")
            queryset.filter(end_date__lt=today).exclude(status__in=("Stopped", "Paused")).update(status="Completed")
            queryset.filter(start_date__gt=today).exclude(status__in=("Stopped", "Paused")).update(status="Scheduled")
        search = self.request.query_params.get("search", "").strip()
        if search and self.search_fields:
            condition = Q()
            for field in self.search_fields:
                condition |= Q(**{f"{field}__icontains": search})
            queryset = queryset.filter(condition)
        for parameter, field in self.filter_fields:
            value = self.request.query_params.get(parameter)
            if value not in (None, "", "all"):
                queryset = queryset.filter(**{field: value})
        if self.company_filter_field:
            company_id = self.request.query_params.get("company")
            if company_id not in (None, "", "all"):
                queryset = queryset.filter(**{self.company_filter_field: company_id})
        for parameter, field, lookup in (
            ("start_after", "start_date", "gte"), ("start_before", "start_date", "lte"),
            ("end_after", "end_date", "gte"), ("end_before", "end_date", "lte"),
        ):
            value = parse_date(self.request.query_params.get(parameter, ""))
            if value:
                queryset = queryset.filter(**{f"{field}__{lookup}": value})
        return queryset.order_by(*self.ordering)

    def perform_destroy(self, instance):
        raise PermissionDenied("Deletion is disabled in the existing CRM.")


class CampaignViewSet(CRMReadWriteViewSet):
    company_filter_field = "company_id"
    queryset = Campaigns.objects.select_related("company", "company__billing_currency", "payment_term").all()
    serializer_class = CampaignSerializer
    search_fields = ("campaign_id", "name", "work_order_no", "company__name")
    filter_fields = (("status", "status"), ("company", "company_id"))

    def perform_create(self, serializer):
        with transaction.atomic():
            campaign = serializer.save()
        campaign.get_campaign_id()

    def perform_update(self, serializer):
        with transaction.atomic():
            serializer.save()

    @action(detail=True, methods=['get'], url_path='download-file')
    def download_file(self, request, pk=None):
        campaign = self.get_object()
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {'in_memory': True})
        label_format = workbook.add_format({'border': 2, 'align': 'center', 'valign': 'vcenter', 'font_size': 10, 'bold': True, 'border_color': '#CCCCCC'})
        value_format = workbook.add_format({'border': 2, 'align': 'center', 'valign': 'vcenter', 'font_size': 10, 'border_color': '#CCCCCC'})
        used_names = set()

        def month_periods(start, end):
            current = start
            while current <= end:
                month_end = current.replace(day=monthrange(current.year, current.month)[1])
                period_end = min(month_end, end)
                yield current, period_end
                if period_end == end:
                    break
                current = month_end.replace(day=1)
                if current.month == 12:
                    current = current.replace(year=current.year + 1, month=1)
                else:
                    current = current.replace(month=current.month + 1)

        def write_block(sheet, col, item, period_start, period_end):
            total_days = (item.end_date - item.start_date).days + 1
            period_days = (period_end - period_start).days + 1
            target = round(item.volume * period_days / total_days) if total_days else 0
            advertiser_id = campaign.company.client_id or ''
            fields = [
                ('Date of ID Setup', date.today().strftime('%d-%B-%Y')),
                ('Advertiser ID', advertiser_id), ('Campaign ID', campaign.campaign_id or ''),
                ('IO ID', item.io.io_id()), ('IO Name', item.io.name),
                (None, None), ('Start Date', period_start.strftime('%d-%B-%Y')),
                ('End Date', period_end.strftime('%d-%B-%Y')), ('Target CPM', ''), ('Target CTR', ''),
                (f'{period_start.strftime("%B")} Monthly Target', target), ('Line Item ID', item.item_id),
                ('Line Item Name', item.description), ('Ethnicity', item.ethinicity.title if item.ethinicity_id else ''),
                ('Ad Format', item.ad_type.title if item.ad_type_id else ''), ('Geography', item.io.geo or ''),
                ('Market', ''), ('Viewability', ''), ('Creative', ''), ('VCR', ''), ('KPI', ''), ('Sitelist', ''),
            ]
            for row, pair in enumerate(fields, start=2):
                if pair[0] is None:
                    continue
                sheet.write(row, col, pair[0], label_format)
                sheet.write(row, col + 1, pair[1], value_format)
            return col + 3

        items = IODetails.objects.filter(io__sub_campaign__campaign=campaign).select_related(
            'io', 'ethinicity', 'ad_type', 'io__sub_campaign__campaign__company'
        ).order_by('id')
        for item in items:
            raw_name = (item.item_id or f'LineItem{item.pk}')[:31]
            sheet_name = raw_name
            suffix = 1
            while sheet_name.lower() in used_names:
                tail = f'_{suffix}'
                sheet_name = f'{raw_name[:31-len(tail)]}{tail}'
                suffix += 1
            used_names.add(sheet_name.lower())
            sheet = workbook.add_worksheet(sheet_name)
            for index in range(6):
                sheet.set_column(index * 3, index * 3, 22)
                sheet.set_column(index * 3 + 1, index * 3 + 1, 45)
                sheet.set_column(index * 3 + 2, index * 3 + 2, 3)
            col = 0
            for period_start, period_end in month_periods(item.start_date, item.end_date):
                col = write_block(sheet, col, item, period_start, period_end)

        if not used_names:
            workbook.add_worksheet('No line items')

        workbook.close()
        output.seek(0)
        response = HttpResponse(output.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        response['Content-Disposition'] = f'attachment; filename="{slugify(campaign.name[:30]) or "campaign"}.xlsx"'
        return response


class SubCampaignViewSet(CRMReadWriteViewSet):
    company_filter_field = "campaign__company_id"
    queryset = SubCampaign.objects.select_related("campaign", "campaign__company").prefetch_related(
        "insertion_order__io_details__ad_metrics", "insertion_order__io_details__reports"
    ).all()
    serializer_class = SubCampaignSerializer
    search_fields = ("name", "booking_id", "campaign__name", "campaign__campaign_id", "campaign__work_order_no")
    filter_fields = (("status", "status"), ("campaign", "campaign_id"))


class InsertionOrderViewSet(CRMReadWriteViewSet):
    company_filter_field = "sub_campaign__campaign__company_id"
    queryset = InsertionOrders.objects.select_related("sub_campaign", "sub_campaign__campaign", "sub_campaign__campaign__company", "contact_person", "payment_term").prefetch_related("io_details__ethinicity", "io_details__ad_type", "io_details__ad_metrics").all()
    serializer_class = InsertionOrderSerializer
    search_fields = ("order_id", "name", "work_order_no", "sub_campaign__name", "sub_campaign__campaign__name", "sub_campaign__campaign__company__name")
    filter_fields = (("status", "status"), ("sub_campaign", "sub_campaign_id"))

    def perform_create(self, serializer):
        sub_campaign = serializer.validated_data["sub_campaign"]
        serializer.save(order_id=generate_order_id(sub_campaign.campaign.company), order_taken_by=self.request.user)

    @action(detail=True, methods=["post"], url_path="generate-io")
    def generate_io(self, request, pk=None):
        order = self.get_object()
        executable = os.getenv("WKHTMLTOPDF_PATH") or (r"C:\Program Files\wkhtmltopdf\bin\wkhtmltopdf.exe" if os.name == "nt" else "/usr/bin/wkhtmltopdf")
        if not os.path.isfile(executable):
            return Response({"detail": "PDF generator is not installed. Configure WKHTMLTOPDF_PATH."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        html = render_to_string("insertion_order/io_template.html", {"order": order})
        asset_dir = os.path.join(os.path.dirname(__file__), "static", "insertion_order")
        for asset in ("logo.png", "sign.png"):
            with open(os.path.join(asset_dir, asset), "rb") as image_file:
                data_uri = "data:image/png;base64," + base64.b64encode(image_file.read()).decode("ascii")
            html = html.replace(f"http://crm.billiontags.com/static/custom_admin/img/{asset}", data_uri)
        try:
            completed = subprocess.run(
                [executable, "--quiet", "--encoding", "utf-8", "--enable-local-file-access", "-", "-"],
                input=html.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Response({"detail": f"IO PDF generation failed: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if completed.returncode or not completed.stdout.startswith(b"%PDF"):
            reason = completed.stderr.decode("utf-8", errors="replace")[-1000:]
            return Response({"detail": f"IO PDF generation failed. {reason}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        filename = f"{order.order_id}.pdf"
        order.io_file.save(f"insertion-orders/{filename}", ContentFile(completed.stdout), save=True)
        return Response(InsertionOrderSerializer(order, context={"request": request}).data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"], url_path="import-line-items")
    def import_line_items(self, request, pk=None):
        order = self.get_object()
        upload = request.FILES.get("csv_file")
        if not upload:
            return Response({"detail": "Choose a CSV file to import."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            text = upload.read().decode("utf-8-sig")
            reader = csv.DictReader(io.StringIO(text))
            required = {"Name", "Ethnicity", "Start Date", "End Date", "Ad Format", "Units", "Unit cost", "Volume", "Average CTR", "Status"}
            if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
                return Response({"detail": "CSV headers must include: " + ", ".join(sorted(required))}, status=status.HTTP_400_BAD_REQUEST)
            imported, errors = 0, []
            for line_number, row in enumerate(reader, start=2):
                try:
                    ethnicity = Ethnicity.objects.get(title=row["Ethnicity"].strip(), country=order.sub_campaign.campaign.company.country)
                    ad_format = AdsFormats.objects.get(title=row["Ad Format"].strip())
                    metric = Metrics.objects.get(title=row["Units"].strip())
                    start = datetime.strptime(row["Start Date"].strip(), "%d-%m-%Y").date()
                    end = datetime.strptime(row["End Date"].strip(), "%d-%m-%Y").date()
                    unit_cost, volume, ctr = float(row["Unit cost"]), int(row["Volume"]), float(row["Average CTR"])
                    name = row["Name"].strip()
                    net_cost = round((volume / 1000) * unit_cost, 2) if metric.pk == 1 else round(volume * unit_cost, 2)
                    line_item_id = (row.get("Line Item ID") or "").strip()
                    item = IODetails.objects.filter(io=order, item_id=line_item_id).first() if line_item_id else None
                    if line_item_id and not item:
                        raise ValueError(f"Line Item ID {line_item_id} does not belong to this insertion order.")
                    if item:
                        item.io = order
                        item.description, item.ethinicity, item.start_date, item.end_date = name, ethnicity, start, end
                        item.ad_type, item.ad_metrics = ad_format, metric
                        item.unit_cost, item.volume, item.avg_ctr, item.net_cost = unit_cost, volume, ctr, net_cost
                        item.status = row["Status"].strip()
                        item.save()
                    else:
                        item, created = IODetails.objects.get_or_create(io=order, description=name, defaults={
                            "item_id": "", "ethinicity": ethnicity, "start_date": start, "end_date": end,
                            "ad_type": ad_format, "ad_metrics": metric, "unit_cost": unit_cost, "volume": volume,
                            "avg_ctr": ctr, "net_cost": net_cost, "status": row["Status"].strip(),
                        })
                        if not created:
                            item.ethinicity, item.start_date, item.end_date = ethnicity, start, end
                            item.ad_type, item.ad_metrics = ad_format, metric
                            item.unit_cost, item.volume, item.avg_ctr, item.net_cost = unit_cost, volume, ctr, net_cost
                            item.status = row["Status"].strip()
                            item.save()
                    imported += 1
                except Exception as exc:
                    errors.append({"row": line_number, "message": str(exc)})
            return Response({"imported": imported, "failed": len(errors), "errors": errors}, status=status.HTTP_200_OK)
        except UnicodeDecodeError:
            return Response({"detail": "The CSV file must be UTF-8 encoded."}, status=status.HTTP_400_BAD_REQUEST)

    @action(detail=True, methods=["post"], url_path="send-email")
    def send_io_email(self, request, pk=None):
        order = self.get_object()
        if not order.to_email:
            return Response({"detail": "Set a recipient email address on this insertion order first."}, status=status.HTTP_400_BAD_REQUEST)
        if not order.io_file or not order.io_file.name:
            return Response({"detail": "Generate the IO PDF before sending it."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            with order.io_file.open("rb") as pdf:
                message = EmailMessage(f"Insertion Order {order.order_id}", f"Please find attached insertion order {order.order_id}.", settings.DEFAULT_FROM_EMAIL, [order.to_email])
                message.attach(f"{order.order_id}.pdf", pdf.read(), "application/pdf")
                message.send(fail_silently=False)
        except Exception as exc:
            return Response({"detail": f"Could not send the IO email: {exc}"}, status=status.HTTP_502_BAD_GATEWAY)
        return Response({"detail": f"Insertion order emailed to {order.to_email}."})

    @action(detail=True, methods=["get"], url_path="view-file")
    def view_file(self, request, pk=None):
        order = self.get_object()
        if not order.io_file or not order.io_file.name:
            return Response({"detail": "No generated IO PDF is attached to this insertion order."}, status=status.HTTP_404_NOT_FOUND)
        # Legacy rows may contain Windows absolute paths rather than a storage-relative
        # FileField name. Never pass those values to storage directly; resolve only a
        # basename under MEDIA_ROOT, preferring the standard insertion-orders folder.
        stored_name = str(order.io_file.name)
        file_name = PureWindowsPath(stored_name.replace("/", "\\")).name
        if not file_name or file_name in {".", ".."}:
            return Response({"detail": "The generated IO PDF has an invalid stored path."}, status=status.HTTP_404_NOT_FOUND)
        candidates = [f"insertion-orders/{file_name}", file_name]
        try:
            storage = order.io_file.storage
            stored_candidate = stored_name.replace("\\", "/").lstrip("/")
            stored_path = PurePosixPath(stored_candidate)
            is_legacy_windows_absolute = bool(PureWindowsPath(stored_name).drive)
            if (
                stored_candidate
                and not is_legacy_windows_absolute
                and not stored_path.is_absolute()
                and ".." not in stored_path.parts
            ):
                candidates.append(stored_candidate)
            resolved_name = next((candidate for candidate in dict.fromkeys(candidates) if storage.exists(candidate)), None)
            if not resolved_name:
                return Response({"detail": "The generated IO PDF is missing from media storage."}, status=status.HTTP_404_NOT_FOUND)
            file_handle = storage.open(resolved_name, "rb")
        except (FileNotFoundError, OSError, ValueError):
            return Response({"detail": "The generated IO PDF is unavailable."}, status=status.HTTP_404_NOT_FOUND)
        response = FileResponse(file_handle, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="{file_name}"'
        return response


class LineItemViewSet(CRMReadWriteViewSet):
    company_filter_field = "io__sub_campaign__campaign__company_id"
    queryset = IODetails.objects.select_related("io", "io__sub_campaign", "io__sub_campaign__campaign", "io__sub_campaign__campaign__company", "category", "ethinicity", "ad_type", "ad_metrics").all()
    serializer_class = LineItemSerializer
    search_fields = ("item_id", "description", "io__order_id", "io__name", "io__sub_campaign__campaign__name", "io__sub_campaign__campaign__company__name")
    filter_fields = (("status", "status"), ("io", "io_id"))

    @staticmethod
    def _net_cost(data):
        metric = data.get("ad_metrics")
        is_cpm = metric.pk == 1 if metric else data.get("ad_metrics_id") == 1
        volume = data.get("volume", 0)
        unit_cost = data.get("unit_cost", 0)
        return round((volume / 1000) * unit_cost, 2) if is_cpm else round(volume * unit_cost, 2)

    def perform_create(self, serializer):
        serializer.save(net_cost=self._net_cost(serializer.validated_data))

    def perform_update(self, serializer):
        data = {**serializer.instance.__dict__, **serializer.validated_data}
        serializer.save(net_cost=self._net_cost(data))


class InsertionOrderOptionsView(APIView):
    permission_classes = [StaffAccess]

    def get(self, request):
        company_id = request.query_params.get("company")
        campaigns = Campaigns.objects.select_related("company").order_by("-id")
        if company_id:
            campaigns = campaigns.filter(company_id=company_id)
        return Response({
            "companies": [{"id": row.pk, "label": f"{row.client_id} - {row.name}"} for row in CompanyDetails.objects.filter(is_active=True).order_by("client_id")],
            "campaigns": [{"id": row.pk, "label": f"{row.campaign_id or '-'} — {row.name}", "company_id": row.company_id} for row in campaigns],
            "sub_campaigns": [{"id": row.pk, "label": f"{row.booking_id} - {row.name}", "campaign": row.campaign_id} for row in SubCampaign.objects.order_by("-id")],
            "orders": [{"id": row.pk, "label": f"{row.order_id} - {row.name}"} for row in InsertionOrders.objects.order_by("-id")],
            "contacts": [{"id": row.pk, "label": f"{row.company.client_id} - {row.name}", "company_id": row.company_id} for row in CompanyContacts.objects.filter(is_active=True).select_related("company").order_by("company__client_id", "name")],
            "payment_terms": [{"id": row.pk, "label": row.title} for row in PaymentTerms.objects.order_by("title")],
            "categories": [{"id": row.pk, "label": row.title} for row in MediaTypeSubCategory.objects.order_by("title")],
            "ethnicities": [{"id": row.pk, "label": row.title} for row in Ethnicity.objects.order_by("title")],
            "ad_formats": [{"id": row.pk, "label": row.title} for row in AdsFormats.objects.order_by("title")],
            "metrics": [{"id": row.pk, "label": row.title} for row in Metrics.objects.order_by("title")],
            "statuses": [{"value": value, "label": value} for value in ("Scheduled", "Live", "Paused", "Completed", "Stopped")],
            "payment_types": [{"value": value, "label": value} for value in ("Pre Payment", "Post Payment")],
        })


class DailyLineItemReportsView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def check_staff(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to manage delivery reports.")

    def get(self, request):
        self.check_staff(request)
        report_date = parse_date(request.query_params.get("date", "")) or date.today()
        items = IODetails.objects.select_related("io__sub_campaign__campaign__company", "io__sub_campaign", "io").filter(end_date__gte=report_date)
        company = request.query_params.get("company")
        campaign = request.query_params.get("campaign")
        if company: items = items.filter(io__sub_campaign__campaign__company_id=company)
        if campaign: items = items.filter(io__sub_campaign__campaign_id=campaign)
        reports = {r.line_item_id: r for r in LineItemsReports.objects.filter(line_item__in=items, report_on=report_date)}
        results = []
        for item in items.order_by("-pk"):
            report = reports.get(item.pk)
            campaign_obj = item.io.sub_campaign.campaign
            clicks = report.clicks if report else 0
            impressions = report.impression if report else 0
            results.append({"line_item_id": item.pk, "campaign_id": campaign_obj.campaign_id or f"CA{campaign_obj.pk:05d}",
                "campaign": campaign_obj.name, "company_id": campaign_obj.company_id, "company": campaign_obj.company.name,
                "io_id": item.io.order_id, "line_item_code": item.item_id, "line_item": item.description,
                "report_on": report_date, "report_id": report.pk if report else None, "impression": impressions,
                "clicks": clicks, "budget": report.budget if report else 0,
                "ctr": round(clicks * 100 / impressions, 2) if impressions else 0})
        return Response({"report_on": report_date, "count": len(results), "results": results})

    def post(self, request):
        self.check_staff(request)
        try:
            item = IODetails.objects.get(pk=request.data.get("line_item_id"))
            report_date = parse_date(str(request.data.get("report_on", "")))
            if not report_date or report_date > date.today(): raise ValueError("Choose a valid report date not later than today.")
            values = {key: int(request.data.get(key, 0)) for key in ("impression", "clicks")}
            budget = float(request.data.get("budget", 0) or 0)
            if min(values.values()) < 0 or budget < 0: raise ValueError("Report values cannot be negative.")
        except IODetails.DoesNotExist:
            return Response({"detail": "Line item was not found."}, status=status.HTTP_404_NOT_FOUND)
        except (TypeError, ValueError):
            return Response({"detail": "Enter a valid date and non-negative numeric report values."}, status=status.HTTP_400_BAD_REQUEST)
        report, created = LineItemsReports.objects.update_or_create(line_item=item, report_on=report_date,
            defaults={**values, "budget": budget})
        return Response({"id": report.pk, "created": created, "report_on": report.report_on, **values, "budget": budget})


class LineItemReportsView(APIView):
    """Manage the report rows belonging to one booking detail."""
    permission_classes = [permissions.IsAuthenticated]

    def check_staff(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to manage delivery reports.")

    def get(self, request, line_item_id):
        self.check_staff(request)
        try:
            item = IODetails.objects.select_related("category", "ethinicity", "ad_type", "ad_metrics", "io").get(pk=line_item_id)
        except IODetails.DoesNotExist:
            return Response({"detail": "Line item was not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({
            "line_item": {"id": item.pk, "item_id": item.item_id, "description": item.description,
                "ethnicity": item.ethinicity.title, "ad_format": item.ad_type.title,
                "end_date": item.end_date, "units": item.ad_metrics.title,
                "unit_cost": item.unit_cost, "volume": item.volume, "net_cost": item.net_cost,
                "total_impression": item.total_impression(), "total_clicks": item.total_clicks()},
            "reports": [{"id": r.pk, "report_on": r.report_on, "impression": r.impression, "clicks": r.clicks,
                "viewable_impression": r.viewable_impression, "measurable_impression": r.measurable_impression,
                "video_start": r.video_start, "video_end": r.video_end, "budget": r.budget, "media_cost": r.media_cost}
                for r in item.reports.order_by("report_on", "pk")]
        })

    def put(self, request, line_item_id):
        self.check_staff(request)
        try:
            item = IODetails.objects.get(pk=line_item_id)
        except IODetails.DoesNotExist:
            return Response({"detail": "Line item was not found."}, status=status.HTTP_404_NOT_FOUND)
        rows = request.data.get("reports", [])
        if not isinstance(rows, list):
            return Response({"detail": "Reports must be a list."}, status=status.HTTP_400_BAD_REQUEST)
        fields = ("impression", "clicks", "viewable_impression", "measurable_impression", "video_start", "video_end")
        saved_dates = []
        try:
            with transaction.atomic():
                for row in rows:
                    if not row.get("report_on"):
                        continue
                    report_date = parse_date(str(row["report_on"]))
                    if not report_date or report_date > date.today():
                        raise ValueError("Choose a valid report date not later than today.")
                    values = {key: int(row.get(key, 0) or 0) for key in fields}
                    budget = float(row.get("budget", 0) or 0)
                    media_cost = float(row.get("media_cost", 0) or 0)
                    if min(*values.values(), budget, media_cost) < 0:
                        raise ValueError("Report values cannot be negative.")
                    LineItemsReports.objects.update_or_create(line_item=item, report_on=report_date,
                        defaults={**values, "budget": budget, "media_cost": media_cost})
                    saved_dates.append(report_date)
                item.reports.exclude(report_on__in=saved_dates).delete()
        except (TypeError, ValueError) as exc:
            return Response({"detail": str(exc) or "Enter valid report values."}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"saved": len(saved_dates)})


class LineItemReportUploadView(APIView):
    """Import a CSV delivery report scoped to one booking detail."""
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request, line_item_id):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to upload delivery reports.")
        item = IODetails.objects.filter(pk=line_item_id).first()
        if not item:
            return Response({"detail": "Line item was not found."}, status=status.HTTP_404_NOT_FOUND)
        upload = request.FILES.get("report_file")
        if not upload or not upload.name.lower().endswith(".csv"):
            return Response({"detail": "Choose a CSV report file."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            content = upload.read().decode("utf-8-sig")
        except UnicodeDecodeError:
            return Response({"detail": "CSV must use UTF-8 encoding."}, status=status.HTTP_400_BAD_REQUEST)
        reader = csv.DictReader(io.StringIO(content))
        headers = reader.fieldnames or []
        required = ["Date", "Billable Impressions", "Clicks"]
        missing = [header for header in required if header not in headers]
        if missing:
            return Response({"detail": "Required CSV headers are missing.", "missing_headers": missing}, status=status.HTTP_400_BAD_REQUEST)
        imported = 0
        errors = []
        for row_number, row in enumerate(reader, start=2):
            try:
                report_date = datetime.strptime((row.get("Date") or "").strip(), "%d/%m/%Y").date()
                if report_date > date.today():
                    raise ValueError("Report date cannot be in the future.")
                def integer(header):
                    value = int((row.get(header) or "0").replace(",", ""))
                    if value < 0:
                        raise ValueError(f"{header} cannot be negative.")
                    return value
                def decimal(header):
                    value = float((row.get(header) or "0").replace(",", "").replace("Rs.", "").strip() or 0)
                    if value < 0:
                        raise ValueError(f"{header} cannot be negative.")
                    return value
                values = {"impression": integer("Billable Impressions"), "clicks": integer("Clicks"),
                    "budget": decimal("Revenue (Adv Currency)"), "media_cost": decimal("Media Cost (Advertiser Currency)")}
                optional = {"Viewable Impressions":"viewable_impression", "Measurable Impressions":"measurable_impression",
                    "Start Views":"video_start", "Complete Views":"video_end", "1st Quartile Views":"fist_quartile_view",
                    "Midpoint Views":"second_quartile_view", "3rd Quartile Views":"third_quartile_view"}
                for header, field in optional.items():
                    if row.get(header) not in (None, ""):
                        values[field] = integer(header)
                LineItemsReports.objects.update_or_create(line_item=item, report_on=report_date, defaults=values)
                imported += 1
            except (ValueError, TypeError) as exc:
                errors.append({"row": row_number, "message": str(exc)})
        return Response({"imported": imported, "failed": len(errors), "errors": errors})


class LineItemPerformanceReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        if not request.user.is_staff: raise PermissionDenied("Staff access is required to view line-item performance.")
        categories = PerformanceCategory.objects.filter(is_active=True).order_by("title")
        category_id = request.query_params.get("category")
        selected = categories.filter(pk=category_id).first() if category_id else None
        metric_categories = list(PerformanceSubCategory.objects.filter(is_active=True, category=selected).order_by("pk")) if selected else []
        links = LineItemsPerformance.objects.select_related("category", "line_item__io__sub_campaign__campaign").filter(category__category=selected).order_by("line_item_id", "category_id") if selected else LineItemsPerformance.objects.none()
        grouped = {}
        for link in links:
            item = link.line_item
            if item.pk not in grouped:
                campaign = item.io.sub_campaign.campaign
                grouped[item.pk] = {"campaign_id": campaign.campaign_id or f"CA{campaign.pk:05d}",
                    "campaign": campaign.name, "sub_campaign_id": item.io.sub_campaign.booking_id,
                    "sub_campaign": item.io.sub_campaign.name, "io_id": item.io.io_id(), "io": item.io.name,
                    "line_item_id": item.item_id, "line_item": item.description,
                    "booked_volume": item.volume, "delivered_volume": item.total_impression(),
                    "clicks": item.total_clicks(), "metrics": {}}
            metric = link.category.title.strip().lower()
            archived = item.total_ctr() if "ctr" in metric else item.total_viewability()
            target = link.base_value or 0
            grouped[item.pk]["metrics"][link.category.title] = {
                "target": target, "archived": archived,
                "is_under": archived <= target,
                "percentage": round(abs(archived - target) * 100 / target, 2) if target else 0,
            }
        rows = list(grouped.values())
        return Response({"categories":[{"id":c.pk,"label":c.title} for c in categories],
            "selected_category":int(category_id) if category_id and selected else None,
            "metric_columns":[metric.title for metric in metric_categories], "count":len(rows), "results":rows})


class LineItemPerformanceConfigView(APIView):
    """CRUD for the legacy line-item performance target list."""
    permission_classes = [permissions.IsAuthenticated]

    def check_staff(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to manage line-item performance targets.")

    @staticmethod
    def payload(link):
        return {"id": link.pk, "category": link.category_id, "category_name": link.category.title,
                "line_item": link.line_item_id, "line_item_code": link.line_item.item_id,
                "line_item_name": link.line_item.description, "priority": link.priority,
                "base_value": link.base_value}

    def get(self, request, pk=None):
        self.check_staff(request)
        if pk is not None:
            link = LineItemsPerformance.objects.select_related("category", "line_item").filter(pk=pk).first()
            if not link:
                return Response({"detail": "Line item performance target was not found."}, status=status.HTTP_404_NOT_FOUND)
            return Response({**self.payload(link), "categories": [], "line_items": []})
        links = LineItemsPerformance.objects.select_related("category", "line_item").order_by("pk")
        categories = PerformanceSubCategory.objects.filter(is_active=True).select_related("category").order_by("category__title", "title")
        items = IODetails.objects.select_related("io").order_by("-pk")
        category_filter = request.query_params.get("category")
        if category_filter:
            configured = LineItemsPerformance.objects.filter(category_id=category_filter)
            exclude_pk = pk or request.query_params.get("exclude")
            if exclude_pk:
                configured = configured.exclude(pk=exclude_pk)
            items = items.exclude(pk__in=configured.values_list("line_item_id", flat=True))
        return Response({
            "count": links.count(),
            "results": [self.payload(link) for link in links],
            "categories": [{"id": row.pk, "label": row.title} for row in categories],
            "line_items": [{"id": row.pk, "label": f"{row.item_id} - {row.description}"} for row in items],
        })

    def post(self, request, pk=None):
        self.check_staff(request)
        return self.save_link(request)

    def patch(self, request, pk=None):
        self.check_staff(request)
        return self.save_link(request, pk)

    def delete(self, request, pk=None):
        self.check_staff(request)
        link = LineItemsPerformance.objects.filter(pk=pk).first()
        if not link:
            return Response({"detail": "Line item performance target was not found."}, status=status.HTTP_404_NOT_FOUND)
        link.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def save_link(self, request, pk=None):
        try:
            category = PerformanceSubCategory.objects.get(pk=request.data.get("category"))
            line_item = IODetails.objects.get(pk=request.data.get("line_item"))
            priority = int(request.data.get("priority"))
            raw_base = request.data.get("base_value")
            base_value = None if raw_base in (None, "") else float(raw_base)
            if priority < 0 or (base_value is not None and base_value < 0):
                raise ValueError
        except (PerformanceSubCategory.DoesNotExist, IODetails.DoesNotExist):
            return Response({"detail": "Choose a valid category and line item."}, status=status.HTTP_400_BAD_REQUEST)
        except (TypeError, ValueError):
            return Response({"detail": "Enter a valid priority and base value."}, status=status.HTTP_400_BAD_REQUEST)
        link = LineItemsPerformance.objects.filter(pk=pk).first() if pk is not None else LineItemsPerformance()
        if link is None:
            return Response({"detail": "Line item performance target was not found."}, status=status.HTTP_404_NOT_FOUND)
        duplicate_links = LineItemsPerformance.objects.filter(category=category, line_item=line_item)
        if pk is not None:
            duplicate_links = duplicate_links.exclude(pk=pk)
        duplicate = duplicate_links.exists()
        if duplicate:
            return Response({"detail": "This line item already has a target for the selected category."}, status=status.HTTP_400_BAD_REQUEST)
        link.category = category
        link.line_item = line_item
        link.priority = priority
        link.base_value = base_value
        link.save()
        return Response(self.payload(link), status=status.HTTP_200_OK if pk is not None else status.HTTP_201_CREATED)


class BulkReportUploadView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    required_headers = ["Advertiser ID", "Insertion Order ID", "Line Item ID", "Campaign ID", "Billable Impressions", "Clicks", "Revenue (Adv Currency)", "Media Cost (Advertiser Currency)", "Date"]

    def get(self, request):
        if not request.user.is_staff: raise PermissionDenied("Staff access is required to download report upload data.")
        if request.query_params.get("sample") != "1":
            headers = ["Campaign ID", "Campaign Name", "SubCampaign ID", "Subcampaign Name", "Insertion Order ID", "Insertion Order Name", "Line Item ID", "Line Item Name"]
            output = BytesIO()
            workbook = xlsxwriter.Workbook(output, {"in_memory": True})
            sheet = workbook.add_worksheet("Report")
            header_format = workbook.add_format({"bold": True})
            for column, title in enumerate(headers):
                sheet.write(0, column, title, header_format)
            items = IODetails.objects.select_related("io__sub_campaign__campaign").order_by("pk")
            for row_number, item in enumerate(items, start=1):
                campaign = item.io.sub_campaign.campaign
                sub_campaign = item.io.sub_campaign
                values = [campaign.campaign_id or f"CA{campaign.pk:05d}", campaign.name,
                    sub_campaign.booking_id, sub_campaign.name, item.io.order_id, item.io.name,
                    item.item_id, item.description]
                for column, value in enumerate(values):
                    sheet.write(row_number, column, value or "")
            sheet.freeze_panes(1, 0)
            sheet.autofilter(0, 0, max(items.count(), 1), len(headers) - 1)
            workbook.close()
            output.seek(0)
            response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            response["Content-Disposition"] = 'attachment; filename="Report.xlsx"'
            response["Cache-Control"] = "no-store, no-cache, must-revalidate"
            return response
        headers = self.required_headers + ["Viewable Impressions", "Measurable Impressions", "Start Views", "Complete Views", "1st Quartile Views", "Midpoint Views", "3rd Quartile Views"]
        output=io.StringIO(newline=""); writer=csv.DictWriter(output,fieldnames=headers); writer.writeheader()
        if request.query_params.get("sample") == "1":
            sample = LineItemReportingID.objects.select_related("line_item__io__sub_campaign__campaign__company").order_by("pk").first()
            if sample:
                item = sample.line_item
                campaign = item.io.sub_campaign.campaign
                writer.writerow({"Advertiser ID": campaign.company.client_id, "Insertion Order ID": item.io.order_id,
                    "Line Item ID": sample.report_id, "Campaign ID": campaign.campaign_id or f"CA{campaign.pk:05d}",
                    "Billable Impressions": 0, "Clicks": 0, "Revenue (Adv Currency)": 0,
                    "Media Cost (Advertiser Currency)": 0, "Date": date.today().strftime("%d/%m/%Y")})
            response=HttpResponse(output.getvalue(),content_type="text/csv; charset=utf-8")
            response["Content-Disposition"]='attachment; filename="sample_campaign_report.csv"'
            return response
        ids=LineItemReportingID.objects.select_related("line_item__io__sub_campaign__campaign__company").order_by("line_item__io__sub_campaign__campaign__company__name","line_item__io__order_id","line_item__item_id")
        for reporting_id in ids:
            item=reporting_id.line_item; campaign=item.io.sub_campaign.campaign
            writer.writerow({"Advertiser ID":campaign.company.client_id,"Insertion Order ID":item.io.order_id,"Line Item ID":reporting_id.report_id,"Campaign ID":campaign.campaign_id,"Date":"DD/MM/YYYY"})
        response=HttpResponse(output.getvalue(),content_type="text/csv; charset=utf-8")
        response["Content-Disposition"]='attachment; filename="available_campaign_report.csv"'
        return response

    def post(self, request):
        if not request.user.is_staff: raise PermissionDenied("Staff access is required to upload delivery reports.")
        upload=request.FILES.get("csv_file")
        if not upload or not upload.name.lower().endswith(".csv"):
            return Response({"detail":"Choose a CSV file."},status=status.HTTP_400_BAD_REQUEST)
        try: text=upload.read().decode("utf-8-sig")
        except UnicodeDecodeError: return Response({"detail":"CSV must use UTF-8 encoding."},status=status.HTTP_400_BAD_REQUEST)
        reader=csv.DictReader(io.StringIO(text)); headers=reader.fieldnames or []
        missing=[header for header in self.required_headers if header not in headers]
        if missing: return Response({"detail":"Required CSV headers are missing.","missing_headers":missing},status=status.HTTP_400_BAD_REQUEST)
        imported=0; errors=[]
        for row_number,row in enumerate(reader,start=2):
            try:
                with transaction.atomic():
                    reporting_id=LineItemReportingID.objects.select_related("line_item__io__sub_campaign__campaign","line_item__category__category").get(report_id=(row.get("Line Item ID") or "").strip())
                    item=reporting_id.line_item
                    order_code=(row.get("Insertion Order ID") or "").strip()
                    campaign_code=(row.get("Campaign ID") or "").strip()
                    advertiser=(row.get("Advertiser ID") or "").strip()
                    if order_code and order_code != item.io.order_id: raise ValueError("Insertion Order ID does not match this Line Item ID.")
                    expected_campaign_id=item.io.sub_campaign.campaign.campaign_id or f"CA{item.io.sub_campaign.campaign_id:05d}"
                    if campaign_code and campaign_code != expected_campaign_id: raise ValueError("Campaign ID does not match this Line Item ID.")
                    if advertiser and advertiser != item.io.sub_campaign.campaign.company.client_id: raise ValueError("Advertiser ID does not match this Line Item ID.")
                    report_date=datetime.strptime((row.get("Date") or "").strip(),"%d/%m/%Y").date()
                    if report_date>date.today(): raise ValueError("Report date cannot be in the future.")
                    impression=int((row.get("Billable Impressions") or "").replace(",","")); clicks=int((row.get("Clicks") or "0").replace(",",""))
                    if min(impression,clicks)<0: raise ValueError("Impressions and clicks must be non-negative.")
                    def number(name):
                        value=(row.get(name) or "0").replace(",","").replace("Rs.","").strip()
                        result=float(value or 0)
                        if result<0: raise ValueError(f"{name} cannot be negative.")
                        return result
                    budget=number("Revenue (Adv Currency)"); media_cost=number("Media Cost (Advertiser Currency)")
                    defaults={"impression":impression,"clicks":clicks,"budget":budget,"media_cost":media_cost}
                    optional={"Viewable Impressions":"viewable_impression","Measurable Impressions":"measurable_impression","Start Views":"video_start","Complete Views":"video_end","1st Quartile Views":"fist_quartile_view","Midpoint Views":"second_quartile_view","3rd Quartile Views":"third_quartile_view"}
                    for header,field in optional.items():
                        raw=row.get(header)
                        if raw not in (None,""):
                            parsed=int(raw.replace(",",""))
                            if parsed<0: raise ValueError(f"{header} cannot be negative.")
                            defaults[field]=parsed
                    if item.category_id and item.category.category_id in (1,2,3):
                        needed=["Viewable Impressions","Measurable Impressions","Start Views","Complete Views","1st Quartile Views","Midpoint Views","3rd Quartile Views"]
                        absent=[h for h in needed if not (row.get(h) or "").strip()]
                        if absent: raise ValueError("Missing required video/viewability values: "+", ".join(absent))
                    ReportingIdReports.objects.update_or_create(reporting=reporting_id,report_on=report_date,defaults=defaults)
                    imported+=1
            except LineItemReportingID.DoesNotExist: errors.append({"row":row_number,"message":"Line Item ID does not exist."})
            except (ValueError,TypeError) as exc: errors.append({"row":row_number,"message":str(exc)})
        return Response({"imported":imported,"failed":len(errors),"errors":errors})


class SubCampaignReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to view campaign reports.")
        sub_campaign = SubCampaign.objects.select_related("campaign__company").filter(pk=pk).first()
        if not sub_campaign:
            return Response({"detail": "Sub campaign was not found."}, status=status.HTTP_404_NOT_FOUND)
        show_budget = request.user.is_superuser or request.user.groups.filter(name__in=["Managers", "Clients"]).exists()
        items = IODetails.objects.select_related("io", "ad_metrics", "category__category__category", "ad_type").filter(io__sub_campaign=sub_campaign).order_by("io_id", "pk")
        line_items = []; booked = delivered = clicks = booked_budget = budget_spend = 0
        for item in items:
            reports = {r.report_on: r for r in item.reports.filter(report_on__range=(item.start_date, item.end_date))}
            daily = []; current = item.start_date
            from datetime import timedelta
            while current <= item.end_date:
                report = reports.get(current); impression = report.impression if report else 0; daily_clicks = report.clicks if report else 0
                is_cpm = item.ad_metrics.title.strip().upper() == "CPM"
                daily.append({"date": current, "impression": impression, "clicks": daily_clicks,
                    "ctr": round(daily_clicks * 100 / impression, 2) if impression else 0,
                    "budget": round(impression * item.unit_cost / 1000, 2),
                    "revenue": round(impression * item.unit_cost / 1000, 2) if is_cpm else round(daily_clicks * item.unit_cost, 2),
                    "video_start": report.video_start if report else 0, "video_end": report.video_end if report else 0,
                    "vcr": report.video_completion_rate() if report else 0,
                    "viewable": report.viewable_impression if report else 0, "measurable": report.measurable_impression if report else 0,
                    "viewability": report.viewability() if report else 0})
                current += timedelta(days=1)
            item_delivered = item.total_impression(); item_clicks = item.total_clicks()
            item_budget_spend = item.total_budget
            booked += item.volume; delivered += item_delivered; clicks += item_clicks
            booked_budget += item.net_cost or 0; budget_spend += item_budget_spend
            super_category_id = item.category.category.category_id if item.category_id else None
            line_items.append({"id": item.pk, "line_item_id": item.item_id, "description": item.description,
                "io_id": item.io.order_id, "io_name": item.io.name, "start_date": item.start_date, "end_date": item.end_date,
                "metric": item.ad_metrics.title, "booked_volume": item.volume, "delivered_volume": item_delivered,
                "clicks": item_clicks, "remaining_volume": max(item.volume - item_delivered, 0),
                "status": "Scheduled" if item.start_date > date.today() else "Completed" if item.end_date < date.today() else "Live",
                "ad_format": str(item.ad_type), "billing_currency": sub_campaign.campaign.company.billing_currency.iso_code_3,
                "unit_cost": item.unit_cost if show_budget else None, "net_cost": item.net_cost if show_budget else None,
                "budget_spend": round(item_budget_spend, 2) if show_budget else None,
                "daily_target": round(max(item.volume - (item_clicks if item.ad_metrics.title.strip().upper() != "CPM" else item_delivered), 0) / max((item.end_date - date.today()).days + 1, 1)) if item.end_date >= date.today() else 0,
                "total_days": (item.end_date - item.start_date).days + 1,
                "remaining_days": max((item.end_date - max(date.today(), item.start_date)).days + 1, 0) if item.end_date >= date.today() else 0,
                "show_viewability": super_category_id is not None,
                "show_video_completion": super_category_id not in (None, 2), "daily_reports": daily})
        insertion_orders = []
        for io in sub_campaign.insertion_order.all().order_by("pk"):
            io_items = [line_item for line_item in line_items if line_item["io_id"] == io.order_id]
            insertion_orders.append({"id": io.pk, "order_id": io.order_id, "name": io.name, "line_items": io_items})
        data = {"sub_campaign": {"id": sub_campaign.pk, "booking_id": sub_campaign.booking_id, "name": sub_campaign.name,
            "company": sub_campaign.campaign.company.name, "client_id": sub_campaign.campaign.company.client_id,
            "campaign": sub_campaign.campaign.name, "campaign_id": sub_campaign.campaign.campaign_id or f"CA{sub_campaign.campaign_id:05d}",
            "start_date": sub_campaign.start_date, "end_date": sub_campaign.end_date, "status": sub_campaign.status},
            "totals": {"booked_volume": booked, "delivered_volume": delivered, "remaining_volume": booked - delivered, "clicks": clicks,
                "booked_budget": round(booked_budget, 2), "budget_spend": round(budget_spend, 2)},
            "currency": sub_campaign.campaign.company.billing_currency.iso_code_3,
            "show_budget": show_budget, "line_items": line_items, "insertion_orders": insertion_orders}
        return Response(data)


class SubCampaignReportDownloadView(APIView):
    """Build the daily Excel report used by the legacy Sub Campaign admin."""
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to download campaign reports.")
        sub_campaign = SubCampaign.objects.select_related("campaign__company").filter(pk=pk).first()
        if not sub_campaign:
            return Response({"detail": "Sub campaign was not found."}, status=status.HTTP_404_NOT_FOUND)

        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        normal = workbook.add_format({"border": 1, "align": "center", "valign": "vcenter", "font_size": 10})
        merged = workbook.add_format({"bold": 1, "border": 1, "align": "center", "valign": "vcenter", "fg_color": "#fce5cd", "font_size": 10})
        used_names = set()

        def worksheet_name(value, fallback):
            base = slugify(value or fallback)[:31] or fallback[:31]
            name, suffix = base, 2
            while name.lower() in used_names:
                ending = f"-{suffix}"
                name = f"{base[:31-len(ending)]}{ending}"
                suffix += 1
            used_names.add(name.lower())
            return name

        items = IODetails.objects.select_related("io__sub_campaign", "io__campaign", "ad_metrics").filter(
            io__sub_campaign=sub_campaign
        ).prefetch_related("reports").order_by("io_id", "pk")
        orders = list(sub_campaign.insertion_order.all().order_by("pk"))
        created_sheets = 0
        for order in orders:
            order_items = [item for item in items if item.io_id == order.pk]
            basic_items = [item for item in order_items if item.category_id is None]
            if basic_items:
                sheet = workbook.add_worksheet(worksheet_name(order.order_id, f"io-{order.pk}"))
                created_sheets += 1
                for index, item in enumerate(basic_items):
                    col = index * 6
                    reports = {report.report_on: report for report in item.reports.all() if item.start_date <= report.report_on <= item.end_date}
                    delivered = item.total_clicks() if item.ad_metrics.title.strip().upper() == "CPC" else item.total_impression()
                    remaining = max(item.volume - delivered, 0)
                    days_left = max((item.end_date - max(date.today(), item.start_date)).days + 1, 0) if item.end_date >= date.today() else 0
                    daily_target = round(remaining / days_left) if days_left else 0
                    values = [
                        (2, col, item.start_date.strftime("%d %B, %Y"), normal),
                        (2, col+3, "Daily", normal),
                        (3, col, item.end_date.strftime("%d %B, %Y"), normal),
                        (3, col+3, item.volume, normal),
                        (4, col+3, delivered, normal), (5, col+3, remaining, normal), (6, col+3, daily_target, normal),
                        (7, col, "Daily Report", normal), (7, col+1, item.total_impression(), normal),
                        (7, col+2, item.total_clicks(), normal), (7, col+3, f"{item.total_ctr()}%", normal),
                        (8, col, "Date", normal), (8, col+1, "Impressions", normal),
                        (8, col+2, "Clicks", normal), (8, col+3, "CTR", normal),
                    ]
                    for row, column, value, fmt in values:
                        sheet.write(row, column, value, fmt)
                    metric_label = "Clicks" if item.ad_metrics.title.strip().upper() == "CPC" else "Impressions"
                    for row, label in ((3, f"Target {metric_label}"), (4, f"Achieved {metric_label}"), (5, f"Remaining {metric_label}"), (6, "Daily Target")):
                        sheet.merge_range(row, col+1, row, col+2, label, merged)
                    sheet.merge_range(2, col+1, 2, col+2, item.description, merged)
                    current = item.start_date
                    while current <= item.end_date:
                        report = reports.get(current)
                        impression = report.impression if report else 0
                        clicks = report.clicks if report else 0
                        row = 9 + (current - item.start_date).days
                        sheet.write(row, col, current.strftime("%d %B, %Y"), normal)
                        sheet.write(row, col+1, impression, normal); sheet.write(row, col+2, clicks, normal)
                        sheet.write(row, col+3, round(clicks * 100 / impression, 2) if impression else 0, normal)
                        current += timedelta(days=1)

            for item in (entry for entry in order_items if entry.category_id is not None):
                sheet = workbook.add_worksheet(worksheet_name(item.description, f"line-{item.pk}"))
                created_sheets += 1
                headers = ["Insertion Order", "Insertion Order ID", "Line Item", "Date", "Campaign", "Campaign ID", "Impressions", "Clicks", "Click Rate (CTR)", "Start views", "Complete Views", "Video Completion Rate (VCR)", "Viewable Impressions", "Measurable Impressions", "Viewability"]
                for col, header in enumerate(headers): sheet.write(0, col, header, merged)
                reports = {report.report_on: report for report in item.reports.all() if item.start_date <= report.report_on <= item.end_date}
                current = item.start_date
                while current <= item.end_date:
                    report = reports.get(current); impression = report.impression if report else 0; clicks = report.clicks if report else 0
                    row = 1 + (current - item.start_date).days
                    data = [order.name, order.order_id, item.description, current.strftime("%d %B, %Y"), sub_campaign.name, sub_campaign.booking_id,
                        impression, clicks, f"{round(clicks * 100 / impression, 2) if impression else 0} %",
                        report.video_start if report else 0, report.video_end if report else 0,
                        f"{report.video_completion_rate() if report else 0} %", report.viewable_impression if report else 0,
                        report.measurable_impression if report else 0, f"{report.viewability() if report else 0} %"]
                    for col, value in enumerate(data): sheet.write(row, col, value, normal)
                    current += timedelta(days=1)

        if not created_sheets:
            workbook.add_worksheet("No line items")
        workbook.close(); output.seek(0)
        response = HttpResponse(output.read(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        filename = slugify(sub_campaign.name[:30]) or f"sub-campaign-{pk}"
        response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
        return response
