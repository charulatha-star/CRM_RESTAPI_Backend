from types import SimpleNamespace
from unittest.mock import patch

from django.test import SimpleTestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from .views import InvoiceListView, InvoiceOptionsView


class InvoiceCreateApiTests(SimpleTestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        self.staff = SimpleNamespace(is_staff=True, is_authenticated=True)

    def test_create_requires_legacy_invoice_fields(self):
        request = self.factory.post("/api/invoices/", {}, format="json")
        force_authenticate(request, user=self.staff)

        response = InvoiceListView.as_view()(request)

        self.assertEqual(response.status_code, 400)
        self.assertIn("invoice_no", response.data)
        self.assertIn("company", response.data)
        self.assertIn("campaigns", response.data)

    def test_options_returns_company_invoice_type_and_related_choices(self):
        def query(items):
            result = SimpleNamespace()
            result.order_by = lambda *_args: items
            return result

        companies = [SimpleNamespace(pk=17, name="Example Client", invoice_type="multiple")]
        class Contact:
            pk = 9

            def __str__(self):
                return "CL00003-CP0002"

        contacts = [Contact()]
        contacts_query = SimpleNamespace(order_by=lambda *_args: contacts)
        campaigns_query = SimpleNamespace(order_by=lambda *_args: [])
        patches = (
            patch("invoices.views.CompanyDetails.objects.filter", return_value=query(companies)),
            patch("invoices.views.ModeOfPayment.objects.filter", return_value=query([])),
            patch("invoices.views.InvoiceCompanyAddress.objects.filter", return_value=query([])),
            patch("invoices.views.InvoiceBankDetails.objects.filter", return_value=query([])),
            patch("invoices.views.InvoiceAuthorizedPerson.objects.order_by", return_value=[]),
            patch("invoices.views.CompanyContacts.objects.filter", return_value=contacts_query),
            patch("invoices.views.Campaigns.objects.none", return_value=campaigns_query),
        )
        for mocked in patches:
            mocked.start()
            self.addCleanup(mocked.stop)

        request = self.factory.get("/api/invoices/options/")
        force_authenticate(request, user=self.staff)
        response = InvoiceOptionsView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["companies"], [{"id": 17, "label": "Example Client", "invoice_type": "multiple"}])
        self.assertEqual(response.data["contacts"], [{"id": 9, "label": "CL00003-CP0002"}])
        self.assertEqual(response.data["campaigns"], [])
