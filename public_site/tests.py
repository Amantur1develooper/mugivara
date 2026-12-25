# -*- coding: utf-8 -*-
"""Категории кухни: разбор меню, полоса на страницах и фильтр."""

from django.test import TestCase
from django.urls import reverse

from catalog.models import Category, Item, MenuSet
from core.food_tagger import analyse, ensure_categories, pick
from core.models import Branch, FoodCategory, Restaurant


class FoodTaggerTests(TestCase):
    """Алгоритм должен ставить категорию по сути меню, а не по одному слову."""

    def test_name_decides(self):
        rows = analyse("Пиццбург", [], [])
        self.assertIn("pizza", pick(rows))

    def test_one_dish_is_not_a_cuisine(self):
        """Один ролл в меню из ста блюд суши-баром заведение не делает."""
        dishes = ["Ролл Филадельфия"] + [f"Блюдо {i}" for i in range(99)]
        self.assertNotIn("sushi", pick(analyse("Кафе", [], dishes)))

    def test_a_real_share_is(self):
        dishes = [f"Ролл {i}" for i in range(20)] + [f"Блюдо {i}" for i in range(80)]
        self.assertIn("sushi", pick(analyse("Кафе", [], dishes)))

    def test_short_menu_needs_less(self):
        """У точки на десять позиций 20% — это уже профиль заведения."""
        dishes = ["Шашлык из баранины", "Шашлык куриный"] + [f"Блюдо {i}" for i in range(8)]
        self.assertIn("grill", pick(analyse("Точка", [], dishes)))

    def test_word_boundary_in_name(self):
        """«Баракат» не бар: слова в названии ищем по границе."""
        self.assertNotIn("bars", pick(analyse("БАРАКАТ кафеси", [], [])))

    def test_hall_makes_it_a_restaurant(self):
        self.assertIn("restaurants", pick(analyse("Кафе", [], [], has_hall=True)))
        self.assertNotIn("restaurants", pick(analyse("Кафе", [], [], has_hall=False)))

    def test_restaurants_does_not_eat_a_cuisine_slot(self):
        """«Рестораны» — тип заведения, а не кухня, и идёт сверх лимита."""
        dishes = ([f"Ролл {i}" for i in range(20)] + [f"Пицца {i}" for i in range(20)]
                  + [f"Бургер {i}" for i in range(20)] + [f"Шашлык {i}" for i in range(20)]
                  + [f"Плов {i}" for i in range(20)])
        got = pick(analyse("Кафе", [], dishes, has_hall=True))
        self.assertEqual(got[-1], "restaurants")
        self.assertEqual(len(got), 5)

    def test_sections_need_dishes_behind_them(self):
        """Два раздела «пицца» в огромном суши-меню пиццерией не делают."""
        dishes = [f"Ролл {i}" for i in range(200)] + ["Пицца маки", "Комбо пицца"]
        rows = analyse("Суши Ордо", ["Пицца маки", "Комбо пицца"], dishes)
        self.assertNotIn("pizza", pick(rows))

    def test_ensure_categories_is_idempotent(self):
        first = ensure_categories()
        self.assertGreater(first, 0)
        self.assertEqual(ensure_categories(), 0)
        self.assertEqual(FoodCategory.objects.count(), first)


