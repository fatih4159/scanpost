import logging
import signal
import threading
import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from scanning.models import ScanRule
from scanning.services import jobs

logger = logging.getLogger("scanbox.scheduler")


class Command(BaseCommand):
    help = "Startet fällige Scan-Regeln, setzt hängende Aufträge zurück und räumt alte Vorgänge auf."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Einmal prüfen und beenden.")
        parser.add_argument("--interval", type=int, default=20, help="Prüfintervall in Sekunden (Standard 20).")

    def handle(self, *args, **options):
        self._stop = threading.Event()
        if options["once"]:
            self._tick(housekeeping=True)
            return
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._handle_signal)
        interval = max(5, options["interval"])
        self.stdout.write(f"Scheduler gestartet (Prüfung alle {interval} s).")
        next_housekeeping = 0.0
        while not self._stop.is_set():
            housekeeping = time.monotonic() >= next_housekeeping
            try:
                self._tick(housekeeping=housekeeping)
                if housekeeping:
                    next_housekeeping = time.monotonic() + 3600
            except Exception:  # noqa: BLE001 - Scheduler muss weiterlaufen
                logger.exception("Scheduler-Durchlauf fehlgeschlagen")
            self._stop.wait(interval)

    def _handle_signal(self, signum, frame):
        self.stdout.write("Stopp-Signal empfangen, Scheduler beendet sich.")
        self._stop.set()

    def _tick(self, housekeeping: bool = False):
        close_old_connections()
        now = timezone.now()

        recovered = jobs.recover_stale_jobs(now)
        if recovered:
            self.stdout.write(f"[{now:%H:%M:%S}] {recovered} hängende(r) Auftrag/Aufträge als fehlgeschlagen markiert.")

        if housekeeping:
            removed = jobs.purge_old_jobs(now)
            if removed:
                self.stdout.write(f"[{now:%H:%M:%S}] {removed} alte(r) Vorgang/Vorgänge gelöscht.")

        if jobs.active_job():
            return

        for rule in ScanRule.objects.filter(enabled=True).exclude(schedule="none").order_by("name"):
            if not rule.is_due(now):
                continue
            try:
                jobs.start_scan(rule, trigger="schedule")
            except RuntimeError as exc:
                self.stdout.write(f"[{now:%H:%M:%S}] Regel „{rule.name}“ übersprungen: {exc}")
                break
            ScanRule.objects.filter(pk=rule.pk).update(last_run_at=now)
            self.stdout.write(f"[{now:%H:%M:%S}] Zeitplan-Scan gestartet: {rule.name}")
            break
