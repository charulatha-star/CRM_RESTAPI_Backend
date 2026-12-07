from types import SimpleNamespace
from io import BytesIO
from zipfile import ZipFile
from unittest.mock import Mock, patch
from django.core.files.uploadedfile import SimpleUploadedFile

from django.test import SimpleTestCase
from rest_framework.test import APIClient, APIRequestFactory, force_authenticate
from rest_framework.request import Request

from .views import BulkReportUploadView, CRMListPagination, InsertionOrderViewSet


class InsertionOrderApiTests(SimpleTestCase):
    @patch("insertion_order.views.IODetails.objects")
    def test_bulk_report_available_campaign_download_returns_excel_workbook(self, line_items):
        queryset = Mock()
        queryset.count.return_value = 1
        campaign = SimpleNamespace(pk=24, campaign_id="CA00024", name="Campaign X")
        sub_campaign = SimpleNamespace(booking_id="SB00013", name="Subcampaign X", campaign=campaign)
        order = SimpleNamespace(order_id="BTI21000010", name="Insertion Order X", sub_campaign=sub_campaign)
        queryset.__iter__ = Mock(return_value=iter([SimpleNamespace(io=order, item_id="LI00063", description="Line Item X")]))
        line_items.select_related.return_value.order_by.return_value = queryset
        request = APIRequestFactory().get("/api/insertion-orders/bulk-report-upload/")
        force_authenticate(request, user=SimpleNamespace(is_staff=True, is_authenticated=True))

        response = BulkReportUploadView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml.sheet", response["Content-Type"])
        self.assertIn("Report.xlsx", response["Content-Disposition"])
        self.assertTrue(response.content.startswith(b"PK"))
        with ZipFile(BytesIO(response.content)) as workbook:
            shared_strings = workbook.read("xl/sharedStrings.xml")
        self.assertIn(b"BTI21000010", shared_strings)
        self.assertIn(b"Insertion Order ID", shared_strings)
        self.assertIn(b"Insertion Order X", shared_strings)

    @patch("insertion_order.views.LineItemReportingID.objects")
    def test_bulk_report_sample_download_returns_csv(self, reporting_ids):
        reporting_ids.select_related.return_value.order_by.return_value = Mock(first=Mock(return_value=None))
        request = APIRequestFactory().get("/api/insertion-orders/bulk-report-upload/?sample=1")
        force_authenticate(request, user=SimpleNamespace(is_staff=True, is_authenticated=True))

        response = BulkReportUploadView.as_view()(request)

        self.assertEqual(response.status_code, 200)
        self.assertIn("sample_campaign_report.csv", response["Content-Disposition"])
        self.assertIn(b"Date", response.content)

    def test_list_pagination_uses_twenty_rows_and_page_links(self):
        request = APIRequestFactory().get("/api/insertion-orders/orders/?page=2")
        paginator = CRMListPagination()
        page = paginator.paginate_queryset(list(range(45)), Request(request))
        self.assertEqual(len(page), 20)
        self.assertEqual(paginator.page.paginator.count, 45)
        self.assertEqual(paginator.page.number, 2)

    @patch("insertion_order.views.os.path.isfile", return_value=True)
    @patch("insertion_order.views.subprocess.run")
    @patch("insertion_order.views.render_to_string", return_value="<html>legacy IO</html>")
    @patch("insertion_order.views.InsertionOrderSerializer")
    def test_generate_io_saves_legacy_template_pdf(self, serializer_class, render, run_pdf, _exists):
        run_pdf.return_value = SimpleNamespace(returncode=0, stdout=b"%PDF-1.4 test pdf", stderr=b"")
        serializer_class.return_value.data = {"id": 17, "io_file": "insertion-orders/BTI2600017.pdf"}
        order = SimpleNamespace(id=17, order_id="BTI2600017", io_file=Mock())
        view = InsertionOrderViewSet()
        view.get_object = Mock(return_value=order)
        request = APIRequestFactory().post("/api/insertion-orders/orders/17/generate-io/")

        response = view.generate_io(request, pk=17)

        self.assertEqual(response.status_code, 200)
        render.assert_called_once_with("insertion_order/io_template.html", {"order": order})
        run_pdf.assert_called_once()
        order.io_file.save.assert_called_once()
        self.assertEqual(order.io_file.save.call_args.args[0], "insertion-orders/BTI2600017.pdf")

    @patch("insertion_order.views.IODetails.objects.get_or_create")
    @patch("insertion_order.views.IODetails.objects.filter")
    @patch("insertion_order.views.Metrics.objects.get")
    @patch("insertion_order.views.AdsFormats.objects.get")
    @patch("insertion_order.views.Ethnicity.objects.get")
    def test_import_line_items_accepts_legacy_csv(self, ethnicity_get, format_get, metric_get, item_filter, create_item):
        ethnicity_get.return_value = Mock()
        format_get.return_value = Mock()
        metric_get.return_value = SimpleNamespace(pk=1)
        item_filter.return_value.first.return_value = None
        create_item.return_value = (Mock(), True)
        company = SimpleNamespace(country=Mock())
        order = SimpleNamespace(sub_campaign=SimpleNamespace(campaign=SimpleNamespace(company=company)))
        view = InsertionOrderViewSet()
        view.get_object = Mock(return_value=order)
        csv_bytes = ("Name,Ethnicity,Start Date,End Date,Ad Format,Units,Unit cost,Volume,Average CTR,Status\n"
                     "Mandarin banner,Mandarin,25-01-2027,28-03-2027,Desktop & Mobile Banners,CPM,5,1000,0.4,Scheduled\n").encode()
        upload = SimpleUploadedFile("line-items.csv", csv_bytes, content_type="text/csv")
        request = APIRequestFactory().post("/api/insertion-orders/orders/17/import-line-items/", {"csv_file": upload}, format="multipart")

        response = view.import_line_items(request, pk=17)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["imported"], 1)
        self.assertEqual(response.data["failed"], 0)
        create_item.assert_called_once()

    def test_generate_io_route_is_registered(self):
        from django.urls import resolve
        match = resolve("/api/insertion-orders/orders/17/generate-io/")
        self.assertEqual(match.url_name, "io-order-generate-io")

    def test_legacy_bulk_upload_download_route_is_registered(self):
        from django.urls import resolve
        match = resolve("/api/insertion-orders/bulk-upload/")
        self.assertEqual(match.url_name, "bulk-upload-report-legacy")

    @patch("insertion_order.views.IODetails.objects")
    def test_available_campaign_route_returns_excel_without_renderer_format_override(self, line_items):
        queryset = Mock()
        queryset.count.return_value = 0
        queryset.__iter__ = Mock(return_value=iter([]))
        line_items.select_related.return_value.order_by.return_value = queryset
        client = APIClient()
        client.force_authenticate(user=SimpleNamespace(is_staff=True, is_authenticated=True))

        response = client.get("/api/insertion-orders/bulk-upload/?download=available")

        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml.sheet", response["Content-Type"])
