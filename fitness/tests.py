# -*- coding: utf-8 -*-
"""Заморозка абонемента: правила, автоматический выход и кабинет."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from fitness import services
from fitness.models import (ClubStaff, FitnessClub, Member, Membership,
                            MembershipPlan)


def make_club(**kw):
    return FitnessClub.objects.create(name="Зал", slug="zal", **kw)


class FreezeRulesTests(TestCase):
    """Сколько дней заморозки даёт абонемент — решает тариф."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Месяц", visits_number=0, validity_days=30,
            freeze_days_limit=14, price=2000)
        self.member = Member.objects.create(club=self.club, full_name="Айгуль")

    def sell(self, **kw):
        ms = Membership.objects.create(member=self.member, plan=self.plan,
                                       price=self.plan.price, **kw)
        ms.activate(self.today)
        return ms

    def test_freeze_moves_the_end_date(self):
        ms = self.sell()
        was = ms.end_date
        ok, msg = services.freeze(ms, 7)
        self.assertTrue(ok, msg)
        self.assertEqual(ms.end_date, was + timedelta(days=7))
        self.assertEqual(ms.freeze_until, self.today + timedelta(days=7))
        self.assertFalse(ms.is_usable(self.today))

    def test_cannot_freeze_longer_than_the_plan_allows(self):
        """Просят 30 при лимите 14 — замораживаем на 14 и говорим об этом."""
        ms = self.sell()
        ok, msg = services.freeze(ms, 30)
        self.assertTrue(ok)
        self.assertEqual(ms.freeze_days, 14)
        self.assertIn("не осталось", msg)

    def test_limit_is_counted_across_several_freezes(self):
        ms = self.sell()
        services.freeze(ms, 10)
        services.unfreeze(ms)          # в тот же день — израсходовано 0
        ms.freeze_used_days = 10       # как будто отлежал все десять
        ms.save(update_fields=["freeze_used_days"])
        self.assertEqual(ms.freeze_left, 4)
        ok, msg = services.freeze(ms, 7)
        self.assertTrue(ok)
        self.assertEqual(ms.freeze_days, 4)

    def test_no_freeze_when_the_plan_gives_none(self):
        self.plan.freeze_days_limit = 0
        self.plan.save(update_fields=["freeze_days_limit"])
        ms = self.sell()
        ok, msg = services.freeze(ms, 7)
        self.assertFalse(ok)
        self.assertIn("не предусмотрена", msg)
        self.assertFalse(ms.is_frozen)

    def test_exhausted_days_are_refused_with_a_reason(self):
        ms = self.sell()
        ms.freeze_used_days = 14
        ms.save(update_fields=["freeze_used_days"])
        ok, msg = services.freeze(ms, 1)
        self.assertFalse(ok)
        self.assertIn("кончились", msg)

    def test_not_started_membership_is_not_frozen(self):
        """Срок идёт с первого посещения — замораживать нечего."""
        ms = Membership.objects.create(member=self.member, plan=self.plan)
        ok, msg = services.freeze(ms, 7)
        self.assertFalse(ok)
        self.assertIn("не начат", msg)

    def test_double_freeze_is_refused(self):
        ms = self.sell()
        services.freeze(ms, 7)
        ok, msg = services.freeze(ms, 7)
        self.assertFalse(ok)
        self.assertIn("уже заморожен", msg)


