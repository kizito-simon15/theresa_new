
from django import template

register = template.Library()

@register.filter
def has_any_perms(user, perms_csv: str) -> bool:
    """
    Usage: {% if request.user|has_any_perms:"bursor.add_invoice,bursor.change_invoice" %}...{% endif %}
    Returns True if the user has at least one of the given comma-separated perms.
    """
    if not getattr(user, "is_authenticated", False):
        return False
    for p in (perms_csv or "").split(","):
        p = p.strip()
        if not p:
            continue
        if user.has_perm(p):
            return True
    return False
