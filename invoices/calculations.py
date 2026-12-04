from datetime import date, timedelta
import calendar
from collections import Counter
from django.db import transaction
from django.db.models import Sum, Q
from company_details.models import CompanyDetails, CompanyContacts
from insertion_order.models import Campaigns, IODetails
from .models import Invoices, BillingLineItems


def metrics_amount_calculation(line_item, volume=0):
    volume = volume or 0
    if line_item.ad_metrics_id == 1:
        return round((volume / 1000) * line_item.unit_cost, 2)
    return round(volume * line_item.unit_cost, 2)


@transaction.atomic
def invoice_amount_calculation(invoice):
    """Rebuild invoice rows from delivery reports using the legacy billing rules."""
    total_discount = 0.0
    total_amount = 0.0
    total_billing_amount = 0.0
    year, month = invoice.invoice_on.year, invoice.invoice_on.month
    campaign_ids = invoice.campaigns.values_list("pk", flat=True)
    line_items = IODetails.objects.filter(
        io__sub_campaign__campaign_id__in=campaign_ids,
        reports__report_on__year=year,
        reports__report_on__month=month,
    ).distinct().select_related("ethinicity", "ad_type", "ad_metrics")
    valid_ids = set(line_items.values_list("pk", flat=True))
    invoice.line_items.exclude(line_item_id__in=valid_ids).delete()

    for line_item in line_items:
        reports = line_item.reports.all()
        previous_reports = reports.filter(report_on__lt=invoice.invoice_from)
        metric_field = "impression" if line_item.ad_metrics_id in (1, 3) else "clicks"
        volume = reports.filter(report_on__year=year, report_on__month=month).aggregate(value=Sum(metric_field))["value"] or 0
        previous_volume = previous_reports.aggregate(value=Sum(metric_field))["value"] or 0
        net_cost = metrics_amount_calculation(line_item, volume)
        previous_spent = metrics_amount_calculation(line_item, previous_volume)
        overall_spent = round(net_cost + previous_spent, 2)
        discount = max(0.0, overall_spent - round(line_item.net_cost, 2))
        discount = min(discount, net_cost)
        billing_cost = round(net_cost - discount, 2)
        billing_row = BillingLineItems.objects.filter(invoice=invoice, line_item=line_item).first()
        if billing_row is None:
            billing_row = BillingLineItems(invoice=invoice, line_item=line_item)
        billing_row.description = line_item.description
        for key, value in {
                "ethinicity": line_item.ethinicity, "start_date": line_item.start_date,
                "end_date": line_item.end_date, "ad_type": line_item.ad_type,
                "ad_metrics": line_item.ad_metrics, "unit_cost": line_item.unit_cost,
                "volume": volume, "net_cost": net_cost, "billing_cost": billing_cost,
                "discount": round(discount, 2),
            }.items():
            setattr(billing_row, key, value)
        billing_row.save()
        total_billing_amount += billing_cost
        total_amount += net_cost
        total_discount += discount

    invoice.total_discount = round(total_discount, 2)
    invoice.total_amount = round(total_amount, 2)
    invoice.vat_tax_amount = round(total_billing_amount * (invoice.vat_tax or 0) / 100, 2)
    invoice.gst_amount = round(total_billing_amount * (invoice.gst or 0) / 100, 2)
    invoice.billing_amount = round(total_billing_amount + invoice.vat_tax_amount + invoice.gst_amount, 2)
    invoice.save(update_fields=("total_discount", "total_amount", "vat_tax_amount", "gst_amount", "billing_amount", "updated_on"))
    return invoice


def _invoice_number(company, for_date):
    prefix = f"BTU{for_date:%y}"
    last = Invoices.objects.filter(invoice_no__startswith=prefix).order_by("-invoice_no").first()
    sequence = int(last.invoice_no[len(prefix):]) if last else 0
    return f"{prefix}{sequence + 1:04d}"


def _select_contact(company, campaigns, month):
    if company.default_contact_person_id:
        return company.default_contact_person
    rows = IODetails.objects.filter(
        io__sub_campaign__campaign__in=campaigns,
        reports__report_on__year=month.year,
        reports__report_on__month=month.month,
        io__contact_person__isnull=False,
    ).values_list("io__contact_person_id", flat=True)
    ids = list(rows)
    if not ids:
        return None
    if company.invoice_type == "single":
        chosen_id = Counter(ids).most_common(1)[0][0]
        return CompanyContacts.objects.filter(pk=chosen_id).first()
    return CompanyContacts.objects.filter(pk=ids[0]).first()


def _create_or_refresh_invoice(company, month, campaigns):
    month = month.replace(day=1)
    last_day = calendar.monthrange(month.year, month.month)[1]
    month_end = month.replace(day=last_day)
    existing = Invoices.objects.filter(company=company, invoice_type=company.invoice_type).filter(
        Q(invoice_month=month) | Q(invoice_month__isnull=True, invoice_on__gte=month, invoice_on__lte=month_end),
    )
    if company.invoice_type != "single":
        existing = existing.filter(campaigns__in=campaigns)
    invoice = existing.distinct().first()
    is_new = invoice is None
    contact = _select_contact(company, campaigns, month)
    if invoice is None:
        invoice = Invoices()
        invoice.invoice_no = _invoice_number(company, month)
    invoice.company = company
    invoice.invoice_type = company.invoice_type
    invoice.contact_person = contact or company.default_contact_person
    if not invoice.contact_person_id:
        raise ValueError(f"No billing contact is configured for {company.name}.")
    invoice.from_company_address = company.default_invoice_address
    invoice.from_company_bank = company.default_invoice_bank
    invoice.authorized_person = company.default_authorized_person
    invoice.invoice_month = month
    invoice.invoice_on = month_end
    invoice.invoice_from = month
    invoice.invoice_to = month_end
    invoice.due_date = month_end + timedelta(days=company.payment_term.days if company.payment_term else 7)
    invoice.save()
    if not is_new:
        invoice.line_items.all().delete()
    invoice.campaigns.set(campaigns)
    invoice_amount_calculation(invoice)
    return invoice, is_new


@transaction.atomic
def generate_invoices(company, month):
    month = month.replace(day=1)
    last_day = calendar.monthrange(month.year, month.month)[1]
    month_end = month.replace(day=last_day)
    campaigns = Campaigns.objects.filter(
        company=company, is_active=True, start_date__lte=month_end, end_date__gte=month,
    ).order_by("pk")
    if not campaigns.exists():
        raise ValueError("No active campaigns found for this company in the selected month.")
    if company.invoice_type == "single":
        invoice, created = _create_or_refresh_invoice(company, month, campaigns)
        return [invoice], 1 if created else 0, 0 if created else 1
    created_count = updated_count = 0
    results = []
    for campaign in campaigns:
        has_reports = IODetails.objects.filter(
            io__sub_campaign__campaign=campaign,
            reports__report_on__year=month.year,
            reports__report_on__month=month.month,
        ).exists()
        if not has_reports:
            continue
        invoice, created = _create_or_refresh_invoice(company, month, [campaign])
        results.append(invoice)
        created_count += int(created)
        updated_count += int(not created)
    if not results:
        raise ValueError("No billable campaigns found for this month.")
    return results, created_count, updated_count
