# apps/expenditures/mixins.py
from __future__ import annotations
from decimal import Decimal
from typing import Final, Any, Optional, Tuple, Dict
from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import HttpRequest, HttpResponse
from django.template.loader import render_to_string
from django.utils.functional import cached_property
from django.views.generic.base import TemplateResponseMixin
from .models import ProcessedProduct, SeasonalProduct

__all__ = [
    "SuccessMessageMixin",
    "LowStockMixin",
    "ApprovalAuditMixin",
    "HTMXPartialMixin",
]

# ════════════════════════════════════════════════════════════════════════════
# 1) SuccessMessageMixin – Enhanced success messaging
# ════════════════════════════════════════════════════════════════════════════
class SuccessMessageMixin:
    success_message: Optional[str] = None
    success_message_context: Dict[str, Any] = {}

    def _success(self, request: HttpRequest, msg: str) -> None:
        try:
            messages.success(request, msg.format(**self.success_message_context))
        except Exception:
            pass

    def form_valid(self, form: Any) -> HttpResponse:
        response = super().form_valid(form)
        obj = getattr(self, "object", None)
        default_label = "Item"
        if self.success_message:
            self.success_message_context["obj"] = str(obj) if obj else default_label
            self._success(self.request, self.success_message)
        else:
            model = getattr(self, "model", None)
            label = getattr(getattr(model, "_meta", None), "verbose_name", default_label).title()
            self._success(self.request, f"{label} saved.")
        return response

    def delete(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        response = super().delete(request, *args, **kwargs)
        obj = getattr(self, "object", None)
        default_label = "Item"
        if self.success_message:
            self.success_message_context["obj"] = str(obj) if obj else default_label
            self._success(request, self.success_message)
        else:
            model = getattr(self, "model", None)
            label = getattr(getattr(model, "_meta", None), "verbose_name", default_label).title()
            self._success(request, f"{label} deleted.")
        return response


# ════════════════════════════════════════════════════════════════════════════
# 2) LowStockMixin – Optimized low-stock detection
# ════════════════════════════════════════════════════════════════════════════
class LowStockMixin:
    MIN_STOCK: Final[Decimal] = Decimal("50")
    ENABLE_LOW_STOCK_ALERTS: bool = False

    def _threshold(self) -> Decimal:
        v = getattr(settings, "EXPENDITURES_MIN_STOCK", None)
        try:
            return Decimal(str(v)) if v is not None else self.MIN_STOCK
        except Exception:
            return self.MIN_STOCK

    def _alerts_enabled(self) -> bool:
        return self.ENABLE_LOW_STOCK_ALERTS or getattr(settings, "EXPENDITURES_LOW_STOCK_ALERTS", False)

    @cached_property
    def low_raw_products(self) -> Tuple[SeasonalProduct, ...]:
        thr = self._threshold()
        return tuple(
            SeasonalProduct.objects.with_stats()
            .filter(kg_remaining__lt=thr)
            .order_by("name")
        )

    @cached_property
    def low_processed_products(self) -> Tuple[ProcessedProduct, ...]:
        thr = self._threshold()
        return tuple(
            ProcessedProduct.objects.with_stats()
            .filter(qty_balance__lt=thr)
            .order_by("name")
        )

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if self._alerts_enabled() and getattr(request, "user", None) and request.user.is_authenticated:
            if self.low_raw_products or self.low_processed_products:
                try:
                    messages.warning(request, "⚠️ Baadhi ya bidhaa zipo chini ya kiwango cha chini cha stock.")
                except Exception:
                    pass
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs: Any) -> Dict[str, Any]:
        ctx = super().get_context_data(**kwargs)
        low_raw = self.low_raw_products
        low_processed = self.low_processed_products
        ctx.update(
            low_raw=low_raw,
            low_processed=low_processed,
            low_stock_count=len(low_raw) + len(low_processed),
            min_stock=self._threshold(),
        )
        return ctx


