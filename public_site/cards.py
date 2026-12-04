# -*- coding: utf-8 -*-
"""Карточка заведения — одна на главную и на каталог.

Раньше главная и /restaurants/ собирали карточки по-своему и показывали
разное про одно и то же заведение. Теперь формат один.
"""


def build_restaurant_cards(restaurants, featured=None, offers=None):
    """[{obj, is_open, has_delivery, …}] по готовому queryset'у.

    featured — {restaurant_id: BranchItem}, блюдо-визитка для витрины.
    offers   — {restaurant_id: {discount, promo}} из restaurant_offers().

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
            "dish": (featured or {}).get(r.id),
            "discount": (offers or {}).get(r.id, {}).get("discount") or 0,
            "promo": (offers or {}).get(r.id, {}).get("promo") or "",
            "rating_ok": rating_ok,
            # Для фильтра на клиенте: класть в data-атрибут карточки.
            "cat_slugs": " ".join(c.slug for c in cats),
        })
    return cards


# ── Блюдо-визитка для витрины ───────────────────────────────────────────────

def featured_dishes(restaurant_ids, days=60):
    """{restaurant_id: BranchItem} — чем заведение представлено на главной.

    Порядок выбора:
      1. блюдо, отмеченное в кабинете как фирменное;
      2. иначе — самое заказываемое за последние `days` дней;
      3. иначе — блюдо с фотографией и меткой («Хит», «Новинка»);
      4. иначе — просто блюдо с фотографией.

    Три запроса на всю витрину, независимо от числа заведений: карточек
    на главной полтора десятка, и каждой лезть в базу отдельно нельзя.
    """
    from datetime import timedelta

    from django.db.models import Count
    from django.utils import timezone

    from catalog.models import BranchItem
    from orders.models import Order, OrderItem

    ids = list(restaurant_ids)
    if not ids:
        return {}

    base = (BranchItem.objects
            .filter(branch__restaurant_id__in=ids, branch__is_active=True,
                    is_available=True)
            .select_related("item", "branch")
            # Цену на витрине берём через price_from, а он спрашивает
            # размеры. Без этого каждое блюдо лезло бы в базу отдельно.
            .prefetch_related("sizes"))

    out = {}

    # 1. Выбор заведения
    for bi in base.filter(is_signature=True):
        out.setdefault(bi.branch.restaurant_id, bi)

    rest = [r for r in ids if r not in out]
    if not rest:
        return out

    # 2. Самое заказываемое. Считаем по позициям заказов за период: блюдо,
    # которое берут чаще всего, и есть «лучшее» без чьей-либо оценки.
    since = timezone.now() - timedelta(days=days)
    popular = {}
    rows = (OrderItem.objects
            .filter(order__branch__restaurant_id__in=rest,
                    order__created_at__gte=since)
            .exclude(order__status=Order.Status.CANCELLED)
            .values("order__branch__restaurant_id", "item_id")
            .annotate(n=Count("id"))
            .order_by("-n")[:600])
    for row in rows:
        popular.setdefault(row["order__branch__restaurant_id"], row["item_id"])

    if popular:
        by_item = {}
        for bi in base.filter(item_id__in=set(popular.values())):
            by_item.setdefault((bi.branch.restaurant_id, bi.item_id), bi)
        for rid, item_id in popular.items():
            bi = by_item.get((rid, item_id))
            if bi:
                out.setdefault(rid, bi)

    rest = [r for r in ids if r not in out]
    if not rest:
        return out

    # 3–4. Остальным — блюдо с фотографией, помеченные вперёд.
    fallback = (base.filter(branch__restaurant_id__in=rest)
                .exclude(item__photo="")
                .exclude(item__photo=None)
                .order_by("sort_order", "id"))
    labelled, plain = {}, {}
    for bi in fallback:
        rid = bi.branch.restaurant_id
        (labelled if bi.label.strip() else plain).setdefault(rid, bi)
    for rid in rest:
        bi = labelled.get(rid) or plain.get(rid)
        if bi:
            out[rid] = bi
    return out


# ── Чем заведение заманивает прямо сейчас ───────────────────────────────────

def restaurant_offers(restaurant_ids):
    """{restaurant_id: {"discount": int, "promo": str}} — скидка и промокод.

    Скидка — самая большая среди блюд в продаже. Промокод — любой
    действующий. Два запроса на всю витрину.
    """
    from django.db.models import F
    from django.utils import timezone

    from catalog.models import BranchItem
    from core.models import PromoCode

    ids = list(restaurant_ids)
    if not ids:
        return {}

    out = {}

    # Максимальная скидка. Считаем в Python по той же формуле, что и на
    # карточке блюда, — товаров по акции мало, строк будет немного.
    rows = (BranchItem.objects
            .filter(branch__restaurant_id__in=ids, branch__is_active=True,
                    is_available=True, old_price__isnull=False,
                    old_price__gt=F("price"))
            .values_list("branch__restaurant_id", "price", "old_price"))
    for rid, price, old in rows:
        if not old:
            continue
        pct = int(round((1 - price / old) * 100))
        if pct > out.get(rid, {}).get("discount", 0):
            out.setdefault(rid, {})["discount"] = pct

    # Промокод. Отбираем действующие: срок и лимит проверяем здесь же,
    # чтобы не показать на витрине то, что на кассе уже не сработает.
    today = timezone.localdate()
    for pc in (PromoCode.objects
               .filter(branch__restaurant_id__in=ids, branch__is_active=True,
                       is_active=True)
               .select_related("branch")
               .order_by("-discount_value", "id")):
        rid = pc.branch.restaurant_id
        if out.get(rid, {}).get("promo"):
            continue
        if pc.valid_until and pc.valid_until < today:
            continue
        if pc.max_uses and pc.used_count >= pc.max_uses:
            continue
        out.setdefault(rid, {})["promo"] = pc.code
    return out
