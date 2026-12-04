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
        """После пересчёта правка меню снова помечает заведение."""
        from core.food_tagger import retag
        Item.objects.create(restaurant=self.r, name_ru="Пицца")
        retag(self.r)
        self.assertIsNotNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

        Item.objects.create(restaurant=self.r, name_ru="Ролл Филадельфия")
        self.assertIsNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

    def test_section_change_marks_dirty(self):
        from core.food_tagger import retag
        retag(self.r)
        Category.objects.create(menu_set=self.menu, name_ru="Бургеры")
        self.assertIsNone(Restaurant.objects.get(pk=self.r.pk).food_tagged_at)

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
