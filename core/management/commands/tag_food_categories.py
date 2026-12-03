# -*- coding: utf-8 -*-
"""Раскладывает заведения по категориям кухни по их меню и названию.

Обычно это делается само: после правки меню заведение помечается и через
несколько секунд пересчитывается в фоне. Команда нужна, чтобы разложить
всё в первый раз и чтобы подобрать тех, кого фон пропустил (например,
если процесс перезапустили прямо во время правки).
"""

from django.core.management.base import BaseCommand

from core.food_tagger import BY_SLUG, analyse, ensure_categories, pick, retag
from core.models import Restaurant


class Command(BaseCommand):
    help = "Проставляет заведениям категории кухни (Восточная, Пицца, Суши …)"

    def add_arguments(self, parser):
        parser.add_argument("--retag", action="store_true",
                            help="Пересчитать всем, а не только новым и изменённым")
        parser.add_argument("--force", action="store_true",
                            help="Включая тех, у кого категории проставлены вручную")
        parser.add_argument("--dry-run", action="store_true",
                            help="Показать результат и ничего не сохранять")
        parser.add_argument("--slug", default="", help="Только одно заведение")

    def handle(self, *args, **opts):
        dry = opts["dry_run"]
        loud = opts.get("verbosity", 1) >= 1

        if not dry:
            created = ensure_categories()
            if created and loud:
                self.stdout.write(self.style.SUCCESS(f"Создано категорий: {created}"))

        qs = Restaurant.objects.filter(is_active=True).order_by("name_ru")
        if opts["slug"]:
            qs = qs.filter(slug=opts["slug"])
        else:
            if not opts["force"]:
                qs = qs.filter(food_categories_auto=True)
            if not (opts["retag"] or opts["force"]):
                # Пустая дата = заведение новое или меню поменялось.
                qs = qs.filter(food_tagged_at__isnull=True)

        from catalog.models import Category, Item
        from reservations.models import Floor

        halls = set(Floor.objects
                    .filter(is_active=True, branch__is_active=True)
                    .values_list("branch__restaurant_id", flat=True))
        sections, dishes = {}, {}
        for rid, name in Category.objects.values_list("menu_set__restaurant_id", "name_ru"):
            sections.setdefault(rid, []).append(name)
        for rid, name in Item.objects.values_list("restaurant_id", "name_ru"):
            dishes.setdefault(rid, []).append(name)

        touched = 0
        for r in qs:
            rows = analyse(" ".join([r.name_ru, r.name_ky, r.name_en]),
                           sections.get(r.id, []), dishes.get(r.id, []),
                           has_hall=(r.id in halls))
            slugs = pick(rows)
            by = {x["slug"]: x for x in rows}
            labels = ", ".join(BY_SLUG[s]["name_ru"] for s in slugs) or "— не определилось"
            detail = " ".join(
                f'{s}:{by[s]["hits"]}/{int(by[s]["share"] * 100)}%'
                + ("+имя" if by[s]["name_hit"] else "")
                for s in slugs)
            if loud:
                self.stdout.write(f"{r.name_ru:26} → {labels}\n{'':28}[{detail}]")
            if not dry:
                retag(r)
            touched += 1

        if not loud:
            return
        if not touched:
            self.stdout.write("Пересчитывать нечего — все категории свежие.")
        self.stdout.write(self.style.SUCCESS(
            f"\nОбработано: {touched}"
            + ("  — ничего не сохранено (--dry-run)" if dry else "")))
