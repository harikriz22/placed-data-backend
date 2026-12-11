import re

from django.db.models import Q
from rest_framework import serializers

from .models import Placement

MAX_PHOTO_BYTES = 5 * 1024 * 1024


class PlacementChecks(serializers.ModelSerializer):
    def validate_contact_number(self, value):
        # Same rule as the form's pattern; the browser check alone can be bypassed.
        if not re.fullmatch(r"[0-9+\- ]{7,20}", value):
            raise serializers.ValidationError("Enter a valid contact number (digits, +, - or spaces).")
        return value

    def validate_photo(self, value):
        if value.size > MAX_PHOTO_BYTES:
            raise serializers.ValidationError("Photo must be 5 MB or smaller.")
        return value


class SubmissionSerializer(PlacementChecks):
    class Meta:
        model = Placement
        fields = [
            "full_name", "contact_number", "email", "course", "qualification", "college",
            "placement_type", "company", "designation", "placement_month", "placement_year",
            "job_location", "joining_date", "photo", "consent", "declaration", "testimonial",
            "linkedin", "instagram",
        ]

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
    photo = serializers.CharField(source="photo.url")  # relative URL, works behind any host/proxy

    class Meta:
        model = Placement
        fields = [
            "id", "full_name", "course", "qualification", "college", "placement_type",
            "company", "designation", "placement_month", "month_name", "placement_year",
            "photo", "testimonial",
        ]


class StaffPlacementSerializer(PlacementChecks):
    # Placement team only: read and edit everything, including contact details and internal tracking.
    month_name = serializers.CharField(source="get_placement_month_display", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)

    class Meta:
        model = Placement
        fields = "__all__"
        read_only_fields = ["declaration", "created_by", "created_at", "updated_at"]

    def to_representation(self, obj):
        data = super().to_representation(obj)
        data["photo"] = obj.photo.url if obj.photo else ""  # relative URL, like the public API
        return data

    def validate(self, data):
        get = lambda k: data.get(k, getattr(self.instance, k, None))
        # Same rule as Django admin: only approved, consented records can go live.
        if get("is_published") and (get("status") != Placement.Status.APPROVED or not get("consent")):
            raise serializers.ValidationError(
                {"is_published": ["Only approved records with student consent can be published."]})
        return data

    def update(self, instance, validated_data):
        old = instance.photo.name if "photo" in validated_data else None
        instance = super().update(instance, validated_data)
        if old and old != instance.photo.name:
            instance.photo.storage.delete(old)  # don't leave the replaced photo reachable
        return instance
