# content/templatetags/content_extras.py
import os
from django import template

register = template.Library()

_KIND_MAP = {
    'announcement': 'badge-teal',
    'admissions':   'badge-teal',
    'result':       'badge-gold',
    'results':      'badge-gold',
    'news':         'badge-sky',
    'event':        'badge-sky',
    'blog':         'badge-ink',
}

@register.filter
def badge_for_kind(value: str):
    """Map an announcement/blog 'kind' (string) to a badge class."""
    if not value:
        return 'badge-sky'
    key = str(value).strip().lower()
    return _KIND_MAP.get(key, 'badge-sky')

@register.filter
def file_icon(file_or_name):
    """Return a Bootstrap Icons class based on file extension."""
    name = getattr(file_or_name, 'name', '') or str(file_or_name)
    ext = os.path.splitext(name)[1].lower()
    mapping = {
        '.pdf':'bi-filetype-pdf', '.doc':'bi-filetype-doc', '.docx':'bi-filetype-docx',
        '.xls':'bi-filetype-xls', '.xlsx':'bi-filetype-xlsx',
        '.ppt':'bi-filetype-ppt', '.pptx':'bi-filetype-pptx',
        '.jpg':'bi-file-earmark-image', '.jpeg':'bi-file-earmark-image', '.png':'bi-file-earmark-image',
        '.mp4':'bi-filetype-mp4', '.zip':'bi-file-zip',
    }
    return mapping.get(ext, 'bi-file-earmark-text')
