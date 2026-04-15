# -*- coding: utf-8 -*-
"""
apps/finance/utils.py – updated (Apr 2026)

Compact helpers for:
- PDF rendering
- current academic cycle
- natural ordering of sessions/installments
- invoice eligibility by PaymentPlan
- invoice/wallet/arrears helpers shared by views

Notes
-----
- WeasyPrint expects base_url as a string/URL. PathLike values are converted
  safely with os.fspath().
- PaymentPlan eligibility supports:
    * INST  -> one invoice per exact installment
    * HALF  -> one invoice per half of year
    * FULL  -> one invoice covers the full session
"""

from __future__ import annotations

import logging
import os
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from typing import Any

from django.conf import settings
from django.template.loader import get_template

from apps.corecode.models import AcademicSession, AcademicTerm, Installment
from apps.students.models import Student, StudentTermAssignment

from weasyprint import CSS, HTML

from .models import Invoice, PaymentPlan, Receipt, StudentAccount

logger = logging.getLogger(__name__)

DEC2 = Decimal("0.01")

__all__ = [
    "render_pdf",
    "_render_pdf",
    "_r2",
    "_installment_order",
    "current_cycle",
    "natural_position_maps",
    "_ordering_maps",
    "eligible_student_ids_for_invoice",
    "_student_wallet",
    "_invoice_cycle_key",
    "_previous_balance_before",
    "_previous_due_breakdown",
    "_receipt_invoice_snapshot",
]


# ───────────────────────── money helper ─────────────────────────

def _r2(v: Any) -> Decimal:
    try:
        return Decimal(v or 0).quantize(DEC2, ROUND_HALF_UP)
    except Exception:
        return Decimal("0.00")


# ───────────────────────── PDF rendering ─────────────────────────

def _render_pdf(
    template_path: str,
    context: dict[str, object],
    *,
    page_css: str | None = None,
    base_url: str | os.PathLike | None = None,
) -> bytes | None:
    """
    Render a Django template to PDF using WeasyPrint.

    Best practice:
    - pass request.build_absolute_uri("/") as base_url when available,
      so /static/... and /media/... resolve correctly.
    - filesystem paths are also supported.
    """
    html = get_template(template_path).render(context)
    css_text = "@page { size: A4; margin: 18mm 15mm 20mm; }"
    if page_css:
        css_text += f"\n{page_css}"

    resolved_base = (
        base_url
        or getattr(settings, "STATIC_ROOT", None)
        or getattr(settings, "BASE_DIR", None)
    )
    resolved_base = os.fspath(resolved_base) if resolved_base else None

    try:
        return HTML(string=html, base_url=resolved_base).write_pdf(
            stylesheets=[CSS(string=css_text)]
        )
    except Exception as exc:  # pragma: no cover
        logger.exception("PDF generation failed: %s", exc)
        return None


render_pdf = _render_pdf


# ───────────────────────── resolvers ─────────────────────────

def _resolve_session(key: AcademicSession | int | str | None) -> AcademicSession | None:
    if isinstance(key, AcademicSession):
        return key
    if key in (None, ""):
        return None
    obj = AcademicSession.objects.filter(pk=key).first()
    return obj or AcademicSession.objects.filter(name__iexact=str(key)).first()


def _resolve_term(key_or_obj: AcademicTerm | int | str | None) -> AcademicTerm | None:
    if isinstance(key_or_obj, AcademicTerm):
        return key_or_obj
    if key_or_obj in (None, ""):
        return AcademicTerm.objects.filter(current=True).first()
    obj = AcademicTerm.objects.filter(pk=key_or_obj).first()
    return obj or AcademicTerm.objects.filter(name__iexact=str(key_or_obj)).first()


def _resolve_installment(key: Installment | int | str | None) -> Installment | None:
    if isinstance(key, Installment):
        return key
    if key in (None, ""):
        return None
    obj = Installment.objects.filter(pk=key).first()
    return obj or Installment.objects.filter(name__iexact=str(key)).first()


def _resolve_student(key: Student | int | str | None) -> Student | None:
    if isinstance(key, Student):
        return key
    if key in (None, ""):
        return None
    return Student.objects.filter(pk=key).first()


# ───────────────────────── ordering helpers ─────────────────────────

@lru_cache(maxsize=1)
def _installment_order() -> list[int | str]:
    """
    Return stable natural order of installment PKs.

    Preference:
    sequence/order/position/index/sort -> name -> pk
    """
    fields = {f.name for f in Installment._meta.fields}
    ordered_by: list[str] = []

    for cand in ("sequence", "order", "position", "index", "sort"):
        if cand in fields:
            ordered_by.append(cand)
            break

    if "name" in fields:
        ordered_by.append("name")
    ordered_by.append("pk")

    return list(
        Installment.objects.all()
        .order_by(*ordered_by)
        .values_list("pk", flat=True)
    )


