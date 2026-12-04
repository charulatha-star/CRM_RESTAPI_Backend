from django.urls import path
from rest_framework.routers import DefaultRouter

from .serializers import CATEGORY_MODELS
from .views import CategoryCatalogView, build_category_viewset

router = DefaultRouter()
for resource in CATEGORY_MODELS:
    router.register(resource, build_category_viewset(resource), basename=f"category-{resource}")

urlpatterns = [
    path("catalog/", CategoryCatalogView.as_view(), name="category-catalog"),
    *router.urls,
]