class FoodCategoryPagesTests(TestCase):
    """Полоса категорий на главной и фильтр в каталоге."""

    @classmethod
    def setUpTestData(cls):
        ensure_categories()
        cls.pizza = FoodCategory.objects.get(slug="pizza")
        cls.oriental = FoodCategory.objects.get(slug="oriental")

        def venue(name, slug, cats):
            r = Restaurant.objects.create(name_ru=name, slug=slug, rating=4)
            Branch.objects.create(restaurant=r, name_ru="Центр", is_active=True)
            r.food_categories.set(cats)
            return r

        cls.r_pizza = venue("Пиццерия", "t-pizza", [cls.pizza])
        cls.r_both = venue("Чайхана", "t-both", [cls.oriental, cls.pizza])
        cls.r_none = venue("Без категорий", "t-none", [])

    def test_strip_shows_only_used_categories(self):
        h = self.client.get(reverse("public_site:restaurants_list")).content.decode()
        self.assertIn("Пицца", h)
        self.assertIn("Восточная", h)
        self.assertNotIn("Шаурма", h)          # ни у кого нет — чипа быть не должно
        self.assertIn('href="#fc-pizza"', h)   # векторный значок, а не эмодзи

    def test_filter_by_category(self):
        url = reverse("public_site:restaurants_list")
        h = self.client.get(url, {"cat": "oriental"}).content.decode()
        self.assertIn("Чайхана", h)
        self.assertNotIn(">Пиццерия<", h)
        self.assertNotIn("Без категорий", h)

    def test_unknown_category_shows_everything(self):
        url = reverse("public_site:restaurants_list")
        h = self.client.get(url, {"cat": "no-such"}).content.decode()
        self.assertIn("Чайхана", h)
        self.assertIn("Без категорий", h)

    def test_home_carries_cards_with_categories(self):
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn('data-cats="pizza"', h)
        self.assertIn("foodGrid", h)
        # Заведение без категорий со страницы не пропадает
        self.assertIn("Без категорий", h)

    def test_counts_on_chips(self):
        h = self.client.get(reverse("public_site:restaurants_list")).content.decode()
        self.assertIn('class="fcat-num">2<', h)   # Пицца — два заведения
        self.assertIn('class="fcat-num">1<', h)   # Восточная — одно


class RatingBadgeTests(TestCase):
    """Рейтинг вроде «51» — ошибка ввода, показывать его нельзя."""

    def setUp(self):
        self.r = Restaurant.objects.create(name_ru="Тест", slug="t-rating", rating=51)
        Branch.objects.create(restaurant=self.r, name_ru="Центр", is_active=True)

    def _html(self):
        return self.client.get(reverse("public_site:restaurants_list")).content.decode()

    def test_absurd_rating_hidden(self):
        self.assertNotIn("★ 51", self._html())

    def test_normal_rating_shown(self):
        Restaurant.objects.filter(id=self.r.id).update(rating="4.8")
        self.assertIn("★ 4,8", self._html())


class AutoRetagTests(TestCase):
    """Меню поменялось — категории должны обновиться сами."""

    def setUp(self):
        # «Уже запланировано» — множество в модуле, оно переживает тест.
        # id в тестовой базе выдаются заново с единицы, поэтому хвост от
        # прошлого теста заблокировал бы планирование в этом.
        from core import food_tagger
        food_tagger._scheduled.clear()

        ensure_categories()
        self.r = Restaurant.objects.create(name_ru="Новое место", slug="t-auto")
        Branch.objects.create(restaurant=self.r, name_ru="Центр", is_active=True)
        self.menu = MenuSet.objects.create(restaurant=self.r, name="Основное")

    def _cats(self):
        return set(self.r.food_categories.values_list("slug", flat=True))

    def test_new_venue_is_marked_for_tagging(self):
        """Новое заведение заводится «грязным» — его подберёт пересчёт."""
        self.assertIsNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_retag_reads_the_menu(self):
        from core.food_tagger import retag
        for i in range(10):
            Item.objects.create(restaurant=self.r, name_ru=f"Пицца {i}")
        retag(self.r)
        self.assertIn("pizza", self._cats())
        self.assertIsNotNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_menu_change_marks_dirty_again(self):
        """После пересчёта правка меню снова помечает заведение.

        Сам пересчёт здесь глушим: проверяем именно метку «надо
        пересчитать». Под тестами фоновая задача выполняется сразу
        (см. core/background.py), и без заглушки метку тут же
        снимал бы успевший отработать пересчёт.
        """
        from unittest.mock import patch
        from core.food_tagger import retag
        Item.objects.create(restaurant=self.r, name_ru="Пицца")
        retag(self.r)
        self.assertIsNotNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

        with patch("core.background.run_in_background"):
            Item.objects.create(restaurant=self.r, name_ru="Ролл Филадельфия")
        self.assertIsNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_section_change_marks_dirty(self):
        from unittest.mock import patch
        from core.food_tagger import retag
        retag(self.r)
        with patch("core.background.run_in_background"):
            Category.objects.create(menu_set=self.menu, name_ru="Бургеры")
        self.assertIsNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_menu_change_recalculates_by_itself(self):
        """А без заглушки правка меню сама доводит пересчёт до конца."""
        from core.food_tagger import retag
        Item.objects.create(restaurant=self.r, name_ru="Пицца")
        retag(self.r)
        for i in range(12):
            Item.objects.create(restaurant=self.r, name_ru=f"Ролл {i}")
        self.assertIn("sushi", self._cats())
        self.assertIsNotNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_categories_follow_the_menu(self):
        """Было суши — стали бургеры: категория меняется, а не копится."""
        from core.food_tagger import retag
        for i in range(10):
            Item.objects.create(restaurant=self.r, name_ru=f"Ролл {i}")
        retag(self.r)
        self.assertIn("sushi", self._cats())

        Item.objects.filter(restaurant=self.r).delete()
        for i in range(10):
            Item.objects.create(restaurant=self.r, name_ru=f"Бургер {i}")
        retag(self.r)
        self.assertIn("burgers", self._cats())
        self.assertNotIn("sushi", self._cats())

    def test_manual_choice_is_not_overwritten(self):
        """Руками проставили — команда это не трогает."""
        from django.core.management import call_command
        self.r.food_categories.set([FoodCategory.objects.get(slug="bars")])
        Restaurant.objects.filter(pk=self.r.pk).update(food_categories_auto=False)
        for i in range(10):
            Item.objects.create(restaurant=self.r, name_ru=f"Пицца {i}")

        call_command("tag_food_categories", verbosity=0)
        self.assertEqual(self._cats(), {"bars"})

        call_command("tag_food_categories", force=True, verbosity=0)
        self.assertIn("pizza", self._cats())


