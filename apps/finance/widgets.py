# finance/widgets.py  – patched 02 Jul 2025 (plus perf & safety tweaks)
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django import forms
from django.forms.models import ModelChoiceIteratorValue
from apps.staffs.models import Staff


class StaffSelectWithData(forms.Select):
    """
    <select> for the Salary-Invoice form.
    Each <option> carries data-* attributes for instant JS salary maths.

    Improvements:
      • Single bulk fetch (no per-option DB hits) via lazy in-bulk cache.
      • Safe decimal formatting even when fields are None.
      • Works with string or int PKs.
    """

    option_inherits_attrs = True  # keep "class" etc. on <option>

    def __init__(self, attrs: dict | None = None, choices=()):
        base = {
            "class": (
                "form-select w-full rounded-md border-gray-300 "
                "focus:ring-2 focus:ring-indigo-500"
            )
        }
        if attrs:
            base.update(attrs)
        super().__init__(attrs=base, choices=choices)
        self._staff_cache: dict | None = None  # lazily filled

    # ---------- internals ----------
    @staticmethod
    def _fmt2(v) -> str:
        """Format any numeric-ish value as 2dp; None/invalid → 0.00."""
        try:
            return f"{Decimal(v or 0):.2f}"
        except (InvalidOperation, TypeError, ValueError):
            return "0.00"

    def _ensure_cache(self) -> None:
        """
        Lazily build a cache of Staff rows referenced by the field queryset.
        Avoids an extra query per option during render.
        """
        if self._staff_cache is not None:
            return

        # When used with a ModelChoiceField, self.choices is usually a ModelChoiceIterator
        qs = getattr(self.choices, "queryset", None)
        if qs is None:
            # Fallback: best-effort empty cache
            self._staff_cache = {}
            return

        ids = list(qs.values_list("id", flat=True))
        # in_bulk returns a dict keyed by PK in its native type
        self._staff_cache = Staff.objects.in_bulk(ids)

    # ---------- option builder ----------
    def create_option(
        self,
        name: str,
        value,
        label,
        selected: bool,
        index: int,
        subindex: int | None = None,
        attrs: dict | None = None,
    ) -> dict:
        option = super().create_option(
            name, value, label, selected, index, subindex=subindex, attrs=attrs
        )

        # Extract raw PK from the value
        pk = value.value if isinstance(value, ModelChoiceIteratorValue) else value
        if not pk:
            return option

        # Ensure we have a bulk cache ready and try fetch
        self._ensure_cache()
        staff = None
        if isinstance(self._staff_cache, dict):
            # cache keys match native PK type; try both native + str fallbacks
            staff = self._staff_cache.get(pk) or self._staff_cache.get(
                getattr(pk, "value", pk)
            )

        # As a hard fallback (should be rare), try a direct get — but avoid N+1 in normal paths
        if staff is None:
            try:
                staff = Staff.objects.get(pk=pk)
            except Staff.DoesNotExist:
                return option

        # Pull fields with safe defaults
        salary = getattr(staff, "salary", 0)
        special = getattr(staff, "special_allowance", 0)
        gross = getattr(staff, "gross_for_deductions", None)
        has_heslb = getattr(staff, "has_heslb", getattr(staff, "has_helsb", False))
        heslb_rate = getattr(staff, "helsb_rate", getattr(staff, "heslb_rate", 0))

        # If gross not persisted, approximate using salary + special
        if gross is None:
            try:
                gross = Decimal(salary or 0) + Decimal(special or 0)
            except Exception:
                gross = 0

        option["attrs"].update(
            {
                "data-basic": self._fmt2(salary),
                "data-special": self._fmt2(special),
                "data-gross": self._fmt2(gross),
                # Keep original attribute name to match existing JS:
                "data-has-heslb": "true" if bool(has_heslb) else "false",
                "data-hrate": self._fmt2(heslb_rate),  # percent
            }
        )
        return option
