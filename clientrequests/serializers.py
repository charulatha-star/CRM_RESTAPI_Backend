import html
from html.parser import HTMLParser
from urllib.parse import urlsplit

from django.utils.html import strip_tags
from rest_framework import serializers

from insertion_order.models import IODetails
from .models import CampaignRequest, LineItemRequest


ALLOWED_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "ul", "ol", "li", "h1", "h2", "h3", "blockquote", "a"}


class SafeRichTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.output = []
        self.stack = []
        self.drop_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe", "object"}:
            self.drop_depth += 1
            return
        if self.drop_depth or tag not in ALLOWED_TAGS:
            return
        safe_attrs = []
        if tag == "a":
            href = dict(attrs).get("href", "").strip()
            scheme = urlsplit(href).scheme.lower()
            if href and scheme in {"", "http", "https", "mailto"} and not href.startswith("//"):
                safe_attrs.append(("href", href))
            title = dict(attrs).get("title")
            if title:
                safe_attrs.append(("title", title))
        rendered = "".join(f' {key}="{html.escape(value, quote=True)}"' for key, value in safe_attrs)
        self.output.append(f"<{tag}{rendered}>")
        if tag not in {"br"}:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in {"script", "style", "iframe", "object"}:
            self.drop_depth = max(0, self.drop_depth - 1)
            return
        if self.drop_depth or tag not in self.stack:
            return
        while self.stack:
            current = self.stack.pop()
            self.output.append(f"</{current}>")
            if current == tag:
                break

    def handle_data(self, data):
        if not self.drop_depth:
            self.output.append(html.escape(data))


def sanitize_rich_text(value):
    parser = SafeRichTextParser()
    parser.feed(value or "")
    while parser.stack:
        parser.output.append(f"</{parser.stack.pop()}>")
    return "".join(parser.output).strip()


class CampaignRequestSerializer(serializers.ModelSerializer):
    images = serializers.SerializerMethodField()
    created_by = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = CampaignRequest
        fields = ("id", "name", "body_of_content", "contact_email", "created_by", "created_on", "updated_on", "images")
        read_only_fields = ("id", "created_by", "created_on", "updated_on", "images")

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Enter your name.")
        return value

    def validate_contact_email(self, value):
        return value.strip()

    def validate_body_of_content(self, value):
        value = sanitize_rich_text(value)
        if not strip_tags(value).replace("\xa0", " ").strip():
            raise serializers.ValidationError("Enter the campaign request details.")
        return value

    def get_images(self, instance):
        request = self.context.get("request")
        return [
            {"id": image.pk, "image": request.build_absolute_uri(image.image.url) if request else image.image.url}
            for image in instance.campaignrequestimages_set.all()
        ]


class LineItemRequestSerializer(serializers.ModelSerializer):
    line_item_id = serializers.CharField(source="line_item.item_id", read_only=True)
    line_item_name = serializers.CharField(source="line_item.description", read_only=True)
    current_status = serializers.CharField(source="line_item.status", read_only=True)
    line_item_pk = serializers.IntegerField(source="line_item_id", read_only=True)
    io_id = serializers.CharField(source="line_item.io.order_id", read_only=True)

    class Meta:
        model = LineItemRequest
        fields = ("id", "line_item_pk", "line_item_id", "line_item_name", "io_id", "current_status", "status", "reason", "request_status", "created_on", "updated_on")
        read_only_fields = fields


class LineItemChoiceSerializer(serializers.ModelSerializer):
    io_id = serializers.CharField(source="io.order_id", read_only=True)
    pending_request = serializers.SerializerMethodField()

    class Meta:
        model = IODetails
        fields = ("id", "item_id", "description", "start_date", "end_date", "status", "io_id", "pending_request")

    def get_pending_request(self, obj):
        requests = getattr(obj, "status_requests", [])
        request = requests[0] if requests else None
        if request is None or not request.status:
            return None
        return {"status": request.status, "reason": request.reason, "created_on": request.created_on}