class TaggerWordFormsTests(TestCase):
    """Правила должны ловить слово в разных формах, а не только в начальной."""

    def test_shaurma_forms(self):
        for name in ("Центр Шаурмы", "Шаурмак", "Шаурма №1"):
            self.assertIn("shaurma", pick(analyse(name, [], [])), name)

    def test_shaurma_in_dish_names(self):
        dishes = [f"Шаурмы ассорти {i}" for i in range(6)] + ["Чай"] * 4
        self.assertIn("shaurma", pick(analyse("Точка", [], dishes)))

    def test_steak_is_grill(self):
        self.assertIn("grill", pick(analyse("Булат Стейки", [], [])))
        dishes = [f"Стейк {i}" for i in range(10)] + [f"Блюдо {i}" for i in range(30)]
        self.assertIn("grill", pick(analyse("Кафе", [], dishes)))


class SandwichCategoryTests(TestCase):
    """Сэндвичные: название часто пишут с опечаткой, меню — обычное."""

    def test_by_dishes(self):
        dishes = [f"Сэндвич {i}" for i in range(8)] + [f"Блюдо {i}" for i in range(40)]
        self.assertIn("sandwiches", pick(analyse("Кафе", [], dishes)))

    def test_by_playful_name(self):
        for name in ("SONWICH", "Wichcraft", "Сэндвич Хаус"):
            self.assertIn("sandwiches", pick(analyse(name, [], [])), name)

    def test_unrelated_name_gets_nothing(self):
        """Проверка, что «~» не превратился в «совпадает со всем»."""
        self.assertNotIn("sandwiches", pick(analyse("Кафе Виктория", [], [])))
        self.assertNotIn("sandwiches", pick(analyse("Чайхана Ала-Тоо", [], [])))

    def test_plain_patterns_keep_word_boundary(self):
        """Появление «~» не должно было ослабить обычные правила."""
        self.assertNotIn("bars", pick(analyse("Баракат кафеси", [], [])))

    def test_icon_exists(self):
        import io
        h = io.open("templates/public_site/_food_icons.html", encoding="utf-8").read()
        self.assertIn('id="fc-sandwich"', h)


