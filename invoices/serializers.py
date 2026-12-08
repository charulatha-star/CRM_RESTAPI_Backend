from rest_framework import serializers
from .models import Invoices, BillingLineItems, PaymentHistory

class BillingLineSerializer(serializers.ModelSerializer):
    item_id = serializers.CharField(source="line_item.item_id", read_only=True)
    io_name = serializers.CharField(source="line_item.io.name", read_only=True)
    class Meta:
        model = BillingLineItems
        fields = ("id", "line_item", "item_id", "io_name", "description", "ethinicity", "start_date", "end_date", "ad_type", "ad_metrics", "unit_cost", "volume", "net_cost", "discount", "billing_cost")

class PaymentHistorySerializer(serializers.ModelSerializer):
    mode_of_payment_name = serializers.CharField(source="mode_of_payment.title", read_only=True)
    class Meta:
        model = PaymentHistory
        fields = ("id", "mode_of_payment", "mode_of_payment_name", "amount", "date", "additional_info", "created_on")

class InvoiceSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source="company.name", read_only=True)
    client_id = serializers.CharField(source="company.client_id", read_only=True)
    contact_name = serializers.CharField(source="contact_person.name", read_only=True)
    contact_identifier = serializers.CharField(source="contact_person.get_id_name", read_only=True)
    currency_code = serializers.CharField(source="company.billing_currency.iso_code_3", read_only=True, allow_null=True)
    currency_symbol = serializers.CharField(source="company.billing_currency.currency_symbols", read_only=True, allow_null=True)
    enable_aed_invoice = serializers.BooleanField(source="company.enable_aed_invoice", read_only=True)
    campaign_names = serializers.SerializerMethodField()
    total_volume = serializers.SerializerMethodField()
    total_payable = serializers.SerializerMethodField()
    total_paid = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    class Meta:
        model = Invoices
        fields = ("id", "invoice_no", "company", "company_name", "client_id", "contact_person", "contact_name", "contact_identifier", "currency_code", "currency_symbol", "enable_aed_invoice", "invoice_type", "invoice_month", "invoice_on", "invoice_from", "invoice_to", "due_date", "total_amount", "total_discount", "additional_discount", "additional_discount_per", "gst", "gst_amount", "vat_tax", "vat_tax_amount", "billing_amount", "total_payable", "total_paid", "balance", "status", "is_approved", "campaigns", "campaign_names", "total_volume", "created_on")
        read_only_fields = fields
    def get_campaign_names(self, obj): return list(obj.campaigns.values_list("name", flat=True))
    def get_total_volume(self, obj): return obj.total_volume()
    def get_total_payable(self, obj): return obj.total_pay_amount()
    def get_total_paid(self, obj): return round(sum(p.amount for p in obj.payment_history.all()), 2)
    def get_balance(self, obj): return round(obj.total_pay_amount() - sum(p.amount for p in obj.payment_history.all()), 2)
