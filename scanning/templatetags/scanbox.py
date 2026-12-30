from django import template

register = template.Library()

STATUS_TONES = {
    "sent": "ok",
    "failed": "error",
    "running": "live",
    "sending": "live",
    "review": "review",
    "queued": "idle",
}


@register.filter
def status_tone(status):
    return STATUS_TONES.get(status, "idle")


@register.filter
def filesize(value):
    try:
        size = float(value)
    except (TypeError, ValueError):
        return "–"
    if size >= 1048576:
        return f"{size / 1048576:.2f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size:.0f} B"


@register.filter
def field_class(field, css):
    return field.as_widget(attrs={**field.field.widget.attrs, "class": css})