class FeaturedDishTests(TestCase):
    """Блюдо-визитка: выбор заведения важнее статистики, статистика — фото."""

    @classmethod
    def setUpTestData(cls):
        from catalog.models import BranchItem
        cls.rest = Restaurant.objects.create(name_ru="Тест", slug="t-dish", rating=5)
        cls.branch = Branch.objects.create(restaurant=cls.rest, name_ru="Центр")
        cls.a = Item.objects.create(restaurant=cls.rest, name_ru="Лагман")
        cls.b = Item.objects.create(restaurant=cls.rest, name_ru="Плов")
        cls.bi_a = BranchItem.objects.create(branch=cls.branch, item=cls.a, price=300)
        cls.bi_b = BranchItem.objects.create(branch=cls.branch, item=cls.b, price=250)

    def _featured(self):
        from public_site.cards import featured_dishes
        return featured_dishes([self.rest.id]).get(self.rest.id)

    def _order(self, item, times):
        from orders.models import Order, OrderItem
        for _ in range(times):
            o = Order.objects.create(branch=self.branch, total_amount=0)
            OrderItem.objects.create(order=o, item=item, qty=1, line_total=0)

    def test_signature_wins(self):
        self._order(self.b, 20)           # статистика говорит «Плов»
        self.bi_a.is_signature = True     # а заведение выбрало «Лагман»
        self.bi_a.save(update_fields=["is_signature"])
        self.assertEqual(self._featured(), self.bi_a)

    def test_most_ordered_when_nothing_chosen(self):
        self._order(self.a, 3)
        self._order(self.b, 9)
        self.assertEqual(self._featured(), self.bi_b)

    def test_cancelled_orders_do_not_count(self):
        from orders.models import Order, OrderItem
        self._order(self.a, 4)
        for _ in range(30):
            o = Order.objects.create(branch=self.branch, total_amount=0,
                                     status=Order.Status.CANCELLED)
            OrderItem.objects.create(order=o, item=self.b, qty=1, line_total=0)
        self.assertEqual(self._featured(), self.bi_a)

    def test_unavailable_dish_is_not_shown(self):
        """Снятое с продажи блюдо на витрину не попадает."""
        self.bi_b.is_signature = True
        self.bi_b.is_available = False
        self.bi_b.save(update_fields=["is_signature", "is_available"])
        self._order(self.a, 5)
        self.assertEqual(self._featured(), self.bi_a)

    def test_nothing_to_show_is_fine(self):
        from catalog.models import BranchItem
        BranchItem.objects.all().delete()
        self.assertIsNone(self._featured())


class HomeShowcaseTests(TestCase):
    """Главная — витрина: пятнадцать лучших по рейтингу."""

    @classmethod
    def setUpTestData(cls):
        for i in range(20):
            r = Restaurant.objects.create(name_ru=f"Кафе {i:02}", slug=f"t-show-{i}",
                                          rating=i / 4)
            Branch.objects.create(restaurant=r, name_ru="Центр")

    def test_only_fifteen_best(self):
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertEqual(h.count('class="rc" data-cats'), 15)
        self.assertIn("Кафе 19", h)     # лучший по рейтингу
        self.assertNotIn("Кафе 00", h)  # худший не попал


class OffersTests(TestCase):
    """Скидка и промокод на карточке."""

    @classmethod
    def setUpTestData(cls):
        from catalog.models import BranchItem
        cls.rest = Restaurant.objects.create(name_ru="Тест", slug="t-offers", rating=4)
        cls.branch = Branch.objects.create(restaurant=cls.rest, name_ru="Центр")
        BranchItem.objects.create(
            branch=cls.branch, price=700, old_price=1000,   # −30 %
            item=Item.objects.create(restaurant=cls.rest, name_ru="Пицца"))
        BranchItem.objects.create(
            branch=cls.branch, price=900, old_price=1000,   # −10 %
            item=Item.objects.create(restaurant=cls.rest, name_ru="Салат"))

    def _offers(self):
        from public_site.cards import restaurant_offers
        return restaurant_offers([self.rest.id]).get(self.rest.id, {})

    def test_biggest_discount_wins(self):
        self.assertEqual(self._offers()["discount"], 30)

    def test_sold_out_dish_does_not_count(self):
        from catalog.models import BranchItem
        BranchItem.objects.filter(price=700).update(is_available=False)
        self.assertEqual(self._offers()["discount"], 10)

    def test_promo_shown(self):
        from core.models import PromoCode
        PromoCode.objects.create(branch=self.branch, code="SALE20",
                                 discount_type="percent", discount_value=20)
        self.assertEqual(self._offers()["promo"], "SALE20")

    def test_expired_and_used_up_promos_hidden(self):
        from datetime import timedelta

        from django.utils import timezone

        from core.models import PromoCode
        PromoCode.objects.create(branch=self.branch, code="OLD",
                                 discount_type="percent", discount_value=50,
                                 valid_until=timezone.localdate() - timedelta(days=1))
        PromoCode.objects.create(branch=self.branch, code="DONE",
                                 discount_type="percent", discount_value=40,
                                 max_uses=5, used_count=5)
        PromoCode.objects.create(branch=self.branch, code="OFF",
                                 discount_type="percent", discount_value=30,
                                 is_active=False)
        self.assertNotIn("promo", self._offers())

    def test_badge_on_the_page(self):
        h = self.client.get(reverse("public_site:restaurants_list")).content.decode()
        self.assertIn("−30%", h)


