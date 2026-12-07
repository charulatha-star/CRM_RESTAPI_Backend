from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import CampaignViewSet, SubCampaignViewSet, InsertionOrderViewSet, LineItemViewSet, InsertionOrderOptionsView, DailyLineItemReportsView, LineItemReportsView, LineItemReportUploadView, LineItemPerformanceReportView, LineItemPerformanceConfigView, BulkReportUploadView, SubCampaignReportView, SubCampaignReportDownloadView

router = DefaultRouter()
router.register('campaigns', CampaignViewSet, basename='io-campaign')
router.register('sub-campaigns', SubCampaignViewSet, basename='io-sub-campaign')
router.register('orders', InsertionOrderViewSet, basename='io-order')
router.register('line-items', LineItemViewSet, basename='io-line-item')
urlpatterns = [
    path('options/', InsertionOrderOptionsView.as_view(), name='insertion-order-options'),
    path('daily-reports/', DailyLineItemReportsView.as_view(), name='daily-line-item-reports'),
    path('line-item-reports/<int:line_item_id>/', LineItemReportsView.as_view(), name='line-item-reports'),
    path('line-item-reports/<int:line_item_id>/upload/', LineItemReportUploadView.as_view(), name='line-item-report-upload'),
    path('line-item-performance/', LineItemPerformanceReportView.as_view(), name='line-item-performance-report'),
    path('line-item-performance-config/', LineItemPerformanceConfigView.as_view(), name='line-item-performance-config-list'),
    path('line-item-performance-config/<int:pk>/', LineItemPerformanceConfigView.as_view(), name='line-item-performance-config-detail'),
    path('bulk-report-upload/', BulkReportUploadView.as_view(), name='bulk-report-upload'),
    # Legacy CRM route name retained for the Available Campaign workbook download.
    path('bulk-upload/', BulkReportUploadView.as_view(), name='bulk-upload-report-legacy'),
    path('sub-campaigns/<int:pk>/report/', SubCampaignReportView.as_view(), name='sub-campaign-report'),
    path('sub-campaigns/<int:pk>/download-report/', SubCampaignReportDownloadView.as_view(), name='sub-campaign-report-download'),
    path('', include(router.urls)),
]
