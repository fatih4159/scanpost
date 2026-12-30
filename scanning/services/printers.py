"""CUPS-Anbindung über cups-client (lpstat/lp).

Gedruckt wird über einen CUPS-Server auf dem Host (CUPS_SERVER, z. B.
localhost:631 bei network_mode: host) oder in einem anderen Container.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess

from django.conf import settings

PRINTER_LINE = re.compile(r"^printer\s+(?P<name>\S+)\s+is\s+(?P<state>.+?)(?:\.\s+enabled.*)?$")


class PrintError(RuntimeError):
    pass


def _env() -> dict:
    env = os.environ.copy()
    if settings.CUPS_SERVER:
        env["CUPS_SERVER"] = settings.CUPS_SERVER
    return env


def list_printers(timeout: int = 10) -> dict:
    result = {"ok": False, "printers": [], "default": "", "error": "", "server": settings.CUPS_SERVER or "Standard"}
    lpstat = shutil.which("lpstat")
    if not lpstat:
        result["error"] = "lpstat nicht gefunden (cups-client fehlt im Image)."
        return result
    try:
        completed = subprocess.run([lpstat, "-p", "-d"], capture_output=True, text=True, timeout=timeout, env=_env())
    except subprocess.TimeoutExpired:
        result["error"] = f"CUPS-Server {result['server']} antwortet nicht."
        return result
    except OSError as exc:
        result["error"] = f"lpstat konnte nicht gestartet werden: {exc}"
        return result

    for line in (completed.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("printer "):
            match = PRINTER_LINE.match(line)
            if match:
                result["printers"].append({"name": match.group("name"), "state": match.group("state").strip()})
        elif line.startswith("system default destination:"):
            result["default"] = line.split(":", 1)[1].strip()

    if result["printers"]:
        result["ok"] = True
    else:
        error = (completed.stderr or "").strip().splitlines()
        result["error"] = error[-1][:200] if error else "Keine Drucker in CUPS eingerichtet oder CUPS nicht erreichbar."
    return result


def print_file(path, printer: str, timeout: int = 30) -> str:
    printer = (printer or "").strip()
    if not printer:
        raise PrintError("Kein Druckername angegeben.")
    lp = shutil.which("lp")
    if not lp:
        raise PrintError("lp nicht gefunden (cups-client fehlt im Image).")
    try:
        completed = subprocess.run([lp, "-d", printer, str(path)], capture_output=True, text=True, timeout=timeout, env=_env())
    except subprocess.TimeoutExpired as exc:
        raise PrintError(f"Druckauftrag an „{printer}“ hat nicht geantwortet.") from exc
    except OSError as exc:
        raise PrintError(f"lp konnte nicht gestartet werden: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        raise PrintError(detail[-1][:200] if detail else f"lp endete mit Code {completed.returncode}.")
    return (completed.stdout or "").strip()
