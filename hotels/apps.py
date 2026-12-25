from django.apps import AppConfig


class HotelsConfig(AppConfig):
    name = 'hotels'
    verbose_name = "Отели"

    def ready(self):
        from . import signals  # noqa: F401
