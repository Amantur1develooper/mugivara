# -*- coding: utf-8 -*-
"""Мелкая фоновая работа, которой нечего делать в ответе страницы."""

import logging
import threading

log = logging.getLogger(__name__)


def run_in_background(fn, *args, **kwargs):
    """Запускает функцию в отдельном потоке и закрывает за ней соединение.

    Поток демонский: если процесс перезапустят в этот момент, работа
    просто не доделается — всё, что здесь запускается, должно уметь
    повториться позже.

    Под тестами поток не поднимаем, а выполняем сразу: тестовая база
    sqlite живёт в памяти с общим кэшем, и посторонний поток, пишущий
    в неё параллельно, роняет чужие тесты ошибкой «database table is
    locked». Заодно результат становится предсказуемым — не нужно
    гадать, успела фоновая работа или нет.
    """
    from django.conf import settings
    if getattr(settings, "RUN_BACKGROUND_INLINE", False):
        try:
            fn(*args, **kwargs)
        except Exception:
            log.exception("фоновая задача упала: %s", getattr(fn, "__name__", fn))
        return

    def runner():
        try:
            fn(*args, **kwargs)
        except Exception:
            log.exception("фоновая задача упала: %s", getattr(fn, "__name__", fn))
        finally:
            from django.db import connections
            connections.close_all()

    threading.Thread(target=runner, daemon=True).start()
