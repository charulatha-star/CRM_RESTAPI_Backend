import calendar
from datetime import date, datetime, timedelta
import requests

from django.db.models import F, Max, Sum, Value
from django.db.models.functions import Coalesce

from categories.models import INRExchangeRateMonth
from company_details.models import CompanyDetails
from insertion_order.models import Campaigns, IODetails, InsertionOrders
from invoices.models import Invoices


REPORTS = {
    "under-pacing": "Under Pacing Report", "over-pacing": "Over Pacing Report",
    "missing-reports": "Line Items Missing Yesterday's Report", "invoice-summary": "Invoice Summary",
    "invoice-reconciliation": "Invoice Summary Reconciliation", "not-generated": "Not Generated Invoice",
    "under-delivered": "Under Delivered", "over-delivered": "Over Delivered",
    "spend-summary": "Spend Summary", "company-forecasting": "Company Forecasting",
    "campaign-forecasting": "Campaign Forecasting", "monthly-spend-summary": "Monthly Spend Summary",
    "financial-spend-summary": "Financial Spend Summary",
}

def _is_cpc(item):
    return (item.ad_metrics.title or "").strip().upper() != "CPM"

def _value(row, field):
    return row.get(field) or 0

def _line_common(item):
    campaign = item.io.sub_campaign.campaign
    company = campaign.company
    return {
        "company_id": company.pk, "company": company.name, "client_id": company.client_id,
        "campaign_id": campaign.campaign_id or f"CA{campaign.pk:05d}", "campaign": campaign.name,
        "sub_campaign_id": item.io.sub_campaign.booking_id, "sub_campaign": item.io.sub_campaign.name,
        "io_id": item.io.order_id, "io": item.io.name, "line_item_id": item.item_id,
        "line_item": item.description, "start_date": item.start_date, "end_date": item.end_date,
        "status": item.status, "metric": item.ad_metrics.title, "unit_cost": item.unit_cost,
        "booked_volume": item.volume, "net_cost": round(item.net_cost or 0, 2),
    }

def _report_total(item, field, start=None, end=None):
    reports = item.reports.all()
    if start: reports = reports.filter(report_on__gte=start)
    if end: reports = reports.filter(report_on__lte=end)
    return reports.aggregate(total=Coalesce(Sum(field), 0))["total"]

def _amount(item, volume):
    return round(volume * item.unit_cost, 2) if _is_cpc(item) else round((volume / 1000) * item.unit_cost, 2)

def _filtered_items(params):
    items = IODetails.objects.select_related(
        "io__sub_campaign__campaign__company__billing_currency", "io__sub_campaign__campaign", "io__sub_campaign", "io", "ad_metrics"
    )
    company = params.get("company") or params.get("company_name")
    campaign = params.get("campaign")
    sub_campaign = params.get("sub_campaign")
    if company: items = items.filter(io__sub_campaign__campaign__company_id=company)
    if campaign: items = items.filter(io__sub_campaign__campaign_id=campaign)
    if sub_campaign: items = items.filter(io__sub_campaign_id=sub_campaign)
    return items

def _pacing_rows(kind, params, today):
    latest_date = IODetails.objects.aggregate(latest=Max("reports__report_on"))["latest"]
    if not latest_date: return []
    result = []
    for item in _filtered_items(params).filter(end_date__gte=today).order_by("end_date", "pk"):
        report = item.reports.filter(report_on=latest_date).first()
        if not report or report.impression <= 0: continue
        if today < item.start_date: remaining_days = (item.end_date - item.start_date).days + 1
        else: remaining_days = (item.end_date - today).days + 1
        if remaining_days <= 0: continue
        remaining = max(item.volume - item.total_impression(), 0)
        target = round(remaining / remaining_days)
        if target <= 0: continue
        difference = target - report.impression
        if kind == "under" and difference <= 0: continue
        if kind == "over" and difference >= 0: continue
        result.append({**_line_common(item), "delivered_volume": item.total_impression(), "clicks": item.total_clicks(),
                       "report_date": latest_date, "daily_target": target,
                       "latest_daily_impressions": report.impression, "difference": abs(difference),
                       "variance_percent": round(abs(difference) * 100 / target)})
    return result

def _missing_rows(today):
    yesterday = today - timedelta(days=1)
    result = []
    items = IODetails.objects.select_related("io__sub_campaign__campaign__company", "io__sub_campaign", "io", "ad_metrics").filter(
        start_date__lte=yesterday, end_date__gte=yesterday
    ).exclude(reports__report_on=yesterday).exclude(status__in=["Stopped", "Paused"]).order_by("-end_date")
    for item in items: result.append({**_line_common(item), "delivered_volume": item.total_impression(),
                                      "clicks": item.total_clicks(), "missing_report_date": yesterday})
    return result

