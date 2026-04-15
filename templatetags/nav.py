from django import template
register = template.Library()

@register.filter
def anyof(value, csv_names):
    """Return True if `value` matches any comma-separated name in csv_names."""
    targets = [s.strip() for s in (csv_names or "").split(",") if s.strip()]
    return value in targets