class QuickFilterTests(TestCase):
    """Быстрые фильтры: открыто, доставка, бесплатная доставка."""

    @classmethod
    def setUpTestData(cls):
        def venue(name, slug, **branch_kwargs):
            r = Restaurant.objects.create(name_ru=name, slug=slug, rating=4)
            Branch.objects.create(restaurant=r, name_ru="Центр", **branch_kwargs)
            return r

        venue("Круглосуточная", "t-f-open", is_open_24h=True,
              delivery_enabled=True, free_delivery_from=1000)
        venue("С доставкой", "t-f-dlv", delivery_enabled=True)
        venue("Без ничего", "t-f-none")

    def _names(self, **params):
        h = self.client.get(reverse("public_site:restaurants_list"),
                            params).content.decode()
        return {n for n in ("Круглосуточная", "С доставкой", "Без ничего")
                if f">{n}</div>" in h}

    def test_no_filters(self):
        self.assertEqual(len(self._names()), 3)

    def test_open_now(self):
        self.assertEqual(self._names(open_now="1"), {"Круглосуточная"})

    def test_delivery(self):
        self.assertEqual(self._names(delivery="1"), {"Круглосуточная", "С доставкой"})

    def test_free_delivery(self):
        self.assertEqual(self._names(free="1"), {"Круглосуточная"})

    def test_filters_combine(self):
        self.assertEqual(self._names(delivery="1", free="1"), {"Круглосуточная"})

    def test_links_keep_other_filters(self):
        """Нажатие на одну пилюлю не должно сбрасывать остальные."""
        h = self.client.get(reverse("public_site:restaurants_list"),
                            {"delivery": "1", "cat": "pizza"}).content.decode()
        self.assertIn("open_now=1&amp;delivery=1", h)


class CatalogueShowcaseTests(TestCase):
    """Каталог показывает те же карточки, что и главная.

    Раньше /restaurants/ собирал карточки без блюда-визитки: на главной
    у заведения было фото еды, а в каталоге — размытый логотип.
    """

    @classmethod
    def setUpTestData(cls):
        from catalog.models import BranchItem
        cls.rest = Restaurant.objects.create(name_ru="Чайхана", slug="t-cat-dish",
                                             rating=4.8)
        cls.branch = Branch.objects.create(restaurant=cls.rest, name_ru="Центр")
        cls.item = Item.objects.create(restaurant=cls.rest, name_ru="Казан-кебаб")
        BranchItem.objects.create(branch=cls.branch, item=cls.item, price=420,
                                  is_signature=True)

    def test_signature_dish_is_on_the_card(self):
        h = self.client.get(reverse("public_site:restaurants_list")).content.decode()
        self.assertIn("Казан-кебаб", h)
        self.assertIn("rc-dish", h)

    def test_promo_code_is_not_shown(self):
        """Промокод убран с витрины — как и на главной."""
        from core.models import PromoCode
        PromoCode.objects.create(branch=self.branch, code="CATALOG10",
                                 discount_value=10, is_active=True)
        h = self.client.get(reverse("public_site:restaurants_list")).content.decode()
        self.assertNotIn("CATALOG10", h)