def _invoice_status_rows(kind, today, params):
    companies = CompanyDetails.objects.filter(is_active=True)
    if params.get("company"): companies = companies.filter(pk=params["company"])
    result = []
    if kind == "not-generated":
        campaigns = Campaigns.objects.select_related("company").filter(end_date__lte=today, invoiced_campaign__isnull=True).order_by("-created_on")
        if params.get("company"): campaigns = campaigns.filter(company_id=params["company"])
        for item in campaigns:
            result.append({"campaign_id": item.campaign_id or f"CA{item.pk:05d}", "campaign": item.name,
                "company": item.company.name, "client_id": item.company.client_id, "start_date": item.start_date,
                "end_date": item.end_date, "status": item.status, "booked_volume": item.total_volume() or 0,
                "delivered_volume": item.total_impression(), "remaining_volume": item.remaining_volumes(), "clicks": item.total_clicks()})
        return result
    items = _filtered_items(params).annotate(delivered=Coalesce(Sum("reports__impression"), Value(0))).filter(end_date__lte=today)
    items = items.filter(delivered__lt=F("volume") - 1000) if kind == "under-delivered" else items.filter(delivered__gt=F("volume") + 1000)
    for item in items.order_by("end_date", "pk"):
        result.append({**_line_common(item), "delivered_volume": item.delivered, "variance_volume": item.delivered - item.volume,
                       "clicks": item.total_clicks(), "delivery_amount": _amount(item, item.delivered)})
    return result

def _summary_rows(params, reconciliation=False, today=None):
    raw_date = params.get("date") or today.isoformat()
    month = date.fromisoformat(raw_date[:10]).replace(day=1)
    month_end = date(month.year, month.month, calendar.monthrange(month.year, month.month)[1])
    items = _filtered_items(params).filter(start_date__lte=month_end, end_date__gte=month).order_by(
        "io__sub_campaign__campaign__company__name", "-io__created_on", "pk")
    result = []
    for item in items:
        metric = "clicks" if _is_cpc(item) else "impression"
        delivered = _report_total(item, metric, month, month_end)
        result.append({**_line_common(item), "report_month": month, "metric_label": "Clicks" if metric == "clicks" else "Impressions",
            "delivered_volume": delivered, "billable_volume": min(delivered, item.volume),
            "delivery_amount": _amount(item, min(delivered, item.volume)),
            "remaining_volume": max(item.volume - delivered, 0), "reconciliation": reconciliation})
    return result

def _get_fx(currency_code, month):
    rate = INRExchangeRateMonth.objects.filter(currency__code=currency_code, year=month.year, month=month.month).first()
    return float(rate.rate) if rate else 0.0

def _get_live_fx(rate_date, currency_code):
    if not currency_code: return 0.0
    try:
        response = requests.get(f"https://api.frankfurter.dev/v1/{rate_date.isoformat()}?base={currency_code}&symbols=INR", timeout=8)
        response.raise_for_status()
        return float(response.json()["rates"]["INR"])
    except Exception:
        return 0.0

def _month_start(value): return date(value.year, value.month, 1)
def _month_end(value): return date(value.year, value.month, calendar.monthrange(value.year, value.month)[1])

