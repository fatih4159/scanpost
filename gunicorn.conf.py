import os

# Genau ein Worker-Prozess: Scan-Aufträge laufen in Threads dieses Prozesses
# und teilen sich eine Sperre, damit immer nur ein Scanner-Zugriff läuft.
bind = f"0.0.0.0:{os.environ.get('SCANBOX_PORT', '8000')}"
workers = 1
threads = 8
timeout = 120
graceful_timeout = 20
accesslog = "-"
errorlog = "-"
