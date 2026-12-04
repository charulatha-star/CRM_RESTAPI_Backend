from django.urls import path
from .views import ReportOptionsView, StaffReportView

urlpatterns = [
    path("options/", ReportOptionsView.as_view(), name="report-options"),
    path("<slug:report>/", StaffReportView.as_view(), name="report-data"),
]
