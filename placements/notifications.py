import logging

from django.conf import settings
from django.core.mail import send_mail

logger = logging.getLogger(__name__)


def notify_placement_heads(placement, dashboard_url):
    """Tell the placement heads about a new submission. A mail problem must never lose the submission."""
    if not settings.PLACEMENT_HEADS:
        return
    name = " ".join(placement.full_name.split())  # a line break is not allowed in a subject
    message = (
        "A student has submitted placement details and is waiting for verification.\n\n"
        f"Name: {name}\n"
        f"Course: {placement.course}\n"
        f"Company: {placement.company}\n"
        f"Job role: {placement.designation}\n"
        f"Placed: {placement.get_placement_month_display()} {placement.placement_year}\n\n"
        f"Review it: {dashboard_url}\n"
    )
    # shortcut: sent while the student waits (EMAIL_TIMEOUT at most), move to a task queue if the mail server is slow.
    try:
        send_mail(f"New placement submission: {name}", message, None, settings.PLACEMENT_HEADS)
    except Exception:
        logger.exception("Placement %s was saved, but the notification email failed", placement.pk)
