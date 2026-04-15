# -*- coding: utf-8 -*-
"""
apps/finance/forms.py – updated (Apr 2026, Fix A)

Goals
-----
- Robust finance forms aligned with current finance models/views.
- Friendly Tanzania-style money parsing:
    "TZS 1,200,000", "1 200 000", "1,200,000.50"
- Safe querysets even if Student/Staff schema differs slightly.
- Invoice form supports:
    * current session/installment defaults
    * school fees filtered by session
    * wallet preview
    * previous balance preview/carry-forward
    * duplicate invoice protection
- Receipt form supports:
    * attached-invoice mode
    * overpayment allowed (model splits excess to wallet)
    * optional cover_prev flag for routing logic in views/services
- AdvanceReceipt form supports wallet topup entry.
- Salary invoice + inline deductions.
- Backward compatibility for existing view imports:
    UniformFormSet, InvoiceReceiptFormSet, StudentUniformForm, etc.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from django import forms
from django.core.exceptions import FieldError, ValidationError
from django.db.models import Sum
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.utils import timezone

from apps.corecode.models import AcademicSession, AcademicTerm, Installment, StudentClass
from apps.staffs.models import Staff
from apps.students.models import Student

from .models import (
    AdvanceReceipt,
    Budget,
    Deduction,
    Invoice,
    PaymentPlan,
    Receipt,
    SalaryInvoice,
    SchoolFees,
    StudentAccount,
    StudentUniform,
    Uniform,
    UniformType,
)

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────
# Widget helpers
# ─────────────────────────────────────────────────────────────
BASE_INPUT = "form-control"
BASE_SELECT = "form-select"
BASE_TEXTAREA = "form-control"


def ui(cls: str, **extra: Any) -> dict[str, str]:
    attrs = {"class": cls}
    attrs.update({k: str(v) for k, v in extra.items()})
    return attrs


# ─────────────────────────────────────────────────────────────
# Decimal sanitizer
# ─────────────────────────────────────────────────────────────
_CCY_RE = re.compile(r"(tzs|tsh|t\.sh|/=)", re.IGNORECASE)
_SEP_RE = re.compile(r"[,\s]")


def sanitize_decimal(value: Any, *, allow_zero: bool = False, max_digits: int | None = None) -> Decimal:
    """
    Convert currency-like user input into Decimal:
    "TZS 1,234,500.50" -> Decimal("1234500.50")
    """
    s = "" if value is None else str(value).strip()
    s = _CCY_RE.sub("", s)
    s = _SEP_RE.sub("", s)

    if s == "":
        raise ValidationError("Enter a valid number.")

    try:
        dec = Decimal(s)
    except (InvalidOperation, ValueError):
        raise ValidationError("Enter a valid number.")

    if (not allow_zero and dec <= 0) or (allow_zero and dec < 0):
        raise ValidationError(
            "Amount must be positive." if not allow_zero else "Amount cannot be negative."
        )

    dec = dec.quantize(Decimal("0.01"))

    if max_digits is not None:
        raw = str(dec).replace(".", "").replace("-", "")
        if len(raw) > max_digits:
            raise ValidationError("Number is too large.")

    return dec


def sanitize_int_money(value: Any, *, allow_zero: bool = False, max_digits: int | None = None) -> int:
    dec = sanitize_decimal(value, allow_zero=allow_zero, max_digits=max_digits)
    if dec != dec.to_integral_value():
        raise ValidationError("Enter a whole number.")
    return int(dec)


# ─────────────────────────────────────────────────────────────
# Safe querysets
# ─────────────────────────────────────────────────────────────
def safe_student_queryset():
    qs = Student.objects.all()
    try:
        qs = Student.objects.filter(current_status="active", completed=False)
    except FieldError:
        try:
            qs = Student.objects.filter(is_active=True)
        except FieldError:
            qs = Student.objects.all()
    return qs.order_by("surname", "firstname")


def safe_staff_queryset():
    qs = Staff.objects.all()
    try:
        qs = Staff.objects.filter(current_status="active")
    except FieldError:
        try:
            qs = Staff.objects.filter(is_active=True)
        except FieldError:
            qs = Staff.objects.all()
    return qs.order_by("surname", "firstname")


# ─────────────────────────────────────────────────────────────
# Optional utils bridge
# ─────────────────────────────────────────────────────────────
def eligible_ids_for_invoice_safe(session_id: int, installment_id: int, term_obj=None) -> set[int]:
    try:
        from .utils import eligible_student_ids_for_invoice  # type: ignore
        ids = eligible_student_ids_for_invoice(session_id, installment_id, term_obj=term_obj)
        return set(int(x) for x in (ids or []))
    except Exception:
        return set()


def previous_balance_for_target_safe(
    student: Student | None,
    session: AcademicSession | None,
    installment: Installment | None,
) -> Decimal:
    """
    Compute arrears BEFORE the target (session, installment) for this student.

    Source of truth:
    InvoiceAllocator.previous_outstanding(...)
    """
    if not (student and session and installment):
        return Decimal("0.00")

    try:
        from .services import InvoiceAllocator  # lazy import to avoid accidental cycles
        prev = InvoiceAllocator(student).previous_outstanding(
            session_id=session.id,
            installment_id=installment.id,
        )
        return Decimal(prev or 0).quantize(Decimal("0.01"))
    except Exception:
        logger.exception(
            "Failed computing previous balance for student=%s session=%s installment=%s",
            getattr(student, "pk", None),
            getattr(session, "pk", None),
            getattr(installment, "pk", None),
        )
        return Decimal("0.00")


# ─────────────────────────────────────────────────────────────
# 1) Budget
# ─────────────────────────────────────────────────────────────
class BudgetForm(forms.ModelForm):
    class Meta:
        model = Budget
        fields = ("name", "category", "session", "allocated_amount")
        widgets = {
            "name": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="e.g. ICT Supplies 2026")),
            "category": forms.Select(attrs=ui(BASE_SELECT)),
            "session": forms.Select(attrs=ui(BASE_SELECT)),
            "allocated_amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
        }

    def clean_allocated_amount(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("allocated_amount"), ""),
            allow_zero=False,
            max_digits=14,
        )


# ─────────────────────────────────────────────────────────────
# 2) School Fees
# ─────────────────────────────────────────────────────────────
class SchoolFeesForm(forms.ModelForm):
    class Meta:
        model = SchoolFees
        fields = ("session", "category", "annual_amount")
        widgets = {
            "session": forms.Select(attrs=ui(BASE_SELECT)),
            "category": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="Boarding / Day / Hostel")),
            "annual_amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="numeric")),
        }

    def clean_category(self):
        cat = (self.cleaned_data.get("category") or "").strip()
        if not cat:
            raise ValidationError("Category is required.")
        if len(cat) > 50:
            raise ValidationError("Category too long.")
        return cat

    def clean_annual_amount(self):
        return sanitize_int_money(
            self.data.get(self.add_prefix("annual_amount"), ""),
            allow_zero=False,
            max_digits=14,
        )

    def clean(self):
        cd = super().clean()
        sess = cd.get("session")
        cat = cd.get("category")

        if sess and cat:
            exists = (
                SchoolFees.objects.filter(session=sess, category__iexact=cat)
                .exclude(pk=self.instance.pk)
                .exists()
            )
            if exists:
                raise ValidationError("A row for this session + category already exists.")
        return cd


# ─────────────────────────────────────────────────────────────
# 3) Salary Invoice + Deductions
# ─────────────────────────────────────────────────────────────
class SalaryInvoiceForm(forms.ModelForm):
    class Meta:
        model = SalaryInvoice
        fields = (
            "budget",
            "staff",
            "month",
            "basic_salary",
            "special_allowance",
            "allowance",
            "paye_amount",
            "remarks",
        )
        widgets = {
            "budget": forms.Select(attrs=ui(BASE_SELECT)),
            "staff": forms.Select(attrs=ui(BASE_SELECT)),
            "month": forms.DateInput(attrs=ui(BASE_INPUT, type="date")),
            "basic_salary": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "special_allowance": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "allowance": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "paye_amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "remarks": forms.Textarea(attrs=ui(BASE_TEXTAREA, rows="3")),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        cur_sess = AcademicSession.objects.filter(current=True).first()
        if cur_sess:
            self.fields["budget"].queryset = Budget.objects.filter(session=cur_sess).order_by("name")
        else:
            self.fields["budget"].queryset = Budget.objects.order_by("name")

        self.fields["staff"].queryset = safe_staff_queryset()

        # basic + special allowance come from Staff profile
        self.fields["basic_salary"].widget.attrs["readonly"] = "readonly"
        self.fields["special_allowance"].widget.attrs["readonly"] = "readonly"

        self.fields["basic_salary"].help_text = "Loaded automatically from selected staff."
        self.fields["special_allowance"].help_text = "Loaded automatically from selected staff."

        staff_obj = self._selected_staff()

        # For first render, prefill from Staff so even without JS the form is correct
        if staff_obj:
            self.initial["basic_salary"] = staff_obj.salary or 0
            self.initial["special_allowance"] = staff_obj.special_allowance or 0
        elif self.instance.pk:
            # fallback while editing old data if staff resolution fails
            self.initial.setdefault("basic_salary", self.instance.basic_salary or 0)
            self.initial.setdefault("special_allowance", self.instance.special_allowance or 0)

    def _selected_staff(self) -> Staff | None:
        """
        Resolve staff from bound POST data, instance, or initial.
        """
        staff_id = None

        if self.is_bound:
            staff_id = self.data.get(self.add_prefix("staff"))
        elif self.instance.pk and self.instance.staff_id:
            staff_id = self.instance.staff_id
        else:
            staff_id = self.initial.get("staff")

        if not staff_id:
            return None

        try:
            return self.fields["staff"].queryset.filter(pk=staff_id).first()
        except Exception:
            return Staff.objects.filter(pk=staff_id).first()

    def clean_month(self):
        m = self.cleaned_data.get("month")
        return m.replace(day=1) if m else m

    def clean_basic_salary(self):
        """
        Always source from Staff.salary, not from user input.
        """
        staff = self._selected_staff()
        if not staff:
            raise ValidationError("Select staff first.")

        salary = Decimal(getattr(staff, "salary", 0) or 0)
        if salary <= 0:
            raise ValidationError("Selected staff has no valid basic salary configured.")

        return salary.quantize(Decimal("0.01"))

    def clean_special_allowance(self):
        """
        Always source from Staff.special_allowance, not from user input.
        """
        staff = self._selected_staff()
        if not staff:
            return Decimal("0.00")

        special = Decimal(getattr(staff, "special_allowance", 0) or 0)
        if special < 0:
            raise ValidationError("Staff special allowance cannot be negative.")

        return special.quantize(Decimal("0.01"))

    def clean_allowance(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("allowance"), "0"),
            allow_zero=True,
            max_digits=16,
        )

    def clean_paye_amount(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("paye_amount"), "0"),
            allow_zero=True,
            max_digits=16,
        )

    def clean(self):
        cleaned = super().clean()
        staff = cleaned.get("staff") or self._selected_staff()

        if not staff:
            self.add_error("staff", "Staff is required.")
            return cleaned

        if getattr(staff, "current_status", None) not in (None, "", "active"):
            self.add_error("staff", "Only active staff can be used for salary slips.")

        salary = Decimal(getattr(staff, "salary", 0) or 0)
        if salary <= 0:
            self.add_error("staff", "Selected staff has no salary configured in Staff profile.")

        # Force cleaned values from Staff again for safety
        cleaned["basic_salary"] = Decimal(getattr(staff, "salary", 0) or 0).quantize(Decimal("0.01"))
        cleaned["special_allowance"] = Decimal(
            getattr(staff, "special_allowance", 0) or 0
        ).quantize(Decimal("0.01"))

        return cleaned



class DeductionForm(forms.ModelForm):
    class Meta:
        model = Deduction
        fields = ("reason", "amount")
        widgets = {
            "reason": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="Reason (e.g. Loan, Fine, Advance)")),
            "amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
        }

    def clean_reason(self):
        reason = (self.cleaned_data.get("reason") or "").strip()
        if not reason:
            raise ValidationError("Reason is required.")
        if len(reason) > 200:
            raise ValidationError("Reason too long.")
        return reason

    def clean_amount(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("amount"), ""),
            allow_zero=False,
            max_digits=16,
        )


class _DeductionFS(BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen: set[str] = set()

        for form in self.forms:
            if not getattr(form, "cleaned_data", None):
                continue
            if form.cleaned_data.get("DELETE"):
                continue

            reason = (form.cleaned_data.get("reason") or "").strip().lower()
            if reason:
                if reason in seen:
                    raise ValidationError("Duplicate deduction reason in this salary invoice.")
                seen.add(reason)


DeductionFormSet = inlineformset_factory(
    SalaryInvoice,
    Deduction,
    form=DeductionForm,
    formset=_DeductionFS,
    extra=1,
    can_delete=True,
    min_num=0,
    validate_min=False,
)


# ─────────────────────────────────────────────────────────────
# 4) Invoice
# FIX A:
# - add readonly previous balance preview
# - compute via InvoiceAllocator.previous_outstanding(...)
# - persist to instance.balance_from_previous_install on save
# ─────────────────────────────────────────────────────────────
class InvoiceForm(forms.ModelForm):
    balance_from_previous_install = forms.DecimalField(
        label="Previous balance",
        required=False,
        disabled=True,
        decimal_places=2,
        max_digits=12,
        widget=forms.NumberInput(attrs=ui(BASE_INPUT, readonly="readonly")),
    )

    student_wallet_credit = forms.DecimalField(
        label="Wallet credit",
        required=False,
        disabled=True,
        decimal_places=2,
        max_digits=12,
        widget=forms.NumberInput(attrs=ui(BASE_INPUT, readonly="readonly")),
    )

    class Meta:
        model = Invoice
        fields = (
            "student",
            "session",
            "installment",
            "school_fees",
            "payment_plan",
            "invoice_amount",
            "due_date",
            "notes",
            "status",
        )
        widgets = {
            "student": forms.Select(attrs=ui(BASE_SELECT)),
            "session": forms.Select(attrs=ui(BASE_SELECT)),
            "installment": forms.Select(attrs=ui(BASE_SELECT)),
            "school_fees": forms.Select(attrs=ui(BASE_SELECT)),
            "payment_plan": forms.Select(attrs=ui(BASE_SELECT)),
            "invoice_amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "due_date": forms.DateInput(attrs=ui(BASE_INPUT, type="date")),
            "notes": forms.Textarea(attrs=ui(BASE_TEXTAREA, rows="3")),
            "status": forms.Select(attrs=ui(BASE_SELECT)),
        }

    def __init__(self, *args, request=None, **kwargs):
        self.request = request or kwargs.pop("request", None)
        self._computed_previous_balance = Decimal("0.00")
        super().__init__(*args, **kwargs)

        self.fields["student"].queryset = safe_student_queryset()
        self.fields["session"].queryset = AcademicSession.objects.order_by("-id")
        self.fields["installment"].queryset = Installment.objects.order_by("id")
        self.fields["payment_plan"].initial = PaymentPlan.INSTALLMENT

        cur_sess = AcademicSession.objects.filter(current=True).first()
        cur_inst = Installment.objects.filter(current=True).first()

        if cur_sess and not (
            self.data.get("session") or self.initial.get("session") or self.instance.session_id
        ):
            self.fields["session"].initial = cur_sess
            if self.request and not getattr(self.request.user, "is_superuser", False):
                self.fields["session"].queryset = AcademicSession.objects.filter(pk=cur_sess.pk)

        if cur_inst and not (
            self.data.get("installment") or self.initial.get("installment") or self.instance.installment_id
        ):
            self.fields["installment"].initial = cur_inst

        sess_id = (
            self.data.get("session")
            or (self.instance.session_id if self.instance.pk else None)
            or (cur_sess.id if cur_sess else None)
        )
        if sess_id:
            self.fields["school_fees"].queryset = SchoolFees.objects.filter(session_id=sess_id).order_by("category")
        else:
            self.fields["school_fees"].queryset = SchoolFees.objects.none()

        if not self.instance.pk and not self.data.get("due_date"):
            self.fields["due_date"].initial = timezone.localdate() + timedelta(days=30)

        self.fields["status"].required = False
        self.fields["status"].disabled = True
        self.fields["status"].initial = getattr(self.instance, "status", None) or "active"

        # wallet preview
        student_id = self.data.get("student") or self.instance.student_id
        wallet = Decimal("0.00")
        if student_id:
            acc = StudentAccount.objects.filter(student_id=student_id).first()
            if acc:
                wallet = Decimal(acc.credit_balance or 0).quantize(Decimal("0.01"))
        self.fields["student_wallet_credit"].initial = wallet

        # eligible student restriction
        try:
            sid = int(
                self.data.get("session")
                or self.instance.session_id
                or (cur_sess.id if cur_sess else 0)
                or 0
            )
            iid = int(
                self.data.get("installment")
                or self.instance.installment_id
                or (cur_inst.id if cur_inst else 0)
                or 0
            )
            if sid and iid:
                cur_term = AcademicTerm.objects.filter(current=True).first()
                eligible = eligible_ids_for_invoice_safe(sid, iid, term_obj=cur_term)

                # allow current student while editing
                if self.instance.pk and self.instance.student_id:
                    eligible.add(int(self.instance.student_id))

                if eligible:
                    self.fields["student"].queryset = self.fields["student"].queryset.filter(id__in=eligible)
        except Exception:
            pass

        # previous balance preview
        self._refresh_previous_balance_initial(cur_sess=cur_sess, cur_inst=cur_inst)

    def _resolve_student_session_installment(
        self,
        *,
        cur_sess: AcademicSession | None = None,
        cur_inst: Installment | None = None,
    ) -> tuple[Student | None, AcademicSession | None, Installment | None]:
        student_obj = None
        session_obj = None
        installment_obj = None

        student_id = self.data.get("student") or self.instance.student_id
        session_id = self.data.get("session") or self.instance.session_id or (cur_sess.id if cur_sess else None)
        installment_id = self.data.get("installment") or self.instance.installment_id or (cur_inst.id if cur_inst else None)

        if student_id:
            try:
                student_obj = Student.objects.filter(pk=student_id).first()
            except Exception:
                student_obj = None

        if session_id:
            try:
                session_obj = AcademicSession.objects.filter(pk=session_id).first()
            except Exception:
                session_obj = None

        if installment_id:
            try:
                installment_obj = Installment.objects.filter(pk=installment_id).first()
            except Exception:
                installment_obj = None

        return student_obj, session_obj, installment_obj

    def _refresh_previous_balance_initial(
        self,
        *,
        cur_sess: AcademicSession | None = None,
        cur_inst: Installment | None = None,
    ) -> None:
        student_obj, session_obj, installment_obj = self._resolve_student_session_installment(
            cur_sess=cur_sess,
            cur_inst=cur_inst,
        )

        prev = previous_balance_for_target_safe(student_obj, session_obj, installment_obj)

        # fallback to stored value while editing if current inputs are incomplete
        if not prev and self.instance.pk:
            prev = Decimal(getattr(self.instance, "balance_from_previous_install", 0) or 0).quantize(Decimal("0.01"))

        self._computed_previous_balance = prev
        self.fields["balance_from_previous_install"].initial = prev

    def clean_invoice_amount(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("invoice_amount"), ""),
            allow_zero=False,
            max_digits=16,
        )

    def clean(self):
        cd = super().clean()

        student = cd.get("student")
        session = cd.get("session")
        installment = cd.get("installment")
        school_fees = cd.get("school_fees")
        amount = cd.get("invoice_amount")
        due_date = cd.get("due_date")

        required = (
            "student",
            "session",
            "installment",
            "school_fees",
            "payment_plan",
            "invoice_amount",
            "due_date",
        )
        for field_name in required:
            if not cd.get(field_name) and field_name in self.fields:
                self.add_error(field_name, "This field is required.")

        # always recompute preview when enough context exists
        prev = previous_balance_for_target_safe(student, session, installment)
        self._computed_previous_balance = prev
        cd["balance_from_previous_install"] = prev

        if self.errors:
            return cd

        if school_fees and session and school_fees.session_id != session.id:
            self.add_error("school_fees", "Selected school fees do not belong to the chosen session.")

        if student and session and installment:
            exists = (
                Invoice.objects.filter(student=student, session=session, installment=installment)
                .exclude(pk=self.instance.pk or 0)
                .exists()
            )
            if exists:
                msg = "An invoice for this student, session and installment already exists."
                self.add_error("installment", msg)
                self.add_error(None, msg)

        if student and session and school_fees and amount:
            total_existing = (
                Invoice.objects.filter(student=student, session=session, school_fees=school_fees)
                .exclude(pk=self.instance.pk or 0)
                .aggregate(t=Sum("invoice_amount"))["t"]
                or Decimal("0.00")
            )
            annual = Decimal(school_fees.annual_amount or 0)
            remaining = annual - Decimal(total_existing)
            if remaining >= 0 and amount > remaining:
                self.add_error(
                    "invoice_amount",
                    f"Amount exceeds remaining for this category. Remaining: {remaining:.2f} TZS.",
                )

        if due_date and due_date < timezone.localdate():
            self.add_error("due_date", "Due date is in the past.")

        return cd

    def save(self, commit=True):
        if not getattr(self.instance, "status", None):
            self.instance.status = "active"

        # persist computed previous balance into model field
        prev = getattr(self, "_computed_previous_balance", None)
        if prev is None:
            prev = previous_balance_for_target_safe(
                getattr(self.instance, "student", None),
                getattr(self.instance, "session", None),
                getattr(self.instance, "installment", None),
            )

        self.instance.balance_from_previous_install = Decimal(prev or 0).quantize(Decimal("0.01"))

        return super().save(commit=commit)


# ─────────────────────────────────────────────────────────────
# 5) Receipt
# ─────────────────────────────────────────────────────────────
class ReceiptForm(forms.ModelForm):
    HARD_CAP = Decimal("999999999.99")

    cover_prev = forms.BooleanField(
        required=False,
        label="Also cover previous balances",
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )

    class Meta:
        model = Receipt
        fields = (
            "invoice",
            "amount_paid",
            "date_paid",
            "payment_method",
            "transaction_reference",
            "comment",
        )
        widgets = {
            "invoice": forms.Select(attrs=ui(BASE_SELECT)),
            "amount_paid": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "date_paid": forms.DateInput(attrs=ui(BASE_INPUT, type="date")),
            "payment_method": forms.Select(attrs=ui(BASE_SELECT)),
            "transaction_reference": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="Bank / M-Pesa ref.")),
            "comment": forms.Textarea(attrs=ui(BASE_TEXTAREA, rows="3")),
        }

    def __init__(self, *args, invoice: Invoice | None = None, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._invoice = invoice
        self._request = request

        if self._invoice:
            self.fields["invoice"].initial = self._invoice.pk
            self.fields["invoice"].widget = forms.HiddenInput()
        else:
            self.fields["invoice"].queryset = (
                Invoice.objects.select_related("student")
                .order_by("student__surname", "student__firstname", "-created_at")
            )

        if not self.instance.pk:
            self.fields["payment_method"].initial = "CASH"
            self.fields["date_paid"].initial = timezone.localdate()

        if self._request and self._request.GET.get("cover_prev") in ("1", "true", "on"):
            self.fields["cover_prev"].initial = True

    def clean_amount_paid(self):
        amt = sanitize_decimal(
            self.data.get(self.add_prefix("amount_paid"), ""),
            allow_zero=False,
            max_digits=16,
        )
        if amt > self.HARD_CAP:
            raise ValidationError("Amount exceeds hard cap.")
        return amt

    def clean_date_paid(self):
        dp = self.cleaned_data.get("date_paid")
        if dp and dp > timezone.localdate():
            raise ValidationError("Cannot be in the future.")
        return dp

    def clean(self):
        cd = super().clean()
        inv = cd.get("invoice") or self._invoice
        method = cd.get("payment_method")

        if not inv:
            self.add_error("invoice", "Invoice is required.")

        if method == "CREDIT" and not inv:
            self.add_error("invoice", "Credit receipt must be attached to an invoice.")

        if inv and not self.instance.pk and method != "CREDIT":
            try:
                if inv.balance() <= 0:
                    self.add_error("invoice", "Invoice is already settled. Use Wallet topup instead.")
            except Exception:
                pass

        return cd


# ─────────────────────────────────────────────────────────────
# 6) Advance Receipt (Wallet topup)
# ─────────────────────────────────────────────────────────────
class AdvanceReceiptForm(forms.ModelForm):
    class Meta:
        model = AdvanceReceipt
        fields = (
            "student",
            "amount_received",
            "date_received",
            "payment_method",
            "transaction_ref",
            "comment",
        )
        widgets = {
            "student": forms.Select(attrs=ui(BASE_SELECT)),
            "amount_received": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
            "date_received": forms.DateInput(attrs=ui(BASE_INPUT, type="date")),
            "payment_method": forms.Select(attrs=ui(BASE_SELECT)),
            "transaction_ref": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="Bank / M-Pesa ref.")),
            "comment": forms.Textarea(attrs=ui(BASE_TEXTAREA, rows="3")),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = safe_student_queryset()
        if not self.instance.pk and not self.data.get("date_received"):
            self.fields["date_received"].initial = timezone.localdate()
        if not self.instance.pk and not self.data.get("payment_method"):
            self.fields["payment_method"].initial = "CASH"

    def clean_amount_received(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("amount_received"), ""),
            allow_zero=False,
            max_digits=16,
        )

    def clean_date_received(self):
        d = self.cleaned_data.get("date_received")
        if d and d > timezone.localdate():
            raise ValidationError("Cannot be in the future.")
        return d

    def clean_payment_method(self):
        method = self.cleaned_data.get("payment_method")
        if method == "CREDIT":
            raise ValidationError("Wallet topup cannot use CREDIT as a payment method.")
        return method


# ─────────────────────────────────────────────────────────────
# 7) Uniforms
# ─────────────────────────────────────────────────────────────
class UniformTypeForm(forms.ModelForm):
    class Meta:
        model = UniformType
        fields = ("name", "price")
        widgets = {
            "name": forms.TextInput(attrs=ui(BASE_INPUT, placeholder="e.g. Shirt, Skirt, Sweater")),
            "price": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise ValidationError("Name is required.")
        if UniformType.objects.filter(name__iexact=name).exclude(pk=self.instance.pk).exists():
            raise ValidationError("Duplicate name.")
        return name

    def clean_price(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("price"), ""),
            allow_zero=True,
            max_digits=16,
        )


class UniformForm(forms.ModelForm):
    class Meta:
        model = Uniform
        fields = ("student", "student_class", "uniform_type", "quantity")
        widgets = {
            "student": forms.Select(attrs=ui(BASE_SELECT)),
            "student_class": forms.Select(attrs=ui(BASE_SELECT)),
            "uniform_type": forms.Select(attrs=ui(BASE_SELECT)),
            "quantity": forms.NumberInput(attrs=ui(BASE_INPUT, min="1", step="1")),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["student"].queryset = safe_student_queryset()
        self.fields["student_class"].queryset = StudentClass.objects.order_by("name")
        self.fields["uniform_type"].queryset = UniformType.objects.order_by("name")

    def clean_quantity(self):
        q = self.cleaned_data.get("quantity")
        if q is None or q <= 0:
            raise ValidationError("Quantity must be positive.")
        return q


class StudentUniformForm(forms.ModelForm):
    class Meta:
        model = StudentUniform
        fields = ("amount",)
        widgets = {
            "amount": forms.TextInput(attrs=ui(BASE_INPUT, inputmode="decimal")),
        }

    def clean_amount(self):
        return sanitize_decimal(
            self.data.get(self.add_prefix("amount"), ""),
            allow_zero=True,
            max_digits=16,
        )


# ─────────────────────────────────────────────────────────────
# 8) Inline formsets / compatibility exports
# ─────────────────────────────────────────────────────────────
InvoiceReceiptFormSet = inlineformset_factory(
    Invoice,
    Receipt,
    fields=("amount_paid", "date_paid", "comment", "payment_method"),
    extra=0,
    can_delete=True,
)

UniformFormSet = forms.formset_factory(UniformForm, extra=1)


__all__ = [
    "BudgetForm",
    "SchoolFeesForm",
    "SalaryInvoiceForm",
    "DeductionForm",
    "DeductionFormSet",
    "InvoiceForm",
    "ReceiptForm",
    "AdvanceReceiptForm",
    "UniformTypeForm",
    "UniformForm",
    "UniformFormSet",
    "StudentUniformForm",
    "InvoiceReceiptFormSet",
]