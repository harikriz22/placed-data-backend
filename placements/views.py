import json
import re

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.models import Permission
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.validators import validate_email
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST, require_safe
from django.views.static import serve
from rest_framework import generics, parsers, permissions
from rest_framework.decorators import api_view, permission_classes
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from .importing import ImportProblem, import_placements
from .models import COURSES, MONTHS, PLACEMENT_TYPES, Placement, StaffAccount, placement_stats
from .notifications import notify_placement_heads
from .security import RegisterThrottle, login_locked
from .serializers import (
    PublicPlacementSerializer, StaffAccountSerializer, StaffPlacementSerializer, SubmissionSerializer,
)


class PublicPlacementList(generics.ListAPIView):
    # shortcut: returns every published record and the frontend filters; add pagination past a few thousand rows.
    queryset = Placement.objects.public()
    serializer_class = PublicPlacementSerializer


class SubmissionCreate(generics.CreateAPIView):
    serializer_class = SubmissionSerializer
    parser_classes = [parsers.MultiPartParser, parsers.FormParser]
    # Anonymous endpoint: without this, a logged-in admin submitting the form would hit DRF's session CSRF check.
    authentication_classes = []
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "submissions"

    def perform_create(self, serializer):
        site = settings.FRONTEND_URL or self.request.build_absolute_uri("/")[:-1]
        notify_placement_heads(serializer.save(), f"{site}/staff")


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


def is_user_admin(user):
    return user.is_active and (user.is_superuser or user.has_perm("auth.change_user"))


class IsPlacementAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return is_admin(request.user)


class IsUserAdmin(permissions.BasePermission):
    def has_permission(self, request, view):
        return is_user_admin(request.user)


@require_safe
def media(request, path):
    # A photo is open to everyone only while its record is on the public site; otherwise staff only.
    if not (Placement.objects.public().filter(photo=path).exists() or is_admin(request.user)):
        raise Http404
    if hasattr(default_storage, "signed_url"):
        response = redirect(default_storage.signed_url(path))
        response["Cache-Control"] = "private, max-age=240"  # shorter than the signed link works
        return response
    response = serve(request, path, document_root=settings.MEDIA_ROOT)
    response["Cache-Control"] = "private, max-age=300"  # shared caches must not outlive an unpublish
    return response


def json_text_fields(request):
    """The JSON body's text values; anything malformed or of another type is dropped."""
    try:
        body = json.loads(request.body)
    except ValueError:
        return {}
    return {k: v for k, v in body.items() if isinstance(v, str)} if isinstance(body, dict) else {}


@require_GET
@ensure_csrf_cookie  # gives the React login form a csrftoken cookie to send back
def staff_me(request):
    if not is_admin(request.user):
        return JsonResponse({"username": None, "is_user_admin": False})
    return JsonResponse({
        "username": request.user.get_username(),
        "is_user_admin": is_user_admin(request.user),
    })


@require_POST
def staff_login(request):
    body = json_text_fields(request)
    username = body.get("username", "").strip()
    password = body.get("password", "")
    if login_locked(request, username):
        return JsonResponse({"error": "Too many failed sign-ins. Wait 15 minutes and try again."}, status=429)
    user = authenticate(request, username=username, password=password)
    if user is None:
        User = get_user_model()
        existing = User.objects.filter(username=username).first()
        if existing and existing.check_password(password) and not existing.is_active:
            acc = getattr(existing, "staff_account", None)
            if acc and acc.status == StaffAccount.VerificationStatus.PENDING:
                return JsonResponse({"error": "Your account is pending admin verification."}, status=400)
            if acc and acc.status == StaffAccount.VerificationStatus.REJECTED:
                return JsonResponse({"error": "Your registration request was rejected by an administrator."}, status=400)
        return JsonResponse({"error": "Wrong username or password, or not an admin account."}, status=400)
    if not is_admin(user):
        return JsonResponse({"error": "Wrong username or password, or not an admin account."}, status=400)
    login(request, user)
    return JsonResponse({"username": user.get_username(), "is_user_admin": is_user_admin(user)})


