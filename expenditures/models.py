from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Sum, F
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.finance.models import Budget
from apps.corecode.models import AcademicSession
from .utils import OUT_DEC, D0

DECIMAL = OUT_DEC
DEC_ZERO = D0


# ---------------------------------------------------------------------
# Legacy helper for old migrations (ExpenseLine / KitchenPurchaseLine)
# ---------------------------------------------------------------------
def _line_upload(instance, filename):
    """
    Backwards-compat helper. Migrations za zamani zinaita
    `expenditures.models._line_upload`. Tuiache hapa ili zisiharibike.
    """
    model_name = instance.__class__.__name__.lower() if instance is not None else "line"
    return f"expenditures/lines/{model_name}/{filename}"


# ---------------------------------------------------------------------
# Sheet status
# ---------------------------------------------------------------------
class SheetStatus(models.IntegerChoices):
    DRAFT = 10, "Draft"
    SUBMITTED = 20, "Submitted"
    APPROVED = 30, "Approved (to purchase)"
    REJECTED = 40, "Rejected"
    PURCHASED = 50, "Purchased"


# ---------------------------------------------------------------------
# Unit (KG / BAG) - used for purchases & processing
# ---------------------------------------------------------------------
class Unit(models.TextChoices):
    KG = "KG", "Kilograms (Kg)"
    BAG = "BAG", "Bags"


# ---------------------------------------------------------------------
# Price basis helper (used by forms + model field)
# ---------------------------------------------------------------------
class PriceBasis:
    BAG = "bag"
    KG = "kg"

    @classmethod
    def choices(cls):
        return (
            (cls.BAG, "Bei kwa gunia (bag)"),
            (cls.KG, "Bei kwa kilo (kg)"),
        )


# ---------------------------------------------------------------------
# Internal helper: assign current academic session to a model instance
# ---------------------------------------------------------------------
def _assign_current_session(obj, field_name: str = "academic_session"):
    """
    Kama instance haina academic_session, jaribu ku-set current session.
    Hutumika kwenye save() za transactional models.
    """
    if getattr(obj, f"{field_name}_id", None):
        return
    cur = AcademicSession.objects.filter(current=True).only("id").first()
    if cur:
        setattr(obj, field_name, cur)


def _to_kg(unit: str, amount: Decimal, kg_per_bag: Decimal | None) -> Decimal:
    amount = amount or DEC_ZERO
    if unit == Unit.KG:
        return amount
    # BAG
    if not kg_per_bag or kg_per_bag <= 0:
        return DEC_ZERO
    return amount * kg_per_bag


