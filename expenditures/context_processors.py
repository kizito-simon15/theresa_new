# apps/expenditures/context_processors.py
from __future__ import annotations

from decimal import Decimal
from typing import Dict, Any, List, Tuple

from django.conf import settings

try:
    from .models import (
        ExpenseSheet,
        KitchenPurchaseSheet,
        SheetStatus,
        SeasonalProduct,
        ProcessedProduct,
        Notification,
    )
    from apps.corecode.models import AcademicSession
except Exception:  # During migrations / early import
    ExpenseSheet = None  # type: ignore
    KitchenPurchaseSheet = None  # type: ignore
    SheetStatus = None  # type: ignore
    SeasonalProduct = None  # type: ignore
    ProcessedProduct = None  # type: ignore
    Notification = None  # type: ignore
    AcademicSession = None  # type: ignore


# ─────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────
def _threshold() -> Decimal:
    """Stock threshold shared with LowStockMixin logic (settings override)."""
    from decimal import Decimal as _D

    default = _D("50")
    v = getattr(settings, "EXPENDITURES_MIN_STOCK", None)
    try:
        return _D(str(v)) if v is not None else default
    except Exception:
        return default


def _current_session_id() -> int | None:
    """
    Rudisha ID ya current AcademicSession kama ipo.
    Inasaidia kufilter approvals na my_sheets kwa mwaka husika.
    """
    if AcademicSession is None:  # type: ignore[name-defined]
        return None
    cur = AcademicSession.objects.filter(current=True).only("id").first()  # type: ignore[operator]
    return cur.id if cur else None


def _pending_expense() -> Tuple[int, List[Any]]:
    """
    Pending expense sheets (submitted) kwa current academic session tu.
    """
    if not ExpenseSheet or not SheetStatus:
        return 0, []

    sid = _current_session_id()

    qs = ExpenseSheet.objects.filter(status=SheetStatus.SUBMITTED)
    if sid is not None:
        qs = qs.filter(academic_session_id=sid)

    qs = qs.select_related("budget", "budget_line", "created_by").order_by(
        "-submitted_at", "-id"
    )
    return qs.count(), list(qs[:5])


def _pending_kitchen() -> Tuple[int, List[Any]]:
    """
    Pending kitchen sheets (submitted) kwa current academic session tu.
    """
    if not KitchenPurchaseSheet or not SheetStatus:
        return 0, []

    sid = _current_session_id()

    qs = KitchenPurchaseSheet.objects.filter(status=SheetStatus.SUBMITTED)
    if sid is not None:
        qs = qs.filter(academic_session_id=sid)

    qs = qs.select_related("budget", "created_by").order_by(
        "-submitted_at", "-date", "-id"
    )
    return qs.count(), list(qs[:5])


def _my_sheets(user) -> Dict[str, int]:
    """
    Quick counts kwa sheets za user aliye-login,
    zikiwa zimefungwa kwenye academic_session ya sasa.
    """
    if not user or not getattr(user, "is_authenticated", False) or not ExpenseSheet or not SheetStatus:
        return {"draft": 0, "submitted": 0, "rejected": 0}

    base = ExpenseSheet.objects.filter(created_by=user)
    sid = _current_session_id()
    if sid is not None:
        base = base.filter(academic_session_id=sid)

    return {
        "draft": base.filter(status=SheetStatus.DRAFT).count(),
        "submitted": base.filter(status=SheetStatus.SUBMITTED).count(),
        "rejected": base.filter(status=SheetStatus.REJECTED).count(),
    }


