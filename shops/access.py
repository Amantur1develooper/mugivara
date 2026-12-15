# -*- coding: utf-8 -*-
"""Кто что может в магазине — одно место на весь кабинет.

Повторяет core/access.py для ресторанов намеренно: у половины владельцев
есть и кафе, и магазин, и два разных правила доступа они бы не запомнили.

Доступ разбирается на две независимые вещи:

  * ФИЛИАЛ — к какой точке человека пустили (пусто = ко всем);
  * РАЗДЕЛ — касса, заказы, товары, склад, отчёты, настройки.

У одного человека может быть несколько записей на один магазин (по
записи на точку), поэтому права складываются по всем его записям.

Владельцем считается роль «owner» и пустая роль: записи, заведённые до
появления ролей, принадлежат тем, кто магазин и создал.
"""
from shops.models import StoreMembership

# Разделы кабинета, доступ к которым выдаётся по отдельности.
PERMS = ("pos", "orders", "catalog", "stock", "reports", "settings")

PERM_LABELS = {
    "pos":      "Касса",
    "orders":   "Заказы",
    "catalog":  "Товары и цены",
    "stock":    "Склад и себестоимость",
    "reports":  "Отчёты и история продаж",
    "settings": "Настройки магазина",
}

# Что получает сотрудник по умолчанию, когда владелец выбирает роль.
# Кассиру не открываем ни склад, ни отчёты: он пробивает продажи и
# видит заказы своей точки — себестоимость и выручка магазина не его дело.
ROLE_DEFAULTS = {
    StoreMembership.Role.MANAGER: set(PERMS),
    StoreMembership.Role.CASHIER: {"pos", "orders"},
}

OWNER_ROLES = ("", StoreMembership.Role.OWNER)


def rows(user, store_id):
    """Действующие записи доступа человека к магазину."""
    if not getattr(user, "is_authenticated", False):
        return StoreMembership.objects.none()
    return StoreMembership.objects.filter(
        user=user, store_id=store_id, is_active=True)


def is_owner(user, store_id):
    if getattr(user, "is_superuser", False):
        return True
    return rows(user, store_id).filter(role__in=OWNER_ROLES).exists()


def perms_of(user, store_id):
    """Множество разделов, открытых человеку в этом магазине."""
    if getattr(user, "is_superuser", False):
        return set(PERMS)
    out = set()
    for m in rows(user, store_id):
        if m.is_owner:
            return set(PERMS)
        for perm in PERMS:
            if getattr(m, f"can_{perm}", False):
                out.add(perm)
    return out


def has_perm(user, store_id, perm=None):
    """Открыт ли человеку раздел. perm=None — достаточно любого доступа."""
    if getattr(user, "is_superuser", False):
        return True
    if perm is None:
        return rows(user, store_id).exists()
    return perm in perms_of(user, store_id)


def allowed_branch_ids(user, store_id):
    """ID точек, открытых человеку. None — ограничений нет."""
    if getattr(user, "is_superuser", False):
        return None
    ids = set()
    for m in rows(user, store_id):
        if m.branch_id is None:
            return None
        ids.add(m.branch_id)
    return ids


def branch_allowed(user, branch, perm=None):
    """Пускать ли человека в эту точку — и в этот раздел."""
    if getattr(user, "is_superuser", False):
        return True
    store_id = branch.store_id
    if not has_perm(user, store_id, perm):
        return False
    ids = allowed_branch_ids(user, store_id)
    return ids is None or branch.id in ids


def filter_branches(user, queryset, store_id=None):
    """Отфильтровать точки по доступу человека."""
    if getattr(user, "is_superuser", False):
        return queryset
    allowed = StoreMembership.objects.filter(user=user, is_active=True)
    if store_id is not None:
        allowed = allowed.filter(store_id=store_id)
    wide, narrow = [], []
    for m in allowed:
        (wide if m.branch_id is None else narrow).append(m)
    from django.db.models import Q
    cond = Q(pk__in=[])
    if wide:
        cond |= Q(store_id__in=[m.store_id for m in wide])
    if narrow:
        cond |= Q(id__in=[m.branch_id for m in narrow])
    return queryset.filter(cond)


def store_ids_with(user, perm):
    """Магазины, где человеку открыт этот раздел. None — все (суперадмин)."""
    if getattr(user, "is_superuser", False):
        return None
    ids = set()
    for m in StoreMembership.objects.filter(user=user, is_active=True):
        if m.is_owner or getattr(m, f"can_{perm}", False):
            ids.add(m.store_id)
    return ids
