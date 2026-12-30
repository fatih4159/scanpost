from .models import MailAccount, ScanJob
from .services import sane


def sidebar(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {}
    scan_status = sane.cached_devices()
    account = MailAccount.load()
    active = (
        ScanJob.objects.filter(status__in=ScanJob.ACTIVE_STATUSES).order_by("-created_at").values_list("pk", flat=True).first()
    )
    pending = ScanJob.objects.filter(status=ScanJob.STATUS_REVIEW).count()
    return {
        "sidebar": {
            "scanner_ok": bool(scan_status["devices"]),
            "scanner_count": len(scan_status["devices"]),
            "mail_ready": bool(account and account.is_ready),
            "mail_verified": bool(account and account.is_verified),
            "mail_address": account.address if account else "",
            "active_job_id": active,
            "pending_reviews": pending,
        }
    }