# =====================================================================
#  SEASONAL & PROCESSED STOCK
# =====================================================================
class SeasonalProductManager(models.Manager):
    """
    Adds with_stats() -> queryset annotated with:
      - kg_purchased
      - kg_processed
      - kg_consumed
      - kg_remaining
      - qty_balance  (alias ya kg_remaining, kwa compat na low-stock code)
    """

    def with_stats(self):
        return (
            self.get_queryset()
            .annotate(
                kg_purchased=Coalesce(
                    Sum("purchases__quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                ),
                kg_processed=Coalesce(
                    Sum("purchases__batches__input_quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                ),
                kg_consumed=Coalesce(
                    Sum("daily_raw_consumptions__quantity_used", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                ),
            )
            .annotate(
                kg_remaining=F("kg_purchased") - F("kg_processed") - F("kg_consumed"),
            )
            .annotate(
                qty_balance=F("kg_remaining"),
            )
        )


class SeasonalProduct(models.Model):
    """
    Master ya mazao (mf. Mahindi, Maharage).
    Hii ni ya kudumu – HAIFUNGWI na academic_session moja kwa moja.
    Transactions (purchases, batches, consumption) ndizo zina session.
    """

    name = models.CharField(max_length=255, unique=True)
    unit = models.CharField(max_length=50, default="kg")

    processable = models.BooleanField(
        default=True,
        help_text="If true, can be processed into finished/processed products.",
    )

    # ⭐ NEW: default bag weight kwa zao hili (Bag 1 = kg ngapi)
    default_bag_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Default kg per 1 bag for this raw product (used as fallback).",
    )

    objects = SeasonalProductManager()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def stock_raw(self) -> Decimal:
        """
        Raw stock = total purchases (kg) - sent to processing (kg) - raw consumption (kg).
        Hii inatumika kwenye dashboard (overall, sio per session).
        """
        total_qty = (
            self.purchases.aggregate(
                t=Coalesce(
                    Sum("quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                )
            )["t"]
            or DEC_ZERO
        )

        processed = (
            ProcessingBatch.objects.filter(source_purchase__product=self)
            .aggregate(
                t=Coalesce(
                    Sum("input_quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                )
            )["t"]
            or DEC_ZERO
        )

        cons_raw = (
            DailyConsumption.objects.filter(seasonal_product=self)
            .aggregate(
                t=Coalesce(
                    Sum("quantity_used", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                )
            )["t"]
            or DEC_ZERO
        )

        return (total_qty - processed - cons_raw) or DEC_ZERO




from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db.models.functions import Coalesce
from django.db.models import Sum

DEC0 = Decimal("0.000")
DEC2 = Decimal("0.01")

class SeasonalPurchase(models.Model):
    """
    Ununuzi wa mazao ya msimu (mf. Mahindi 500kg au 60 bags).
    HII NDIO TRANSACTION → inafungwa na AcademicSession.

    ⭐ IMPORTANT:
    - Field `quantity` inabaki kuwa "kg truth" kwa stats zako.
    - Lakini kwa Per BAG unaweza kusave bila kujua kg (quantity itawekwa 0.000 kama haijulikani).
    """

    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati ununuzi ulifanyika.",
    )

    product = models.ForeignKey(SeasonalProduct, on_delete=models.PROTECT, related_name="purchases")
    budget = models.ForeignKey(Budget, on_delete=models.PROTECT, related_name="seasonal_purchases")
    date = models.DateField(default=timezone.localdate)

    purchase_unit = models.CharField(
        max_length=3,
        choices=Unit.choices,
        default=Unit.KG,
        help_text="Unit uliyonunulia (KG au BAG).",
    )

    bags_count = models.PositiveIntegerField(default=0)
    bag_weight = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Kg per bag (optional). If blank, fallback to product.default_bag_weight_kg.",
    )

    # quantity (kg truth)
    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        help_text="Total quantity in KG (can be 0.000 when unknown for Per BAG).",
    )

    price_basis = models.CharField(
        max_length=8,
        choices=PriceBasis.choices(),
        default=PriceBasis.KG,
        help_text="Je bei uliyoingiza ni kwa KG au kwa BAG?",
    )

    price_per_unit = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        help_text="Price per selected basis (per kg or per bag).",
    )

    total_cost = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Cached total cost (auto computed).",
    )

    notes = models.TextField(blank=True)
    invoice_file = models.FileField(upload_to="seasonal_invoices/", null=True, blank=True)
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self) -> str:
        return f"{self.product} purchase on {self.date}"

    def get_bag_weight_kg(self) -> Decimal | None:
        return self.bag_weight or getattr(self.product, "default_bag_weight_kg", None)

    @property
    def kg_purchased(self) -> Decimal:
        return self.quantity or DEC0

    @property
    def kg_processed(self) -> Decimal:
        return (
            self.batches.aggregate(
                t=Coalesce(Sum("input_quantity"), Decimal("0.000"))
            )["t"]
            or DEC0
        )

    @property
    def kg_remaining_for_processing(self) -> Decimal:
        rem = (self.kg_purchased - self.kg_processed) or DEC0
        return rem if rem > 0 else DEC0

    def clean(self):
        super().clean()

        basis = (self.price_basis or "").lower().strip()   # "bag" | "kg"
        pu    = (self.purchase_unit or Unit.KG)
        bags  = int(self.bags_count or 0)

        # ✅ Always require price > 0
        if self.price_per_unit is None or self.price_per_unit <= 0:
            raise ValidationError({"price_per_unit": "Bei lazima iwe zaidi ya sifuri."})

        # ✅ If Per BAG → require bags_count ONLY (bag_weight & quantity are NOT required)
        if basis == "bag":
            if bags <= 0:
                raise ValidationError({"bags_count": "Kwa Per BAG, weka idadi ya bags (mf. 60)."})
            # no bag_weight requirement here
            return

        # ✅ If Per KG → need KG info (quantity OR BAG+bag_weight/default)
        # purchase_unit=BAG: allow compute from bag_weight/default
        if basis == "kg":
            qty = self.quantity
            bw  = self.get_bag_weight_kg()

            if pu == Unit.BAG:
                if bags <= 0:
                    raise ValidationError({"bags_count": "Weka idadi ya bags (mf. 60)."})
                # If quantity not provided, bag_weight/default must exist
                if (qty is None or qty <= 0) and (not bw or bw <= 0):
                    raise ValidationError({"bag_weight": "Kwa Per KG, weka Bag 1 = Kg ngapi (au weka default kwa product)."})
            else:
                # purchase_unit=KG
                if qty is None or qty <= 0:
                    raise ValidationError({"quantity": "Kwa Per KG, weka quantity (kg)."})
            return

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        _assign_current_session(self)

        basis = (self.price_basis or "").lower().strip()
        pu    = (self.purchase_unit or Unit.KG)
        bags  = int(self.bags_count or 0)

        # ✅ guarantee quantity not None (avoid model full_clean / DB issues)
        if self.quantity in (None, ""):
            self.quantity = DEC0

        # ✅ compute quantity ONLY when possible/needed
        if pu == Unit.BAG:
            bw = self.get_bag_weight_kg()
            if bw and bw > 0 and bags > 0:
                self.quantity = (Decimal(bags) * Decimal(bw)).quantize(Decimal("0.000"))
            else:
                # Per BAG without bag weight/default → keep 0.000 (allowed)
                if not self.quantity or self.quantity <= 0:
                    self.quantity = DEC0
        else:
            # purchase_unit=KG: keep quantity as provided; if empty put 0.000
            if not self.quantity or self.quantity <= 0:
                self.quantity = DEC0

        # ✅ compute total_cost by basis
        if basis == "bag":
            qty_for_cost = Decimal(bags or 0)
        else:
            qty_for_cost = Decimal(self.quantity or 0)

        ppu = Decimal(self.price_per_unit or 0)
        self.total_cost = (qty_for_cost * ppu).quantize(DEC2)

        super().save(*args, **kwargs)

        if is_new:
            session_name = self.academic_session.name if self.academic_session else "N/A"
            shown_qty = f"{bags} bags" if pu == Unit.BAG else f"{self.quantity} kg"
            msg = (
                f"Seasonal purchase: {self.product.name} — {shown_qty} "
                f"for {self.total_cost} TZS (session {session_name})."
            )
            notify_superusers_purchase(title="New seasonal purchase", message=msg, url="")
            
            
            
            

class ProcessedProductManager(models.Manager):
    """
    with_stats() -> queryset annotated with:
      - produced_calc  (sum of batches output)
      - consumed_calc  (sum of daily consumptions)
      - remaining_calc (produced_calc - consumed_calc)
      - qty_balance    (alias ya remaining_calc kwa low-stock logic)
    """

    def with_stats(self):
        return (
            self.get_queryset()
            .annotate(
                produced_calc=Coalesce(
                    Sum("batches__output_quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                ),
                consumed_calc=Coalesce(
                    Sum("daily_consumptions__quantity_used", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                ),
            )
            .annotate(
                remaining_calc=F("produced_calc") - F("consumed_calc"),
            )
            .annotate(
                qty_balance=F("remaining_calc"),
            )
        )


class ProcessedProduct(models.Model):
    """
    Master ya bidhaa zilizochakatwa (mf. Unga wa Mahindi).
    Hii pia ni ya kudumu – haitolewi per session.
    """

    name = models.CharField(max_length=255, unique=True)
    source_product = models.ForeignKey(
        SeasonalProduct,
        on_delete=models.PROTECT,
        related_name="processed_variants",
    )
    unit = models.CharField(max_length=50, default="kg")

    # ⭐ NEW: default bag weight kwa bidhaa iliyochakatwa (optional)
    default_bag_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Default kg per 1 bag for this processed product (used as fallback).",
    )

    # Cached fields (zilikuwepo tayari kwenye DB; tunaacha zipo kwa compat)
    kg_produced = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Cached: total kg produced (optional; can be derived via batches).",
    )
    kg_consumed = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Cached: total kg consumed (optional; can be derived via daily consumption).",
    )
    kg_remaining = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Cached: remaining stock in kg.",
    )

    objects = ProcessedProductManager()

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def stock_on_hand(self) -> Decimal:
        """
        Processed stock = total processed - total consumed.
        Inatumika kwenye dashboard (overall, sio per session).
        """
        produced = (
            ProcessingBatch.objects.filter(processed_product=self)
            .aggregate(
                t=Coalesce(
                    Sum("output_quantity", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                )
            )["t"]
            or DEC_ZERO
        )

        consumed = (
            DailyConsumption.objects.filter(processed_product=self)
            .aggregate(
                t=Coalesce(
                    Sum("quantity_used", output_field=DECIMAL),
                    DEC_ZERO,
                    output_field=DECIMAL,
                )
            )["t"]
            or DEC_ZERO
        )

        return (produced - consumed) or DEC_ZERO


class ProcessingBatch(models.Model):
    """
    Batch ya uchakataji (processing) kutoka seasonal purchase → processed product.

    ⭐ NEW:
    - unaweza kuingiza input/output kwa KG au BAG
    - lakini mfumo unahifadhi "kg truth" kwenye input_quantity na output_quantity
      ili reports za zamani zisiwe affected.

    NOTE:
    - Tracking ya "kilichosalia" inatokana na sum ya input_quantity kwa purchase husika.
    """

    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati uchakataji ulifanyika.",
    )

    source_purchase = models.ForeignKey(
        SeasonalPurchase,
        on_delete=models.PROTECT,
        related_name="batches",
    )
    processed_product = models.ForeignKey(
        ProcessedProduct,
        on_delete=models.PROTECT,
        related_name="batches",
    )

    date = models.DateField(default=timezone.localdate)

    # ----------------------------
    # INPUT (new fields)
    # ----------------------------
    input_unit = models.CharField(
        max_length=3,
        choices=Unit.choices,
        default=Unit.KG,
        help_text="Input unit (KG or BAG).",
    )
    input_amount = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Kiasi kilichoingia kwa input_unit (mf. 20 bags au 200 kg).",
    )
    input_bag_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Kg per bag for this batch input. If blank, fallback to purchase bag_weight or product default.",
    )

    # ⭐ Existing field (kg truth) - used by existing stats
    input_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        help_text="Computed INPUT in KG (truth for reporting).",
    )

    # ----------------------------
    # OUTPUT (new fields)
    # ----------------------------
    output_unit = models.CharField(
        max_length=3,
        choices=Unit.choices,
        default=Unit.KG,
        help_text="Output unit (KG or BAG).",
    )
    output_amount = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Kiasi kilichotoka kwa output_unit (mf. 10 bags au 150 kg).",
    )
    output_bag_weight_kg = models.DecimalField(
        max_digits=10,
        decimal_places=3,
        null=True,
        blank=True,
        help_text="Kg per bag for this batch output. If blank, fallback to processed_product default.",
    )

    # ⭐ Existing field (kg truth) - used by existing stats
    output_quantity = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        help_text="Computed OUTPUT in KG (truth for reporting).",
    )

    processing_fee = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Processing fee (cost).",
    )

    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self) -> str:
        return f"Batch #{self.pk or '—'} {self.processed_product} on {self.date}"

    def _input_bag_weight_fallback(self) -> Decimal | None:
        return (
            self.input_bag_weight_kg
            or self.source_purchase.get_bag_weight_kg()
            or getattr(self.source_purchase.product, "default_bag_weight_kg", None)
        )

    def _output_bag_weight_fallback(self) -> Decimal | None:
        return self.output_bag_weight_kg or getattr(self.processed_product, "default_bag_weight_kg", None)

    def clean(self):
        super().clean()

        if not self.source_purchase_id:
            raise ValidationError({"source_purchase": "Chagua purchase chanzo."})
        if not self.processed_product_id:
            raise ValidationError({"processed_product": "Chagua bidhaa ya processed."})

        # INPUT compute
        if self.input_amount is None:
            # fallback kwa records za zamani: input_amount haikuwepo
            if self.input_quantity is None:
                raise ValidationError({"input_amount": "Weka input amount (au input_quantity kwa legacy)."})
            self.input_unit = Unit.KG
            self.input_amount = self.input_quantity

        if self.input_unit == Unit.BAG:
            bag_w = self._input_bag_weight_fallback()
            if not bag_w or bag_w <= 0:
                raise ValidationError({"input_bag_weight_kg": "Weka Bag 1 = Kg ngapi (au tumia default)."})
            self.input_quantity = _to_kg(Unit.BAG, self.input_amount, bag_w)
            # store the actual used bag weight for this batch (optional but useful)
            self.input_bag_weight_kg = self.input_bag_weight_kg or bag_w
        else:
            self.input_quantity = _to_kg(Unit.KG, self.input_amount, None)

        if self.input_quantity <= 0:
            raise ValidationError({"input_amount": "Input lazima iwe zaidi ya 0."})

        # OUTPUT compute
        if self.output_amount is None:
            if self.output_quantity is None:
                raise ValidationError({"output_amount": "Weka output amount (au output_quantity kwa legacy)."})
            self.output_unit = Unit.KG
            self.output_amount = self.output_quantity

        if self.output_unit == Unit.BAG:
            bag_w_out = self._output_bag_weight_fallback()
            if not bag_w_out or bag_w_out <= 0:
                raise ValidationError({"output_bag_weight_kg": "Weka Bag 1 = Kg ngapi kwa output (au tumia default)."})
            self.output_quantity = _to_kg(Unit.BAG, self.output_amount, bag_w_out)
            self.output_bag_weight_kg = self.output_bag_weight_kg or bag_w_out
        else:
            self.output_quantity = _to_kg(Unit.KG, self.output_amount, None)

        if self.output_quantity <= 0:
            raise ValidationError({"output_amount": "Output lazima iwe zaidi ya 0."})

        # Remaining validation per purchase (exclude self when updating)
        already = (
            ProcessingBatch.objects.filter(source_purchase_id=self.source_purchase_id)
            .exclude(pk=self.pk)
            .aggregate(
                t=Coalesce(Sum("input_quantity", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
            )["t"]
            or DEC_ZERO
        )
        purchased = self.source_purchase.quantity or DEC_ZERO
        remaining = (purchased - already) or DEC_ZERO
        if self.input_quantity > remaining:
            raise ValidationError(
                {
                    "input_amount": f"Umezidi kilichosalia kwenye purchase hii. Kilichosalia ni {remaining} kg."
                }
            )

    def save(self, *args, **kwargs):
        # academic session follows purchase if possible
        if self.source_purchase and self.source_purchase.academic_session_id:
            self.academic_session = self.source_purchase.academic_session
        else:
            _assign_current_session(self)

        # ensure computations & validation
        self.full_clean()
        super().save(*args, **kwargs)


class DailyConsumption(models.Model):
    """
    Matumizi ya kila siku ya bidhaa (raw au processed).
    HII pia ni transactional → inafungwa na AcademicSession.
    """

    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati matumizi yalirekodiwa.",
    )

    date = models.DateField(default=timezone.localdate)

    processed_product = models.ForeignKey(
        ProcessedProduct,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="daily_consumptions",
    )
    seasonal_product = models.ForeignKey(
        SeasonalProduct,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="daily_raw_consumptions",
    )

    quantity_used = models.DecimalField(
        max_digits=14,
        decimal_places=3,
        help_text="Quantity used (recommended in KG).",
    )

    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="daily_consumptions_recorded",
    )

    remarks = models.TextField(blank=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self) -> str:
        return f"Consumption on {self.date}: {self.display_name} {self.quantity_used} {self.unit}"

    @property
    def display_name(self) -> str:
        if self.processed_product_id:
            return self.processed_product.name
        if self.seasonal_product_id:
            return self.seasonal_product.name
        return ""

    @property
    def unit(self) -> str:
        if self.processed_product_id:
            return self.processed_product.unit
        if self.seasonal_product_id:
            return self.seasonal_product.unit
        return ""

    def save(self, *args, **kwargs):
        _assign_current_session(self)
        super().save(*args, **kwargs)


