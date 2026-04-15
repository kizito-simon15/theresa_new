# apps/expenditures/forms.py
from __future__ import annotations

from decimal import Decimal

from django import forms
from django.db.models import DecimalField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce
from django.forms import BaseInlineFormSet, inlineformset_factory
from django.utils.translation import gettext_lazy as _

from .models import (
    BudgetLine,
    DailyConsumption,
    ExpenseLine,
    ExpenseSheet,
    KitchenPurchaseLine,
    KitchenPurchaseSheet,
    PriceBasis,
    ProcessedProduct,
    ProcessingBatch,
    SeasonalProduct,
    SeasonalPurchase,
    Unit,
)

# ──────────────────────────────────────────────────────────────────────────────
# Optional: Crispy Forms (Bootstrap 5) – auto-activated if installed
# ──────────────────────────────────────────────────────────────────────────────
try:  # noqa: SIM105
    from crispy_forms.helper import FormHelper
    from crispy_forms.layout import Column, Fieldset, Layout, Row

    CRISPY_FORMS_AVAILABLE = True
except Exception:  # pragma: no cover - optional
    FormHelper = object  # type: ignore
    Layout = Row = Column = Fieldset = object  # type: ignore
    CRISPY_FORMS_AVAILABLE = False


# ──────────────────────────────────────────────────────────────────────────────
# Global styling mixins – modern, consistent
# ──────────────────────────────────────────────────────────────────────────────
class StyledFormMixin:
    """
    Mixin ya kuongeza CSS classes / HTML5 attributes kwenye fields zote.
    """
    input_class = "form-control form-control-sm rounded-3 shadow-sm"
    select_class = "form-select form-select-sm rounded-3 shadow-sm"
    checkbox_class = "form-check-input"
    textarea_class = "form-control form-control-sm rounded-3 shadow-sm"
    date_class = "form-control form-control-sm rounded-3 shadow-sm"
    label_class = "form-label fw-semibold text-muted small"

    def _init_styling(self):
        for name, field in self.fields.items():
            widget = field.widget

            if field.label is None:
                field.label = name.replace("_", " ").title()

            # normalize date inputs
            if isinstance(widget, forms.DateInput):
                widget.input_type = "date"

            # default numeric step
            if isinstance(widget, forms.NumberInput):
                widget.attrs.setdefault("step", "0.01")

            if isinstance(widget, (forms.CheckboxInput, forms.CheckboxSelectMultiple)):
                css_class = self.checkbox_class
            elif isinstance(widget, (forms.Select, forms.SelectMultiple)):
                css_class = self.select_class
            elif isinstance(widget, forms.RadioSelect):
                css_class = "form-check-input"
            elif isinstance(widget, forms.Textarea):
                css_class = self.textarea_class
            else:
                css_class = self.input_class

            existing = widget.attrs.get("class", "")
            widget.attrs["class"] = f"{existing} {css_class}".strip()

            if isinstance(widget, (forms.TextInput, forms.Textarea)):
                widget.attrs.setdefault("autocomplete", "off")
                widget.attrs.setdefault("placeholder", field.label or name.title())

    def _init_crispy_helper(self, layout: Layout | None = None):
        if not CRISPY_FORMS_AVAILABLE:
            return
        self.helper = FormHelper()  # type: ignore[attr-defined]
        self.helper.form_tag = False
        self.helper.label_class = self.label_class
        self.helper.field_class = ""
        if layout is not None:
            self.helper.layout = layout


