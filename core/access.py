# -*- coding: utf-8 -*-
"""Кто что может в заведении — одно место на весь кабинет.

Раньше проверка была одна на всех: «есть запись Membership — пускаем
всюду». Поэтому кассиру с доступом к одной точке открывались и вторая
точка, и выручка всего заведения. Здесь доступ разбирается на две
независимые вещи:

  * ФИЛИАЛ — к какому филиалу человека пустили (пусто = ко всем);
  * РАЗДЕЛ — касса, заказы, меню, отчёты, настройки.

У одного человека может быть несколько записей на одно заведение (по
записи на филиал), поэтому права складываются по всем его записям.

Владельцем считается роль «owner» и пустая роль: записи, заведённые до
появления ролей, принадлежат тем, кто заведение и создал.
"""
from core.models import Membership

# Разделы кабинета, доступ к которым выдаётся по отдельности.
PERMS = ("pos", "orders", "menu", "reports", "settings")

PERM_LABELS = {
    "pos":      "Касса",
    "orders":   "Заказы и брони",
    "menu":     "Меню и цены",
    "reports":  "Отчёты и статистика",
    "settings": "Настройки заведения",
}

# Что получает сотрудник по умолчанию, когда владелец выбирает роль.
# Кассиру отчёты не нужны: это и была исходная просьба — пустить
# человека на одну точку, но не показывать ему выручку.
ROLE_DEFAULTS = {
    Membership.Role.MANAGER: {"pos", "orders", "menu", "reports", "settings"},
    Membership.Role.CASHIER: {"pos", "orders"},
    Membership.Role.KITCHEN: {"orders"},
}

OWNER_ROLES = ("", Membership.Role.OWNER)


def rows(user, restaurant_id):
    """Действующие записи доступа человека к заведению."""
    if not getattr(user, "is_authenticated", False):
        return Membership.objects.none()
    return Membership.objects.filter(
        user=user, restaurant_id=restaurant_id, is_active=True)


def is_owner(user, restaurant_id):
    if getattr(user, "is_superuser", False):
        return True
    return rows(user, restaurant_id).filter(role__in=OWNER_ROLES).exists()


def perms_of(user, restaurant_id):
    """Множество разделов, открытых человеку в этом заведении."""
    if getattr(user, "is_superuser", False):
        return set(PERMS)
    out = set()
    for m in rows(user, restaurant_id):
        if m.is_owner:
            return set(PERMS)
        for perm in PERMS:
            if getattr(m, f"can_{perm}", False):
                out.add(perm)
    return out


def has_perm(user, restaurant_id, perm):
    """Открыт ли человеку раздел. perm=None — достаточно любого доступа."""
    if getattr(user, "is_superuser", False):
        return True
    if perm is None:
        return rows(user, restaurant_id).exists()
    return perm in perms_of(user, restaurant_id)


def allowed_branch_ids(user, restaurant_id):
    """ID филиалов, открытых человеку. None — ограничений нет."""
    if getattr(user, "is_superuser", False):
        return None
    ids = set()
    for m in rows(user, restaurant_id):
        if m.branch_id is None:
            return None
        ids.add(m.branch_id)
    return ids


def branch_allowed(user, branch, perm=None):
    """Пускать ли человека в этот филиал — и в этот раздел."""
    if getattr(user, "is_superuser", False):
        return True
    restaurant_id = branch.restaurant_id
    if not has_perm(user, restaurant_id, perm):
        return False
    ids = allowed_branch_ids(user, restaurant_id)
    return ids is None or branch.id in ids


def filter_branches(user, queryset, restaurant_id=None):
    """Отфильтровать филиалы по доступу человека."""
    if getattr(user, "is_superuser", False):
        return queryset
    allowed = Membership.objects.filter(user=user, is_active=True)
    if restaurant_id is not None:
        allowed = allowed.filter(restaurant_id=restaurant_id)
    wide, narrow = [], []
    for m in allowed:
        (wide if m.branch_id is None else narrow).append(m)
    from django.db.models import Q
    cond = Q(pk__in=[])
    if wide:
        cond |= Q(restaurant_id__in=[m.restaurant_id for m in wide])
    if narrow:
        cond |= Q(id__in=[m.branch_id for m in narrow])
    return queryset.filter(cond)


def restaurant_ids_with(user, perm):
    """Заведения, где человеку открыт этот раздел. None — все (суперадмин)."""
    if getattr(user, "is_superuser", False):
        return None
    ids = set()
    for m in Membership.objects.filter(user=user, is_active=True):
        if m.is_owner or getattr(m, f"can_{perm}", False):
            ids.add(m.restaurant_id)
    return ids
