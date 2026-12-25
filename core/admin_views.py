# -*- coding: utf-8 -*-
"""Свои страницы внутри админки.

Пока одна — реестр заведений. Нужна потому, что клиент платформы живёт
в одном из шестнадцати приложений, и найти его, не помня направления,
через стандартную админку нельзя: пришлось бы открыть шестнадцать
списков подряд.

Страницы подключены в config/urls.py перед admin.site.urls и обёрнуты в
admin.site.admin_view — вход, права и редирект на логин достаются
даром, как у любой страницы админки.
"""
from django.contrib import admin
from django.shortcuts import render

from core.admin_dashboard import VERTICALS, venue_rows


STATUSES = (
    ("", "Все"),
    ("active", "Работают"),
    ("inactive", "Выключены"),
    ("suspended", "Отключены за неоплату"),
)


def venues(request):
    query = (request.GET.get("q") or "").strip()
    vertical = request.GET.get("v") or ""
    status = request.GET.get("status") or ""

    rows = venue_rows(query=query, vertical=vertical, status=status)

    context = {
        **admin.site.each_context(request),
        "title": "Все заведения",
        "rows": rows,
        "verticals": VERTICALS,
        "statuses": STATUSES,
        "query": query,
        "cur_vertical": vertical,
        "cur_status": status,
        "count_active": sum(1 for r in rows if r["state"] == "active"),
        "count_suspended": sum(1 for r in rows if r["state"] == "suspended"),
        "count_inactive": sum(1 for r in rows if r["state"] == "inactive"),
    }
    return render(request, "admin/webordo/venues.html", context)
