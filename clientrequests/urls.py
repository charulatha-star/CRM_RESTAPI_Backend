from django.urls import path

from .views import (
    CampaignRequestCollectionView,
    LineItemChoicesView,
    LineItemRequestCollectionView,
    RaiseLineItemRequestView,
)

urlpatterns = [
    path("campaign-requests/", CampaignRequestCollectionView.as_view(), name="campaign-requests"),
    path("line-requests/", LineItemRequestCollectionView.as_view(), name="line-item-requests"),
    path("line-items/", LineItemChoicesView.as_view(), name="requestable-line-items"),
    path("line-items/<int:line_item_id>/raise/", RaiseLineItemRequestView.as_view(), name="raise-line-item-request"),
]
