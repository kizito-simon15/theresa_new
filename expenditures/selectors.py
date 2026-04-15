from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from django.db.models import Count, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import DailyConsumption, Notification, ProcessedProduct, SeasonalProduct
from .utils import OUT_DEC, D0

DECIMAL = OUT_DEC
DEC_ZERO = D0


@dataclass(frozen=True)
class StockDashboardPayload:
    raw_rows: list[dict[str, Any]]
    processed_rows: list[Any]
    low_raw_count: int
    low_processed_count: int
    total_raw_items: int
    total_processed_items: int
    total_raw_kg: Any
    total_processed_kg: Any
    q: str
    today: Any


def build_stock_dashboard_payload(q: str = "") -> StockDashboardPayload:
    today = timezone.localdate()
    cutoff = today - timedelta(days=30)
    raw_vel = (
        DailyConsumption.objects.filter(seasonal_product__isnull=False, date__gte=cutoff)
        .values("seasonal_product__id")
        .annotate(cons30=Coalesce(Sum("quantity_used", output_field=DECIMAL), DEC_ZERO))
    )
    vel_map = {row["seasonal_product__id"]: float(row["cons30"] or 0) / 30.0 for row in raw_vel}

    raw_products = SeasonalProduct.objects.order_by("name")
    processed_products = ProcessedProduct.objects.order_by("name")
    if q:
        raw_products = raw_products.filter(name__icontains=q)
        processed_products = processed_products.filter(name__icontains=q)

    raw_rows: list[dict[str, Any]] = []
    total_raw_kg = DEC_ZERO
    low_raw_count = 0
    for product in raw_products:
        stock_raw = product.stock_raw or DEC_ZERO
        total_raw_kg += stock_raw
        daily_rate = vel_map.get(product.id, 0.0)
        days_of_cover = (float(stock_raw) / daily_rate) if daily_rate > 0 else float("inf")
        is_low = stock_raw <= DEC_ZERO or (days_of_cover != float("inf") and days_of_cover <= 14)
        if is_low:
            low_raw_count += 1
        raw_rows.append(
            {
                "obj": product,
                "stock_raw": stock_raw,
                "days_of_cover": days_of_cover,
                "days_of_cover_display": "∞" if days_of_cover == float("inf") else f"{days_of_cover:.1f}",
                "daily_rate": daily_rate,
                "is_low": is_low,
            }
        )

    processed_rows = list(processed_products)
    total_processed_kg = sum((row.stock_on_hand or DEC_ZERO) for row in processed_rows) if processed_rows else DEC_ZERO
    low_processed_count = sum(1 for row in processed_rows if (row.stock_on_hand or DEC_ZERO) <= DEC_ZERO)

    return StockDashboardPayload(
        raw_rows=raw_rows,
        processed_rows=processed_rows,
        low_raw_count=low_raw_count,
        low_processed_count=low_processed_count,
        total_raw_items=len(raw_rows),
        total_processed_items=len(processed_rows),
        total_raw_kg=total_raw_kg,
        total_processed_kg=total_processed_kg,
        q=q,
        today=today,
    )


def notification_summary_for(user, unread_only: bool | None = None):
    qs = user.notifications.order_by("-timestamp")
    if unread_only is True:
        qs = qs.filter(is_read=False)
    elif unread_only is False:
        qs = qs.filter(is_read=True)
    return {
        "unread": user.notifications.filter(is_read=False).count(),
        "total": user.notifications.count(),
        "rows": qs,
    }
