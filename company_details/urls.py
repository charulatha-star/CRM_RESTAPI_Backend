from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import CompanyDetailsOptionsView, CompanyDetailsViewSet

router = DefaultRouter()
router.register("companies", CompanyDetailsViewSet, basename="company-details")

urlpatterns = [
    path("options/", CompanyDetailsOptionsView.as_view(), name="company-details-options"),
    *router.urls,
]