class StyledModelForm(StyledFormMixin, forms.ModelForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._init_styling()


# ──────────────────────────────────────────────────────────────────────────────
# Small helpers
# ──────────────────────────────────────────────────────────────────────────────
DEC2 = Decimal("0.00")
DEC3 = Decimal("0.000")

_DEC_DB = DecimalField(max_digits=18, decimal_places=3)
_ZERO_DB = Value(Decimal("0.000"), output_field=_DEC_DB)


def _to_decimal(x) -> Decimal:
    try:
        return Decimal(str(x))
    except Exception:
        return Decimal("0")


def _to_kg(unit: str, amount: Decimal, kg_per_bag: Decimal | None) -> Decimal:
    amount = amount or Decimal("0")
    if unit == Unit.KG:
        return amount
    # BAG
    if not kg_per_bag or kg_per_bag <= 0:
        return Decimal("0")
    return amount * kg_per_bag


def _safe_div(a: Decimal, b: Decimal) -> Decimal | None:
    try:
        if b and b > 0:
            return a / b
    except Exception:
        pass
    return None


# ──────────────────────────────────────────────────────────────────────────────
# Budget Line
# ──────────────────────────────────────────────────────────────────────────────
class BudgetLineForm(StyledModelForm):
    class Meta:
        model = BudgetLine
        fields = ["name"]
        widgets = {
            "name": forms.TextInput(attrs={"placeholder": _("Mfano: Stationery / Fuel / Repairs")}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(Layout(Row(Column("name", css_class="col-12 col-md-8"))))


# ──────────────────────────────────────────────────────────────────────────────
# Expense Sheet (header)
# ──────────────────────────────────────────────────────────────────────────────
class ExpenseSheetForm(StyledModelForm):
    class Meta:
        model = ExpenseSheet
        fields = ["budget", "budget_line", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "budget" in self.fields:
            b = self.fields["budget"]
            b.label = _("Budget (hiari)")
            b.required = False
            b.help_text = _("Optional: chagua budget ambayo mwisho wa siku itachajiwa matumizi haya.")

        bl = self.fields["budget_line"]
        bl.label = _("Budget line")
        bl.help_text = _("Aina ya matumizi (mf. Stationery, Fuel, Repairs, Utilities...).")
        if hasattr(bl, "empty_label"):
            bl.empty_label = _("---------")

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("budget", css_class="col-md-6"), Column("budget_line", css_class="col-md-6")),
                    Row(Column(Fieldset(_("Maelezo ya ziada"), "notes"), css_class="col-12")),
                )
            )


ExpenseSheetHeaderForm = ExpenseSheetForm


# ──────────────────────────────────────────────────────────────────────────────
# Expense Lines + Inline Formset
# ──────────────────────────────────────────────────────────────────────────────
class ExpenseLineForm(StyledModelForm):
    class Meta:
        model = ExpenseLine
        exclude = ["sheet", "total_cost", "created", "modified"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "text", "class": "field-pill date-input"}),
            "item_name": forms.TextInput(attrs={"class": "field-pill"}),
            "quantity": forms.NumberInput(attrs={"class": "field-pill field-pill-num"}),
            "unit": forms.TextInput(attrs={"class": "field-pill"}),
            "price_per_unit": forms.NumberInput(attrs={"class": "field-pill field-pill-num"}),
            "description": forms.Textarea(attrs={"rows": 2, "class": "field-pill"}),
            "attachment": forms.ClearableFileInput(attrs={"class": "form-control form-control-sm"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        f = self.fields

        if "item_name" in f:
            f["item_name"].widget.attrs.setdefault("placeholder", _("Mfano: A4 Photocopy Paper"))
        if "unit" in f:
            f["unit"].widget.attrs.setdefault("placeholder", _("pcs / ream / L / kg"))
        if "price_per_unit" in f:
            f["price_per_unit"].widget.attrs.setdefault("placeholder", _("Bei kwa unit"))
        if "quantity" in f:
            f["quantity"].widget.attrs.setdefault("placeholder", _("Idadi ya units"))
        if "attachment" in f:
            f["attachment"].label = _("Receipt / Attachment (hiari)")

        if not self.instance.pk and "date" in f:
            f["date"].initial = None


class BaseExpenseLineFormSet(BaseInlineFormSet):
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        non_deleted_count = 0
        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            if form.cleaned_data.get("DELETE", False):
                continue

            item_name = form.cleaned_data.get("item_name")
            price_per_unit = form.cleaned_data.get("price_per_unit")
            if item_name or price_per_unit:
                non_deleted_count += 1

        if non_deleted_count == 0:
            raise forms.ValidationError(_("Ongeza angalau mstari mmoja wa matumizi kabla ya kuendelea."))


ExpenseLineFormSet = inlineformset_factory(
    parent_model=ExpenseSheet,
    model=ExpenseLine,
    form=ExpenseLineForm,
    formset=BaseExpenseLineFormSet,
    extra=1,
    can_delete=True,
)


# ──────────────────────────────────────────────────────────────────────────────
# Seasonal Products & Purchases
# ──────────────────────────────────────────────────────────────────────────────
class SeasonalProductForm(StyledModelForm):
    class Meta:
        model = SeasonalProduct
        fields = ["name", "unit", "processable", "default_bag_weight_kg"]
        widgets = {"processable": forms.CheckboxInput()}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["name"].help_text = _("Mfano: Mahindi, Maharage, Mchele...")
        self.fields["unit"].help_text = _("Mfano: kg (default kwa hesabu za stock).")

        if "default_bag_weight_kg" in self.fields:
            self.fields["default_bag_weight_kg"].required = False
            self.fields["default_bag_weight_kg"].help_text = _("Hiari: Bag 1 = Kg ngapi kwa zao hili (itasaidia conversion).")
            self.fields["default_bag_weight_kg"].widget.attrs.setdefault("step", "0.001")

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("name", css_class="col-md-6"), Column("unit", css_class="col-md-2")),
                    Row(
                        Column("processable", css_class="col-md-3 mt-2"),
                        Column("default_bag_weight_kg", css_class="col-md-3"),
                    ),
                )
            )




