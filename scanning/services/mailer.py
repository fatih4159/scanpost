"""Gmail-Versand per SMTP – mit App-Passwort oder OAuth2 (XOAUTH2)."""

from __future__ import annotations

import base64
import logging
import mimetypes
import smtplib
import socket
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path

import requests
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email

logger = logging.getLogger(__name__)

OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"
SMTP_TIMEOUT = 30


class MailError(RuntimeError):
    pass


def validate_recipients(values: list[str]) -> list[str]:
    cleaned: list[str] = []
    for value in values:
        address = (value or "").strip()
        try:
            validate_email(address)
        except ValidationError as exc:
            raise MailError(f"Ungültige E-Mail-Adresse: {address or '(leer)'}") from exc
        if "\n" in address or "\r" in address:
            raise MailError("Ungültige E-Mail-Adresse (Zeilenumbruch).")
        if address not in cleaned:
            cleaned.append(address)
    if not cleaned:
        raise MailError("Keine Empfängeradresse angegeben.")
    return cleaned


def _oauth_access_token(account) -> str:
    payload = {
        "client_id": account.oauth_client_id,
        "client_secret": account.oauth_client_secret,
        "refresh_token": account.oauth_refresh_token,
        "grant_type": "refresh_token",
    }
    try:
        response = requests.post(OAUTH_TOKEN_URL, data=payload, timeout=20)
    except requests.RequestException as exc:
        raise MailError(f"Google-Token-Endpunkt nicht erreichbar: {exc}") from exc
    if response.status_code != 200:
        try:
            body = response.json()
            detail = body.get("error_description") or body.get("error") or ""
        except ValueError:
            detail = ""
        raise MailError(f"OAuth2-Token abgelehnt ({response.status_code}): {detail or response.text[:160]}")
    token = response.json().get("access_token")
    if not token:
        raise MailError("OAuth2-Antwort enthielt kein access_token.")
    return token


def _xoauth2_initial_response(user: str, token: str) -> str:
    raw = f"user={user}\x01auth=Bearer {token}\x01\x01"
    return base64.b64encode(raw.encode("utf-8")).decode("ascii")


def _login(account, client: smtplib.SMTP) -> None:
    user = account.username or account.address
    if account.mode == account.MODE_OAUTH:
        token = _oauth_access_token(account)
        initial = _xoauth2_initial_response(user, token)

        def auth_object(challenge=None):
            return "" if challenge else initial

        client.auth("XOAUTH2", auth_object)
    else:
        if not account.app_password:
            raise MailError("Kein Google-App-Passwort hinterlegt.")
        client.login(user, account.app_password)


def _connect(account) -> smtplib.SMTP:
    if not account:
        raise MailError("Es ist kein Gmail-Konto eingerichtet.")
    if not account.is_ready:
        raise MailError("Das Gmail-Konto ist unvollständig konfiguriert (Seite „Gmail“).")
    host = account.smtp_host or "smtp.gmail.com"
    port = int(account.smtp_port or 587)
    try:
        if port == 465:
            client: smtplib.SMTP = smtplib.SMTP_SSL(host, port, timeout=SMTP_TIMEOUT)
            client.ehlo()
        else:
            client = smtplib.SMTP(host, port, timeout=SMTP_TIMEOUT)
            client.ehlo()
            client.starttls()
            client.ehlo()
    except (smtplib.SMTPException, socket.error, OSError) as exc:
        raise MailError(f"Keine Verbindung zu {host}:{port}: {exc}") from exc

    try:
        _login(account, client)
    except smtplib.SMTPAuthenticationError as exc:
        raw = exc.smtp_error
        detail = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
        _safe_quit(client)
        raise MailError(_login_hint(account, detail)) from exc
    except MailError:
        _safe_quit(client)
        raise
    except (smtplib.SMTPException, OSError, socket.error) as exc:
        _safe_quit(client)
        raise MailError(f"Anmeldung bei Gmail fehlgeschlagen: {exc}") from exc
    return client


def _safe_quit(client: smtplib.SMTP) -> None:
    try:
        client.quit()
    except Exception:  # noqa: BLE001 - Aufräumen darf den eigentlichen Fehler nicht verdecken
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _login_hint(account, detail: str) -> str:
    lowered = detail.lower()
    if "username and password not accepted" in lowered or "535" in lowered or "badcredentials" in lowered:
        if account.mode == account.MODE_OAUTH:
            return (
                "Gmail hat die OAuth2-Anmeldung abgelehnt. Client-ID, Client-Secret und Refresh-Token prüfen "
                f"(Antwort: {detail[:120]})."
            )
        return (
            "Gmail hat die Anmeldung abgelehnt. Voraussetzungen: 2-Faktor-Anmeldung aktiv und ein "
            "gültiges App-Passwort (nicht das normale Kontopasswort). Details: " + detail[:120]
        )
    return f"Anmeldung bei Gmail fehlgeschlagen: {detail[:160]}"


def verify_account(account) -> str:
    """Prüft SMTP-Verbindung und Anmeldung. Wirft MailError bei Problemen."""
    client = _connect(account)
    try:
        client.noop()
    finally:
        _safe_quit(client)
    return f"Anmeldung als {account.address} erfolgreich."


def _mime_for(path: Path) -> tuple[str, str]:
    guessed, _ = mimetypes.guess_type(path.name)
    if not guessed:
        guessed = "application/octet-stream"
    maintype, _, subtype = guessed.partition("/")
    return maintype, subtype or "octet-stream"


def send_message(account, recipients: list[str], subject: str, body: str, attachments: list[Path]) -> None:
    recipients = validate_recipients(recipients)
    message = EmailMessage()
    message["From"] = formataddr((account.display_name or "Scanbox", account.address))
    message["To"] = ", ".join(recipients)
    message["Subject"] = " ".join((subject or "Scan").split())[:250]
    message.set_content(body or "")

    total = 0
    for path in attachments:
        data = Path(path).read_bytes()
        total += len(data)
        if total > settings.MAX_SCAN_MAIL_BYTES:
            limit_mb = settings.MAX_SCAN_MAIL_BYTES // 1048576
            raise MailError(
                f"Anhang ist größer als {limit_mb} MB und würde von Gmail abgelehnt. "
                "Bitte eine niedrigere Auflösung oder das Format PDF wählen."
            )
        maintype, subtype = _mime_for(Path(path))
        message.add_attachment(data, maintype=maintype, subtype=subtype, filename=Path(path).name)

    client = _connect(account)
    try:
        client.send_message(message)
    except smtplib.SMTPRecipientsRefused as exc:
        raise MailError(f"Gmail hat alle Empfänger abgelehnt: {', '.join(exc.recipients)}") from exc
    except smtplib.SMTPException as exc:
        raise MailError(f"Versand fehlgeschlagen: {exc}") from exc
    finally:
        _safe_quit(client)
