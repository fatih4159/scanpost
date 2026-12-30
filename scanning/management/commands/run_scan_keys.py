import signal
import threading

from django.conf import settings
from django.core.management.base import BaseCommand

from scanning.services import scankey


class Command(BaseCommand):
    help = (
        "Fragt die Scan-Taste des Brother DCP-7030 über USB ab und startet bei einem "
        "Tastendruck einen Schnellscan-Entwurf."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Status einmal lesen, ausgeben und beenden (Diagnose, löst keinen Scan aus).",
        )
        parser.add_argument(
            "--dump",
            action="store_true",
            help="Rohdaten der Statusabfrage hexadezimal ausgeben (nur mit --once).",
        )
        parser.add_argument(
            "--interval",
            type=float,
            default=None,
            help="Abfrageintervall in Sekunden (Standard: SCANBOX_SCANKEY_POLL bzw. 1,0).",
        )

    def handle(self, *args, **options):
        transport = scankey.build_transport()
        if options["once"]:
            self._diagnose(transport, dump=options["dump"])
            return

        interval = options["interval"] if options["interval"] is not None else settings.SCANKEY_POLL_SECONDS
        service = scankey.ScanKeyService(transport, semaphore=scankey.UsbSemaphore(), interval=interval)
        stop = threading.Event()

        def _handle_signal(signum, frame):
            stop.set()

        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, _handle_signal)

        self.stdout.write(
            f"Scan-Taste: Dienst gestartet (USB {scankey.usb_id_label()}, Abfrage alle {interval:.1f} s, "
            f"Profil {scankey.spec_line()})."
        )
        service.run(stop)
        self.stdout.write("Scan-Taste: Dienst beendet.")

    def _diagnose(self, transport, dump: bool = False) -> None:
        semaphore = scankey.UsbSemaphore()
        if not semaphore.acquire():
            self.stderr.write("Der Scanner ist gerade belegt – bitte erneut versuchen, wenn kein Scan läuft.")
            return
        try:
            raw = transport.read_status()
        except scankey.UsbError as exc:
            self.stderr.write(f"Fehler: {exc}")
            return
        finally:
            semaphore.release()
        if raw is None:
            self.stdout.write(f"Kein Scanner mit USB-Kennung {scankey.usb_id_label()} gefunden.")
            return
        if dump:
            self.stdout.write(f"Rohdaten ({len(raw)} Byte): {' '.join(f'{byte:02x}' for byte in raw)}")
        event = scankey.parse_status(raw)
        if event is not None:
            self.stdout.write(f"Scan-Taste gedrückt: {event.function_label} (Code {event.function_code}).")
        else:
            self.stdout.write("Kein Tastendruck gemeldet.")