def current_cycle() -> tuple[AcademicSession | None, AcademicTerm | None, Installment | None]:
    return (
        AcademicSession.objects.filter(current=True).first(),
        AcademicTerm.objects.filter(current=True).first(),
        Installment.objects.filter(current=True).first(),
    )


def natural_position_maps() -> tuple[list[int | str], list[int | str], dict[str, int], dict[str, int]]:
    sess_ids: list[int | str] = list(
        AcademicSession.objects.order_by("id").values_list("id", flat=True)
    )
    inst_ids: list[int | str] = _installment_order()

    sess_pos = {str(sid): idx for idx, sid in enumerate(sess_ids)}
    inst_pos = {str(iid): idx for idx, iid in enumerate(inst_ids)}

    return sess_ids, inst_ids, sess_pos, inst_pos


_ordering_maps = natural_position_maps  # back-compat alias


def _safe_pos(pos_map: dict[str, int], key: Any, fallback: int = 999999) -> int:
    return int(pos_map.get(str(key), fallback))


# ───────────────────────── invoice/wallet helpers ─────────────────────────

def _invoice_expected(inv: Invoice) -> Decimal:
    """
    Current invoice's own expected amount.
    Does NOT include previous balance carry-forward.
    """
    if hasattr(inv, "expected_amount") and callable(inv.expected_amount):
        try:
            return _r2(inv.expected_amount())
        except Exception:
            pass

    for field in ("invoice_amount", "amount", "total", "total_amount", "expected", "expected_total"):
        if hasattr(inv, field):
            try:
                return _r2(getattr(inv, field) or 0)
            except Exception:
                continue

    return Decimal("0.00")


def _invoice_paid(inv: Invoice) -> Decimal:
    """
    Sum of all receipts attached to this invoice.
    """
    if hasattr(inv, "amount_paid") and callable(inv.amount_paid):
        try:
            return _r2(inv.amount_paid())
        except Exception:
            pass

    for field in ("paid_amount", "total_paid"):
        if hasattr(inv, field) and not callable(getattr(inv, field)):
            try:
                return _r2(getattr(inv, field) or 0)
            except Exception:
                continue

    try:
        return _r2(
            sum((Decimal(r.amount_paid or 0) for r in inv.receipts.all()), Decimal("0.00"))
        )
    except Exception:
        pass

    try:
        return _r2(
            sum(
                (
                    Decimal(r.amount_paid or 0)
                    for r in Receipt.objects.filter(invoice=inv)
                ),
                Decimal("0.00"),
            )
        )
    except Exception:
        return Decimal("0.00")


def _invoice_balance(inv: Invoice) -> Decimal:
    """
    Raw invoice balance:
        expected - paid

    Can be negative if overpaid.
    """
    return _r2(_invoice_expected(inv) - _invoice_paid(inv))


def _student_wallet(student: Student | int | str | None) -> Decimal:
    student_obj = _resolve_student(student)
    if not student_obj:
        return Decimal("0.00")

    acc = StudentAccount.objects.filter(student=student_obj).first()
    if not acc:
        return Decimal("0.00")

    bal = _r2(getattr(acc, "credit_balance", 0) or 0)
    return bal if bal > 0 else Decimal("0.00")


def _invoice_cycle_key(inv: Invoice) -> tuple[int, int, int]:
    """
    Natural ordering key for an invoice using session + installment + pk.
    """
    _, _, sess_pos, inst_pos = natural_position_maps()
    return (
        _safe_pos(sess_pos, getattr(inv, "session_id", None)),
        _safe_pos(inst_pos, getattr(inv, "installment_id", None)),
        int(getattr(inv, "pk", 0) or 0),
    )


def _target_cycle_key(session_id: Any, installment_id: Any) -> tuple[int, int]:
    _, _, sess_pos, inst_pos = natural_position_maps()
    return (
        _safe_pos(sess_pos, session_id),
        _safe_pos(inst_pos, installment_id),
    )


def _previous_balance_before(
    student: Student | int | str | None,
    session_id: Any,
    installment_id: Any,
) -> Decimal:
    """
    Previous outstanding BEFORE target cycle.

    Uses InvoiceAllocator as source of truth, imported lazily to avoid
    circular imports because services.py already imports this utils module.
    """
    student_obj = _resolve_student(student)
    if not student_obj or not session_id or not installment_id:
        return Decimal("0.00")

    try:
        from .services import InvoiceAllocator  # lazy import to avoid circular import
        return _r2(
            InvoiceAllocator(student_obj).previous_outstanding(
                session_id=session_id,
                installment_id=installment_id,
            )
        )
    except Exception:
        logger.exception(
            "Failed previous balance calc for student=%s session=%s installment=%s",
            getattr(student_obj, "pk", None),
            session_id,
            installment_id,
        )
        return Decimal("0.00")