# =====================================================================
#  BUDGET LINES & EXPENSE SHEETS
# =====================================================================
class BudgetLine(models.Model):
    """
    Aina za matumizi (mf. Stationery, Fuel, Repairs).
    """

    name = models.CharField(max_length=255, unique=True)
    code = models.CharField(max_length=50, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name or f"BudgetLine #{self.pk}"


class ExpenseSheet(models.Model):
    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati sheet ilifunguliwa.",
    )

    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        related_name="expense_sheets",
        null=True,
        blank=True,
        help_text="Optional: link this sheet to a budget if/when approved.",
    )

    budget_line = models.ForeignKey(
        BudgetLine,
        on_delete=models.PROTECT,
        related_name="expense_sheets",
    )

    notes = models.TextField(blank=True)

    status = models.PositiveSmallIntegerField(
        choices=SheetStatus.choices,
        default=SheetStatus.DRAFT,
    )

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)

    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    purchased_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="expense_sheets_created",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="expense_sheets_approved",
    )
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="expense_sheets_rejected",
    )
    purchased_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="expense_sheets_purchased",
    )

    class Meta:
        permissions = [
            ("can_approve_expense_sheet", "Can approve expense sheet"),
            ("can_mark_expense_purchased", "Can mark expense sheet as purchased"),
        ]
        ordering = ["-created", "-id"]

    def __str__(self) -> str:
        label = self.budget_line.name if self.budget_line_id else "Sheet"
        return f"{label} #{self.pk or '—'}"

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse("sheet_detail", args=[self.pk])

    @property
    def total_cost(self) -> Decimal:
        return (
            self.lines.aggregate(
                t=Coalesce(
                    Sum("total_cost", output_field=OUT_DEC),
                    D0,
                    output_field=OUT_DEC,
                )
            )["t"]
            or D0
        )

    @property
    def line_count(self) -> int:
        if hasattr(self, "lines_count") and self.lines_count is not None:
            return self.lines_count
        return self.lines.count()

    def can_submit(self, user) -> bool:
        return self.status == SheetStatus.DRAFT and getattr(user, "is_authenticated", False)

    def can_approve(self, user) -> bool:
        return (
            self.status == SheetStatus.SUBMITTED
            and getattr(user, "is_authenticated", False)
            and (user.is_superuser or user.has_perm("expenditures.can_approve_expense_sheet"))
        )

    def can_mark_purchased(self, user) -> bool:
        return (
            self.status == SheetStatus.APPROVED
            and getattr(user, "is_authenticated", False)
            and (
                user.is_superuser
                or user.has_perm("expenditures.can_mark_expense_purchased")
                or user == self.created_by
            )
        )

    def submit(self, user=None):
        if self.status != SheetStatus.DRAFT:
            raise ValidationError("Only draft sheets can be submitted.")
        self.status = SheetStatus.SUBMITTED
        now = timezone.now()
        self.submitted_at = now
        if user and not self.created_by:
            self.created_by = user
            self.save(update_fields=["status", "submitted_at", "created_by"])
        else:
            self.save(update_fields=["status", "submitted_at"])

    def approve(self, user):
        if not self.can_approve(user):
            raise ValidationError("You are not allowed to approve this sheet or it is not submitted.")
        self.status = SheetStatus.APPROVED
        now = timezone.now()
        self.approved_at = now
        self.approved_by = user
        self.rejected_at = None
        self.rejected_by = None
        self.save(update_fields=["status", "approved_at", "approved_by", "rejected_at", "rejected_by"])

    def reject(self, user):
        if self.status not in (SheetStatus.SUBMITTED, SheetStatus.APPROVED):
            raise ValidationError("Only submitted or approved sheets can be rejected.")
        if not (user.is_superuser or user.has_perm("expenditures.can_approve_expense_sheet")):
            raise ValidationError("You are not allowed to reject this sheet.")
        self.status = SheetStatus.REJECTED
        now = timezone.now()
        self.rejected_at = now
        self.rejected_by = user
        # set approved_* also (legacy compatibility)
        self.approved_at = now
        self.approved_by = user
        self.save(
            update_fields=[
                "status",
                "rejected_at",
                "rejected_by",
                "approved_at",
                "approved_by",
            ]
        )

    def mark_purchased(self, user=None):
        if user is not None and not self.can_mark_purchased(user):
            raise ValidationError("You are not allowed to mark this sheet as purchased.")
        self.status = SheetStatus.PURCHASED
        now = timezone.now()
        self.purchased_at = now
        if user is not None:
            self.purchased_by = user
            self.save(update_fields=["status", "purchased_at", "purchased_by"])
        else:
            self.save(update_fields=["status", "purchased_at"])

    def save(self, *args, **kwargs):
        _assign_current_session(self)
        super().save(*args, **kwargs)


