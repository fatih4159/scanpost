import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import IntegrityError


class Command(BaseCommand):
    help = "Legt beim ersten Start einen Admin-Benutzer aus SCANBOX_ADMIN_USER / SCANBOX_ADMIN_PASSWORD an."

    def handle(self, *args, **options):
        username = (os.environ.get("SCANBOX_ADMIN_USER") or "admin").strip() or "admin"
        password = os.environ.get("SCANBOX_ADMIN_PASSWORD") or ""
        user_model = get_user_model()
        if user_model.objects.filter(username=username).exists():
            self.stdout.write(f"Benutzer „{username}“ existiert bereits.")
            return
        if not password:
            self.stdout.write(
                self.style.WARNING(
                    "SCANBOX_ADMIN_PASSWORD ist leer – es wird kein Benutzer angelegt. "
                    "Bitte in der Stack-Konfiguration setzen."
                )
            )
            return
        try:
            user_model.objects.create_superuser(username=username, email="", password=password)
        except IntegrityError as exc:
            self.stderr.write(f"Benutzer konnte nicht angelegt werden: {exc}")
            return
        self.stdout.write(self.style.SUCCESS(f"Admin-Benutzer „{username}“ angelegt."))
