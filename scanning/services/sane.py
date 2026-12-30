"""USB-Direktscan. Modulname bleibt für bestehende Importe erhalten."""
import shutil
from dataclasses import dataclass
from pathlib import Path

from django.core.cache import cache

from . import dcp7030

CACHE_KEY = "scanbox.direct.devices"
CACHE_SECONDS = 2
ALLOWED_MODES = {"Gray"}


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


def list_devices(timeout=20):
    return [ScannerDevice(name, "Brother DCP-7030 · USB direkt")
            for name in sorted(dcp7030.brother_scanners())]


def resolve_device(preferred="", timeout=20):
    names = [item.name for item in list_devices()]
    if not names:
        raise SaneError("Kein DCP-7030 gefunden. USB-Verbindung und Strom prüfen.")
    preferred = (preferred or "").strip()
    if preferred in names:
        return preferred, ""
    if len(names) != 1:
        raise SaneError("Mehrere DCP-7030 erkannt. Bitte die USB-Adresse auswählen.")
    return names[0], ""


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


def scan(request: ScanRequest, out_dir: Path, timeout=420, on_progress=None):
    if request != ScanRequest(request.device):
        raise SaneError("USB-Direktscan benötigt A4, Graustufen, 300 dpi und Flachbett.")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "page-01.pnm"
    if on_progress:
        on_progress(f"DCP-7030 USB-Direktscan ({request.device}) …")
    try:
        with dcp7030.brother_image(request.device, timeout=timeout) as image:
            image.save(target, format="PPM")
    except OSError as exc:
        raise SaneError(f"USB-Direktscan fehlgeschlagen: {exc}") from exc
    return ScanOutput(pages=[target])


def diagnostics():
    devices = dcp7030.brother_scanners()
    return {"binary": shutil.which("dcp7030"),
            "usb": "\n".join(f"{name} · {path}" for name, path in devices.items()) or "Kein DCP-7030 erkannt"}
