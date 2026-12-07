from datetime import date
from rest_framework import serializers
from .models import Campaigns, SubCampaign, InsertionOrders, IODetails, EmailCCContent

class CampaignSubCampaignInputSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    class Meta:
        model = SubCampaign
        fields = ('id', 'report_id', 'name', 'start_date', 'end_date', 'status', 'is_active')

class SubCampaignLineItemInputSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    class Meta:
        model = IODetails
        fields = ('id', 'item_id', 'report_id', 'category', 'description', 'ethinicity', 'start_date', 'end_date', 'ad_type', 'ad_metrics', 'unit_cost', 'volume', 'avg_ctr', 'net_cost', 'status')
        read_only_fields = ('item_id', 'net_cost')

class SubCampaignInsertionOrderInputSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    line_items = SubCampaignLineItemInputSerializer(source='io_details', many=True, required=False)
    class Meta:
        model = InsertionOrders
        fields = ('id', 'order_id', 'created_on', 'name', 'contact_person', 'work_order_no', 'report_id', 'start_date', 'end_date', 'geo', 'status', 'to_email', 'io_file', 'signed_io', 'line_items')
        read_only_fields = ('order_id', 'created_on', 'io_file', 'signed_io')

class CampaignSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source='company.name', read_only=True)
    client_id = serializers.CharField(source='company.client_id', read_only=True)
    campaign_id = serializers.SerializerMethodField()
    total_volume = serializers.SerializerMethodField()
    total_impression = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_clicks = serializers.SerializerMethodField()
    total_cost = serializers.SerializerMethodField()
    sub_campaigns = CampaignSubCampaignInputSerializer(many=True, write_only=True, required=False)
    class Meta:
        model = Campaigns
        fields = ('id','campaign_id','name','company','company_name','client_id','work_order_no','purchase_order_no','report_id','start_date','end_date','subagency','brand','website_url','status','payment_type','payment_term','is_active','total_volume','total_impression','remaining_volume','total_clicks','total_cost','sub_campaigns')
    def get_campaign_id(self, o): return o.get_campaign_id()
    def get_total_volume(self, o): return o.total_volume() or 0
    def get_total_impression(self, o): return o.total_impression()
    def get_remaining_volume(self, o): return o.remaining_volumes()
    def get_total_clicks(self, o): return o.total_clicks()
    def get_total_cost(self, o): return o.total_cost()
    def create(self, validated_data):
        sub_campaigns = validated_data.pop('sub_campaigns', [])
        campaign = super().create(validated_data)
        for item in sub_campaigns:
            item.pop('id', None)
            item.pop('booking_id', None)
            SubCampaign.objects.create(campaign=campaign, **item)
        return campaign
    def update(self, instance, validated_data):
        sub_campaigns = validated_data.pop('sub_campaigns', None)
        campaign = super().update(instance, validated_data)
        if sub_campaigns is not None:
            for item in sub_campaigns:
                item = dict(item)
                sub_campaign_id = item.pop('id', None)
                item.pop('booking_id', None)
                if sub_campaign_id:
                    sub_campaign = campaign.sub_campaign.filter(pk=sub_campaign_id).first()
                    if not sub_campaign:
                        raise serializers.ValidationError({'sub_campaigns': 'A subcampaign does not belong to this campaign.'})
                    for key, value in item.items():
                        setattr(sub_campaign, key, value)
                    sub_campaign.save()
                else:
                    SubCampaign.objects.create(campaign=campaign, **item)
        return campaign
    def to_representation(self, instance):
        data = super().to_representation(instance)
        view = self.context.get('view')
        if getattr(view, 'action', None) in {'create', 'retrieve', 'update', 'partial_update'}:
            data['sub_campaigns'] = SubCampaignSerializer(instance.sub_campaign.all(), many=True, context=self.context).data
        return data

