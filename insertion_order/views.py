from datetime import date, datetime
from calendar import monthrange
import csv
import io

from django.db.models import Q
from django.db import transaction
from django.http import HttpResponse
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

from categories.models import AdsFormats, Ethnicity, MediaTypeSubCategory, Metrics, PaymentTerms, PerformanceCategory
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
    page_size = 100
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
    queryset = InsertionOrders.objects.select_related("sub_campaign", "sub_campaign__campaign", "sub_campaign__campaign__company", "contact_person", "payment_term").all()
    serializer_class = InsertionOrderSerializer
    search_fields = ("order_id", "name", "work_order_no", "sub_campaign__name", "sub_campaign__campaign__name", "sub_campaign__campaign__company__name")
    filter_fields = (("status", "status"), ("sub_campaign", "sub_campaign_id"))

    def perform_create(self, serializer):
        sub_campaign = serializer.validated_data["sub_campaign"]
        serializer.save(order_id=generate_order_id(sub_campaign.campaign.company), order_taken_by=self.request.user)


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
        return Response({
            "companies": [{"id": row.pk, "label": f"{row.client_id} - {row.name}"} for row in CompanyDetails.objects.filter(is_active=True).order_by("client_id")],
            "campaigns": [{"id": row.pk, "label": f"{row.campaign_id or '-'} — {row.name}", "company_id": row.company_id} for row in Campaigns.objects.order_by("-id")],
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


class LineItemPerformanceReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        if not request.user.is_staff: raise PermissionDenied("Staff access is required to view line-item performance.")
        categories = PerformanceCategory.objects.filter(is_active=True).order_by("title")
        category_id = request.query_params.get("category")
        selected = categories.filter(pk=category_id).first() if category_id else None
        links = LineItemsPerformance.objects.select_related("category", "line_item__io__sub_campaign__campaign").filter(category__category=selected) if selected else LineItemsPerformance.objects.none()
        rows=[]
        for link in links.distinct():
            item=link.line_item
            archived=item.total_ctr() if link.category_id == 1 else item.total_viewability()
            target=link.base_value or 0
            difference=round(abs(archived-target),2)
            rows.append({"campaign_id":item.io.sub_campaign.campaign.campaign_id,"campaign":item.io.sub_campaign.campaign.name,
                "sub_campaign_id":item.io.sub_campaign.booking_id,"sub_campaign":item.io.sub_campaign.name,
                "io_id":item.io.order_id,"io":item.io.name,"line_item_id":item.item_id,"line_item":item.description,
                "booked_volume":item.volume,"delivered_volume":item.total_impression(),"clicks":item.total_clicks(),
                "category_id":link.category.category_id,"category":link.category.title,"target":target,"archived":archived,
                "performance":"Over Performance" if archived>target else "Under Performance",
                "is_under":archived<=target,"percentage":round(difference*100/target,2) if target else 0})
        return Response({"categories":[{"id":c.pk,"label":c.title} for c in categories],"selected_category":int(category_id) if category_id and selected else None,"count":len(rows),"results":rows})


class BulkReportUploadView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    required_headers = ["Advertiser ID", "Insertion Order ID", "Line Item ID", "Campaign ID", "Billable Impressions", "Clicks", "Revenue (Adv Currency)", "Media Cost (Advertiser Currency)", "Date"]

    def get(self, request):
        if not request.user.is_staff: raise PermissionDenied("Staff access is required to download report upload data.")
        headers = self.required_headers + ["Viewable Impressions", "Measurable Impressions", "Start Views", "Complete Views", "1st Quartile Views", "Midpoint Views", "3rd Quartile Views"]
        output=io.StringIO(newline=""); writer=csv.DictWriter(output,fieldnames=headers); writer.writeheader()
        ids=LineItemReportingID.objects.select_related("line_item__io__sub_campaign__campaign__company").order_by("line_item__io__sub_campaign__campaign__company__name","line_item__io__order_id","line_item__item_id")
        for reporting_id in ids:
            item=reporting_id.line_item; campaign=item.io.sub_campaign.campaign
            writer.writerow({"Advertiser ID":campaign.company.client_id,"Insertion Order ID":item.io.order_id,"Line Item ID":reporting_id.report_id,"Campaign ID":campaign.campaign_id,"Date":"DD/MM/YYYY"})
        response=HttpResponse(output.getvalue(),content_type="text/csv; charset=utf-8")
        response["Content-Disposition"]='attachment; filename="available_line_item_reports.csv"'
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
        items = IODetails.objects.select_related("io", "ad_metrics").filter(io__sub_campaign=sub_campaign).order_by("io_id", "pk")
        line_items = []; booked = delivered = clicks = 0
        for item in items:
            reports = {r.report_on: r for r in item.reports.filter(report_on__range=(item.start_date, item.end_date))}
            daily = []; current = item.start_date
            from datetime import timedelta
            while current <= item.end_date:
                report = reports.get(current); impression = report.impression if report else 0; daily_clicks = report.clicks if report else 0
                is_cpm = item.ad_metrics.title.strip().upper() == "CPM"
                daily.append({"date": current, "impression": impression, "clicks": daily_clicks,
                    "ctr": round(daily_clicks * 100 / impression, 2) if impression else 0,
                    "revenue": round(impression * item.unit_cost / 1000, 2) if is_cpm else round(daily_clicks * item.unit_cost, 2),
                    "video_start": report.video_start if report else 0, "video_end": report.video_end if report else 0,
                    "vcr": report.video_completion_rate() if report else 0,
                    "viewable": report.viewable_impression if report else 0, "measurable": report.measurable_impression if report else 0,
                    "viewability": report.viewability() if report else 0})
                current += timedelta(days=1)
            item_delivered = item.total_impression(); item_clicks = item.total_clicks()
            booked += item.volume; delivered += item_delivered; clicks += item_clicks
            line_items.append({"id": item.pk, "line_item_id": item.item_id, "description": item.description,
                "io_id": item.io.order_id, "io_name": item.io.name, "start_date": item.start_date, "end_date": item.end_date,
                "metric": item.ad_metrics.title, "booked_volume": item.volume, "delivered_volume": item_delivered,
                "clicks": item_clicks, "remaining_volume": max(item.volume - item_delivered, 0),
                "unit_cost": item.unit_cost if show_budget else None, "net_cost": item.net_cost if show_budget else None, "daily_reports": daily})
        data = {"sub_campaign": {"id": sub_campaign.pk, "booking_id": sub_campaign.booking_id, "name": sub_campaign.name,
            "company": sub_campaign.campaign.company.name, "client_id": sub_campaign.campaign.company.client_id,
            "campaign": sub_campaign.campaign.name, "campaign_id": sub_campaign.campaign.campaign_id or f"CA{sub_campaign.campaign_id:05d}",
            "start_date": sub_campaign.start_date, "end_date": sub_campaign.end_date, "status": sub_campaign.status},
            "totals": {"booked_volume": booked, "delivered_volume": delivered, "remaining_volume": max(booked - delivered, 0), "clicks": clicks},
            "show_budget": show_budget, "line_items": line_items}
        if request.query_params.get("format") == "xlsx":
            return self.export_xlsx(sub_campaign, data)
        return Response(data)

    @staticmethod
    def export_xlsx(sub_campaign, data):
        output = BytesIO(); workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        heading = workbook.add_format({"bold": True, "bg_color": "#FCE5CD", "border": 1, "align": "center"})
        cell = workbook.add_format({"border": 1, "align": "center"})
        for index, item in enumerate(data["line_items"]):
            name = slugify(item["description"][:24])[:31] or f"LineItem{index + 1}"
            sheet = workbook.add_worksheet(name)
            summary = [("Start Date", item["start_date"]), ("Line Item", item["description"]), ("End Date", item["end_date"]),
                ("Target Volume", item["booked_volume"]), ("Achieved Volume", item["delivered_volume"]),
                ("Remaining Volume", item["remaining_volume"]), ("Total Clicks", item["clicks"])]
            if data["show_budget"]: summary.extend([("Unit Cost", item["unit_cost"]), ("Net Cost", item["net_cost"])])
            for row, (label, value) in enumerate(summary):
                sheet.write(row, 0, label, heading); sheet.write(row, 1, value.isoformat() if hasattr(value, "isoformat") else value, cell)
            row = len(summary) + 1
            headers = ["Date", "Impressions", "Clicks", "CTR", "Start Views", "Complete Views", "VCR", "Viewable Impressions", "Measurable Impressions", "Viewability"]
            if data["show_budget"]: headers.append("Revenue")
            for col, value in enumerate(headers): sheet.write(row, col, value, heading)
            for report in item["daily_reports"]:
                row += 1
                values = [report["date"], report["impression"], report["clicks"], report["ctr"], report["video_start"], report["video_end"], report["vcr"], report["viewable"], report["measurable"], report["viewability"]]
                if data["show_budget"]: values.append(report["revenue"])
                for col, value in enumerate(values): sheet.write(row, col, value.isoformat() if hasattr(value, "isoformat") else value, cell)
            sheet.freeze_panes(len(summary) + 2, 0); sheet.set_column(0, len(headers) - 1, 18)
        workbook.close()
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{slugify(sub_campaign.name) or "campaign-report"}.xlsx"'
        return response
