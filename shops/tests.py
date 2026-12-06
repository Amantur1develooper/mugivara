# -*- coding: utf-8 -*-
"""Категории магазинов: раскладка по каталогу, полоса и фильтр."""

from django.test import TestCase
from django.urls import reverse

from shops import shop_tagger
from shops.models import (ShopCategory, Store, StoreBranch, StoreCategory,
                          StoreProduct)


class ShopTaggerTests(TestCase):
    """Алгоритм должен смотреть на суть ассортимента, а не на одно слово."""

    def test_name_decides(self):
        rows = shop_tagger.analyse("Bloomera.flora", [], [])
        self.assertIn("flowers", shop_tagger.pick(rows))

    def test_catalogue_decides_when_name_is_silent(self):
        """«Грин лиф» по названию ничего не говорит — решает каталог."""
        sections = ["Крем", "Волосы", "Гигиена", "Здоровье и БАД",
                    "Парфюмерия", "Стирка"]
        got = shop_tagger.pick(shop_tagger.analyse("Грин лиф", sections, []))
        self.assertIn("beauty", got)
        self.assertIn("household", got)

    def test_one_product_is_not_a_category(self):
        """Один букет в кондитерской не делает её цветочным магазином."""
        products = ["Букет роз"] + [f"Торт {i}" for i in range(99)]
        got = shop_tagger.pick(shop_tagger.analyse("Лавка", [], products))
        self.assertNotIn("flowers", got)

    def test_a_few_items_in_a_big_catalogue_do_not_tag(self):
        """Три свечки на триста тортов — не «дом и интерьер».

        Так «Мир Кондитера» и уехал в интерьер: сработал запасной
        порог «хотя бы три товара», который по арифметике включался
        только в больших каталогах — там, где три товара ничего и
        не значат.
        """
        products = [f"Торт {i}" for i in range(300)] + ["Свеча для торта"] * 3
        got = shop_tagger.pick(shop_tagger.analyse("Мир Кондитера", [], products))
        self.assertIn("sweets", got)
        self.assertNotIn("home", got)

    def test_small_catalogue_still_tags(self):
        """А в маленьком магазине три товара — это уже весь ассортимент."""
        got = shop_tagger.pick(shop_tagger.analyse(
            "Лавка", [], ["Букет роз", "Розы 5шт", "Хризантемы", "Чай"]))
        self.assertIn("flowers", got)

    def test_a_real_share_is(self):
        products = [f"Букет {i}" for i in range(20)] + [f"Товар {i}" for i in range(80)]
        self.assertIn("flowers", shop_tagger.pick(shop_tagger.analyse("Лавка", [], products)))

    def test_word_start_not_substring(self):
        """«Ластик» не должен находиться внутри «пластика».

        На этом алгоритм один раз уже споткнулся: цветочный магазин с
        искусственными растениями в пластиковых горшках уезжал в
        канцелярию.
        """
        products = ["Растение пластик белый горшок",
                    "Растение пластик серый горшок",
                    "Горшок пластик малый"]
        self.assertNotIn("stationery", shop_tagger.pick(
            shop_tagger.analyse("Лавка", [], products)))

    def test_iris_is_not_rice(self):
        """«Рис» внутри «ириса» не делает цветочную лавку бакалеей."""
        products = ["Ирисы 5шт", "Букет ирисов", "Ирис одиночный"]
        got = shop_tagger.pick(shop_tagger.analyse("Лавка", [], products))
        self.assertNotIn("grocery", got)
        self.assertIn("flowers", got)

    def test_macarons_are_sweets_not_pasta(self):
        products = ["Макаронсы", "Макаронсы ассорти", "Макаронсы 12 шт"]
        got = shop_tagger.pick(shop_tagger.analyse("Лавка", [], products))
        self.assertIn("sweets", got)
        self.assertNotIn("grocery", got)

    def test_roots_still_match(self):
        """Правила записаны корнями: «мишк» обязан поймать «мишки»."""
        got = shop_tagger.pick(shop_tagger.analyse(
            "Лавка", ["Мишки"], ["Мишка большой", "Мишка малый", "Мишка средний"]))
        self.assertIn("gifts", got)

    def test_kyrgyz_bala_is_not_a_kids_shop(self):
        """«Бала» — это и «парень»: «Kasapchy bala» мясная лавка, не детский."""
        got = shop_tagger.pick(shop_tagger.analyse("Kasapchy bala", [], []))
        self.assertIn("meat", got)
        self.assertNotIn("kids", got)
        # А однозначное «балдар» детским магазином быть обязано
        self.assertIn("kids", shop_tagger.pick(
            shop_tagger.analyse("Балдар дүкөнү", [], [])))

    def test_pastry_cream_is_not_cosmetics(self):
        """У кондитера крем-чиз, а не крем для рук."""
        got = shop_tagger.pick(shop_tagger.analyse(
            "Мир Кондитера", ["Кремы"],
            ["Крем-чиз", "Заварной крем", "Крем для торта"]))
        self.assertIn("sweets", got)
        self.assertNotIn("beauty", got)

    def test_cosmetic_cream_still_counts(self):
        got = shop_tagger.pick(shop_tagger.analyse(
            "Лавка", ["Парфюмерия"],
            ["Крем для лица", "Крем для рук", "Шампунь"]))
        self.assertIn("beauty", got)

    def test_generic_words_do_not_tag(self):
        """«Лавка» и «дом» — это просто «магазин», категорию не задают."""
        self.assertEqual(shop_tagger.pick(shop_tagger.analyse("Лавка", [], [])), [])
        self.assertNotIn("home", shop_tagger.pick(
            shop_tagger.analyse("Чистый дом", [], [])))

    def test_not_more_than_three(self):
        products = (["Букет роз"] * 10 + ["Торт медовый"] * 10 +
                    ["Крем для лица"] * 10 + ["Порошок для стирки"] * 10 +
                    ["Витамины омега"] * 10)
        self.assertLessEqual(
            len(shop_tagger.pick(shop_tagger.analyse("Всё сразу", [], products))), 3)

    def test_ensure_categories_is_idempotent(self):
        first = shop_tagger.ensure_categories()
        self.assertEqual(first, len(shop_tagger.RULES))
        self.assertEqual(shop_tagger.ensure_categories(), 0)

    def test_ensure_keeps_manual_edits(self):
        shop_tagger.ensure_categories()
        ShopCategory.objects.filter(slug="flowers").update(
            name_ru="Цветочные лавки", color="#123456")
        shop_tagger.ensure_categories()
        cat = ShopCategory.objects.get(slug="flowers")
        self.assertEqual(cat.name_ru, "Цветочные лавки")
        self.assertEqual(cat.color, "#123456")

    def test_every_rule_has_an_icon(self):
        """Без значка категория рисуется пустым кружком."""
        for rule in shop_tagger.RULES:
            with self.subTest(slug=rule["slug"]):
                self.assertTrue(rule["icon_key"])


