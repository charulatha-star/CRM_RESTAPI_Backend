from django.urls import path
from .views import InvoiceListView, InvoiceOptionsView, InvoiceGenerateView, InvoicePaymentView, InvoiceApprovalView, InvoiceBulkActionView, InvoicePdfView, InvoiceEmailView

urlpatterns = [
    path("", InvoiceListView.as_view(), name="invoice-list"),
    path("options/", InvoiceOptionsView.as_view(), name="invoice-options"),
    path("generate/", InvoiceGenerateView.as_view(), name="invoice-generate"),
    path("bulk-action/", InvoiceBulkActionView.as_view(), name="invoice-bulk-action"),
    path("<int:pk>/pdf/", InvoicePdfView.as_view(), name="invoice-pdf"),
    path("<int:pk>/payments/", InvoicePaymentView.as_view(), name="invoice-payment"),
    path("<int:pk>/approve/", InvoiceApprovalView.as_view(), name="invoice-approve"),
    path("<int:pk>/email/", InvoiceEmailView.as_view(), name="invoice-email"),
]
