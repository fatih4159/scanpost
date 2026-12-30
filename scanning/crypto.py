"""Symmetrische Verschlüsselung für Zugangsdaten in der Datenbank.

Der Schlüssel wird aus DJANGO_SECRET_KEY abgeleitet. Wird SECRET_KEY
geändert, sind gespeicherte Passwörter/Tokens nicht mehr lesbar und müssen
in der Oberfläche neu eingetragen werden.
"""

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

PREFIX = "enc:v1:"


class DecryptionError(Exception):
    pass


def _fernet() -> Fernet:
    digest = hashlib.sha256(f"scanbox-secret:{settings.SECRET_KEY}".encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    token = _fernet().encrypt(plain.encode("utf-8")).decode("ascii")
    return PREFIX + token


def decrypt(value: str) -> str:
    if not value:
        return ""
    if not value.startswith(PREFIX):
        return value
    try:
        return _fernet().decrypt(value[len(PREFIX):].encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError) as exc:
        raise DecryptionError(
            "Gespeichertes Geheimnis ist nicht lesbar. Wurde DJANGO_SECRET_KEY geändert? "
            "Bitte Zugangsdaten neu eintragen."
        ) from exc
