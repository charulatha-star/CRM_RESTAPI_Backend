from django.urls import path
from .views import HomeDashboardView, ReportOptionsView, StaffReportExportView, StaffReportView

urlpatterns = [
    path("options/", ReportOptionsView.as_view(), name="report-options"),
    path("dashboard/", HomeDashboardView.as_view(), name="home-dashboard"),
    path("<slug:report>/export/", StaffReportExportView.as_view(), name="report-export"),
    path("<slug:report>/", StaffReportView.as_view(), name="report-data"),
]
