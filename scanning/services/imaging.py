"""Wandelt die PNM-Rohscans von scanimage in PDF/JPEG/PNG um."""

from __future__ import annotations

import re
from pathlib import Path

import img2pdf
from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader, PdfWriter


class RenderError(RuntimeError):
    pass


def base_name_for(rule_name: str, when) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", rule_name or "").strip("-").lower() or "scan"
    return f"scan-{slug[:40]}-{when:%Y%m%d-%H%M}"


def _load_page(path: Path, color_mode: str) -> Image.Image:
    try:
        with Image.open(path) as source:
            source.load()
            if color_mode == "Color":
                return source.convert("RGB")
            return source.convert("L")
    except (UnidentifiedImageError, OSError) as exc:
        raise RenderError(f"Scanseite {path.name} konnte nicht gelesen werden: {exc}") from exc


def build_documents(pages: list[Path], out_dir: Path, fmt: str, color_mode: str, base_name: str) -> list[Path]:
    if not pages:
        raise RenderError("Es wurden keine Scanseiten erzeugt.")
    out_dir.mkdir(parents=True, exist_ok=True)
    documents: list[Path] = []

    if fmt == "pdf":
        intermediate: list[Path] = []
        try:
            for index, page in enumerate(pages, start=1):
                image = _load_page(page, color_mode)
                if color_mode == "Lineart":
                    part = out_dir / f"_page-{index:02d}.png"
                    image.save(part, "PNG", optimize=True)
                else:
                    part = out_dir / f"_page-{index:02d}.jpg"
                    image.save(part, "JPEG", quality=88, optimize=True)
                image.close()
                intermediate.append(part)
            target = out_dir / f"{base_name}.pdf"
            target.write_bytes(img2pdf.convert([str(part) for part in intermediate]))
            documents = [target]
        finally:
            for part in intermediate if "intermediate" in locals() else []:
                part.unlink(missing_ok=True)
        return documents

    return _render_images(pages, out_dir, fmt, color_mode, base_name)


def merge_pdfs(parts: list[Path], target: Path) -> int:
    """Führt PDFs in Reihenfolge zu ``target`` zusammen und liefert die Seitenzahl.

    Geschrieben wird zuerst in eine temporäre Datei; erst ein vollständig
    erzeugtes PDF ersetzt das Ziel. Schlägt das Zusammenführen fehl, bleibt
    das vorhandene Ziel unverändert.
    """
    if not parts:
        raise RenderError("Es gibt keine PDFs zum Zusammenführen.")
    writer = PdfWriter()
    for part in parts:
        try:
            reader = PdfReader(str(part))
            if reader.is_encrypted:
                raise RenderError(f"PDF {part.name} ist verschlüsselt.")
            for page in reader.pages:
                writer.add_page(page)
        except RenderError:
            raise
        except Exception as exc:  # noqa: BLE001 - pypdf wirft unterschiedliche Fehlertypen
            raise RenderError(f"PDF {part.name} konnte nicht gelesen werden: {exc}") from exc
    pages = len(writer.pages)
    if pages == 0:
        raise RenderError("Die zusammengeführten PDFs enthalten keine Seiten.")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    try:
        with open(temporary, "wb") as handle:
            writer.write(handle)
        if temporary.stat().st_size == 0:
            raise RenderError("Das zusammengeführte PDF ist leer.")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return pages


def _render_images(pages: list[Path], out_dir: Path, fmt: str, color_mode: str, base_name: str) -> list[Path]:
    documents: list[Path] = []
    extension = "jpg" if fmt == "jpg" else "png"
    multiple = len(pages) > 1
    for index, page in enumerate(pages, start=1):
        image = _load_page(page, color_mode)
        name = f"{base_name}-{index:02d}.{extension}" if multiple else f"{base_name}.{extension}"
        target = out_dir / name
        if extension == "jpg":
            image.save(target, "JPEG", quality=90, optimize=True)
        else:
            image.save(target, "PNG", optimize=True)
        image.close()
        documents.append(target)
    return documents
