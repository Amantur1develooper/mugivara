"""Настройки только для прогона тестов на sqlite: у локального пользователя
Postgres нет права создавать базу."""
from .settings import *  # noqa: F401,F403

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