class ShopCategoryModelTests(TestCase):

    def test_color_light_is_lighter(self):
        cat = ShopCategory(slug="x", name_ru="X", color="#000000")
        self.assertEqual(cat.color_light, "#848484")

    def test_broken_color_does_not_crash(self):
        cat = ShopCategory(slug="x", name_ru="X", color="не цвет")
        self.assertTrue(cat.color_light.startswith("#"))


class ShopRetagTests(TestCase):

    def setUp(self):
        shop_tagger.ensure_categories()
        self.store = Store.objects.create(name_ru="Дон Бутон", slug="don-buton")

    def test_retag_sets_categories_and_stamp(self):
        StoreCategory.objects.create(store=self.store, name_ru="Гортензии")
        slugs = shop_tagger.retag(self.store)
        self.assertIn("flowers", slugs)
        self.store.refresh_from_db()
        self.assertIsNotNone(self.store.shop_tagged_at)

    def test_retag_replaces_old_categories(self):
        self.store.shop_categories.set(
            ShopCategory.objects.filter(slug__in=["fuel", "pets"]))
        shop_tagger.retag(self.store)
        got = set(self.store.shop_categories.values_list("slug", flat=True))
        self.assertNotIn("fuel", got)
        self.assertNotIn("pets", got)


class ShopCategoryStripTests(TestCase):
    """Полоса в каталоге: только непустые категории, фильтр по адресу."""

    def setUp(self):
        shop_tagger.ensure_categories()
        self.flowers = ShopCategory.objects.get(slug="flowers")
        self.sweets = ShopCategory.objects.get(slug="sweets")

        self.a = Store.objects.create(name_ru="Цветочная", slug="flora")
        self.a.shop_categories.add(self.flowers)
        self.b = Store.objects.create(name_ru="Кондитерская", slug="cakes")
        self.b.shop_categories.add(self.sweets)
        for s in (self.a, self.b):
            StoreBranch.objects.create(store=s, name_ru="Центр", is_active=True)

        self.url = reverse("shops:store_list")

    def test_strip_shows_only_categories_with_shops(self):
        h = self.client.get(self.url).content.decode()
        self.assertIn("Цветы", h)
        self.assertIn("Сладости", h)
        # Пустую категорию показывать нельзя: пилюля, которая ничего
        # не находит, — это обещание, которого витрина не держит.
        self.assertNotIn("Зоотовары", h)

    def test_counts_are_rendered(self):
        r = self.client.get(self.url)
        cats = {c.slug: c.card_count for c in r.context["shop_cats"]}
        self.assertEqual(cats["flowers"], 1)
        self.assertEqual(cats["sweets"], 1)

    def test_filter_by_slug(self):
        r = self.client.get(self.url, {"scat": "flowers"})
        self.assertEqual([s.slug for s in r.context["stores"]], ["flora"])
        self.assertEqual(r.context["shop_cat_slug"], "flowers")

    def test_unknown_slug_shows_everything(self):
        """Битая ссылка не должна отдавать пустую витрину."""
        r = self.client.get(self.url, {"scat": "нет-такой"})
        self.assertEqual(len(r.context["stores"]), 2)
        self.assertEqual(r.context["shop_cat_slug"], "")

    def test_icons_are_drawn_not_emoji(self):
        """Значки — SVG-спрайт: эмодзи на разных телефонах разные."""
        h = self.client.get(self.url).content.decode()
        self.assertIn('<use href="#sc-flower">', h)
        self.assertIn('id="sc-flower"', h)

    def test_home_passes_shop_categories(self):
        r = self.client.get(reverse("public_site:home"))
        slugs = {c.slug for c in r.context["shop_cats"]}
        self.assertEqual(slugs, {"flowers", "sweets"})
        # Карточке нужен список категорий строкой — по нему фильтрует
        # скрипт на самой странице.
        cards = {c["obj"].slug: c["cat_slugs"] for c in r.context["store_cards"]}
        self.assertEqual(cards["flora"], "flowers")

    def test_inactive_category_disappears(self):
        ShopCategory.objects.filter(slug="flowers").update(is_active=False)
        r = self.client.get(self.url)
        self.assertNotIn("flowers", [c.slug for c in r.context["shop_cats"]])

    def test_product_search_and_category_live_together(self):
        r = self.client.get(self.url, {"scat": "flowers", "q": "Кондитерская"})
        self.assertEqual(list(r.context["stores"]), [])


