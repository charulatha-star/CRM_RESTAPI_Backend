import csv
from io import BytesIO, StringIO

from django.http import HttpResponse
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
import xlsxwriter

from .services import REPORTS, build_report, get_campaigns, get_companies, get_sub_campaigns, report_columns


class StaffReportView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def check_staff(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to view CRM reports.")

    def get(self, request, report=None):
        self.check_staff(request)
        if report is None:
            return Response({"reports": [{"id": key, "label": label} for key, label in REPORTS.items()],
                             "companies": get_companies(), "campaigns": get_campaigns(), "sub_campaigns": get_sub_campaigns()})
        if report not in REPORTS:
            return Response({"detail": "Unknown report."}, status=status.HTTP_404_NOT_FOUND)
        try:
            rows = build_report(report, request.query_params)
        except (ValueError, TypeError):
            return Response({"detail": "One or more report filters are invalid."}, status=status.HTTP_400_BAD_REQUEST)
        columns = report_columns(report, rows)
        export_format = request.query_params.get("format")
        if export_format == "csv":
            return self.csv_response(report, columns, rows)
        if export_format == "xlsx":
            return self.xlsx_response(report, columns, rows)
        try:
            page = max(int(request.query_params.get("page", "1")), 1)
            page_size = min(max(int(request.query_params.get("page_size", "100")), 1), 500)
        except ValueError:
            return Response({"detail": "Page and page_size must be integers."}, status=status.HTTP_400_BAD_REQUEST)
        start = (page - 1) * page_size
        return Response({"report": report, "title": REPORTS[report], "count": len(rows), "page": page,
                         "page_size": page_size, "results": rows[start:start + page_size], "columns": columns,
                         "filters": {key: request.query_params.get(key, "") for key in ("company", "campaign", "sub_campaign", "date", "start_date", "end_date", "report_on", "report_month", "fy")}})

    @staticmethod
    def csv_response(report, columns, rows):
        buffer = StringIO(newline="")
        writer = csv.writer(buffer)
        writer.writerow([label for _, label in columns])
        for row in rows:
            values = [_cell(row, key) for key, _ in columns]
            writer.writerow([("'" + value if isinstance(value, str) and value.startswith(("=", "+", "-", "@")) else value) for value in values])
        response = HttpResponse("\ufeff" + buffer.getvalue(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{report}.csv"'
        return response

    @staticmethod
    def xlsx_response(report, columns, rows):
        output = BytesIO()
        workbook = xlsxwriter.Workbook(output, {"in_memory": True})
        sheet = workbook.add_worksheet("Report")
        header = workbook.add_format({"bold": True, "bg_color": "#2783F3", "font_color": "#FFFFFF", "text_wrap": True, "valign": "vcenter"})
        sheet.freeze_panes(1, 0)
        if columns: sheet.autofilter(0, 0, len(rows), len(columns) - 1)
        for col, (_, label) in enumerate(columns):
            sheet.write_string(0, col, label, header)
            sheet.set_column(col, col, min(max(len(label) + 2, 14), 34))
        for row_index, row in enumerate(rows, start=1):
            for col_index, (key, _) in enumerate(columns):
                value = _cell(row, key)
                if isinstance(value, str): sheet.write_string(row_index, col_index, value)
                elif value == "": sheet.write_blank(row_index, col_index, None)
                else: sheet.write(row_index, col_index, value)
        workbook.close()
        response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        response["Content-Disposition"] = f'attachment; filename="{report}.xlsx"'
        return response


class ReportOptionsView(APIView):
    permission_classes = [permissions.IsAuthenticated]
    def get(self, request):
        if not request.user.is_staff:
            raise PermissionDenied("Staff access is required to view CRM reports.")
        return Response({"reports": [{"id": key, "label": label} for key, label in REPORTS.items()],
                         "companies": get_companies(), "campaigns": get_campaigns(request.query_params.get("company")),
                         "sub_campaigns": get_sub_campaigns(request.query_params.get("campaign"))})


def _cell(row, path):
    value = row
    for key in path.split("."):
        if isinstance(value, dict): value = value.get(key, "")
        elif key.isdigit() and isinstance(value, (list, tuple)): value = value[int(key)] if int(key) < len(value) else ""
        else: return ""
    if value is None: return ""
    if hasattr(value, "isoformat"): return value.isoformat()
    if isinstance(value, (list, dict)): return str(value)
    return value
