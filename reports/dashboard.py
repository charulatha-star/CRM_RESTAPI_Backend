import calendar
from datetime import date, timedelta

from django.db.models import Count, F, Q, Sum, Value
from django.db.models.functions import Coalesce

from categories.models import Country, INRExchangeRateMonth
from clientrequests.models import LineItemRequest
from insertion_order.models import IODetails, LineItemsReports, SubCampaign
from invoices.models import Invoices


def _amount(item, volume):
    if (item.ad_metrics.title or "").strip().upper() != "CPM":
        return volume * item.unit_cost
    return volume * item.unit_cost / 1000


def _currency_rate(country, month):
    code = country.iso_code_3 if country else ""
    if code == "INR":
        return 1.0
    rate = INRExchangeRateMonth.objects.filter(
        currency__code=code, year=month.year, month=month.month
    ).first()
    return float(rate.rate) if rate else 0.0


def build_home_dashboard(selected_country_id=None):
    today = date.today()
    month_start = today.replace(day=1)
    month_end = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    next_month_start = month_end + timedelta(days=1)
    next_month_end = date(next_month_start.year, next_month_start.month,
                          calendar.monthrange(next_month_start.year, next_month_start.month)[1])
    last_month_end = month_start - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    yesterday = today - timedelta(days=1)
    chart_start = today - timedelta(days=30)

    campaign_counts = {row["status"].lower(): row["count"] for row in
                       SubCampaign.objects.filter(is_active=True).values("status").annotate(count=Count("pk"))}

    volume_data = LineItemsReports.objects.aggregate(
        delivered_yesterday=Coalesce(Sum("impression", filter=Q(report_on=yesterday)), Value(0)),
        delivered_month=Coalesce(Sum("impression", filter=Q(report_on__gte=month_start, report_on__lte=today)), Value(0)),
        clicks_month=Coalesce(Sum("clicks", filter=Q(report_on__gte=month_start, report_on__lte=today)), Value(0)),
    )
    spend_data = LineItemsReports.objects.aggregate(
        spend_yesterday=Coalesce(Sum("budget", filter=Q(report_on=yesterday)), Value(0.0)),
        spend_month=Coalesce(Sum("budget", filter=Q(report_on__gte=month_start, report_on__lte=today)), Value(0.0)),
        spend_last_month=Coalesce(Sum("budget", filter=Q(report_on__gte=last_month_start, report_on__lte=last_month_end)), Value(0.0)),
        spend_year=Coalesce(Sum("budget", filter=Q(report_on__year=today.year)), Value(0.0)),
    )

    budget_countries = list(Country.objects.filter(is_active=True).order_by("id"))
    selected_country = next((item for item in budget_countries if str(item.pk) == str(selected_country_id)), None)
    if selected_country is None:
        selected_country = next((item for item in budget_countries if item.pk == 1), budget_countries[0] if budget_countries else None)

    chart_rows = []
    if selected_country:
        chart_rows = list(LineItemsReports.objects.filter(
            line_item__io__sub_campaign__campaign__company__billing_currency=selected_country,
            report_on__gte=chart_start, report_on__lte=today,
        ).values("report_on").annotate(budget=Coalesce(Sum("budget"), Value(0.0))).order_by("report_on"))
    chart_by_day = {row["report_on"].isoformat(): float(row["budget"] or 0) for row in chart_rows}
    chart = [{"date": (chart_start + timedelta(days=index)).isoformat(),
              "budget": chart_by_day.get((chart_start + timedelta(days=index)).isoformat(), 0)}
             for index in range(31)]

    candidate_items = list(IODetails.objects.select_related(
        "ad_metrics", "io__sub_campaign__campaign__company__billing_currency"
    ).filter(start_date__lte=next_month_end, end_date__gte=month_start))
    item_ids = [item.pk for item in candidate_items]
    item_reports = {
        row["line_item_id"]: row for row in LineItemsReports.objects.filter(line_item_id__in=item_ids).values("line_item_id").annotate(
            prior_impressions=Coalesce(Sum("impression", filter=Q(report_on__lt=month_start)), Value(0)),
        )
    }
    budget_by_currency = {country.pk: {"yesterday": 0.0, "this_month": 0.0, "next_month": 0.0, "last_month": 0.0}
                          for country in budget_countries}
    actual_budget_by_currency = LineItemsReports.objects.filter(
        report_on__gte=last_month_start, report_on__lte=today
    ).values("line_item__io__sub_campaign__campaign__company__billing_currency_id").annotate(
        yesterday=Coalesce(Sum("budget", filter=Q(report_on=yesterday)), Value(0.0)),
        last_month=Coalesce(Sum("budget", filter=Q(report_on__gte=last_month_start, report_on__lte=last_month_end)), Value(0.0)),
    )
    for row in actual_budget_by_currency:
        totals = budget_by_currency.get(row["line_item__io__sub_campaign__campaign__company__billing_currency_id"])
        if totals is not None:
            totals["yesterday"] = float(row["yesterday"] or 0)
            totals["last_month"] = float(row["last_month"] or 0)
    booked_month = 0
    for item in candidate_items:
        country = item.io.sub_campaign.campaign.company.billing_currency
        totals = budget_by_currency.get(country.pk)
        if totals is None:
            continue
        reports = item_reports.get(item.pk, {})
        pace_start = max(item.start_date, month_start)
        duration = (item.end_date - pace_start).days + 1
        remaining = max(int(item.volume or 0) - int(reports.get("prior_impressions") or 0), 0)
        daily_target = remaining / duration if duration > 0 else 0
        this_month_days = max((min(item.end_date, month_end) - pace_start).days + 1, 0) if pace_start <= month_end else 0
        this_month_volume = round(daily_target * this_month_days)
        totals["this_month"] += _amount(item, this_month_volume)
        booked_month += this_month_volume
        if item.end_date >= next_month_start:
            next_days = max((min(item.end_date, next_month_end) - next_month_start).days + 1, 0)
            totals["next_month"] += _amount(item, round(daily_target * next_days))

    budget_rows = []
    budget_totals = {key: 0.0 for key in ("yesterday", "this_month", "next_month", "last_month")}
    for country in budget_countries:
        values = budget_by_currency[country.pk]
        rate = _currency_rate(country, month_start)
        for key in budget_totals:
            budget_totals[key] += values[key] * rate
        budget_rows.append({"code": country.iso_code_3, "symbol": country.currency_symbols, **values})

    invoices = list(Invoices.objects.select_related("company__billing_currency").annotate(
        paid_amount=Coalesce(Sum("payment_history__amount"), Value(0.0))
    ))
    invoice_by_currency = {country.pk: {"unpaid_month": 0.0, "unpaid_overall": 0.0,
                                        "last_month": 0.0, "this_year": 0.0}
                           for country in budget_countries}
    for invoice in invoices:
        country = invoice.company.billing_currency
        values = invoice_by_currency.get(country.pk)
        if values is None:
            continue
        balance = max(float(invoice.billing_amount or 0) - float(invoice.additional_discount or 0) - float(invoice.paid_amount or 0), 0)
        if invoice.status != "Paid":
            values["unpaid_overall"] += balance
            if month_start <= invoice.invoice_on <= today:
                values["unpaid_month"] += balance
        if last_month_start <= invoice.invoice_on <= last_month_end:
            values["last_month"] += float(invoice.billing_amount or 0)
        if invoice.invoice_on.year == today.year:
            values["this_year"] += float(invoice.billing_amount or 0)
    invoice_totals = {key: 0.0 for key in ("unpaid_month", "unpaid_overall", "last_month", "this_year")}
    invoice_rows = []
    for country in budget_countries:
        values = invoice_by_currency[country.pk]
        rate = _currency_rate(country, month_start)
        for key in invoice_totals:
            invoice_totals[key] += values[key] * rate
        invoice_rows.append({"code": country.iso_code_3, "symbol": country.currency_symbols, **values})

    ticket_counts = {"open": 0, "in_progress": 0, "solved": 0, "total": 0}
    for row in LineItemRequest.objects.values("request_status").annotate(count=Count("pk")):
        if row["request_status"] is None:
            ticket_counts["open"] = row["count"]
        elif row["request_status"]:
            ticket_counts["in_progress"] = row["count"]
        else:
            ticket_counts["solved"] = row["count"]
        ticket_counts["total"] += row["count"]

    top_items = []
    performance_items = IODetails.objects.select_related("io__sub_campaign__campaign").filter(
        status="Live", end_date__gte=last_month_start
    ).annotate(
        delivered=Coalesce(Sum("reports__impression"), Value(0)),
        clicks_total=Coalesce(Sum("reports__clicks"), Value(0)),
    )
    for item in performance_items:
        delivered = int(item.delivered or 0)
        clicks = int(item.clicks_total or 0)
        top_items.append({"id": item.item_id, "name": item.description, "booked": item.volume or 0,
                          "delivered": delivered, "ctr": round(clicks * 100 / delivered, 2) if delivered else 0,
                          "end_date": item.end_date.isoformat()})
    top_items.sort(key=lambda row: row["ctr"], reverse=True)

    closing_items = []
    closing_queryset = IODetails.objects.filter(end_date__gte=month_start, end_date__lte=month_end).order_by("end_date")[:20]
    for item in closing_queryset:
        delivered = item.reports.aggregate(total=Coalesce(Sum("impression"), Value(0)))["total"]
        closing_items.append({"id": item.item_id, "name": item.description, "booked": item.volume or 0,
                              "delivered": int(delivered or 0), "days_remaining": (item.end_date - today).days,
                              "end_date": item.end_date.isoformat(), "line_item_pk": item.pk})

    return {
        "dates": {"yesterday": yesterday.isoformat(), "this_month": today.isoformat(),
                  "last_month": last_month_start.isoformat(), "next_month": next_month_start.isoformat(), "year": today.year},
        "campaigns": {"live": campaign_counts.get("live", 0), "scheduled": campaign_counts.get("scheduled", 0),
                      "paused": campaign_counts.get("paused", 0), "completed": campaign_counts.get("completed", 0)},
        "volume": {"delivered_yesterday": int(volume_data["delivered_yesterday"] or 0),
                   "delivered_month": int(volume_data["delivered_month"] or 0), "booked_month": booked_month,
                   "clicks_month": int(volume_data["clicks_month"] or 0)},
        "tickets": ticket_counts,
        "spend": {key: float(value or 0) for key, value in spend_data.items()},
        "budget": {"currencies": budget_rows, "totals_inr": budget_totals},
        "invoices": {"currencies": invoice_rows, "totals_inr": invoice_totals},
        "countries": [{"id": country.pk, "title": country.title, "code": country.iso_code_3,
                       "symbol": country.currency_symbols} for country in budget_countries],
        "selected_country_id": selected_country.pk if selected_country else None,
        "chart": chart, "top_items": top_items[:10], "closing_items": closing_items,
    }
