# -*- coding: utf-8 -*-
"""Мелочи для страницы тарифов."""
from django import template

register = template.Library()


@register.filter
def som(value):
    """1200 → «1 200». Пробел неразрывный, чтобы цена не переносилась.

    Встроенного разделителя разрядов тут нет: intcomma ставит запятую,
    а в заголовке страницы написано «1 200 сом» — цифры в карточках
    должны выглядеть так же.
    """
    try:
        n = int(round(float(value)))
    except (TypeError, ValueError):
        return value
    return f"{n:,}".replace(",", " ")
