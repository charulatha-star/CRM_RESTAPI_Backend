from django.urls import path
from .views import InvoiceListView, InvoiceOptionsView, InvoiceGenerateView, InvoiceDetailView, InvoicePaymentView, InvoiceApprovalView

urlpatterns = [
    path("", InvoiceListView.as_view(), name="invoice-list"),
    path("options/", InvoiceOptionsView.as_view(), name="invoice-options"),
    path("generate/", InvoiceGenerateView.as_view(), name="invoice-generate"),
    path("<int:pk>/", InvoiceDetailView.as_view(), name="invoice-detail"),
    path("<int:pk>/payments/", InvoicePaymentView.as_view(), name="invoice-payment"),
    path("<int:pk>/approve/", InvoiceApprovalView.as_view(), name="invoice-approve"),
]
