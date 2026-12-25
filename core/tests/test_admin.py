# -*- coding: utf-8 -*-
"""Проверки админки: главная, реестр заведений и порядок разделов.

Эти страницы ломаются тихо. Главная считает цифры по шестнадцати
моделям из шестнадцати приложений: достаточно переименовать поле в
одном из них, и страница упадёт с 500 — причём только у того, кто зайдёт
в админку, то есть у владельца. Поэтому каждое направление здесь
проверяется отдельно, а не «страница открылась».
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.admin_dashboard import (APP_SECTIONS, SIDEBAR_ORDER, VERTICALS,
                                  attention_items, dashboard_stats,
                                  grouped_apps, venue_rows)
from core.models import Branch, Restaurant, Review
from integrations.models import TelegramRecipient
from orders.models import Order

User = get_user_model()


class AdminPagesTestCase(TestCase):
    """Общий вход: админка доступна только staff, поэтому он нужен всем."""

    @classmethod
    def setUpTestData(cls):
        cls.boss = User.objects.create_superuser(
            "admin_qa", "admin_qa@example.test", "x" * 14)

    def setUp(self):
        self.client.force_login(self.boss)


class DashboardPageTests(AdminPagesTestCase):
    def test_index_opens(self):
        r = self.client.get(reverse("admin:index"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Панель управления")
        self.assertContains(r, "Все заведения")

    def test_index_shows_sections_not_alphabet(self):
        r = self.client.get(reverse("admin:index"))
        for title, _apps in APP_SECTIONS:
            self.assertContains(r, title)

    def test_counts_are_computed_not_typed(self):
        Restaurant.objects.create(name_ru="Тест-кафе", slug="test-kafe-qa")
        before = dashboard_stats()["venues_total"]
        Restaurant.objects.create(name_ru="Тест-кафе 2", slug="test-kafe-qa-2")
        self.assertEqual(dashboard_stats()["venues_total"], before + 1)

    def test_revenue_counts_only_closed_orders(self):
        rest = Restaurant.objects.create(name_ru="Выручка", slug="vyruchka-qa")
        branch = Branch.objects.create(restaurant=rest, name_ru="Точка")
        Order.objects.create(branch=branch, status=Order.Status.CLOSED,
                             total_amount=Decimal("500"))
        Order.objects.create(branch=branch, status=Order.Status.NEW,
                             total_amount=Decimal("900"))
        self.assertEqual(dashboard_stats()["revenue_today"], Decimal("500"))

    def test_every_vertical_can_be_counted(self):
        """Каждое направление считается: поле name/slug на месте."""
        for v in VERTICALS:
            with self.subTest(vertical=v.key):
                model = v.get_model()
                model.objects.filter(**{f"{v.name_field}__isnull": True}).count()
                model.objects.filter(is_active=True).count()

    def test_every_vertical_public_url_reverses(self):
        """Ссылка «открыть на сайте» не должна быть выдуманной."""
        for v in VERTICALS:
            with self.subTest(vertical=v.key):
                try:
                    reverse(v.public_url, kwargs={"slug": "proverka"})
                except NoReverseMatch:  # pragma: no cover
                    self.fail(f"{v.key}: нет маршрута {v.public_url}")

    def test_every_vertical_admin_changelist_reverses(self):
        for v in VERTICALS:
            with self.subTest(vertical=v.key):
                reverse(v.admin_changelist)


class AttentionTests(AdminPagesTestCase):
    """Счётчики проверяем приростом, а не абсолютным числом.

    В базе уже есть заведение из data-миграции (картинг), поэтому «ноль
    филиалов без Telegram» здесь недостижим, и жёсткое число в тесте
    сломалось бы от любой новой миграции с данными.
    """

    @staticmethod
    def _count(title):
        for item in attention_items():
            if item["title"] == title:
                return item["count"]
        return 0

    def test_rows_with_zero_are_hidden(self):
        """Пустая строка — это напоминание ни о чём, её быть не должно."""
        self.assertTrue(all(i["count"] > 0 for i in attention_items()))

    def test_every_row_has_a_link_and_an_explanation(self):
        for item in attention_items():
            with self.subTest(title=item["title"]):
                self.assertTrue(item["url"])
                self.assertTrue(item["hint"])

    def test_suspended_venue_shows_up(self):
        before = self._count("Отключены за неоплату")
        Restaurant.objects.create(name_ru="Должник", slug="dolzhnik-qa",
                                  is_suspended=True)
        self.assertEqual(self._count("Отключены за неоплату"), before + 1)

    def test_branch_without_telegram_shows_up(self):
        before = self._count("Филиалы без Telegram")
        rest = Restaurant.objects.create(name_ru="Немой", slug="nemoy-qa")
        Branch.objects.create(restaurant=rest, name_ru="Точка")
        self.assertEqual(self._count("Филиалы без Telegram"), before + 1)

    def test_branch_with_telegram_is_quiet(self):
        before = self._count("Филиалы без Telegram")
        rest = Restaurant.objects.create(name_ru="Говорящий", slug="govor-qa")
        branch = Branch.objects.create(restaurant=rest, name_ru="Точка")
        TelegramRecipient.objects.create(branch=branch, chat_id="-100500",
                                         is_active=True)
        self.assertEqual(self._count("Филиалы без Telegram"), before)

    def test_suspended_venue_branch_is_not_counted_as_mute(self):
        """У отключённого за неоплату заказов и так нет — это другой диагноз."""
        before = self._count("Филиалы без Telegram")
        rest = Restaurant.objects.create(name_ru="Должник-2", slug="dolg2-qa",
                                         is_suspended=True)
        Branch.objects.create(restaurant=rest, name_ru="Точка")
        self.assertEqual(self._count("Филиалы без Telegram"), before)

    def test_stuck_order_shows_up(self):
        before = self._count("Заказы висят в «Новый» больше 2 часов")
        rest = Restaurant.objects.create(name_ru="Завис", slug="zavis-qa")
        branch = Branch.objects.create(restaurant=rest, name_ru="Точка")
        order = Order.objects.create(branch=branch, status=Order.Status.NEW,
                                     total_amount=Decimal("100"))
        Order.objects.filter(pk=order.pk).update(
            created_at=timezone.now() - timedelta(hours=5))
        self.assertEqual(self._count("Заказы висят в «Новый» больше 2 часов"),
                         before + 1)

    def test_fresh_new_order_is_not_stuck(self):
        before = self._count("Заказы висят в «Новый» больше 2 часов")
        rest = Restaurant.objects.create(name_ru="Свежий", slug="svezh-qa")
        branch = Branch.objects.create(restaurant=rest, name_ru="Точка")
        Order.objects.create(branch=branch, status=Order.Status.NEW,
                             total_amount=Decimal("100"))
        self.assertEqual(self._count("Заказы висят в «Новый» больше 2 часов"),
                         before)

    def test_unpublished_review_shows_up(self):
        before = self._count("Отзывы ждут модерации")
        rest = Restaurant.objects.create(name_ru="Отзыв", slug="otzyv-qa")
        branch = Branch.objects.create(restaurant=rest, name_ru="Точка")
        Review.objects.create(branch=branch, nickname="Гость",
                              text="Понравилось", is_published=False)
        self.assertEqual(self._count("Отзывы ждут модерации"), before + 1)


class VenueRegistryTests(AdminPagesTestCase):
    def setUp(self):
        super().setUp()
        self.ok = Restaurant.objects.create(name_ru="Работающее", slug="rab-qa")
        self.debt = Restaurant.objects.create(name_ru="Должник", slug="dolg-qa",
                                              is_suspended=True)
        self.off = Restaurant.objects.create(name_ru="Выключено", slug="off-qa",
                                             is_active=False)

    def test_page_opens(self):
        r = self.client.get(reverse("admin_venues"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Работающее")
        self.assertContains(r, "Должник")

    def test_requires_staff(self):
        self.client.logout()
        User.objects.create_user("ne_staff_qa", password="y" * 14)
        self.client.login(username="ne_staff_qa", password="y" * 14)
        r = self.client.get(reverse("admin_venues"))
        self.assertEqual(r.status_code, 302)
        self.assertIn("login", r["Location"])

    def test_search_narrows(self):
        r = self.client.get(reverse("admin_venues"), {"q": "Должник"})
        self.assertContains(r, "Должник")
        self.assertNotContains(r, "Работающее")

    def test_filter_by_vertical(self):
        r = self.client.get(reverse("admin_venues"), {"v": "restaurants"})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(all(row["vertical"].key == "restaurants"
                            for row in r.context["rows"]))

    def test_three_states_are_told_apart(self):
        states = {r["name"]: r["state"] for r in venue_rows()}
        self.assertEqual(states["Работающее"], "active")
        self.assertEqual(states["Должник"], "suspended")
        self.assertEqual(states["Выключено"], "inactive")

    def test_status_filter_suspended(self):
        rows = venue_rows(status="suspended")
        self.assertEqual([r["name"] for r in rows], ["Должник"])

    def test_branch_count_is_real(self):
        Branch.objects.create(restaurant=self.ok, name_ru="Точка 1")
        Branch.objects.create(restaurant=self.ok, name_ru="Точка 2")
        row = next(r for r in venue_rows() if r["name"] == "Работающее")
        self.assertEqual(row["branch_count"], 2)


class SidebarOrderTests(TestCase):
    def test_settings_order_matches_sections(self):
        """Порядок в меню и секции на главной — один и тот же список.

        Разойдутся — и один и тот же раздел окажется в меню в одном
        месте, а на главной в другом.
        """
        from django.conf import settings
        self.assertEqual(settings.JAZZMIN_SETTINGS["order_with_respect_to"],
                         SIDEBAR_ORDER)

    def test_unknown_app_is_not_lost(self):
        sections = grouped_apps([
            {"app_label": "core", "name": "Основное", "models": []},
            {"app_label": "nechto", "name": "Нечто", "models": []},
        ])
        labels = [a["app_label"] for s in sections for a in s["apps"]]
        self.assertIn("nechto", labels)

    def test_every_installed_app_with_admin_has_a_section(self):
        """Новое приложение нужно дописать в APP_SECTIONS, а не забыть."""
        from django.contrib import admin
        known = set(SIDEBAR_ORDER)
        registered = {m._meta.app_label for m in admin.site._registry}
        self.assertEqual(registered - known, set())


class ChangelistRenderTests(AdminPagesTestCase):
    """Списки должны открываться, а не только считаться.

    Первый заход сюда стоил двух пятисоток: format_html без аргументов в
    Django 6 кидает TypeError, и ни один тест на цифры этого не ловил —
    колонку никто не рисовал. Теперь рисуем.
    """

    def setUp(self):
        super().setUp()
        self.rest = Restaurant.objects.create(name_ru="Список", slug="spisok-qa")
        self.branch = Branch.objects.create(restaurant=self.rest, name_ru="Точка")

    def test_restaurant_changelist_renders(self):
        r = self.client.get(reverse("admin:core_restaurant_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Заказов за 7 дней")
        self.assertContains(r, "Точек")

    def test_restaurant_changelist_renders_with_orders(self):
        TelegramRecipient.objects.create(branch=self.branch, chat_id="-3",
                                         is_active=True)
        Order.objects.create(branch=self.branch, status=Order.Status.CLOSED,
                             total_amount=Decimal("250"))
        r = self.client.get(reverse("admin:core_restaurant_changelist"))
        self.assertEqual(r.status_code, 200)

    def test_branch_changelist_shows_mute_branch(self):
        r = self.client.get(reverse("admin:core_branch_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Telegram")
        self.assertContains(r, "нет")

    def test_branch_changelist_shows_connected_branch(self):
        TelegramRecipient.objects.create(branch=self.branch, chat_id="-4",
                                         is_active=True)
        r = self.client.get(reverse("admin:core_branch_changelist"))
        self.assertEqual(r.status_code, 200)

    def test_order_changelist_renders_status_badge(self):
        Order.objects.create(branch=self.branch, status=Order.Status.NEW,
                             total_amount=Decimal("100"))
        r = self.client.get(reverse("admin:orders_order_changelist"))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "border-radius:999px")

    def test_admin_code_has_no_emoji(self):
        """В интерфейсе продукта эмодзи не используются — админка тоже.

        Проверяем исходники admin.py целиком, а не список actions: эмодзи
        одинаково легко попадает и в описание действия, и в заголовок
        колонки, и в fieldset.
        """
        import os
        import re

        from django.conf import settings

        emoji = re.compile("[\U0001F300-\U0001FAFF\u2600-\u26FF\u2705\u274C\uFE0F]")
        bad = []
        for dirpath, dirs, files in os.walk(settings.BASE_DIR):
            dirs[:] = [d for d in dirs
                       if d not in {"venv", "staticfiles", "node_modules",
                                    ".git", ".claude", "media"}]
            if "admin.py" not in files:
                continue
            path = os.path.join(dirpath, "admin.py")
            with open(path, encoding="utf-8") as fh:
                for n, line in enumerate(fh, 1):
                    # ★ и ⯨ — типографские знаки, которыми рисуется
                    # рейтинг в списке магазинов, а не эмодзи.
                    line = line.replace("\u2605", "").replace("\u2606", "")
                    line = line.replace("\u2be8", "")
                    if emoji.search(line):
                        rel = os.path.relpath(path, settings.BASE_DIR)
                        bad.append(f"{rel}:{n}")
        self.assertEqual(bad, [], "эмодзи в админке: " + ", ".join(bad))


class AppLabelTests(TestCase):
    def test_every_app_has_a_human_name(self):
        """В меню не должно быть «Core», «Shops» и «Public_Site».

        AppConfig.verbose_name не требует миграции, так что отговорки
        тут нет: приложение без подписи показывается владельцу своим
        техническим именем.
        """
        from django.apps import apps as django_apps

        bad = []
        for label in SIDEBAR_ORDER:
            if label == "auth":      # имя даёт сам Django, уже по-русски
                continue
            name = str(django_apps.get_app_config(label).verbose_name)
            if name == label.replace("_", " ").title() or name == label.title():
                bad.append(label)
        self.assertEqual(bad, [], "приложения без подписи: " + ", ".join(bad))

    def test_every_registered_model_has_a_human_name(self):
        """В меню не должно быть «Store branchs» и «Drug categorys».

        Множественное число Django достраивает сам, приписывая «s», и на
        русских названиях это даёт мусор. Модель без Meta.verbose_name
        видно сразу — её имя совпадает с именем класса.
        """
        import re

        from django.contrib import admin

        bad = []
        for model in admin.site._registry:
            opts = model._meta
            if opts.app_label == "auth":   # имена даёт сам Django
                continue
            auto = re.sub(r"(?<!^)(?=[A-Z])", " ", opts.object_name).lower()
            if str(opts.verbose_name) == auto:
                bad.append(f"{opts.app_label}.{opts.object_name}")
        self.assertEqual(sorted(bad), [],
                         "модели без русского названия: " + ", ".join(sorted(bad)))

    def test_model_names_are_not_half_latin(self):
        """«Каraоке-заведение» — реальная опечатка, прожившая в меню год.

        Русское название с латинскими буквами внутри слова глазом не
        ловится: «а» и «a» выглядят одинаково.
        """
        import re

        from django.contrib import admin

        latin = re.compile(r"[A-Za-z]")
        cyrillic = re.compile(r"[А-Яа-яЁё]")
        # Латиница рядом с кириллицей законна, когда это имя продукта:
        # «Получатели в Telegram», «IT Агентства».
        allowed = ("Telegram", "WhatsApp", "QR", "IT", "SMS")

        bad = []
        for model in admin.site._registry:
            for name in (str(model._meta.verbose_name),
                         str(model._meta.verbose_name_plural)):
                clean = name
                for word in allowed:
                    clean = clean.replace(word, "")
                if latin.search(clean) and cyrillic.search(clean):
                    bad.append(f"{model._meta.app_label}: {name}")
        self.assertEqual(sorted(set(bad)), [])

    def test_plurals_are_not_machine_made(self):
        """«Этажы», «Категорияs» — следы автоматического множественного."""
        from django.contrib import admin

        bad = []
        for model in admin.site._registry:
            plural = str(model._meta.verbose_name_plural)
            if plural.endswith(("жы", "шы", "чы", "щы", "кы", "гы", "хы")):
                bad.append(f"{model._meta.app_label}: {plural}")
        self.assertEqual(sorted(bad), [])


class BranchTelegramFilterTests(AdminPagesTestCase):
    """Ссылка «филиалы без Telegram» должна приводить именно к ним."""

    def setUp(self):
        super().setUp()
        rest = Restaurant.objects.create(name_ru="Фильтр", slug="filtr-qa")
        self.mute = Branch.objects.create(restaurant=rest, name_ru="Молчит")
        self.loud = Branch.objects.create(restaurant=rest, name_ru="Говорит")
        TelegramRecipient.objects.create(branch=self.loud, chat_id="-7",
                                         is_active=True)

    def test_filter_no(self):
        r = self.client.get(reverse("admin:core_branch_changelist"), {"tg": "no"})
        self.assertEqual(r.status_code, 200)
        names = [b.name_ru for b in r.context["cl"].result_list]
        self.assertIn("Молчит", names)
        self.assertNotIn("Говорит", names)

    def test_filter_yes(self):
        r = self.client.get(reverse("admin:core_branch_changelist"), {"tg": "yes"})
        names = [b.name_ru for b in r.context["cl"].result_list]
        self.assertIn("Говорит", names)
        self.assertNotIn("Молчит", names)

    def test_attention_link_uses_the_filter(self):
        row = next(i for i in attention_items()
                   if i["title"] == "Филиалы без Telegram")
        self.assertIn("tg=no", row["url"])
