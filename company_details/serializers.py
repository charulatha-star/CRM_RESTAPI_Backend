import re

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework import serializers

from .models import CompanyAddress, CompanyContacts, CompanyDetails, CompanyWalletHistory

User = get_user_model()


class CompanyContactSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    digital_signature = serializers.ImageField(required=False, allow_null=True)
    remove_signature = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = CompanyContacts
        exclude = ("company", "user")
        extra_kwargs = {"name": {"validators": []}}

    def validate(self, attrs):
        name = attrs.get("name")
        contact_id = attrs.get("id")
        if name:
            duplicates = CompanyContacts.objects.filter(name=name)
            if contact_id:
                duplicates = duplicates.exclude(pk=contact_id)
            if duplicates.exists():
                raise serializers.ValidationError({"name": "A contact with this name already exists."})
        return attrs


class CompanyAddressSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(required=False)
    delete = serializers.BooleanField(write_only=True, required=False, default=False)

    class Meta:
        model = CompanyAddress
        exclude = ("company",)


class CompanyDetailsSerializer(serializers.ModelSerializer):
    client_id = serializers.CharField(read_only=True)
    wallet_amount = serializers.IntegerField(read_only=True)
    country_name = serializers.CharField(source="country.title", read_only=True)
    billing_currency_symbol = serializers.CharField(source="billing_currency.currency_symbols", read_only=True)
    payment_term_name = serializers.CharField(source="payment_term.title", read_only=True, allow_null=True)
    client_type_name = serializers.CharField(source="client_type.title", read_only=True, allow_null=True)
    client_category_name = serializers.CharField(source="client_category.title", read_only=True, allow_null=True)
    client_tier_name = serializers.CharField(source="client_tier.title", read_only=True, allow_null=True)
    credited_amount = serializers.SerializerMethodField()
    debited_amount = serializers.SerializerMethodField()
    contacts = CompanyContactSerializer(many=True, required=False, source="companycontacts_set")
    addresses = CompanyAddressSerializer(many=True, required=False, source="companyaddress_set")
    add_wallet_points = serializers.IntegerField(required=False, min_value=0, write_only=True)

    class Meta:
        model = CompanyDetails
        exclude = ("user",)
        read_only_fields = ("client_id", "wallet_amount", "created_on", "updated_on")

    def get_credited_amount(self, obj):
        if hasattr(obj, "credited_total"):
            return obj.credited_total
        return obj.wallet_history.filter(is_credit=True).aggregate(amount=Sum("amount"))["amount"]

    def get_debited_amount(self, obj):
        if hasattr(obj, "debited_total"):
            return obj.debited_total
        return obj.wallet_history.filter(is_credit=False).aggregate(amount=Sum("amount"))["amount"]

    def validate_email(self, value):
        return value.strip()

    def validate(self, attrs):
        email = attrs.get("email", getattr(self.instance, "email", ""))
        company_qs = CompanyDetails.objects.filter(email__iexact=email)
        contact_qs = CompanyContacts.objects.filter(email__iexact=email)
        if self.instance:
            company_qs = company_qs.exclude(pk=self.instance.pk)
            contact_qs = contact_qs.exclude(company=self.instance)
        if company_qs.exists() or contact_qs.exists():
            raise serializers.ValidationError({"email": "Email Id already exists"})

        contact_data = attrs.get("companycontacts_set", [])
        allowed_domains = set()
        company_id = self.instance.pk if self.instance else None
        address_data = attrs.get("companyaddress_set", [])
        if company_id:
            for contact in contact_data:
                contact_id = contact.get("id")
                if contact_id and not CompanyContacts.objects.filter(pk=contact_id, company_id=company_id).exists():
                    raise serializers.ValidationError({"contacts": "A contact does not belong to this company."})
            for address in address_data:
                address_id = address.get("id")
                if address_id and not CompanyAddress.objects.filter(pk=address_id, company_id=company_id).exists():
                    raise serializers.ValidationError({"addresses": "An address does not belong to this company."})
            for address in CompanyContacts.objects.filter(company_id=company_id).values_list("email", flat=True):
                domain = self._email_domain(address)
                if domain:
                    allowed_domains.add(domain)
        for contact in contact_data:
            if contact.get("delete"):
                continue
            domain = self._email_domain(contact.get("email", ""))
            if domain:
                allowed_domains.add(domain)

        for field_name in ("default_email_send_to", "default_email_send_cc"):
            value = attrs.get(field_name, getattr(self.instance, field_name, "") if self.instance else "")
            if not value:
                continue
            try:
                CompanyDetails._meta.get_field(field_name).run_validators(value)
            except DjangoValidationError as exc:
                raise serializers.ValidationError({field_name: list(exc.messages)})
            emails = [entry.strip() for entry in value.split(",")]
            if allowed_domains:
                invalid = [entry for entry in emails if self._email_domain(entry) not in allowed_domains]
                if invalid:
                    raise serializers.ValidationError({field_name: "These email(s) don't match any Company Contact's domain ({}): {}".format(", ".join(sorted(allowed_domains)), ", ".join(invalid))})

        # The admin only permits a default contact belonging to this company.
        default_contact = attrs.get("default_contact_person")
        if default_contact and self.instance and default_contact.company_id != self.instance.pk:
            raise serializers.ValidationError({"default_contact_person": "Choose a contact belonging to this company."})
        if default_contact and not self.instance:
            raise serializers.ValidationError({"default_contact_person": "Add the company first, then choose its default contact."})
        return attrs

    @staticmethod
    def _email_domain(value):
        value = (value or "").strip().lower()
        return value.rsplit("@", 1)[-1] if "@" in value else ""

    @transaction.atomic
    def create(self, validated_data):
        contacts = validated_data.pop("companycontacts_set", [])
        addresses = validated_data.pop("companyaddress_set", [])
        wallet_topup = validated_data.pop("add_wallet_points", 0)
        email = User.objects.normalize_email(validated_data["email"])
        user = User.objects.create_user(
            username=email, email=email, first_name=validated_data["name"],
            password=email, is_staff=True,
        )
        user.groups.add(self._clients_group())
        latest = CompanyDetails.objects.order_by("id").last()
        counter = int(latest.client_id.replace("CL", "")) if latest else 0
        company = CompanyDetails.objects.create(user=user, client_id="CL{:05d}".format(counter + 1), **validated_data)
        self._save_contacts(company, contacts)
        self._save_addresses(company, addresses)
        self._apply_wallet_topup(company, wallet_topup)
        return company

    @transaction.atomic
    def update(self, instance, validated_data):
        contacts = validated_data.pop("companycontacts_set", None)
        addresses = validated_data.pop("companyaddress_set", None)
        wallet_topup = validated_data.pop("add_wallet_points", 0)
        for key, value in validated_data.items():
            setattr(instance, key, value)
        instance.save()
        if contacts is not None:
            self._save_contacts(instance, contacts)
        if addresses is not None:
            self._save_addresses(instance, addresses)
        self._apply_wallet_topup(instance, wallet_topup)
        return instance

    @staticmethod
    def _clients_group():
        from django.contrib.auth.models import Group
        try:
            return Group.objects.get(id=2)
        except Group.DoesNotExist as exc:
            raise serializers.ValidationError("The CRM Clients group (id=2) is missing.") from exc

    @staticmethod
    def _save_contacts(company, contacts):
        for payload in contacts:
            contact_id = payload.pop("id", None)
            remove_signature = payload.pop("remove_signature", False)
            payload.pop("delete", None)
            contact = CompanyContacts.objects.get(pk=contact_id, company=company) if contact_id else CompanyContacts(company=company)
            for key, value in payload.items():
                setattr(contact, key, value)
            if remove_signature and contact.digital_signature:
                contact.digital_signature.delete(save=False)
                contact.digital_signature = None
            contact_email = User.objects.normalize_email(contact.email)
            user = User.objects.filter(username__iexact=contact_email).first()
            if user is None:
                user = User.objects.create_user(
                    username=contact_email, email=contact_email, first_name=contact.name,
                    password=contact_email, is_staff=True,
                )
                user.groups.add(CompanyDetailsSerializer._clients_group())
            contact.user = user
            contact.save()

    @staticmethod
    def _save_addresses(company, addresses):
        for payload in addresses:
            address_id = payload.pop("id", None)
            delete = payload.pop("delete", False)
            if address_id:
                address = CompanyAddress.objects.get(pk=address_id, company=company)
                if delete:
                    address.delete()
                    continue
            else:
                if delete:
                    continue
                address = CompanyAddress(company=company)
            for key, value in payload.items():
                setattr(address, key, value)
            address.save()

    @staticmethod
    def _apply_wallet_topup(company, amount):
        if not amount:
            return
        company.wallet_amount += amount
        company.save(update_fields=["wallet_amount"])
        CompanyWalletHistory.objects.create(
            company=company,
            description=f"{amount} has added to wallet from Billiontags Team",
            amount=amount,
            is_credit=True,
        )