from decimal import Decimal
from django import forms
from django.utils.translation import gettext_lazy as _

DEC0 = Decimal("0.000")

class SeasonalPurchaseForm(StyledModelForm):
    # Inline create product
    new_product_name = forms.CharField(required=False, label=_("New product name"),
        widget=forms.TextInput(attrs={"placeholder": _("Mfano: Mahindi ya njano, Maharage...")}))
    new_product_unit = forms.CharField(required=False, label=_("Unit"),
        widget=forms.TextInput(attrs={"placeholder": _("kg")}))
    new_product_processable = forms.BooleanField(required=False, initial=True, label=_("Processable (linasindikika)"),
        widget=forms.CheckboxInput())
    new_product_default_bag_weight_kg = forms.DecimalField(
        required=False,
        label=_("Default Bag 1 = Kg ngapi?"),
        min_value=Decimal("0.001"),
        widget=forms.NumberInput(attrs={"step": "0.001"}),
        help_text=_("Hiari: ukijaza, itawekwa kama default ya product."),
    )

    class Meta:
        model = SeasonalPurchase
        exclude = ["academic_session", "total_cost", "created"]
        widgets = {"date": forms.DateInput(attrs={"type": "date"}), "notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "product" in self.fields:
            self.fields["product"].required = False
            if hasattr(self.fields["product"], "empty_label"):
                self.fields["product"].empty_label = _("---------")

        # we keep these optional in UI, backend logic decides
        if "bag_weight" in self.fields:
            self.fields["bag_weight"].required = False
            self.fields["bag_weight"].widget.attrs.setdefault("step", "0.001")

        if "quantity" in self.fields:
            self.fields["quantity"].required = False
            self.fields["quantity"].widget.attrs.setdefault("step", "0.001")

    def _create_or_get_product(self) -> SeasonalProduct | None:
        name = (self.cleaned_data.get("new_product_name") or "").strip()
        unit = (self.cleaned_data.get("new_product_unit") or "").strip()
        processable = bool(self.cleaned_data.get("new_product_processable"))
        default_bag = self.cleaned_data.get("new_product_default_bag_weight_kg")

        if not name:
            return None

        existing = SeasonalProduct.objects.filter(name__iexact=name).first()
        if existing:
            if default_bag and not existing.default_bag_weight_kg:
                existing.default_bag_weight_kg = default_bag
                existing.save(update_fields=["default_bag_weight_kg"])
            return existing

        if not unit:
            unit = "kg"

        return SeasonalProduct.objects.create(
            name=name,
            unit=unit,
            processable=processable,
            default_bag_weight_kg=default_bag or None,
        )

    def clean(self):
        cleaned = super().clean()

        product = cleaned.get("product")
        name = (cleaned.get("new_product_name") or "").strip()
        unit = (cleaned.get("new_product_unit") or "").strip()

        if product and name:
            self.add_error("new_product_name", _("Umeshachagua product iliyopo. Futa selection ili uunde mpya."))

        if not product and not name:
            self.add_error("product", _("Chagua product au jaza taarifa za product mpya hapo chini."))

        if name and not unit:
            self.add_error("new_product_unit", _("Unit inahitajika ukiunda product mpya."))

        purchase_unit = (cleaned.get("purchase_unit") or Unit.KG)
        basis = (cleaned.get("price_basis") or PriceBasis.KG)
        basis = (str(basis)).lower().strip()  # "bag" | "kg"

        bags = int(cleaned.get("bags_count") or 0)
        bag_weight = cleaned.get("bag_weight")
        qty_kg = cleaned.get("quantity")
        price = cleaned.get("price_per_unit")

        if price is None or price <= 0:
            self.add_error("price_per_unit", _("Bei lazima iwe zaidi ya sifuri."))

        product_default_bag = getattr(product, "default_bag_weight_kg", None) if product else None
        new_default_bag = cleaned.get("new_product_default_bag_weight_kg")
        fallback_bag_weight = bag_weight or product_default_bag or new_default_bag

        # ✅ IMPORTANT CHANGE:
        # Per BAG => bag_weight & quantity NOT required.
        if basis == "bag":
            if bags <= 0:
                self.add_error("bags_count", _("Kwa Per BAG, bags_count lazima iwe zaidi ya sifuri."))

            # quantity: optional; set 0.000 if empty so model won't complain
            if qty_kg in (None, ""):
                cleaned["quantity"] = DEC0
            else:
                try:
                    cleaned["quantity"] = Decimal(str(qty_kg))
                except Exception:
                    cleaned["quantity"] = DEC0

            # If we CAN compute kg truth (optional), do it (but never error)
            if cleaned["quantity"] <= 0 and purchase_unit == Unit.BAG and bags > 0 and fallback_bag_weight and fallback_bag_weight > 0:
                cleaned["quantity"] = (Decimal(bags) * Decimal(str(fallback_bag_weight))).quantize(Decimal("0.000"))

            return cleaned

        # ✅ Per KG rules (need kg)
        if basis == "kg":
            # if user provided quantity, accept it
            q_ok = False
            try:
                q_val = Decimal(str(qty_kg)) if qty_kg not in (None, "") else Decimal("0")
                q_ok = q_val > 0
            except Exception:
                q_val = Decimal("0")

            if q_ok:
                cleaned["quantity"] = q_val.quantize(Decimal("0.000"))
                return cleaned

            # if quantity missing, allow compute from BAG+bag_weight/default
            if purchase_unit == Unit.BAG:
                if bags <= 0:
                    self.add_error("bags_count", _("Kwa Per KG ukiwa umechagua BAG, weka bags_count."))
                if not fallback_bag_weight or fallback_bag_weight <= 0:
                    self.add_error("bag_weight", _("Kwa Per KG, weka Bag 1 = Kg ngapi (au weka default kwa product)."))
                if bags > 0 and fallback_bag_weight and fallback_bag_weight > 0:
                    cleaned["quantity"] = (Decimal(bags) * Decimal(str(fallback_bag_weight))).quantize(Decimal("0.000"))
            else:
                self.add_error("quantity", _("Kwa Per KG, weka quantity (kg)."))

            # still ensure not None
            if cleaned.get("quantity") in (None, ""):
                cleaned["quantity"] = DEC0

        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)

        if getattr(obj, "product_id", None) is None:
            p = self._create_or_get_product()
            if p:
                obj.product = p

        # if new default bag is provided and bag_weight empty, keep it for later use (optional)
        if not obj.bag_weight:
            new_default_bag = self.cleaned_data.get("new_product_default_bag_weight_kg")
            if new_default_bag:
                obj.bag_weight = new_default_bag

        # ✅ guarantee quantity not None
        if obj.quantity in (None, ""):
            obj.quantity = DEC0

        if commit:
            obj.save()
            self.save_m2m()
        return obj




