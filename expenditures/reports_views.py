# apps/expenditures/reports_views.py
from __future__ import annotations

import calendar
import io
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final, Iterable, Iterator

from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Count, Sum, Value
from django.db.models.functions import Coalesce, TruncMonth
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

try:
    from weasyprint import CSS, HTML
    WEASYPRINT_AVAILABLE = True
except Exception:  # pragma: no cover - optional runtime dependency
    CSS = HTML = None
    WEASYPRINT_AVAILABLE = False

from apps.finance.models import Budget
from .models import (
    Expenditure,
    ExpenseLine,
    KitchenPurchaseLine,
    ProcessingBatch,
    SeasonalPurchase,
    SheetStatus,
)
from .utils import OUT_DEC, D0

# ──────────────────── numeric helpers ────────────────────
DECIMAL: Final = OUT_DEC
DEC_ZERO: Final = D0
ZERO_VAL: Final = Value(DEC_ZERO, output_field=DECIMAL)


# ─────────────────────────────────────────────────────────
# Date helpers
# ─────────────────────────────────────────────────────────
def _parse_int(x: Any, default: int) -> int:
    try:
        return int(x)
    except Exception:
        return default


def _add_months(y: int, m: int, delta: int) -> tuple[int, int]:
    t = (y * 12 + (m - 1)) + delta
    ny = t // 12
    nm = (t % 12) + 1
    return ny, nm


def _month_start(y: int, m: int) -> date:
    return date(y, m, 1)


def _range_from_scope(request: HttpRequest) -> tuple[str, date, date, dict[str, Any]]:
    g = request.GET
    today = timezone.localdate()

    scope = (g.get("scope") or "month").strip().lower()
    year = _parse_int(g.get("year"), today.year)

    month = _parse_int(g.get("month"), today.month)
    if month < 1 or month > 12:
        month = today.month

    end_year = _parse_int(g.get("end_year"), today.year)
    end_month = _parse_int(g.get("end_month"), today.month)
    if end_month < 1 or end_month > 12:
        end_month = today.month

    if scope == "year":
        start = date(year, 1, 1)
        end = date(year + 1, 1, 1)
        label = f"Year {year}"
    elif scope == "6m":
        end_start = _month_start(end_year, end_month)
        ny, nm = _add_months(end_year, end_month, 1)
        end = _month_start(ny, nm)
        sy, sm = _add_months(end_year, end_month, -5)
        start = _month_start(sy, sm)
        label = f"Last 6 months (ending {end_start.strftime('%b %Y')})"
    else:
        start = _month_start(year, month)
        ny, nm = _add_months(year, month, 1)
        end = _month_start(ny, nm)
        label = f"{start.strftime('%B %Y')}"

    f = {"scope": scope, "year": year, "month": month, "end_year": end_year, "end_month": end_month}
    return label, start, end, f


def _month_ticks(start: date, end: date) -> list[date]:
    out: list[date] = []
    y, m = start.year, start.month
    cur = _month_start(y, m)
    while cur < end:
        out.append(cur)
        y, m = _add_months(y, m, 1)
        cur = _month_start(y, m)
    return out


def _money_sum(qs, field_name: str) -> Decimal:
    return qs.aggregate(t=Coalesce(Sum(field_name, output_field=DECIMAL), ZERO_VAL))["t"] or DEC_ZERO


def _monthly_series(qs, date_field: str, value_field: str, start: date, end: date) -> dict[date, float]:
    rows = (
        qs.filter(**{f"{date_field}__gte": start, f"{date_field}__lt": end})
        .annotate(m=TruncMonth(date_field))
        .values("m")
        .annotate(v=Coalesce(Sum(value_field, output_field=DECIMAL), ZERO_VAL))
        .order_by("m")
    )
    out: dict[date, float] = {}
    for r in rows:
        m = r["m"]
        mdate = m.date() if hasattr(m, "date") else m
        out[mdate] = float(r["v"] or 0)
    return out


