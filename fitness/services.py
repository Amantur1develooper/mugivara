# -*- coding: utf-8 -*-
"""Что происходит в клубе: продажи, проход в зал, долги, расходы.

Вся логика в одном месте, потому что её зовут из разных углов: со
страницы кассы, из карточки клиента, из заявки. Если держать её во
вьюхах, они разойдутся — где-то забудут списать посещение, где-то не
отправят в Telegram.
"""
import logging
import re
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F, Sum
from django.utils import timezone

from integrations import tgbot

from . import tg
from .models import Expense, Installment, Member, Membership, Payment, Visit

log = logging.getLogger(__name__)


def _notify(club, text):
    """Сообщение в чат зала — в фоне, чтобы касса не ждала Telegram."""
    tgbot.in_background(tg.notify_gym, club, text)


# ── Продажа абонемента ──────────────────────────────────────────────────────

@transaction.atomic
def sell_membership(club, member, plan, *, price=None, discount=0, paid=None,
                    trainer=None, start_today=False, method="cash", actor=None,
                    discount_note="", section=None, start_date=None, used_visits=0):
    """Продаёт абонемент.

    По умолчанию абонемент не активируется: срок пойдёт с первого
    посещения. start_today=True — если клиент просит начать сразу.

    start_date — срок идёт с этого дня, в том числе прошедшего. Так
    оформляют задним числом: человек ходит неделю, а абонемент пробивают
    сегодня. Тогда и дни уже идут, и used_visits списывает те посещения,
    которые он успел отходить, — иначе кассир вычитала их вручную.
    """
    price = Decimal(str(price if price is not None else plan.price))
    discount = Decimal(str(discount or 0))
    to_pay = max(Decimal("0"), price - discount)
    paid = Decimal(str(paid if paid is not None else to_pay))
    debt = max(Decimal("0"), to_pay - paid)

    ms = Membership.objects.create(
        member=member, plan=plan, trainer=trainer,
        # Направление: что выбрали при продаже, иначе из тарифа — чаще
        # всего тариф и заведён под направление.
        section=section or plan.section,
        remaining_visits=plan.visits_number or 0,
        price=price, discount_amount=discount,
        discount_note=(discount_note or "")[:100],
        paid_amount=paid, debt_amount=debt,
        created_by=actor,
    )
    if start_date:
        ms.start_date = start_date
        ms.end_date = start_date + timedelta(days=plan.validity_days or 0)
        ms.save(update_fields=["start_date", "end_date", "updated_at"])
    elif start_today:
        ms.activate()

    # Посещения за уже отхоженные дни. Больше, чем есть в тарифе, списать
    # нельзя: остаток ушёл бы в минус и абонемент выглядел бы испорченным.
    used = max(0, int(used_visits or 0))
    if used and plan.visits_number:
        used = min(used, ms.remaining_visits)
        # Сначала закрываем записанные занятия в долг — те самые дни, что
        # человек отходил без абонемента. Иначе получилось бы вдвойне:
        # посещение списали, а долг так и висит в карточке.
        closed = 0
        for debt in (member.owed_visits.filter(is_settled=False)
                     .order_by("date", "id")[:used]):
            settle_visit_debt(debt, membership=ms,
                              note=f"списано при продаже «{plan.name}»", actor=actor)
            closed += 1
        ms.refresh_from_db(fields=["remaining_visits"])
        # Долгов записано меньше, чем отходил: остальное снимаем просто
        # числом — в зале не всегда отмечают каждый приход.
        rest = used - closed
        if rest > 0:
            rest = min(rest, ms.remaining_visits)
            ms.remaining_visits -= rest
            ms.save(update_fields=["remaining_visits", "updated_at"])
        used = closed + rest
    else:
        used = 0
        closed = 0

    if paid > 0:
        Payment.objects.create(
            club=club, member=member, membership=ms, amount=paid,
            method=method, kind=Payment.Kind.MEMBERSHIP,
            note=plan.name, created_by=actor,
        )

    def after():
        lines = ["💳 ПРОДАЖА АБОНЕМЕНТА",
                 f"👤 {member.full_name}",
                 f"🎫 {plan.name} — {tg._money(price)}"]
        if discount:
            lines.append(f"🏷 Скидка: {tg._money(discount)}")
        lines.append(f"💰 Оплачено: {tg._money(paid)}")
        if debt:
            lines.append(f"⚠️ Долг: {tg._money(debt)}")
        lines.append("📅 Начало: " +
                     (f"{ms.start_date:%d.%m.%Y}" if ms.activated
                      else "с первого посещения"))
        # Задним числом — отдельной строкой: в чате зала это видно сразу,
        # и вопросов «почему срок уже идёт» не возникает.
        if ms.activated and ms.start_date < timezone.localdate():
            lines.append(f"↩️ Оформлен задним числом, до {ms.end_date:%d.%m.%Y}")
        if used:
            tail = f", из них по записанным долгам {closed}" if closed else ""
            lines.append(f"➖ Списано за отхоженные дни: {used}{tail} "
                         f"(осталось {ms.remaining_visits})")
        if trainer:
            lines.append(f"🧑‍🏫 Тренер: {trainer.name}")
        _notify(club, "\n".join(lines))

    transaction.on_commit(after)
    return ms


