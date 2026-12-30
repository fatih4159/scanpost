from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _configure_sqlite(sender, connection, **kwargs):
    """WAL erlaubt Web- und Scheduler-Prozess gleichzeitiges Lesen/Schreiben."""
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA busy_timeout=20000;")


class ScanningConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "scanning"
    verbose_name = "Scanbox"

    def ready(self):
        connection_created.connect(_configure_sqlite, dispatch_uid="scanbox-sqlite-pragmas")
