# -*- coding: utf-8 -*-
"""Теги для главной страницы админки.

Считать цифры тегом, а не во view, пришлось потому, что главную рисует
django.contrib.admin.AdminSite.index — чужой view, который мы не
переопределяем. Подменять весь AdminSite ради трёх чисел дороже: в
проекте 128 моделей зарегистрированы через @admin.register на
admin.site, и любая ошибка в подмене сломает всю админку разом.
"""
from django import template

from core import admin_dashboard

register = template.Library()


@register.simple_tag
def webordo_stats():
    return admin_dashboard.dashboard_stats()


@register.simple_tag
def webordo_attention():
    return admin_dashboard.attention_items()


@register.simple_tag
def webordo_verticals():
    return admin_dashboard.vertical_counts()


@register.simple_tag
def webordo_sections(app_list):
    return admin_dashboard.grouped_apps(app_list)


@register.filter
def som(value):
    """1200 → «1 200» с неразрывным пробелом: цифры не должны переноситься."""
    try:
        return f"{int(value):,}".replace(",", " ")
    except (TypeError, ValueError):
        return value
