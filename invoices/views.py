from datetime import date
from decimal import Decimal, InvalidOperation
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.core.mail import EmailMultiAlternatives
from django.http import HttpResponse
from django.template.loader import render_to_string
from django.conf import settings
from django.utils.http import content_disposition_header
from django.utils.dateparse import parse_date
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView
import base64
import os
import subprocess
from categories.models import ModeOfPayment, InvoiceCompanyAddress, InvoiceBankDetails, InvoiceAuthorizedPerson, AedExchangeRate, AedExchangeRateMonth
from company_details.models import CompanyDetails, CompanyContacts
from insertion_order.models import Campaigns
from .calculations import generate_invoices, invoice_amount_calculation
from .models import BillingLineItems, InvoiceCampaign, Invoices, OtherCharges, PaymentHistory, ServiceCharges
from .serializers import InvoiceSerializer, PaymentHistorySerializer


def is_client(user):
    return user.groups.filter(name="Clients").exists() or user.groups.filter(pk=2).exists()

def require_staff(request):
    if not request.user.is_staff:
        raise PermissionDenied("Staff access is required for this invoice action.")

class InvoicePagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 200

class InvoiceListView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = InvoicePagination
    def get(self, request):
        queryset = Invoices.objects.select_related("company", "company__billing_currency", "contact_person").prefetch_related("payment_history", "campaigns").all()
        if is_client(request.user):
            queryset = queryset.filter(company__user=request.user, is_approved=True)
        else:
            require_staff(request)
        total_count = queryset.count()
        bucket = request.query_params.get("bucket", "all")
        today = date.today()
        if bucket == "not-paid": queryset = queryset.filter(status="Not Paid", due_date__gte=today)
        elif bucket == "overdue": queryset = queryset.filter(status="Not Paid", due_date__lt=today)
        elif bucket == "partial": queryset = queryset.filter(status="Partial Paid", due_date__gte=today)
        elif bucket == "partial-overdue": queryset = queryset.filter(status="Partial Paid", due_date__lt=today)
        elif bucket == "paid": queryset = queryset.filter(status="Paid")
        search = request.query_params.get("search", "").strip()
        if search: queryset = queryset.filter(Q(invoice_no__icontains=search) | Q(company__name__icontains=search) | Q(company__client_id__icontains=search))
        status_filter = request.query_params.get("status")
        if status_filter: queryset = queryset.filter(status=status_filter)
        after = parse_date(request.query_params.get("invoice_after", ""))
        before = parse_date(request.query_params.get("invoice_before", ""))
        if after: queryset = queryset.filter(invoice_on__gte=after)
        if before: queryset = queryset.filter(invoice_on__lte=before)
        available_months = list(queryset.order_by("-invoice_on").dates("invoice_on", "month", order="DESC").values_list("invoice_on", flat=True)[:24])
        available_years = list(queryset.order_by("-invoice_on").dates("invoice_on", "year", order="DESC").values_list("invoice_on", flat=True))
        month_value = request.query_params.get("invoice_month", "")
        month_date = parse_date(month_value + "-01") if len(month_value) == 7 else None
        if month_date: queryset = queryset.filter(invoice_on__year=month_date.year, invoice_on__month=month_date.month)
        year_value = request.query_params.get("invoice_year", "")
        if year_value.isdigit() and len(year_value) == 4: queryset = queryset.filter(invoice_on__year=int(year_value))
        summary = {
            "billing": queryset.aggregate(value=Sum("billing_amount"))["value"] or 0,
            "discount": queryset.aggregate(value=Sum("additional_discount"))["value"] or 0,
        }
        summary["paid"] = PaymentHistory.objects.filter(invoice__in=queryset.values("pk")).aggregate(value=Sum("amount"))["value"] or 0
        summary["balance"] = round(float(summary["billing"]) - float(summary["paid"]), 2)
        queryset = queryset.order_by("-invoice_on", "-pk")
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = InvoiceSerializer(page, many=True)
        response = paginator.get_paginated_response(serializer.data)
        response.data["total_count"] = total_count
        response.data["summary"] = summary
        response.data["months"] = [month.strftime("%Y-%m") for month in available_months]
        response.data["years"] = list(dict.fromkeys(year.year for year in available_years))
        return response

    def post(self, request):
        require_staff(request)
        data = request.data
        required = (
            "invoice_no", "company", "contact_person", "total_amount", "due_date",
            "additional_discount", "total_discount", "billing_amount", "vat_tax_amount",
            "gst_amount", "invoice_on", "invoice_from", "invoice_to", "status",
            "invoice_type", "campaigns",
        )
        missing = [field for field in required if not str(data.get(field, "")).strip()]
        if missing:
            return Response({field: "This field is required." for field in missing}, status=status.HTTP_400_BAD_REQUEST)
        company = CompanyDetails.objects.filter(pk=data.get("company"), is_active=True).first()
        contact = CompanyContacts.objects.filter(pk=data.get("contact_person"), company=company, is_active=True).first() if company else None
        if not company: return Response({"company": "Choose an active company."}, status=status.HTTP_400_BAD_REQUEST)
        if not contact: return Response({"contact_person": "Choose a contact belonging to this company."}, status=status.HTTP_400_BAD_REQUEST)
        dates = {}
        for field in ("due_date", "invoice_on", "invoice_from", "invoice_to", "invoice_month"):
            value = data.get(field)
            dates[field] = parse_date(str(value)) if value else None
            if value and not dates[field]: return Response({field: "Enter a valid date."}, status=status.HTTP_400_BAD_REQUEST)
        campaign_ids = data.getlist("campaigns") if hasattr(data, "getlist") else data.get("campaigns", [])
        if not isinstance(campaign_ids, list) or not campaign_ids:
            return Response({"campaigns": "Select at least one campaign."}, status=status.HTTP_400_BAD_REQUEST)
        if any(not str(campaign_id).isdigit() for campaign_id in campaign_ids):
            return Response({"campaigns": "Select valid campaigns."}, status=status.HTTP_400_BAD_REQUEST)
        campaigns = Campaigns.objects.filter(pk__in=campaign_ids, company=company, is_active=True)
        if campaigns.count() != len(set(map(str, campaign_ids))):
            return Response({"campaigns": "Select active campaigns belonging to the chosen company."}, status=status.HTTP_400_BAD_REQUEST)
        numeric_fields = ("total_amount", "additional_discount", "total_discount", "billing_amount", "vat_tax_amount", "gst_amount")
        numeric = {}
        for field in numeric_fields:
            try:
                amount = Decimal(str(data.get(field) or 0))
                if not amount.is_finite():
                    raise InvalidOperation
                numeric[field] = amount
            except (TypeError, ValueError, InvalidOperation): return Response({field: "Enter a valid amount."}, status=status.HTTP_400_BAD_REQUEST)
            if numeric[field] < 0: return Response({field: "Amount cannot be negative."}, status=status.HTTP_400_BAD_REQUEST)
        rates = {}
        for field in ("vat_tax", "gst"):
            try:
                raw_rate = Decimal(str(data[field])) if data.get(field) not in (None, "") else None
                rates[field] = int(raw_rate) if raw_rate is not None and raw_rate == raw_rate.to_integral_value() else None
            except (TypeError, ValueError, InvalidOperation):
                return Response({field: "Enter a whole-number tax percentage."}, status=status.HTTP_400_BAD_REQUEST)
            if data.get(field) not in (None, "") and rates[field] is None:
                return Response({field: "Enter a whole-number tax percentage."}, status=status.HTTP_400_BAD_REQUEST)
            if rates[field] is not None and not 0 <= rates[field] <= 100:
                return Response({field: "Tax percentage must be between 0 and 100."}, status=status.HTTP_400_BAD_REQUEST)
        for field, model in (("from_company_address", InvoiceCompanyAddress), ("from_company_bank", InvoiceBankDetails), ("authorized_person", InvoiceAuthorizedPerson)):
            value = data.get(field)
            option_query = model.objects.filter(pk=value)
            if field in ("from_company_address", "from_company_bank"):
                option_query = option_query.filter(is_active=True)
            if value not in (None, "") and not option_query.exists():
                return Response({field: "Choose a valid option."}, status=status.HTTP_400_BAD_REQUEST)
        invoice_type = data.get("invoice_type") or company.invoice_type
        if invoice_type not in ("single", "multiple"):
            return Response({"invoice_type": "Choose Single or Multiple."}, status=status.HTTP_400_BAD_REQUEST)
        invoice_status = data.get("status") or "Not Paid"
        if invoice_status not in ("Not Paid", "Partial Paid", "Paid"):
            return Response({"status": "Choose a valid payment status."}, status=status.HTTP_400_BAD_REQUEST)
        invoice_no = str(data["invoice_no"]).strip()
        if Invoices.objects.filter(invoice_no=invoice_no).exists():
            return Response({"invoice_no": "This invoice number already exists."}, status=status.HTTP_400_BAD_REQUEST)
        approved_value = data.get("is_approved", False)
        if isinstance(approved_value, str):
            approved_value = approved_value.strip().lower() in ("1", "true", "yes", "on")
        try:
            with transaction.atomic():
                invoice = Invoices.objects.create(
                    invoice_no=invoice_no, company=company, contact_person=contact,
                    from_company_address_id=data.get("from_company_address") or None,
                    from_company_bank_id=data.get("from_company_bank") or None,
                    authorized_person_id=data.get("authorized_person") or None,
                    due_date=dates["due_date"], invoice_on=dates["invoice_on"],
                    invoice_from=dates["invoice_from"], invoice_to=dates["invoice_to"],
                    invoice_month=dates["invoice_month"], invoice_type=invoice_type,
                    total_amount=numeric["total_amount"], additional_discount=numeric["additional_discount"],
                    total_discount=numeric["total_discount"], billing_amount=numeric["billing_amount"],
                    vat_tax=rates["vat_tax"], gst=rates["gst"], vat_tax_amount=numeric["vat_tax_amount"],
                    gst_amount=numeric["gst_amount"], status=invoice_status,
                    is_approved=bool(approved_value),
                )
                invoice.campaigns.set(campaigns)
        except IntegrityError as exc:
            if "invoice_no" in str(exc).lower() or "unique" in str(exc).lower():
                return Response({"invoice_no": "This invoice number already exists."}, status=status.HTTP_400_BAD_REQUEST)
            raise
        return Response(InvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)

class InvoiceOptionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        require_staff(request)
        company_id = request.query_params.get("company")
        # Legacy invoice creation exposes the contact list before a company is
        # selected. Once a company is selected, narrow the list to its contacts.
        contacts = CompanyContacts.objects.filter(is_active=True)
        if company_id:
            contacts = contacts.filter(company_id=company_id)
        campaigns = Campaigns.objects.filter(company_id=company_id, is_active=True) if company_id else Campaigns.objects.none()
        return Response({
              "companies": [{"id": c.pk, "label": c.name, "invoice_type": c.invoice_type} for c in CompanyDetails.objects.filter(is_active=True).order_by("name")],
            "modes_of_payment": [{"id": m.pk, "label": m.title} for m in ModeOfPayment.objects.filter(is_active=True).order_by("title")],
            "invoice_addresses": [{"id": x.pk, "label": x.company_name} for x in InvoiceCompanyAddress.objects.filter(is_active=True).order_by("company_name")],
            "invoice_banks": [{"id": x.pk, "label": str(x)} for x in InvoiceBankDetails.objects.filter(is_active=True).order_by("bank_name")],
            "authorized_persons": [{"id": x.pk, "label": x.name} for x in InvoiceAuthorizedPerson.objects.order_by("name")],
              "contacts": [{"id": x.pk, "label": str(x)} for x in contacts.order_by("name")],
            "campaigns": [{"id": x.pk, "label": f"{x.campaign_id or ''} - {x.name}".strip(" -")} for x in campaigns.order_by("name")],
        })

