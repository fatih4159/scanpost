import os

from django.core.wsgi import get_wsgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "scannerbox.settings")

application = get_wsgi_application()

if os.environ.get("VERCEL"):
    from scanning.bootstrap import bootstrap_ephemeral_database

    bootstrap_ephemeral_database()
