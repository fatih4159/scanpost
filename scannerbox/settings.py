"""Einstellungen für Scanbox.

Alle Werte kommen aus Umgebungsvariablen, damit derselbe Code im
Portainer-Stack, in Docker Compose und lokal per .env läuft.
"""

import os
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)).strip())
    except ValueError:
        return default


def env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)).strip())
    except ValueError:
        return default


ON_VERCEL = bool(os.environ.get("VERCEL"))
_VERCEL_HOSTS = [
    host.strip()
    for host in (os.environ.get("VERCEL_URL"), os.environ.get("VERCEL_PROJECT_PRODUCTION_URL"))
    if host and host.strip()
]

DEBUG = env_bool("DJANGO_DEBUG", False)

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "").strip()
if not SECRET_KEY:
    if DEBUG:
        SECRET_KEY = "scanbox-lokaler-entwicklungs-schluessel-nicht-produktiv"
    elif not ON_VERCEL:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY fehlt. In der Stack-Konfiguration setzen, z. B. mit: openssl rand -base64 48"
        )
    # Auf Vercel importiert der Build die Settings für collectstatic, bevor
    # DJANGO_SECRET_KEY gesetzt sein muss. Ohne Schlüssel bleibt SECRET_KEY leer
    # und die Middleware lehnt jede Anfrage ab.

# Django wirft beim Lesen eines leeren SECRET_KEY; Middleware und Bootstrap
# prüfen stattdessen dieses Flag.
SECRET_KEY_MISSING = not SECRET_KEY

if ON_VERCEL:
    _default_allowed_hosts = ",".join(["localhost", "127.0.0.1", *_VERCEL_HOSTS])
else:
    _default_allowed_hosts = "*" if DEBUG else "localhost,127.0.0.1"
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", _default_allowed_hosts)
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
for _vercel_host in _VERCEL_HOSTS:
    if _vercel_host not in ALLOWED_HOSTS:
        ALLOWED_HOSTS.append(_vercel_host)
    _origin = f"https://{_vercel_host}"
    if _origin not in CSRF_TRUSTED_ORIGINS:
        CSRF_TRUSTED_ORIGINS.append(_origin)

# Vercel Functions haben nur ein flüchtiges, beschreibbares /tmp.
DATA_DIR = Path(
    os.environ.get("SCANBOX_DATA_DIR") or ("/tmp/scanbox" if ON_VERCEL else BASE_DIR / "data")
).resolve()
SCANS_DIR = DATA_DIR / "scans"
PREVIEW_DIR = DATA_DIR / "previews"
for _directory in (DATA_DIR, SCANS_DIR, PREVIEW_DIR):
    _directory.mkdir(parents=True, exist_ok=True)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "scanning",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "scanning.middleware.RequireSecretKeyMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "scannerbox.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "scanning.context_processors.sidebar",
            ],
        },
    },
]

WSGI_APPLICATION = "scannerbox.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": DATA_DIR / "db.sqlite3",
        "OPTIONS": {"timeout": 20},
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

def django_time_zone() -> str:
    for name in ("DJANGO_TIME_ZONE", "TZ"):
        raw = (os.environ.get(name) or "").strip()
        if not raw:
            continue
        # Vercel setzt systemseitig TZ=:UTC (POSIX-Prefix), Django will "UTC".
        value = raw.lstrip(":").strip()
        if not value:
            continue
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            continue
        return value
    return "Europe/Berlin"


LANGUAGE_CODE = "de"
TIME_ZONE = django_time_zone()
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "login"

SESSION_COOKIE_AGE = 60 * 60 * 24 * 14
SESSION_COOKIE_HTTPONLY = True
_samesite = os.environ.get("DJANGO_COOKIE_SAMESITE", "Lax")
SESSION_COOKIE_SAMESITE = _samesite
CSRF_COOKIE_SAMESITE = _samesite
SESSION_COOKIE_SECURE = env_bool("DJANGO_SECURE_COOKIES", ON_VERCEL)
CSRF_COOKIE_SECURE = SESSION_COOKIE_SECURE
if env_bool("DJANGO_TRUST_PROXY_PROTO", ON_VERCEL):
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

X_FRAME_OPTIONS = "DENY"

# --- Scanbox -----------------------------------------------------------------

# CUPS: z. B. "localhost:631" bei network_mode: host oder "cups:631" im Docker-Netz.
CUPS_SERVER = os.environ.get("CUPS_SERVER", "").strip()

# Optionaler Standard-Scanner, falls `scanimage -L` mehrere Geräte liefert.
DEFAULT_SANE_DEVICE = os.environ.get("SCANBOX_SANE_DEVICE", "").strip()

# Gmail lehnt Nachrichten über ~25 MB ab; wir bleiben mit Puffer darunter.
MAX_SCAN_MAIL_BYTES = int(os.environ.get("SCANBOX_MAX_MAIL_MB", "20")) * 1024 * 1024

# Aufbewahrung der Scan-Dateien und Job-Einträge in Tagen (0 = unbegrenzt).
RETENTION_DAYS = int(os.environ.get("SCANBOX_RETENTION_DAYS", "30"))

# Zeitlimit für einen Scanvorgang in Sekunden (600 dpi Flachbett kann dauern).
SCAN_TIMEOUT_SECONDS = int(os.environ.get("SCANBOX_SCAN_TIMEOUT", "420"))

# --- Scan-Taste am DCP-7030 (USB-Tastenerkennung über Vendor-Abfrage) --------
_scan_key_usb = os.environ.get("SCANBOX_SCANKEY_USB", "04f9:01ea").strip().lower()
try:
    SCANKEY_USB_VENDOR, SCANKEY_USB_PRODUCT = (int(part, 16) for part in _scan_key_usb.split(":", 1))
except ValueError:
    SCANKEY_USB_VENDOR, SCANKEY_USB_PRODUCT = 0x04F9, 0x01EA
SCANKEY_POLL_SECONDS = max(0.2, env_float("SCANBOX_SCANKEY_POLL", 1.0))
SCANKEY_USB_TIMEOUT_MS = max(500, env_int("SCANBOX_SCANKEY_TIMEOUT_MS", 3000))
SCANKEY_RESOLUTION = env_int("SCANBOX_SCANKEY_RESOLUTION", 300)
SCANKEY_COLOR_MODE = os.environ.get("SCANBOX_SCANKEY_MODE", "Gray").strip() or "Gray"
SCANKEY_PAGE_SIZE = os.environ.get("SCANBOX_SCANKEY_PAGE_SIZE", "a4").strip() or "a4"
SCANKEY_SOURCE = os.environ.get("SCANBOX_SCANKEY_SOURCE", "Flatbed").strip() or "Flatbed"

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"plain": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"}},
    "handlers": {"console": {"class": "logging.StreamHandler", "formatter": "plain"}},
    "root": {"handlers": ["console"], "level": os.environ.get("SCANBOX_LOG_LEVEL", "INFO")},
}
