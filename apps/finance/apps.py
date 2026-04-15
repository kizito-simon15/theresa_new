# apps/finance/apps.py
from __future__ import annotations

from django.apps import AppConfig


class FinanceConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.finance"
    verbose_name = "Finance"

    def ready(self) -> None:
        # Signals are registered inside finance.models
        return
