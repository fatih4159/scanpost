"""Scan-Taste des Brother DCP 7030 über USB abfragen.

Der DCP 7030 meldet einen Tastendruck über eine Vendor-Kontrollabfrage
(bmRequestType 0xC0, bRequest 0x03, 255 Byte) – dasselbe Format, das
Brothers brscan-skey verwendet: Byte 1 kennzeichnet den Deskriptor (0x10),
Byte 2 die Abfrage (0x03), Byte 3 den Tastencode (0x20 = Scan-Taste) und
Byte 4 die Zielfunktion (2 OCR, 3 Image, 5 File, 8 E-Mail). Scanbox macht
daraus einen Schnellscan-Entwurf, der auf Freigabe wartet.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import errno
import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from ..models import ScanRule
from . import sane

logger = logging.getLogger("scanbox.scankey")

REQUEST_TYPE = 0xC0
REQUEST_STATUS = 0x03
STATUS_LENGTH = 255
STATUS_DESCRIPTOR = 0x10
SCAN_KEY_CODE = 0x20
SCAN_FUNCTIONS = {3: "Scan to Image", 2: "Scan to OCR", 8: "Scan to E-Mail", 5: "Scan to File"}

KNOWN_RESOLUTIONS = {100, 150, 200, 300, 600}
DEFAULT_SPEC = {"resolution": 300, "color_mode": "Gray", "page_size": "a4", "source": "Flatbed"}

STATUS_FILENAME = "scankey.json"
STATUS_STALE_SECONDS = 15

# Das Brother-Backend erfragt den Semaphorenschlüssel über dieses Programm.
SKEY_QUERY_BINARY = "/usr/bin/brscan-skey"
IPC_CREAT = 0o1000
IPC_EXCL = 0o2000
SEM_UNDO = 0x1000
SEMCTL_SETVAL = 16


class UsbError(RuntimeError):
    pass


@dataclass(frozen=True)
class KeyEvent:
    key_code: int
    function_code: int
    function_label: str


@dataclass(frozen=True)
class PollResult:
    device_found: bool = False
    event: KeyEvent | None = None
    busy: bool = False
    error: str = ""


def parse_status(data: bytes | bytearray | None) -> KeyEvent | None:
    """Liefert den Tastendruck aus einer Statusantwort des Scanners."""
    raw = bytes(data or b"")
    if len(raw) < 5:
        return None
    if raw[1] != STATUS_DESCRIPTOR or raw[2] != REQUEST_STATUS:
        return None
    key_code = raw[3]
    function_code = raw[4]
    if key_code != SCAN_KEY_CODE:
        return None
    label = SCAN_FUNCTIONS.get(function_code)
    if label is None:
        logger.debug("Scan-Taste mit unbekannter Funktion %d gemeldet", function_code)
        return None
    return KeyEvent(key_code=key_code, function_code=function_code, function_label=label)


def scan_spec() -> dict:
    """Scan-Einstellungen für einen per Scan-Taste ausgelösten Schnellscan."""
    resolution = int(getattr(settings, "SCANKEY_RESOLUTION", DEFAULT_SPEC["resolution"]))
    if resolution not in KNOWN_RESOLUTIONS:
        resolution = DEFAULT_SPEC["resolution"]
    color_mode = getattr(settings, "SCANKEY_COLOR_MODE", DEFAULT_SPEC["color_mode"])
    if color_mode not in sane.ALLOWED_MODES:
        color_mode = DEFAULT_SPEC["color_mode"]
    page_size = getattr(settings, "SCANKEY_PAGE_SIZE", DEFAULT_SPEC["page_size"])
    if page_size not in dict(ScanRule.PAGE_SIZE_CHOICES):
        page_size = DEFAULT_SPEC["page_size"]
    source = getattr(settings, "SCANKEY_SOURCE", DEFAULT_SPEC["source"])
    if source not in dict(ScanRule.SOURCE_CHOICES):
        source = DEFAULT_SPEC["source"]
    return {"resolution": resolution, "color_mode": color_mode, "page_size": page_size, "source": source}


def spec_line(spec: dict | None = None) -> str:
    spec = spec or scan_spec()
    mode = dict(ScanRule.COLOR_MODE_CHOICES).get(spec["color_mode"], spec["color_mode"])
    size = dict(ScanRule.PAGE_SIZE_CHOICES).get(spec["page_size"], spec["page_size"]).split(" (")[0]
    source = dict(ScanRule.SOURCE_CHOICES).get(spec["source"], spec["source"])
    return f"{spec['resolution']} dpi · {mode} · {size} · {source} · PDF-Entwurf"


def usb_id_label() -> str:
    return f"{settings.SCANKEY_USB_VENDOR:04x}:{settings.SCANKEY_USB_PRODUCT:04x}"


def build_transport() -> "UsbScanKeyTransport":
    return UsbScanKeyTransport(
        settings.SCANKEY_USB_VENDOR,
        settings.SCANKEY_USB_PRODUCT,
        timeout_ms=settings.SCANKEY_USB_TIMEOUT_MS,
    )


def friendly_usb_error(exc: Exception) -> str:
    err = getattr(exc, "errno", None)
    backend = getattr(exc, "backend_error_code", None)
    if err == errno.EACCES or backend == -3:
        return (
            "Kein Zugriff auf das USB-Gerät. Der Container braucht privileged: true und "
            "die Gerätefreigabe /dev/bus/usb:/dev/bus/usb."
        )
    if err == errno.EBUSY or backend == -6:
        return "Das USB-Gerät ist belegt – läuft noch ein anderer Scan oder Druckauftrag?"
    return f"USB-Fehler beim Lesen der Scan-Taste: {exc}"


class UsbScanKeyTransport:
    """Liest den Tastenstatus des Scanners über die Vendor-Kontrollabfrage."""

    def __init__(self, vendor_id: int, product_id: int, timeout_ms: int = 3000):
        self.vendor_id = vendor_id
        self.product_id = product_id
        self.timeout_ms = timeout_ms

    def read_status(self) -> bytes | None:
        """Rohantwort der Statusabfrage; None, wenn kein passendes Gerät steckt."""
        try:
            import usb.core
            import usb.util
        except ImportError as exc:  # pragma: no cover - im Image installiert
            raise UsbError("pyusb ist nicht installiert – die Scan-Taste braucht das Paket pyusb.") from exc
        try:
            device = usb.core.find(idVendor=self.vendor_id, idProduct=self.product_id)
        except usb.core.NoBackendError as exc:
            raise UsbError(
                "libusb-1.0 wurde nicht gefunden – das Paket libusb-1.0-0 muss im Image installiert sein."
            ) from exc
        if device is None:
            return None
        try:
            data = device.ctrl_transfer(
                REQUEST_TYPE,
                REQUEST_STATUS,
                0,
                0,
                STATUS_LENGTH,
                timeout=self.timeout_ms,
            )
        except usb.core.USBTimeoutError as exc:
            raise UsbError("Der Scanner hat die Statusabfrage nicht beantwortet (Zeitüberschreitung).") from exc
        except usb.core.USBError as exc:
            raise UsbError(friendly_usb_error(exc)) from exc
        finally:
            usb.util.dispose_resources(device)
        return bytes(data)


class _Sembuf(ctypes.Structure):
    _fields_ = [("sem_num", ctypes.c_ushort), ("sem_op", ctypes.c_short), ("sem_flg", ctypes.c_short)]


class _Timespec(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_long), ("tv_nsec", ctypes.c_long)]


_LIBC = None
_LIBC_FAILED = False


def _load_libc():
    global _LIBC, _LIBC_FAILED
    if _LIBC is not None or _LIBC_FAILED:
        return _LIBC
    try:
        libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
        libc.semget.restype = ctypes.c_int
        libc.semget.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int]
        libc.semctl.restype = ctypes.c_int
        libc.semctl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
        libc.semop.restype = ctypes.c_int
        libc.semop.argtypes = [ctypes.c_int, ctypes.POINTER(_Sembuf), ctypes.c_size_t]
        libc.semtimedop.restype = ctypes.c_int
        libc.semtimedop.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(_Sembuf),
            ctypes.c_size_t,
            ctypes.POINTER(_Timespec),
        ]
        _LIBC = libc
    except (OSError, AttributeError):
        _LIBC_FAILED = True
        _LIBC = None
    return _LIBC


_DRIVER_KEY: int | None = None


def driver_semaphore_key() -> int:
    """Schlüssel der USB-Sperre, die auch das Brother-Backend benutzt.

    Das Backend ruft dafür ``brscan-skey -h query-semid`` auf und fällt ohne
    dieses Programm (auf ARM die Regel) auf den Schlüssel -1 zurück.
    """
    global _DRIVER_KEY
    if _DRIVER_KEY is not None:
        return _DRIVER_KEY
    key = -1
    if os.path.isfile(SKEY_QUERY_BINARY):
        try:
            result = subprocess.run(
                [SKEY_QUERY_BINARY, "-h", "query-semid"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            key = int((result.stdout or "").strip() or "-1")
        except (OSError, ValueError, subprocess.SubprocessError):
            key = -1
    _DRIVER_KEY = key
    return key


class UsbSemaphore:
    """System-V-Semaphore, die USB-Zugriffe mit scanimage serialisiert.

    Das Brother-Backend hält dieselbe Sperre, solange es den Scanner geöffnet
    hat. Die Scan-Taste nimmt sie nur für die kurze Statusabfrage und
    überspringt die Abfrage, solange ein Scan läuft.
    """

    def __init__(self, key: int | None = None, wait_seconds: float = 0.3):
        self.key = driver_semaphore_key() if key is None else int(key)
        self.wait_seconds = max(0.0, float(wait_seconds))
        self._sem_id = -1
        self._held = False

    def _open(self, libc) -> int:
        sem_id = libc.semget(self.key, 1, 0o666 | IPC_CREAT | IPC_EXCL)
        if sem_id >= 0:
            libc.semctl(sem_id, 0, SEMCTL_SETVAL, ctypes.c_void_p(1))
            return sem_id
        return libc.semget(self.key, 1, 0o666 | IPC_CREAT)

    def acquire(self) -> bool:
        """True = Abfrage erlaubt (Sperre erhalten oder nicht verfügbar), False = belegt."""
        libc = _load_libc()
        if libc is None:
            return True
        for _attempt in range(2):
            sem_id = self._open(libc)
            if sem_id < 0:
                return True
            whole = int(self.wait_seconds)
            nanos = int(round((self.wait_seconds - whole) * 1_000_000_000))
            timeout = _Timespec(whole, nanos)
            op = _Sembuf(0, -1, SEM_UNDO)
            while True:
                if libc.semtimedop(sem_id, ctypes.byref(op), 1, ctypes.byref(timeout)) == 0:
                    self._sem_id = sem_id
                    self._held = True
                    return True
                err = ctypes.get_errno()
                if err == errno.EINTR:
                    continue
                if err == errno.EAGAIN:
                    return False
                if err in (errno.EIDRM, errno.EINVAL):
                    break
                return True
        return True

    def release(self) -> None:
        if not self._held:
            return
        libc = _load_libc()
        op = _Sembuf(0, 1, SEM_UNDO)
        try:
            if libc is not None:
                libc.semop(self._sem_id, ctypes.byref(op), 1)
        finally:
            self._sem_id = -1
            self._held = False


class KeyMonitor:
    """Erkennt neue Tastendrücke aus den Statusantworten des Scanners."""

    def __init__(self, transport, semaphore=None, debounce_seconds: float = 1.5, clock=time.monotonic):
        self.transport = transport
        self.semaphore = semaphore
        self.debounce_seconds = debounce_seconds
        self._clock = clock
        self._latched_key: int | None = None
        self._last_event_at: float | None = None

    def poll(self) -> PollResult:
        if self.semaphore is not None and not self.semaphore.acquire():
            return PollResult(device_found=True, busy=True)
        try:
            try:
                raw = self.transport.read_status()
            except UsbError as exc:
                self._latched_key = None
                return PollResult(device_found=False, error=str(exc))
        finally:
            if self.semaphore is not None:
                self.semaphore.release()

        if raw is None:
            self._latched_key = None
            return PollResult(device_found=False)
        event = parse_status(raw)
        if event is None:
            self._latched_key = None
            return PollResult(device_found=True)
        if self._latched_key == event.key_code:
            return PollResult(device_found=True)
        self._latched_key = event.key_code
        now = self._clock()
        if self._last_event_at is not None and now - self._last_event_at < self.debounce_seconds:
            return PollResult(device_found=True)
        self._last_event_at = now
        return PollResult(device_found=True, event=event)


def status_path() -> Path:
    return Path(settings.DATA_DIR) / STATUS_FILENAME


def _load_raw_status() -> dict:
    try:
        data = json.loads(status_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_status(payload: dict) -> None:
    path = status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _parse_timestamp(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _normalize_event(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    outcome = data.get("outcome") if data.get("outcome") in {"started", "skipped"} else "skipped"
    job_id = data.get("job_id")
    try:
        job_id = int(job_id) if job_id is not None else None
    except (TypeError, ValueError):
        job_id = None
    return {
        "at": _parse_timestamp(data.get("at")),
        "function": str(data.get("function") or ""),
        "outcome": outcome,
        "job_id": job_id,
        "message": str(data.get("message") or ""),
    }


def read_status(now=None) -> dict:
    """Zustand des Tastendienstes für die Oberfläche; wirft nie."""
    empty = {
        "running": False,
        "stale": False,
        "device_found": False,
        "busy": False,
        "error": "",
        "updated_at": None,
        "started_at": None,
        "last_event": None,
    }
    data = _load_raw_status()
    updated_at = _parse_timestamp(data.get("updated_at"))
    if updated_at is None:
        return empty
    if timezone.is_naive(updated_at):
        updated_at = timezone.make_aware(updated_at, timezone.get_current_timezone())
    current = now or timezone.now()
    try:
        age = max(0.0, (current - updated_at).total_seconds())
    except TypeError:
        return empty
    poll_seconds = float(getattr(settings, "SCANKEY_POLL_SECONDS", 1.0))
    fresh = age <= max(STATUS_STALE_SECONDS, poll_seconds * 4 + 5)
    return {
        **empty,
        "running": fresh,
        "stale": not fresh,
        "device_found": bool(data.get("device_found")),
        "busy": bool(data.get("busy")),
        "error": str(data.get("error") or ""),
        "updated_at": updated_at,
        "started_at": _parse_timestamp(data.get("started_at")),
        "last_event": _normalize_event(data.get("last_event")),
    }


class ScanKeyService:
    """Abfrageschleife: Status lesen, Tastendruck auswerten, Zustand schreiben."""

    def __init__(self, transport, semaphore=None, *, interval: float = 1.0, starter=None, monitor=None, now=None):
        self.monitor = monitor or KeyMonitor(transport, semaphore=semaphore)
        self.interval = max(0.2, float(interval))
        self.starter = starter or self._start_scan
        self._now = now or timezone.now
        self._state_key: tuple | None = None
        previous = _load_raw_status().get("last_event")
        self.last_event = previous if isinstance(previous, dict) else None
        self.started_at = self._now()

    @staticmethod
    def _start_scan(spec: dict, trigger: str):
        from . import jobs

        return jobs.start_quick_scan(spec, trigger=trigger)

    def _log_state(self, result: PollResult) -> None:
        key = (result.device_found, result.busy, result.error)
        if key == self._state_key:
            return
        previous = self._state_key
        self._state_key = key
        if result.busy:
            logger.debug("Scan-Taste: Scanner belegt – Abfrage übersprungen.")
        elif result.error:
            logger.warning("Scan-Taste: %s", result.error)
        elif result.device_found:
            logger.info("Scan-Taste: DCP-7030 (%s) erkannt – warte auf Tastendruck.", usb_id_label())
        elif previous is None or previous[0]:
            logger.info("Scan-Taste: kein Scanner mit USB-Kennung %s gefunden.", usb_id_label())

    def _dispatch(self, event: KeyEvent) -> dict:
        at = self._now()
        try:
            job = self.starter(scan_spec(), trigger="button")
        except Exception as exc:  # noqa: BLE001 - Tastendruck darf den Dienst nicht beenden
            message = str(exc) or exc.__class__.__name__
            logger.warning("Scan-Taste (%s): kein Scan gestartet – %s", event.function_label, message)
            outcome, job_id = "skipped", None
        else:
            logger.info("Scan-Taste (%s): Schnellscan #%s gestartet.", event.function_label, job.pk)
            outcome, job_id, message = "started", job.pk, ""
        return {
            "at": at.isoformat(),
            "function": event.function_label,
            "outcome": outcome,
            "job_id": job_id,
            "message": message,
        }

    def poll_once(self) -> dict:
        result = self.monitor.poll()
        self._log_state(result)
        if result.event is not None:
            self.last_event = self._dispatch(result.event)
        payload = {
            "updated_at": self._now().isoformat(),
            "started_at": self.started_at.isoformat(),
            "device_found": bool(result.device_found),
            "busy": bool(result.busy),
            "error": result.error or "",
            "last_event": self.last_event,
        }
        try:
            write_status(payload)
        except OSError as exc:
            logger.warning("Scan-Taste: Statusdatei konnte nicht geschrieben werden: %s", exc)
        return payload

    def run(self, stop_event) -> None:
        while not stop_event.is_set():
            try:
                self.poll_once()
            except Exception:  # noqa: BLE001 - Schleife darf nicht sterben
                logger.exception("Scan-Taste: Abfrage fehlgeschlagen.")
            stop_event.wait(self.interval)
