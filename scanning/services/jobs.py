"""Führt Scan-Aufträge aus: scannen, Dokument bauen, mailen, optional drucken.

Die App läuft mit einem Gunicorn-Worker (threads=8). Aufträge laufen in
Daemon-Threads, damit die Oberfläche sofort antworten kann; der Status
wird über die Datenbank an die Seite „Vorgang“ gemeldet.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import shutil
import threading
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils import timezone

from ..models import RECIPIENT_SPLIT, MailAccount, ScanJob, ScanRule
from . import mailer, printers, sane
from .imaging import RenderError, base_name_for, build_documents, merge_pdfs

logger = logging.getLogger(__name__)

_SCAN_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
STALE_AFTER = timedelta(minutes=15)
LOG_LIMIT = 8000
QUICK_SCAN_NAME = "Schnellscan"
QUICK_SCAN_SUBJECT = "Scan: Schnellscan – {date}"
QUICK_SCAN_BODY = (
    "Hallo,\n\n"
    "anbei der Scan vom {date} um {time} Uhr ({pages} Seite(n)).\n\n"
    "Viele Grüße\nScanbox"
)


def active_job() -> ScanJob | None:
    return ScanJob.objects.filter(status__in=ScanJob.ACTIVE_STATUSES).order_by("-created_at").first()


@contextlib.contextmanager
def _start_guard():
    """Sperrt Start-Entscheidungen prozessübergreifend (Web, Scheduler, Scan-Taste).

    Die Thread-Sperre schützt innerhalb eines Prozesses; die Dateisperre im
    gemeinsamen Datenvolume verhindert, dass zwei Container gleichzeitig
    „kein Auftrag aktiv“ sehen und beide einen Scan starten.
    """
    with _START_LOCK:
        lock_path = settings.DATA_DIR / ".scan-start.lock"
        handle = open(lock_path, "a+b")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()


def _scan_spec(rule) -> dict:
    return {
        "resolution": 300, "color_mode": "Gray", "page_size": "a4", "source": "Flatbed",
    }


def _render_quick(template: str, when=None, pages: int = 0) -> str:
    local = timezone.localtime(when or timezone.now())
    text = template or ""
    for token, value in {
        "{date}": local.strftime("%d.%m.%Y"),
        "{time}": local.strftime("%H:%M"),
        "{pages}": str(pages or "–"),
    }.items():
        text = text.replace(token, value)
    return text


def _apply_recipients(job: ScanJob, raw: str) -> None:
    addresses: list[str] = []
    for part in RECIPIENT_SPLIT.split(raw or ""):
        address = part.strip()
        if address and address not in addresses:
            addresses.append(address)
    if not addresses:
        raise RuntimeError("Bitte mindestens eine Empfängeradresse angeben.")
    for address in addresses:
        try:
            validate_email(address)
        except ValidationError as exc:
            raise RuntimeError(f"Ungültige E-Mail-Adresse: {address}") from exc
    job.recipients = "\n".join(addresses)
    job.save(update_fields=["recipients"])


def _refresh_quick_message(job: ScanJob) -> None:
    when = job.created_at or timezone.now()
    job.subject = _render_quick(QUICK_SCAN_SUBJECT, when, job.pages)
    job.body = _render_quick(QUICK_SCAN_BODY, when, job.pages)
    job.save(update_fields=["subject", "body"])


def _job_dir(job: ScanJob) -> Path:
    if not job.directory:
        raise RuntimeError("Der Speicherordner des Vorgangs fehlt.")
    root = settings.SCANS_DIR.resolve()
    path = (settings.SCANS_DIR / job.directory).resolve()
    if path == root or not path.is_relative_to(root) or not path.is_dir():
        raise RuntimeError("Der Speicherordner des Vorgangs fehlt.")
    return path


def _stored_documents(job: ScanJob) -> list[Path]:
    base = _job_dir(job)
    entries = job.file_entries()
    documents: list[Path] = []
    missing: list[str] = []
    for entry in entries:
        path = (base / entry["name"]).resolve()
        if not path.is_relative_to(base) or not path.is_file():
            missing.append(entry["name"] or "(ohne Namen)")
        else:
            documents.append(path)
    if not documents:
        raise RuntimeError("Für diesen Vorgang sind keine Dateien gespeichert.")
    if missing:
        raise RuntimeError(f"Gespeicherte Dateien fehlen: {', '.join(missing)}")
    return documents


def _purge_source_data(job_dir: Path, keep_names: set[str]) -> int:
    """Entfernt Rohscans und Zwischendateien; nur die finalen Dokumente bleiben."""
    if not job_dir.is_dir():
        return 0
    removed = 0
    for entry in list(job_dir.iterdir()):
        if entry.name in keep_names:
            continue
        if entry.is_dir():
            shutil.rmtree(entry, ignore_errors=True)
        else:
            entry.unlink(missing_ok=True)
        removed += 1
    return removed


def start_scan(rule, trigger: str = "manual") -> ScanJob:
    with _start_guard():
        if active_job():
            raise RuntimeError("Es läuft bereits ein Scan. Bitte warten, bis er abgeschlossen ist.")
        if not rule.is_semi:
            account = MailAccount.load()
            if not account or not account.is_ready:
                raise RuntimeError("Zuerst das Gmail-Konto einrichten (Seite „Gmail“).")
        recipients = rule.recipient_list()
        if not recipients:
            raise RuntimeError("Die Regel hat keine Empfängeradresse.")
        when = timezone.now()
        job = ScanJob.objects.create(
            rule=rule,
            rule_name=rule.name,
            trigger=trigger,
            mode=rule.mode,
            recipients="\n".join(recipients),
            subject=rule.render_subject(when),
            body=rule.render_body(when),
            scan_spec=_scan_spec(rule),
        )
        _spawn(_run_scan, job.pk)
        return job


def start_quick_scan(scan_spec: dict, trigger: str = "manual") -> ScanJob:
    with _start_guard():
        if active_job():
            raise RuntimeError("Es läuft bereits ein Scan. Bitte warten, bis er abgeschlossen ist.")
        if trigger not in dict(ScanJob.TRIGGER_CHOICES):
            trigger = "manual"
        when = timezone.now()
        job = ScanJob.objects.create(
            rule=None,
            rule_name=QUICK_SCAN_NAME,
            trigger=trigger,
            mode=ScanRule.MODE_SEMI,
            recipients="",
            subject=_render_quick(QUICK_SCAN_SUBJECT, when),
            body=_render_quick(QUICK_SCAN_BODY, when),
            scan_spec=scan_spec,
        )
        _spawn(_run_scan, job.pk)
        return job


def start_resend(job: ScanJob) -> None:
    with _start_guard():
        if job.status == ScanJob.STATUS_REVIEW:
            raise RuntimeError("Der Entwurf wartet noch auf Freigabe. Bitte über „Freigeben & senden“ versenden.")
        if job.is_active:
            raise RuntimeError("Dieser Vorgang ist noch aktiv.")
        if not job.files:
            raise RuntimeError("Für diesen Vorgang sind keine Dateien gespeichert.")
        account = MailAccount.load()
        if not account or not account.is_ready:
            raise RuntimeError("Zuerst das Gmail-Konto einrichten (Seite „Gmail“).")
        if active_job():
            raise RuntimeError("Es läuft bereits ein Scan. Bitte warten, bis er abgeschlossen ist.")
        _spawn(_run_resend, job.pk)


def start_append_scan(job: ScanJob) -> None:
    with _start_guard():
        job = ScanJob.objects.get(pk=job.pk)
        if job.status != ScanJob.STATUS_REVIEW:
            raise RuntimeError("Weitere Seiten lassen sich nur zu einem Entwurf hinzufügen, der auf Freigabe wartet.")
        if active_job():
            raise RuntimeError("Es läuft bereits ein Scan. Bitte warten, bis er abgeschlossen ist.")
        documents = _stored_documents(job)
        if len(documents) != 1 or documents[0].suffix.lower() != ".pdf":
            raise RuntimeError("Weitere Seiten lassen sich nur an einen PDF-Entwurf anhängen.")
        if not job.scan_spec:
            raise RuntimeError("Für diesen Entwurf sind keine Scan-Einstellungen gespeichert.")
        job.status = ScanJob.STATUS_RUNNING
        job.status_detail = "Weiterer Scan wird vorbereitet …"
        job.error = ""
        job.finished_at = None
        job.save(update_fields=["status", "status_detail", "error", "finished_at"])
        _spawn(_run_append_scan, job.pk)


def approve_job(job: ScanJob, recipients_text: str | None = None) -> None:
    with _start_guard():
        job = ScanJob.objects.get(pk=job.pk)
        if job.status != ScanJob.STATUS_REVIEW:
            raise RuntimeError("Dieser Vorgang wartet nicht auf Freigabe.")
        if recipients_text is not None:
            _apply_recipients(job, recipients_text)
        if job.is_quick:
            _refresh_quick_message(job)
        _stored_documents(job)
        if not job.recipient_list():
            raise RuntimeError("Für diesen Entwurf ist keine Empfängeradresse gespeichert.")
        account = MailAccount.load()
        if not account or not account.is_ready:
            raise RuntimeError("Zuerst das Gmail-Konto einrichten (Seite „Gmail“).")
        if active_job():
            raise RuntimeError("Es läuft bereits ein Scan. Bitte warten, bis er abgeschlossen ist.")
        job.status = ScanJob.STATUS_SENDING
        job.status_detail = "Freigabe erteilt – wird an Gmail übergeben …"
        job.approved_at = timezone.now()
        job.error = ""
        job.finished_at = None
        job.save(update_fields=["status", "status_detail", "approved_at", "error", "finished_at"])
        _spawn(_run_approved, job.pk)


def discard_job(job: ScanJob) -> None:
    with _start_guard():
        job = ScanJob.objects.get(pk=job.pk)
        if job.status != ScanJob.STATUS_REVIEW:
            raise RuntimeError("Nur Entwürfe, die auf Freigabe warten, lassen sich verwerfen.")
        if active_job():
            raise RuntimeError("Es läuft gerade ein Scan. Bitte warten.")
        try:
            directory = _job_dir(job)
        except RuntimeError:
            directory = None
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
        job.delete()


def merge_drafts(target: ScanJob, source: ScanJob) -> ScanJob:
    if target.pk == source.pk:
        raise RuntimeError("Ein Entwurf kann nicht mit sich selbst zusammengeführt werden.")
    with _start_guard():
        target = ScanJob.objects.get(pk=target.pk)
        source = ScanJob.objects.get(pk=source.pk)
        if target.status != ScanJob.STATUS_REVIEW or source.status != ScanJob.STATUS_REVIEW:
            raise RuntimeError("Zusammenführen geht nur mit Entwürfen, die auf Freigabe warten.")
        if active_job():
            raise RuntimeError("Es läuft gerade ein Scan. Bitte warten.")
        target_docs = _stored_documents(target)
        source_docs = _stored_documents(source)
        if len(target_docs) != 1 or target_docs[0].suffix.lower() != ".pdf":
            raise RuntimeError("Der Ziel-Entwurf ist kein PDF.")
        if len(source_docs) != 1 or source_docs[0].suffix.lower() != ".pdf":
            raise RuntimeError("Der gewählte Entwurf ist kein PDF.")
        try:
            pages_total = merge_pdfs([target_docs[0], source_docs[0]], target_docs[0])
        except RenderError as exc:
            raise RuntimeError(str(exc)) from exc

        source_label = f"#{source.pk} „{source.rule_name}“"
        try:
            source_dir = _job_dir(source)
        except RuntimeError:
            source_dir = None
        if source_dir is not None:
            shutil.rmtree(source_dir, ignore_errors=True)
        source.delete()

        now = timezone.now()
        size = target_docs[0].stat().st_size
        target.files = [{"name": target_docs[0].name, "size": size}]
        target.size_bytes = size
        target.pages = pages_total
        target.error = ""
        target.status_detail = "E-Mail wird erst nach Freigabe gesendet."
        target.sources_deleted_at = now
        target.finished_at = target.finished_at or now
        target.save(update_fields=["files", "size_bytes", "pages", "error", "status_detail", "sources_deleted_at", "finished_at"])
        _append_log(target.pk, f"Entwurf {source_label} übernommen – PDF jetzt {pages_total} Seite(n). Quelldaten gelöscht.")
        return target


def _spawn(target, job_id: int) -> None:
    thread = threading.Thread(target=target, args=(job_id,), daemon=True, name=f"scanbox-job-{job_id}")
    thread.start()


def _append_log(job_id: int, message: str) -> None:
    stamp = timezone.localtime().strftime("%H:%M:%S")
    job = ScanJob.objects.filter(pk=job_id).first()
    if not job:
        return
    job.log = (job.log + f"[{stamp}] {message}\n")[-LOG_LIMIT:]
    job.save(update_fields=["log"])


def _fail(job_id: int, message: str) -> None:
    ScanJob.objects.filter(pk=job_id).update(
        status=ScanJob.STATUS_FAILED,
        status_detail="Fehlgeschlagen",
        error=message[:2000],
        finished_at=timezone.now(),
    )


def _run_scan(job_id: int) -> None:
    if not _SCAN_LOCK.acquire(blocking=False):
        _fail(job_id, "Ein anderer Auftrag läuft noch. Bitte erneut starten.")
        return
    try:
        job = ScanJob.objects.select_related("rule").get(pk=job_id)
        rule = job.rule
        if rule is None and (not job.is_semi or not job.scan_spec):
            raise RuntimeError("Die zugehörige Regel wurde gelöscht.")

        job.status = ScanJob.STATUS_RUNNING
        job.started_at = timezone.now()
        job.status_detail = "Scanner wird gesucht …"
        job.save(update_fields=["status", "started_at", "status_detail"])
        _append_log(job_id, "Auftrag gestartet.")

        preferred_device = ((rule.device if rule else "") or "").strip() or settings.DEFAULT_SANE_DEVICE
        device, device_notice = sane.resolve_device(preferred_device)
        if device_notice:
            _append_log(job_id, device_notice)
        job.device = device
        job.status_detail = "Scanner startet …"
        job.save(update_fields=["device", "status_detail"])
        _append_log(job_id, f"Gerät: {device}")

        directory = f"{timezone.localtime():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"
        job.directory = directory
        job.save(update_fields=["directory"])
        job_dir = settings.SCANS_DIR / directory
        job_dir.mkdir(parents=True, exist_ok=True)

        resolution, color_mode, page_size, source = 300, "Gray", "a4", "Flatbed"
        request = sane.ScanRequest(
            device=device,
            resolution=resolution,
            mode=color_mode,
            page_size=page_size,
            source=source,
        )
        started = time.monotonic()
        result = sane.scan(
            request, job_dir, timeout=settings.SCAN_TIMEOUT_SECONDS,
            on_progress=lambda message: _append_log(job_id, message),
        )
        _append_log(job_id, f"{len(result.pages)} Seite(n) gescannt in {time.monotonic() - started:.0f} s.")

        semi = rule.is_semi if rule else True
        recipients = rule.recipient_list() if rule else job.recipient_list()
        if not semi and not recipients:
            raise mailer.MailError("Die Regel hat keine Empfängeradresse mehr.")
        when = timezone.now()
        job.pages = len(result.pages)
        if rule:
            job.subject = rule.render_subject(when, pages=job.pages)
            job.body = rule.render_body(when, pages=job.pages)
        else:
            job.subject = _render_quick(QUICK_SCAN_SUBJECT, when, job.pages)
            job.body = _render_quick(QUICK_SCAN_BODY, when, job.pages)
        job.status_detail = "Dokument wird erstellt …"
        job.save(update_fields=["pages", "subject", "body", "status_detail"])

        fmt = "pdf" if semi else rule.format
        documents = build_documents(
            result.pages, job_dir, fmt, color_mode, base_name_for(job.rule_name, timezone.localtime())
        )
        for page in result.pages:
            page.unlink(missing_ok=True)
        removed = _purge_source_data(job_dir, {doc.name for doc in documents})

        job.files = [{"name": doc.name, "size": doc.stat().st_size} for doc in documents]
        job.size_bytes = sum(item["size"] for item in job.files)
        job.sources_deleted_at = timezone.now()

        if semi:
            job.status = ScanJob.STATUS_REVIEW
            job.status_detail = "E-Mail wird erst nach Freigabe gesendet."
            job.error = ""
            job.finished_at = timezone.now()
            job.save(
                update_fields=["files", "size_bytes", "status", "status_detail", "error", "finished_at", "sources_deleted_at"]
            )
            _append_log(
                job_id,
                f"PDF zusammengeführt: {documents[0].name} · {job.pages} Seite(n) · {job.size_bytes / 1048576:.2f} MB",
            )
            _append_log(job_id, f"Quelldaten gelöscht ({removed} Datei(en)).")
            _append_log(job_id, "Entwurf wartet auf Freigabe – es wurde keine E-Mail gesendet.")
            return

        job.status = ScanJob.STATUS_SENDING
        job.status_detail = "Wird an Gmail übergeben …"
        job.save(update_fields=["files", "size_bytes", "status", "status_detail", "sources_deleted_at"])
        _append_log(
            job_id,
            f"Dokument: {', '.join(doc.name for doc in documents)} ({job.size_bytes / 1048576:.2f} MB)",
        )

        mailer.send_message(MailAccount.load(), recipients, job.subject, job.body, documents)
        _append_log(job_id, f"E-Mail an {', '.join(recipients)} gesendet.")

        if rule and rule.print_to:
            try:
                printers.print_file(documents[0], rule.print_to)
                _append_log(job_id, f"An Drucker „{rule.print_to}“ geschickt.")
            except printers.PrintError as exc:
                _append_log(job_id, f"Druck fehlgeschlagen: {exc}")

        job.status = ScanJob.STATUS_SENT
        job.status_detail = "Gesendet"
        job.error = ""
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "status_detail", "error", "finished_at"])
    except (sane.SaneError, mailer.MailError, RenderError, RuntimeError) as exc:
        _append_log(job_id, f"Fehler: {exc}")
        _fail(job_id, str(exc))
    except Exception as exc:  # noqa: BLE001 - Hintergrund-Thread darf nicht still sterben
        logger.exception("Scan-Auftrag %s unerwartet fehlgeschlagen", job_id)
        _append_log(job_id, f"Unerwarteter Fehler: {exc}")
        _fail(job_id, f"Unerwarteter Fehler: {exc}")
    finally:
        _SCAN_LOCK.release()


def _restore_review(job_id: int, message: str) -> None:
    updated = ScanJob.objects.filter(
        pk=job_id, status=ScanJob.STATUS_RUNNING, mode=ScanRule.MODE_SEMI
    ).update(
        status=ScanJob.STATUS_REVIEW,
        status_detail="Weiterer Scan fehlgeschlagen – Entwurf unverändert.",
        error=message[:2000],
        finished_at=timezone.now(),
    )
    if not updated:
        _fail(job_id, message)


def _run_append_scan(job_id: int) -> None:
    if not _SCAN_LOCK.acquire(blocking=False):
        _restore_review(job_id, "Ein anderer Auftrag läuft noch. Bitte erneut versuchen.")
        return
    work_dir: Path | None = None
    try:
        job = ScanJob.objects.get(pk=job_id)
        if job.status != ScanJob.STATUS_RUNNING or not job.is_semi:
            raise RuntimeError("Der Entwurf ist nicht mehr im richtigen Zustand.")
        base = _job_dir(job)
        documents = _stored_documents(job)
        if len(documents) != 1 or documents[0].suffix.lower() != ".pdf":
            raise RuntimeError("Weitere Seiten lassen sich nur an ein PDF anhängen.")
        draft_pdf = documents[0]

        preferred_device = (job.device or "").strip() or settings.DEFAULT_SANE_DEVICE
        device, device_notice = sane.resolve_device(preferred_device)
        resolution, color_mode, page_size, source = 300, "Gray", "a4", "Flatbed"
        job.device = device
        job.status_detail = "Scanner startet …"
        job.save(update_fields=["device", "status_detail"])
        _append_log(job_id, f"Weiterer Scan angefordert: {device} · {resolution} dpi · {color_mode} · {page_size} · {source}.")
        if device_notice:
            _append_log(job_id, device_notice)

        work_dir = base / f"sources-{uuid.uuid4().hex[:8]}"
        request = sane.ScanRequest(
            device=device, resolution=resolution, mode=color_mode, page_size=page_size, source=source
        )
        result = sane.scan(
            request, work_dir, timeout=settings.SCAN_TIMEOUT_SECONDS,
            on_progress=lambda message: _append_log(job_id, message),
        )
        _append_log(job_id, f"{len(result.pages)} weitere Seite(n) gescannt.")

        part_pdf = build_documents(
            result.pages, work_dir, "pdf", color_mode, f"teil-{uuid.uuid4().hex[:6]}"
        )[0]
        pages_total = merge_pdfs([draft_pdf, part_pdf], draft_pdf)

        source_count = sum(1 for path in work_dir.rglob("*") if path.is_file())
        shutil.rmtree(work_dir, ignore_errors=True)
        work_dir = None
        removed = source_count + _purge_source_data(base, {draft_pdf.name})

        now = timezone.now()
        size = draft_pdf.stat().st_size
        job.files = [{"name": draft_pdf.name, "size": size}]
        job.size_bytes = size
        job.pages = pages_total
        job.status = ScanJob.STATUS_REVIEW
        job.status_detail = "E-Mail wird erst nach Freigabe gesendet."
        job.error = ""
        job.sources_deleted_at = now
        job.finished_at = now
        job.save(
            update_fields=[
                "files",
                "size_bytes",
                "pages",
                "status",
                "status_detail",
                "error",
                "sources_deleted_at",
                "finished_at",
            ]
        )
        _append_log(job_id, f"PDF aktualisiert: {pages_total} Seite(n) · {size / 1048576:.2f} MB.")
        _append_log(job_id, f"Quelldaten gelöscht ({removed} Datei(en)).")
        _append_log(job_id, "Entwurf wartet auf Freigabe – es wurde keine E-Mail gesendet.")
    except (sane.SaneError, RenderError, RuntimeError) as exc:
        _append_log(job_id, f"Fehler: {exc}")
        _restore_review(job_id, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Weiterer Scan für Auftrag %s fehlgeschlagen", job_id)
        _append_log(job_id, f"Unerwarteter Fehler: {exc}")
        _restore_review(job_id, f"Unerwarteter Fehler: {exc}")
    finally:
        if work_dir is not None and work_dir.is_dir():
            shutil.rmtree(work_dir, ignore_errors=True)
        _SCAN_LOCK.release()


def _run_approved(job_id: int) -> None:
    if not _SCAN_LOCK.acquire(blocking=False):
        _fail(job_id, "Ein anderer Auftrag läuft noch. Bitte „Erneut senden“ versuchen.")
        return
    try:
        job = ScanJob.objects.select_related("rule").get(pk=job_id)
        recipients = job.recipient_list()
        if not recipients:
            raise mailer.MailError("Für diesen Vorgang ist keine Empfängeradresse gespeichert.")
        documents = _stored_documents(job)
        _append_log(job_id, "Freigabe erteilt.")
        job.status = ScanJob.STATUS_SENDING
        job.status_detail = "Wird an Gmail übergeben …"
        job.save(update_fields=["status", "status_detail"])

        mailer.send_message(MailAccount.load(), recipients, job.subject or "Scan", job.body or "", documents)
        _append_log(job_id, f"E-Mail an {', '.join(recipients)} gesendet.")

        if job.rule and job.rule.print_to:
            try:
                printers.print_file(documents[0], job.rule.print_to)
                _append_log(job_id, f"An Drucker „{job.rule.print_to}“ geschickt.")
            except printers.PrintError as exc:
                _append_log(job_id, f"Druck fehlgeschlagen: {exc}")

        try:
            removed = _purge_source_data(_job_dir(job), {doc.name for doc in documents})
        except RuntimeError:
            removed = 0
        fields = ["status", "status_detail", "error", "finished_at"]
        if removed:
            job.sources_deleted_at = timezone.now()
            fields.append("sources_deleted_at")
            _append_log(job_id, f"Restliche Quelldaten gelöscht ({removed} Datei(en)).")

        job.status = ScanJob.STATUS_SENT
        job.status_detail = "Gesendet"
        job.error = ""
        job.finished_at = timezone.now()
        job.save(update_fields=fields)
    except (mailer.MailError, RenderError, RuntimeError) as exc:
        _append_log(job_id, f"Fehler: {exc}")
        _fail(job_id, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Versand nach Freigabe %s fehlgeschlagen", job_id)
        _append_log(job_id, f"Unerwarteter Fehler: {exc}")
        _fail(job_id, f"Unerwarteter Fehler: {exc}")
    finally:
        _SCAN_LOCK.release()


def _run_resend(job_id: int) -> None:
    if not _SCAN_LOCK.acquire(blocking=False):
        _fail(job_id, "Ein anderer Auftrag läuft noch. Bitte erneut versuchen.")
        return
    try:
        job = ScanJob.objects.get(pk=job_id)
        recipients = job.recipient_list()
        if not recipients:
            raise mailer.MailError("Für diesen Vorgang ist keine Empfängeradresse gespeichert.")
        documents = [settings.SCANS_DIR / job.directory / entry["name"] for entry in job.file_entries()]
        missing = [doc.name for doc in documents if not doc.is_file()]
        if missing:
            raise mailer.MailError(f"Gespeicherte Dateien fehlen: {', '.join(missing)}")
        job.status = ScanJob.STATUS_SENDING
        job.status_detail = "Wird erneut gesendet …"
        job.error = ""
        job.finished_at = None
        job.save(update_fields=["status", "status_detail", "error", "finished_at"])
        _append_log(job_id, "Erneuter Versand gestartet.")
        mailer.send_message(MailAccount.load(), recipients, job.subject or "Scan", job.body or "", documents)
        _append_log(job_id, f"E-Mail an {', '.join(recipients)} gesendet.")
        job.status = ScanJob.STATUS_SENT
        job.status_detail = "Gesendet"
        job.finished_at = timezone.now()
        job.save(update_fields=["status", "status_detail", "finished_at"])
    except (mailer.MailError, RuntimeError) as exc:
        _append_log(job_id, f"Fehler: {exc}")
        _fail(job_id, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.exception("Erneuter Versand %s fehlgeschlagen", job_id)
        _append_log(job_id, f"Unerwarteter Fehler: {exc}")
        _fail(job_id, f"Unerwarteter Fehler: {exc}")
    finally:
        _SCAN_LOCK.release()


def recover_stale_jobs(now=None) -> int:
    now = now or timezone.now()
    cutoff = now - STALE_AFTER
    stale = ScanJob.objects.filter(status__in=ScanJob.ACTIVE_STATUSES, created_at__lt=cutoff)
    recovered = 0
    for job in stale:
        if job.is_semi and job.status == ScanJob.STATUS_RUNNING and job.files:
            try:
                _stored_documents(job)
            except RuntimeError:
                pass
            else:
                ScanJob.objects.filter(pk=job.pk).update(
                    status=ScanJob.STATUS_REVIEW,
                    status_detail="E-Mail wird erst nach Freigabe gesendet.",
                    error="",
                    finished_at=now,
                )
                _append_log(job.pk, "Hängender Vorgang wurde in den Entwurf zurückversetzt.")
                recovered += 1
                continue
        _append_log(job.pk, "Auftrag hing fest und wurde als fehlgeschlagen markiert.")
        _fail(job.pk, "Auftrag hing fest (Prozess neu gestartet?). Bitte erneut starten.")
        recovered += 1
    return recovered


def purge_old_jobs(now=None) -> int:
    days = settings.RETENTION_DAYS
    if days <= 0:
        return 0
    cutoff = (now or timezone.now()) - timedelta(days=days)
    scans_root = settings.SCANS_DIR.resolve()
    removed = 0
    for job in ScanJob.objects.filter(created_at__lt=cutoff).exclude(status__in=ScanJob.ACTIVE_STATUSES):
        if job.directory:
            target = (settings.SCANS_DIR / job.directory).resolve()
            if target.is_relative_to(scans_root):
                shutil.rmtree(target, ignore_errors=True)
        job.delete()
        removed += 1
    return removed


def _send_selection(ids):
    for pk in ids:
        _run_approved(pk)


def process_drafts(ids, *, rule_token="", recipients=None):
    """Edit recipients without sending, or approve separate emails via a displayed rule."""
    from django.core import signing

    ids = list(dict.fromkeys(ids))
    if not ids or len(ids) > 150:
        raise RuntimeError("Bitte 1 bis 150 Entwürfe auswählen.")
    with _start_guard(), transaction.atomic():
        drafts = list(ScanJob.objects.filter(pk__in=ids, status=ScanJob.STATUS_REVIEW))
        if len(drafts) != len(ids) or active_job():
            raise RuntimeError("Auswahl nicht mehr verfügbar oder ein Auftrag läuft. Bitte erneut prüfen.")
        if recipients is not None:
            for draft in drafts:
                _apply_recipients(draft, recipients)
            return
        try:
            pk, addresses = signing.loads(rule_token, salt="approval-rule")
        except signing.BadSignature as exc:
            raise RuntimeError("Bitte eine aktive Regel auswählen.") from exc
        rule = ScanRule.objects.filter(pk=pk, enabled=True).first()
        if not rule or rule.recipient_list() != addresses:
            raise RuntimeError("Regel geändert oder deaktiviert. Bitte Empfänger erneut prüfen.")
        account = MailAccount.load()
        if not account or not account.is_ready:
            raise RuntimeError("Bitte zuerst Gmail einrichten.")
        for draft in drafts:
            _stored_documents(draft)
            _apply_recipients(draft, "\n".join(addresses))
            if draft.is_quick:
                _refresh_quick_message(draft)
            _append_log(draft.pk, f"Empfänger aus Regel „{rule.name}“ übernommen.")
        ScanJob.objects.filter(pk__in=ids).update(
            status=ScanJob.STATUS_SENDING, status_detail="Freigegeben – Versand vorgemerkt",
            approved_at=timezone.now(), finished_at=None, error="",
        )
        transaction.on_commit(lambda: _spawn(_send_selection, ids))