class InvoiceGenerateView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def post(self, request):
        require_staff(request)
        company = CompanyDetails.objects.filter(pk=request.data.get("company"), is_active=True).first()
        if not company: return Response({"detail": "Choose an active company."}, status=status.HTTP_400_BAD_REQUEST)
        month = parse_date(str(request.data.get("invoice_month", "")))
        if not month: return Response({"detail": "Enter an invoice month."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            invoices, created, updated = generate_invoices(company, month)
        except ValueError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"created": created, "updated": updated, "invoices": InvoiceSerializer(invoices, many=True).data}, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)

class InvoicePaymentView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def post(self, request, pk):
        require_staff(request)
        invoice = Invoices.objects.filter(pk=pk).first()
        if not invoice: return Response({"detail": "Invoice was not found."}, status=status.HTTP_404_NOT_FOUND)
        try: amount = float(request.data.get("amount"))
        except (TypeError, ValueError): return Response({"amount": "Enter a valid payment amount."}, status=status.HTTP_400_BAD_REQUEST)
        if amount <= 0: return Response({"amount": "Payment amount must be greater than zero."}, status=status.HTTP_400_BAD_REQUEST)
        mode = ModeOfPayment.objects.filter(pk=request.data.get("mode_of_payment"), is_active=True).first()
        if not mode: return Response({"mode_of_payment": "Choose an active payment mode."}, status=status.HTTP_400_BAD_REQUEST)
        paid_on = parse_date(str(request.data.get("date", "")))
        if not paid_on: return Response({"date": "Enter a valid payment date."}, status=status.HTTP_400_BAD_REQUEST)
        with transaction.atomic():
            payment = PaymentHistory.objects.create(invoice=invoice, mode_of_payment=mode, amount=amount, date=paid_on, additional_info=request.data.get("additional_info", ""))
            paid = invoice.payment_history.aggregate(amount=Sum("amount"))["amount"] or 0
            invoice.status = "Paid" if paid >= invoice.total_pay_amount() else "Partial Paid"
            invoice.save(update_fields=("status", "updated_on"))
        return Response({"payment": PaymentHistorySerializer(payment).data, "invoice": InvoiceSerializer(invoice).data}, status=status.HTTP_201_CREATED)