class StoreCardTests(TestCase):
    """Карточка магазина: сверху товар, поверх него логотип."""

    def setUp(self):
        from shops.cards import build_store_cards, featured_products
        self.build = build_store_cards
        self.featured = featured_products

        shop_tagger.ensure_categories()
        self.store = Store.objects.create(name_ru="Цветочная", slug="flora",
                                          rating="4.5")
        self.store.shop_categories.add(ShopCategory.objects.get(slug="flowers"))
        self.branch = StoreBranch.objects.create(
            store=self.store, name_ru="Центр", is_active=True,
            delivery_enabled=True, delivery_fee=150)
        self.cat = StoreCategory.objects.create(store=self.store, name_ru="Букеты")

    def _product(self, name, photo="stores/products/x.jpg", price=1000):
        # bulk_create, а не create: save() у товара сжимает фотографию и
        # лезет на диск за файлом, которого в тесте нет. Нам важна сама
        # запись, а не картинка.
        obj = StoreProduct(store=self.store, category=self.cat, name_ru=name,
                           photo=photo, price=price, is_active=True,
                           sell_direct=True)
        return StoreProduct.objects.bulk_create([obj])[0]

    def _cards(self):
        stores = list(Store.objects.filter(id=self.store.id)
                      .prefetch_related("branches", "shop_categories"))
        return self.build(stores, featured=self.featured([self.store.id]))

    def test_card_carries_the_product(self):
        self._product("Букет роз")
        card = self._cards()[0]
        self.assertEqual(card["product"].name_ru, "Букет роз")

    def test_product_without_photo_loses_to_one_with(self):
        """Карточке нужна картинка: товар без фото её не украсит."""
        self._product("Без фото", photo="")
        self._product("С фото")
        self.assertEqual(self._cards()[0]["product"].name_ru, "С фото")

    def test_no_products_no_crash(self):
        card = self._cards()[0]
        self.assertIsNone(card["product"])

    def test_card_fields(self):
        self._product("Букет роз")
        card = self._cards()[0]
        self.assertEqual(card["branches_count"], 1)
        self.assertTrue(card["has_delivery"])
        self.assertTrue(card["rating_ok"])
        self.assertEqual(card["cat_slugs"], "flowers")

    def test_zero_rating_hides_the_star(self):
        Store.objects.filter(id=self.store.id).update(rating=0)
        self.store.refresh_from_db()
        self.assertFalse(self._cards()[0]["rating_ok"])

    def test_inactive_product_is_not_a_card(self):
        p = self._product("Скрытый")
        StoreProduct.objects.filter(id=p.id).update(is_active=False)
        self.assertIsNone(self._cards()[0]["product"])

    def test_catalogue_renders_product_photo_and_logo(self):
        self._product("Букет роз")
        h = self.client.get(reverse("shops:store_list")).content.decode()
        self.assertIn("rc-banner", h)
        self.assertIn("rc-logo", h)
        self.assertIn("Букет роз", h)

    def test_home_shows_ten_stores(self):
        """На главной десять магазинов, а не восемь."""
        for i in range(14):
            s = Store.objects.create(name_ru=f"Магазин {i}", slug=f"shop-{i}")
            StoreBranch.objects.create(store=s, name_ru="Центр", is_active=True)
        r = self.client.get(reverse("public_site:home"))
        self.assertEqual(len(r.context["store_cards"]), 10)

    def test_card_hides_with_attribute_that_css_respects(self):
        """Фильтр прячет карточки через hidden — правило должно быть в CSS.

        У карточек свой display, он сильнее браузерного
        [hidden]{display:none}: без явного правила кнопки категорий
        ставили атрибут, а карточка оставалась на экране.
        """
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn("[hidden] { display: none !important; }", h)