class SeasonalProductQuickForm(StyledModelForm):
    class Meta:
        model = SeasonalProduct
        fields = ["name", "unit", "processable", "default_bag_weight_kg"]
        widgets = {"processable": forms.CheckboxInput()}


# ──────────────────────────────────────────────────────────────────────────────
# Processed Products
# ──────────────────────────────────────────────────────────────────────────────
class ProcessedProductForm(StyledModelForm):
    class Meta:
        model = ProcessedProduct
        fields = ["name", "source_product", "unit", "default_bag_weight_kg"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "source_product" in self.fields:
            self.fields["source_product"].queryset = SeasonalProduct.objects.filter(processable=True).order_by("name")

        if "default_bag_weight_kg" in self.fields:
            self.fields["default_bag_weight_kg"].required = False
            self.fields["default_bag_weight_kg"].help_text = _("Hiari: Bag 1 = Kg ngapi kwa bidhaa hii (output bags conversion).")
            self.fields["default_bag_weight_kg"].widget.attrs.setdefault("step", "0.001")

        self.fields["name"].help_text = _("Mfano: Unga wa mahindi, Unga wa dona, Mchele uliosafishwa...")

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("name", css_class="col-md-6"), Column("source_product", css_class="col-md-6")),
                    Row(Column("unit", css_class="col-md-3"), Column("default_bag_weight_kg", css_class="col-md-3")),
                )
            )


