# -*- coding: utf-8 -*-
"""Юр. организации: договорная цена, Instagram, заведение агентства."""

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from legal.models import LegalOrg, LegalService


class NegotiablePriceTests(TestCase):
    """Ноль в цене означает «договорная», а не «ноль сом»."""

    def setUp(self):
        self.org = LegalOrg.objects.create(
            name="Контора", slug="kontora", phone="0555 123456")
        self.url = reverse("legal:legal_detail", args=[self.org.slug])

    def test_zero_price_reads_as_negotiable(self):
        LegalService.objects.create(org=self.org, name="Консультация", price=0)
        h = self.client.get(self.url).content.decode()
        self.assertIn('class="svc-price svc-price-deal"', h)
        self.assertIn("Договорная", h)
        # «0 сом» гость читает как «бесплатно» или как сбой
        self.assertNotIn("0\u00a0сом", h)

    def test_real_price_is_shown_as_a_sum(self):
        LegalService.objects.create(org=self.org, name="Иск", price=5000)
        h = self.client.get(self.url).content.decode()
        self.assertIn("5 000", h.replace("\u00a0", " "))
        # Слово «Договорная» на странице есть всегда — оно лежит в
        # словаре для скрипта заявки, а класс svc-price-deal есть в
        # <style>. Поэтому смотрим на саму плашку цены в разметке.
        self.assertNotIn('class="svc-price svc-price-deal"', h)

    def test_negotiable_gets_an_explanation(self):
        LegalService.objects.create(org=self.org, name="Консультация", price=0)
        h = self.client.get(self.url).content.decode()
        self.assertIn("обсудим на консультации", h)

    def test_own_note_wins_over_the_default(self):
        LegalService.objects.create(org=self.org, name="Консультация", price=0,
                                    price_note="за час")
        h = self.client.get(self.url).content.decode()
        self.assertIn("за час", h)
        self.assertNotIn("обсудим на консультации", h)


class InstagramLinkTests(TestCase):

    def test_link_is_shown_when_set(self):
        org = LegalOrg.objects.create(
            name="Контора", slug="kontora",
            instagram_url="https://www.instagram.com/example/")
        h = self.client.get(reverse("legal:legal_detail", args=[org.slug])).content.decode()
        self.assertIn("instagram.com/example", h)

    def test_no_empty_button_without_a_link(self):
        """В подвале сайта свой Instagram, поэтому смотрим на саму кнопку."""
        org = LegalOrg.objects.create(name="Контора", slug="kontora")
        h = self.client.get(reverse("legal:legal_detail", args=[org.slug])).content.decode()
        self.assertNotIn("ld-ig-btn", h)


class AddKunguroffCommandTests(TestCase):
    """Команда заводит агентство и не плодит копий при повторе."""

    def test_creates_org_with_services(self):
        call_command("add_kunguroff")
        org = LegalOrg.objects.get(slug="kunguroff-partners")
        self.assertTrue(org.is_active)
        self.assertTrue(org.instagram_url)
        self.assertGreaterEqual(org.services.count(), 10)

    def test_all_prices_are_negotiable(self):
        call_command("add_kunguroff")
        org = LegalOrg.objects.get(slug="kunguroff-partners")
        prices = set(org.services.values_list("price", flat=True))
        self.assertEqual({int(p) for p in prices}, {0})

    def test_second_run_changes_nothing(self):
        call_command("add_kunguroff")
        before = LegalService.objects.count()
        call_command("add_kunguroff")
        self.assertEqual(LegalOrg.objects.filter(slug="kunguroff-partners").count(), 1)
        self.assertEqual(LegalService.objects.count(), before)

    def test_second_run_keeps_the_phone(self):
        """Телефон вбивают в админке — повтор команды не должен его стирать."""
        call_command("add_kunguroff", phone="0555 123456")
        call_command("add_kunguroff")
        org = LegalOrg.objects.get(slug="kunguroff-partners")
        self.assertEqual(org.phone, "0555 123456")

    def test_reset_services_rewrites_them(self):
        call_command("add_kunguroff")
        org = LegalOrg.objects.get(slug="kunguroff-partners")
        LegalService.objects.create(org=org, name="Лишняя услуга", price=0)
        call_command("add_kunguroff", reset_services=True)
        names = set(org.services.values_list("name", flat=True))
        self.assertNotIn("Лишняя услуга", names)

    def test_page_opens(self):
        call_command("add_kunguroff", phone="0555 123456")
        r = self.client.get(reverse("legal:legal_detail", args=["kunguroff-partners"]))
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Kunguroff &amp; Partners")


