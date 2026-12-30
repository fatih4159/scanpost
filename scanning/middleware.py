from django.conf import settings
from django.core.exceptions import ImproperlyConfigured


class RequireSecretKeyMiddleware:
    """Bedient keine Anfragen, solange DJANGO_SECRET_KEY fehlt."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if getattr(settings, "SECRET_KEY_MISSING", False):
            raise ImproperlyConfigured(
                "DJANGO_SECRET_KEY fehlt. In den Umgebungsvariablen setzen, z. B. mit: openssl rand -base64 48"
            )
        return self.get_response(request)
