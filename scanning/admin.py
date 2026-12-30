from django.contrib import admin

from .models import MailAccount, ScanJob, ScanRule


@admin.register(ScanRule)
class ScanRuleAdmin(admin.ModelAdmin):
    list_display = ("name", "enabled", "mode", "resolution", "color_mode", "format", "schedule", "last_run_at")
    list_filter = ("enabled", "mode", "schedule", "color_mode", "format")


@admin.register(ScanJob)
class ScanJobAdmin(admin.ModelAdmin):
    list_display = ("created_at", "rule_name", "trigger", "mode", "status", "pages", "size_bytes")
    list_filter = ("status", "mode", "trigger")
    readonly_fields = ("log", "files", "error")


@admin.register(MailAccount)
class MailAccountAdmin(admin.ModelAdmin):
    list_display = ("address", "mode", "verified_at", "updated_at")
    exclude = ("app_password", "oauth_client_secret", "oauth_refresh_token")
