import uuid
from pathlib import Path

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
 
COURSES = [
    "Digital Marketing", "UIUX", "Cyber Security", "MernStack", "Flutter",
    "Java", "Software Testing", "Python Django", "DevOps", "Python Data Science",
    "Data Analytics", "AI", "RPA", "Python FullStack Developer",
    "Software Testing Intern", "Other",
]
PLACEMENT_TYPES = ["Internship", "Full-Time Job", "Trainee Position", "Other"]
MONTHS = [(i, m) for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], start=1)]


def photo_path(instance, filename):
    # Random name so unpublished photos can't be found by guessing the URL.
    return f"photos/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


def marketing_photo_path(instance, filename):
    return f"marketing_photos/{uuid.uuid4().hex}{Path(filename).suffix.lower()}"


class PlacementQuerySet(models.QuerySet):
    def public(self):
        # The single privacy gate: everything the public sees goes through here.
        return self.filter(status=Placement.Status.APPROVED, is_published=True, consent=True)


class Placement(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending Verification"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    # Section 1: student information
    full_name = models.CharField(max_length=120)
    contact_number = models.CharField(max_length=20)
    email = models.EmailField(blank=True, default="")
    course = models.CharField(max_length=40, choices=[(c, c) for c in COURSES])
    batch_name = models.CharField("Batch Name", max_length=120, blank=True, default="")
    trainer_name = models.CharField("Trainer Name", max_length=120, blank=True, default="")
    qualification = models.CharField("Educational qualification", max_length=120)
    college = models.CharField("College / University", max_length=200)

    # Section 2: placement information
    placement_type = models.CharField(max_length=30, choices=[(t, t) for t in PLACEMENT_TYPES])
    company = models.CharField("Company / Organisation", max_length=150)
    designation = models.CharField("Designation / Job role", max_length=120)
    placement_month = models.PositiveSmallIntegerField(choices=MONTHS)
    placement_year = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(2000), MaxValueValidator(2100)])
    job_location = models.CharField(max_length=120)
    joining_date = models.DateField(null=True, blank=True)

    # Section 3 & 4: photo, consent, declaration
    photo = models.ImageField(upload_to=photo_path)
    consent = models.BooleanField(default=True, help_text="Student agreed to public display.")
    declaration = models.BooleanField()

    testimonial = models.TextField(blank=True, help_text="Optional quote shown on Success Stories.")
    linkedin = models.URLField("LinkedIn link", blank=True)
    instagram = models.URLField("Instagram link", blank=True)

    # Internal tracking: never in the public API. Students can fill in package; the rest is staff only.
    # "Verified by Placements" is the status field below (Approved = verified).
    photo_link = models.URLField(blank=True, help_text="e.g. Drive link to the original photo. Defaults to the uploaded photo.")
    marketing_verified = models.BooleanField("Post verified by marketing team", default=False)
    # No longer shown anywhere; the column stays so old values are not lost.
    photo_eta = models.CharField("Photo to be ETA", max_length=60, blank=True)
    placed_by_tmz = models.CharField("Placement by TMZ", max_length=150, blank=True, default="")
    package = models.CharField(max_length=200, blank=True, help_text="Package amount or N/A if not applicable.")
    journey_poster = models.TextField("Journey poster", blank=True, help_text="Journey poster text or link.")
    # No longer shown: a design counts as completed once it is uploaded (marketing_photo).
    design_completed = models.BooleanField("Completed design", default=False)
    marketing_photo = models.ImageField("Photo by marketing", upload_to=marketing_photo_path, blank=True, null=True)
    community_shared = models.BooleanField("Community shared", default=False)
    created_by = models.CharField(max_length=150, default="Student form")

    # Admin workflow
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PlacementQuerySet.as_manager()

    class Meta:
        ordering = ["-placement_year", "-placement_month", "full_name"]

    def __str__(self):
        return f"{self.full_name} - {self.company}"


def placement_stats(qs):
    """Totals for the home page and the admin report. Pass Placement.objects.public() for public numbers."""
    by_course = qs.values("course").annotate(count=models.Count("id")).order_by("-count", "course")
    return {
        "total_students": qs.count(),
        "total_companies": qs.order_by().values("company").distinct().count(),
        "by_course": list(by_course),
        "years": sorted(qs.order_by().values_list("placement_year", flat=True).distinct(), reverse=True),
    }


@receiver(post_delete, sender=Placement)
def delete_photo_file(sender, instance, **kwargs):
    # Signal (not delete()) so admin bulk delete also removes the file.
    if instance.photo:
        instance.photo.delete(save=False)
    if instance.marketing_photo:
        instance.marketing_photo.delete(save=False)


class StaffAccount(models.Model):
    class VerificationStatus(models.TextChoices):
        PENDING = "pending", "Pending Verification"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_account")
    full_name = models.CharField(max_length=120)
    status = models.CharField(max_length=10, choices=VerificationStatus.choices, default=VerificationStatus.PENDING)
    reviewed_by = models.CharField(max_length=150, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.full_name} ({self.user.username}) - {self.get_status_display()}"