class SuspendedVenueTests(TestCase):
    """Отключённое за неоплату заведение объясняется, а не молчит 404-й."""

    @classmethod
    def setUpTestData(cls):
        cls.rest = Restaurant.objects.create(name_ru="Должник", slug="t-debt",
                                             rating=4)
        cls.branch = Branch.objects.create(restaurant=cls.rest, name_ru="Центр")
        cls.ok = Restaurant.objects.create(name_ru="Платит", slug="t-paid", rating=5)
        Branch.objects.create(restaurant=cls.ok, name_ru="Центр")

    def _suspend(self):
        Restaurant.objects.filter(id=self.rest.id).update(is_suspended=True)

    def test_menu_shows_the_notice_instead_of_404(self):
        self._suspend()
        r = self.client.get(reverse("public_site:branch_menu", args=[self.branch.id]))
        self.assertEqual(r.status_code, 503)
        h = r.content.decode()
        self.assertIn("Должник", h)
        self.assertIn("задолженность", h)
        self.assertIn("администратором Webordo", h)

    def test_notice_never_publishes_our_phone(self):
        """Главное правило этой страницы: личного номера на ней нет.

        Он стоял тут главной кнопкой, и звонили по нему гости — те, кто
        пришёл по QR со стола и хотел забронировать стол. Проверяем всю
        страницу целиком, а не только карточку: номер сидел ещё и в шапке
        с подвалом, так что заглушка без него, но с общим футером, всё
        равно оставалась бы телефонным справочником.
        """
        self._suspend()
        for url in (reverse("public_site:branch_menu", args=[self.branch.id]),
                    reverse("public_site:restaurant_contacts", args=[self.rest.slug]),
                    reverse("public_site:restaurant_about", args=[self.rest.slug])):
            with self.subTest(url=url):
                h = self.client.get(url).content.decode()
                for form in ("0558 212 040", "996558212040", "558212040",
                             "+996558212040"):
                    self.assertNotIn(form, h, f"номер просочился как «{form}»")

    def test_paying_venue_keeps_the_partner_contacts(self):
        """Флаг прячет контакты только на заглушке.

        Иначе одной правкой можно снять кнопку «Подключить бизнес» со
        всего сайта и не заметить этого.
        """
        h = self.client.get(
            reverse("public_site:branch_menu", args=[self.branch.id])).content.decode()
        self.assertIn("996558212040", h)

    def test_venue_pages_show_the_notice(self):
        self._suspend()
        for name in ("restaurant_contacts", "restaurant_about"):
            with self.subTest(page=name):
                r = self.client.get(reverse(f"public_site:{name}", args=[self.rest.slug]))
                self.assertEqual(r.status_code, 503)

    def test_paying_venue_is_untouched(self):
        r = self.client.get(reverse("public_site:branch_menu", args=[self.branch.id]))
        self.assertEqual(r.status_code, 200)

    def test_plain_inactive_venue_still_gives_404(self):
        """Удалённое или дублирующее заведение не обвиняем в неуплате."""
        Restaurant.objects.filter(id=self.rest.id).update(is_active=False)
        r = self.client.get(reverse("public_site:branch_menu", args=[self.branch.id]))
        self.assertEqual(r.status_code, 404)

    def test_suspended_wins_over_inactive(self):
        """Заведение обычно гасят обеими галочками — причина важнее."""
        Restaurant.objects.filter(id=self.rest.id).update(
            is_active=False, is_suspended=True)
        r = self.client.get(reverse("public_site:branch_menu", args=[self.branch.id]))
        self.assertEqual(r.status_code, 503)

    def test_suspended_venue_leaves_the_listings(self):
        self._suspend()
        for url in (reverse("public_site:home"),
                    reverse("public_site:restaurants_list")):
            with self.subTest(url=url):
                h = self.client.get(url).content.decode()
                self.assertNotIn("Должник", h)
                self.assertIn("Платит", h)

    def test_notice_has_no_emoji(self):
        """Значки нарисованы в SVG: эмодзи на этой странице не должно быть."""
        import re
        self._suspend()
        h = self.client.get(
            reverse("public_site:branch_menu", args=[self.branch.id])).content.decode()
        # Только сама карточка: подвал сайта и его эмодзи тут ни при чём.
        body = h.split('<div class="sp-wrap">')[1].split("</main>")[0]
        emoji = re.findall(r"[\U0001F300-\U0001FAFF☀-➿]", body)
        self.assertEqual(emoji, [])