class ServiceIconTests(TestCase):
    """У карточки услуги своя нарисованная обложка, когда фото нет."""

    def setUp(self):
        self.org = LegalOrg.objects.create(
            name="Контора", slug="kontora", phone="0555 123456")
        self.url = reverse("legal:legal_detail", args=[self.org.slug])

    def test_each_service_gets_its_own_icon(self):
        """Иначе витрина из одинаковых значков хуже, чем совсем без них."""
        from legal.icons import icon_for
        names = ["Юридическая консультация", "Регистрация и ликвидация бизнеса",
                 "Договоры: составление и проверка", "Представительство в суде",
                 "Взыскание долгов", "Трудовые споры", "Семейные дела",
                 "Недвижимость и земля", "Наследство",
                 "Налоговые проверки и споры", "Абонентское обслуживание бизнеса"]
        keys = [icon_for(n)[0] for n in names]
        self.assertEqual(len(set(keys)), len(names), keys)
        self.assertNotIn("scales", keys)

    def test_unknown_service_falls_back_to_scales(self):
        from legal.icons import icon_for
        self.assertEqual(icon_for("Нечто небывалое")[0], "scales")

    def test_root_matches_from_the_start_of_a_word(self):
        """«ип» — это ИП, а не «типовой договор»."""
        from legal.icons import icon_for
        self.assertEqual(icon_for("Типовой договор")[0], "contract")

    def test_cover_is_drawn_when_there_is_no_photo(self):
        LegalService.objects.create(org=self.org, name="Наследство", price=0)
        h = self.client.get(self.url).content.decode()
        self.assertIn('class="svc-cover"', h)
        self.assertIn('href="#ls-heir"', h)

    def test_photo_wins_over_the_drawn_cover(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        svc = LegalService.objects.create(org=self.org, name="Наследство", price=0)
        svc.photo = SimpleUploadedFile("x.jpg", b"\xff\xd8\xff", content_type="image/jpeg")
        svc.save()
        try:
            h = self.client.get(self.url).content.decode()
            self.assertIn('class="svc-photo"', h)
            self.assertNotIn('class="svc-cover"', h)
        finally:
            svc.photo.delete(save=False)

    def test_every_used_symbol_exists_in_the_sprite(self):
        """Опечатка в ключе даёт пустой квадрат и ни одной ошибки."""
        import re
        from django.template.loader import render_to_string
        from legal.icons import DEFAULT, RULES
        sprite = render_to_string("legal/_legal_icons.html")
        have = set(re.findall(r'<symbol id="([^"]+)"', sprite))
        want = {"ls-" + k for k, _c, _r in RULES} | {"ls-" + DEFAULT[0]}
        self.assertFalse(want - have, want - have)

    def test_light_tone_is_a_colour(self):
        from legal.icons import lighten
        self.assertTrue(lighten("#2563EB").startswith("#"))
        self.assertEqual(len(lighten("#2563EB")), 7)
        self.assertEqual(lighten("мусор"), "#F1F5F9")


class DrawLogoCommandTests(TestCase):
    """Логотип рисуется сам и не затирает загруженный клиентом."""

    def setUp(self):
        import shutil
        import tempfile
        from django.test import override_settings
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, True)
        ov = override_settings(MEDIA_ROOT=self.media)
        ov.enable()
        self.addCleanup(ov.disable)
        self.org = LegalOrg.objects.create(name="Kunguroff & Partners",
                                           slug="kunguroff-partners")

    def test_initials_come_from_the_name(self):
        from legal.management.commands.draw_legal_logo import initials_for
        self.assertEqual(initials_for("Kunguroff & Partners"), "K&P")
        self.assertEqual(initials_for("Контора"), "К")
        self.assertEqual(initials_for("Алиев и Партнёры"), "АП")
        self.assertEqual(initials_for(""), "")

    def test_draws_a_square_png(self):
        from PIL import Image
        call_command("draw_legal_logo", "kunguroff-partners")
        self.org.refresh_from_db()
        self.assertTrue(self.org.logo)
        with Image.open(self.org.logo.path) as im:
            self.assertEqual(im.format, "PNG")
            self.assertEqual(im.size, (512, 512))

    def test_existing_logo_is_kept(self):
        """Логотип мог загрузить сам клиент — рисунок ему не замена."""
        call_command("draw_legal_logo", "kunguroff-partners")
        self.org.refresh_from_db()
        first = self.org.logo.name
        call_command("draw_legal_logo", "kunguroff-partners")
        self.org.refresh_from_db()
        self.assertEqual(self.org.logo.name, first)

    def test_force_redraws(self):
        call_command("draw_legal_logo", "kunguroff-partners")
        self.org.refresh_from_db()
        first = self.org.logo.name
        call_command("draw_legal_logo", "kunguroff-partners", force=True)
        self.org.refresh_from_db()
        self.assertNotEqual(self.org.logo.name, first)

    def test_out_writes_a_file_and_leaves_the_base_alone(self):
        import os
        path = os.path.join(self.media, "probe.png")
        call_command("draw_legal_logo", "kunguroff-partners", out=path)
        self.assertTrue(os.path.getsize(path) > 1000)
        self.org.refresh_from_db()
        self.assertFalse(self.org.logo)

    def test_unknown_slug_is_an_error(self):
        from django.core.management.base import CommandError
        with self.assertRaises(CommandError):
            call_command("draw_legal_logo", "net-takoy")

    def test_logo_replaces_the_drawn_mark_on_the_page(self):
        # Имя класса есть и в <style>, поэтому смотрим на саму разметку.
        mark = 'class="ld-org-logo ld-org-logo-mark"'
        url = reverse("legal:legal_detail", args=[self.org.slug])
        self.assertIn(mark, self.client.get(url).content.decode())
        call_command("draw_legal_logo", "kunguroff-partners")
        h = self.client.get(url).content.decode()
        self.assertNotIn(mark, h)
        self.assertIn("legal/logos/kunguroff-partners", h)
