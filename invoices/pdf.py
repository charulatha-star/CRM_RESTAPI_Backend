import base64
import os
import subprocess

from django.conf import settings
from django.template.loader import render_to_string

from categories.models import AedExchangeRate, AedExchangeRateMonth
from .calculations import invoice_amount_calculation


def render_invoice_pdf_bytes(invoice, *, aed=False):
    invoice_amount_calculation(invoice)
    executable = os.getenv("WKHTMLTOPDF_PATH") or (r"C:\Program Files\wkhtmltopdf\bin\wkhtmltopdf.exe" if os.name == "nt" else "/usr/bin/wkhtmltopdf")
    if not os.path.isfile(executable):
        raise RuntimeError("PDF generator is not installed. Configure WKHTMLTOPDF_PATH.")

    def image_data(path):
        if not path or not os.path.isfile(path):
            return ""
        with open(path, "rb") as image_file:
            return "data:image/png;base64," + base64.b64encode(image_file.read()).decode("ascii")

    logo_data = image_data(os.path.join(settings.BASE_DIR, "insertion_order", "static", "insertion_order", "logo.png"))
    assets = os.path.join(settings.BASE_DIR, "invoices", "static", "invoices")
    signature_data = image_data(os.path.join(assets, "default_signature.png"))
    seal_data = image_data(os.path.join(assets, "default_seal.png"))
    person = invoice.authorized_person
    if person:
        for field, target in ((person.person_sign, "signature"), (person.company_logo_sign, "seal")):
            try:
                if field:
                    with field.open("rb") as image_file:
                        encoded = "data:image/png;base64," + base64.b64encode(image_file.read()).decode("ascii")
                    if target == "signature": signature_data = encoded
                    else: seal_data = encoded
            except (OSError, ValueError):
                pass

    show_po = invoice.campaigns.filter(purchase_order_no__isnull=False).exclude(purchase_order_no="").exists()
    aed_conversion = None
    if aed and getattr(invoice.company, "enable_aed_invoice", False):
        currency_code = invoice.company.billing_currency.iso_code_3
        rate_month = AedExchangeRateMonth.objects.filter(month=invoice.invoice_to.month, year=invoice.invoice_to.year).first()
        rate = AedExchangeRate.objects.filter(month=rate_month, currency__code=currency_code, is_active=True).first() if rate_month and currency_code != "AED" else None
        if rate:
            amount = invoice.total_pay_amount()
            aed_conversion = {"original_amount": amount, "original_currency": currency_code,
                              "exchange_rate": float(rate.exchange_rate), "aed_amount": round(amount * float(rate.exchange_rate), 2)}
    template_name = "invoices/invoice_pdf_aed.html" if aed else "invoices/invoice_pdf.html"
    html = render_to_string(template_name, {
        "pagesize": "A4", "invoice": invoice, "show_po": show_po,
        "lines": invoice.line_items.all(), "logo_data": logo_data,
        "signature_data": signature_data, "seal_data": seal_data,
        "currency": invoice.company.billing_currency.currency_symbols or invoice.company.billing_currency.iso_code_3,
        "aed_conversion": aed_conversion,
    })
    result = subprocess.run(
        [executable, "--quiet", "--encoding", "utf-8", "--enable-local-file-access", "-", "-"],
        input=html.encode("utf-8"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120, check=False,
    )
    if result.returncode or not result.stdout.startswith(b"%PDF"):
        reason = result.stderr.decode("utf-8", errors="replace")[-1000:]
        raise RuntimeError(f"Invoice PDF generation failed. {reason}")
    return result.stdout
