# -*- coding: utf-8 -*-
"""Карточки магазинов для витрины.

Магазин выбирают глазами так же, как кафе: сначала смотрят на товар, и
только потом — чей он. Поэтому карточка устроена как у заведений: сверху
фотография товара-визитки, поверх неё маленький логотип, ниже название и
всё остальное. Логотип во всю карточку, как было раньше, ничего не
говорит о том, что внутри.

Разметка общая с заведениями (templates/public_site/_shop_card.html
использует те же классы .rc*), поэтому и данные собираем в такой же
словарь.
"""
from decimal import Decimal


def featured_products(store_ids, days=60):
    """{store_id: StoreProduct} — чем магазин представлен на витрине.

    Порядок выбора:
      1. самый заказываемый товар за последние `days` дней;
      2. иначе — любой товар с фотографией;
      3. иначе — ничего: пустая карточка честнее чужой картинки.

    Два запроса на всю витрину независимо от числа магазинов: карточек
    на главной десяток, и каждой лезть в базу отдельно нельзя.
    """
    from datetime import timedelta

    from django.db.models import Count
    from django.utils import timezone

    from shops.models import StoreOrderItem, StoreProduct

    ids = list(store_ids)
    if not ids:
        return {}

    # ── 1. Что чаще заказывают ───────────────────────────────────────────
    since = timezone.now() - timedelta(days=days)
    popular = {}
    rows = (StoreOrderItem.objects
            .filter(product__store_id__in=ids, order__created_at__gte=since)
            .values("product__store_id", "product_id")
            .annotate(n=Count("id"))
            .order_by("-n"))
    for row in rows:
        popular.setdefault(row["product__store_id"], row["product_id"])

    # ── 2. Товары с фотографией ──────────────────────────────────────────
    # Берём все подходящие одним запросом и раскладываем в памяти:
    # отдельный запрос на магазин превратил бы витрину в сотню запросов.
    with_photo = {}
    chosen_ids = set(popular.values())
    products = {}
    for p in (StoreProduct.objects
              .filter(store_id__in=ids, is_active=True, sell_direct=True)
              .exclude(photo="")
              .exclude(photo__isnull=True)
              .select_related("store")
              .order_by("-price")):
        products[p.id] = p
        with_photo.setdefault(p.store_id, p)

    # Популярный товар мог оказаться без фото — его всё равно подхватим,
    # но карточке нужна картинка, поэтому фото важнее популярности.
    extra = [pid for pid in chosen_ids if pid not in products]
    if extra:
        for p in StoreProduct.objects.filter(id__in=extra).select_related("store"):
            products[p.id] = p

    out = {}
    for sid in ids:
        pid = popular.get(sid)
        best = products.get(pid) if pid else None
        # Товар без фотографии карточку не украсит: если у магазина есть
        # хоть что-то с фото, показываем это.
        if best is None or not best.photo:
            best = with_photo.get(sid) or best
        if best is not None:
            out[sid] = best
    return out


def build_store_cards(stores, featured=None):
    """Список словарей для шаблона карточки магазина."""
    featured = featured or {}
    cards = []
    for s in stores:
        branches = [b for b in s.branches.all() if b.is_active]
        delivery = [b for b in branches if b.delivery_enabled]
        min_order = min((b.min_order_amount for b in delivery
                         if b.min_order_amount), default=None)
        fee = min((b.delivery_fee for b in delivery), default=None)

        cards.append({
            "obj": s,
            "product": featured.get(s.id),
            "cats": list(s.shop_categories.all()),
            # Строкой — её читает фильтр категорий на самой странице.
            "cat_slugs": " ".join(c.slug for c in s.shop_categories.all()),
            "branches_count": len(branches),
            "has_delivery": bool(delivery),
            "min_order": min_order,
            "min_fee": fee if fee else None,
            "is_open": any(b.is_open_now() for b in branches),
            # Рейтинг ставит администратор вручную; ноль означает «не
            # оценивали», и звезду в таком случае рисовать нечестно.
            "rating_ok": bool(s.rating and s.rating > Decimal("0")),
        })
    return cards
