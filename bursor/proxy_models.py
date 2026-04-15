
# bursor/proxy_models.py
from __future__ import annotations
from django.db import models

# Import finance models (adjust import path to your project layout)
try:
    # common pattern in this repo
    from apps.finance import models as F
except Exception:
    from finance import models as F


class _BursorBaseProxy(models.Model):
    """
    Base for all proxy models that exposes Finance models under the 'bursor' app label.
    This gives the Bursor area its *own* permissions (view/add/change/delete).
    """
    class Meta:
        abstract = True
        app_label = "bursor"  # ensure permissions live under the bursor app


# ╭──────────────────────────────────────────────────────────────────────────────╮
# │ Proxy models (no DB tables). They exist to create separate 'bursor.*' perms │
# ╰──────────────────────────────────────────────────────────────────────────────╯
class Budget(_BursorBaseProxy, F.Budget):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Budget (Bursor)"
        verbose_name_plural = "Budgets (Bursor)"


class SchoolFees(_BursorBaseProxy, F.SchoolFees):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "School Fees (Bursor)"
        verbose_name_plural = "School Fees (Bursor)"


class SalaryInvoice(_BursorBaseProxy, F.SalaryInvoice):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Salary Invoice (Bursor)"
        verbose_name_plural = "Salary Invoices (Bursor)"


class SalaryApproval(_BursorBaseProxy, F.SalaryApproval):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Salary Approval (Bursor)"
        verbose_name_plural = "Salary Approvals (Bursor)"


class Invoice(_BursorBaseProxy, F.Invoice):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Invoice (Bursor)"
        verbose_name_plural = "Invoices (Bursor)"


class InvoiceItem(_BursorBaseProxy, F.InvoiceItem):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Invoice Item (Bursor)"
        verbose_name_plural = "Invoice Items (Bursor)"


class Receipt(_BursorBaseProxy, F.Receipt):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Receipt (Bursor)"
        verbose_name_plural = "Receipts (Bursor)"


class AdvanceReceipt(_BursorBaseProxy, F.AdvanceReceipt):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Advance Receipt (Bursor)"
        verbose_name_plural = "Advance Receipts (Bursor)"


class UniformType(_BursorBaseProxy, F.UniformType):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Uniform Type (Bursor)"
        verbose_name_plural = "Uniform Types (Bursor)"


class Uniform(_BursorBaseProxy, F.Uniform):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Uniform (Bursor)"
        verbose_name_plural = "Uniforms (Bursor)"


class StudentUniform(_BursorBaseProxy, F.StudentUniform):
    class Meta(_BursorBaseProxy.Meta):
        proxy = True
        verbose_name = "Student Uniform (Bursor)"
        verbose_name_plural = "Student Uniforms (Bursor)"