class UnfreezeTests(TestCase):
    """Досрочная разморозка возвращает клубу неиспользованные дни."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Месяц", visits_number=0, validity_days=30,
            freeze_days_limit=20, price=2000)
        self.member = Member.objects.create(club=self.club, full_name="Бакыт")
        self.ms = Membership.objects.create(member=self.member, plan=self.plan)
        self.ms.activate(self.today)

    def test_unused_days_come_back(self):
        services.freeze(self.ms, 10)
        end_frozen = self.ms.end_date
        # Прошло три дня — остальные семь человек не использовал.
        self.ms.freeze_start = self.today - timedelta(days=3)
        self.ms.save(update_fields=["freeze_start"])

        ok, msg = services.unfreeze(self.ms)
        self.assertTrue(ok, msg)
        self.assertEqual(self.ms.end_date, end_frozen - timedelta(days=7))
        self.assertEqual(self.ms.freeze_used_days, 3)
        self.assertEqual(self.ms.freeze_left, 17)
        self.assertTrue(self.ms.is_usable(self.today))

    def test_unfreezing_a_free_membership_says_so(self):
        ok, msg = services.unfreeze(self.ms)
        self.assertFalse(ok)
        self.assertIn("не заморожен", msg)


class AutoThawTests(TestCase):
    """Заморозка на неделю обязана кончиться через неделю сама."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Месяц", visits_number=0, validity_days=30,
            freeze_days_limit=30, price=2000)
        self.member = Member.objects.create(club=self.club, full_name="Чолпон")
        self.ms = Membership.objects.create(member=self.member, plan=self.plan)
        self.ms.activate(self.today)

    def freeze_in_the_past(self, days, ago):
        services.freeze(self.ms, days)
        self.ms.freeze_start = self.today - timedelta(days=ago)
        self.ms.freeze_until = self.ms.freeze_start + timedelta(days=days)
        self.ms.save(update_fields=["freeze_start", "freeze_until"])

    def test_expired_freeze_does_not_block_entry(self):
        """Даже до того, как флаг успели снять: читаем по дате."""
        self.freeze_in_the_past(7, ago=9)
        self.assertTrue(self.ms.is_frozen)        # флаг ещё стоит
        self.assertFalse(self.ms.frozen_now())    # а заморозки уже нет
        self.assertEqual(self.ms.state(), "active")
        self.assertTrue(self.ms.is_usable())

    def test_thaw_clears_the_flag_and_counts_the_days(self):
        self.freeze_in_the_past(7, ago=9)
        self.assertEqual(services.thaw_expired(self.club), 1)
        self.ms.refresh_from_db()
        self.assertFalse(self.ms.is_frozen)
        self.assertEqual(self.ms.freeze_used_days, 7)
        self.assertIsNone(self.ms.freeze_until)

    def test_a_running_freeze_is_left_alone(self):
        services.freeze(self.ms, 7)
        self.assertEqual(services.thaw_expired(self.club), 0)
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.is_frozen)

    def test_check_in_lets_in_after_the_freeze_has_run_out(self):
        self.freeze_in_the_past(7, ago=9)
        ok, msg, visit = services.check_in(self.club, self.member)
        self.assertTrue(ok, msg)
        self.assertTrue(visit.success)

    def test_check_in_names_the_date_while_frozen(self):
        services.freeze(self.ms, 7)
        ok, msg, visit = services.check_in(self.club, self.member)
        self.assertFalse(ok)
        self.assertIn("заморожен до", msg)

    def test_command_thaws(self):
        from django.core.management import call_command
        self.freeze_in_the_past(7, ago=9)
        call_command("fitness_thaw", verbosity=0)
        self.ms.refresh_from_db()
        self.assertFalse(self.ms.is_frozen)

    def test_dry_run_changes_nothing(self):
        from django.core.management import call_command
        self.freeze_in_the_past(7, ago=9)
        call_command("fitness_thaw", dry_run=True, verbosity=0)
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.is_frozen)


