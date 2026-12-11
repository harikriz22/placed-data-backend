import csv

from django.conf import settings
from django.contrib import admin, messages
from django.db.models import Count
from django.http import HttpResponse
from django.template.response import TemplateResponse
from django.urls import path
from django.utils.html import format_html

from .models import Placement, placement_stats

CSV_FIELDS = [
    "id", "full_name", "contact_number", "email", "placement_month", "placement_year", "company",
    "designation", "course", "qualification", "college", "photo", "photo_link", "status",
    "marketing_verified", "photo_eta", "placed_by_tmz", "package", "journey_poster",
    "design_completed", "community_shared", "created_by", "linkedin", "instagram",
    "placement_type", "job_location", "joining_date", "consent", "is_published", "created_at",
]


@admin.register(Placement)
class PlacementAdmin(admin.ModelAdmin):
    change_list_template = "admin/placements/placement/change_list.html"
    list_display = ["thumb", "full_name", "company", "designation", "course",
                    "placement_month", "placement_year", "consent", "status", "is_published"]
    list_display_links = ["thumb", "full_name"]
    list_filter = ["status", "is_published", "consent", "placement_year", "placement_month",
                   "course", "placement_type", "company", "marketing_verified", "placed_by_tmz",
                   "design_completed", "community_shared"]
    search_fields = ["full_name", "company", "email", "contact_number", "college"]
    readonly_fields = ["photo_preview", "created_by", "created_at", "updated_at"]
    actions = ["approve", "reject", "publish", "unpublish", "export_csv"]
    fieldsets = [
        ("Student", {"fields": ["full_name", "contact_number", "email", "course", "qualification", "college"]}),
        ("Placement", {"fields": ["placement_type", "company", "designation", "placement_month",
                                  "placement_year", "job_location", "joining_date"]}),
        ("Photo & consent", {"fields": ["photo", "photo_preview", "consent", "declaration", "testimonial",
                                        "linkedin", "instagram"]}),
        ("Workflow", {"fields": ["status", "is_published", "created_by", "created_at", "updated_at"]}),
        ("Internal tracking", {"fields": ["photo_link", "marketing_verified", "photo_eta", "placed_by_tmz",
                                          "package", "journey_poster", "design_completed", "community_shared"]}),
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
        # Same rule as the publish action: only approved, consented records can go live.
        if obj.is_published and (obj.status != Placement.Status.APPROVED or not obj.consent):
            obj.is_published = False
            self.message_user(request, "Not published: the record must be approved and have consent.", messages.WARNING)
        super().save_model(request, obj, form, change)

    @admin.action(description="Approve selected")
    def approve(self, request, queryset):
        n = queryset.update(status=Placement.Status.APPROVED)
        self.message_user(request, f"{n} approved.")

    @admin.action(description="Reject selected (also unpublishes)")
    def reject(self, request, queryset):
        n = queryset.update(status=Placement.Status.REJECTED, is_published=False)
        self.message_user(request, f"{n} rejected.")

    @admin.action(description="Publish selected (approved + consent only)")
    def publish(self, request, queryset):
        ok = queryset.filter(status=Placement.Status.APPROVED, consent=True)
        n = ok.update(is_published=True)
        skipped = queryset.count() - n
        self.message_user(request, f"{n} published.")
        if skipped:
            self.message_user(request, f"{skipped} skipped: not approved or no consent.", messages.WARNING)

    @admin.action(description="Unpublish selected")
    def unpublish(self, request, queryset):
        n = queryset.update(is_published=False)
        self.message_user(request, f"{n} unpublished.")

    @admin.action(description="Export selected to CSV (Excel)")
    def export_csv(self, request, queryset):
        resp = HttpResponse(content_type="text/csv; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="placements.csv"'
        resp.write("﻿")  # BOM so Excel reads UTF-8 names correctly
        w = csv.writer(resp)
        w.writerow(CSV_FIELDS)
        for row in queryset.values_list(*CSV_FIELDS):
            row = [request.build_absolute_uri(settings.MEDIA_URL + v) if f == "photo" and v else v
                   for f, v in zip(CSV_FIELDS, row)]
            # Neutralise spreadsheet formulas typed into form fields.
            w.writerow(["'" + v if isinstance(v, str) and v[:1] in "=+-@" else v for v in row])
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
