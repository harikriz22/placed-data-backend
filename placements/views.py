import json

from django.contrib.auth import authenticate, login, logout
from django.http import JsonResponse
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST
from rest_framework import generics, parsers, permissions
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .models import COURSES, MONTHS, PLACEMENT_TYPES, Placement, placement_stats
from .serializers import PublicPlacementSerializer, StaffPlacementSerializer, SubmissionSerializer


class PublicPlacementList(generics.ListAPIView):
    # shortcut: returns every published record and the frontend filters; add pagination past a few thousand rows.
    queryset = Placement.objects.public()
    serializer_class = PublicPlacementSerializer


class SubmissionCreate(generics.CreateAPIView):
    serializer_class = SubmissionSerializer
    parser_classes = [parsers.MultiPartParser, parsers.FormParser]
    # Anonymous endpoint: without this, a logged-in admin submitting the form would hit DRF's session CSRF check.
    authentication_classes = []


@api_view(["GET"])
def stats(request):
    return Response(placement_stats(Placement.objects.public()))


@api_view(["GET"])
def options(request):
    return Response({
        "courses": COURSES,
        "placement_types": PLACEMENT_TYPES,
        "months": [{"value": v, "label": l} for v, l in MONTHS],
    })


# --- Staff (admin-only) area. Plain Django views so CsrfViewMiddleware protects login/logout. ---

def is_admin(user):
    # Same bar as seeing placements in Django admin; superusers pass automatically.
    return user.is_active and user.is_staff and user.has_perm("placements.view_placement")


class IsPlacementAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return is_admin(request.user)


@require_GET
@ensure_csrf_cookie  # gives the React login form a csrftoken cookie to send back
def staff_me(request):
    return JsonResponse({"username": request.user.get_username() if is_admin(request.user) else None})


@require_POST
def staff_login(request):
    try:
        body = json.loads(request.body)
    except ValueError:
        body = {}
    user = authenticate(request, username=body.get("username", ""), password=body.get("password", ""))
    if user is None or not is_admin(user):
        return JsonResponse({"error": "Wrong username or password, or not an admin account."}, status=400)
    login(request, user)
    return JsonResponse({"username": user.get_username()})


@require_POST
def staff_logout(request):
    logout(request)
    return JsonResponse({})


class StaffAccess:
    queryset = Placement.objects.all()
    serializer_class = StaffPlacementSerializer
    # View permission to get in; add/change/delete permissions for writes.
    permission_classes = [IsPlacementAdmin, permissions.DjangoModelPermissions]


class StaffPlacementList(StaffAccess, generics.ListCreateAPIView):
    # shortcut: all records in one response, the page filters; paginate past a few thousand rows.
    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user.get_username(), declaration=False)


class StaffPlacementDetail(StaffAccess, generics.RetrieveUpdateDestroyAPIView):
    pass