class FreezeInTheOfficeTests(TestCase):
    """Кассир должен находить заморозку и понимать, что он нажал."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Месяц", visits_number=0, validity_days=30,
            freeze_days_limit=14, price=2000)
        self.member = Member.objects.create(club=self.club, full_name="Динара")
        self.ms = Membership.objects.create(member=self.member, plan=self.plan)
        self.ms.activate(self.today)

        user = get_user_model().objects.create_user("kassir", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.client.force_login(user)

    def card(self):
        return self.client.get(reverse("fitness_dash:member_detail",
                                       args=[self.club.id, self.member.id])
                               ).content.decode()

    def act(self, **data):
        return self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]), data, follow=True)

    def test_card_offers_the_freeze_with_ready_terms(self):
        h = self.card()
        self.assertIn("Заморозить абонемент", h)
        self.assertIn('data-frz="7"', h)
        self.assertIn('data-frz="14"', h)
        self.assertIn("осталось 14 из 14 дн.", h)

    def test_card_explains_when_the_plan_has_no_freeze(self):
        """Пустое место кассир читает как «кнопку спрятали»."""
        self.plan.freeze_days_limit = 0
        self.plan.save(update_fields=["freeze_days_limit"])
        self.assertIn("Заморозка не предусмотрена", self.card())

    def test_freezing_from_the_card_reports_the_date(self):
        r = self.act(action="freeze", days=7)
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.frozen_now())
        said = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("Заморожен на 7 дней", said)
        self.assertIn("выйдет", said)

    def test_refusal_is_explained_not_silent(self):
        self.plan.freeze_days_limit = 0
        self.plan.save(update_fields=["freeze_days_limit"])
        r = self.act(action="freeze", days=7)
        said = " ".join(str(m) for m in r.context["messages"])
        self.assertIn("не предусмотрена", said)

    def test_frozen_card_shows_the_thaw_date_and_a_way_back(self):
        services.freeze(self.ms, 7)
        h = self.card()
        self.assertIn("Заморожен до", h)
        self.assertIn("Разморозить сейчас", h)
        self.assertIn("разморозится сам", h)

    def test_pass_panel_can_freeze_too(self):
        """Кассир стоит на проходе — заморозка нужна там же."""
        h = self.client.get(reverse("fitness_dash:member_pass_card",
                                    args=[self.club.id, self.member.id])
                            ).content.decode()
        self.assertIn("Заморозить", h)
        self.assertIn('name="action" value="freeze"', h)

    def test_pass_panel_offers_to_thaw_a_frozen_one(self):
        services.freeze(self.ms, 7)
        h = self.client.get(reverse("fitness_dash:member_pass_card",
                                    args=[self.club.id, self.member.id])
                            ).content.decode()
        self.assertIn("Разморозить сейчас", h)
        self.assertIn("заморожен до", h.lower())

    def test_member_list_shows_until_when(self):
        services.freeze(self.ms, 7)
        h = self.client.get(reverse("fitness_dash:members",
                                    args=[self.club.id])).content.decode()
        self.assertIn("заморожен", h)
        self.assertIn(self.ms.freeze_until.strftime("%d.%m"), h)

    def test_back_goes_where_the_cashier_was(self):
        url = reverse("fitness_dash:members", args=[self.club.id])
        r = self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]),
            {"action": "freeze", "days": 7, "back": url})
        self.assertRedirects(r, url)

    def test_back_to_another_site_is_ignored(self):
        r = self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]),
            {"action": "freeze", "days": 7, "back": "https://example.com/"})
        self.assertNotIn("example.com", r["Location"])


class PlanFreezeSetupTests(TestCase):
    """Дни заморозки задаются там же, где остальной абонемент."""

    def setUp(self):
        self.club = make_club()
        user = get_user_model().objects.create_user("admin1", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.ADMIN)
        self.client.force_login(user)
        self.url = reverse("fitness_dash:setup", args=[self.club.id])

    def test_new_plan_keeps_the_freeze_days(self):
        self.client.post(self.url, {"what": "plan", "p_name": "Месяц",
                                    "p_visits": 0, "p_days": 30,
                                    "p_freeze": 14, "p_price": 2000})
        plan = MembershipPlan.objects.get(name="Месяц")
        self.assertEqual(plan.freeze_days_limit, 14)

    def test_plan_can_be_edited(self):
        plan = MembershipPlan.objects.create(club=self.club, name="Месяц",
                                             validity_days=30, price=2000)
        self.client.post(self.url, {"what": "plan_edit", "plan_id": plan.id,
                                    "p_name": "Месяц", "p_visits": 0,
                                    "p_days": 30, "p_freeze": 21,
                                    "p_price": 2000, "p_active": "on"})
        plan.refresh_from_db()
        self.assertEqual(plan.freeze_days_limit, 21)

    def test_setup_shows_the_field(self):
        MembershipPlan.objects.create(club=self.club, name="Месяц",
                                      validity_days=30, freeze_days_limit=14,
                                      price=2000)
        h = self.client.get(self.url).content.decode()
        self.assertIn('name="p_freeze"', h)
        self.assertIn("заморозка до 14 дн.", h)


# ── ОШИБКА ПРИ ПРОДАЖЕ: НЕ ТОТ ТАРИФ, НЕ ТО НАПРАВЛЕНИЕ, НЕ ТА ГРУППА ────────

from fitness.models import GroupMember, Section, TrainingGroup


class FixWrongSaleTests(TestCase):
    """Записали на кикбоксинг вместо боевого самбо — надо уметь исправить.

    Жалоба с ресепшена: направление меняли, сохранялось, а в списке
    клиентов всё равно «Кикбоксинг». Причина — в списке стоит название
    ТАРИФА, а сменить тариф у проданного абонемента было нельзя вообще.
    И группа оставалась старой: ею управляли только из карточки группы.
    """

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.kick = Section.objects.create(club=self.club, name="Кикбоксинг")
        self.sambo = Section.objects.create(club=self.club, name="Боевое самбо")

        self.plan_kick = MembershipPlan.objects.create(
            club=self.club, name="Кикбоксинг 12", visits_number=12,
            validity_days=30, price=2000, section=self.kick)
        self.plan_sambo = MembershipPlan.objects.create(
            club=self.club, name="Боевое самбо 12", visits_number=12,
            validity_days=30, price=2200, section=self.sambo)

        self.g_kick = TrainingGroup.objects.create(
            club=self.club, name="Кикбоксинг вечер", section=self.kick)
        self.g_sambo = TrainingGroup.objects.create(
            club=self.club, name="Самбо вечер", section=self.sambo)

        self.member = Member.objects.create(club=self.club, full_name="Каримов")
        self.ms = Membership.objects.create(
            member=self.member, plan=self.plan_kick, section=self.kick,
            price=self.plan_kick.price, remaining_visits=12)
        self.ms.activate(self.today)
        GroupMember.objects.create(group=self.g_kick, member=self.member)

        user = get_user_model().objects.create_user("kassir2", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.client.force_login(user)

    def card(self):
        return self.client.get(
            reverse("fitness_dash:member_detail",
                    args=[self.club.id, self.member.id])).content.decode()

    def edit(self, **data):
        data.setdefault("action", "edit")
        return self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]), data, follow=True)

    def links(self):
        return {l.group.name: l.is_active
                for l in self.member.group_links.select_related("group")}

    # ── форма ──

    def test_edit_form_offers_plan_section_and_group(self):
        h = self.card()
        self.assertIn('name="plan"', h)
        self.assertIn('name="section"', h)
        self.assertIn('name="group"', h)
        self.assertIn("Боевое самбо 12", h)
        self.assertIn("Самбо вечер", h)

    def test_current_group_is_preselected(self):
        h = self.card()
        self.assertIn(f'value="{self.g_kick.id}"\n                            selected', h.replace("\r", ""))

    # ── тариф ──

    def test_plan_can_be_changed(self):
        """Главное: в списке клиентов стоит имя тарифа, а не направления."""
        self.edit(plan=self.plan_sambo.id, section=self.sambo.id,
                  group=self.g_sambo.id, group_from=self.member.group_links.first().id)
        self.ms.refresh_from_db()
        self.assertEqual(self.ms.plan_id, self.plan_sambo.id)
        self.assertEqual(self.ms.section_id, self.sambo.id)

    def test_members_list_shows_the_new_plan(self):
        self.edit(plan=self.plan_sambo.id, section=self.sambo.id)
        h = self.client.get(reverse("fitness_dash:members",
                                    args=[self.club.id])).content.decode()
        self.assertIn("Боевое самбо 12", h)
        self.assertNotIn("Кикбоксинг 12", h)

    def test_plan_of_another_club_is_ignored(self):
        alien = MembershipPlan.objects.create(
            club=FitnessClub.objects.create(name="Чужой", slug="chuzhoy"),
            name="Чужой тариф",
            visits_number=0, validity_days=30, price=1)
        self.edit(plan=alien.id)
        self.ms.refresh_from_db()
        self.assertEqual(self.ms.plan_id, self.plan_kick.id)

    def test_money_and_visits_are_not_silently_rewritten(self):
        """Абонемент могли оплатить — цифры переписывать нельзя."""
        self.edit(plan=self.plan_sambo.id)
        self.ms.refresh_from_db()
        self.assertEqual(self.ms.price, self.plan_kick.price)
        self.assertEqual(self.ms.remaining_visits, 12)

    def test_paid_membership_keeps_zero_debt(self):
        """Смена тарифа не выдумывает долг у оплаченного абонемента.

        Долг здесь всегда считается как цена − скидка − оплачено, и
        считался так и раньше. Проверяем, что смена тарифа в эту формулу
        не вмешивается: цену-то мы не трогаем.
        """
        self.ms.paid_amount = self.ms.price
        self.ms.debt_amount = 0
        self.ms.save(update_fields=["paid_amount", "debt_amount"])
        self.edit(plan=self.plan_sambo.id)
        self.ms.refresh_from_db()
        self.assertEqual(self.ms.debt_amount, 0)
        self.assertEqual(self.ms.price, self.plan_kick.price)

    def test_message_is_shown_once(self):
        """Сообщение печатали оба базовых шаблона — выходило по два раза."""
        r = self.edit(plan=self.plan_sambo.id)
        self.assertEqual(r.content.decode().count("тариф: Кикбоксинг 12"), 1)

    # ── группа ──

    def test_group_moves_with_the_membership(self):
        link = self.member.group_links.first()
        r = self.edit(plan=self.plan_sambo.id, section=self.sambo.id,
                      group=self.g_sambo.id, group_from=link.id)
        self.assertEqual(self.links(),
                         {"Кикбоксинг вечер": False, "Самбо вечер": True})
        self.assertContains(r, "Самбо вечер")

    def test_group_can_be_cleared(self):
        link = self.member.group_links.first()
        self.edit(group="", group_from=link.id)
        self.assertEqual(self.links(), {"Кикбоксинг вечер": False})

    def test_returning_to_a_group_reuses_the_same_link(self):
        """Иначе в истории группы два «вошёл» на одного человека."""
        link = self.member.group_links.first()
        self.edit(group=self.g_sambo.id, group_from=link.id)
        back = self.member.group_links.get(group=self.g_sambo)
        self.edit(group=self.g_kick.id, group_from=back.id)
        self.assertEqual(self.member.group_links.count(), 2)
        self.assertEqual(self.links(),
                         {"Кикбоксинг вечер": True, "Самбо вечер": False})

    def test_group_untouched_when_the_field_is_absent(self):
        """Форма без поля группы (другой экран) группу не трогает."""
        self.edit(plan=self.plan_sambo.id)
        self.assertEqual(self.links(), {"Кикбоксинг вечер": True})

    def test_group_of_another_club_is_ignored(self):
        alien_club = FitnessClub.objects.create(name="Чужой2", slug="chuzhoy2")
        alien = TrainingGroup.objects.create(club=alien_club, name="Чужая")
        link = self.member.group_links.first()
        self.edit(group=alien.id, group_from=link.id)
        self.assertFalse(
            GroupMember.objects.filter(member=self.member, group=alien).exists())

    def test_everything_at_once_is_reported_in_one_message(self):
        link = self.member.group_links.first()
        r = self.edit(plan=self.plan_sambo.id, section=self.sambo.id,
                      group=self.g_sambo.id, group_from=link.id)
        h = r.content.decode()
        self.assertIn("тариф: Кикбоксинг 12 → Боевое самбо 12", h)
        self.assertIn("направление: Кикбоксинг → Боевое самбо", h)
        self.assertIn("группа: Кикбоксинг · Кикбоксинг вечер → Боевое самбо · Самбо вечер", h)


class MemberDeleteTests(TestCase):
    """Удаление клиента: пустую карточку убираем, историю — прячем.

    Кассир сообщила, что удалить человека «не получается». Фиксируем
    фактическое поведение, чтобы было с чем сверяться.
    """

    def setUp(self):
        self.club = make_club()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Месяц", visits_number=0,
            validity_days=30, price=2000)
        user = get_user_model().objects.create_user("kassir3", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.client.force_login(user)

    def kill(self, member):
        return self.client.post(
            reverse("fitness_dash:member_delete",
                    args=[self.club.id, member.id]), follow=True)

    def test_empty_card_is_deleted_for_good(self):
        m = Member.objects.create(club=self.club, full_name="Задвоился")
        self.kill(m)
        self.assertFalse(Member.objects.filter(id=m.id).exists())

    def test_card_with_a_membership_is_hidden_not_deleted(self):
        m = Member.objects.create(club=self.club, full_name="Каримов")
        Membership.objects.create(member=m, plan=self.plan, price=2000)
        r = self.kill(m)
        m.refresh_from_db()
        self.assertFalse(m.is_active)
        self.assertContains(r, "скрыт из списка")

    def test_hidden_member_leaves_the_plain_list(self):
        m = Member.objects.create(club=self.club, full_name="Каримов")
        Membership.objects.create(member=m, plan=self.plan, price=2000)
        self.kill(m)
        h = self.client.get(reverse("fitness_dash:members",
                                    args=[self.club.id])).content.decode()
        self.assertNotIn("Каримов", h)

    def test_search_still_finds_him_and_says_he_is_hidden(self):
        """Он находится поиском — и это видно по пометке, а не молча."""
        m = Member.objects.create(club=self.club, full_name="Каримов")
        Membership.objects.create(member=m, plan=self.plan, price=2000)
        self.kill(m)
        h = self.client.get(reverse("fitness_dash:members", args=[self.club.id]),
                            {"q": "Каримов"}).content.decode()
        self.assertIn("Каримов", h)
        self.assertIn("скрыт", h)