# ════════════════════════════════════════════════════════════════════════════
# 3) ApprovalAuditMixin – Enhanced for both ExpenseSheet & KitchenPurchaseSheet
# ════════════════════════════════════════════════════════════════════════════
class ApprovalAuditMixin:
    """
    Universal mixin kwa approval actions (submit, approve, reject, purchased)
    Inafanya kazi kwa:
      • ExpenseSheet
      • KitchenPurchaseSheet
    Inatengeneza:
      • ApprovalLog (kama model ipo)
      • Notifications kwa superusers + creator
    """

    def _get_sheet_label(self, obj: Any) -> str:
        """Rudisha label specific kulingana na model"""
        if hasattr(obj, "_meta"):
            if obj._meta.model_name == "kitchenpurchasesheet":
                return "Kitchen purchase sheet"
            elif obj._meta.model_name == "expensesheet":
                return "Expense sheet"
        return "Sheet"

    def _build_notification_text(
        self,
        obj: Any,
        action: str,
        notes: str,
        acting_user: Any | None = None,
    ) -> tuple[str, str]:
        label = str(obj)
        sheet_type = self._get_sheet_label(obj)
        verb_map = {
            "submit": "submitted for approval",
            "approve": "approved",
            "reject": "rejected",
            "purchased": "marked as purchased",
        }
        verb = verb_map.get(action.lower(), action.lower())
        title = f"{sheet_type.title()} {verb}"
        user_part = ""
        if acting_user and hasattr(acting_user, "get_full_name"):
            name = acting_user.get_full_name() or acting_user.username
            user_part = f" by {name}"

        base_msg = f"{sheet_type.title()} #{obj.pk} {verb}{user_part}."
        if notes:
            message = f"{base_msg} Notes: {notes}"
        else:
            message = base_msg + f" Total: {getattr(obj, 'total_cost', 'N/A')} TZS."

        return title[:255], message[:2000]

    def _create_notifications_sync(self, obj: Any, action: str, notes: str = "") -> None:
        try:
            from .models import Notification
        except Exception:
            return

        request = getattr(self, "request", None)
        acting_user = getattr(request, "user", None) if request else None

        User = get_user_model()
        try:
            superusers = list(User.objects.filter(is_superuser=True, is_active=True))
        except Exception:
            superusers = []

        created_by = getattr(obj, "created_by", None)
        recipients = set(superusers)
        if created_by and created_by.is_active:
            recipients.add(created_by)

        if not recipients:
            return

        url = ""
        try:
            if hasattr(obj, "get_absolute_url"):
                url = obj.get_absolute_url() or ""
        except Exception:
            pass

        title, message = self._build_notification_text(obj, action, notes, acting_user)

        notif_objects = [
            Notification(user=u, title=title, message=message, url=url)
            for u in recipients
            if u.pk
        ]

        try:
            if notif_objects:
                Notification.objects.bulk_create(notif_objects, ignore_conflicts=True)
        except Exception:
            pass

    def approval_audit_sync(self, obj: Any, action: str, notes: str = "") -> None:
        """
        Main method – inaitwa kwenye views za approval
        """
        try:
            from .models import ApprovalLog
        except Exception:
            ApprovalLog = None

        try:
            # 1) Log to ApprovalLog
            if ApprovalLog is not None:
                request = getattr(self, "request", None)
                user = getattr(request, "user", None) if request else None
                ApprovalLog.objects.create(
                    user=user,
                    action=action,
                    notes=notes or "",
                    content_object=obj,
                )

            # 2) Create notifications
            self._create_notifications_sync(obj, action, notes)

        except Exception:
            # Never break the main flow
            pass

    async def approval_audit_async(self, obj: Any, action: str, notes: str = "") -> None:
        try:
            await sync_to_async(self.approval_audit_sync)(obj, action, notes)
        except Exception:
            pass


