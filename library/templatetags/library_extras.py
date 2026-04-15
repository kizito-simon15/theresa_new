# library/templatetags/library_extras.py
from django import template
register = template.Library()

@register.filter
def get_item(mapping, key):
    """
    Return mapping[key] or ''.
    Works even if 'mapping' isn't a real dict.
    """
    try:
        return mapping.get(key, "")
    except AttributeError:           # mapping has no .get()
        try:
            return mapping[key]
        except Exception:
            return ""
