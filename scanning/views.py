import mimetypes
import re
import shutil
import uuid

from django.conf import settings
from django.core import signing
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_POST

from .forms import MailAccountForm, ScanRuleForm
from .models import MailAccount, ScanJob, ScanRule
from .services import jobs, mailer, printers, sane, scankey
from .services.imaging import RenderError, build_documents

PREVIEW_NAME = re.compile(r"^preview-[a-f0-9]{8,16}\.png$")
TEST_SCAN_RESOLUTIONS = (100, 150, 200, 300, 600)
QUICK_SCAN_RESOLUTIONS = (150, 200, 300, 600)


def _run_verification(request, account: MailAccount) -> bool:
    try:
        text = mailer.verify_account(account)
    except mailer.MailError as exc:
        MailAccount.objects.filter(pk=1).update(last_error=str(exc))
        messages.error(request, str(exc))
        return False
    MailAccount.objects.filter(pk=1).update(verified_at=timezone.now(), last_error="")
    messages.success(request, text)
    return True


@login_required
def dashboard(request):
    scan_status = sane.cached_devices()
    account = MailAccount.load()
    rules = list(ScanRule.objects.filter(enabled=True).order_by("name"))
    upcoming = []
    for rule in rules:
        next_run = rule.next_run_at()
        if next_run:
            upcoming.append({"rule": rule, "when": next_run})
    upcoming.sort(key=lambda item: item["when"])
    resolution_labels = dict(ScanRule.RESOLUTION_CHOICES)
    context = {
        "nav": "dashboard",
        "scan_status": scan_status,
        "account": account,
        "rules": rules,
        "recent_jobs": ScanJob.objects.all()[:8],
        "pending_jobs": list(ScanJob.objects.filter(status=ScanJob.STATUS_REVIEW).order_by("-created_at")),
        "active_job": jobs.active_job(),
        "upcoming": upcoming[:6],
        "job_total": ScanJob.objects.count(),
        "quick_resolutions": [(300, resolution_labels[300])],
        "quick_modes": [("Gray", "Graustufen")],
        "quick_sources": [("Flatbed", "Flachbett")],
    }
    return render(request, "scanning/dashboard.html", context)


def _approval_rules():
    rules = []
    for rule in ScanRule.objects.filter(enabled=True).order_by("name"):
        addresses = rule.recipient_list()
        if addresses:
            rule.token = signing.dumps([rule.pk, addresses], salt="approval-rule")
            rules.append(rule)
    return rules


@require_POST
@login_required
def process_drafts(request):
    raw = request.POST.getlist("draft")
    try:
        if not all(re.fullmatch(r"[1-9][0-9]{0,17}", value) for value in raw):
            raise RuntimeError("Ungültige Auswahl.")
        ids = list(dict.fromkeys(map(int, raw)))
        if request.POST.get("action") == "edit":
            jobs.process_drafts(ids, recipients=request.POST.get("recipients", ""))
            messages.success(request, f"Empfänger für {len(ids)} Entwurf/Entwürfe gespeichert. Kein Versand.")
        elif request.POST.get("action") == "approve":
            jobs.process_drafts(ids, rule_token=request.POST.get("rule", ""))
            messages.success(request, f"Freigabe erteilt. {len(ids)} E-Mail(s) für den Versand vorgemerkt.")
        else:
            raise RuntimeError("Bitte eine Aktion auswählen.")
    except RuntimeError as exc:
        messages.error(request, str(exc))
    return redirect("jobs")


@login_required
def jobs_page(request):
    return render(
        request,
        "scanning/jobs.html",
        {"nav": "jobs", "approval_rules": _approval_rules(), "job_list": ScanJob.objects.all()[:150], "active_job": jobs.active_job()},
    )


