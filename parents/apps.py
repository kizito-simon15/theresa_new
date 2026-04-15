from django.apps import AppConfig


class ParentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "parents"   # kama app ni apps.parents, badili kuwa "apps.parents"

    def ready(self):
        from . import signals  # noqa