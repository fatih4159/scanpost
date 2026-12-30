import os
import subprocess
from pathlib import Path

DCP_PREFIX = "dcp7030:"
USB_SYS = Path("/sys/bus/usb/devices")


def brother_scanners():
    devices = {}
    for entry in USB_SYS.glob("*"):
        try:
            if (entry / "idVendor").read_text().strip() != "04f9" or (
                    entry / "idProduct").read_text().strip() != "01ea":
                continue
            bus = int((entry / "busnum").read_text())
            address = int((entry / "devnum").read_text())
            devices[f"{DCP_PREFIX}{bus:03d}:{address:03d}"] = f"/dev/bus/usb/{bus:03d}/{address:03d}"
        except (OSError, ValueError):
            continue
    return devices


class ScanError(OSError):
    pass


def brother_image(device, timeout=85):
    timeout = min(timeout, 85)
    from PIL import Image
    path = brother_scanners().get(device)
    if not path:
        raise ScanError("USB-Adresse geändert oder Gerät getrennt. Unter Geräte erneut suchen und speichern.")
    try:
        raw = subprocess.run(["/usr/local/bin/dcp7030", path], timeout=timeout,
                             capture_output=True, check=True).stdout
    except subprocess.TimeoutExpired as exc:
        raise ScanError(f"Keine Antwort nach {timeout} Sekunden.") from exc
    except subprocess.CalledProcessError as exc:
        msg = (exc.stderr or b"").decode(errors="replace").strip()[:250]
        if "errno 13:" in msg or "errno 1:" in msg:
            try:
                gid = os.stat(path).st_gid
                msg += f" USB-Gruppe {gid}, Containergruppen {os.getgroups()}. USB-Rechte und SCANNER_GID prüfen."
            except OSError:
                msg += " USB-Rechte prüfen."
        elif "errno 16:" in msg:
            msg += " Gerät belegt. Druck oder anderen Scan beenden."
        elif exc.returncode == -14:
            msg = "Zeitlimit von 80 Sekunden erreicht."
        raise ScanError(msg or f"USB-Helfer beendet (Code {exc.returncode}).") from exc
    except OSError as exc:
        raise ScanError(f"USB-Helfer nicht startbar (errno {exc.errno}). Web-Image neu bauen.") from exc
    width = int.from_bytes(raw[1:3], "little")
    stride = width + 3
    height, tail = divmod(len(raw), stride)
    if not (2300 <= width <= 2550 and 3300 <= height <= 3600 and not tail):
        raise ScanError(f"A4-Daten unvollständig ({len(raw)} Bytes, {width} × {height}, Rest {tail}).")
    header = b"@" + raw[1:3]
    if any(raw[i:i+3] != header for i in range(0, len(raw), stride)):
        raise ScanError(f"Unerwartetes Zeilenformat bei {width} × {height}.")
    return Image.frombytes("L", (width, height), raw[3:], "raw", "L", stride, 1)