# ──────────────────────────────────────────────────────────────────────────────
# Processing Batches
# ──────────────────────────────────────────────────────────────────────────────
class PurchaseChoiceField(forms.ModelChoiceField):
    """
    Label inaonyesha info ya purchase + remaining (kg & bags).
    """
    def label_from_instance(self, obj: SeasonalPurchase) -> str:
        pname = obj.product.name if obj.product_id else "—"
        d = getattr(obj, "date", None)
        dstr = d.strftime("%d %b %Y") if d else ""

        remaining_kg = getattr(obj, "remaining_kg", None)
        if remaining_kg is None:
            try:
                remaining_kg = obj.kg_remaining_for_processing
            except Exception:
                remaining_kg = Decimal("0")

        remaining_kg = _to_decimal(remaining_kg).quantize(Decimal("0.001"))

        try:
            bag_w = obj.get_bag_weight_kg()
        except Exception:
            bag_w = getattr(obj, "bag_weight", None)

        bags_txt = ""
        if bag_w and _to_decimal(bag_w) > 0:
            rem_bags = _safe_div(remaining_kg, _to_decimal(bag_w))
            if rem_bags is not None:
                bags_txt = f" ({rem_bags.quantize(Decimal('0.001'))} bags)"

        return f"{pname} • {dstr} • Available: {remaining_kg} kg{bags_txt}"


class PurchaseRadioSelect(forms.RadioSelect):
    """
    Inaweka data-* kwenye kila radio option ili template/JS iweze:
    - kuonyesha available quantity
    - kuonyesha unit conversions
    """
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.purchase_meta: dict[str, dict[str, str]] = {}

    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        opt = super().create_option(name, value, label, selected, index, subindex=subindex, attrs=attrs)
        key = str(value)
        meta = self.purchase_meta.get(key)
        if meta:
            opt["attrs"].update(
                {
                    "data-available-kg": meta.get("available_kg", ""),
                    "data-available-bags": meta.get("available_bags", ""),
                    "data-bag-weight": meta.get("bag_weight", ""),
                    "data-product": meta.get("product", ""),
                }
            )
        return opt


