"""Photos in a private S3-compatible bucket (Cloudflare R2, AWS S3, ...)."""
from botocore.config import Config
from django.conf import settings
from django.utils.encoding import filepath_to_uri
from storages.backends.s3 import S3Storage


class PrivateS3Storage(S3Storage):
    # Non-AWS services may reject the checksums newer boto3 versions add by default.
    client_config = Config(signature_version="s3v4", request_checksum_calculation="when_required",
                           response_checksum_validation="when_required")

    def url(self, name, *args, **kwargs):
        # Keep /media/ addresses, so the media view still decides who may see each photo.
        return settings.MEDIA_URL + filepath_to_uri(name)

    def signed_url(self, name):
        return super().url(name)
