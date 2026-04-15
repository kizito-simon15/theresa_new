# apps/result/templatetags/form_extras.py
from __future__ import annotations
from django import template

register = template.Library()

def _merge_classes(old: str, new: str) -> str:
    old = (old or "").strip()
    new = (new or "").strip()
    if not old:
        return new
    if not new:
        return old
    return f"{old} {new}"

@register.filter(name="add_class")
def add_class(bound_field, css_classes: str):
    """
    Usage: {{ form.myfield|add_class:"form-select js-select2" }}
    Keeps any existing classes and appends the new ones.
    """
    widget = bound_field.field.widget
    attrs = {**widget.attrs}
    attrs["class"] = _merge_classes(attrs.get("class", ""), css_classes)
    return bound_field.as_widget(attrs=attrs)

@register.filter(name="add_attr")
def add_attr(bound_field, arg: str):
    """
    Usage:
      {{ form.date|add_attr:"data-enhance=date" }}
      {{ form.dt|add_attr:"type=datetime-local" }}
    Accepts a single key=value pair.
    """
    if not isinstance(arg, str) or "=" not in arg:
        return bound_field  # no-op if malformed
    key, value = arg.split("=", 1)
    widget = bound_field.field.widget
    attrs = {**widget.attrs, key: value}
    return bound_field.as_widget(attrs=attrs)
