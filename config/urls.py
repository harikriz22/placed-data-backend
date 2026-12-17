from django.contrib import admin
from django.urls import include, path

from placements.views import media

admin.site.site_header = "TechMindZ Placement Admin"
admin.site.site_title = "TechMindZ Placement Admin"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("placements.urls")),
    path("media/<path:path>", media),
]