@transaction.atomic
def plan_installments(membership, parts, first_due=None, *, actor=None):
    """Разбивает долг по абонементу на равные платежи с датами.

    parts — на сколько частей. Первая дата по умолчанию через месяц:
    абонемент обычно и берут на месяц, и платят к следующему сроку.
    Остаток от деления кладём в первый платёж, а не в последний: клубу
    выгоднее получить лишние рубли раньше, а человеку проще запомнить,
    что дальше суммы одинаковые.
    """
    parts = max(1, int(parts or 1))
    debt = Decimal(str(membership.debt_amount or 0))
    membership.installments.all().delete()
    if debt <= 0 or parts < 1:
        return []

    first = first_due or (timezone.localdate() + timedelta(days=30))
    base = (debt / parts).quantize(Decimal("1"))
    rows = []
    for i in range(parts):
        amount = base if i else debt - base * (parts - 1)
        rows.append(Installment(
            membership=membership,
            # Месяц считаем в 30 днях: календарные месяцы разной длины
            # дают «31 февраля», а клубу важнее ровный шаг.
            due_date=first + timedelta(days=30 * i),
            amount=amount, created_by=actor,
        ))
    return Installment.objects.bulk_create(rows)


# ── Проход в зал ────────────────────────────────────────────────────────────

@transaction.atomic
def check_in(club, member, *, trainer=None, actor=None, section=None):
    """Пропускает клиента. Возвращает (ok, сообщение, visit).

    Здесь же случается то, из-за чего всё и затевалось: если абонемент ещё
    не начат, первое посещение его активирует и срок пойдёт с сегодня.

    section — направление тренировки, если приход отмечают в группе:
    списываем с абонемента этого направления, а не с первого попавшегося.
    """
    today = timezone.localdate()
    # Заморозки с вышедшим сроком снимаем до того, как решать, пускать ли:
    # иначе человек стоит у стойки, а абонемент числится замороженным.
    thaw_expired(club, today)
    ms = member.active_membership(section=section)

    if ms is None:
        # Причину называем точно: «нет абонемента» и «срок вышел» — разные
        # разговоры на ресепшене.
        last = member.memberships.order_by("-id").first()
        if last is None:
            reason = "Нет абонемента"
        elif last.frozen_now(today):
            reason = (f"Абонемент заморожен до {last.freeze_until:%d.%m.%Y}"
                      if last.freeze_until else "Абонемент заморожен")
        elif last.plan.visits_number and last.remaining_visits <= 0:
            reason = "Посещения закончились"
        elif last.end_date and last.end_date < today:
            reason = f"Срок вышел {last.end_date:%d.%m.%Y}"
        else:
            reason = "Нет действующего абонемента"
        # Самый частый случай с направлениями: абонемент есть и он живой,
        # но на другое направление. Так и говорим, иначе кассир смотрит на
        # действующий абонемент и не понимает, почему не пускает.
        if section is not None and member.active_membership() is not None:
            reason = f"Абонемент другого направления, не «{section.name}»"
        visit = Visit.objects.create(club=club, member=member, success=False,
                                     reason=reason, created_by=actor)
        transaction.on_commit(lambda: _notify(club, tg.visit_text(visit)))
        return False, reason, visit

    activated_now = ms.activate(today) if not ms.activated else False
    if ms.plan.visits_number:
        ms.remaining_visits = max(0, ms.remaining_visits - 1)
        ms.save(update_fields=["remaining_visits", "updated_at"])

    visit = Visit.objects.create(club=club, member=member, membership=ms,
                                 trainer=trainer, success=True, created_by=actor)

    def after():
        text = tg.visit_text(visit)
        if activated_now:
            text += f"\n🟢 Абонемент активирован, действует до {ms.end_date:%d.%m.%Y}"
        _notify(club, text)

    transaction.on_commit(after)
    msg = "Проходите"
    if activated_now:
        msg = f"Абонемент активирован до {ms.end_date:%d.%m.%Y}"
    return True, msg, visit


