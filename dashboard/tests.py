"""Касса: размер блюда должен доходить до заказа, склада и чека."""

import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalog.models import (BranchCategory, BranchCategoryItem, BranchItem,
                            BranchItemSize, Category, Item, MenuSet)
from core.models import Branch, Restaurant
from orders.models import Order


class PosSizesTests(TestCase):
    """Пицца 30 и 40 см — две разные строки с разной ценой и расходом."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            username="kassir", email="k@example.com", password="x")
        rest = Restaurant.objects.create(name_ru="Тест", slug="test-pos-sizes")
        cls.branch = Branch.objects.create(restaurant=rest, name_ru="Центр")

        menu = MenuSet.objects.create(restaurant=rest, name="Основное")
        cat = Category.objects.create(menu_set=menu, name_ru="Пицца")
        cls.bc = BranchCategory.objects.create(branch=cls.branch, category=cat)

        # Блюдо с размерами: цена самого блюда — заведомо «неправильная»,
        # чтобы поймать, если касса посчитает по ней, а не по размеру.
        pizza = Item.objects.create(restaurant=rest, name_ru="Маргарита")
        cls.bi = BranchItem.objects.create(branch=cls.branch, item=pizza, price=999)
        BranchCategoryItem.objects.create(branch_category=cls.bc, branch_item=cls.bi)
        cls.s30 = BranchItemSize.objects.create(
            branch_item=cls.bi, name="30 см", price=450,
            tc_factor=Decimal("1"), is_default=True)
        cls.s40 = BranchItemSize.objects.create(
            branch_item=cls.bi, name="40 см", price=700,
            tc_factor=Decimal("1.6"))
        cls.s_off = BranchItemSize.objects.create(
            branch_item=cls.bi, name="50 см", price=900, is_active=False)

        # Блюдо без размеров — должно работать как раньше.
        tea = Item.objects.create(restaurant=rest, name_ru="Чай")
        cls.bi_tea = BranchItem.objects.create(branch=cls.branch, item=tea, price=80)
        BranchCategoryItem.objects.create(branch_category=cls.bc, branch_item=cls.bi_tea)

    def setUp(self):
        self.client.force_login(self.user)

    def _order(self, items):
        r = self.client.post(
            reverse("dashboard:pos_order_create", args=[self.branch.id]),
            data=json.dumps({"items": items, "type": "pickup", "payment": "cash"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        d = r.json()
        self.assertTrue(d["ok"], d)
        return Order.objects.get(id=d["order_id"]), d

    # ── Страница кассы ──────────────────────────────────────────────────────
    def test_tile_asks_for_size(self):
        h = self.client.get(reverse("dashboard:pos", args=[self.branch.id])).content.decode()
        self.assertIn(f"openSizePicker({self.bi.id})", h)
        self.assertIn("от 450 сом", h)           # цена от размера, не 999
        self.assertNotIn("999 сом", h)
        self.assertIn("30 см", h)
        self.assertIn("40 см", h)
        self.assertNotIn("50 см", h)             # выключенный размер не предлагаем
        # Чай без размеров кладём в заказ одним тапом, как раньше.
        self.assertIn(f"addToCart({self.bi_tea.id},", h)

    # ── Заказ ───────────────────────────────────────────────────────────────
    def test_size_saved_with_price_and_factor(self):
        order, d = self._order([
            {"bi_id": self.bi.id, "qty": 2, "size_id": self.s40.id},
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s30.id},
            {"bi_id": self.bi_tea.id, "qty": 1, "size_id": None},
        ])
        rows = {(oi.item.name_ru, oi.size_name): oi for oi in order.items.all()}
        self.assertEqual(sorted(k[1] for k in rows), ["", "30 см", "40 см"])

        big = rows[("Маргарита", "40 см")]
        self.assertEqual(big.price_snapshot, Decimal("700"))
        self.assertEqual(big.line_total, Decimal("1400"))
        self.assertEqual(big.size_factor, Decimal("1.6"))

        small = rows[("Маргарита", "30 см")]
        self.assertEqual(small.price_snapshot, Decimal("450"))
        self.assertEqual(small.size_factor, Decimal("1"))

        tea = rows[("Чай", "")]
        self.assertEqual(tea.price_snapshot, Decimal("80"))
        self.assertEqual(tea.size_factor, Decimal("1"))

        # Итог считает сервер по размерам: 700*2 + 450 + 80
        self.assertEqual(Decimal(d["total"]), Decimal("1930"))

    def test_price_comes_from_base_not_request(self):
        """Присланную цену не принимаем — считаем по размеру из базы."""
        order, d = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s40.id, "price": 1},
        ])
        self.assertEqual(order.total_amount, Decimal("700"))

    def test_missing_size_falls_back_to_default(self):
        """Старая вкладка кассы без размера: берём размер по умолчанию."""
        order, _ = self._order([{"bi_id": self.bi.id, "qty": 1}])
        oi = order.items.get()
        self.assertEqual(oi.size_name, "30 см")
        self.assertEqual(oi.price_snapshot, Decimal("450"))

    def test_disabled_size_rejected(self):
        """Выключенный размер не проходит — иначе продадим снятое с меню."""
        order, _ = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s_off.id},
        ])
        oi = order.items.get()
        self.assertEqual(oi.size_name, "30 см")
        self.assertEqual(oi.price_snapshot, Decimal("450"))

    def test_size_from_other_dish_rejected(self):
        """Размер чужого блюда не принимаем."""
        other = Item.objects.create(restaurant=self.branch.restaurant,
                                    name_ru="Лазанья")
        bi2 = BranchItem.objects.create(branch=self.branch, item=other, price=300)
        z2 = BranchItemSize.objects.create(branch_item=bi2, name="XL", price=5)
        order, _ = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": z2.id},
        ])
        oi = order.items.get()
        self.assertEqual(oi.size_name, "30 см")

    # ── Чек ─────────────────────────────────────────────────────────────────
    def test_receipt_shows_size(self):
        order, _ = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s40.id},
            {"bi_id": self.bi_tea.id, "qty": 1},
        ])
        h = self.client.get(
            reverse("dashboard:pos_receipt", args=[order.id])).content.decode()
        self.assertIn("Маргарита (40 см)", h)
        self.assertIn("Чай", h)

    def test_printed_receipt_shows_size(self):
        from printing.jobs import _receipt_ticket, _with_size
        order, _ = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s40.id},
        ])
        self.assertEqual(_with_size(order.items.get()), "Маргарита (40 см)")
        text = _receipt_ticket(order, self.branch.restaurant)
        self.assertIn("Маргарита (40 см)", text)

    # ── Очередь и стол ──────────────────────────────────────────────────────
    def test_live_queue_shows_size(self):
        order, _ = self._order([
            {"bi_id": self.bi.id, "qty": 1, "size_id": self.s40.id},
        ])
        order.status = Order.Status.NEW
        order.save(update_fields=["status"])
        d = self.client.get(
            reverse("dashboard:pos_live_orders", args=[self.branch.id])).json()
        names = [i["name"] for o in d["orders"] for i in o["items"]]
        self.assertIn("Маргарита (40 см)", names)


class SignatureDishTests(TestCase):
    """Фирменное блюдо отмечается в кабинете, и оно у филиала одно."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            username="owner", email="o@example.com", password="x")
        rest = Restaurant.objects.create(name_ru="Тест", slug="t-signature")
        cls.branch = Branch.objects.create(restaurant=rest, name_ru="Центр")
        cls.a = BranchItem.objects.create(
            branch=cls.branch, price=300,
            item=Item.objects.create(restaurant=rest, name_ru="Лагман"))
        cls.b = BranchItem.objects.create(
            branch=cls.branch, price=250,
            item=Item.objects.create(restaurant=rest, name_ru="Плов"))

    def setUp(self):
        self.client.force_login(self.user)

    def _save(self, bi, signature):
        data = {"name_ru": bi.item.name_ru, "price": str(int(bi.price)),
                "is_available": "on"}
        if signature:
            data["is_signature"] = "on"
        r = self.client.post(
            reverse("dashboard:item_edit", args=[bi.id]), data)
        self.assertIn(r.status_code, (200, 302), r.status_code)

    def test_checkbox_is_on_the_page(self):
        h = self.client.get(
            reverse("dashboard:item_edit", args=[self.a.id])).content.decode()
        self.assertIn('name="is_signature"', h)
        self.assertIn("Фирменное блюдо", h)

    def test_mark_and_unmark(self):
        self._save(self.a, True)
        self.a.refresh_from_db()
        self.assertTrue(self.a.is_signature)

        self._save(self.a, False)
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_signature)

    def test_only_one_per_branch(self):
        """Отметили второе — с первого отметка снимается."""
        self._save(self.a, True)
        self._save(self.b, True)
        self.a.refresh_from_db(); self.b.refresh_from_db()
        self.assertFalse(self.a.is_signature)
        self.assertTrue(self.b.is_signature)


