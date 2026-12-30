FROM debian:bookworm-slim AS scannerbuild
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev linux-libc-dev
COPY docker/dcp7030.c /tmp/
RUN gcc -O2 -Wall /tmp/dcp7030.c -o /dcp7030

FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    SCANBOX_DATA_DIR=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends libusb-1.0-0 cups-client ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && install -d /data

COPY --from=scannerbuild /dcp7030 /usr/local/bin/dcp7030
WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN chmod +x /app/entrypoint.sh

EXPOSE 8000

# Der Container läuft bewusst als root: nur so darf libusb im Container
# /dev/bus/usb öffnen, ohne udev-Regeln auf dem Host zu benötigen.
ENTRYPOINT ["/app/entrypoint.sh"]
CMD ["web", "gunicorn", "scannerbox.wsgi:application", "-c", "gunicorn.conf.py"]
