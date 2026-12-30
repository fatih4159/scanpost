# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Stufe 1: Brother-SANE-Backend (brscan3-Quellen) für ARM64/AMD64 kompilieren.
# Brother liefert den DCP-7030 nur als i386/amd64-Binary aus; die bereinigten
# Quellen von github.com/saimonn/brscan (GPLv2, Herkunft: Brother-Archiv)
# lassen sich auf dem Raspberry Pi nativ bauen.
# ---------------------------------------------------------------------------
FROM debian:bookworm-slim AS scannerbuild
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev linux-libc-dev
COPY docker/dcp7030.c /tmp/
RUN gcc -O2 -Wall /tmp/dcp7030.c -o /dcp7030

FROM python:3.12-slim-bookworm AS backend-builder

ARG BRSCAN_REPO=https://github.com/saimonn/brscan.git
ARG BRSCAN_COMMIT=95afa08c3942fa4442edc2f4ea260e75046b60bd

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        git ca-certificates build-essential cmake pkg-config \
        libsane-dev libusb-dev libusb-1.0-0-dev libncurses-dev \
    && rm -rf /var/lib/apt/lists/*

# libbrscandec aus dem brscan-Repository ruft die Ghidra-Hilfsfunktionen
# ZEXT816/ZEXT416/SUB168/CONCAT88/movlpd auf, ohne sie zu definieren. Als
# Shared Library lässt sich das linken, scheitert aber beim Laden durch
# scanimage („undefined symbol: ZEXT816“). docker/brother_helpers.c liefert
# die fehlenden Definitionen und wird in die brscandec-Quellenliste gehängt.
COPY docker/scanpost_open.inc /tmp/scanpost_open.inc
COPY docker/brother_helpers.c /tmp/brother_helpers.c

# Die letzten beiden Werte im DCP-7030-Eintrag sind die USB-Endpunkte
# (131 = 0x83 Bulk-IN, 4 = 0x04 Bulk-OUT). Fehlen sie, setzt das Backend
# Ersatzwerte (0x84/0x03), die I-Kommando-Abfrage schlägt fehl und
# scanimage bricht mit „sane_start: Invalid argument“ ab.
RUN git clone "${BRSCAN_REPO}" /usr/src/brscan \
    && cd /usr/src/brscan \
    && git checkout --detach "${BRSCAN_COMMIT}" \
    && install -m 644 /tmp/brother_helpers.c libbrscandec/brother_helpers.c \
    && sed -i 's|libbrscandec/brother_chreso.c)|libbrscandec/brother_chreso.c libbrscandec/brother_helpers.c)|' CMakeLists.txt \
    && grep -q 'brother_helpers.c' CMakeLists.txt \
    && sed -i '/^sane_open (/,/<<< sane_open end/ { \
        /if (!pdev) return/s/return SANE_STATUS_INVAL;/return fprintf(stderr, "scanpost: device lookup failed\\n"), SANE_STATUS_INVAL;/; \
        /if (!rc) return/s/return SANE_STATUS_INVAL;/return fprintf(stderr, "brscan: OpenDevice failed\\n"), SANE_STATUS_INVAL;/; \
        /if (!QueryDeviceInfo(this))/{n;s/return SANE_STATUS_INVAL;/return fprintf(stderr, "scanpost: QueryDeviceInfo failed (USB IN=0x%x OUT=0x%x)\\n", (unsigned char)this->hScanner->usb_r_ep, (unsigned char)this->hScanner->usb_w_ep), SANE_STATUS_INVAL;/;}; \
        /if ( !rc )/{n;s/return SANE_STATUS_INVAL;/return fprintf(stderr, "scanpost: LoadScanDecDll failed\\n"), SANE_STATUS_INVAL;/;}; \
    }' libsane-brother/brother.c \
    && test "$(grep -c 'scanpost:' libsane-brother/brother.c)" = 3 \
    && grep -Fq 'brscan: OpenDevice failed' libsane-brother/brother.c \
    && cp /tmp/scanpost_open.inc libsane-brother/ \
    && sed -i -e '/^OpenDevice(/,/OPEN_POST_PROC:/{ /for (i = 0; i < RETRY_CNT;i++) {/,/OPEN_POST_PROC:/{ /OPEN_POST_PROC:/!d; }; }' -e '/OPEN_POST_PROC:/i #include "scanpost_open.inc"' libsane-brother/brother_devaccs.c \
    && test "$(grep -c scanpost_open.inc libsane-brother/brother_devaccs.c)" = 1 \
    && cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build --parallel "$(nproc)" \
    && install -d /opt/brother/bin /opt/brother/lib/sane /opt/brother/share/sane/brother/models \
    && install -m 755 build/libsane-brother.so.1 /opt/brother/lib/sane/libsane-brother.so.1 \
    && ln -sf libsane-brother.so.1 /opt/brother/lib/sane/libsane-brother.so \
    && install -m 755 build/libbrscandec.so.1 /opt/brother/lib/libbrscandec.so.1 \
    && ln -sf libbrscandec.so.1 /opt/brother/lib/libbrscandec.so \
    && install -m 755 build/brsaneconfig /opt/brother/bin/brsaneconfig \
    && cp -r libbrcolm/GrayCmData /opt/brother/share/sane/brother/ \
    && install -m 644 data/brsanenetdevice.cfg /opt/brother/share/sane/brother/brsanenetdevice.cfg \
    && sed '/^\[Support Model\]/a 0x01ea,2,2,"DCP-7030",131,4' data/Brsane.ini > /opt/brother/share/sane/brother/Brsane.ini \
    && grep -q 'DCP-7030",131,4' /opt/brother/share/sane/brother/Brsane.ini

# ---------------------------------------------------------------------------
# Stufe 2: Laufzeit-Image mit Django-App, SANE, CUPS-Client und Backend.
# ---------------------------------------------------------------------------
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    DEBIAN_FRONTEND=noninteractive \
    SCANBOX_DATA_DIR=/data \
    LD_LIBRARY_PATH=/usr/lib/sane

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        sane-utils libusb-0.1-4 libusb-1.0-0 usbutils cups-client ca-certificates curl \
    && rm -rf /var/lib/apt/lists/* \
    && install -d /usr/lib/sane /usr/share/sane/brother /data

COPY --from=backend-builder /opt/brother/lib/sane/libsane-brother.so.1 /usr/lib/sane/libsane-brother.so.1
COPY --from=backend-builder /opt/brother/lib/libbrscandec.so.1 /usr/local/lib/libbrscandec.so.1
COPY --from=backend-builder /opt/brother/bin/brsaneconfig /usr/local/bin/brsaneconfig
COPY --from=backend-builder /opt/brother/share/sane/brother/ /usr/share/sane/brother/

RUN ln -sf libbrscandec.so.1 /usr/local/lib/libbrscandec.so \
    && ldconfig \
    && (grep -qx 'brother' /etc/sane.d/dll.conf || echo 'brother' >> /etc/sane.d/dll.conf)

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
