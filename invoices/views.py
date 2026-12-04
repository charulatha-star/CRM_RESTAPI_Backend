from datetime import date
from django.db import transaction
from django.db.models import Q, Sum
from django.utils.dateparse import parse_date
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response
from rest_framework.views import APIView
from categories.models import ModeOfPayment, InvoiceCompanyAddress, InvoiceBankDetails, InvoiceAuthorizedPerson
from company_details.models import CompanyDetails
from .calculations import generate_invoices, invoice_amount_calculation
from .models import Invoices, PaymentHistory
from .serializers import InvoiceSerializer, BillingLineSerializer, PaymentHistorySerializer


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
        queryset = queryset.order_by("-invoice_on", "-pk")
        paginator = self.pagination_class()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = InvoiceSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

class InvoiceOptionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        require_staff(request)
        return Response({
            "companies": [{"id": c.pk, "label": f"{c.client_id} ? {c.name}", "invoice_type": c.invoice_type} for c in CompanyDetails.objects.filter(is_active=True).order_by("name")],
            "modes_of_payment": [{"id": m.pk, "label": m.title} for m in ModeOfPayment.objects.filter(is_active=True).order_by("title")],
            "invoice_addresses": [{"id": x.pk, "label": x.company_name} for x in InvoiceCompanyAddress.objects.filter(is_active=True).order_by("company_name")],
            "invoice_banks": [{"id": x.pk, "label": str(x)} for x in InvoiceBankDetails.objects.filter(is_active=True).order_by("bank_name")],
            "authorized_persons": [{"id": x.pk, "label": x.name} for x in InvoiceAuthorizedPerson.objects.order_by("name")],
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

class InvoiceDetailView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get_invoice(self, request, pk):
        queryset = Invoices.objects.select_related("company", "company__billing_currency", "contact_person").prefetch_related("campaigns", "line_items__line_item__io", "payment_history__mode_of_payment")
        invoice = queryset.filter(pk=pk).first()
        if not invoice: raise PermissionDenied("Invoice was not found.")
        if is_client(request.user):
            if invoice.company.user_id != request.user.pk or not invoice.is_approved: raise PermissionDenied("This invoice is not available to this account.")
        else: require_staff(request)
        return invoice
    def get(self, request, pk):
        invoice = self.get_invoice(request, pk)
        return Response({"invoice": InvoiceSerializer(invoice).data, "line_items": BillingLineSerializer(invoice.line_items.all(), many=True).data, "payments": PaymentHistorySerializer(invoice.payment_history.all(), many=True).data})
    def patch(self, request, pk):
        require_staff(request)
        invoice = self.get_invoice(request, pk)
        allowed = {"additional_discount", "gst", "vat_tax", "from_company_address", "from_company_bank", "authorized_person", "contact_person"}
        data = {key: request.data[key] for key in allowed if key in request.data}
        for field in ("gst", "vat_tax"):
            if field in data and data[field] not in (None, ""):
                try:
                    tax_rate = int(data[field])
                except (TypeError, ValueError):
                    return Response({field: "Enter a whole-number tax percentage."}, status=status.HTTP_400_BAD_REQUEST)
                if not 0 <= tax_rate <= 100:
                    return Response({field: "Tax percentage must be between 0 and 100."}, status=status.HTTP_400_BAD_REQUEST)
                data[field] = tax_rate
        if "additional_discount" in data:
            raw_discount = str(data["additional_discount"]).strip()
            try:
                if raw_discount.endswith("%"):
                    percentage = float(raw_discount[:-1].strip())
                    if not 0 <= percentage <= 100:
                        raise ValueError
                    discount = round(invoice.billing_amount * percentage / 100, 2)
                else:
                    discount = round(float(raw_discount or 0), 2)
            except ValueError:
                return Response({"additional_discount": "Enter an amount or a percentage such as 10%."}, status=status.HTTP_400_BAD_REQUEST)
            if discount < 0 or discount > invoice.billing_amount:
                return Response({"additional_discount": "Discount cannot exceed the invoice billing amount."}, status=status.HTTP_400_BAD_REQUEST)
            data["additional_discount"] = discount
        with transaction.atomic():
            nullable_fields = {"gst", "vat_tax", "from_company_address", "from_company_bank", "authorized_person", "contact_person"}
            for key, value in data.items():
                setattr(invoice, key, None if key in nullable_fields and value == "" else value)
            invoice.save()
            invoice_amount_calculation(invoice)
        return Response(InvoiceSerializer(invoice).data)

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
