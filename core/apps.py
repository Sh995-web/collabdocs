from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "CollabDocs"

    def ready(self):
        # Connect post_save receivers (see core/signals.py).
        from . import signals  # noqa: F401
