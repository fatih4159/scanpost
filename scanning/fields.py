import logging

from django.db import models

from . import crypto

logger = logging.getLogger(__name__)


class EncryptedTextField(models.TextField):
    """Textfeld, das beim Speichern verschlüsselt und beim Lesen entschlüsselt wird."""

    description = "Mit DJANGO_SECRET_KEY verschlüsselter Text"

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value in (None, ""):
            return value
        if isinstance(value, str) and value.startswith(crypto.PREFIX):
            return value
        return crypto.encrypt(value)

    def from_db_value(self, value, expression, connection):
        if not value:
            return ""
        try:
            return crypto.decrypt(value)
        except crypto.DecryptionError:
            logger.warning("Geheimnis in %s konnte nicht entschlüsselt werden.", self.model.__name__)
            return ""

    def to_python(self, value):
        return value or ""
