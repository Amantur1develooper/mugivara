"""Настройки только для прогона тестов на sqlite: у локального пользователя
Postgres нет права создавать базу."""
from .settings import *  # noqa: F401,F403

DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}

# Фоновые потоки под тестами не поднимаем: база в памяти с общим кэшем,
# и посторонний поток, пишущий в неё параллельно, ронял чужие тесты
# ошибкой «database table is locked». См. core/background.py.
RUN_BACKGROUND_INLINE = True
