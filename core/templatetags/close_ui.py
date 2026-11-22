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
