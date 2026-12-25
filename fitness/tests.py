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


# ── СТАТИСТИКА ПО НАПРАВЛЕНИЯМ ──────────────────────────────────────────────

from datetime import datetime

from fitness import stats as fit_stats
from fitness.models import Payment, Visit


class SectionStatsTests(TestCase):
    """«Сколько на ММА» — это два разных числа, и их нельзя путать."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.mma = Section.objects.create(club=self.club, name="ММА", sort_order=1)
        self.box = Section.objects.create(club=self.club, name="Бокс", sort_order=2)
        self.empty = Section.objects.create(club=self.club, name="Борьба", sort_order=3)

        self.plan_mma = MembershipPlan.objects.create(
            club=self.club, name="ММА месяц", visits_number=0,
            validity_days=30, price=3000, section=self.mma)
        self.plan_box = MembershipPlan.objects.create(
            club=self.club, name="Бокс месяц", visits_number=0,
            validity_days=30, price=2000, section=self.box)

        self.g_mma = TrainingGroup.objects.create(
            club=self.club, name="вечер", section=self.mma, capacity=10)
        self.g_box = TrainingGroup.objects.create(
            club=self.club, name="утро", section=self.box, capacity=8)

    def member(self, name, plan, section, *, group=None,
               last_visit_days=None, is_active=True):
        m = Member.objects.create(club=self.club, full_name=name)
        Membership.objects.create(member=m, plan=plan, section=section,
                                  price=plan.price, is_active=is_active)
        if group:
            GroupMember.objects.create(group=group, member=m)
        if last_visit_days is not None:
            Visit.objects.create(
                club=self.club, member=m, success=True,
                visit_time=timezone.now() - timedelta(days=last_visit_days))
        return m

    def rows(self, **kw):
        return {r["name"]: r for r in fit_stats.by_section(self.club, **kw)}

    # ── записан против ходит ──

    def test_sold_counts_active_memberships(self):
        self.member("А", self.plan_mma, self.mma)
        self.member("Б", self.plan_mma, self.mma)
        self.member("В", self.plan_box, self.box)
        r = self.rows()
        self.assertEqual(r["ММА"]["sold"], 2)
        self.assertEqual(r["Бокс"]["sold"], 1)

    def test_closed_membership_is_not_counted(self):
        self.member("Ушёл", self.plan_mma, self.mma, is_active=False)
        self.assertEqual(self.rows()["ММА"]["sold"], 0)

    def test_who_stopped_coming_is_separated(self):
        """51 продан и 20 ходит — ради этой разницы всё и считается."""
        self.member("Ходит", self.plan_mma, self.mma, last_visit_days=3)
        self.member("Пропал", self.plan_mma, self.mma, last_visit_days=45)
        self.member("Ни разу", self.plan_mma, self.mma)
        r = self.rows()["ММА"]
        self.assertEqual(r["sold"], 3)
        self.assertEqual(r["alive"], 1)
        self.assertEqual(r["stale"], 2)
        self.assertEqual(r["alive_pct"], 33)

    def test_visit_on_the_edge_of_the_window_still_counts(self):
        self.member("Край", self.plan_mma, self.mma,
                    last_visit_days=fit_stats.STALE_DAYS - 1)
        self.assertEqual(self.rows()["ММА"]["stale"], 0)

    # ── группы ──

    def test_groups_and_places(self):
        self.member("А", self.plan_mma, self.mma, group=self.g_mma)
        self.member("Б", self.plan_mma, self.mma, group=self.g_mma)
        r = self.rows()["ММА"]
        self.assertEqual(r["groups"], 1)
        self.assertEqual(r["in_groups"], 2)
        self.assertEqual(r["capacity"], 10)
        self.assertEqual(r["fill"], 20)

    def test_member_who_left_the_group_is_not_counted(self):
        m = self.member("Ушёл", self.plan_mma, self.mma, group=self.g_mma)
        link = m.group_links.first()
        link.is_active = False
        link.save(update_fields=["is_active"])
        self.assertEqual(self.rows()["ММА"]["in_groups"], 0)

    def test_sold_and_in_groups_are_different_numbers(self):
        """Абонемент есть, а в группу не записан — обычное дело."""
        self.member("В группе", self.plan_mma, self.mma, group=self.g_mma)
        self.member("Сам по себе", self.plan_mma, self.mma)
        r = self.rows()["ММА"]
        self.assertEqual(r["sold"], 2)
        self.assertEqual(r["in_groups"], 1)

    # ── период ──

    def test_visits_and_revenue_use_the_period(self):
        m = self.member("А", self.plan_mma, self.mma)
        ms = m.memberships.first()
        Visit.objects.create(club=self.club, member=m, membership=ms,
                             success=True, visit_time=timezone.now())
        Payment.objects.create(club=self.club, member=m, membership=ms, amount=3000)
        r = self.rows(start=self.today, end=self.today)["ММА"]
        self.assertEqual(r["visits"], 1)
        self.assertEqual(r["revenue"], 3000)

    def test_outside_the_period_nothing_is_counted(self):
        m = self.member("А", self.plan_mma, self.mma)
        ms = m.memberships.first()
        Visit.objects.create(club=self.club, member=m, membership=ms,
                             success=True, visit_time=timezone.now())
        day = self.today - timedelta(days=10)
        r = self.rows(start=day, end=day)["ММА"]
        self.assertEqual(r["visits"], 0)

    def test_without_a_period_visits_and_money_stay_zero(self):
        """Страница групп период не спрашивает — колонки просто пустые."""
        m = self.member("А", self.plan_mma, self.mma)
        Visit.objects.create(club=self.club, member=m,
                             membership=m.memberships.first(),
                             success=True, visit_time=timezone.now())
        self.assertEqual(self.rows()["ММА"]["visits"], 0)

    # ── края ──

    def test_empty_section_is_still_shown(self):
        """Направление без клиентов — это тоже ответ: не продаётся."""
        self.assertIn("Борьба", self.rows())
        self.assertEqual(self.rows()["Борьба"]["sold"], 0)

    def test_no_section_bucket_appears_only_when_needed(self):
        self.assertNotIn("Без направления", self.rows())
        plan = MembershipPlan.objects.create(
            club=self.club, name="Зал", visits_number=0,
            validity_days=30, price=1000)
        self.member("Ничей", plan, None)
        self.assertIn("Без направления", self.rows())

    def test_no_section_bucket_is_last(self):
        plan = MembershipPlan.objects.create(
            club=self.club, name="Зал", visits_number=0,
            validity_days=30, price=1000)
        for i in range(5):
            self.member(f"Ничей{i}", plan, None)
        self.member("А", self.plan_mma, self.mma)
        names = [r["name"] for r in fit_stats.by_section(self.club)]
        self.assertEqual(names[-1], "Без направления")

    def test_busiest_section_comes_first(self):
        self.member("А", self.plan_box, self.box)
        self.member("Б", self.plan_box, self.box)
        self.member("В", self.plan_mma, self.mma)
        self.assertEqual([r["name"] for r in fit_stats.by_section(self.club)][0],
                         "Бокс")

    def test_another_club_does_not_leak_in(self):
        other = FitnessClub.objects.create(name="Соседи", slug="sosedi")
        sec = Section.objects.create(club=other, name="ММА")
        plan = MembershipPlan.objects.create(
            club=other, name="ММА", visits_number=0, validity_days=30,
            price=1, section=sec)
        m = Member.objects.create(club=other, full_name="Чужой")
        Membership.objects.create(member=m, plan=plan, section=sec, price=1)
        self.assertEqual(self.rows()["ММА"]["sold"], 0)

    def test_totals_add_up(self):
        self.member("А", self.plan_mma, self.mma, group=self.g_mma,
                    last_visit_days=2)
        self.member("Б", self.plan_box, self.box, group=self.g_box,
                    last_visit_days=90)
        t = fit_stats.totals(fit_stats.by_section(self.club))
        self.assertEqual(t["sold"], 2)
        self.assertEqual(t["alive"], 1)
        self.assertEqual(t["stale"], 1)
        self.assertEqual(t["in_groups"], 2)
        self.assertEqual(t["groups"], 2)
        self.assertEqual(t["alive_pct"], 50)


class SectionStatsOnScreenTests(TestCase):
    """Цифры должны доезжать до экранов, а не только до функции."""

    def setUp(self):
        self.club = make_club()
        self.mma = Section.objects.create(club=self.club, name="ММА")
        plan = MembershipPlan.objects.create(
            club=self.club, name="ММА месяц", visits_number=0,
            validity_days=30, price=3000, section=self.mma)
        g = TrainingGroup.objects.create(club=self.club, name="вечер",
                                         section=self.mma, capacity=10)
        m = Member.objects.create(club=self.club, full_name="Боец")
        Membership.objects.create(member=m, plan=plan, section=self.mma, price=3000)
        GroupMember.objects.create(group=g, member=m)

        user = get_user_model().objects.create_user("admin_fit", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.ADMIN)
        self.client.force_login(user)

    def test_reports_show_the_section(self):
        h = self.client.get(reverse("fitness_dash:reports",
                                    args=[self.club.id])).content.decode()
        self.assertIn("По направлениям", h)
        self.assertIn("ММА", h)

    def test_groups_page_shows_the_section_summary(self):
        h = self.client.get(reverse("fitness_dash:groups",
                                    args=[self.club.id])).content.decode()
        self.assertIn("По направлениям", h)
        self.assertIn("в группах", h)


# ── УДАЛЕНИЕ АБОНЕМЕНТА С ОБЪЯСНИТЕЛЬНОЙ ────────────────────────────────────

from fitness.models import Installment, MembershipDeletion, Trainer


class DeleteMembershipTests(TestCase):
    """Абонемент сносится только с объяснительной, и след остаётся."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.sec = Section.objects.create(club=self.club, name="Бокс")
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Бокс месяц", visits_number=0,
            validity_days=30, price=3000, section=self.sec)
        self.member = Member.objects.create(club=self.club, full_name="Дубль Дублев")
        self.ms = Membership.objects.create(
            member=self.member, plan=self.plan, section=self.sec,
            price=3000, paid_amount=3000, debt_amount=0)

        self.admin = get_user_model().objects.create_user("adm", password="x" * 12)
        ClubStaff.objects.create(user=self.admin, club=self.club,
                                 role=ClubStaff.Role.ADMIN)

    def kill(self, reason, user=None):
        self.client.force_login(user or self.admin)
        return self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]),
            {"action": "delete", "reason": reason}, follow=True)

    # ── объяснительная ──

    def test_four_words_are_required(self):
        r = self.kill("дубль")
        self.assertTrue(Membership.objects.filter(id=self.ms.id).exists())
        self.assertContains(r, "хотя бы 4 слова")

    def test_three_words_are_not_enough(self):
        self.kill("пробили дважды ошибка")
        self.assertTrue(Membership.objects.filter(id=self.ms.id).exists())

    def test_four_words_delete_it(self):
        self.kill("пробили дважды по ошибке")
        self.assertFalse(Membership.objects.filter(id=self.ms.id).exists())

    def test_empty_reason_is_refused(self):
        self.kill("   ")
        self.assertTrue(Membership.objects.filter(id=self.ms.id).exists())

    def test_punctuation_is_not_a_word(self):
        """«дубль - - -» это одно слово, а не четыре."""
        self.kill("дубль - - -")
        self.assertTrue(Membership.objects.filter(id=self.ms.id).exists())

    def test_counting_matches_the_service(self):
        self.assertEqual(len(services.reason_words("пробили дважды по ошибке")), 4)
        self.assertEqual(len(services.reason_words("дубль - - -")), 1)
        self.assertEqual(len(services.reason_words("")), 0)

    # ── след ──

    def test_the_record_keeps_everything(self):
        Visit.objects.create(club=self.club, member=self.member,
                             membership=self.ms, success=True)
        Payment.objects.create(club=self.club, member=self.member,
                               membership=self.ms, amount=3000)
        self.kill("пробили дважды по ошибке кассира")

        rec = MembershipDeletion.objects.get()
        self.assertEqual(rec.member_name, "Дубль Дублев")
        self.assertEqual(rec.plan_name, "Бокс месяц")
        self.assertEqual(rec.section_name, "Бокс")
        self.assertEqual(rec.price, 3000)
        self.assertEqual(rec.paid_amount, 3000)
        self.assertEqual(rec.visits_count, 1)
        self.assertEqual(rec.payments_sum, 3000)
        self.assertEqual(rec.deleted_by, self.admin)
        self.assertIn("пробили дважды по ошибке", rec.reason)

    def test_record_survives_deleting_the_member(self):
        """Имя храним строкой — запись должна читаться и потом."""
        self.kill("пробили дважды по ошибке")
        self.member.delete()
        rec = MembershipDeletion.objects.get()
        self.assertIsNone(rec.member_id)
        self.assertEqual(rec.member_name, "Дубль Дублев")

    def test_nothing_is_written_when_refused(self):
        self.kill("мало")
        self.assertEqual(MembershipDeletion.objects.count(), 0)

    # ── деньги и история ──

    def test_payments_and_visits_survive(self):
        """Выручка клуба не должна проседать от удаления абонемента."""
        Visit.objects.create(club=self.club, member=self.member,
                             membership=self.ms, success=True)
        Payment.objects.create(club=self.club, member=self.member,
                               membership=self.ms, amount=3000)
        self.kill("пробили дважды по ошибке")
        self.assertEqual(Payment.objects.filter(club=self.club).count(), 1)
        self.assertEqual(Visit.objects.filter(club=self.club).count(), 1)
        self.assertIsNone(Payment.objects.get().membership_id)
        self.assertIsNone(Visit.objects.get().membership_id)

    def test_answer_warns_about_the_money(self):
        Payment.objects.create(club=self.club, member=self.member,
                               membership=self.ms, amount=3000)
        r = self.kill("пробили дважды по ошибке")
        self.assertContains(r, "остались в выручке клуба")

    def test_installments_go_with_it(self):
        Installment.objects.create(membership=self.ms, amount=1500,
                                   due_date=self.today)
        self.kill("пробили дважды по ошибке")
        self.assertEqual(Installment.objects.count(), 0)

    # ── кто может ──

    def test_cashier_cannot_delete(self):
        kassir = get_user_model().objects.create_user("kas", password="x" * 12)
        ClubStaff.objects.create(user=kassir, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.kill("пробили дважды по ошибке", user=kassir)
        self.assertTrue(Membership.objects.filter(id=self.ms.id).exists())

    def test_form_is_hidden_from_the_cashier(self):
        kassir = get_user_model().objects.create_user("kas2", password="x" * 12)
        ClubStaff.objects.create(user=kassir, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.client.force_login(kassir)
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertNotIn('value="delete"', h)

    def test_admin_sees_the_form(self):
        self.client.force_login(self.admin)
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertIn("Удалить абонемент", h)
        self.assertIn('name="reason"', h)

    def test_other_club_membership_is_untouchable(self):
        other = FitnessClub.objects.create(name="Соседи", slug="sosedi-del")
        plan = MembershipPlan.objects.create(club=other, name="П", visits_number=0,
                                             validity_days=30, price=1)
        m = Member.objects.create(club=other, full_name="Чужой")
        alien = Membership.objects.create(member=m, plan=plan, price=1)
        self.client.force_login(self.admin)
        r = self.client.post(
            reverse("fitness_dash:membership_action", args=[self.club.id, alien.id]),
            {"action": "delete", "reason": "пробили дважды по ошибке"})
        self.assertEqual(r.status_code, 404)
        self.assertTrue(Membership.objects.filter(id=alien.id).exists())

    def test_report_shows_the_deletion(self):
        self.kill("пробили дважды по ошибке кассира")
        h = self.client.get(reverse("fitness_dash:reports",
                                    args=[self.club.id])).content.decode()
        self.assertIn("Удалённые абонементы", h)
        self.assertIn("Дубль Дублев", h)
        self.assertIn("Бокс месяц", h)
        self.assertIn("пробили дважды по ошибке кассира", h)
        self.assertIn("adm", h)

    def test_report_is_silent_when_nothing_was_deleted(self):
        self.client.force_login(self.admin)
        h = self.client.get(reverse("fitness_dash:reports",
                                    args=[self.club.id])).content.decode()
        self.assertNotIn("Удалённые абонементы", h)

    def test_deletion_outside_the_period_is_not_listed(self):
        self.kill("пробили дважды по ошибке")
        day = self.today - timedelta(days=30)
        h = self.client.get(reverse("fitness_dash:reports", args=[self.club.id]),
                            {"from": day.isoformat(), "to": day.isoformat()}
                            ).content.decode()
        self.assertNotIn("Дубль Дублев", h)


# ── ЗАПИСЬ В ГРУППУ ПРЯМО ПРИ ПРОДАЖЕ ───────────────────────────────────────

class SellIntoGroupTests(TestCase):
    """Продали абонемент — тут же записали в группу своего направления."""

    def setUp(self):
        self.club = make_club()
        self.kick = Section.objects.create(club=self.club, name="Кикбоксинг")
        self.sambo = Section.objects.create(club=self.club, name="Боевое самбо")
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Кикбоксинг 12", visits_number=12,
            validity_days=30, price=2000, section=self.kick)
        self.g_kick = TrainingGroup.objects.create(
            club=self.club, name="вечер", section=self.kick)
        self.g_sambo = TrainingGroup.objects.create(
            club=self.club, name="вечер", section=self.sambo)
        self.g_any = TrainingGroup.objects.create(club=self.club, name="общая")

        self.member = Member.objects.create(club=self.club, full_name="Новичок")
        user = get_user_model().objects.create_user("kas_sell", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.CASHIER)
        self.client.force_login(user)

    def sell(self, **extra):
        data = {"plan_id": self.plan.id, "price": "2000", "paid": "2000",
                "method": "cash", "section": self.kick.id}
        data.update(extra)
        return self.client.post(
            reverse("fitness_dash:membership_sell",
                    args=[self.club.id, self.member.id]), data, follow=True)

    def groups_of(self):
        return sorted(l.group.name for l in
                      self.member.group_links.filter(is_active=True)
                      .select_related("group"))

    def test_sold_into_the_chosen_group(self):
        r = self.sell(group=self.g_kick.id)
        self.assertEqual(self.groups_of(), ["вечер"])
        self.assertContains(r, "Записан в группу")

    def test_without_a_group_nothing_is_written(self):
        self.sell(group="")
        self.assertEqual(self.groups_of(), [])

    def test_membership_is_sold_even_if_the_group_is_bogus(self):
        """Продажа важнее записи: деньги приняли — абонемент должен быть."""
        other = FitnessClub.objects.create(name="Чужой", slug="chuzhoy-sell")
        alien = TrainingGroup.objects.create(club=other, name="чужая")
        r = self.sell(group=alien.id)
        self.assertTrue(self.member.memberships.exists())
        self.assertEqual(self.groups_of(), [])
        self.assertContains(r, "в группу записать не удалось")

    def test_returning_member_reuses_the_same_link(self):
        GroupMember.objects.create(group=self.g_kick, member=self.member,
                                   is_active=False)
        self.sell(group=self.g_kick.id)
        self.assertEqual(self.member.group_links.count(), 1)
        self.assertEqual(self.groups_of(), ["вечер"])

    # ── форма ──

    def test_form_offers_groups_with_their_section(self):
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])
                            ).content.decode()
        self.assertIn('name="group"', h)
        self.assertIn("Записать в группу", h)
        # у каждой группы проставлено направление — по нему фильтрует JS
        self.assertIn(f'data-section="{self.kick.id}"', h)
        self.assertIn(f'data-section="{self.sambo.id}"', h)
        # группа без направления — с пустым значением
        self.assertIn('data-section=""', h)