class SubCampaignSerializer(serializers.ModelSerializer):
    campaign_id = serializers.CharField(source='campaign.campaign_id', read_only=True)
    campaign_name = serializers.CharField(source='campaign.name', read_only=True)
    work_order_no = serializers.CharField(source='campaign.work_order_no', read_only=True)
    company_name = serializers.CharField(source='campaign.company.name', read_only=True)
    total_volume_booked = serializers.SerializerMethodField()
    total_volume_delivered = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_budget = serializers.SerializerMethodField()
    report_status = serializers.SerializerMethodField()
    insertion_orders = SubCampaignInsertionOrderInputSerializer(source='insertion_order', many=True, required=False, write_only=True)
    class Meta:
        model = SubCampaign
        read_only_fields = ('booking_id',)
        fields = ('id','campaign','campaign_id','campaign_name','work_order_no','company_name','booking_id','report_id','name','start_date','end_date','status','is_active','total_volume_booked','total_volume_delivered','remaining_volume','total_budget','report_status','insertion_orders')
    def create(self, validated_data):
        from datetime import datetime
        from django.db import transaction
        nested_orders = validated_data.pop('insertion_order', [])
        with transaction.atomic():
            sub_campaign = super().create(validated_data)
            for order_data in nested_orders:
                line_items = order_data.pop('io_details', [])
                order_data.pop('id', None)
                prefix = f"BT{'D' if sub_campaign.campaign.company.is_domestic else 'I'}{datetime.now():%y}"
                count = InsertionOrders.objects.filter(order_id__icontains=prefix).count()
                order = InsertionOrders.objects.create(
                    sub_campaign=sub_campaign,
                    order_id=f'{prefix}{count + 1:06d}',
                    order_taken_by=self.context['request'].user,
                    **order_data,
                )
                for item_data in line_items:
                    item_data.pop('id', None)
                    metric = item_data.get('ad_metrics')
                    volume = item_data.get('volume', 0)
                    unit_cost = item_data.get('unit_cost', 0)
                    net_cost = round((volume / 1000) * unit_cost, 2) if metric and metric.title.strip().upper() == 'CPM' else round(volume * unit_cost, 2)
                    IODetails.objects.create(io=order, net_cost=net_cost, **item_data)
        return sub_campaign
    def update(self, instance, validated_data):
        nested_orders = validated_data.pop('insertion_order', None)
        sub_campaign = super().update(instance, validated_data)
        if nested_orders is not None:
            from datetime import datetime
            from django.db import transaction
            with transaction.atomic():
                for order_data in nested_orders:
                    line_items = order_data.pop('io_details', [])
                    order_id = order_data.pop('id', None)
                    if order_id:
                        order = sub_campaign.insertion_order.filter(pk=order_id).first()
                        if not order:
                            raise serializers.ValidationError({'insertion_orders': 'An insertion order does not belong to this sub campaign.'})
                        for key, value in order_data.items():
                            setattr(order, key, value)
                        order.save()
                    else:
                        order_data.pop('id', None)
                        prefix = f"BT{'D' if sub_campaign.campaign.company.is_domestic else 'I'}{datetime.now():%y}"
                        count = InsertionOrders.objects.filter(order_id__icontains=prefix).count()
                        order = InsertionOrders.objects.create(sub_campaign=sub_campaign, order_id=f'{prefix}{count + 1:06d}', order_taken_by=self.context['request'].user, **order_data)
                    for item_data in line_items:
                        item_id = item_data.pop('id', None)
                        metric = item_data.get('ad_metrics')
                        volume = item_data.get('volume', 0)
                        unit_cost = item_data.get('unit_cost', 0)
                        item_data['net_cost'] = round((volume / 1000) * unit_cost, 2) if metric and metric.title.strip().upper() == 'CPM' else round(volume * unit_cost, 2)
                        if item_id:
                            item = order.io_details.filter(pk=item_id).first()
                            if not item:
                                raise serializers.ValidationError({'line_items': 'A line item does not belong to this insertion order.'})
                            for key, value in item_data.items():
                                setattr(item, key, value)
                            item.save()
                        else:
                            item_data.pop('id', None)
                            IODetails.objects.create(io=order, **item_data)
        return sub_campaign
    def to_representation(self, instance):
        data = super().to_representation(instance)
        view = self.context.get('view')
        if getattr(view, 'action', None) in {'create', 'retrieve', 'update', 'partial_update'}:
            data['insertion_orders'] = SubCampaignInsertionOrderInputSerializer(
                instance.insertion_order.all(), many=True, context=self.context
            ).data
        return data
    def get_total_volume_booked(self,o): return o.total_volume_booked() or 0
    def get_total_volume_delivered(self,o): return o.total_volume_delivered() or 0
    def get_remaining_volume(self,o): return o.remaining_volumes()
    def get_total_budget(self,o): return o.total_budget()
    def get_report_status(self, obj):
        today = date.today()
        results = []
        for order in obj.insertion_order.all():
            for item in order.io_details.all():
                reports = list(item.reports.all())
                latest = max(reports, key=lambda report: report.report_on, default=None)
                if latest is None:
                    continue
                is_cpc = item.ad_metrics.title.strip().upper() != 'CPM'
                achieved = sum((report.clicks if is_cpc else report.impression) for report in reports)
                remaining_days = max((item.end_date - today).days, 0)
                daily_target = round((item.volume - achieved) / remaining_days) if remaining_days else 0
                actual_daily = latest.clicks if is_cpc else latest.impression
                percentage = round((daily_target - actual_daily) * 100 / actual_daily) if actual_daily else 0
                if percentage > 10 or percentage < -10:
                    results.append({
                        'line_item_id': item.item_id,
                        'name': item.description,
                        'percentage': percentage,
                        'tone': 'under' if percentage > 10 else 'over',
                    })
        return results

class EmailCCContentSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    class Meta:
        model = EmailCCContent
        fields = ('id', 'cc_email')


class InsertionOrderSerializer(serializers.ModelSerializer):
    campaign_id = serializers.CharField(source='sub_campaign.campaign.campaign_id', read_only=True)
    campaign_name = serializers.CharField(source='sub_campaign.campaign.name', read_only=True)
    company_name = serializers.CharField(source='sub_campaign.campaign.company.name', read_only=True)
    sub_campaign_name = serializers.CharField(source='sub_campaign.name', read_only=True)
    contact_person_name = serializers.CharField(source='contact_person.name', read_only=True)
    created_by_name = serializers.CharField(source='order_taken_by.email', read_only=True)
    total_impressions = serializers.SerializerMethodField()
    total_impression = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_clicks = serializers.SerializerMethodField()
    total_cost = serializers.SerializerMethodField()
    line_items = SubCampaignLineItemInputSerializer(source='io_details', many=True, required=False, write_only=True)
    cc_emails = EmailCCContentSerializer(source='emailcccontent_set', many=True, required=False, write_only=True)
    class Meta:
        model = InsertionOrders
        fields = ('id','campaign_id','campaign_name','company_name','sub_campaign','sub_campaign_name','order_id','report_id','name','work_order_no','contact_person','contact_person_name','start_date','end_date','to_email','geo','payment_type','payment_term','order_taken_by','created_by_name','io_file','signed_io','status','created_on','total_impressions','total_impression','remaining_volume','total_clicks','total_cost','line_items','cc_emails')
        read_only_fields = ('order_id','order_taken_by','created_on','io_file','total_impressions','total_impression','remaining_volume','total_clicks','total_cost')
    def get_total_impressions(self,o): return o.total_impressions() or 0
    def get_total_impression(self,o): return o.total_impression()
    def get_remaining_volume(self,o): return o.remaining_volumes()
    def get_total_clicks(self,o): return o.total_clicks()
    def get_total_cost(self,o): return o.total_cost()
    @staticmethod
    def _net_cost(item_data):
        metric = item_data.get('ad_metrics')
        volume = item_data.get('volume', 0)
        unit_cost = item_data.get('unit_cost', 0)
        return round((volume / 1000) * unit_cost, 2) if metric and metric.title.strip().upper() == 'CPM' else round(volume * unit_cost, 2)
    def create(self, validated_data):
        from django.db import transaction
        line_items = validated_data.pop('io_details', [])
        cc_emails = validated_data.pop('emailcccontent_set', [])
        with transaction.atomic():
            order = InsertionOrders.objects.create(**validated_data)
            for item_data in line_items:
                item_data.pop('id', None)
                IODetails.objects.create(io=order, net_cost=self._net_cost(item_data), **item_data)
            for email_data in cc_emails:
                EmailCCContent.objects.create(io=order, **email_data)
        return order
    def update(self, instance, validated_data):
        from django.db import transaction
        line_items = validated_data.pop('io_details', None)
        cc_emails = validated_data.pop('emailcccontent_set', None)
        with transaction.atomic():
            for key, value in validated_data.items(): setattr(instance, key, value)
            instance.save()
            if line_items is not None:
                for item_data in line_items:
                    item_id = item_data.pop('id', None)
                    if item_id:
                        item = instance.io_details.filter(pk=item_id).first()
                        if not item:
                            raise serializers.ValidationError({'line_items': 'A booking detail does not belong to this insertion order.'})
                        for key, value in item_data.items(): setattr(item, key, value)
                        item.net_cost = self._net_cost(item_data)
                        item.save()
                    else:
                        item_data.pop('id', None)
                        IODetails.objects.create(io=instance, net_cost=self._net_cost(item_data), **item_data)
            if cc_emails is not None:
                instance.emailcccontent_set.all().delete()
                for email_data in cc_emails:
                    email_data.pop('id', None)
                    EmailCCContent.objects.create(io=instance, **email_data)
        return instance
    def to_representation(self, instance):
        data = super().to_representation(instance)
        view = self.context.get('view')
        if getattr(view, 'action', None) == 'retrieve':
            data['line_items'] = LineItemSerializer(instance.io_details.all(), many=True, context=self.context).data
            data['cc_emails'] = EmailCCContentSerializer(instance.emailcccontent_set.all(), many=True, context=self.context).data
        return data

