from rest_framework import serializers
from .models import Campaigns, SubCampaign, InsertionOrders, IODetails

class CampaignSerializer(serializers.ModelSerializer):
    company_name = serializers.CharField(source='company.name', read_only=True)
    client_id = serializers.CharField(source='company.client_id', read_only=True)
    campaign_id = serializers.SerializerMethodField()
    total_volume = serializers.SerializerMethodField()
    total_impression = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_clicks = serializers.SerializerMethodField()
    total_cost = serializers.SerializerMethodField()
    class Meta:
        model = Campaigns
        fields = ('id','campaign_id','name','company','company_name','client_id','work_order_no','purchase_order_no','start_date','end_date','status','payment_type','payment_term','is_active','total_volume','total_impression','remaining_volume','total_clicks','total_cost')
    def get_campaign_id(self, o): return o.get_campaign_id()
    def get_total_volume(self, o): return o.total_volume() or 0
    def get_total_impression(self, o): return o.total_impression()
    def get_remaining_volume(self, o): return o.remaining_volumes()
    def get_total_clicks(self, o): return o.total_clicks()
    def get_total_cost(self, o): return o.total_cost()

class SubCampaignSerializer(serializers.ModelSerializer):
    campaign_id = serializers.CharField(source='campaign.campaign_id', read_only=True)
    campaign_name = serializers.CharField(source='campaign.name', read_only=True)
    company_name = serializers.CharField(source='campaign.company.name', read_only=True)
    total_volume_booked = serializers.SerializerMethodField()
    total_volume_delivered = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_budget = serializers.SerializerMethodField()
    class Meta:
        model = SubCampaign
        read_only_fields = ('booking_id',)
        fields = ('id','campaign','campaign_id','campaign_name','company_name','booking_id','name','start_date','end_date','status','is_active','total_volume_booked','total_volume_delivered','remaining_volume','total_budget')
    def get_total_volume_booked(self,o): return o.total_volume_booked() or 0
    def get_total_volume_delivered(self,o): return o.total_volume_delivered() or 0
    def get_remaining_volume(self,o): return o.remaining_volumes()
    def get_total_budget(self,o): return o.total_budget()

class InsertionOrderSerializer(serializers.ModelSerializer):
    campaign_id = serializers.CharField(source='sub_campaign.campaign.campaign_id', read_only=True)
    campaign_name = serializers.CharField(source='sub_campaign.campaign.name', read_only=True)
    company_name = serializers.CharField(source='sub_campaign.campaign.company.name', read_only=True)
    sub_campaign_name = serializers.CharField(source='sub_campaign.name', read_only=True)
    contact_person_name = serializers.CharField(source='contact_person.name', read_only=True)
    total_impressions = serializers.SerializerMethodField()
    total_impression = serializers.SerializerMethodField()
    remaining_volume = serializers.SerializerMethodField()
    total_clicks = serializers.SerializerMethodField()
    total_cost = serializers.SerializerMethodField()
    class Meta:
        model = InsertionOrders
        fields = ('id','campaign_id','campaign_name','company_name','sub_campaign','sub_campaign_name','order_id','report_id','name','work_order_no','contact_person','contact_person_name','start_date','end_date','to_email','geo','payment_type','payment_term','order_taken_by','io_file','signed_io','status','created_on','total_impressions','total_impression','remaining_volume','total_clicks','total_cost')
        read_only_fields = ('order_id','order_taken_by','created_on','io_file','total_impressions','total_impression','remaining_volume','total_clicks','total_cost')
    def get_total_impressions(self,o): return o.total_impressions() or 0
    def get_total_impression(self,o): return o.total_impression()
    def get_remaining_volume(self,o): return o.remaining_volumes()
    def get_total_clicks(self,o): return o.total_clicks()
    def get_total_cost(self,o): return o.total_cost()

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