class ExpenseLine(models.Model):
    """
    Mstari mmoja wa matumizi kwenye ExpenseSheet.
    Session yake inapatikana kupitia sheet.academic_session.
    """

    sheet = models.ForeignKey(
        ExpenseSheet,
        on_delete=models.CASCADE,
        related_name="lines",
    )

    date = models.DateField(default=timezone.localdate)

    item_name = models.CharField(max_length=255)
    description = models.TextField(blank=True)

    quantity = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    unit = models.CharField(max_length=50, default="pcs")

    price_per_unit = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        default=Decimal("0.00"),
    )
    total_cost = models.DecimalField(
        max_digits=16,
        decimal_places=2,
        default=Decimal("0.00"),
    )

    attachment = models.FileField(
        upload_to=_line_upload,
        null=True,
        blank=True,
        help_text="Upload receipt: PDF, Word, or image.",
    )

    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["date", "id"]

    def __str__(self) -> str:
        return f"{self.item_name} ({self.quantity} {self.unit})"

    def save(self, *args, **kwargs):
        self.total_cost = (self.quantity or DEC_ZERO) * (self.price_per_unit or DEC_ZERO)
        super().save(*args, **kwargs)





# =====================================================================
# KITCHEN PURCHASE SHEETS - Fully aligned with ExpenseSheet flow
# =====================================================================
class KitchenPurchaseSheet(models.Model):
    """
    Sheet ya maombi na manunuzi ya vitu vya jikoni.
    Flow ni SAWA KABISA na ExpenseSheet:
    Draft → Submitted → Approved/Rejected → Purchased
    """
    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati sheet ilifunguliwa.",
    )
    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        related_name="kitchen_purchase_sheets",
        null=True,
        blank=True,
        help_text="Budget itakayolipiwa manunuzi haya ya jikoni.",
    )
    date = models.DateField(default=timezone.localdate)
    notes = models.TextField(blank=True)

    status = models.PositiveSmallIntegerField(
        choices=SheetStatus.choices,
        default=SheetStatus.DRAFT,
    )

    created = models.DateTimeField(auto_now_add=True)
    updated = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_at = models.DateTimeField(null=True, blank=True)
    purchased_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="kitchen_sheets_created",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="kitchen_sheets_approved",
    )
    rejected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="kitchen_sheets_rejected",
    )
    purchased_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="kitchen_sheets_purchased",
    )

    class Meta:
        permissions = [
            ("can_approve_kitchen_sheet", "Can approve kitchen purchase sheet"),
            ("can_mark_kitchen_purchased", "Can mark kitchen purchase sheet as purchased"),
        ]
        ordering = ["-date", "-id"]
        verbose_name = "Kitchen Purchase Sheet"
        verbose_name_plural = "Kitchen Purchase Sheets"

    def __str__(self) -> str:
        return f"Kitchen Sheet #{self.pk or '—'} - {self.date}"

    def get_absolute_url(self):
        from django.urls import reverse
        return reverse("kitchen_sheet_detail", args=[self.pk])

    @property
    def total_cost(self) -> Decimal:
        return (
            self.lines.aggregate(
                t=Coalesce(Sum("total_cost", output_field=DECIMAL), DEC_ZERO, output_field=DECIMAL)
            )["t"]
            or DEC_ZERO
        )

    @property
    def line_count(self) -> int:
        return self.lines.count()

    # ==================== Workflow Checks ====================
    def can_submit(self, user) -> bool:
        return self.status == SheetStatus.DRAFT and getattr(user, "is_authenticated", False)

    def can_approve(self, user) -> bool:
        return (
            self.status == SheetStatus.SUBMITTED
            and getattr(user, "is_authenticated", False)
            and (user.is_superuser or user.has_perm("expenditures.can_approve_kitchen_sheet"))
        )

    def can_mark_purchased(self, user) -> bool:
        return (
            self.status == SheetStatus.APPROVED
            and getattr(user, "is_authenticated", False)
            and (
                user.is_superuser
                or user.has_perm("expenditures.can_mark_kitchen_purchased")
                or user == self.created_by
            )
        )

    # ==================== Workflow Actions ====================
    def submit(self, user=None):
        if self.status != SheetStatus.DRAFT:
            raise ValidationError("Only draft sheets can be submitted.")
        self.status = SheetStatus.SUBMITTED
        self.submitted_at = timezone.now()
        if user and not self.created_by:
            self.created_by = user
        self.save(update_fields=["status", "submitted_at", "created_by"])

    def approve(self, user):
        if not self.can_approve(user):
            raise ValidationError("You are not allowed to approve this sheet.")
        self.status = SheetStatus.APPROVED
        self.approved_at = timezone.now()
        self.approved_by = user
        self.rejected_at = None
        self.rejected_by = None
        self.save(update_fields=["status", "approved_at", "approved_by", "rejected_at", "rejected_by"])

    def reject(self, user):
        if self.status not in (SheetStatus.SUBMITTED, SheetStatus.APPROVED):
            raise ValidationError("Only submitted or approved sheets can be rejected.")
        if not (user.is_superuser or user.has_perm("expenditures.can_approve_kitchen_sheet")):
            raise ValidationError("You are not allowed to reject this sheet.")
        self.status = SheetStatus.REJECTED
        self.rejected_at = timezone.now()
        self.rejected_by = user
        self.save(update_fields=["status", "rejected_at", "rejected_by"])

    def mark_purchased(self, user=None):
        if user is not None and not self.can_mark_purchased(user):
            raise ValidationError("You are not allowed to mark this sheet as purchased.")
        self.status = SheetStatus.PURCHASED
        self.purchased_at = timezone.now()
        if user is not None:
            self.purchased_by = user
        self.save(update_fields=["status", "purchased_at", "purchased_by"])

        # Notification (same as old behavior)
        title = "Kitchen purchase sheet purchased"
        msg = f"Kitchen sheet #{self.pk} on {self.date} has been marked as purchased. Total: {self.total_cost} TZS."
        try:
            url = self.get_absolute_url()
        except Exception:
            url = ""
        notify_superusers_purchase(title, msg, url=url)

    def save(self, *args, **kwargs):
        _assign_current_session(self)
        super().save(*args, **kwargs)