class InvoiceApprovalView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def post(self, request, pk):
        require_staff(request)
        invoice = Invoices.objects.filter(pk=pk).first()
        if not invoice: return Response({"detail": "Invoice was not found."}, status=status.HTTP_404_NOT_FOUND)
        invoice.is_approved = True
        invoice.save(update_fields=("is_approved", "updated_on"))
        return Response(InvoiceSerializer(invoice).data)

class InvoiceBulkActionView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        require_staff(request)
        action = request.data.get("action")
        invoice_ids = request.data.get("invoice_ids")
        if action != "delete":
            return Response({"detail": "Choose a supported invoice action."}, status=status.HTTP_400_BAD_REQUEST)
        if not isinstance(invoice_ids, list) or not invoice_ids:
            return Response({"invoice_ids": "Select at least one invoice."}, status=status.HTTP_400_BAD_REQUEST)
        if len(invoice_ids) > 200 or any(not str(invoice_id).isdigit() for invoice_id in invoice_ids):
            return Response({"invoice_ids": "Provide up to 200 valid invoice IDs."}, status=status.HTTP_400_BAD_REQUEST)
        invoices = Invoices.objects.filter(pk__in=invoice_ids)
        deleted = invoices.count()
        invoice_pks = list(invoices.values_list("pk", flat=True))
        with transaction.atomic():
            # These legacy tables have restrictive DB-level foreign keys, so
            # remove dependent rows explicitly before deleting invoice rows.
            InvoiceCampaign.objects.filter(invoices_id__in=invoice_pks).delete()
            BillingLineItems.objects.filter(invoice_id__in=invoice_pks).delete()
            PaymentHistory.objects.filter(invoice_id__in=invoice_pks).delete()
            OtherCharges.objects.filter(invoice_id__in=invoice_pks).delete()
            ServiceCharges.objects.filter(invoice_id__in=invoice_pks).delete()
            invoices.delete()
        return Response({"deleted": deleted})