class HomeMapTests(TestCase):
    """Карта на главной.

    Она однажды уже сломалась молча: провайдер плиток начал требовать
    API-ключ и вместо карты отдавал картинку «API KEY REQUIRED». Тесты
    ловят именно это — что адрес плиток доезжает до страницы и что он
    не ведёт к провайдеру, который без ключа ничего не рисует.
    """

    def setUp(self):
        self.rest = Restaurant.objects.create(name_ru="Карта кафе", slug="map-cafe")
        self.branch = Branch.objects.create(
            restaurant=self.rest, name_ru="Центр", is_active=True)

    def test_tile_source_reaches_the_page(self):
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn("_hmTiles", h)
        self.assertIn("{z}/{x}/{y}", h)

    def test_no_keyless_carto(self):
        """CARTO без ключа отдаёт заглушку вместо плиток — его тут быть не должно."""
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertNotIn("cartocdn.com", h)

    def test_attribution_is_present(self):
        """Копирайт карты обязателен по лицензии источника."""
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn("attribution", h)
        self.assertIn("openstreetmap.org/copyright", h)

    def test_branch_without_coords_is_not_a_point(self):
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn("const _hmPoints = []", h)

    def test_branch_with_coords_becomes_a_point(self):
        Branch.objects.filter(id=self.branch.id).update(
            lat="40.5283000", lon="72.7985000")
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn('"lat": 40.5283', h)
        self.assertIn('"type": "restaurant"', h)

    def test_points_carry_no_emoji(self):
        """Значки меток рисуются в SVG, эмодзи в данных точек не нужны."""
        Branch.objects.filter(id=self.branch.id).update(
            lat="40.5283000", lon="72.7985000")
        h = self.client.get(reverse("public_site:home")).content.decode()
        points = h.split("const _hmPoints = ")[1].split(";\n")[0]
        self.assertNotIn("\\ud83c", points.encode("ascii", "backslashreplace").decode())
        self.assertNotIn('"icon"', points)


class PricingPageTests(TestCase):
    """Страница тарифов: цифры из одного источника и ничего не потеряно."""

    def setUp(self):
        self.url = reverse("public_site:pricing")

    def test_page_opens(self):
        r = self.client.get(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertTemplateUsed(r, "public_site/pricing.html")

    def test_all_tiers_are_shown(self):
        from public_site.pricing_data import TIERS
        h = self.client.get(self.url).content.decode()
        for t in TIERS:
            with self.subTest(tier=t["name"]):
                self.assertIn(t["name"], h)
                self.assertIn(f'{t["price"]:,}'.replace(",", " "), h.replace(" ", " "))

    def test_fitness_price_is_five_thousand(self):
        from public_site.pricing_data import FITNESS
        self.assertEqual(FITNESS["price"], 5000)
        h = self.client.get(self.url).content.decode()
        self.assertIn("Фитнес-клуб", h)

    def test_every_module_and_onetime_row_is_rendered(self):
        from public_site.pricing_data import MODULES, ONETIME, SUPPORT
        h = self.client.get(self.url).content.decode()
        for row in list(MODULES) + list(ONETIME) + list(SUPPORT):
            with self.subTest(row=row["name"]):
                self.assertIn(row["name"], h)

    def test_example_totals_are_computed_not_typed(self):
        """Итог складывается из строк — разойтись с прайсом он не может."""
        from public_site.pricing_data import context
        for ex in context()["examples"]:
            with self.subTest(example=ex["name"]):
                self.assertEqual(ex["total"], sum(r[1] for r in ex["rows"]))

    def test_known_totals(self):
        from public_site.pricing_data import context
        totals = {ex["name"]: ex["total"] for ex in context()["examples"]}
        self.assertEqual(totals["Доставка без зала"], 1200)
        self.assertEqual(totals["Кафе с залом"], 3200)
        self.assertEqual(totals["Сеть из трёх кофеен"], 11200)

    def test_links_from_header_and_footer(self):
        h = self.client.get(reverse("public_site:home")).content.decode()
        self.assertIn(self.url, h)

    def test_no_emoji_in_the_price_blocks(self):
        """Значки на странице цен нарисованы, а не эмодзи."""
        import re
        h = self.client.get(self.url).content.decode()
        body = h.split('class="pr-wrap', 1)[1].split("</div>\n</div>")[0]
        self.assertEqual(re.findall(r"[\U0001F300-\U0001FAFF]", body), [])
