from django.apps import AppConfig


class BursorConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "bursor"

    def ready(self):
        # Import signal handlers and proxy models so ContentTypes exist
        from . import signals  # noqa
        from . import proxy_models  # noqa
    