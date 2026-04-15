from django import template
register = template.Library()

@register.filter(name="add_class")
def add_class(field, css):
    existing = field.field.widget.attrs.get("class", "")
    classes = f"{existing} {css}".strip()
    return field.as_widget(attrs={**field.field.widget.attrs, "class": classes})

@register.filter(name="add_attr")
def add_attr(field, arg):
    """
    Usage: {{ field|add_attr:"placeholder:Your text" }}
    """
    try:
        key, val = arg.split(":", 1)
    except ValueError:
        return field
    return field.as_widget(attrs={**field.field.widget.attrs, key: val})