class ProcessingBatchForm(StyledModelForm):
    """
    ✅ FIX muhimu:
    - input_quantity & output_quantity ni REQUIRED kwenye model (kg truth),
      hivyo lazima ziondolewe kwenye form (exclude) na tuziwekee kwenye instance
      ndani ya clean().
    """
    source_purchase = PurchaseChoiceField(
        queryset=SeasonalPurchase.objects.none(),
        label=_("Chagua Raw Purchase (processable)"),
        widget=PurchaseRadioSelect(),
        required=True,
        empty_label=None,
    )

    class Meta:
        model = ProcessingBatch
        exclude = ["academic_session", "input_quantity", "output_quantity"]  # ✅ FIX
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        # safety (kama zikiingia kwa bahati mbaya)
        for k in ("input_quantity", "output_quantity"):
            if k in self.fields:
                self.fields[k].required = False
                self.fields[k].widget = forms.HiddenInput()

        if "input_unit" in self.fields:
            self.fields["input_unit"].label = _("Input unit")
        if "input_amount" in self.fields:
            self.fields["input_amount"].label = _("Kiasi cha raw (input)")
            self.fields["input_amount"].widget.attrs.setdefault("step", "0.001")
        if "input_bag_weight_kg" in self.fields:
            self.fields["input_bag_weight_kg"].label = _("Input: Bag 1 = Kg ngapi?")
            self.fields["input_bag_weight_kg"].required = False
            self.fields["input_bag_weight_kg"].widget.attrs.setdefault("step", "0.001")

        if "output_unit" in self.fields:
            self.fields["output_unit"].label = _("Output unit")
        if "output_amount" in self.fields:
            self.fields["output_amount"].label = _("Kiasi cha bidhaa (output)")
            self.fields["output_amount"].widget.attrs.setdefault("step", "0.001")
        if "output_bag_weight_kg" in self.fields:
            self.fields["output_bag_weight_kg"].label = _("Output: Bag 1 = Kg ngapi?")
            self.fields["output_bag_weight_kg"].required = False
            self.fields["output_bag_weight_kg"].widget.attrs.setdefault("step", "0.001")

        if "processing_fee" in self.fields:
            self.fields["processing_fee"].label = _("Gharama ya usindikaji (TZS)")

        # ✅ Filter purchases: processable + remaining_kg > 0
        qs = (
            SeasonalPurchase.objects.select_related("product")
            .filter(product__processable=True)
            .annotate(processed_kg=Coalesce(Sum("batches__input_quantity", output_field=_DEC_DB), _ZERO_DB))
            .annotate(
                remaining_kg=ExpressionWrapper(
                    Coalesce(F("quantity"), _ZERO_DB) - F("processed_kg"),
                    output_field=_DEC_DB,
                )
            )
            .filter(remaining_kg__gt=Decimal("0"))
            .order_by("-date", "-id")
        )
        self.fields["source_purchase"].queryset = qs

        # meta for JS
        meta: dict[str, dict[str, str]] = {}
        for p in qs:
            remaining_kg = _to_decimal(getattr(p, "remaining_kg", Decimal("0"))).quantize(Decimal("0.001"))
            try:
                bag_w = p.get_bag_weight_kg()
            except Exception:
                bag_w = getattr(p, "bag_weight", None)

            bags = ""
            if bag_w and _to_decimal(bag_w) > 0:
                rb = _safe_div(remaining_kg, _to_decimal(bag_w))
                if rb is not None:
                    bags = str(rb.quantize(Decimal("0.001")))

            meta[str(p.pk)] = {
                "available_kg": str(remaining_kg),
                "available_bags": bags,
                "bag_weight": str(bag_w or ""),
                "product": p.product.name if p.product_id else "",
            }

        w = self.fields["source_purchase"].widget
        if isinstance(w, PurchaseRadioSelect):
            w.purchase_meta = meta
            w.attrs.update({"class": "purchase-radio"})

        # processed_product: chujwa kwa raw product iliyochaguliwa
        if "processed_product" in self.fields:
            pp_qs = ProcessedProduct.objects.select_related("source_product").order_by("name")

            sp_id = (self.data.get("source_purchase") or "").strip()
            if not sp_id and getattr(self.instance, "source_purchase_id", None):
                sp_id = str(self.instance.source_purchase_id)

            if sp_id.isdigit():
                sp = qs.filter(pk=int(sp_id)).first()
                if sp and sp.product_id:
                    pp_qs = pp_qs.filter(source_product_id=sp.product_id)

            self.fields["processed_product"].queryset = pp_qs

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("source_purchase", css_class="col-12")),
                    Row(Column("processed_product", css_class="col-md-6"), Column("date", css_class="col-md-6")),
                    Row(
                        Column("input_unit", css_class="col-md-2"),
                        Column("input_amount", css_class="col-md-3"),
                        Column("input_bag_weight_kg", css_class="col-md-3"),
                        Column("output_unit", css_class="col-md-2"),
                        Column("output_amount", css_class="col-md-3"),
                        Column("output_bag_weight_kg", css_class="col-md-3"),
                    ),
                    Row(Column("processing_fee", css_class="col-md-4")),
                    Row(Column("notes", css_class="col-12")),
                )
            )

    def clean(self):
        cleaned = super().clean()

        sp: SeasonalPurchase | None = cleaned.get("source_purchase")
        pp: ProcessedProduct | None = cleaned.get("processed_product")

        in_unit = cleaned.get("input_unit") or Unit.KG
        in_amt = cleaned.get("input_amount")
        in_bw = cleaned.get("input_bag_weight_kg")

        out_unit = cleaned.get("output_unit") or Unit.KG
        out_amt = cleaned.get("output_amount")
        out_bw = cleaned.get("output_bag_weight_kg")

        if not sp:
            return cleaned

        if sp.product_id and not sp.product.processable:
            self.add_error("source_purchase", _("Hii purchase ni ya zao lisilosindikika (unprocessable)."))
            return cleaned

        if sp and pp and pp.source_product_id and sp.product_id and pp.source_product_id != sp.product_id:
            self.add_error("processed_product", _("Processed product haisababishwi na raw product hii."))
            return cleaned

        if in_amt is None or _to_decimal(in_amt) <= 0:
            self.add_error("input_amount", _("Input amount lazima iwe zaidi ya sifuri."))
            return cleaned

        if out_amt is None or _to_decimal(out_amt) <= 0:
            self.add_error("output_amount", _("Output amount lazima iwe zaidi ya sifuri."))
            return cleaned

        # input bag-weight fallback
        try:
            sp_bag_w = sp.get_bag_weight_kg()
        except Exception:
            sp_bag_w = getattr(sp, "bag_weight", None)

        prod_default = getattr(sp.product, "default_bag_weight_kg", None) if sp.product_id else None
        in_bw_effective = in_bw or sp_bag_w or prod_default

        if in_unit == Unit.BAG:
            if not in_bw_effective or _to_decimal(in_bw_effective) <= 0:
                self.add_error("input_bag_weight_kg", _("Weka Input bag weight (Bag 1 = Kg ngapi) au tumia default."))
                return cleaned

        # output bag-weight fallback
        pp_default = getattr(pp, "default_bag_weight_kg", None) if pp else None
        out_bw_effective = out_bw or pp_default

        if out_unit == Unit.BAG:
            if not out_bw_effective or _to_decimal(out_bw_effective) <= 0:
                self.add_error("output_bag_weight_kg", _("Weka Output bag weight (Bag 1 = Kg ngapi) au tumia default."))
                return cleaned

        input_kg = _to_kg(in_unit, _to_decimal(in_amt), _to_decimal(in_bw_effective) if in_unit == Unit.BAG else None)
        output_kg = _to_kg(out_unit, _to_decimal(out_amt), _to_decimal(out_bw_effective) if out_unit == Unit.BAG else None)

        if input_kg <= 0:
            self.add_error("input_amount", _("Input kg (computed) lazima iwe zaidi ya 0."))
            return cleaned
        if output_kg <= 0:
            self.add_error("output_amount", _("Output kg (computed) lazima iwe zaidi ya 0."))
            return cleaned

        used_kg = (
            sp.batches.exclude(pk=self.instance.pk).aggregate(
                t=Coalesce(Sum("input_quantity", output_field=_DEC_DB), _ZERO_DB)
            )["t"]
            or Decimal("0")
        )
        available_kg = (_to_decimal(sp.quantity) - _to_decimal(used_kg)) if sp.quantity is not None else Decimal("0")

        if available_kg <= 0:
            self.add_error("source_purchase", _("Hakuna kiasi kilichobaki kwenye purchase hii ku-process."))
            return cleaned

        if input_kg > available_kg:
            self.add_error(
                "input_amount",
                _("Umezidi kilichosalia. Available: %(a)s kg") % {"a": f"{available_kg.quantize(Decimal('0.001'))}"},
            )
            return cleaned

        # ✅ set kg truth fields required by the model
        self.instance.input_quantity = input_kg
        self.instance.output_quantity = output_kg

        # persist effective bag weights
        if in_unit == Unit.BAG and not cleaned.get("input_bag_weight_kg"):
            cleaned["input_bag_weight_kg"] = _to_decimal(in_bw_effective)
            self.instance.input_bag_weight_kg = _to_decimal(in_bw_effective)

        if out_unit == Unit.BAG and not cleaned.get("output_bag_weight_kg"):
            cleaned["output_bag_weight_kg"] = _to_decimal(out_bw_effective)
            self.instance.output_bag_weight_kg = _to_decimal(out_bw_effective)

        return cleaned