# ── ЗАКРЫТИЕ И ОТКРЫТИЕ АБОНЕМЕНТА ──────────────────────────────────────────

class CloseAndReopenTests(TestCase):
    """Жалоба: «пишет, что абонемента нет, хотя по датам он есть».

    Абонемент был не просрочен, а закрыт — is_active=False. Закрыть его
    можно одним нажатием, а вот снять эту отметку формой не получалось.
    """

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.plan = MembershipPlan.objects.create(
            club=self.club, name="Самбо 12", visits_number=12,
            validity_days=30, price=3000, freeze_days_limit=30)
        self.member = Member.objects.create(club=self.club, full_name="Алманбет")
        self.ms = Membership.objects.create(
            member=self.member, plan=self.plan, price=3000,
            remaining_visits=9)
        self.ms.activate(self.today - timedelta(days=23))

        self.admin = get_user_model().objects.create_user("adm_cl", password="x" * 12)
        ClubStaff.objects.create(user=self.admin, club=self.club,
                                 role=ClubStaff.Role.ADMIN)
        self.client.force_login(self.admin)

    def act(self, **data):
        return self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]), data, follow=True)

    def test_closed_membership_is_not_expired(self):
        """Срок и посещения на месте — закрыт именно флагом."""
        self.act(action="close")
        self.ms.refresh_from_db()
        self.assertFalse(self.ms.is_active)
        self.assertGreater(self.ms.end_date, self.today)
        self.assertEqual(self.ms.remaining_visits, 9)
        self.assertFalse(self.ms.is_usable(self.today))
        self.assertIsNone(self.member.active_membership())

    def test_unchecking_the_box_closes_it(self):
        """Подпись обещает «снимите, чтобы закрыть» — так и должно быть.

        Снятую галочку браузер не отправляет, поэтому перед ней стоит
        скрытое поле «off». Шлём как настоящая форма.
        """
        self.act(action="edit", section="", trainer="", is_active="off")
        self.ms.refresh_from_db()
        self.assertFalse(self.ms.is_active)

    def test_checked_box_wins_over_the_hidden_field(self):
        """Браузер шлёт оба значения — побеждать должно «on»."""
        self.ms.is_active = False
        self.ms.save(update_fields=["is_active"])
        r = self.client.post(
            reverse("fitness_dash:membership_action",
                    args=[self.club.id, self.ms.id]),
            "action=edit&section=&trainer=&is_active=off&is_active=on",
            content_type="application/x-www-form-urlencoded", follow=True)
        self.assertEqual(r.status_code, 200)
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.is_active)

    def test_form_sends_the_hidden_field(self):
        """Без скрытого поля снятая галочка снова станет пустышкой."""
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertIn('<input type="hidden" name="is_active" value="off">', h)

    def test_checking_the_box_opens_it_back(self):
        self.ms.is_active = False
        self.ms.save(update_fields=["is_active"])
        self.act(action="edit", section="", trainer="", is_active="on")
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.is_active)
        self.assertTrue(self.ms.is_usable(self.today))

    def test_closing_asks_for_confirmation_in_the_markup(self):
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertIn("Закрыть абонемент", h)
        self.assertIn("data-confirm-close", h)

    def test_closed_card_offers_to_reopen(self):
        self.act(action="close")
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertIn("Открыть заново", h)

    def test_reopen_button_works(self):
        self.act(action="close")
        self.act(action="reopen")
        self.ms.refresh_from_db()
        self.assertTrue(self.ms.is_active)

    def test_badge_says_closed_not_missing(self):
        """«Нет абонемента» у человека с закрытым — это и сбило кассира."""
        self.act(action="close")
        h = self.client.get(reverse("fitness_dash:member_detail",
                                    args=[self.club.id, self.member.id])).content.decode()
        self.assertIn("абонемент закрыт", h)


