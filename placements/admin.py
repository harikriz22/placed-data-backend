import csv

from django import forms
from django.conf import settings
from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Count
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.html import format_html

from .models import Placement, StaffAccount, placement_stats
from .security import clean_photo
from .views import is_user_admin

CSV_FIELDS = [
    "id", "full_name", "contact_number", "email", "placement_month", "placement_year", "company",
    "designation", "course", "batch_name", "trainer_name", "qualification", "college", "photo", "photo_link", "status",
    "marketing_verified", "placed_by_tmz", "package", "journey_poster",
    "marketing_photo", "community_shared", "created_by", "linkedin", "instagram",
    "placement_type", "job_location", "joining_date", "consent", "is_published", "created_at",
]


class PlacementForm(forms.ModelForm):
    class Meta:
        labels = {"placed_by_tmz": "Placement team", "marketing_photo": "Completed design"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Imported records may have no photo yet, or lack details the sheet does not have.
        for name in ["photo", "email", "placement_type", "job_location"]:
            if self.instance.pk and name in self.fields:
                self.fields[name].required = False

    def _cleaned(self, name):
        value = self.cleaned_data[name]
        return clean_photo(value) if isinstance(value, UploadedFile) else value  # leave an unchanged photo alone

    def clean_photo(self):
        return self._cleaned("photo")

    def clean_marketing_photo(self):
        return self._cleaned("marketing_photo")


@admin.register(Placement)
class PlacementAdmin(admin.ModelAdmin):
    form = PlacementForm
    change_list_template = "admin/placements/placement/change_list.html"
    list_display = ["thumb", "full_name", "company", "designation", "course",
                    "placement_month", "placement_year", "consent", "status", "is_published"]
    list_display_links = ["thumb", "full_name"]
    list_filter = ["status", "is_published", "consent", "placement_year", "placement_month",
                   "course", "placement_type", "company", "marketing_verified",
                   "community_shared"]
    search_fields = ["full_name", "company", "email", "contact_number", "college", "batch_name", "trainer_name"]
    readonly_fields = ["photo_preview", "created_by", "created_at", "updated_at"]
    actions = ["approve", "reject", "publish", "unpublish", "export_csv"]
    fieldsets = [
        ("Student", {"fields": ["full_name", "contact_number", "email", "course", "batch_name", "trainer_name", "qualification", "college"]}),
        ("Placement", {"fields": ["placement_type", "company", "designation", "placement_month",
                                  "placement_year", "job_location", "joining_date"]}),
        ("Photo & consent", {"fields": ["photo", "photo_preview", "consent", "declaration", "testimonial",
                                        "linkedin", "instagram"]}),
        ("Workflow", {"fields": ["status", "is_published", "created_by", "created_at", "updated_at"]}),
        ("Internal tracking", {"fields": ["photo_link", "marketing_verified", "placed_by_tmz",
                                          "package", "journey_poster", "marketing_photo", "community_shared"]}),
    ]

    @admin.display(description="Photo")
    def thumb(self, obj):
        if obj.photo:
            return format_html('<img src="{}" style="width:40px;height:40px;object-fit:cover;border-radius:50%">', obj.photo.url)
        return "-"

    @admin.display(description="Preview")
    def photo_preview(self, obj):
        if obj.photo:
            return format_html('<img src="{}" style="max-width:200px;border-radius:8px">', obj.photo.url)
        return "-"

    def save_model(self, request, obj, form, change):
        if not change:
            obj.created_by = request.user.get_username()
        super().save_model(request, obj, form, change)

    @admin.action(description="Approve selected", permissions=["change"])
    def approve(self, request, queryset):
        n = queryset.update(status=Placement.Status.APPROVED)
        self.message_user(request, f"{n} approved.")

    @admin.action(description="Reject selected (also unpublishes)", permissions=["change"])
    def reject(self, request, queryset):
        n = queryset.update(status=Placement.Status.REJECTED, is_published=False)
        self.message_user(request, f"{n} rejected.")

    @admin.action(description="Publish selected (appears once approved with consent)", permissions=["change"])
    def publish(self, request, queryset):
        n = queryset.update(is_published=True)
        self.message_user(request, f"{n} published.")

    @admin.action(description="Unpublish selected", permissions=["change"])
    def unpublish(self, request, queryset):
        n = queryset.update(is_published=False)
        self.message_user(request, f"{n} unpublished.")

    @admin.action(description="Export selected to CSV (Excel)", permissions=["view"])
    def export_csv(self, request, queryset):
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="placements.csv"'
        resp.write("﻿")  # BOM so Excel reads UTF-8 names correctly
        w = csv.writer(resp)
        w.writerow(CSV_FIELDS)
        for row in queryset.values_list(*CSV_FIELDS):
            row = [request.build_absolute_uri(settings.MEDIA_URL + v) if f in ("photo", "marketing_photo") and v else v
                   for f, v in zip(CSV_FIELDS, row)]
            # Neutralise spreadsheet formulas typed into form fields.
            w.writerow(["'" + v if isinstance(v, str) and v[:1] in tuple("=+-@\t\r") else v for v in row])
        return resp

    def get_urls(self):
        return [path("stats/", self.admin_site.admin_view(self.stats_view), name="placement_stats")] + super().get_urls()

    def stats_view(self, request):
        all_qs = Placement.objects.all()
        ctx = {
            **self.admin_site.each_context(request),
            "title": "Placement statistics",
            "public": placement_stats(Placement.objects.public()),
            "by_status": all_qs.order_by().values("status").annotate(count=Count("id")).order_by("status"),
            "by_year": all_qs.order_by().values("placement_year").annotate(count=Count("id")).order_by("-placement_year"),
            "top_companies": all_qs.filter(status=Placement.Status.APPROVED).order_by()
                .values("company").annotate(count=Count("id")).order_by("-count")[:10],
            "opts": self.model._meta,
        }
        return TemplateResponse(request, "admin/placements/stats.html", ctx)


@admin.register(StaffAccount)
class StaffAccountAdmin(admin.ModelAdmin):
    list_display = ["full_name", "user", "email_display", "status", "reviewed_by", "created_at"]
    list_filter = ["status"]
    search_fields = ["full_name", "user__username", "user__email"]
    # status is read-only: only the actions below also switch the account itself on or off.
    readonly_fields = ["user", "status", "created_at", "reviewed_by", "reviewed_at"]
    actions = ["approve_users", "reject_users"]

    def has_review_permission(self, request):
        return is_user_admin(request.user)  # same rule as the staff page

    @admin.display(description="Email")
    def email_display(self, obj):
        return obj.user.email

    @admin.action(description="Accept selected users", permissions=["review"])
    def approve_users(self, request, queryset):
        perms = Permission.objects.filter(
            content_type__app_label="placements",
            codename__in=["view_placement", "add_placement", "change_placement", "delete_placement"],
        )
        for acc in queryset.select_related("user"):
            acc.user.is_active = True
            acc.user.is_staff = True
            acc.user.save(update_fields=["is_active", "is_staff"])
            acc.user.user_permissions.add(*perms)
            acc.status = StaffAccount.VerificationStatus.APPROVED
            acc.reviewed_by = request.user.get_username()
            acc.reviewed_at = timezone.now()
            acc.save(update_fields=["status", "reviewed_by", "reviewed_at"])
        self.message_user(request, f"{queryset.count()} user(s) accepted.")

    @admin.action(description="Reject selected users", permissions=["review"])
    def reject_users(self, request, queryset):
        perms = Permission.objects.filter(
            content_type__app_label="placements",
            codename__in=["view_placement", "add_placement", "change_placement", "delete_placement"],
        )
        n = 0
        for acc in queryset.select_related("user"):
            if acc.user.is_superuser:
                continue
            acc.user.is_active = False
            acc.user.is_staff = False
            acc.user.save(update_fields=["is_active", "is_staff"])
            acc.user.user_permissions.remove(*perms)
            acc.status = StaffAccount.VerificationStatus.REJECTED
            acc.reviewed_by = request.user.get_username()
            acc.reviewed_at = timezone.now()
            acc.save(update_fields=["status", "reviewed_by", "reviewed_at"])
            n += 1
        self.message_user(request, f"{n} user(s) rejected.")
