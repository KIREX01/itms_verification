"""Template helpers for the CLOSE Copilot design system."""
import re

from django import template
from django.utils.html import format_html

register = template.Library()

_NAME = re.compile(r"^[a-z0-9-]+$")


@register.simple_tag
def icon(name, extra_class=""):
    """A line icon that takes the surrounding text colour: {% icon "review" %}."""
    if not _NAME.match(name or ""):
        return ""
    cls = f"ico ico-{name}" + (f" {extra_class}" if extra_class else "")
    return format_html('<span class="{}" aria-hidden="true"></span>', cls)


@register.filter
def plain(text):
    """Strip terminal colour markup ('[bold green]SQLite[/bold green]') from text shared with the TUI."""
    return re.sub(r"\[/?[a-z ]+\]", "", str(text or "")).strip()


@register.simple_tag
def switch_on(key):
    """{% switch_on "access.requests_enabled" as open %}: a Backoffice switch's current value."""
    from governance.services import switches
    return switches.is_on(key) if key in switches.SWITCHES else False
