"""Login lockout, form limits and photo cleaning."""
import hashlib
import io

from django.contrib.auth.signals import user_login_failed
from django.core.cache import cache
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.dispatch import receiver
from PIL import Image, ImageOps
from rest_framework.throttling import AnonRateThrottle, BaseThrottle

# shortcut: the default cache counts per server process, use a shared cache (Redis) when running several workers.
LOCK_SECONDS = 15 * 60
MAX_FAILS_PER_ACCOUNT = 10  # same account from the same address
MAX_FAILS_PER_ADDRESS = 100  # one address trying many accounts; an office shares one address

MAX_PHOTO_BYTES = 5 * 1024 * 1024
MAX_PHOTO_PIXELS = 50_000_000
PHOTO_FORMATS = {"JPEG": ("JPEG", "jpg"), "MPO": ("JPEG", "jpg"), "PNG": ("PNG", "png"), "WEBP": ("WEBP", "webp")}


def _fail_keys(request, username):
    ip = BaseThrottle().get_ident(request) if request else ""
    account = hashlib.sha256(f"{ip}|{str(username).lower()}".encode()).hexdigest()
    return [(f"login-account-{account}", MAX_FAILS_PER_ACCOUNT),
            (f"login-address-{hashlib.sha256(str(ip).encode()).hexdigest()}", MAX_FAILS_PER_ADDRESS)]


def login_locked(request, username):
    return any(cache.get(key, 0) >= limit for key, limit in _fail_keys(request, username))


@receiver(user_login_failed)
def count_failed_login(sender, credentials, request=None, **kwargs):
    for key, _ in _fail_keys(request, credentials.get("username")):
        if not cache.add(key, 1, LOCK_SECONDS):
            try:
                cache.incr(key)
            except ValueError:  # expired between the two calls
                cache.set(key, 1, LOCK_SECONDS)


class LockoutBackend:
    """Listed first in AUTHENTICATION_BACKENDS, so it covers the staff page and Django admin alike."""

    def authenticate(self, request, username=None, password=None):
        if login_locked(request, username):
            raise PermissionDenied


class RegisterThrottle(AnonRateThrottle):
    scope = "register"


def clean_photo(upload, max_bytes=MAX_PHOTO_BYTES, max_side=None):
    """Validate an uploaded photo and re-encode it, which drops hidden data such as the GPS position."""
    if upload.size > max_bytes:
        raise ValidationError("Photo must be 5 MB or smaller.")
    try:
        upload.seek(0)
        img = Image.open(upload)
        if img.format not in PHOTO_FORMATS:
            raise ValidationError("Upload a JPG, PNG or WebP photo.")
        if img.width * img.height > MAX_PHOTO_PIXELS:
            raise ValidationError("Photo dimensions are too large. Use one under 50 megapixels.")
        fmt, ext = PHOTO_FORMATS[img.format]
        profile = img.info.get("icc_profile")
        img = ImageOps.exif_transpose(img)  # apply the rotation before its tag is dropped
        if max_side:
            img.thumbnail((max_side, max_side))
        out = io.BytesIO()
        img.save(out, fmt, quality=90, icc_profile=profile, exif=b"")
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        raise ValidationError("This photo could not be read. Try saving it again as a JPG.")
    return SimpleUploadedFile(f"photo.{ext}", out.getvalue(), content_type=f"image/{fmt.lower()}")
