from django.apps import AppConfig

class IntegrationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "integrations"
    verbose_name = "Telegram и уведомления"

    def ready(self):
        from . import signals  # noqa
