from django.conf import settings
from django.core.files import File
from django.core.files.storage import default_storage
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Copy the photos in backend/media to the S3 bucket. Safe to run again: photos already there are skipped."

    def handle(self, *args, **options):
        if not hasattr(default_storage, "signed_url"):
            raise CommandError("Set the S3_* variables first.")
        uploaded = skipped = 0
        for path in settings.MEDIA_ROOT.rglob("*"):
            if not path.is_file():
                continue
            name = path.relative_to(settings.MEDIA_ROOT).as_posix()
            if default_storage.exists(name):
                skipped += 1
                continue
            with path.open("rb") as f:
                default_storage.save(name, File(f))
            uploaded += 1
            self.stdout.write(f"{uploaded} uploaded", ending="\r")
        self.stdout.write(f"Done: {uploaded} uploaded, {skipped} already there.")