# ── ФИЛЬТРЫ В СПИСКЕ КЛИЕНТОВ ───────────────────────────────────────────────

class MemberFiltersTests(TestCase):
    """Отбор по направлению, группе, тренеру и состоянию."""

    def setUp(self):
        self.club = make_club()
        self.today = timezone.localdate()
        self.mma = Section.objects.create(club=self.club, name="ММА")
        self.box = Section.objects.create(club=self.club, name="Бокс")
        self.tr_a = Trainer.objects.create(club=self.club, name="Тренер А")
        self.tr_b = Trainer.objects.create(club=self.club, name="Тренер Б")
        self.g_mma = TrainingGroup.objects.create(
            club=self.club, name="вечер", section=self.mma, trainer=self.tr_a)
        self.g_box = TrainingGroup.objects.create(
            club=self.club, name="утро", section=self.box, trainer=self.tr_b)
        self.plan_mma = MembershipPlan.objects.create(
            club=self.club, name="ММА", visits_number=0, validity_days=30,
            price=3000, section=self.mma, freeze_days_limit=30)
        self.plan_box = MembershipPlan.objects.create(
            club=self.club, name="Бокс", visits_number=0, validity_days=30,
            price=2000, section=self.box)

        user = get_user_model().objects.create_user("adm_f", password="x" * 12)
        ClubStaff.objects.create(user=user, club=self.club,
                                 role=ClubStaff.Role.ADMIN)
        self.client.force_login(user)

    def who(self, **params):
        r = self.client.get(reverse("fitness_dash:members", args=[self.club.id]),
                            params)
        return sorted(m.full_name for m in r.context["members"])

    def add(self, name, *, plan=None, section=None, group=None, trainer=None,
            visit_days=None, frozen=False, active=True, hidden=False):
        m = Member.objects.create(club=self.club, full_name=name,
                                  is_active=not hidden)
        if plan:
            ms = Membership.objects.create(
                member=m, plan=plan, section=section, trainer=trainer,
                price=plan.price, is_active=active)
            ms.activate(self.today)
            if frozen:
                services.freeze(ms, 7)
        if group:
            GroupMember.objects.create(group=group, member=m)
        if visit_days is not None:
            Visit.objects.create(club=self.club, member=m, success=True,
                                 visit_time=timezone.now() - timedelta(days=visit_days))
        return m

    # ── направление ──

    def test_by_section_takes_the_membership(self):
        self.add("Ммашник", plan=self.plan_mma, section=self.mma)
        self.add("Боксёр", plan=self.plan_box, section=self.box)
        self.assertEqual(self.who(section=self.mma.id), ["Ммашник"])

    def test_by_section_also_takes_the_group(self):
        """«Кто у нас на ММА» — и те, кто просто ходит в группу ММА."""
        self.add("Только в группе", group=self.g_mma)
        self.assertEqual(self.who(section=self.mma.id), ["Только в группе"])

    # ── группа и тренер ──

    def test_by_group(self):
        self.add("Вечерний", group=self.g_mma)
        self.add("Утренний", group=self.g_box)
        self.assertEqual(self.who(group=self.g_mma.id), ["Вечерний"])

    def test_by_trainer_from_group_and_from_membership(self):
        self.add("Из группы", group=self.g_mma)
        self.add("Персоналка", plan=self.plan_box, trainer=self.tr_a)
        self.add("Чужой", group=self.g_box)
        self.assertEqual(self.who(trainer=self.tr_a.id),
                         ["Из группы", "Персоналка"])

    # ── состояния ──

    def test_frozen(self):
        self.add("Заморожен", plan=self.plan_mma, section=self.mma, frozen=True)
        self.add("Обычный", plan=self.plan_mma, section=self.mma)
        self.assertEqual(self.who(filter="frozen"), ["Заморожен"])

    def test_stale_is_those_who_stopped_coming(self):
        self.add("Ходит", plan=self.plan_mma, visit_days=2)
        self.add("Пропал", plan=self.plan_mma, visit_days=45)
        self.add("Ни разу", plan=self.plan_mma)
        self.assertEqual(self.who(filter="stale"), ["Ни разу", "Пропал"])

    def test_stale_ignores_those_without_a_membership(self):
        self.add("Без абонемента")
        self.assertEqual(self.who(filter="stale"), [])

    def test_hidden(self):
        self.add("Скрытый", hidden=True)
        self.add("Обычный", plan=self.plan_mma)
        self.assertEqual(self.who(), ["Обычный"])
        self.assertEqual(self.who(filter="hidden"), ["Скрытый"])

    # ── вместе ──

    def test_filters_combine(self):
        self.add("Нужный", plan=self.plan_mma, section=self.mma, group=self.g_mma,
                 visit_days=90)
        self.add("Ходит на ММА", plan=self.plan_mma, section=self.mma,
                 group=self.g_mma, visit_days=1)
        self.add("Пропал, но боксёр", plan=self.plan_box, section=self.box,
                 visit_days=90)
        self.assertEqual(self.who(section=self.mma.id, filter="stale"), ["Нужный"])

    def test_search_survives_a_filter_chip(self):
        """Чип не должен стирать поиск — ради этого и писался qs_set."""
        self.add("Иванов", plan=self.plan_mma, visit_days=90)
        self.add("Петров", plan=self.plan_mma, visit_days=90)
        self.assertEqual(self.who(q="Иван", filter="stale"), ["Иванов"])

    def test_chip_links_keep_the_other_params(self):
        self.add("Иванов", plan=self.plan_mma, section=self.mma)
        r = self.client.get(reverse("fitness_dash:members", args=[self.club.id]),
                            {"q": "Иван", "section": self.mma.id})
        h = r.content.decode()
        self.assertIn("q=%D0%98%D0%B2%D0%B0%D0%BD", h)
        self.assertIn(f"section={self.mma.id}", h)

    def test_export_uses_the_same_filters(self):
        """В файл должно уйти то же, что на экране, а не вся база.

        Сам файл — xlsx, искать в нём имена глазами бессмысленно,
        поэтому проверяем тот самый отбор, которым он и строится.
        """
        from django.test import RequestFactory
        from fitness.dashboard_views import _members_queryset

        self.add("Ммашник", plan=self.plan_mma, section=self.mma)
        self.add("Боксёр", plan=self.plan_box, section=self.box)

        staff = ClubStaff.objects.get(club=self.club)
        req = RequestFactory().get("/", {"section": self.mma.id})
        req.user = staff.user
        got = sorted(m.full_name for m in
                     _members_queryset(req, self.club, staff))
        self.assertEqual(got, ["Ммашник"])

        r = self.client.get(reverse("fitness_dash:members_export",
                                    args=[self.club.id]), {"section": self.mma.id})
        self.assertEqual(r.status_code, 200)

    def test_filter_controls_are_on_the_page(self):
        h = self.client.get(reverse("fitness_dash:members",
                                    args=[self.club.id])).content.decode()
        for needle in ('name="section"', 'name="group"', 'name="trainer"',
                       "Заморожены", "Не ходят", "Скрытые"):
            self.assertIn(needle, h)
