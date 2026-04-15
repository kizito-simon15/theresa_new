# core/templatetags/form_helpers.py
from django import template
register = template.Library()

@register.filter
def add_class(field, css):
    return field.as_widget(attrs={"class": (field.field.widget.attrs.get("class", "") + " " + css).strip()})

