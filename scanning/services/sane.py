"""Anbindung an SANE über das Kommandozeilenwerkzeug `scanimage`.

Der Container bringt sane-utils und (im Docker-Image gebaut) das
Brother-Backend mit. Alle Aufrufe laufen als Subprozess mit Timeout.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from django.core.cache import cache

from . import dcp7030

logger = logging.getLogger(__name__)

DEVICE_LINE = re.compile(r"^device `(?P<name>[^']+)' is a (?P<description>.+?)\s*$")
CACHE_KEY = "scanbox.sane.devices"
CACHE_SECONDS = 10

PAGE_SIZES_MM = {"a4": (210, 297), "letter": (216, 279), "a5": (148, 210)}
# Optionwerte, die das Brother-SANE-Backend (brscan) erwartet.
MODE_OPTIONS = {"Gray": "True Gray", "Lineart": "Black & White", "Color": "24bit Color"}
ALLOWED_MODES = set(MODE_OPTIONS)
ADF_SOURCE = "Automatic Document Feeder"


class SaneError(RuntimeError):
    pass


@dataclass(frozen=True)
class ScannerDevice:
    name: str
    description: str


@dataclass(frozen=True)
class ScanRequest:
    device: str
    resolution: int = 300
    mode: str = "Gray"
    page_size: str = "a4"
    source: str = "Flatbed"


@dataclass(frozen=True)
class ScanOutput:
    pages: list[Path]


def scanimage_binary() -> str:
    path = shutil.which("scanimage")
    if not path:
        raise SaneError("scanimage wurde nicht gefunden. Ist SANE (sane-utils) im Container installiert?")
    return path


def parse_devices(output: str) -> list[ScannerDevice]:
    devices: list[ScannerDevice] = []
    for line in (output or "").splitlines():
        match = DEVICE_LINE.match(line.strip())
        if match:
            devices.append(ScannerDevice(match.group("name"), match.group("description")))
    return devices


def list_devices(timeout: int = 20) -> list[ScannerDevice]:
    binary = scanimage_binary()
    try:
        result = subprocess.run([binary, "-L"], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise SaneError("scanimage -L hat nicht geantwortet (Zeitüberschreitung).") from exc
    devices = parse_devices(result.stdout)
    if not devices:
        devices = parse_devices(result.stderr)
    devices.extend(ScannerDevice(name, "Brother DCP-7030 USB direkt (A4, Grau, 300 dpi)")
                   for name in dcp7030.brother_scanners())
    return devices


def resolve_device(preferred: str = "", timeout: int = 20) -> tuple[str, str]:
    """Liefert den zu verwendenden SANE-Gerätenamen und ggf. einen Hinweis.

    Gespeicherte Namen können veraltet sein (z. B. brother:bus1;dev0 nach
    einem anderen USB-Steckplatz) oder versehentlich einen Modellnamen statt
    des SANE-Namens enthalten. Kennt SANE den Namen nicht, wird das erste
    gefundene Gerät verwendet.
    """
    preferred = (preferred or "").strip()
    devices = list_devices(timeout=timeout)
    names = [device.name for device in devices]
    if preferred.startswith(dcp7030.DCP_PREFIX) and preferred not in names:
        raise SaneError("USB-Adresse geändert. DCP-7030 erneut auswählen.")
    if preferred in names:
        return preferred, ""
    if not names:
        raise SaneError(
            "Kein Scanner gefunden. USB-Verbindung, /dev/bus/usb und Treiber prüfen (Seite „Scanner“)."
        )
    fallback = names[0]
    if preferred:
        return fallback, f"SANE-Gerät „{preferred}“ ist nicht angeschlossen – verwende „{fallback}“."
    return fallback, ""


def cached_devices(max_age: int = CACHE_SECONDS) -> dict:
    """Geräteliste für Oberfläche/Sidebar, kurz gecacht, wirft nie."""
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    try:
        devices = list_devices()
        payload = {
            "ok": True,
            "devices": [{"name": device.name, "description": device.description} for device in devices],
            "error": "" if devices else "Kein Scanner gefunden – ist der DCP-7030 per USB verbunden und eingeschaltet?",
        }
    except SaneError as exc:
        payload = {"ok": False, "devices": [], "error": str(exc)}
    cache.set(CACHE_KEY, payload, max_age)
    return payload


def invalidate_devices() -> None:
    cache.delete(CACHE_KEY)


def build_scan_command(request: ScanRequest, out_dir: Path) -> list[str]:
    args = [
        scanimage_binary(),
        "-d",
        request.device,
        "--format=pnm",
        "--resolution",
        str(request.resolution),
        "--mode",
        MODE_OPTIONS.get(request.mode, MODE_OPTIONS["Gray"]),
    ]
    size = PAGE_SIZES_MM.get(request.page_size)
    if size:
        args += ["-x", str(size[0]), "-y", str(size[1])]
    if request.source == "ADF":
        args += ["--source", ADF_SOURCE, f"--batch={out_dir / 'page-%02d.pnm'}"]
    return args


def scan(request: ScanRequest, out_dir: Path, timeout: int = 420, on_progress=None) -> ScanOutput:
    """Scannt ein Dokument. Flachbett liefert eine Seite, ADF alle Blätter im Einzug."""
    out_dir.mkdir(parents=True, exist_ok=True)
    compatible = (request.mode == "Gray" and request.resolution == 300
                  and request.page_size == "a4" and request.source != "ADF")
    direct = request.device if request.device.startswith(dcp7030.DCP_PREFIX) else ""
    if compatible and request.device.startswith("brother:bus"):
        usb = list(dcp7030.brother_scanners())
        if len(usb) == 1:
            matches = [d.name for d in list_devices()
                       if d.name.startswith("brother:bus") and re.search(r"DCP[- ]?7030\b", d.description, re.I)]
            if matches == [request.device]:
                direct = usb[0]
    if direct:
        if not compatible:
            raise SaneError("USB-Direktscan benötigt A4, Graustufen, 300 dpi und Flachbett.")
        if on_progress:
            on_progress(f"DCP-7030 USB-Direktscan ({direct}) …")
        target = out_dir / "page-01.pnm"
        try:
            with dcp7030.brother_image(direct) as image:
                image.save(target, format="PPM")
        except OSError as exc:
            raise SaneError(f"USB-Direktscan fehlgeschlagen: {exc}") from exc
        return ScanOutput(pages=[target])

    command = build_scan_command(request, out_dir)
    if on_progress:
        on_progress("Scanner startet …")
    started = time.monotonic()

    def run_once(command, limit):
        try:
            if request.source == "ADF":
                result = subprocess.run(command, capture_output=True, text=True, timeout=limit)
                pages = sorted(out_dir.glob("page-*.pnm"))
                stderr = result.stderr or ""
            else:
                target = out_dir / "page-01.pnm"
                with open(target, "wb") as handle:
                    result = subprocess.run(command, stdout=handle, stderr=subprocess.PIPE, timeout=limit)
                pages = [target] if target.exists() and target.stat().st_size > 0 else []
                stderr = (result.stderr or b"").decode("utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            raise SaneError(
                "Der Scan hat zu lange gedauert und wurde abgebrochen. Bitte niedrigere Auflösung wählen."
            ) from exc
        return result, pages, stderr

    result, pages, stderr = run_once(command, timeout)
    # Ohne -d führt scanimage Erkennung und Öffnen im selben Prozess aus.
    # Nur vor dem Scanstart wiederholen, damit kein ADF-Blatt verloren geht.
    if (
        result.returncode and not pages
        and not os.environ.get('SANE_DEFAULT_DEVICE')
        and re.fullmatch(r"brother:bus\d+;dev\d+", request.device)
        and stderr.strip().endswith(f"open of device {request.device} failed: Invalid argument")
    ):
        remaining = timeout - (time.monotonic() - started)
        if remaining > 0:
            devices = list_devices(timeout=min(20, remaining))
            remaining = timeout - (time.monotonic() - started)
            if remaining > 0 and [d.name for d in devices if not d.name.startswith(dcp7030.DCP_PREFIX)] == [request.device]:
                if on_progress:
                    on_progress(friendly_error(stderr))
                logger.warning("Brother %s: erneuter Versuch ohne -d", request.device)
                if on_progress:
                    on_progress("Brother-Scanner wird automatisch geöffnet …")
                automatic = [command[0], *command[3:]]
                result, pages, stderr = run_once(automatic, remaining)

    if result.returncode != 0 or not pages:
        message = friendly_error(stderr) or f"scanimage endete mit Code {result.returncode}."
        raise SaneError(message)

    if on_progress:
        on_progress(f"{len(pages)} Seite(n) in {time.monotonic() - started:.0f} s gescannt")
    return ScanOutput(pages=pages)


def friendly_error(stderr: str) -> str:
    text = (stderr or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    detail = lines[-1].removeprefix("scanimage: ")[:300] if lines else "unbekannter Fehler"
    for line in reversed(lines):
        if line.startswith("scanpost: "):
            return "Brother-Treiber – " + line[10:250] + ". " + detail
    if "symbol lookup error" in lowered or "undefined symbol" in lowered:
        return (
            "Das Brother-SANE-Backend ließ sich nicht laden (fehlende Bibliotheksfunktion). "
            f"Das Docker-Image muss neu gebaut werden. scanimage: {detail}"
        )
    if "device busy" in lowered:
        return "Der Scanner ist belegt (andere Anwendung oder laufender Auftrag)."
    if "permission" in lowered or "access denied" in lowered:
        return (
            "Kein Zugriff auf das USB-Gerät. Der Container braucht privileged: true und "
            "die Gerätefreigabe /dev/bus/usb:/dev/bus/usb."
        )
    if "open of device" in lowered or "failed to open" in lowered:
        return (
            "Der Scanner ließ sich nicht öffnen – Gerätename, USB-Verbindung und Einschalttaste prüfen "
            f"(Seite „Scanner“). scanimage: {detail}"
        )
    if "no such device" in lowered or "device not found" in lowered or "invalid device" in lowered or "no device" in lowered:
        return "Scanner nicht gefunden – USB-Verbindung, Einschalttaste und SANE-Backend prüfen (Seite „Scanner“)."
    if "sane_start" in lowered or "sane_open" in lowered:
        return (
            "Der Scanner ließ sich nicht starten – USB-Verbindung, Einschalttaste und "
            f"SANE-Treiber-Backend prüfen (Seite „Scanner“). scanimage: {detail}"
        )
    if "invalid argument" in lowered or "setting of option" in lowered:
        return (
            "Der Scanner hat einen Parameter abgelehnt (z. B. Auflösung oder Farbmodus). "
            f"scanimage: {detail}"
        )
    return "scanimage: " + detail


def diagnostics() -> dict:
    """Rohdaten für die Fehlersuche auf der Scanner-Seite."""
    info: dict = {"binary": shutil.which("scanimage"), "scanimage": "", "scanimage_rc": None, "usb": "", "usb_binary": shutil.which("lsusb")}
    if info["binary"]:
        try:
            result = subprocess.run([info["binary"], "-L"], capture_output=True, text=True, timeout=20)
            info["scanimage"] = ((result.stdout or "") + (result.stderr or "")).strip()
            info["scanimage_rc"] = result.returncode
        except subprocess.TimeoutExpired:
            info["scanimage"] = "scanimage -L: Zeitüberschreitung nach 20 s"
        except OSError as exc:
            info["scanimage"] = f"scanimage -L: {exc}"
    if info["usb_binary"]:
        try:
            result = subprocess.run([info["usb_binary"]], capture_output=True, text=True, timeout=10)
            info["usb"] = (result.stdout or "").strip()
        except (subprocess.TimeoutExpired, OSError) as exc:
            info["usb"] = f"lsusb: {exc}"
    return info
