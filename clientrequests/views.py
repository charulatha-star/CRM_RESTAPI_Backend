import logging
from threading import Thread

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db import transaction
from django.db.models import Prefetch, Q
from django.template.loader import render_to_string
from django.utils.html import strip_tags
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from rest_framework import permissions, status
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from insertion_order.models import IODetails
from .models import CampaignRequest, CampaignRequestImages, LineItemRequest
from .serializers import CampaignRequestSerializer, LineItemChoiceSerializer, LineItemRequestSerializer

logger = logging.getLogger(__name__)


def _notify_campaign_request(request_id):
    recipient = getattr(settings, "CAMPAIGN_REQUEST_NOTIFY_EMAIL", "")
    sender = getattr(settings, "DEFAULT_FROM_EMAIL", "")
    if not recipient or not sender or not getattr(settings, "EMAIL_HOST_USER", "") or not getattr(settings, "EMAIL_HOST_PASSWORD", ""):
        return
    try:
        campaign_request = CampaignRequest.objects.get(pk=request_id)
        context = {"request": campaign_request}
        subject = render_to_string("email/campaign_request_client_subject.txt", context).strip().replace("\n", " ")
        html_body = render_to_string("email/campaign_request_client.html", context)
        message = EmailMultiAlternatives(subject, strip_tags(html_body), sender, [recipient])
        message.attach_alternative(html_body, "text/html")
        message.send(fail_silently=False)
    except Exception:
        logger.exception("Could not send the campaign request notification.")


@method_decorator(csrf_protect, name="dispatch")
class CampaignRequestCollectionView(APIView):
    parser_classes = [JSONParser, FormParser, MultiPartParser]

    def get_permissions(self):
        if self.request.method == "GET":
            return [permissions.IsAuthenticated(), permissions.IsAdminUser()]
        return [permissions.AllowAny()]

    def get(self, request):
        if not request.user.has_perm("clientrequests.view_campaignrequest"):
            raise PermissionDenied("You do not have permission to view campaign requests.")
        queryset = CampaignRequest.objects.select_related("created_by").prefetch_related("campaignrequestimages_set").order_by("-created_on", "-pk")
        if request.user.groups.filter(name="Clients").exists():
            queryset = queryset.filter(created_by=request.user)
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(Q(name__icontains=search) | Q(contact_email__icontains=search))
        serializer = CampaignRequestSerializer(queryset, many=True, context={"request": request})
        return Response(serializer.data)

    def post(self, request):
        serializer = CampaignRequestSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        images = request.FILES.getlist("images")
        with transaction.atomic():
            created_by = request.user if request.user.is_authenticated else None
            campaign_request = serializer.save(created_by=created_by)
            for image in images:
                CampaignRequestImages.objects.create(campaign_request=campaign_request, image=image)
            transaction.on_commit(lambda request_id=campaign_request.pk: Thread(
                target=_notify_campaign_request, args=(request_id,), daemon=True
            ).start())
        return Response(CampaignRequestSerializer(campaign_request, context={"request": request}).data, status=status.HTTP_201_CREATED)


class LineItemRequestCollectionView(APIView):
    permission_classes = [permissions.IsAuthenticated, permissions.IsAdminUser]

    @staticmethod
    def _check_view_permission(user):
        if not user.has_perm("clientrequests.view_lineitemrequest"):
            raise PermissionDenied("You do not have permission to view line item requests.")

    def get(self, request):
        self._check_view_permission(request.user)
        queryset = LineItemRequest.objects.select_related("line_item", "line_item__io").order_by("-created_on", "-pk")
        if request.user.groups.filter(name="Clients").exists():
            queryset = queryset.filter(line_item__io__sub_campaign__campaign__company__user_id=request.user.pk)
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(Q(line_item__item_id__icontains=search) | Q(line_item__description__icontains=search))
        requested_status = request.query_params.get("status")
        if requested_status:
            queryset = queryset.filter(status=requested_status)
        date_after = request.query_params.get("created_on_after")
        date_before = request.query_params.get("created_on_before")
        if date_after:
            queryset = queryset.filter(created_on__date__gte=date_after)
        if date_before:
            queryset = queryset.filter(created_on__date__lte=date_before)
        return Response(LineItemRequestSerializer(queryset, many=True).data)


class LineItemChoicesView(APIView):
    permission_classes = [permissions.IsAuthenticated, permissions.IsAdminUser]

    class Pagination(PageNumberPagination):
        page_size = 100
        page_size_query_param = "page_size"
        max_page_size = 200

    def get(self, request):
        if not request.user.has_perm("insertion_order.view_iodetails"):
            raise PermissionDenied("You do not have permission to view line items.")
        queryset = IODetails.objects.select_related("io").prefetch_related(
            Prefetch("lineitemrequest_set", queryset=LineItemRequest.objects.order_by("pk"), to_attr="status_requests")
        ).order_by("-id")
        if request.user.groups.filter(name="Clients").exists():
            queryset = queryset.filter(io__sub_campaign__campaign__company__user_id=request.user.pk)
        search = request.query_params.get("search", "").strip()
        if search:
            queryset = queryset.filter(Q(item_id__icontains=search) | Q(description__icontains=search))
        paginator = self.Pagination()
        page = paginator.paginate_queryset(queryset, request, view=self)
        serializer = LineItemChoiceSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)


@method_decorator(csrf_protect, name="dispatch")
class RaiseLineItemRequestView(APIView):
    permission_classes = [permissions.IsAuthenticated, permissions.IsAdminUser]

    def post(self, request, line_item_id):
        from .models import LineItemRequest
        try:
            line_item = IODetails.objects.select_related("io", "io__sub_campaign", "io__sub_campaign__campaign", "io__sub_campaign__campaign__company").get(pk=line_item_id)
        except IODetails.DoesNotExist as exc:
            raise ValidationError({"line_item": "Invalid line item."}) from exc
        if request.user.groups.filter(name="Clients").exists() and line_item.io.sub_campaign.campaign.company.user_id != request.user.pk:
            raise PermissionDenied("You can only request a status change for your own company's line items.")
        previous_request = LineItemRequest.objects.filter(line_item=line_item).order_by("pk").first()
        if previous_request and previous_request.status:
            return Response({"detail": "A status request has already been submitted for this line item."}, status=status.HTTP_409_CONFLICT)

        requested_status = str(request.data.get("status", "")).strip()
        reason = str(request.data.get("reason", ""))
        allowed = {"Resume"} if line_item.status in {"Paused", "Stopped"} else {"Pause", "Stop"}
        if requested_status not in allowed:
            raise ValidationError({"status": "Choose a valid status change for the line item."})
        if len(reason) > 256:
            raise ValidationError({"reason": "Ensure this field has no more than 256 characters."})
        line_request = LineItemRequest.objects.create(line_item=line_item, status=requested_status, reason=reason)
        return Response(LineItemRequestSerializer(line_request).data, status=status.HTTP_201_CREATED)
