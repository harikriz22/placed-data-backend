import re

from django.db.models import Q
from rest_framework import serializers

from .models import Placement, StaffAccount
from .security import clean_photo


class PlacementChecks(serializers.ModelSerializer):
    def validate_contact_number(self, value):
        # Same rule as the form's pattern; the browser check alone can be bypassed.
        if not re.fullmatch(r"[0-9+\- ]{7,20}", value):
            raise serializers.ValidationError("Enter a valid contact number (digits, +, - or spaces).")
        return value

    def validate_photo(self, value):
        return clean_photo(value)

    def validate_marketing_photo(self, value):
        return clean_photo(value) if value else value


class SubmissionSerializer(PlacementChecks):
    class Meta:
        model = Placement
        fields = [
            "full_name", "contact_number", "email", "course", "qualification", "college",
            "placement_type", "company", "designation", "placement_month", "placement_year",
            "job_location", "joining_date", "photo", "declaration", "testimonial",
            "linkedin", "instagram", "package",
        ]
        extra_kwargs = {"testimonial": {"max_length": 500}, "package": {"max_length": 40}}  # same limit as the form

    def validate_declaration(self, value):
        if not value:
            raise serializers.ValidationError("You must confirm the declaration.")
        return value

    def validate(self, data):
        dup = Placement.objects.filter(
            Q(email__iexact=data["email"]) | Q(contact_number=data["contact_number"])
        ).exclude(status=Placement.Status.REJECTED)
        if dup.exists():
            raise serializers.ValidationError(
                "A submission with this email or contact number already exists. "
                "Please contact the Placement Department to update it.")
        return data


class PublicPlacementSerializer(serializers.ModelSerializer):
    # Explicit field list: never add email, contact_number or other private fields here.
    month_name = serializers.CharField(source="get_placement_month_display")
    photo = serializers.SerializerMethodField()

    class Meta:
        model = Placement
        fields = [
            "id", "full_name", "course", "qualification", "college", "placement_type",
            "company", "designation", "placement_month", "month_name", "placement_year",
            "photo", "testimonial",
        ]

    def get_photo(self, obj):
        return obj.photo.url if obj.photo else ""  # relative URL, works behind any host/proxy; imported records may have none


class StaffPlacementSerializer(PlacementChecks):
    # Placement team only: read and edit everything, including contact details and internal tracking.
    month_name = serializers.CharField(source="get_placement_month_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = Placement
        fields = "__all__"
        read_only_fields = ["declaration", "created_by", "created_at", "updated_at"]
        # The team's sheet does not have these, so an imported record must be editable without them.
        extra_kwargs = {f: {"required": False, "allow_blank": True} for f in ["email", "placement_type", "job_location"]}

    def to_representation(self, obj):
        data = super().to_representation(obj)
        data["photo"] = obj.photo.url if obj.photo else ""  # relative URL, like the public API
        data["marketing_photo"] = obj.marketing_photo.url if obj.marketing_photo else ""
        return data

    def update(self, instance, validated_data):
        old_photo = instance.photo.name if "photo" in validated_data else None
        old_marketing = instance.marketing_photo.name if "marketing_photo" in validated_data else None
        instance = super().update(instance, validated_data)
        if old_photo and old_photo != instance.photo.name:
            instance.photo.storage.delete(old_photo)  # don't leave the replaced photo reachable
        if old_marketing and old_marketing != (instance.marketing_photo.name if instance.marketing_photo else None):
            instance.marketing_photo.storage.delete(old_marketing)
        return instance


class PlacementImportSerializer(StaffPlacementSerializer):
    class Meta(StaffPlacementSerializer.Meta):
        # Old sheets have gaps. Name, month and year are needed; the rest can be completed later.
        extra_kwargs = {**StaffPlacementSerializer.Meta.extra_kwargs, **{f: {"required": False} for f in [
            "contact_number", "course", "qualification", "college", "company", "designation", "photo"]}}


class StaffAccountSerializer(serializers.ModelSerializer):
    username = serializers.CharField(source="user.username", read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    is_active = serializers.BooleanField(source="user.is_active", read_only=True)
    is_superuser = serializers.BooleanField(source="user.is_superuser", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = StaffAccount
        fields = [
            "id", "full_name", "username", "email", "status", "status_label",
            "reviewed_by", "reviewed_at", "created_at", "is_active", "is_superuser",
        ]