class LineItemSerializer(serializers.ModelSerializer):
    io_id = serializers.CharField(source='io.order_id', read_only=True)
    io_name = serializers.CharField(source='io.name', read_only=True)
    campaign_id = serializers.CharField(source='io.sub_campaign.campaign.campaign_id', read_only=True)
    campaign_name = serializers.CharField(source='io.sub_campaign.campaign.name', read_only=True)
    sub_campaign_id = serializers.CharField(source='io.sub_campaign.booking_id', read_only=True)
    sub_campaign_name = serializers.CharField(source='io.sub_campaign.name', read_only=True)
    company_name = serializers.CharField(source='io.sub_campaign.campaign.company.name', read_only=True)
    ethnicity_name = serializers.CharField(source='ethinicity.title', read_only=True)
    ad_format_name = serializers.CharField(source='ad_type.title', read_only=True)
    metric_name = serializers.CharField(source='ad_metrics.title', read_only=True)
    total_impression = serializers.SerializerMethodField()
    total_clicks = serializers.SerializerMethodField()
    total_ctr = serializers.SerializerMethodField()
    class Meta:
        model = IODetails
        fields = ('id','io','io_id','io_name','campaign_id','campaign_name','sub_campaign_id','sub_campaign_name','company_name','item_id','report_id','description','category','ethinicity','ethnicity_name','start_date','end_date','ad_type','ad_format_name','ad_metrics','metric_name','unit_cost','volume','avg_ctr','net_cost','status','total_impression','total_clicks','total_ctr')
        read_only_fields = ('item_id','net_cost','total_impression','total_clicks','total_ctr')
    def get_total_impression(self,o): return o.total_impression()
    def get_total_clicks(self,o): return o.total_clicks()
    def get_total_ctr(self,o): return o.total_ctr()


