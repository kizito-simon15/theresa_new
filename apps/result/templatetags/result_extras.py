from django import template

register = template.Library()

@register.filter
def get_item(mapping, key):
    """Safely get mapping[key]; supports int/str key mismatch."""
    if mapping is None:
        return None
    # try exact key
    if key in mapping:
        return mapping[key]
    # try stringified or int-converted variants
    try:
        if str(key) in mapping:
            return mapping[str(key)]
    except Exception:
        pass
    try:
        ik = int(key)
        if ik in mapping:
            return mapping[ik]
        if str(ik) in mapping:
            return mapping[str(ik)]
    except Exception:
        pass
    return None

@register.filter
def index(seq, i):
    """Return seq[i] if possible."""
    try:
        return seq[int(i)]
    except Exception:
        return None

