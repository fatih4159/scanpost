#!/bin/sh
set -eu

ROLE="${1:-web}"
if [ "$#" -gt 0 ]; then
  shift
fi

echo "[scanbox] Rolle: ${ROLE} · Daten: ${SCANBOX_DATA_DIR:-/app/data}"

python manage.py migrate --noinput

if [ "$ROLE" = "web" ]; then
  python manage.py ensure_admin
  python manage.py collectstatic --noinput >/dev/null
fi

exec "$@"
