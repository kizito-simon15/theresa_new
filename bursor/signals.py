from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.finance.models import Invoice


@receiver(post_save, sender=Invoice)
def after_creating_bursor_invoice(sender, instance, created, **kwargs):
    if created:
        previous_inv = (
            Invoice.objects.filter(student=instance.student)
            .exclude(id=instance.id)
            .last()
        )
        if previous_inv:
            previous_inv.status = "closed"
            previous_inv.save()
            instance.balance_from_previous_install = previous_inv.balance()
            instance.save()



# Additional: ensure Bursor-specific permissions exist & group has them
from django.db.models.signals import post_migrate
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.models import ContentType
from django.utils.text import capfirst

try:
    # for projects with apps. prefix
    from .proxy_models import (
        Budget, SchoolFees, SalaryInvoice, SalaryApproval,
        Invoice, InvoiceItem, Receipt, AdvanceReceipt,
        UniformType, Uniform, StudentUniform,
    )
except Exception:
    Budget = SchoolFees = SalaryInvoice = SalaryApproval = None
    Invoice = InvoiceItem = Receipt = AdvanceReceipt = None
    UniformType = Uniform = StudentUniform = None


BURSOR_DEFAULT_PERMS = {
    # model -> list of permission codenames to add to Bursor group
    'Budget':         ['view_budget'],
    'SchoolFees':     ['view_schoolfees', 'add_schoolfees', 'change_schoolfees', 'delete_schoolfees'],
    'SalaryInvoice':  ['view_salaryinvoice', 'add_salaryinvoice', 'change_salaryinvoice', 'delete_salaryinvoice'],
    'SalaryApproval': ['view_salaryapproval', 'change_salaryapproval'],
    'Invoice':        ['view_invoice', 'add_invoice', 'change_invoice', 'delete_invoice'],
    'InvoiceItem':    ['view_invoiceitem', 'add_invoiceitem', 'change_invoiceitem', 'delete_invoiceitem'],
    'Receipt':        ['view_receipt', 'add_receipt', 'change_receipt', 'delete_receipt'],
    'AdvanceReceipt': ['view_advancereceipt', 'add_advancereceipt', 'change_advancereceipt', 'delete_advancereceipt'],
    'UniformType':    ['view_uniformtype', 'add_uniformtype', 'change_uniformtype', 'delete_uniformtype'],
    'Uniform':        ['view_uniform', 'add_uniform', 'change_uniform', 'delete_uniform'],
    'StudentUniform': ['view_studentuniform', 'add_studentuniform', 'change_studentuniform', 'delete_studentuniform'],
}


def _ensure_perm(content_type, codename):
    name = capfirst(codename.replace('_', ' '))
    perm, _ = Permission.objects.get_or_create(
        content_type=content_type,
        codename=codename,
        defaults={'name': name}
    )
    return perm


@receiver(post_migrate)
def ensure_bursor_group_perms(sender, app_config, using, **kwargs):
    # Only run for this app
    if app_config.name != 'bursor':
        return

    # Build proxy model list dynamically (guards if import failed)
    proxy_models = [m for m in [Budget, SchoolFees, SalaryInvoice, SalaryApproval,
                                Invoice, InvoiceItem, Receipt, AdvanceReceipt,
                                UniformType, Uniform, StudentUniform] if m]

    # Ensure content types + perms exist for proxies
    wanted_perms = []
    for model in proxy_models:
        ct = ContentType.objects.get_for_model(model)
        for codename in BURSOR_DEFAULT_PERMS.get(model.__name__, []):
            perm = _ensure_perm(ct, codename)
            wanted_perms.append(perm.id)

    # Ensure Bursor group exists and has perms
    group, _ = Group.objects.get_or_create(name='Bursor')
    if wanted_perms:
        group.permissions.add(*Permission.objects.filter(id__in=wanted_perms))