def _monthly_spend(params, today):
    raw = params.get("report_on") or today.strftime("%Y-%m")
    month = datetime.strptime(raw[:7], "%Y-%m").date().replace(day=1)
    companies = CompanyDetails.objects.filter(is_active=True, campaigns__sub_campaign__insertion_order__io_details__start_date__lte=_month_end(month), campaigns__sub_campaign__insertion_order__io_details__end_date__gte=month).distinct().select_related("billing_currency").order_by("name")
    if params.get("company"): companies = companies.filter(pk=params["company"])
    rows=[]
    for company in companies:
        totals={"company_id":company.pk,"company":company.name,"client_id":company.client_id,"currency":company.billing_currency.iso_code_3 if company.billing_currency else "","exchange_rate":0,"booked_volume":0,"booked_amount":0,"booked_amount_inr":0,"delivered_volume":0,"delivered_amount":0,"delivered_amount_inr":0,"yet_to_deliver_volume":0,"yet_to_deliver_amount":0,"yet_to_deliver_amount_inr":0}
        rate_date = today - timedelta(days=1) if (month.year,month.month)==(today.year,today.month) else month
        totals["exchange_rate"] = _get_live_fx(rate_date, totals["currency"])
        items = _filtered_items({"company":str(company.pk)}).filter(start_date__lte=_month_end(month),end_date__gte=month)
        for item in items:
            field="clicks" if _is_cpc(item) else "impression"
            previous=_report_total(item,field,end=None) if False else item.reports.filter(report_on__lt=month).aggregate(total=Coalesce(Sum(field),0))["total"]
            remaining=max(item.volume-previous,0); pacing_start=max(month,item.start_date)
            days_left=max((item.end_date-pacing_start).days+1,0)
            overlap=max((min(_month_end(month),item.end_date)-pacing_start).days+1,0) if pacing_start<=item.end_date else 0
            booked=round(remaining*overlap/days_left) if days_left else 0
            delivered=_report_total(item,field,month,_month_end(month))
            totals["booked_volume"]+=booked; totals["booked_amount"]+=_amount(item,booked)
            totals["delivered_volume"]+=delivered; totals["delivered_amount"]+=_amount(item,delivered)
        for key in ("booked_amount","delivered_amount"): totals[key]=round(totals[key],2)
        totals["booked_amount_inr"]=round(totals["booked_amount"]*totals["exchange_rate"],2); totals["delivered_amount_inr"]=round(totals["delivered_amount"]*totals["exchange_rate"],2)
        totals["yet_to_deliver_volume"]=max(totals["booked_volume"]-totals["delivered_volume"],0)
        totals["yet_to_deliver_amount"]=max(round(totals["booked_amount"]-totals["delivered_amount"],2),0)
        totals["yet_to_deliver_amount_inr"]=max(round(totals["booked_amount_inr"]-totals["delivered_amount_inr"],2),0)
        totals["report_month"]=month
        rows.append(totals)
    return rows