def _status_filter(raw: str) -> tuple[str, list[int]]:
    """
    status=approved|purchased|both
    ✅ default = both (robust, inaonyesha data nyingi zaidi)
    """
    s = (raw or "both").strip().lower()
    if s == "approved":
        return "approved", [SheetStatus.APPROVED]
    if s == "purchased":
        return "purchased", [SheetStatus.PURCHASED]
    return "both", [SheetStatus.APPROVED, SheetStatus.PURCHASED]


@dataclass
class TxRow:
    date: date
    kind: str
    ref: str
    description: str
    budget: str
    amount: Decimal


class ExpenditureReportsDashboardView(LoginRequiredMixin, TemplateView):
    """
    ✅ Robust modern dashboard (like kitchen):
    - Theme toggle (light/dark)
    - AJAX filtering (jQuery) -> returns partial HTML
    - Charts: trend + category share
    - Breakdowns: top + by budget + recent
    - Export PDF only
    """
    template_name = "expenditures/reports/dashboard.html"
    partial_template_name = "expenditures/reports/_dashboard_body.html"

    def get(self, request, *args, **kwargs):
        # AJAX: return partial only
        if request.headers.get("x-requested-with") == "XMLHttpRequest" or request.GET.get("ajax") == "1":
            ctx = self.get_context_data(**kwargs)
            html = render_to_string(self.partial_template_name, ctx, request=request)
            return JsonResponse({"ok": True, "html": html})
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)

        label, start, end, f = _range_from_scope(self.request)
        budget_id = (self.request.GET.get("budget") or "").strip() or None
        status_key, statuses = _status_filter(self.request.GET.get("status") or "both")
        include_legacy = (self.request.GET.get("include_legacy") or "").strip() == "1"

        # Base querysets
        exp = ExpenseLine.objects.select_related("sheet__budget", "sheet__budget_line").filter(
            sheet__status__in=statuses,
            date__gte=start,
            date__lt=end,
        )
        kit = KitchenPurchaseLine.objects.select_related("sheet__budget").filter(
            sheet__status__in=statuses,
            sheet__date__gte=start,
            sheet__date__lt=end,
        )
        sea = SeasonalPurchase.objects.select_related("budget", "product").filter(date__gte=start, date__lt=end)
        proc = ProcessingBatch.objects.select_related("source_purchase__budget", "processed_product").filter(
            date__gte=start,
            date__lt=end,
        )
        leg = Expenditure.objects.select_related("budget", "sheet").filter(date__gte=start, date__lt=end)

        if budget_id:
            exp = exp.filter(sheet__budget_id=budget_id)
            kit = kit.filter(sheet__budget_id=budget_id)
            sea = sea.filter(budget_id=budget_id)
            proc = proc.filter(source_purchase__budget_id=budget_id)
            leg = leg.filter(budget_id=budget_id)

        # Totals
        total_exp = _money_sum(exp, "total_cost")
        total_kit = _money_sum(kit, "total_cost")
        total_sea = _money_sum(sea, "total_cost")
        total_proc = _money_sum(proc, "processing_fee")
        total_leg = _money_sum(leg, "total_cost") if include_legacy else DEC_ZERO
        grand_total = (total_exp + total_kit + total_sea + total_proc + total_leg) or DEC_ZERO

        # Counts (for tiles/subs)
        count_exp = exp.count()
        count_kit = kit.count()
        count_sea = sea.count()
        count_proc = proc.count()

        # Monthly chart
        ticks = _month_ticks(start, end)
        labels = [d.strftime("%b %Y") for d in ticks]

        s_exp = _monthly_series(exp, "date", "total_cost", start, end)
        s_kit = _monthly_series(kit, "sheet__date", "total_cost", start, end)
        s_sea = _monthly_series(sea, "date", "total_cost", start, end)
        s_proc = _monthly_series(proc, "date", "processing_fee", start, end)
        s_leg = _monthly_series(leg, "date", "total_cost", start, end) if include_legacy else {}

        chart_exp = [s_exp.get(d, 0.0) for d in ticks]
        chart_kit = [s_kit.get(d, 0.0) for d in ticks]
        chart_sea = [s_sea.get(d, 0.0) for d in ticks]
        chart_proc = [s_proc.get(d, 0.0) for d in ticks]
        chart_leg = [s_leg.get(d, 0.0) for d in ticks]
        chart_total = [a + b + c + d + e for a, b, c, d, e in zip(chart_exp, chart_kit, chart_sea, chart_proc, chart_leg)]

        # Share (donut)
        share_labels = ["Expense", "Kitchen", "Seasonal", "Processing"] + (["Legacy"] if include_legacy else [])
        share_values = [float(total_exp), float(total_kit), float(total_sea), float(total_proc)] + ([float(total_leg)] if include_legacy else [])

        # Top breakdowns
        top_budget_lines = list(
            exp.values("sheet__budget_line__name")
            .annotate(total=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL))
            .order_by("-total")[:12]
        )
        top_kitchen_items = list(
            kit.values("item_name")
            .annotate(total=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL), lines=Count("id"))
            .order_by("-total")[:12]
        )
        top_seasonal = list(
            sea.values("product__name")
            .annotate(total=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL))
            .order_by("-total")[:12]
        )
        top_processing = list(
            proc.values("processed_product__name")
            .annotate(total=Coalesce(Sum("processing_fee", output_field=DECIMAL), ZERO_VAL))
            .order_by("-total")[:12]
        )

        # Spend by budget (ALL categories)
        by_budget_map: dict[str, Decimal] = defaultdict(lambda: DEC_ZERO)

        for r in exp.values("sheet__budget__name").annotate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)):
            by_budget_map[r["sheet__budget__name"] or "—"] += (r["t"] or DEC_ZERO)

        for r in kit.values("sheet__budget__name").annotate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)):
            by_budget_map[r["sheet__budget__name"] or "—"] += (r["t"] or DEC_ZERO)

        for r in sea.values("budget__name").annotate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)):
            by_budget_map[r["budget__name"] or "—"] += (r["t"] or DEC_ZERO)

        for r in proc.values("source_purchase__budget__name").annotate(
            t=Coalesce(Sum("processing_fee", output_field=DECIMAL), ZERO_VAL)
        ):
            by_budget_map[r["source_purchase__budget__name"] or "—"] += (r["t"] or DEC_ZERO)

        if include_legacy:
            for r in leg.values("budget__name").annotate(t=Coalesce(Sum("total_cost", output_field=DECIMAL), ZERO_VAL)):
                by_budget_map[r["budget__name"] or "—"] += (r["t"] or DEC_ZERO)

        by_budget_all = [{"name": k, "total": v} for k, v in by_budget_map.items()]
        by_budget_all.sort(key=lambda x: x["total"], reverse=True)
        by_budget_all = by_budget_all[:12]

        # Recent transactions (preview)
        recent: list[TxRow] = []
        for r in exp.order_by("-date", "-id")[:60]:
            recent.append(
                TxRow(
                    date=r.date,
                    kind="Expense",
                    ref=f"Sheet #{r.sheet_id}",
                    description=r.item_name or "",
                    budget=getattr(getattr(r.sheet, "budget", None), "name", "") or "",
                    amount=r.total_cost or DEC_ZERO,
                )
            )
        for r in kit.order_by("-sheet__date", "-id")[:50]:
            recent.append(
                TxRow(
                    date=r.sheet.date,
                    kind="Kitchen",
                    ref=f"Kitchen #{r.sheet_id}",
                    description=r.item_name or "",
                    budget=getattr(getattr(r.sheet, "budget", None), "name", "") or "",
                    amount=r.total_cost or DEC_ZERO,
                )
            )
        for r in sea.order_by("-date", "-id")[:40]:
            recent.append(
                TxRow(
                    date=r.date,
                    kind="Seasonal",
                    ref=f"Purchase #{r.id}",
                    description=getattr(getattr(r, "product", None), "name", "") or "",
                    budget=getattr(getattr(r, "budget", None), "name", "") or "",
                    amount=r.total_cost or DEC_ZERO,
                )
            )
        for r in proc.order_by("-date", "-id")[:40]:
            recent.append(
                TxRow(
                    date=r.date,
                    kind="Processing",
                    ref=f"Batch #{r.id}",
                    description=getattr(getattr(r, "processed_product", None), "name", "") or "",
                    budget=getattr(getattr(getattr(r, "source_purchase", None), "budget", None), "name", "") or "",
                    amount=r.processing_fee or DEC_ZERO,
                )
            )
        if include_legacy:
            for r in leg.order_by("-date", "-id")[:30]:
                recent.append(
                    TxRow(
                        date=r.date,
                        kind="Legacy",
                        ref=f"Legacy #{r.id}",
                        description=r.description or "",
                        budget=getattr(getattr(r, "budget", None), "name", "") or "",
                        amount=r.total_cost or DEC_ZERO,
                    )
                )

        recent.sort(key=lambda x: (x.date, x.amount), reverse=True)
        recent = recent[:120]

        # Export PDF URL (keep filters)
        q = self.request.GET.copy()
        q.pop("page", None)
        pdf_url = f"{reverse('exp_reports_export_pdf')}?{q.urlencode()}"

        # year choices
        y_now = timezone.localdate().year
        year_choices = list(range(y_now + 1, y_now - 6, -1))

        ctx.update(
            range_label=label,
            start=start,
            end=end,
            filters=f,
            status_key=status_key,
            include_legacy=include_legacy,
            selected_budget_id=str(budget_id or ""),
            budgets=Budget.objects.only("id", "name").order_by("name"),
            year_choices=year_choices,

            # totals
            total_exp=total_exp,
            total_kit=total_kit,
            total_sea=total_sea,
            total_proc=total_proc,
            total_leg=total_leg,
            grand_total=grand_total,

            # counts
            count_exp=count_exp,
            count_kit=count_kit,
            count_sea=count_sea,
            count_proc=count_proc,

            # charts
            chart_labels=labels,
            chart_exp=chart_exp,
            chart_kit=chart_kit,
            chart_sea=chart_sea,
            chart_proc=chart_proc,
            chart_leg=chart_leg,
            chart_total=chart_total,
            share_labels=share_labels,
            share_values=share_values,

            # breakdowns
            top_budget_lines=top_budget_lines,
            top_kitchen_items=top_kitchen_items,
            top_seasonal=top_seasonal,
            top_processing=top_processing,
            by_budget_all=by_budget_all,

            # preview
            recent=recent,

            # export
            export_pdf_url=pdf_url,
            printed_at=timezone.localtime(),
        )
        return ctx


class ExpenditureReportsExportPDFView(LoginRequiredMixin, View):
    def get(self, request: HttpRequest, *args, **kwargs) -> HttpResponse:
        dash = ExpenditureReportsDashboardView()
        dash.request = request
        ctx = dash.get_context_data()
        html = render_to_string("expenditures/reports/report_pdf.html", ctx, request=request)
        if not WEASYPRINT_AVAILABLE:
            return HttpResponse(html)
        pdf = HTML(string=html, base_url=request.build_absolute_uri("/")).write_pdf(
            stylesheets=[CSS(string="@page { size: A4; margin: 16mm 14mm 18mm 14mm; }")]
        )
        filename = f"expenditures_report_{ctx['start'].isoformat()}_to_{ctx['end'].isoformat()}.pdf"
        resp = HttpResponse(pdf, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="{filename}"'
        return resp