# ──────────────────────────────────────────────────────────────────────────────
# Daily Consumption (Processed / Raw)
# ──────────────────────────────────────────────────────────────────────────────
class DailyConsumptionForm(StyledModelForm):
    class Meta:
        model = DailyConsumption
        exclude = ["academic_session", "recorded_by"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "remarks": forms.Textarea(attrs={"rows": 2}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "processed_product" in self.fields:
            self.fields["processed_product"].required = False
            self.fields["processed_product"].help_text = _("Chagua kama unarekodi matumizi ya bidhaa iliyosindikwa.")

        if "seasonal_product" in self.fields:
            self.fields["seasonal_product"].required = False
            self.fields["seasonal_product"].help_text = _("Au chagua kama unarekodi matumizi ya raw product.")

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("date", css_class="col-md-3"), Column("quantity_used", css_class="col-md-3")),
                    Row(
                        Column(Fieldset(_("Bidhaa iliyosindikwa"), "processed_product"), css_class="col-md-6"),
                        Column(Fieldset(_("Bidhaa ya msimu (raw)"), "seasonal_product"), css_class="col-md-6"),
                    ),
                    Row(Column("remarks", css_class="col-12")),
                )
            )

    def clean(self):
        cleaned = super().clean()

        processed = cleaned.get("processed_product")
        seasonal = cleaned.get("seasonal_product")

        if processed and seasonal:
            raise forms.ValidationError(_("Chagua bidhaa MOJA tu: iliyosindikwa au ya msimu (raw), si zote mbili."))

        if not processed and not seasonal:
            raise forms.ValidationError(_("Chagua angalau bidhaa moja (iliyisindikwa AU ya msimu)."))

        qty = cleaned.get("quantity_used")
        if qty is not None and qty <= 0:
            self.add_error("quantity_used", _("Kiasi lazima kiwe zaidi ya sifuri."))

        return cleaned


