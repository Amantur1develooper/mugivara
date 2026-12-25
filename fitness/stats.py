# -*- coding: utf-8 -*-
"""Статистика клуба по направлениям: ММА, бокс, борьба и прочие.

Зачем отдельным модулем: эти же цифры нужны и в сводках (с периодом), и
на странице групп (без периода). Считать их в двух местах — значит рано
или поздно получить две разные правды на одном экране.

Главное, что здесь разводится, — «записан» и «ходит». Это два разных
числа, и расходятся они сильно: у клуба может быть полсотни проданных
боксов и двадцать человек в зале. Показывать одно без другого —
обманывать владельца, поэтому считаем оба, а третьим — тех, кто
пропал: им и надо звонить.

Все запросы групповые: направлений у клуба десяток, и ходить в базу за
каждым по отдельности незачем.
"""
from datetime import timedelta
from decimal import Decimal

from django.db.models import Count, Sum
from django.utils import timezone

# Сколько дней без прихода считаем «пропал».
STALE_DAYS = 30


def _blank(section):
    return {
        "section": section,                 # объект Section или None
        "name": section.name if section else "Без направления",
        "icon": getattr(section, "icon", "") if section else "",
        "sold": 0,        # действующих абонементов
        "stale": 0,       # из них не приходили STALE_DAYS дней
        "in_groups": 0,   # человек в группах этого направления
        "groups": 0,      # групп
        "capacity": 0,    # всего мест в этих группах
        "visits": 0,      # приходов за период
        "revenue": Decimal("0"),
    }


def by_section(club, start=None, end=None, *, stale_days=STALE_DAYS):
    """Строки статистики по направлениям клуба, самые людные сверху.

    start/end — период для приходов и выручки. Без них эти две колонки
    остаются нулевыми: на странице групп период не спрашивают.
    """
    from fitness.models import (GroupMember, Membership, Payment,
                                TrainingGroup, Visit)

    rows = {}

    def row(section_id, section=None):
        if section_id not in rows:
            rows[section_id] = _blank(section)
        return rows[section_id]

    # Сначала все направления клуба — даже пустые. Направление без
    # единого клиента это тоже ответ: значит, не продаётся.
    for sec in club.sections.filter(is_active=True).order_by("sort_order", "name"):
        row(sec.id, sec)

    # ── Абонементы: сколько продано и кто из них пропал ──
    today = timezone.localdate()
    cutoff = today - timedelta(days=stale_days)
    recent = set(Visit.objects
                 .filter(club=club, success=True, visit_time__date__gte=cutoff)
                 .values_list("member_id", flat=True))

    for section_id, member_id in (Membership.objects
                                  .filter(member__club=club, is_active=True)
                                  .values_list("section_id", "member_id")):
        r = row(section_id)
        r["sold"] += 1
        if member_id not in recent:
            r["stale"] += 1

    # ── Группы: сколько их, сколько мест и сколько человек ──
    for g in (TrainingGroup.objects.filter(club=club, is_active=True)
              .values("section").annotate(n=Count("id"), cap=Sum("capacity"))):
        r = row(g["section"])
        r["groups"] += g["n"]
        r["capacity"] += g["cap"] or 0

    for g in (GroupMember.objects
              .filter(group__club=club, group__is_active=True, is_active=True)
              .values("group__section")
              .annotate(n=Count("member", distinct=True))):
        row(g["group__section"])["in_groups"] += g["n"]

    # ── Период: приходы и деньги ──
    if start and end:
        for v in (Visit.objects
                  .filter(club=club, success=True,
                          visit_time__date__gte=start, visit_time__date__lte=end)
                  .values("membership__section").annotate(n=Count("id"))):
            row(v["membership__section"])["visits"] += v["n"]

        for p in (Payment.objects
                  .filter(club=club,
                          created_at__date__gte=start, created_at__date__lte=end)
                  .values("membership__section").annotate(s=Sum("amount"))):
            row(p["membership__section"])["revenue"] += p["s"] or 0

    # Строку «Без направления» держим последней и только если в ней
    # что-то есть: у клуба, где направления заполнены, она лишняя.
    out = [r for key, r in rows.items() if key is not None]
    out.sort(key=lambda r: (-r["sold"], -r["in_groups"], r["name"]))

    nobody = rows.get(None)
    if nobody and any(nobody[k] for k in
                      ("sold", "in_groups", "groups", "visits", "revenue")):
        out.append(nobody)

    for r in out:
        r["fill"] = (min(100, round(r["in_groups"] / r["capacity"] * 100))
                     if r["capacity"] else 0)
        # Доля ходящих от проданного — та самая цифра, ради которой всё
        # и затевалось: 51 продан, 20 ходит — это 39%.
        r["alive"] = r["sold"] - r["stale"]
        r["alive_pct"] = round(r["alive"] / r["sold"] * 100) if r["sold"] else 0

    return out


def totals(rows):
    """Итог по всем направлениям — подвал таблицы."""
    t = {k: 0 for k in ("sold", "stale", "alive", "in_groups", "groups",
                        "capacity", "visits")}
    t["revenue"] = Decimal("0")
    for r in rows:
        for k in t:
            t[k] += r[k]
    t["alive_pct"] = round(t["alive"] / t["sold"] * 100) if t["sold"] else 0
    t["fill"] = (min(100, round(t["in_groups"] / t["capacity"] * 100))
                 if t["capacity"] else 0)
    return t
