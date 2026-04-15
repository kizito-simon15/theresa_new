# apps/expenditures/utils.py
from __future__ import annotations
from decimal import Decimal, InvalidOperation
from typing import Iterable, Sequence
from django.db import models
from django.http import HttpRequest

# NOTE:
# Hakuna import ya .models hapa (tunaepuka circular import),
# isipokuwa helpers specific tutakapoziitajika ndani ya functions.

# ============================================================================
# DECIMAL HELPERS (inatumiwa na models kupitia OUT_DEC & D0)
# ============================================================================
#: Default "zero" Decimal kwa hesabu za fedha/stock
D0: Decimal = Decimal("0.00")

#: Generic DecimalField kwa kutumia kwenye queryset annotations:
#: annotate(total=Coalesce(Sum("amount"), D0, output_field=OUT_DEC))
OUT_DEC: models.DecimalField = models.DecimalField(
    max_digits=16,
    decimal_places=2,
)

def to_decimal(value, default: Decimal | None = None) -> Decimal:
    """
    Convert any value → Decimal, ukishindwa rudisha default (au D0).
    Inasaidia sana kwenye:
        amount = to_decimal(request.GET.get("amount"))
    """
    if default is None:
        default = D0
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return default


# ============================================================================
# ACADEMIC SESSION HELPERS
# ============================================================================
def get_current_session():
    """
    Rudisha AcademicSession yenye current=True au None.
    Tuna-import hapa ndani ili tuepuke circular import wakati Django
    inapoload models / migrations.
    """
    from apps.corecode.models import AcademicSession  # local import
    return AcademicSession.objects.filter(current=True).only("id", "name").first()


def filter_current_session(qs, field_name: str = "academic_session"):
    """
    Punguza queryset kwa current academic session.
    Mfano:
        qs = filter_current_session(
                ExpenseSheet.objects.select_related("budget_line")
             )
    Kama hakuna session ya current ⇒ tunarudisha qs.none()
    (hii inalazimisha admin kuweka current session kwanza).
    """
    cur = get_current_session()
    if not cur:
        return qs.none()
    return qs.filter(**{field_name: cur})


# ============================================================================
# PAGINATION HELPERS (per-page param)
# ============================================================================
def get_per_page(
    request: HttpRequest,
    param: str = "per",
    *,
    default: int = 40,
    allowed: Sequence[int] | None = None,
    max_per: int = 300,
) -> int:
    """
    Soma "per" kutoka GET na ihakikishe ipo kwenye range salama.
    - allowed: kama imetolewa, tumia list hiyo (mf [20, 40, 80, 120])
    - kama user ameweka value ya ajabu, tunarudi default.
    Mfano:
        per = get_per_page(request, allowed=[20, 40, 80, 120])
    """
    if allowed is None:
        allowed = [20, 40, 80, 120]
    raw = request.GET.get(param)
    if not raw:
        return default
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    if val <= 0:
        return default
    if val > max_per:
        val = max_per
    if allowed and val not in allowed:
        return default
    return val


# ============================================================================
# ORDERING HELPERS (kwa list views za ExpenseSheet & KitchenPurchaseSheet)
# ============================================================================
SHEET_ORDERING_CHOICES = {
    # key inatoka GET ?o=xxx / context["ordering"]
    # value ni tuple ya ("label human readable", ["-field1", "field2", ...])
    "newest": ("Mpya zaidi kwanza", ["-created", "-id"]),
    "oldest": ("Za zamani kwanza", ["created", "id"]),
    "date_desc": ("Tarehe mpya kwanza", ["-date", "-id"]),
    "date_asc": ("Tarehe ya zamani kwanza", ["date", "id"]),
    "amount_desc": ("Jumla kubwa kwanza", ["-total_cost", "-created"]),
    "amount_asc": ("Jumla ndogo kwanza", ["total_cost", "-created"]),
    "lines_desc": ("Mistari mingi kwanza", ["-lines_count", "-created"]),
    "lines_asc": ("Mistari michache kwanza", ["lines_count", "-created"]),
}

def resolve_sheet_ordering(
    request: HttpRequest,
    default_key: str = "newest",
) -> tuple[str, list[str]]:
    """
    Convert GET param `ordering` au `o` → (key, order_by_list).
    Inatumika vizuri kwa:
      • ExpenseSheet list view
      • KitchenPurchaseSheet list view
    Example use in view:
        key, order_fields = resolve_sheet_ordering(request)
        qs = qs.order_by(*order_fields)
        context["ordering"] = key
    """
    raw = request.GET.get("ordering") or request.GET.get("o") or default_key
    if raw not in SHEET_ORDERING_CHOICES:
        raw = default_key
    label, fields = SHEET_ORDERING_CHOICES[raw]
    return raw, list(fields)


# ============================================================================
# SMALL COLLECTION HELPERS
# ============================================================================
def first_or_none(iterable: Iterable):
    """
    Rudisha element ya kwanza ya iterable au None.
    Mfano:
        sheet = first_or_none(ExpenseSheet.objects.filter(...))
    """
    for x in iterable:
        return x
    return None


# ============================================================================
# ADDITIONAL HELPERS (kwa notifications au formatting – optional)
# ============================================================================
def format_currency(amount: Decimal | None, currency: str = "TZS") -> str:
    """
    Format Decimal kama currency string.
    Mfano: format_currency(Decimal("12345.67")) → "12,345.67 TZS"
    """
    if amount is None:
        amount = D0
    # Simple formatting – unaweza kuongeza thousands separator
    return f"{amount:,.2f} {currency}"


def notify_superusers_purchase(title: str, message: str, url: str = "") -> None:
    """
    Helper function ili kutuma notification kwa superusers.
    Ilitumiwa zamani kwenye model – sasa inaweza kuitwa kutoka views au mixins.
    """
    try:
        from .models import Notification
        from django.contrib.auth import get_user_model
    except Exception:
        return

    User = get_user_model()
    title = (title or "")[:255]
    url = (url or "")[:500]

    superusers = User.objects.filter(is_superuser=True)
    notifications = [
        Notification(user=user, title=title, message=message or "", url=url)
        for user in superusers
    ]
    try:
        if notifications:
            Notification.objects.bulk_create(notifications, ignore_conflicts=True)
    except Exception:
        pass