# ──────────────────────────────────────────────────────────────────────────────
# Kitchen Purchase Sheet + Lines (Inline Formset) - Fully aligned with ExpenseSheet
# ──────────────────────────────────────────────────────────────────────────────
class KitchenPurchaseSheetForm(StyledModelForm):
    """
    Form ya header ya Kitchen Purchase Sheet.
    Sawa na ExpenseSheetForm kwa layout na labels.
    """
    class Meta:
        model = KitchenPurchaseSheet
        fields = ["budget", "date", "notes"]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date"}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if "budget" in self.fields:
            self.fields["budget"].label = _("Budget (hiari)")
            self.fields["budget"].required = False
            self.fields["budget"].help_text = _("Optional: chagua budget ambayo itachargeiwa manunuzi haya ya jikoni.")

        if "date" in self.fields:
            self.fields["date"].label = _("Tarehe ya maombi/manunuzi")

        if "notes" in self.fields:
            self.fields["notes"].label = _("Maelezo ya ziada")

        if CRISPY_FORMS_AVAILABLE:
            self._init_crispy_helper(
                Layout(
                    Row(Column("budget", css_class="col-md-6"), Column("date", css_class="col-md-6")),
                    Row(Column(Fieldset(_("Maelezo ya ziada"), "notes"), css_class="col-12")),
                )
            )


class KitchenPurchaseLineForm(StyledModelForm):
    """
    Form ya mstari mmoja wa bidhaa jikoni.
    """
    class Meta:
        model = KitchenPurchaseLine
        exclude = ["sheet", "total_cost", "created", "modified"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        f = self.fields
        if "item_name" in f:
            f["item_name"].widget.attrs.setdefault("placeholder", _("Mfano: Sukari, Mafuta ya kupikia, Mchele"))
        if "unit" in f:
            f["unit"].widget.attrs.setdefault("placeholder", _("kg / L / pcs / packet"))
        if "quantity" in f:
            f["quantity"].widget.attrs.setdefault("placeholder", _("Idadi ya units"))
            f["quantity"].widget.attrs.setdefault("step", "0.01")
        if "price_per_unit" in f:
            f["price_per_unit"].widget.attrs.setdefault("placeholder", _("Bei kwa unit"))
            f["price_per_unit"].widget.attrs.setdefault("step", "0.01")
        if "attachment" in f:
            f["attachment"].label = _("Receipt / Quotation (hiari)")

    def clean(self):
        cleaned = super().clean()

        qty = cleaned.get("quantity")
        price = cleaned.get("price_per_unit")

        if qty is not None and qty <= 0:
            self.add_error("quantity", _("Kiasi lazima kiwe zaidi ya sifuri."))

        if price is not None and price <= 0:
            self.add_error("price_per_unit", _("Bei lazima iwe zaidi ya sifuri."))

        return cleaned


class BaseKitchenPurchaseLineFormSet(BaseInlineFormSet):
    """
    Validation: lazima kuwe na angalau line moja
    """
    def clean(self):
        super().clean()
        if any(self.errors):
            return

        non_deleted_count = 0
        for form in self.forms:
            if not hasattr(form, "cleaned_data"):
                continue
            if form.cleaned_data.get("DELETE", False):
                continue

            item_name = form.cleaned_data.get("item_name")
            price_per_unit = form.cleaned_data.get("price_per_unit")
            if item_name or price_per_unit:
                non_deleted_count += 1

        if non_deleted_count == 0:
            raise forms.ValidationError(_("Ongeza angalau mstari mmoja wa bidhaa kabla ya kuendelea."))


KitchenPurchaseLineFormSet = inlineformset_factory(
    parent_model=KitchenPurchaseSheet,
    model=KitchenPurchaseLine,
    form=KitchenPurchaseLineForm,
    formset=BaseKitchenPurchaseLineFormSet,
    extra=1,
    can_delete=True,
)