@login_required
def job_detail(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    files = []
    if job.directory and job.files:
        root = settings.SCANS_DIR.resolve()
        for entry in job.file_entries():
            path = (settings.SCANS_DIR / job.directory / entry["name"]).resolve()
            files.append({**entry, "exists": path.is_relative_to(root) and path.is_file()})
    is_review = job.status == ScanJob.STATUS_REVIEW
    first_file = files[0] if files else None
    pdf_preview = bool(
        is_review and first_file and first_file["exists"] and first_file["name"].lower().endswith(".pdf")
    )
    context = {
        "nav": "jobs",
        "job": job,
        "files": files,
        "is_review": is_review,
        "approval_rules": _approval_rules() if is_review else [],
        "pdf_preview": pdf_preview,
        "account": MailAccount.load() if is_review else None,
        "active_job": jobs.active_job() if is_review else None,
        "other_drafts": (
            list(ScanJob.objects.filter(status=ScanJob.STATUS_REVIEW).exclude(pk=job.pk).order_by("-created_at"))
            if is_review
            else []
        ),
    }
    return render(request, "scanning/job_detail.html", context)


@login_required
def job_status(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    finished = timezone.localtime(job.finished_at).strftime("%d.%m.%Y %H:%M:%S") if job.finished_at else ""
    return JsonResponse(
        {
            "status": job.status,
            "status_label": job.get_status_display(),
            "detail": job.status_detail,
            "error": job.error,
            "active": job.is_active,
            "log": job.log,
            "pages": job.pages,
            "size_bytes": job.size_bytes,
            "files": job.file_entries(),
            "finished_at": finished,
        }
    )


@login_required
@xframe_options_sameorigin
def job_file(request, pk, index):
    job = get_object_or_404(ScanJob, pk=pk)
    entries = job.file_entries()
    if index < 0 or index >= len(entries):
        raise Http404("Datei nicht gefunden.")
    scans_root = settings.SCANS_DIR.resolve()
    path = (settings.SCANS_DIR / job.directory / entries[index]["name"]).resolve()
    if not path.is_relative_to(scans_root) or not path.is_file():
        raise Http404("Datei nicht gefunden.")
    content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    inline = request.GET.get("inline") == "1" and content_type in ("application/pdf", "image/png", "image/jpeg")
    return FileResponse(open(path, "rb"), as_attachment=not inline, filename=path.name, content_type=content_type)


@require_POST
@login_required
def job_resend(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    try:
        jobs.start_resend(job)
    except RuntimeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Erneuter Versand wurde gestartet.")
    return redirect("job_detail", pk=job.pk)


@require_POST
@login_required
def job_approve(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    recipients_text = request.POST.get("recipients") if job.is_quick else None
    try:
        jobs.approve_job(job, recipients_text=recipients_text)
    except RuntimeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Freigabe erteilt – das Dokument wird per Gmail versendet.")
    return redirect("job_detail", pk=job.pk)


@require_POST
@login_required
def job_discard(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    label = f"Entwurf „{job.rule_name}“ (#{job.pk})"
    try:
        jobs.discard_job(job)
    except RuntimeError as exc:
        messages.error(request, str(exc))
        return redirect("job_detail", pk=job.pk)
    messages.success(request, f"{label} verworfen – PDF und gespeicherte Daten wurden gelöscht.")
    return redirect("jobs")


@require_POST
@login_required
def job_append_scan(request, pk):
    job = get_object_or_404(ScanJob, pk=pk)
    try:
        jobs.start_append_scan(job)
    except RuntimeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, "Weiterer Scan gestartet – die Seite aktualisiert sich automatisch.")
    return redirect("job_detail", pk=job.pk)


@require_POST
@login_required
def job_merge(request, pk):
    target = get_object_or_404(ScanJob, pk=pk)
    try:
        source_pk = int(request.POST.get("source", ""))
    except (TypeError, ValueError):
        messages.error(request, "Bitte einen Entwurf zum Zusammenführen auswählen.")
        return redirect("job_detail", pk=target.pk)
    source = ScanJob.objects.filter(pk=source_pk).first()
    if source is None:
        messages.error(request, "Der gewählte Entwurf wurde nicht gefunden.")
        return redirect("job_detail", pk=target.pk)
    try:
        jobs.merge_drafts(target, source)
    except RuntimeError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Entwurf #{source_pk} wurde übernommen – PDF zusammengeführt, Quelldaten gelöscht.",
        )
    return redirect("job_detail", pk=target.pk)


@require_POST
@login_required
def quick_scan(request):
    resolution, mode, source = 300, "Gray", "Flatbed"
    scan_spec = {"resolution": resolution, "color_mode": mode, "page_size": "a4", "source": source}
    try:
        job = jobs.start_quick_scan(scan_spec)
    except RuntimeError as exc:
        messages.error(request, str(exc))
        return redirect("dashboard")
    mode_label = dict(ScanRule.COLOR_MODE_CHOICES).get(mode, mode)
    source_label = dict(ScanRule.SOURCE_CHOICES).get(source, source)
    messages.success(
        request,
        f"Schnellscan gestartet ({resolution} dpi, {mode_label}, {source_label}) – "
        "der Entwurf erscheint nach dem Scan unter „Wartet auf Freigabe“.",
    )
    return redirect("job_detail", pk=job.pk)


@login_required
def rules_list(request):
    rules = list(ScanRule.objects.all())
    for rule in rules:
        rule.next_run = rule.next_run_at()
    account = MailAccount.load()
    has_mail = bool(account and account.is_ready)
    return render(request, "scanning/rules.html", {"nav": "rules", "rules": rules, "has_mail": has_mail})


def _rule_form(request, rule: ScanRule):
    form = ScanRuleForm(request.POST if request.method == "POST" else None, instance=rule)
    if request.method == "POST" and form.is_valid():
        saved = form.save()
        messages.success(request, f"Regel „{saved.name}“ gespeichert.")
        return redirect("rules")
    return render(
        request,
        "scanning/rule_form.html",
        {"nav": "rules", "form": form, "rule": rule, "is_new": rule.pk is None},
    )


@login_required
def rule_create(request):
    return _rule_form(request, ScanRule(schedule="none"))


@login_required
def rule_edit(request, pk):
    return _rule_form(request, get_object_or_404(ScanRule, pk=pk))


@require_POST
@login_required
def rule_delete(request, pk):
    rule = get_object_or_404(ScanRule, pk=pk)
    name = rule.name
    rule.delete()
    messages.success(request, f"Regel „{name}“ gelöscht. Bisherige Vorgänge bleiben im Verlauf.")
    return redirect("rules")


@require_POST
@login_required
def rule_scan(request, pk):
    rule = get_object_or_404(ScanRule, pk=pk)
    if not rule.enabled:
        messages.error(request, f"Regel „{rule.name}“ ist deaktiviert. Bitte zuerst aktivieren.")
        return redirect("rules")
    try:
        job = jobs.start_scan(rule, trigger="manual")
    except RuntimeError as exc:
        messages.error(request, str(exc))
        return redirect("dashboard")
    messages.success(request, f"Scan „{rule.name}“ gestartet.")
    return redirect("job_detail", pk=job.pk)


@login_required
def mail_settings(request):
    account = MailAccount.load()
    if request.method == "POST":
        form = MailAccountForm(request.POST, instance=account or MailAccount())
        action = request.POST.get("action", "save")
        if form.is_valid():
            saved = form.save()
            if action == "test":
                _run_verification(request, saved)
            else:
                messages.success(request, "Gmail-Einstellungen gespeichert.")
            return redirect("mail_settings")
        messages.error(request, "Bitte die markierten Felder prüfen.")
    else:
        form = MailAccountForm(instance=account or MailAccount())
    return render(request, "scanning/mail.html", {"nav": "mail", "form": form, "account": MailAccount.load()})


@require_POST
@login_required
def mail_test_send(request):
    account = MailAccount.load()
    if not account or not account.is_ready:
        messages.error(request, "Zuerst das Gmail-Konto speichern und die Anmeldung prüfen.")
        return redirect("mail_settings")
    try:
        mailer.send_message(
            account,
            [account.address],
            "Scanbox Testmail",
            "Wenn du diese Nachricht liest, funktioniert der Versand über dein Gmail-Konto.",
            [],
        )
    except mailer.MailError as exc:
        messages.error(request, f"Testmail fehlgeschlagen: {exc}")
    else:
        messages.success(request, f"Testmail an {account.address} gesendet.")
    return redirect("mail_settings")


def _cleanup_previews(keep: str = "") -> None:
    for path in settings.PREVIEW_DIR.glob("preview-*.png"):
        if path.name != keep:
            path.unlink(missing_ok=True)
    for path in settings.PREVIEW_DIR.glob("tmp-*"):
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)


@login_required
def scanner_page(request):
    preview_name = request.session.get("preview_file", "")
    if not PREVIEW_NAME.match(preview_name or "") or not (settings.PREVIEW_DIR / preview_name).is_file():
        preview_name = ""
    context = {
        "nav": "scanner",
        "scan_status": sane.cached_devices(),
        "diagnostics": sane.diagnostics(),
        "printer_status": printers.list_printers(),
        "scan_key": scankey.read_status(),
        "scan_key_spec": scankey.spec_line(),
        "scan_key_usb": scankey.usb_id_label(),
        "preview_name": preview_name,
        "resolution_choices": [300],
        "mode_choices": [("Gray", "Graustufen")],
    }
    return render(request, "scanning/scanner.html", context)


@require_POST
@login_required
def scanner_test_scan(request):
    resolution, mode = 300, "Gray"
    try:
        device, _ = sane.resolve_device(request.POST.get("device", ""))
    except sane.SaneError as exc:
        messages.error(request, str(exc))
        return redirect("scanner")

    work_dir = settings.PREVIEW_DIR / f"tmp-{uuid.uuid4().hex[:10]}"
    try:
        result = sane.scan(
            sane.ScanRequest(device=device, resolution=resolution, mode=mode, page_size="a4", source="Flatbed"),
            work_dir,
            timeout=120,
        )
        documents = build_documents(result.pages, work_dir, "png", mode, f"preview-{uuid.uuid4().hex[:10]}")
        target_name = documents[0].name
        target = settings.PREVIEW_DIR / target_name
        shutil.move(str(documents[0]), str(target))
    except (sane.SaneError, RenderError) as exc:
        messages.error(request, f"Testscan fehlgeschlagen: {exc}")
    else:
        _cleanup_previews(keep=target_name)
        request.session["preview_file"] = target_name
        messages.success(request, f"Testscan erfolgreich: {resolution} dpi, {mode}, Gerät {device}.")
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)
    sane.invalidate_devices()
    return redirect("scanner")


@login_required
def scanner_preview(request):
    name = request.session.get("preview_file", "")
    if not PREVIEW_NAME.match(name or ""):
        raise Http404("Keine Vorschau vorhanden.")
    path = settings.PREVIEW_DIR / name
    if not path.is_file():
        raise Http404("Keine Vorschau vorhanden.")
    return FileResponse(open(path, "rb"), content_type="image/png")


def healthz(request):
    return JsonResponse({"status": "ok"})
