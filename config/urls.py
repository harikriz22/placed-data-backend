from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

admin.site.site_header = "TechMindZ Placement Admin"
admin.site.site_title = "TechMindZ Placement Admin"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("placements.urls")),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)  # static() is a no-op when DEBUG is off