def _previous_due_breakdown(
    student: Student | int | str | None,
    session_id: Any,
    installment_id: Any,
) -> tuple[Decimal, Decimal]:
    """
    Return:
      (same_session_previous_installments_due, previous_sessions_due)

    using natural session/installment ordering.
    """
    student_obj = _resolve_student(student)
    if not student_obj or not session_id or not installment_id:
        return Decimal("0.00"), Decimal("0.00")

    same_session_due = Decimal("0.00")
    other_sessions_due = Decimal("0.00")
    target_key = _target_cycle_key(session_id, installment_id)

    qs = (
        Invoice.objects.filter(student=student_obj)
        .select_related("session", "installment")
        .prefetch_related("receipts")
    )

    for inv in qs:
        inv_key = _invoice_cycle_key(inv)[:2]
        if inv_key >= target_key:
            continue

        bal = _r2(_invoice_balance(inv))
        if bal <= 0:
            continue

        if getattr(inv, "session_id", None) == session_id:
            same_session_due += bal
        else:
            other_sessions_due += bal

    return _r2(same_session_due), _r2(other_sessions_due)


def _receipt_invoice_snapshot(inv: Invoice) -> dict[str, Any]:
    """
    Unified invoice snapshot for receipt create/update pages.
    """
    this_expected = _r2(_invoice_expected(inv))
    this_paid = _r2(_invoice_paid(inv))
    this_balance_raw = _r2(_invoice_balance(inv))
    this_due = _r2(max(Decimal("0.00"), this_balance_raw))

    prev_same, prev_other = _previous_due_breakdown(
        getattr(inv, "student", None),
        getattr(inv, "session_id", None),
        getattr(inv, "installment_id", None),
    )
    previous_due = _r2(prev_same + prev_other)

    return {
        "invoice": inv,
        "expected": this_expected,
        "total_paid": this_paid,
        "balance": this_balance_raw,
        "current_due": this_due,
        "previous_due": previous_due,
        "previous_due_same_session": prev_same,
        "previous_due_other_sessions": prev_other,
        "total_due": _r2(previous_due + this_due),
        "wallet_credit": _student_wallet(getattr(inv, "student", None)),
    }


# ───────────────────────── payment plan helpers ─────────────────────────

def _normalise_plan(value) -> str:
    """
    Normalize PaymentPlan-ish values to one of:
    FULL | HALF | INST
    """
    if hasattr(value, "value"):  # TextChoices member
        value = value.value

    s = str(value or "").strip().upper()

    if s in {"FULL", "FULL_YEAR", "YEAR", str(getattr(PaymentPlan, "FULL_YEAR", ""))}:
        return "FULL"
    if s in {"HALF", "HALF_YEAR", str(getattr(PaymentPlan, "HALF_YEAR", ""))}:
        return "HALF"
    if s in {"INST", "INSTALLMENT", "INSTALLMENTS", str(getattr(PaymentPlan, "INSTALLMENT", ""))}:
        return "INST"

    return "INST"


# ───────────────────────── invoice eligibility ─────────────────────────

def eligible_student_ids_for_invoice(
    session_id: int | str | None,
    installment_id: int | str | None,
    *,
    term_obj: AcademicTerm | int | str | None = None,
) -> list[int]:
    """
    Return student IDs eligible for an invoice in (session, installment),
    respecting PaymentPlan:

    FULL:
        existing FULL invoice in session blocks all installments in that session
    HALF:
        existing HALF invoice blocks installments in the same half
    INST:
        existing INST invoice blocks only the same installment
    """
    session = _resolve_session(session_id)
    term = _resolve_term(term_obj) or AcademicTerm.objects.filter(current=True).first()
    inst = _resolve_installment(installment_id)

    if not term:
        return []

    if not session:
        return list(
            StudentTermAssignment.objects.filter(academic_term=term)
            .values_list("student_id", flat=True)
        )

    reg_ids = list(
        StudentTermAssignment.objects.filter(
            academic_session=session,
            academic_term=term,
        ).values_list("student_id", flat=True)
    )
    if not reg_ids:
        return []

    order = _installment_order()
    if not order or not inst or inst.pk not in order:
        return reg_ids

    i_pos = {str(pk): idx for idx, pk in enumerate(order)}
    target_idx = i_pos[str(inst.pk)]

    half_cut = max(1, (len(order) + 1) // 2)
    target_is_first_half = target_idx < half_cut

    existing = (
        Invoice.objects.filter(session=session, student_id__in=reg_ids)
        .values("student_id", "payment_plan", "installment_id")
    )

    exclude: set[int] = set()

    for row in existing:
        sid = row["student_id"]
        plan = _normalise_plan(row["payment_plan"])

        if plan == "FULL":
            exclude.add(sid)
            continue

        if plan == "HALF":
            row_idx = i_pos.get(str(row["installment_id"]))
            if row_idx is None:
                continue
            row_is_first_half = row_idx < half_cut
            if row_is_first_half == target_is_first_half:
                exclude.add(sid)
            continue

        # INST
        if str(row["installment_id"]) == str(inst.pk):
            exclude.add(sid)

    return [sid for sid in reg_ids if sid not in exclude]