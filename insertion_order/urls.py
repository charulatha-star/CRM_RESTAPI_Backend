from django.urls import include, path
from rest_framework.routers import DefaultRouter
from .views import CampaignViewSet, SubCampaignViewSet, InsertionOrderViewSet, LineItemViewSet, InsertionOrderOptionsView, DailyLineItemReportsView, LineItemPerformanceReportView, BulkReportUploadView, SubCampaignReportView

router = DefaultRouter()
router.register('campaigns', CampaignViewSet, basename='io-campaign')
router.register('sub-campaigns', SubCampaignViewSet, basename='io-sub-campaign')
router.register('orders', InsertionOrderViewSet, basename='io-order')
router.register('line-items', LineItemViewSet, basename='io-line-item')
urlpatterns = [
    path('options/', InsertionOrderOptionsView.as_view(), name='insertion-order-options'),
    path('daily-reports/', DailyLineItemReportsView.as_view(), name='daily-line-item-reports'),
    path('line-item-performance/', LineItemPerformanceReportView.as_view(), name='line-item-performance-report'),
    path('bulk-report-upload/', BulkReportUploadView.as_view(), name='bulk-report-upload'),
    path('sub-campaigns/<int:pk>/report/', SubCampaignReportView.as_view(), name='sub-campaign-report'),
    path('', include(router.urls)),
]