# ════════════════════════════════════════════════════════════════════════════
# 4) HTMXPartialMixin – Enhanced HTMX partial rendering
# ════════════════════════════════════════════════════════════════════════════
class HTMXPartialMixin(TemplateResponseMixin):
    partial_template: Optional[str] = None

    def render_to_response(self, context: Dict[str, Any], **response_kwargs: Any) -> HttpResponse:
        request: HttpRequest | None = getattr(self, "request", None)
        if request and request.headers.get("HX-Request"):
            template_name = (
                self.partial_template
                or (f"{self.template_name}__partial.html" if self.template_name else None)
            )
            if template_name:
                html = render_to_string(template_name, context=context, request=request)
                return HttpResponse(html)
        return super().render_to_response(context, **response_kwargs)
    

from decimal import Decimal
from django.core.exceptions import ValidationError
from apps.corecode.models import AcademicSession


class _SeasonalPurchaseSaveMixin:
    DEC2 = Decimal("0.01")
    DEC0 = Decimal("0.000")

    def _get_current_session(self):
        return AcademicSession.objects.filter(current=True).first()

    def _bag_weight_eff(self, obj) -> Decimal:
        bw = getattr(obj, "bag_weight", None)
        if bw:
            try:
                return Decimal(bw)
            except Exception:
                pass

        prod = getattr(obj, "product", None)
        if prod and getattr(prod, "default_bag_weight_kg", None):
            try:
                return Decimal(prod.default_bag_weight_kg)
            except Exception:
                pass

        return Decimal("0")

    def _compute_quantity_if_missing(self, obj):
        if not hasattr(obj, "quantity"):
            return

        basis = (getattr(obj, "price_basis", "") or "").lower().strip()  # bag | kg
        bags = getattr(obj, "bags_count", 0) or 0

        try:
            qty_val = Decimal(getattr(obj, "quantity", 0) or 0)
        except Exception:
            qty_val = Decimal("0")

        # ✅ Per BAG: quantity is NOT required
        if basis == "bag":
            if qty_val > 0:
                return
            # compute only if possible, otherwise keep 0.000
            if bags > 0:
                bw = self._bag_weight_eff(obj)
                if bw > 0:
                    obj.quantity = (Decimal(bags) * bw).quantize(self.DEC0)
                else:
                    obj.quantity = self.DEC0
            else:
                obj.quantity = self.DEC0
            return

        # ✅ Per KG: quantity REQUIRED (or computable)
        if qty_val > 0:
            return

        if bags > 0:
            bw = self._bag_weight_eff(obj)
            if bw <= 0:
                raise ValidationError("Kwa Per KG huwezi kusave bila quantity isipokuwa umeweka bag_weight au product ina default bag weight.")
            obj.quantity = (Decimal(bags) * bw).quantize(self.DEC0)
        else:
            raise ValidationError("Kwa Per KG, weka quantity (kg) au weka BAG + bag_weight/default.")

    def _compute_total_cost_if_missing(self, obj):
        if not hasattr(obj, "total_cost"):
            return

        try:
            total_val = Decimal(getattr(obj, "total_cost", 0) or 0)
        except Exception:
            total_val = Decimal("0")

        if total_val > 0:
            return

        try:
            ppu = Decimal(getattr(obj, "price_per_unit", 0) or 0)
        except Exception:
            ppu = Decimal("0")

        if ppu <= 0:
            return

        basis = (getattr(obj, "price_basis", "") or "").lower().strip()

        if basis == "bag":
            units = Decimal(getattr(obj, "bags_count", 0) or 0)
        else:
            units = Decimal(getattr(obj, "quantity", 0) or 0)

        if units > 0:
            obj.total_cost = (ppu * units).quantize(self.DEC2)
        else:
            obj.total_cost = Decimal("0.00")

    def _apply_required_fields(self, obj):
        if hasattr(obj, "academic_session_id") and not getattr(obj, "academic_session_id", None):
            sess = self._get_current_session()
            if not sess:
                raise ValidationError("Hakuna Academic Session iliyo-set kuwa current.")
            obj.academic_session = sess

    def _prepare_object_before_save(self, obj):
        self._apply_required_fields(obj)
        self._compute_quantity_if_missing(obj)
        self._compute_total_cost_if_missing(obj)
        return obj