class BranchSignaturePickerTests(TestCase):
    """Фирменное блюдо выбирается прямо в настройках филиала."""

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            username="boss", email="b@example.com", password="x")
        rest = Restaurant.objects.create(name_ru="Тест", slug="t-br-sig")
        cls.branch = Branch.objects.create(restaurant=rest, name_ru="Центр")
        cls.tea = BranchItem.objects.create(
            branch=cls.branch, price=60, is_signature=True,
            item=Item.objects.create(restaurant=rest, name_ru="Чай"))
        cls.plov = BranchItem.objects.create(
            branch=cls.branch, price=320,
            item=Item.objects.create(restaurant=rest, name_ru="Плов"))
        cls.hidden = BranchItem.objects.create(
            branch=cls.branch, price=100, is_available=False,
            item=Item.objects.create(restaurant=rest, name_ru="Снятое"))

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("dashboard:branch_edit", args=[self.branch.id])

    def _post(self, value):
        r = self.client.post(self.url, {
            "name_ru": self.branch.name_ru, "signature_item": value})
        self.assertIn(r.status_code, (200, 302))

    def test_picker_lists_available_dishes(self):
        h = self.client.get(self.url).content.decode()
        self.assertIn('name="signature_item"', h)
        self.assertIn("Плов", h)
        self.assertNotIn("Снятое", h)          # снятое с продажи не предлагаем
        self.assertIn(f'value="{self.tea.id}" selected', h.replace("\n", " "))

    def test_change_dish(self):
        self._post(str(self.plov.id))
        self.tea.refresh_from_db(); self.plov.refresh_from_db()
        self.assertFalse(self.tea.is_signature)
        self.assertTrue(self.plov.is_signature)

    def test_clear_falls_back_to_auto(self):
        self._post("")
        self.tea.refresh_from_db()
        self.assertFalse(self.tea.is_signature)

    def test_foreign_dish_ignored(self):
        """Блюдо чужого филиала через форму не подставить."""
        other = Restaurant.objects.create(name_ru="Чужой", slug="t-br-other")
        ob = Branch.objects.create(restaurant=other, name_ru="Там")
        alien = BranchItem.objects.create(
            branch=ob, price=10,
            item=Item.objects.create(restaurant=other, name_ru="Чужое"))
        self._post(str(alien.id))
        alien.refresh_from_db()
        self.assertFalse(alien.is_signature)