@require_POST
def staff_register(request):
    if not RegisterThrottle().allow_request(request, None):
        return JsonResponse({"error": "Too many registration attempts. Try again in an hour."}, status=429)
    body = json_text_fields(request)
    full_name = body.get("full_name", "").strip()
    username = body.get("username", "").strip()
    email = body.get("email", "").strip().lower()
    password = body.get("password", "")
    confirm_password = body.get("confirm_password")

    errors = {}
    if not full_name:
        errors["full_name"] = "Full name is required."
    elif len(full_name) > 120:
        errors["full_name"] = "Full name must be 120 characters or fewer."
    if not username or len(username) < 3:
        errors["username"] = "Username must be at least 3 characters."
    try:
        validate_email(email)
    except ValidationError:
        errors["email"] = "Enter a valid email address."
    if confirm_password is not None and password != confirm_password:
        errors["confirm_password"] = "Passwords do not match."

    User = get_user_model()
    draft = User(username=username, email=email, first_name=full_name)
    try:
        draft.clean_fields(exclude=["password", "first_name", *errors])
    except ValidationError as e:
        errors.update({field: " ".join(messages) for field, messages in e.message_dict.items()})
    try:
        validate_password(password, draft)
    except ValidationError as e:
        errors["password"] = " ".join(e.messages)
    if username and User.objects.filter(username__iexact=username).exists():
        errors["username"] = "This username is already taken."
    if email and User.objects.filter(email__iexact=email).exists():
        errors["email"] = "An account with this email already exists."

    if errors:
        return JsonResponse({"errors": errors}, status=400)

    with transaction.atomic():
        user = User.objects.create_user(
            username=username, email=email, password=password,
            first_name=full_name, is_active=False, is_staff=False,
        )
        StaffAccount.objects.create(user=user, full_name=full_name, status=StaffAccount.VerificationStatus.PENDING)

    return JsonResponse({
        "message": "Registration submitted! An administrator will verify and approve your account before you can sign in.",
    }, status=201)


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


class StaffPlacementImport(StaffAccess, generics.GenericAPIView):
    parser_classes = [parsers.MultiPartParser]

    def post(self, request):
        upload = request.FILES.get("file")
        number = lambda key: int(request.data[key]) if re.fullmatch(r"\d{1,4}", str(request.data.get(key, ""))) else None
        if not upload:
            return Response({"error": "Choose a CSV file."}, status=400)
        try:
            return Response(import_placements(upload, number("year"), request.user.get_username(), number("start") or 0))
        except ImportProblem as e:
            return Response({"error": str(e)}, status=400)


class StaffPlacementDetail(StaffAccess, generics.RetrieveUpdateDestroyAPIView):
    pass


class StaffUserList(generics.ListAPIView):
    queryset = StaffAccount.objects.select_related("user").all()
    serializer_class = StaffAccountSerializer
    permission_classes = [IsUserAdmin]


@api_view(["POST"])
@permission_classes([IsUserAdmin])
def staff_user_verify(request, pk, decision):
    account = get_object_or_404(StaffAccount.objects.select_related("user"), pk=pk)
    user = account.user
    placement_perms = Permission.objects.filter(
        content_type__app_label="placements",
        codename__in=["view_placement", "add_placement", "change_placement", "delete_placement"],
    )
    if decision == "approve":
        user.is_active = True
        user.is_staff = True
        user.save(update_fields=["is_active", "is_staff"])
        user.user_permissions.add(*placement_perms)
        account.status = StaffAccount.VerificationStatus.APPROVED
    elif decision == "reject":
        if user.is_superuser:
            return Response({"error": "Cannot reject a superuser account."}, status=400)
        user.is_active = False
        user.is_staff = False
        user.save(update_fields=["is_active", "is_staff"])
        user.user_permissions.remove(*placement_perms)
        account.status = StaffAccount.VerificationStatus.REJECTED
    else:
        return Response({"error": "Invalid action."}, status=400)

    account.reviewed_by = request.user.get_username()
    account.reviewed_at = timezone.now()
    account.save(update_fields=["status", "reviewed_by", "reviewed_at"])
    return Response(StaffAccountSerializer(account).data)
