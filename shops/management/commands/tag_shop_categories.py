# -*- coding: utf-8 -*-
"""Раскладывает магазины по категориям.

    manage.py tag_shop_categories            — только непосчитанные
    manage.py tag_shop_categories --all      — все заново
    manage.py tag_shop_categories --dry-run  — показать, ничего не меняя
    manage.py tag_shop_categories --explain  — ещё и почему так решено
"""
from django.core.management.base import BaseCommand

from shops import shop_tagger
from shops.models import Store


class Command(BaseCommand):
    help = "Проставляет магазинам категории по названию и каталогу"

    def add_arguments(self, parser):
        parser.add_argument("--all", action="store_true",
                            help="пересчитать все магазины, а не только новые")
        parser.add_argument("--dry-run", action="store_true",
                            help="показать результат, ничего не записывая")
        parser.add_argument("--explain", action="store_true",
                            help="показать, по каким словам решил алгоритм")

    def handle(self, *args, **opts):
        created = 0 if opts["dry_run"] else shop_tagger.ensure_categories()
        if created:
            self.stdout.write(f"Категорий заведено: {created}")

        qs = Store.objects.filter(is_active=True, shop_categories_auto=True)
        if not opts["all"]:
            qs = qs.filter(shop_tagged_at__isnull=True)

        from shops.models import StoreCategory, StoreProduct
        total = 0
        for store in qs:
            rows = None
            if opts["dry_run"] or opts["explain"]:
                sections = list(StoreCategory.objects.filter(store=store)
                                .values_list("name_ru", flat=True))
                products = list(StoreProduct.objects.filter(store=store)
                                .values_list("name_ru", flat=True))
                rows = shop_tagger.analyse(
                    " ".join([store.name_ru, store.name_ky, store.name_en]),
                    sections, products)
                slugs = shop_tagger.pick(rows)

            if not opts["dry_run"]:
                slugs = shop_tagger.retag(store)

            total += 1
            self.stdout.write(f"{store.name_ru}: {', '.join(slugs) or '— ничего не подошло'}")

            # Почему так решено. Нужно, когда магазин попал не туда:
            # сразу видно, название виновато или слово в каталоге.
            if opts["explain"] and rows:
                picked = set(slugs)
                for row in rows:
                    if not row["ok"]:
                        continue
                    mark = "  ✓" if row["slug"] in picked else "  ·"
                    self.stdout.write(
                        f"{mark} {row['slug']:12} вес {row['rank']:>3}  "
                        f"сработало: {row['why']}")

        word = "Показано" if opts["dry_run"] else "Обработано"
        self.stdout.write(self.style.SUCCESS(f"{word} магазинов: {total}"))
