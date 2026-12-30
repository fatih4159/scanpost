from django import forms

from .models import MailAccount, ScanRule

SECRET_FIELDS = ("app_password", "oauth_client_secret", "oauth_refresh_token")


class ScanRuleForm(forms.ModelForm):
    class Meta:
        model = ScanRule
        fields = [
            "name",
            "enabled",
            "mode",
            "device",
            "resolution",
            "color_mode",
            "page_size",
            "source",
            "format",
            "recipients",
            "subject",
            "body",
            "print_to",
            "schedule",
            "interval_minutes",
            "daily_time",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": "z. B. Behördenpost", "autocomplete": "off"}),
            "mode": forms.Select(attrs={"data-mode-choice": "1"}),
            "device": forms.TextInput(
                attrs={"placeholder": "leer lassen = automatisch erkennen", "spellcheck": "false", "autocomplete": "off"}
            ),
            "recipients": forms.Textarea(
                attrs={"rows": 3, "placeholder": "empfaenger@example.com\nzweite@example.com", "spellcheck": "false"}
            ),
            "subject": forms.TextInput(attrs={"autocomplete": "off"}),
            "body": forms.Textarea(attrs={"rows": 6}),
            "print_to": forms.TextInput(attrs={"placeholder": "z. B. DCP7030 (optional)", "spellcheck": "false"}),
            "interval_minutes": forms.NumberInput(attrs={"min": 5, "step": 5}),
            "daily_time": forms.TimeInput(attrs={"type": "time"}, format="%H:%M"),
            "schedule": forms.Select(attrs={"data-schedule-source": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["daily_time"].input_formats = ["%H:%M", "%H:%M:%S"]
        self.fields["daily_time"].widget.format = "%H:%M"
        self.fields["interval_minutes"].help_text = "Nur für Zeitplan „Alle X Minuten“ (mindestens 5)."
        self.fields["daily_time"].help_text = "Nur für Zeitplan „Täglich“."
        self.fields["mode"].help_text = (
            "Halbautomatisch: Scans werden als PDF-Entwurf gesammelt, zusammengeführt und erst nach "
            "deiner Freigabe per Gmail gesendet. Die Rohdaten werden nach dem Zusammenführen gelöscht."
        )
        self.fields["device"].help_text = "Nur bei mehreren Scannern die USB-Adresse angeben, z. B. dcp7030:002:005."
        for name, value in {"resolution": 300, "color_mode": "Gray", "page_size": "a4", "source": "Flatbed"}.items():
            field = self.fields[name]
            field.choices = [(value, dict(field.choices)[value])]
            field.disabled = True
            self.initial[name] = value


class MailAccountForm(forms.ModelForm):
    app_password = forms.CharField(
        label="Google-App-Passwort",
        required=False,
        widget=forms.PasswordInput(
            attrs={"autocomplete": "new-password", "placeholder": "16 Zeichen aus myaccount.google.com", "spellcheck": "false"}
        ),
        help_text="Wird verschlüsselt gespeichert. Leer lassen = gespeichertes Passwort bleibt unverändert.",
    )
    oauth_client_secret = forms.CharField(
        label="OAuth2-Client-Secret",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "spellcheck": "false"}),
        help_text="Leer lassen = unverändert.",
    )
    oauth_refresh_token = forms.CharField(
        label="OAuth2-Refresh-Token",
        required=False,
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "spellcheck": "false"}),
        help_text="Leer lassen = unverändert.",
    )

    class Meta:
        model = MailAccount
        fields = ["address", "display_name", "mode", "smtp_host", "smtp_port", "username", "oauth_client_id"]
        widgets = {
            "address": forms.EmailInput(attrs={"placeholder": "name@gmail.com", "autocomplete": "off", "spellcheck": "false"}),
            "display_name": forms.TextInput(attrs={"placeholder": "Scanbox (optional)", "autocomplete": "off"}),
            "smtp_port": forms.NumberInput(attrs={"min": 1, "max": 65535}),
            "username": forms.TextInput(attrs={"placeholder": "leer = Gmail-Adresse", "autocomplete": "off", "spellcheck": "false"}),
            "oauth_client_id": forms.TextInput(attrs={"placeholder": "…apps.googleusercontent.com", "autocomplete": "off", "spellcheck": "false"}),
            "mode": forms.Select(attrs={"data-mode-source": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.pk = 1
        self._existing = MailAccount.load()
        self._original = (
            {name: getattr(self._existing, name) for name in ("address", "mode", "username", "smtp_host", "smtp_port", "oauth_client_id", *SECRET_FIELDS)}
            if self._existing
            else {}
        )
        mode = (
            self.data.get("mode")
            if self.is_bound
            else (self.initial.get("mode") or (self._existing.mode if self._existing else MailAccount.MODE_APP_PASSWORD))
        )
        if not self.is_bound:
            self.initial["mode"] = mode
        if mode == MailAccount.MODE_OAUTH:
            self.fields["app_password"].widget.attrs["disabled"] = True
            self.fields["oauth_client_id"].required = True
        else:
            for name in ("oauth_client_id", "oauth_client_secret", "oauth_refresh_token"):
                self.fields[name].widget.attrs["disabled"] = True

    def clean_app_password(self):
        return "".join(self.cleaned_data["app_password"].split())

    def clean(self):
        cleaned = super().clean()
        mode = cleaned.get("mode") or MailAccount.MODE_APP_PASSWORD
        # Deaktivierte Felder kommen nicht im POST an → gespeicherten Wert übernehmen.
        for name in SECRET_FIELDS:
            if self._existing and (not cleaned.get(name) or name in self.fields and self.fields[name].disabled):
                cleaned[name] = getattr(self._existing, name)
        if mode == MailAccount.MODE_OAUTH:
            if not cleaned.get("oauth_client_id") and self._existing:
                cleaned["oauth_client_id"] = self._existing.oauth_client_id
            if not cleaned.get("oauth_client_id"):
                self.add_error("oauth_client_id", "Für OAuth2 wird eine Client-ID benötigt.")
            if not cleaned.get("oauth_client_secret"):
                self.add_error("oauth_client_secret", "Für OAuth2 wird ein Client-Secret benötigt.")
            if not cleaned.get("oauth_refresh_token"):
                self.add_error("oauth_refresh_token", "Für OAuth2 wird ein Refresh-Token benötigt.")
        elif not cleaned.get("app_password"):
            self.add_error("app_password", "Für die Anmeldung mit App-Passwort wird ein Google-App-Passwort benötigt.")
        return cleaned

    def save(self, commit=True):
        account = super().save(commit=False)
        # Die Passwortfelder fehlen absichtlich in Meta.fields, damit keine
        # Geheimnisse als Initialwerte im Formular landen.
        if account.mode == MailAccount.MODE_APP_PASSWORD:
            account.app_password = self.cleaned_data["app_password"]
            if self._existing:
                account.oauth_client_id = self._existing.oauth_client_id
        else:
            account.oauth_client_secret = self.cleaned_data["oauth_client_secret"]
            account.oauth_refresh_token = self.cleaned_data["oauth_refresh_token"]
        account.pk = 1
        if not account.username:
            account.username = account.address
        account.smtp_host = (account.smtp_host or "smtp.gmail.com").strip()
        account.smtp_port = account.smtp_port or 587
        changed = any(getattr(account, name) != self._original.get(name) for name in ("address", "mode", "username", "smtp_host", "smtp_port", "oauth_client_id", *SECRET_FIELDS))
        if changed or not self._existing:
            account.verified_at = None
            account.last_error = ""
        if commit:
            account.save()
        return account