class InvoicePdfView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        invoice = Invoices.objects.select_related(
            "company", "company__billing_currency", "contact_person", "contact_person__country",
            "from_company_address", "from_company_bank", "authorized_person",
        ).prefetch_related(
            "campaigns", "line_items__line_item__io", "line_items__ad_metrics", "line_items__ad_type",
            "payment_history__mode_of_payment", "other_charges",
        ).filter(pk=pk).first()
        if not invoice:
            return Response({"detail": "Invoice was not found."}, status=status.HTTP_404_NOT_FOUND)
        if is_client(request.user):
            if invoice.company.user_id != request.user.pk or not invoice.is_approved:
                raise PermissionDenied("This invoice is not available to this account.")
        else:
            require_staff(request)

        # Keep the PDF data in sync with the legacy GenerateInvoiceView, which
        # recalculates invoice totals before rendering invoice_template.html.
        invoice_amount_calculation(invoice)
        show_po = invoice.campaigns.filter(purchase_order_no__isnull=False).exclude(purchase_order_no="").exists()

        executable = os.getenv("WKHTMLTOPDF_PATH") or (r"C:\Program Files\wkhtmltopdf\bin\wkhtmltopdf.exe" if os.name == "nt" else "/usr/bin/wkhtmltopdf")
        if not os.path.isfile(executable):
            return Response({"detail": "PDF generator is not installed. Configure WKHTMLTOPDF_PATH."}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        logo_path = os.path.join(settings.BASE_DIR, "insertion_order", "static", "insertion_order", "logo.png")
        logo_data = ""
        if os.path.isfile(logo_path):
            with open(logo_path, "rb") as logo_file:
                logo_data = "data:image/png;base64," + base64.b64encode(logo_file.read()).decode("ascii")
        signature_data = seal_data = ""
        invoice_assets = os.path.join(settings.BASE_DIR, "invoices", "static", "invoices")
        for filename, target in (("default_signature.png", "signature"), ("default_seal.png", "seal")):
            asset_path = os.path.join(invoice_assets, filename)
            if os.path.isfile(asset_path):
                with open(asset_path, "rb") as image_file:
                    encoded = "data:image/png;base64," + base64.b64encode(image_file.read()).decode("ascii")
                if target == "signature": signature_data = encoded
                else: seal_data = encoded
        person = invoice.authorized_person
        if person:
            for image_field, target in ((person.person_sign, "signature"), (person.company_logo_sign, "seal")):
                try:
                    if not image_field:
                        continue
                    with image_field.open("rb") as image_file:
                        encoded = "data:image/png;base64," + base64.b64encode(image_file.read()).decode("ascii")
                    if target == "signature": signature_data = encoded
                    else: seal_data = encoded
                except (OSError, ValueError):
                    pass
        aed_conversion = None
        use_aed_template = request.query_params.get("aed") == "1"
        if use_aed_template and getattr(invoice.company, "enable_aed_invoice", False):
            code = invoice.company.billing_currency.iso_code_3
            month = AedExchangeRateMonth.objects.filter(month=invoice.invoice_to.month, year=invoice.invoice_to.year).first()
            rate = AedExchangeRate.objects.filter(month=month, currency__code=code, is_active=True).first() if month and code != "AED" else None
            if rate:
                aed_conversion = {"original_amount": invoice.total_pay_amount(), "original_currency": code,
                                  "exchange_rate": float(rate.exchange_rate), "aed_amount": round(invoice.total_pay_amount() * float(rate.exchange_rate), 2)}
        template_name = "invoices/invoice_pdf_aed.html" if use_aed_template else "invoices/invoice_pdf.html"
        html = render_to_string(template_name, {
            "pagesize": "A4", "invoice": invoice, "show_po": show_po, "aed_conversion": aed_conversion,
            "lines": invoice.line_items.all(), "logo_data": logo_data,
            "signature_data": signature_data, "seal_data": seal_data,
            "currency": invoice.company.billing_currency.currency_symbols or invoice.company.billing_currency.iso_code_3,
        })
        try:
            result = subprocess.run(
                [executable, "--quiet", "--encoding", "utf-8", "--enable-local-file-access", "-", "-"],
                input=html.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return Response({"detail": f"Invoice PDF generation failed: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        if result.returncode or not result.stdout.startswith(b"%PDF"):
            reason = result.stderr.decode("utf-8", errors="replace")[-1000:]
            return Response({"detail": f"Invoice PDF generation failed. {reason}"}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        response = HttpResponse(result.stdout, content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=False, filename=f"{invoice.invoice_no}.pdf"
        )
        return response


class InvoiceEmailView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request, pk):
        require_staff(request)
        invoice = Invoices.objects.select_related("company").prefetch_related("campaigns").filter(pk=pk).first()
        if not invoice: return Response({"detail": "Invoice was not found."}, status=status.HTTP_404_NOT_FOUND)
        company = invoice.company
        if not invoice.is_approved:
            return Response({"detail": "Approve the invoice before sending it."}, status=status.HTTP_400_BAD_REQUEST)
        to = [item.strip() for item in (company.default_email_send_to or "").split(",") if item.strip()]
        cc = [item.strip() for item in (company.default_email_send_cc or "").split(",") if item.strip()]
        return Response({"invoice_no": invoice.invoice_no, "company": company.name, "to": to, "cc": cc,
                         "subject": f"Invoice {invoice.invoice_no} - {company.name}",
                         "campaigns": list(invoice.campaigns.values_list("name", flat=True)),
                         "show_campaign_name": company.show_campaign_name_in_email})

    def post(self, request, pk):
        require_staff(request)
        invoice = Invoices.objects.select_related("company").prefetch_related("campaigns").filter(pk=pk).first()
        if not invoice: return Response({"detail": "Invoice was not found."}, status=status.HTTP_404_NOT_FOUND)
        if not invoice.is_approved: return Response({"detail": "Approve the invoice before sending it."}, status=status.HTTP_400_BAD_REQUEST)
        company = invoice.company
        to = [item.strip() for item in (request.data.get("to") or company.default_email_send_to or "").split(",") if item.strip()]
        cc = [item.strip() for item in (request.data.get("cc") or company.default_email_send_cc or "").split(",") if item.strip()]
        if not to: return Response({"detail": f"No recipient email is configured for {company.name}."}, status=status.HTTP_400_BAD_REQUEST)
        show_campaigns = request.data.get("show_campaign_name", company.show_campaign_name_in_email)
        campaign_text = "\n".join(invoice.campaigns.values_list("name", flat=True)) if show_campaigns else ""
        currency_code = company.billing_currency.iso_code_3 if company.billing_currency_id else ""
        plain = (f"Dear {company.name},\n\nPlease find invoice {invoice.invoice_no} attached.\n"
                 f"Billing period: {invoice.invoice_from:%d %b %Y} to {invoice.invoice_to:%d %b %Y}\n"
                 f"Amount due: {invoice.total_pay_amount():,.2f} {currency_code}\n"
                 f"Due date: {invoice.due_date:%d %b %Y}\n" + (f"\nCampaigns:\n{campaign_text}\n" if campaign_text else ""))
        html = "<br>".join(plain.splitlines())
        message = EmailMultiAlternatives(request.data.get("subject") or f"Invoice {invoice.invoice_no} - {company.name}", plain,
                                         settings.DEFAULT_FROM_EMAIL, to, cc=cc or None)
        message.attach_alternative(html, "text/html")
        message.body = plain
        try:
            from .pdf import render_invoice_pdf_bytes
            message.attach(f"{invoice.invoice_no}.pdf", render_invoice_pdf_bytes(invoice), "application/pdf")
            message.send(fail_silently=False)
        except Exception as exc:
            return Response({"detail": f"Invoice email could not be sent: {exc}"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        return Response({"detail": f"Invoice email sent to {', '.join(to)}."})
