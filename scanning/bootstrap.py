"""Initialisierung für Umgebungen ohne entrypoint.sh (z. B. Vercel Functions)."""

import logging

from django.conf import settings
from django.core.management import call_command

logger = logging.getLogger(__name__)


def bootstrap_ephemeral_database() -> None:
    """Legt Schema und Admin-Konto im flüchtigen Dateisystem an."""
    if getattr(settings, "SECRET_KEY_MISSING", False):
        return
    try:
        call_command("migrate", interactive=False, verbosity=0)
        call_command("ensure_admin", verbosity=0)
    except Exception:
        logger.exception("Initialisierung der Datenbank ist fehlgeschlagen.")