def _low_stock_snapshot() -> Dict[str, Any]:
    """
    Quick snapshot of low stock items for navbar badges.
    Hii ni overall stock (si per session), kwa sababu stock ni physical.
    """
    if not SeasonalProduct or not ProcessedProduct:
        return {
            "low_stock_raw_count": 0,
            "low_stock_processed_count": 0,
            "low_stock_total_count": 0,
            "low_stock_raw": [],
            "low_stock_processed": [],
        }

    thr = _threshold()

    raw_qs = (
        SeasonalProduct.objects.with_stats()
        .filter(kg_remaining__lt=thr)
        .order_by("name")[:5]
    )
    proc_qs = (
        ProcessedProduct.objects.with_stats()
        .filter(qty_balance__lt=thr)
        .order_by("name")[:5]
    )

    raw = list(raw_qs)
    proc = list(proc_qs)

    raw_count = raw_qs.count()
    proc_count = proc_qs.count()

    return {
        "low_stock_raw_count": raw_count,
        "low_stock_processed_count": proc_count,
        "low_stock_total_count": raw_count + proc_count,
        "low_stock_raw": raw,
        "low_stock_processed": proc,
    }


def _notifications(user) -> Tuple[int, List[Any]]:
    """
    Unread notifications za user husika (si za approvals).
    Hii ndiyo superuser / finance anaweza kutumia kusoma “kimenunuliwa nini”.
    """
    if not Notification or not user or not getattr(user, "is_authenticated", False):
        return 0, []

    qs = (
        Notification.objects.filter(user=user, is_read=False)
        .order_by("-timestamp")
    )
    return qs.count(), list(qs[:5])


# ─────────────────────────────────────────────────────────────
# Public context processor
# ─────────────────────────────────────────────────────────────
def approvals(request) -> Dict[str, Any]:
    """
    Expose "live" info for navbar / sidebar badges.

    Provided keys:
      • approvals_pending_count
      • approvals_pending                (latest submitted expense sheets — current session)
      • kitchen_approvals_pending_count
      • kitchen_approvals_pending       (current session)
      • approvals_total_count            (combined approvals)

      • my_sheets_draft_count            (current session)
      • my_sheets_submitted_count
      • my_sheets_rejected_count

      • low_stock_raw_count
      • low_stock_processed_count
      • low_stock_total_count
      • low_stock_raw                    (top few SeasonalProduct instances)
      • low_stock_processed              (top few ProcessedProduct instances)

      • notifications_unread_count       (unread Notification kwa user)
      • notifications_unread             (top few notifications)

      • expenditures_badge_total         (master badge kwa approvals + low stock)
    """
    user = getattr(request, "user", None)
    if not user or not getattr(user, "is_authenticated", False):
        # For anonymous users we avoid any DB hits
        return {
            "approvals_pending_count": 0,
            "approvals_pending": [],
            "kitchen_approvals_pending_count": 0,
            "kitchen_approvals_pending": [],
            "approvals_total_count": 0,
            "my_sheets_draft_count": 0,
            "my_sheets_submitted_count": 0,
            "my_sheets_rejected_count": 0,
            "low_stock_raw_count": 0,
            "low_stock_processed_count": 0,
            "low_stock_total_count": 0,
            "low_stock_raw": [],
            "low_stock_processed": [],
            "notifications_unread_count": 0,
            "notifications_unread": [],
            "expenditures_badge_total": 0,
        }

    exp_count, exp_items = _pending_expense()
    kit_count, kit_items = _pending_kitchen()
    my_counts = _my_sheets(user)
    low_stock = _low_stock_snapshot()
    notif_count, notif_items = _notifications(user)

    approvals_total = exp_count + kit_count
    badge_total = approvals_total + low_stock["low_stock_total_count"]

    return {
        "approvals_pending_count": exp_count,
        "approvals_pending": exp_items,
        "kitchen_approvals_pending_count": kit_count,
        "kitchen_approvals_pending": kit_items,
        "approvals_total_count": approvals_total,
        "my_sheets_draft_count": my_counts["draft"],
        "my_sheets_submitted_count": my_counts["submitted"],
        "my_sheets_rejected_count": my_counts["rejected"],
        **low_stock,
        "notifications_unread_count": notif_count,
        "notifications_unread": notif_items,
        "expenditures_badge_total": badge_total,
    }


# Back-compat alias if settings mistakenly uses this name
approvals_counts = approvals
