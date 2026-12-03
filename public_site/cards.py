# -*- coding: utf-8 -*-
"""Карточка заведения — одна на главную и на каталог.

Раньше главная и /restaurants/ собирали карточки по-своему и показывали
разное про одно и то же заведение. Теперь формат один.
"""


def build_restaurant_cards(restaurants):
    """[{obj, is_open, has_delivery, …}] по готовому queryset'у.

    Ожидает, что филиалы уже подтянуты через prefetch_related("branches"),
    иначе на каждое заведение уйдёт отдельный запрос.
    """
    cards = []
    for r in restaurants:
        branches = [b for b in r.branches.all() if b.is_active]
        if not branches:
            continue

        delivery_branches = [b for b in branches if b.delivery_enabled]
        min_order = min((b.min_order_amount for b in delivery_branches), default=None)
        min_fee = min((b.delivery_fee for b in delivery_branches), default=None)
        free_from = min(
            (b.free_delivery_from for b in delivery_branches
             if b.free_delivery_from and b.free_delivery_from > 0),
            default=None,
        )

        # Часы показываем, только если у всех филиалов одинаково: иначе
        # цифра на карточке будет врать про половину точек.
        hours = set()
        for b in branches:
            if b.is_open_24h:
                hours.add("24/7")
            elif b.open_time and b.close_time:
                hours.add(f"{b.open_time.strftime('%H:%M')}–{b.close_time.strftime('%H:%M')}")
        hours_text = list(hours)[0] if len(hours) == 1 else None

        cover = next((b.cover_photo for b in branches if b.cover_photo), None)
        promo_photo = next((b.promo_photo for b in branches if b.promo_photo), None)

        cats = list(r.food_categories.all())

        # Рейтинг показываем только осмысленный. У части заведений в это
        # поле вбиты числа вроде 12 и 51 — со звёздочкой это читается как
        # ошибка, поэтому бейдж прячем, пока данные не поправят.
        rating = r.rating or 0
        rating_ok = 0 < rating <= 5
        cards.append({
            "obj": r,
            "is_open": any(b.is_open_now() for b in branches),
            "has_delivery": bool(delivery_branches),
            "min_order": min_order,
            "min_fee": min_fee,
            "free_delivery_from": free_from,
            "hours_text": hours_text,
            "branches_count": len(branches),
            "cover": cover,
            "promo_photo": promo_photo,
            "cats": cats,
            "rating_ok": rating_ok,
            # Для фильтра на клиенте: класть в data-атрибут карточки.
            "cat_slugs": " ".join(c.slug for c in cats),
        })
    return cards
