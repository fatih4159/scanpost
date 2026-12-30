from __future__ import annotations

import re
from datetime import time, timedelta

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import models
from django.urls import reverse
from django.utils import timezone

from . import crypto
from .fields import EncryptedTextField

RECIPIENT_SPLIT = re.compile(r"[,;\s]+")


class MailAccount(models.Model):
    """Das eine verknüpfte Gmail-Konto (immer Primärschlüssel 1)."""

    MODE_APP_PASSWORD = "app_password"
    MODE_OAUTH = "oauth2"
    MODE_CHOICES = [
        (MODE_APP_PASSWORD, "Google-App-Passwort"),
        (MODE_OAUTH, "OAuth2 (Client-ID + Refresh-Token)"),
    ]

    address = models.EmailField("Gmail-Adresse")
    display_name = models.CharField("Absendername", max_length=120, blank=True)
    mode = models.CharField("Anmeldeverfahren", max_length=20, choices=MODE_CHOICES, default=MODE_APP_PASSWORD)
    username = models.CharField(
        "Benutzername",
        max_length=254,
        blank=True,
        help_text="Leer lassen – standardmäßig wird die Gmail-Adresse verwendet.",
    )
    smtp_host = models.CharField("SMTP-Server", max_length=120, default="smtp.gmail.com")
    smtp_port = models.PositiveIntegerField("SMTP-Port", default=587)
    app_password = EncryptedTextField("App-Passwort", blank=True)
    oauth_client_id = models.CharField("OAuth2-Client-ID", max_length=254, blank=True)
    oauth_client_secret = EncryptedTextField("OAuth2-Client-Secret", blank=True)
    oauth_refresh_token = EncryptedTextField("OAuth2-Refresh-Token", blank=True)
    verified_at = models.DateTimeField("Anmeldung geprüft", null=True, blank=True)
    last_error = models.TextField("Letzter Fehler", blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Gmail-Konto"
        verbose_name_plural = "Gmail-Konto"

    def __str__(self) -> str:
        return self.address or "Gmail-Konto"

    def save(self, *args, **kwargs):
        self.pk = 1
        if not self.username:
            self.username = self.address
        super().save(*args, **kwargs)

    @classmethod
    def load(cls) -> "MailAccount | None":
        return cls.objects.filter(pk=1).first()

    @property
    def is_ready(self) -> bool:
        if not self.address:
            return False
        if self.mode == self.MODE_OAUTH:
            return bool(self.oauth_client_id and self.oauth_client_secret and self.oauth_refresh_token)
        return bool(self.app_password)

    @property
    def is_verified(self) -> bool:
        return self.is_ready and self.verified_at is not None


class ScanRule(models.Model):
    RESOLUTION_CHOICES = [
        (100, "100 dpi – Entwurf"),
        (150, "150 dpi – klein"),
        (200, "200 dpi – Standard"),
        (300, "300 dpi – Text scharf"),
        (600, "600 dpi – Maximum"),
    ]
    COLOR_MODE_CHOICES = [
        ("Gray", "Graustufen"),
        ("Lineart", "Schwarz-Weiß (Text)"),
        ("Color", "Farbe"),
    ]
    PAGE_SIZE_CHOICES = [
        ("a4", "A4 (210 × 297 mm)"),
        ("letter", "Letter (216 × 279 mm)"),
        ("a5", "A5 (148 × 210 mm)"),
        ("auto", "Automatisch (Gerät)"),
    ]
    FORMAT_CHOICES = [("pdf", "PDF"), ("jpg", "JPEG"), ("png", "PNG")]
    SOURCE_CHOICES = [("Flatbed", "Flachbett"), ("ADF", "Automatischer Einzug (ADF)")]
    SCHEDULE_CHOICES = [
        ("none", "Nur manuell"),
        ("interval", "Alle X Minuten"),
        ("daily", "Täglich zu fester Uhrzeit"),
    ]
    MODE_AUTO = "auto"
    MODE_SEMI = "semi"
    MODE_CHOICES = [
        (MODE_AUTO, "Automatisch – scannen und sofort senden"),
        (MODE_SEMI, "Halbautomatisch – Scans sammeln, prüfen, erst nach Freigabe senden"),
    ]

    name = models.CharField("Name der Regel", max_length=120)
    enabled = models.BooleanField("Aktiv", default=True)
    mode = models.CharField("Ablaufmodus", max_length=10, choices=MODE_CHOICES, default=MODE_AUTO)
    device = models.CharField(
        "Scanner-Gerät",
        max_length=200,
        blank=True,
        help_text="Leer lassen für das erste gefundene Gerät (z. B. brother:bus1;dev2).",
    )
    resolution = models.PositiveIntegerField("Auflösung (dpi)", choices=RESOLUTION_CHOICES, default=300)
    color_mode = models.CharField("Farbmodus", max_length=20, choices=COLOR_MODE_CHOICES, default="Gray")
    page_size = models.CharField("Seitengröße", max_length=20, choices=PAGE_SIZE_CHOICES, default="a4")
    source = models.CharField("Einzug", max_length=20, choices=SOURCE_CHOICES, default="Flatbed")
    format = models.CharField("Dateiformat", max_length=10, choices=FORMAT_CHOICES, default="pdf")
    recipients = models.TextField(
        "Empfänger",
        help_text="Eine oder mehrere E-Mail-Adressen, getrennt durch Komma oder Zeilenumbruch.",
    )
    subject = models.CharField(
        "Betreff",
        max_length=250,
        default="Scan: {rule} – {date}",
        help_text="Platzhalter: {rule}, {date}, {time}, {pages}",
    )
    body = models.TextField(
        "Nachrichtentext",
        default="Hallo,\n\nanbei der Scan „{rule}“ vom {date} um {time} Uhr ({pages} Seite(n)).\n\nViele Grüße\nScanbox",
        help_text="Platzhalter: {rule}, {date}, {time}, {pages}",
    )
    print_to = models.CharField(
        "Zusätzlich drucken über CUPS",
        max_length=120,
        blank=True,
        help_text="Name eines CUPS-Druckers, z. B. DCP7030. Leer lassen = kein Druck.",
    )
    schedule = models.CharField("Zeitplan", max_length=20, choices=SCHEDULE_CHOICES, default="none")
    interval_minutes = models.PositiveIntegerField("Intervall (Minuten)", default=60)
    daily_time = models.TimeField("Uhrzeit (täglich)", null=True, blank=True)
    last_run_at = models.DateTimeField("Letzter Lauf", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Scan-Regel"
        verbose_name_plural = "Scan-Regeln"

    def __str__(self) -> str:
        return self.name

    def get_absolute_url(self) -> str:
        return reverse("rules")

    def recipient_list(self) -> list[str]:
        seen: list[str] = []
        for part in RECIPIENT_SPLIT.split(self.recipients or ""):
            address = part.strip()
            if address and address not in seen:
                seen.append(address)
        return seen

    def clean(self):
        errors: dict[str, str] = {}
        addresses = self.recipient_list()
        if not addresses:
            errors["recipients"] = "Bitte mindestens eine Empfängeradresse angeben."
        for address in addresses:
            try:
                validate_email(address)
            except ValidationError:
                errors["recipients"] = f"Ungültige E-Mail-Adresse: {address}"
                break
        if self.schedule == "interval" and (self.interval_minutes or 0) < 5:
            errors["interval_minutes"] = "Das Intervall muss mindestens 5 Minuten betragen."
        if self.schedule == "daily" and not self.daily_time:
            errors["daily_time"] = "Für den täglichen Lauf wird eine Uhrzeit benötigt."
        if self.mode == self.MODE_SEMI and self.format != "pdf":
            errors["format"] = "Im halbautomatischen Modus werden Scans als PDF zusammengeführt – bitte Format PDF wählen."
        if errors:
            raise ValidationError(errors)

    @property
    def is_semi(self) -> bool:
        return self.mode == self.MODE_SEMI

    @property
    def mode_label(self) -> str:
        return "Halbautomatisch" if self.is_semi else "Automatisch"

    def _rendered(self, template: str, when=None, pages: int = 0) -> str:
        local = timezone.localtime(when or timezone.now())
        values = {
            "{rule}": self.name,
            "{date}": local.strftime("%d.%m.%Y"),
            "{time}": local.strftime("%H:%M"),
            "{pages}": str(pages or "–"),
        }
        text = template or ""
        for token, value in values.items():
            text = text.replace(token, value)
        return text

    def render_subject(self, when=None, pages: int = 0) -> str:
        return self._rendered(self.subject, when, pages)

    def render_body(self, when=None, pages: int = 0) -> str:
        return self._rendered(self.body, when, pages)

    def next_run_at(self, after=None):
        if self.schedule == "none" or not self.enabled:
            return None
        now = timezone.now()
        base = after or self.last_run_at
        if base is None:
            return now
        if self.schedule == "interval":
            minutes = max(5, self.interval_minutes or 60)
            return base + timedelta(minutes=minutes)
        if self.schedule == "daily":
            target = self.daily_time or time(7, 0)
            local_base = timezone.localtime(base)
            candidate = local_base.replace(hour=target.hour, minute=target.minute, second=0, microsecond=0)
            if candidate <= local_base:
                candidate = candidate + timedelta(days=1)
            return candidate
        return None

    def is_due(self, now=None) -> bool:
        now = now or timezone.now()
        upcoming = self.next_run_at()
        return upcoming is not None and upcoming <= now

    @property
    def schedule_label(self) -> str:
        if self.schedule == "interval":
            return f"alle {self.interval_minutes} Min."
        if self.schedule == "daily":
            return f"täglich {self.daily_time.strftime('%H:%M') if self.daily_time else '--:--'}"
        return "manuell"

    @property
    def spec_line(self) -> str:
        mode = dict(self.COLOR_MODE_CHOICES).get(self.color_mode, self.color_mode)
        size = dict(self.PAGE_SIZE_CHOICES).get(self.page_size, self.page_size).split(" (")[0]
        return f"{self.resolution} dpi · {mode} · {size} · {self.format.upper()}"


class ScanJob(models.Model):
    STATUS_QUEUED = "queued"
    STATUS_RUNNING = "running"
    STATUS_REVIEW = "review"
    STATUS_SENDING = "sending"
    STATUS_SENT = "sent"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_QUEUED, "In Warteschlange"),
        (STATUS_RUNNING, "Scan läuft"),
        (STATUS_REVIEW, "Wartet auf Freigabe"),
        (STATUS_SENDING, "Wird gesendet"),
        (STATUS_SENT, "Gesendet"),
        (STATUS_FAILED, "Fehlgeschlagen"),
    ]
    ACTIVE_STATUSES = (STATUS_QUEUED, STATUS_RUNNING, STATUS_SENDING)
    TRIGGER_CHOICES = [("manual", "Manuell"), ("button", "Scan-Taste"), ("schedule", "Zeitplan")]

    rule = models.ForeignKey(ScanRule, null=True, blank=True, on_delete=models.SET_NULL, related_name="jobs")
    rule_name = models.CharField(max_length=120)
    trigger = models.CharField(max_length=20, choices=TRIGGER_CHOICES, default="manual")
    mode = models.CharField(max_length=10, choices=ScanRule.MODE_CHOICES, default=ScanRule.MODE_AUTO)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_QUEUED)
    status_detail = models.CharField(max_length=200, blank=True)
    device = models.CharField(max_length=200, blank=True)
    scan_spec = models.JSONField(default=dict, blank=True)
    recipients = models.TextField(blank=True)
    subject = models.CharField(max_length=300, blank=True)
    body = models.TextField(blank=True)
    directory = models.CharField(max_length=120, blank=True)
    files = models.JSONField(default=list, blank=True)
    pages = models.PositiveIntegerField(default=0)
    size_bytes = models.PositiveBigIntegerField(default=0)
    error = models.TextField(blank=True)
    log = models.TextField(blank=True)
    approved_at = models.DateTimeField("Freigegeben am", null=True, blank=True)
    sources_deleted_at = models.DateTimeField("Quelldaten gelöscht am", null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Scan-Vorgang"
        verbose_name_plural = "Scan-Vorgänge"

    def __str__(self) -> str:
        return f"{self.rule_name} ({self.get_status_display()})"

    def get_absolute_url(self) -> str:
        return reverse("job_detail", args=[self.pk])

    @property
    def is_active(self) -> bool:
        return self.status in self.ACTIVE_STATUSES

    @property
    def is_review(self) -> bool:
        return self.status == self.STATUS_REVIEW

    @property
    def is_semi(self) -> bool:
        return self.mode == ScanRule.MODE_SEMI

    @property
    def is_quick(self) -> bool:
        return self.rule_id is None

    @property
    def mode_label(self) -> str:
        return "Halbautomatisch" if self.is_semi else "Automatisch"

    def recipient_list(self) -> list[str]:
        return [line.strip() for line in (self.recipients or "").splitlines() if line.strip()]

    def file_entries(self) -> list[dict]:
        entries = []
        for index, item in enumerate(self.files or []):
            name = str(item.get("name", ""))
            entries.append(
                {
                    "index": index,
                    "name": name,
                    "size": int(item.get("size", 0)),
                }
            )
        return entries