def _financial_spend(params, today):
    fy=int(params.get("fy") or (today.year if today.month>=4 else today.year-1)); fy_start=date(fy,4,1); fy_end=date(fy+1,3,31)
    report_month=datetime.strptime(params["report_month"],"%Y-%m").date().replace(day=1) if params.get("report_month") else None
    company_ids=IODetails.objects.filter(start_date__lte=fy_end,end_date__gte=fy_start).values_list("io__sub_campaign__campaign__company_id",flat=True).distinct()
    companies=CompanyDetails.objects.filter(is_active=True,pk__in=company_ids).select_related("billing_currency","client_type","client_category","client_tier").order_by("name")
    if params.get("company"): companies=companies.filter(pk=params["company"])
    months=[report_month] if report_month else [date(fy,4,1)+timedelta(days=0)]
    if not report_month:
        months=[]
        y,m=fy,4
        for _ in range(12): months.append(date(y,m,1)); m+=1
        for i in range(len(months)): months[i]=date(fy+(3+i)//12,((3+i)%12)+1,1)
    rows=[]
    for company in companies:
        currency=company.billing_currency.iso_code_3 if company.billing_currency else ""
        amounts=[]
        for month in months:
            total=sum(max(inv.total_pay_amount(),0) for inv in Invoices.objects.filter(company=company,invoice_on__year=month.year,invoice_on__month=month.month))
            rate=_get_fx(currency,_month_end(month)); amounts.append({"month":month,"invoice_amount":round(total,2),"invoice_amount_inr":round(total*rate,2),"exchange_rate":rate})
        created=company.created_on.date() if company.created_on else None
        rows.append({"company_id":company.pk,"company":company.name,"client_id":company.client_id,"currency":currency,
            "client_status":"New" if created and fy_start<=created<=fy_end else "Existing",
            "client_type":company.client_type.title if company.client_type else "—","client_category":company.client_category.title if company.client_category else "—",
            "client_tier":company.client_tier.title if company.client_tier else "—","months":amounts,
            "total_invoice_amount":round(sum(x["invoice_amount"] for x in amounts),2),"total_invoice_amount_inr":round(sum(x["invoice_amount_inr"] for x in amounts),2)})
    return rows

def _forecast_rows(params, today, campaign_mode=False):
    current=_month_start(today)
    companies=CompanyDetails.objects.filter(is_active=True).order_by("name")
    if params.get("company"): companies=companies.filter(pk=params["company"])
    campaigns=Campaigns.objects.filter(is_active=True,status="Live",end_date__gte=current).select_related("company").order_by("-created_on")
    if params.get("company"): campaigns=campaigns.filter(company_id=params["company"])
    if campaign_mode and not params.get("company"): campaigns=campaigns.none()
    subjects=campaigns if campaign_mode else companies
    rows=[]
    for subject in subjects:
        company=subject.company if campaign_mode else subject
        line_items=_filtered_items({"company":str(company.pk)}).filter(end_date__gte=current)
        if campaign_mode: line_items=line_items.filter(io__sub_campaign__campaign=subject)
        delivered=0; billable=0; amount=0
        for item in line_items:
            field="clicks" if _is_cpc(item) else "impression"
            month_delivered=item.reports.filter(report_on__year=current.year,report_on__month=current.month).aggregate(total=Coalesce(Sum(field),0))["total"]
            all_delivered=item.reports.aggregate(total=Coalesce(Sum(field),0))["total"]
            billed=min(month_delivered,max(item.volume-(all_delivered-month_delivered),0))
            delivered+=month_delivered; billable+=billed; amount+=_amount(item,billed)
        months=[]; end=_month_end(max(line_items.values_list("end_date",flat=True),default=current))
        y,m=current.year,current.month
        while date(y,m,1)<=end:
            month=date(y,m,1); month_end=_month_end(month); mi=0; ma=0
            for item in line_items:
                field="clicks" if _is_cpc(item) else "impression"
                prior=item.reports.filter(report_on__lt=current).aggregate(total=Coalesce(Sum(field),0))["total"]
                if prior>=item.volume or item.end_date<=current or item.end_date<month: continue
                remaining=item.volume-prior; remaining_days=max((item.end_date-current).days+1,1); daily=round(remaining/remaining_days)
                days=max((min(item.end_date,month_end)-month).days+1,0); projection=daily*days
                mi+=projection; ma+=_amount(item,projection)
            months.append({"month":month,"forecast_volume":mi,"forecast_amount":round(ma,2)})
            m+=1
            if m>12:y+=1;m=1
        rows.append({"company_id":company.pk,"company":company.name,"campaign":subject.name if campaign_mode else "","campaign_id":subject.campaign_id if campaign_mode else "","delivered_volume":delivered,"billable_volume":billable,"delivered_amount":round(amount,2),"forecast":months})
    return rows

def build_report(kind, params):
    today=date.today()
    if kind not in REPORTS: raise KeyError(kind)
    if kind in ("under-pacing","over-pacing"): return _pacing_rows("under" if kind=="under-pacing" else "over",params,today)
    if kind=="missing-reports": return _missing_rows(today)
    if kind in ("not-generated","under-delivered","over-delivered"): return _invoice_status_rows(kind,today,params)
    if kind in ("invoice-summary","invoice-reconciliation"): return _summary_rows(params,kind=="invoice-reconciliation",today)
    if kind=="monthly-spend-summary": return _monthly_spend(params,today)
    if kind=="financial-spend-summary": return _financial_spend(params,today)
    if kind=="company-forecasting": return _forecast_rows(params,today,False)
    if kind=="campaign-forecasting": return _forecast_rows(params,today,True)
    if kind=="spend-summary":
        end=date.fromisoformat(params["end_date"]) if params.get("end_date") else today-timedelta(days=1)
        start=date.fromisoformat(params["start_date"]) if params.get("start_date") else end
        companies=CompanyDetails.objects.filter(is_active=True).select_related("billing_currency").order_by("name")
        if params.get("company"): companies=companies.filter(pk=params["company"])
        rows=[]
        for company in companies:
            items=_filtered_items({"company":str(company.pk)}).filter(end_date__gte=start)
            delivered=booked=planned=0; delivered_amount=booked_amount=yet_amount=0
            for item in items:
                field="clicks" if _is_cpc(item) else "impression"
                val=_report_total(item,field,start,end); delivered+=val; delivered_amount+=_amount(item,val)
                if start.year==end.year and start.month==end.month:
                    remaining=max(item.volume-item.total_clicks() if _is_cpc(item) else item.volume-item.total_impression(),0)
                    flight_start=max(start,item.start_date); flight_end=min(end,item.end_date)
                    flight_days=max((item.end_date-flight_start).days+1,0); days=max((flight_end-flight_start).days+1,0) if flight_start<=flight_end else 0
                    target=round(remaining*days/flight_days) if flight_days else 0
                    booked+=target; planned+=target; booked_amount+=_amount(item,target); yet_amount+=_amount(item,max(target-val,0))
            rows.append({"company_id":company.pk,"company":company.name,"client_id":company.client_id,"currency":company.billing_currency.iso_code_3 if company.billing_currency else "","start_date":start,"end_date":end,"delivered_volume":delivered,"delivered_amount":round(delivered_amount,2),"planned_volume":planned,"planned_amount":round(booked_amount,2),"yet_to_deliver_volume":max(planned-delivered,0),"yet_to_deliver_amount":round(max(booked_amount-delivered_amount,0),2)})
        return rows
    return []

def report_columns(kind, rows):
    if not rows:
        fields = {
            "under-pacing": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "status", "metric", "booked_volume", "delivered_volume", "clicks", "report_date", "daily_target", "latest_daily_impressions", "difference", "variance_percent"],
            "over-pacing": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "status", "metric", "booked_volume", "delivered_volume", "clicks", "report_date", "daily_target", "latest_daily_impressions", "difference", "variance_percent"],
            "missing-reports": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "status", "metric", "booked_volume", "delivered_volume", "clicks", "missing_report_date"],
            "not-generated": ["campaign_id", "campaign", "company", "client_id", "start_date", "end_date", "status", "booked_volume", "delivered_volume", "remaining_volume", "clicks"],
            "under-delivered": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "booked_volume", "delivered_volume", "variance_volume", "delivery_amount"],
            "over-delivered": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "booked_volume", "delivered_volume", "variance_volume", "delivery_amount"],
            "invoice-summary": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "report_month", "metric_label", "booked_volume", "delivered_volume", "billable_volume", "delivery_amount", "remaining_volume"],
            "invoice-reconciliation": ["company", "campaign_id", "campaign", "sub_campaign_id", "sub_campaign", "io_id", "line_item_id", "line_item", "start_date", "end_date", "report_month", "metric_label", "booked_volume", "delivered_volume", "billable_volume", "delivery_amount", "remaining_volume"],
            "spend-summary": ["company", "client_id", "currency", "start_date", "end_date", "delivered_volume", "delivered_amount", "planned_volume", "planned_amount", "yet_to_deliver_volume", "yet_to_deliver_amount"],
            "monthly-spend-summary": ["company", "client_id", "currency", "exchange_rate", "report_month", "booked_volume", "booked_amount", "booked_amount_inr", "delivered_volume", "delivered_amount", "delivered_amount_inr", "yet_to_deliver_volume", "yet_to_deliver_amount", "yet_to_deliver_amount_inr"],
            "company-forecasting": ["company", "delivered_volume", "billable_volume", "delivered_amount"],
            "campaign-forecasting": ["company", "campaign", "campaign_id", "delivered_volume", "billable_volume", "delivered_amount"],
            "financial-spend-summary": ["company", "client_id", "currency", "client_status", "client_type", "client_category", "client_tier", "total_invoice_amount", "total_invoice_amount_inr"],
        }
        return [(key, key.replace("_", " ").title()) for key in fields.get(kind, [])]
    row=rows[0]
    if "months" in row:
        columns=[("company","Company"),("client_id","Client ID"),("currency","Currency"),("client_status","Client Status"),("client_type","Client Type"),("client_category","Client Category"),("client_tier","Client Tier")]
        for index,month in enumerate(row["months"]):
            label=month["month"].strftime("%b %Y")
            columns.extend([(f"months.{index}.invoice_amount",f"{label} Invoice Amount"),(f"months.{index}.invoice_amount_inr",f"{label} Invoice Amount INR")])
        columns.extend([("total_invoice_amount","Total Invoice Amount"),("total_invoice_amount_inr","Total Invoice Amount INR")])
        return columns
    if "forecast" in row:
        columns=[("company","Company"),("campaign","Campaign"),("campaign_id","Campaign ID"),("delivered_volume","Delivered Volume"),("billable_volume","Billable Volume"),("delivered_amount","Delivered Amount")]
        for index,month in enumerate(row["forecast"]):
            label=month["month"].strftime("%b %Y"); columns.extend([(f"forecast.{index}.forecast_volume",f"{label} Forecast Volume"),(f"forecast.{index}.forecast_amount",f"{label} Forecast Amount")])
        return columns
    keys=[key for key in row if not isinstance(row[key],(dict,list))]
    return [(key,key.replace("_"," ").title()) for key in keys]

def get_companies():
    return [{"id":c.pk,"label":f"{c.client_id} — {c.name}"} for c in CompanyDetails.objects.filter(is_active=True).order_by("name")]

def get_campaigns(company=None):
    qs=Campaigns.objects.filter(is_active=True).order_by("name")
    if company: qs=qs.filter(company_id=company)
    return [{"id":c.pk,"label":f"{c.campaign_id or c.pk} — {c.name}"} for c in qs]

def get_sub_campaigns(campaign=None):
    from insertion_order.models import SubCampaign
    qs=SubCampaign.objects.filter(is_active=True).order_by("name")
    if campaign: qs=qs.filter(campaign_id=campaign)
    return [{"id":s.pk,"label":f"{s.booking_id} — {s.name}"} for s in qs]