# ── Долги и заморозка ───────────────────────────────────────────────────────

@transaction.atomic
def pay_debt(club, membership, amount, *, method="cash", actor=None):
    amount = Decimal(str(amount or 0))
    if amount <= 0:
        return None
    pay = min(amount, membership.debt_amount)
    membership.debt_amount -= pay
    membership.paid_amount += pay
    membership.save(update_fields=["debt_amount", "paid_amount", "updated_at"])

    # Если абонемент взяли в рассрочку, деньги закрывают её части по
    # очереди — с самой ранней. Так видно, какой платёж погашен, а какой
    # ещё просрочен; без этого график жил бы отдельно от кассы.
    left = pay
    for part in membership.installments.filter(paid__lt=F("amount")).order_by("due_date", "id"):
        if left <= 0:
            break
        take = min(left, part.amount - part.paid)
        part.paid += take
        part.save(update_fields=["paid", "updated_at"])
        left -= take

    payment = Payment.objects.create(
        club=club, member=membership.member, membership=membership,
        amount=pay, method=method, kind=Payment.Kind.DEBT,
        note=f"Долг по «{membership.plan.name}»", created_by=actor,
    )
    transaction.on_commit(lambda: _notify(club, tg.payment_text(payment)))
    return payment


def _plural_days(n):
    """«1 день», «3 дня», «7 дней» — сообщения читают люди за стойкой."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return f"{n} день"
    if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14):
        return f"{n} дня"
    return f"{n} дней"


@transaction.atomic
def freeze(membership, days, *, actor=None):
    """Замораживает абонемент. Возвращает (получилось, что сказать кассиру).

    Дни заморозки — часть проданного абонемента, а не добрая воля
    кассира: сколько их всего, решает тариф, а сколько осталось —
    freeze_used_days. Просят больше остатка — замораживаем на остаток и
    говорим об этом, а не отказываем молча.

    Срок абонемента сразу сдвигается на все дни заморозки. Если её снимут
    раньше, unfreeze() вернёт лишние дни обратно.
    """
    today = timezone.localdate()
    if not membership.is_active:
        return False, "Абонемент закрыт — замораживать нечего"
    if membership.frozen_now(today):
        return False, "Абонемент уже заморожен"
    if not membership.activated:
        return False, ("Абонемент ещё не начат: срок пойдёт с первого "
                       "посещения, и замораживать пока нечего")

    limit = membership.freeze_limit
    if limit <= 0:
        return False, (f"В тарифе «{membership.plan.name}» заморозка не "
                       f"предусмотрена. Разрешить её можно в настройках клуба, "
                       f"в видах абонементов")

    left = membership.freeze_left
    if left <= 0:
        return False, (f"Дни заморозки по этому абонементу кончились: "
                       f"израсходованы все {_plural_days(limit)}")

    asked = max(1, int(days or 0))
    days = min(asked, left)

    membership.is_frozen = True
    membership.freeze_start = today
    membership.freeze_days = days
    membership.freeze_until = today + timedelta(days=days)
    if membership.end_date:
        membership.end_date = membership.end_date + timedelta(days=days)
    membership.save(update_fields=["is_frozen", "freeze_start", "freeze_days",
                                   "freeze_until", "end_date", "updated_at"])

    msg = (f"Заморожен на {_plural_days(days)}, "
           f"выйдет {membership.freeze_until:%d.%m.%Y}")
    if membership.end_date:
        msg += f" · срок продлён до {membership.end_date:%d.%m.%Y}"
    if asked > days:
        msg += f" · просили {_plural_days(asked)}, но столько уже не осталось"
    rest = membership.freeze_left - days
    msg += (f" · после этого останется {_plural_days(rest)} заморозки"
            if rest else " · это были последние дни заморозки")
    return True, msg


@transaction.atomic
def unfreeze(membership, *, actor=None):
    """Снимает заморозку досрочно. Неиспользованные дни возвращаются клубу.

    Возвращает (получилось, что сказать кассиру).
    """
    if not membership.is_frozen:
        return False, "Абонемент не заморожен"

    today = timezone.localdate()
    booked = membership.freeze_days or 0
    used = 0
    if membership.freeze_start:
        used = max(0, (today - membership.freeze_start).days)
    used = min(used, booked)
    unused = booked - used

    if membership.end_date and unused:
        membership.end_date = membership.end_date - timedelta(days=unused)
    membership.freeze_used_days = (membership.freeze_used_days or 0) + used
    membership.is_frozen = False
    membership.freeze_days = 0
    membership.freeze_start = None
    membership.freeze_until = None
    membership.save(update_fields=["is_frozen", "freeze_days", "freeze_start",
                                   "freeze_until", "freeze_used_days",
                                   "end_date", "updated_at"])

    msg = f"Заморозка снята, израсходовано {_plural_days(used)}"
    if unused:
        msg += f" · {_plural_days(unused)} вернулись в запас"
    if membership.end_date:
        msg += f" · действует до {membership.end_date:%d.%m.%Y}"
    rest = membership.freeze_left
    msg += (f" · осталось заморозки {_plural_days(rest)}"
            if rest else " · заморозка по этому абонементу исчерпана")
    return True, msg


def thaw_expired(club=None, today=None):
    """Снимает заморозку у тех, у кого её срок уже вышел.

    Без этого недельная заморозка превращалась в бессрочную: флаг стоял,
    пока кассир не вспомнит про него и не нажмёт «снять». Читать это не
    мешало — frozen_now() смотрит на дату, — но счётчик израсходованных
    дней не двигался, и лимит тарифа можно было обойти.

    Один UPDATE на всех: вызывается на проходе и на главной кабинета,
    поэтому построчно ходить в базу нельзя. Срок абонемента не трогаем —
    дни заморозки прибавили к нему ещё при заморозке.
    """
    today = today or timezone.localdate()
    qs = Membership.objects.filter(is_frozen=True, freeze_until__lte=today)
    if club is not None:
        qs = qs.filter(member__club=club)
    return qs.update(
        freeze_used_days=F("freeze_used_days") + F("freeze_days"),
        is_frozen=False, freeze_days=0, freeze_start=None, freeze_until=None,
        updated_at=timezone.now(),
    )


@transaction.atomic
def edit_membership(ms, data, *, actor=None):
    """Правит уже проданный абонемент. Возвращает список изменений словами.

    Продают абонементы на ходу и ошибаются: не тот тариф, не то
    направление, не та дата окончания, посещение списалось зря. Раньше
    такое правили только через админку, то есть никак.

    Оплату тут не трогают. Выручка в отчётах считается по кассе
    (Payment), и ручная правка «оплачено» разошлась бы с ней: деньги
    принимают кнопкой «Принять долг», она и проводит платёж. Долг же
    пересчитывается сам — из цены, скидки и того, что уже оплачено.

    В data кладут только те поля, которые меняют; остальных ключей нет.
    """
    def money(x):
        return f"{Decimal(str(x or 0)):.0f}"

    changes = []
    fields = []

    # Тариф меняют, когда продали не то: человек записался на боевое
    # самбо, а пробили «Кикбоксинг». Название тарифа видно и в списке
    # клиентов, и на проходе, так что сменить одно лишь направление
    # мало — везде всё равно светится старое.
    #
    # Цену, посещения и даты при смене тарифа не пересчитываем: абонемент
    # могли уже оплатить и отходить, и молча переписать его цифры значило
    # бы разойтись с кассой. Они правятся тут же, в этой же форме.
    if "plan" in data and data["plan"] and data["plan"] != ms.plan:
        was, now = ms.plan.name, data["plan"].name
        ms.plan = data["plan"]
        fields.append("plan")
        changes.append(f"тариф: {was} → {now}")

    if "section" in data and data["section"] != ms.section:
        was = ms.section.name if ms.section else "без направления"
        now = data["section"].name if data["section"] else "без направления"
        ms.section = data["section"]
        fields.append("section")
        changes.append(f"направление: {was} → {now}")

    if "trainer" in data and data["trainer"] != ms.trainer:
        was = ms.trainer.name if ms.trainer else "без тренера"
        now = data["trainer"].name if data["trainer"] else "без тренера"
        ms.trainer = data["trainer"]
        fields.append("trainer")
        changes.append(f"тренер: {was} → {now}")

    # Безлимитному тарифу остаток посещений ни на что не влияет, и
    # показывать его там незачем — значит и править нечего.
    if "remaining_visits" in data and ms.plan.visits_number:
        want = max(0, int(data["remaining_visits"] or 0))
        if want != ms.remaining_visits:
            changes.append(f"осталось посещений: {ms.remaining_visits} → {want}")
            ms.remaining_visits = want
            fields.append("remaining_visits")

    if "start_date" in data and data["start_date"] != ms.start_date:
        was = f"{ms.start_date:%d.%m.%Y}" if ms.start_date else "с первого посещения"
        now = f"{data['start_date']:%d.%m.%Y}" if data["start_date"] else "с первого посещения"
        ms.start_date = data["start_date"]
        fields.append("start_date")
        changes.append(f"начало: {was} → {now}")

    if "end_date" in data and data["end_date"] != ms.end_date:
        was = f"{ms.end_date:%d.%m.%Y}" if ms.end_date else "без срока"
        now = f"{data['end_date']:%d.%m.%Y}" if data["end_date"] else "без срока"
        ms.end_date = data["end_date"]
        fields.append("end_date")
        changes.append(f"действует до: {was} → {now}")

    # Дату начала поставили, а до какого числа — не сказали: считаем по
    # сроку тарифа, иначе абонемент остался бы бессрочным по недосмотру.
    if ms.start_date and not ms.end_date and ms.plan.validity_days:
        ms.end_date = ms.start_date + timedelta(days=ms.plan.validity_days)
        if "end_date" not in fields:
            fields.append("end_date")
        changes.append(f"действует до: {ms.end_date:%d.%m.%Y} (по сроку тарифа)")

    for key, field, label in (("price", "price", "цена"),
                              ("discount", "discount_amount", "скидка")):
        if key in data:
            want = Decimal(str(data[key] or 0))
            if want != getattr(ms, field):
                changes.append(f"{label}: {money(getattr(ms, field))} → {money(want)} сом")
                setattr(ms, field, want)
                fields.append(field)

    if "discount_note" in data:
        want = (data["discount_note"] or "")[:100]
        if want != ms.discount_note:
            ms.discount_note = want
            fields.append("discount_note")
            changes.append(f"название скидки: {want or '—'}")

    if "is_active" in data and bool(data["is_active"]) != ms.is_active:
        ms.is_active = bool(data["is_active"])
        fields.append("is_active")
        changes.append("возвращён в работу" if ms.is_active else "закрыт")

    # Долг не вводят руками: он всегда равен недоплате по текущим условиям.
    debt = max(Decimal("0"), ms.price - ms.discount_amount - ms.paid_amount)
    if debt != ms.debt_amount:
        changes.append(f"долг: {money(ms.debt_amount)} → {money(debt)} сом")
        ms.debt_amount = debt
        fields.append("debt_amount")

    if not fields:
        return []

    fields.append("updated_at")
    ms.save(update_fields=fields)

    who = getattr(actor, "get_full_name", lambda: "")() or getattr(actor, "username", "")
    text = ("✏️ ПРАВКА АБОНЕМЕНТА\n"
            f"👤 {ms.member.full_name}\n"
            f"🎫 {ms.plan.name}\n"
            + "\n".join(f"• {c}" for c in changes)
            + (f"\n👟 {who}" if who else ""))
    transaction.on_commit(lambda: _notify(ms.member.club, text))
    return changes


# ── Удаление абонемента ─────────────────────────────────────────────────────

# Сколько слов требуем в объяснительной. Смысл не в количестве, а в
# паузе: удаление денежной записи не должно происходить одним нажатием
# «ОК» на привычном окне.
REASON_MIN_WORDS = 4


def reason_words(text):
    """Слова объяснительной — всё, где есть буква или цифра."""
    return [w for w in re.split(r"\s+", (text or "").strip())
            if re.search(r"[^\W_]", w, re.UNICODE)]


@transaction.atomic
def delete_membership(ms, reason, *, actor=None):
    """Удаляет абонемент, оставляя след и объяснительную.

    Возвращает (получилось, что сказать кассиру).

    Зачем вообще удалять, если абонемент теперь можно править: правка
    закрывает «продали не то», а удаление — «продали дважды» и «пробили
    не на того человека». Закрыть такой абонемент мало: он остаётся в
    карточке и в списке проданного, и каждый раз приходится объяснять,
    что это дубль.

    Что происходит с деньгами. Платежи и приходы в зал не удаляются —
    у них связь обнуляемая. Выручка клуба не меняется, посещения в
    отчётах остаются. Но и платёж, и приход теряют ссылку на абонемент,
    поэтому из разбивки по направлениям эти деньги уйдут в «без
    направления». Говорим об этом вслух в ответе, а числа кладём в след.
    Рассрочка по абонементу удаляется вместе с ним — она его часть.
    """
    from fitness.models import MembershipDeletion, Payment, Visit

    words = reason_words(reason)
    if len(words) < REASON_MIN_WORDS:
        return False, (f"Напишите, почему удаляете: нужно хотя бы "
                       f"{REASON_MIN_WORDS} слова, сейчас {len(words)}")

    member = ms.member
    club = member.club
    visits = Visit.objects.filter(membership=ms).count()
    paid_rows = (Payment.objects.filter(membership=ms)
                 .aggregate(s=Sum("amount"))["s"] or Decimal("0"))

    MembershipDeletion.objects.create(
        club=club, member=member,
        member_name=member.full_name,
        plan_name=ms.plan.name,
        section_name=ms.section.name if ms.section else "",
        start_date=ms.start_date, end_date=ms.end_date,
        sold_on=ms.created_at.date() if ms.created_at else None,
        price=ms.price, discount_amount=ms.discount_amount,
        paid_amount=ms.paid_amount, debt_amount=ms.debt_amount,
        visits_count=visits, payments_sum=paid_rows,
        reason=" ".join(words)[:2000], deleted_by=actor,
    )

    who = getattr(actor, "get_full_name", lambda: "")() or getattr(actor, "username", "")
    text = ("🗑 УДАЛЁН АБОНЕМЕНТ\n"
            f"👤 {member.full_name}\n"
            f"🎫 {ms.plan.name}"
            + (f" · {ms.section.name}" if ms.section else "")
            + f"\n💵 цена {ms.price:.0f}, оплачено {ms.paid_amount:.0f}"
            + (f", долг {ms.debt_amount:.0f}" if ms.debt_amount else "")
            + (f"\n🚪 приходов было {visits}" if visits else "")
            + f"\n📝 {' '.join(words)}"
            + (f"\n👟 {who}" if who else ""))
    transaction.on_commit(lambda: _notify(club, text))

    ms.delete()

    msg = "Абонемент удалён, причина записана"
    tail = []
    if paid_rows:
        tail.append(f"платежи на {paid_rows:.0f} сом остались в выручке клуба, "
                    f"но больше не относятся к направлению")
    if visits:
        tail.append(f"приходов в зал ({visits}) это не коснулось")
    if tail:
        msg += " · " + " · ".join(tail)
    return True, msg


# ── Расходы ─────────────────────────────────────────────────────────────────

@transaction.atomic
def add_expense(club, category, amount, *, note="", spent_on=None, actor=None):
    exp = Expense.objects.create(
        club=club, category=category, amount=Decimal(str(amount or 0)),
        note=note, spent_on=spent_on or timezone.localdate(), created_by=actor,
    )
    transaction.on_commit(lambda: _notify(club, tg.expense_text(exp)))
    return exp

# ── Занятия в долг ──────────────────────────────────────────────────────────

def owe_visit(club, member, *, group_class=None, day=None, actor=None, note=""):
    """Записывает занятие в долг: пришёл, а абонемент не пускает.

    Причину определяем сами: заморожен — одно дело, кончился — другое.
    Повторная отметка того же занятия долг не удваивает.
    """
    from .models import Membership, OwedVisit

    day = day or timezone.localdate()
    ms = member.active_membership()
    frozen = bool(Membership.objects.filter(member=member, is_active=True,
                                            is_frozen=True).exists())
    reason = (OwedVisit.Reason.FROZEN if (frozen and not ms)
              or (ms and ms.is_frozen) else OwedVisit.Reason.NO_PASS)

    debt, created = OwedVisit.objects.get_or_create(
        member=member, group_class=group_class, date=day,
        defaults={"club": club, "reason": reason, "note": note,
                  "training_group": group_class.group if group_class and
                                    group_class.group_id else None,
                  "created_by": actor if getattr(actor, "pk", None) else None})
    return debt, created


def settle_visit_debt(debt, *, membership=None, note="", actor=None):
    """Закрывает долг: списывает занятие с абонемента или прощает.

    Списываем ровно одно посещение — то самое, что человек уже отходил.
    Без абонемента долг можно закрыть «просто так», но причина
    обязательна: иначе через месяц никто не вспомнит, почему простили.
    """
    from django.db import transaction as db_tx

    with db_tx.atomic():
        if membership is not None:
            if membership.plan.visits_number and membership.remaining_visits > 0:
                membership.remaining_visits -= 1
                membership.save(update_fields=["remaining_visits", "updated_at"])
            debt.settled_from = membership
        debt.is_settled = True
        debt.settled_on = timezone.localdate()
        debt.settle_note = (note or "").strip()[:200]
        debt.settled_by = actor if getattr(actor, "pk", None) else None
        debt.save(update_fields=["is_settled", "settled_on", "settled_from",
                                 "settle_note", "settled_by", "updated_at"])
    return debt

def settle_many(debts, *, membership=None, note="", actor=None):
    """Закрывает несколько долгов разом.

    Если абонемент с посещениями, а долгов больше, чем на нём осталось,
    закрываем столько, сколько абонемент покрывает, и возвращаем остаток:
    молча списать в минус хуже, чем сказать «хватило на два из трёх».
    """
    closed = 0
    left_over = []
    for debt in debts:
        if membership is not None and membership.plan.visits_number:
            membership.refresh_from_db(fields=["remaining_visits"])
            if membership.remaining_visits <= 0:
                left_over.append(debt)
                continue
        settle_visit_debt(debt, membership=membership, note=note, actor=actor)
        closed += 1
    return closed, left_over