class KitchenPurchaseLine(models.Model):
    """
    Mstari mmoja wa bidhaa kwenye kitchen purchase sheet.
    """
    sheet = models.ForeignKey(
        KitchenPurchaseSheet,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    item_name = models.CharField(max_length=255)
    quantity = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    unit = models.CharField(max_length=50, default="kg")
    price_per_unit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    total_cost = models.DecimalField(max_digits=16, decimal_places=2, default=Decimal("0.00"))

    attachment = models.FileField(
        upload_to=_line_upload,
        null=True,
        blank=True,
        help_text="Upload receipt, invoice au quotation (hiari).",
    )
    created = models.DateTimeField(auto_now_add=True)
    modified = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.item_name} ({self.quantity} {self.unit})"

    def save(self, *args, **kwargs):
        self.total_cost = (self.quantity or DEC_ZERO) * (self.price_per_unit or DEC_ZERO)
        super().save(*args, **kwargs)


# =====================================================================
#  SIMPLE / LEGACY EXPENDITURE MODEL (for old reports)
# =====================================================================
class Expenditure(models.Model):
    """
    Simple/legacy expenditure entry kept for compatibility with old reports.
    Dashboard mpya inatumia ExpenseLine + Budget, lakini hii bado ipo.
    Hii pia tumei-attach na AcademicSession.
    """

    academic_session = models.ForeignKey(
        AcademicSession,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        help_text="Academic session wakati expenditure ilirekodiwa.",
    )

    sheet = models.ForeignKey(
        ExpenseSheet,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="legacy_expenditures",
    )
    date = models.DateField(default=timezone.localdate)
    description = models.CharField(max_length=255, blank=True)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))

    budget = models.ForeignKey(
        Budget,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="legacy_expenditures",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="legacy_expenditures_created",
    )

    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-id"]

    def __str__(self) -> str:
        return f"{self.date} - {self.total_cost} TZS"

    @property
    def amount(self) -> Decimal:
        return self.total_cost

    def save(self, *args, **kwargs):
        is_new = self.pk is None
        _assign_current_session(self)
        super().save(*args, **kwargs)

        if is_new and self.total_cost:
            session_name = self.academic_session.name if self.academic_session else "N/A"
            msg = (
                f"Legacy expenditure on {self.date}: {self.total_cost} TZS "
                f"(session {session_name})."
            )
            notify_superusers_purchase(
                title="New expenditure entry",
                message=msg,
                url="",
            )


# =====================================================================
#  NOTIFICATIONS
# =====================================================================
class Notification(models.Model):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="notifications",
    )
    title = models.CharField(max_length=255, blank=True)
    message = models.TextField(blank=True)
    url = models.CharField(max_length=500, blank=True)

    is_read = models.BooleanField(default=False)
    timestamp = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-timestamp"]

    def __str__(self) -> str:
        return self.title or (self.message[:50] if self.message else f"Notification #{self.pk}")


def notify_superusers_purchase(title: str, message: str, url: str = "") -> None:
    """
    Tuma notification kwa wote walio superuser.
    - title: subject fupi (max 255)
    - message: maelezo marefu kidogo
    - url: optional link ya kwenda kuona details (inatosha kuwa relative url)
    """
    User = get_user_model()
    title = (title or "")[:255]
    url = (url or "")[:500]
    for user in User.objects.filter(is_superuser=True):
        Notification.objects.create(
            user=user,
            title=title,
            message=message or "",
            url=url,
        )
