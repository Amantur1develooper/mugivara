# -*- coding: utf-8 -*-
"""Фитнес-клуб: клиенты, абонементы, тренеры, заявки, касса, расходы.

Устройство повторяет рабочую программу клуба (клиент → абонемент →
посещения → платежи), но добавляет то, чего в ней не было: тренеров с
расписанием, заявки с воронкой, расходы и две группы в Telegram.

Отдельно стоит отметить начало абонемента: клиент покупает его сегодня, а
ходить начинает когда захочет, поэтому по умолчанию абонемент лежит
неактивированным и отсчёт срока начинается с первого посещения.
"""
from datetime import timedelta

from django.conf import settings
from django.db import models
from decimal import Decimal

from django.utils import timezone

from core.models import TimeStampedModel


def _compress(field):
    """Сжимает загруженную картинку.

    Берём готовую функцию барбершопа: там уже учтён поворот с айфона по
    EXIF, из-за которого фото вставало боком.
    """
    try:
        from barbershop.models import _compress as shrink
        return shrink(field)
    except Exception:
        return False


# ── Клуб и доступы ──────────────────────────────────────────────────────────

class FitnessClub(TimeStampedModel):
    place_category = models.ForeignKey(
        "core.PlaceCategory", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="fitness_clubs",
        verbose_name="Категория платформы",
    )
    name        = models.CharField("Название", max_length=200)
    name_en     = models.CharField("Название (EN)", max_length=200, blank=True, default="")
    slug        = models.SlugField(max_length=220, unique=True)
    tagline     = models.CharField("Слоган", max_length=300, blank=True, default="")
    tagline_en  = models.CharField("Слоган (EN)", max_length=300, blank=True, default="")
    description = models.TextField("Описание", blank=True, default="")
    description_en = models.TextField("Описание (EN)", blank=True, default="")
    logo        = models.ImageField("Логотип", upload_to="fitness/logos/", blank=True, null=True)
    cover       = models.ImageField("Обложка", upload_to="fitness/covers/", blank=True, null=True)
    address     = models.CharField("Адрес", max_length=300, blank=True, default="")
    phone       = models.CharField("Телефон", max_length=50, blank=True, default="")
    whatsapp    = models.CharField("WhatsApp (с кодом страны)", max_length=30, blank=True, default="",
                                   help_text="996700123456 — без + и пробелов")
    working_hours = models.CharField("Часы работы", max_length=200, blank=True, default="")
    instagram   = models.CharField("Instagram", max_length=120, blank=True, default="")
    map_url     = models.URLField("Ссылка на карту", blank=True, default="")

    # Две группы: в одну летят заявки с сайта, в другую — всё по залу
    # (приход клиента, продажи, расходы). Вперемешку это читать невозможно.
    tg_leads_chat_id   = models.CharField("TG заявки — Chat ID", max_length=50, blank=True, default="")
    tg_leads_thread_id = models.PositiveIntegerField("TG заявки — Topic ID", null=True, blank=True)
    tg_gym_chat_id     = models.CharField("TG зал — Chat ID", max_length=50, blank=True, default="")
    tg_gym_thread_id   = models.PositiveIntegerField("TG зал — Topic ID", null=True, blank=True)

    is_active  = models.BooleanField("Активен", default=True)
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)

    # Когда последний раз отправляли утреннюю сводку: нужно, чтобы запуск
    # по расписанию дважды в день не присылал одно и то же.
    digest_sent_on = models.DateField("Сводка отправлена", null=True, blank=True)

    class Meta:
        verbose_name = "Фитнес-клуб"
        verbose_name_plural = "Фитнес-клубы"
        ordering = ["sort_order", "name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        _compress(self.logo)
        _compress(self.cover)
        super().save(*args, **kwargs)


class ClubStaff(TimeStampedModel):
    """Доступ к клубу и уровень прав.

    Три уровня: администратор видит всё, кассир — продажи и приход, тренер
    — только своих клиентов и своё расписание.
    """
    class Role(models.TextChoices):
        ADMIN   = "admin", "Администратор"
        CASHIER = "cashier", "Кассир"
        TRAINER = "trainer", "Тренер"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                             related_name="fitness_staff")
    club = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="staff")
    role = models.CharField("Уровень доступа", max_length=12,
                            choices=Role.choices, default=Role.CASHIER)
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name = "Сотрудник клуба"
        verbose_name_plural = "Сотрудники клуба"
        unique_together = ("user", "club")

    def __str__(self):
        return f"{self.user} → {self.club} ({self.get_role_display()})"


# ── Секции и тренеры ────────────────────────────────────────────────────────

class Section(TimeStampedModel):
    """Направление клуба: тренажёрный зал, бокс, йога."""
    club        = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="sections")
    name        = models.CharField("Название", max_length=150)
    name_en     = models.CharField("Название (EN)", max_length=150, blank=True, default="")
    description = models.TextField("Описание", blank=True, default="")
    description_en = models.TextField("Описание (EN)", blank=True, default="")
    photo       = models.ImageField("Фото", upload_to="fitness/sections/", blank=True, null=True)
    # Значок нужен, пока нет фотографии: карточка направления без картинки
    # выглядит пустой, а фото единоборств появляются не сразу.
    icon        = models.CharField("Значок", max_length=8, blank=True, default="",
                                   help_text="Один символ: 🥊, 🤼, 🏋️")
    price_from  = models.DecimalField("Цена от (сом)", max_digits=10, decimal_places=0, default=0)
    is_active   = models.BooleanField("Активна", default=True)
    sort_order  = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Секция"
        verbose_name_plural = "Секции"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.club.name} — {self.name}"

    def save(self, *args, **kwargs):
        _compress(self.photo)
        super().save(*args, **kwargs)


# Типовые направления единоборств и зала: их заводят почти все клубы, и
# набирать руками восемь названий с нуля незачем. Значок подставляется
# сразу, чтобы карточка на сайте не выглядела пустой без фото.
SECTION_PRESETS = [
    ("Боевое самбо", "🥋"),
    ("Бокс", "🥊"),
    ("Кикбоксинг", "🦵"),
    ("Вольная борьба", "🤼"),
    ("Грэпплинг", "🫳"),
    ("ММА", "🥇"),
    ("Кроссфит", "🏋️"),
    ("Фитнес", "💪"),
]


class Trainer(TimeStampedModel):
    club     = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="trainers")
    # Связь с пользователем нужна, чтобы тренер мог войти и видеть своё
    user     = models.OneToOneField(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="fitness_trainer")
    name     = models.CharField("Имя", max_length=150)
    photo    = models.ImageField("Фото", upload_to="fitness/trainers/", blank=True, null=True)
    bio      = models.TextField("О тренере", blank=True, default="")
    bio_en   = models.TextField("О тренере (EN)", blank=True, default="")
    sections = models.ManyToManyField(Section, blank=True, related_name="trainers",
                                      verbose_name="Секции")
    experience_years = models.PositiveSmallIntegerField("Опыт, лет", default=0)
    price_per_session = models.DecimalField("Цена тренировки (сом)", max_digits=10,
                                            decimal_places=0, default=0)
    phone      = models.CharField("Телефон", max_length=50, blank=True, default="")
    is_active  = models.BooleanField("Активен", default=True)
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Тренер"
        verbose_name_plural = "Тренеры"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} ({self.club.name})"

    def save(self, *args, **kwargs):
        _compress(self.photo)
        super().save(*args, **kwargs)


class TrainerSchedule(TimeStampedModel):
    """Когда тренер работает — по дням недели."""
    trainer   = models.ForeignKey(Trainer, on_delete=models.CASCADE, related_name="schedule")
    weekday   = models.PositiveSmallIntegerField("День недели", choices=[
        (0, "Понедельник"), (1, "Вторник"), (2, "Среда"), (3, "Четверг"),
        (4, "Пятница"), (5, "Суббота"), (6, "Воскресенье"),
    ])
    time_from = models.TimeField("С")
    time_to   = models.TimeField("До")
    is_active = models.BooleanField("Работает", default=True)

    class Meta:
        verbose_name = "Рабочий день тренера"
        verbose_name_plural = "Расписание тренеров"
        ordering = ["weekday", "time_from"]
        unique_together = ("trainer", "weekday", "time_from")

    def __str__(self):
        return f"{self.trainer.name}: {self.get_weekday_display()} {self.time_from:%H:%M}–{self.time_to:%H:%M}"


# ── Абонементы и клиенты ────────────────────────────────────────────────────

class MembershipPlan(TimeStampedModel):
    """Вид абонемента: сколько посещений и на сколько дней."""
    club          = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="plans")
    section       = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL,
                                      related_name="plans", verbose_name="Секция")
    name          = models.CharField("Название", max_length=150)
    visits_number = models.PositiveIntegerField("Количество посещений", default=12,
                                                help_text="0 — без ограничения по числу посещений")
    validity_days = models.PositiveIntegerField("Срок действия, дней", default=30)
    # Заморозка — свойство самого абонемента, а не услуга «по
    # договорённости». Клуб продаёт «месяц с правом заморозки на 14 дней»,
    # и это число должно лежать у тарифа: иначе каждый кассир решает его
    # сам, а клиент потом спорит на ресепшене.
    freeze_days_limit = models.PositiveIntegerField(
        "Дней заморозки", default=0,
        help_text="Сколько всего дней клиент может заморозить этот абонемент. "
                  "0 — заморозка не предусмотрена")
    price         = models.DecimalField("Цена (сом)", max_digits=10, decimal_places=0, default=0)
    description   = models.TextField("Описание", blank=True, default="")
    is_active     = models.BooleanField("Активен", default=True)
    sort_order    = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Вид абонемента"
        verbose_name_plural = "Виды абонементов"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} — {self.price} сом"


class Member(TimeStampedModel):
    class Gender(models.TextChoices):
        MALE = "m", "Мужской"
        FEMALE = "f", "Женский"

    club       = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="members")
    full_name  = models.CharField("ФИО", max_length=200)
    phone      = models.CharField("Телефон", max_length=30, blank=True, default="")
    birth_date = models.DateField("Дата рождения", null=True, blank=True)
    gender     = models.CharField("Пол", max_length=1, choices=Gender.choices, blank=True, default="")
    photo      = models.ImageField("Фото", upload_to="fitness/members/", blank=True, null=True)
    card_id    = models.CharField("Номер карты", max_length=50, blank=True, default="",
                                  help_text="Карта доступа, если выдаётся")
    notes      = models.TextField("Примечания", blank=True, default="")
    is_active  = models.BooleanField("Активен", default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Клиент клуба"
        verbose_name_plural = "Клиенты клуба"
        ordering = ["full_name"]
        indexes = [models.Index(fields=["club", "phone"]),
                   models.Index(fields=["club", "card_id"])]

    def __str__(self):
        return self.full_name

    def save(self, *args, **kwargs):
        _compress(self.photo)
        super().save(*args, **kwargs)

    def active_membership(self, section=None):
        """Абонемент, по которому сейчас можно пройти.

        У человека их может быть несколько: бокс, самбо и отдельно зал.
        Когда отмечают приход на тренировку группы, section — направление
        этой группы, и списывать надо именно с «боксового» абонемента, а
        не с того, что просто первым подвернулся.

        Правило мягкое: если есть абонемент этого направления — берём его;
        если направлений в абонементах вообще не проставляли, берём любой
        подходящий, чтобы клубам, которые их не заполняли, ничего не
        сломать. И только когда у человека есть абонементы, но все они
        чужих направлений, не берём ничего — занятие уйдёт в долг.
        """
        today = timezone.localdate()
        usable = [m for m in self.memberships.filter(is_active=True)
                  .order_by("end_date", "id") if m.is_usable(today)]
        if not usable:
            return None
        if section is None:
            return usable[0]

        same = [m for m in usable if m.section_id == section.id]
        if same:
            return same[0]
        # Абонемент без направления подходит к любой группе: так было до
        # появления направлений, и клубы на это полагаются.
        free = [m for m in usable if m.section_id is None]
        return free[0] if free else None

    @property
    def debt_total(self):
        return sum((m.debt_amount for m in self.memberships.all()), 0)


class DiscountPreset(TimeStampedModel):
    """Готовая скидка клуба: «за рекомендацию», «скидка блогерам», «худ.
    гимнастика».

    Проценты кассир и так может вписать руками, но скидки в клубе
    называются словами и повторяются изо дня в день. Когда они кнопками,
    их не путают и в отчёте видно, за что скидка дана.
    """
    club    = models.ForeignKey(FitnessClub, on_delete=models.CASCADE,
                                related_name="discounts")
    name    = models.CharField("Название", max_length=100)
    percent = models.PositiveSmallIntegerField("Процент", default=0,
                                               help_text="0 — если скидка суммой")
    amount  = models.DecimalField("Сумма (сом)", max_digits=10, decimal_places=0,
                                  default=0, help_text="0 — если скидка процентом")
    is_active  = models.BooleanField("Показывать", default=True)
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Скидка"
        verbose_name_plural = "Скидки"
        ordering = ["sort_order", "id"]

    def __str__(self):
        return f"{self.name} — {self.label}"

    @property
    def label(self):
        if self.percent:
            return f"{self.percent}%"
        return f"{self.amount:.0f} сом"


class Membership(TimeStampedModel):
    """Купленный абонемент.

    start_date пустая, пока клиент не пришёл: срок считается с первого
    посещения. Так клиент не теряет дни, пока собирается начать, а клуб не
    спорит с ним об этом.
    """
    member     = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="memberships")
    plan       = models.ForeignKey(MembershipPlan, on_delete=models.PROTECT, related_name="memberships")
    # Направление берём из тарифа при продаже, но оставляем поле у самого
    # абонемента: один и тот же тариф «8 занятий» продают и на бокс, и на
    # самбо, а списывать надо с того, по которому человек ходит.
    section    = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="memberships", verbose_name="Направление")
    trainer    = models.ForeignKey(Trainer, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="memberships", verbose_name="Персональный тренер")
    purchase_date = models.DateField("Дата покупки", default=timezone.localdate)
    start_date = models.DateField("Дата начала", null=True, blank=True,
                                  help_text="Пусто — активируется с первого посещения")
    end_date   = models.DateField("Дата окончания", null=True, blank=True)
    remaining_visits = models.PositiveIntegerField("Осталось посещений", default=0)
    is_active  = models.BooleanField("Активен", default=True)

    price          = models.DecimalField("Цена", max_digits=10, decimal_places=0, default=0)
    discount_amount = models.DecimalField("Скидка", max_digits=10, decimal_places=0, default=0)
    paid_amount    = models.DecimalField("Оплачено", max_digits=10, decimal_places=0, default=0)
    debt_amount    = models.DecimalField("Долг", max_digits=10, decimal_places=0, default=0)

    # Какой именно скидкой воспользовались: «за рекомендацию» или
    # «блогерам» — в отчёте это важнее, чем голые проценты.
    discount_note = models.CharField("Название скидки", max_length=100,
                                     blank=True, default="")

    # Заморозка. is_frozen — флаг в базе, но судить по нему одному нельзя:
    # он остаётся поднятым и после того, как срок заморозки вышел. Правду
    # говорит frozen_now(), а флаг опускает services.thaw_expired().
    is_frozen   = models.BooleanField("Заморожен", default=False)
    freeze_start = models.DateField("Заморозка с", null=True, blank=True)
    freeze_days  = models.PositiveIntegerField("Дней заморозки", default=0)
    freeze_until = models.DateField("Выходит из заморозки", null=True, blank=True,
                                    help_text="Первый день, когда абонемент снова работает")
    freeze_used_days = models.PositiveIntegerField("Дней заморозки израсходовано",
                                                   default=0)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Абонемент"
        verbose_name_plural = "Абонементы"
        ordering = ["-id"]

    def __str__(self):
        return f"{self.member.full_name} — {self.plan.name}"

    @property
    def activated(self):
        return self.start_date is not None

    def is_usable(self, today=None):
        """Можно ли пройти по этому абонементу сегодня."""
        today = today or timezone.localdate()
        if not self.is_active or self.frozen_now(today):
            return False
        if self.plan.visits_number and self.remaining_visits <= 0:
            return False
        if not self.activated:
            return True          # ещё не начат — первое посещение его откроет
        return self.end_date is None or self.end_date >= today

    def activate(self, day=None):
        """Открывает абонемент: с этого дня идёт срок."""
        day = day or timezone.localdate()
        if self.activated:
            return False
        self.start_date = day
        self.end_date = day + timedelta(days=self.plan.validity_days or 0)
        self.save(update_fields=["start_date", "end_date", "updated_at"])
        return True

    def state(self, today=None):
        """Одно слово о состоянии: на нём держатся цвета в списках.

        active — пускаем, frozen — заморожен, none — пройти нельзя
        (кончился срок, кончились посещения, снят).
        """
        today = today or timezone.localdate()
        if self.frozen_now(today):
            return "frozen"
        if self.is_usable(today):
            return "active"
        return "none"

    @property
    def days_left(self):
        if not self.end_date:
            return None
        return (self.end_date - timezone.localdate()).days

    # ── Заморозка ────────────────────────────────────────────────────────
    def frozen_now(self, today=None):
        """Заморожен ли абонемент сегодня.

        Смотрим на дату выхода, а не только на флаг: заморозка на неделю
        и должна кончиться через неделю сама. Раньше флаг оставался
        поднятым, пока кассир не нажмёт «снять», и недельная заморозка на
        деле получалась бессрочной.
        """
        if not self.is_frozen:
            return False
        today = today or timezone.localdate()
        if self.freeze_until and self.freeze_until <= today:
            return False
        return True

    @property
    def freeze_limit(self):
        """Сколько дней заморозки продано вместе с абонементом."""
        return self.plan.freeze_days_limit or 0

    @property
    def freeze_left(self):
        """Сколько дней заморозки ещё можно взять."""
        return max(0, self.freeze_limit - (self.freeze_used_days or 0))

    @property
    def freeze_resumes_in(self):
        """Через сколько дней выйдет из заморозки (None — не заморожен)."""
        if not self.frozen_now() or not self.freeze_until:
            return None
        return max(0, (self.freeze_until - timezone.localdate()).days)

    @property
    def can_freeze(self):
        """Можно ли предлагать кнопку «Заморозить».

        Причину отказа называет services.freeze(); здесь — только о том,
        показывать ли кнопку, чтобы кассир не жал в пустоту.
        """
        return bool(self.is_active and self.activated
                    and not self.frozen_now() and self.freeze_left > 0)


class Installment(TimeStampedModel):
    """Часть оплаты абонемента: сколько и к какому числу.

    Абонемент часто берут в рассрочку: половину сейчас, остальное через
    месяц. Раньше в карточке висел общий долг без сроков, и кассир не
    могла сказать, просрочен он или человек платит как договаривались.
    Теперь долг разложен по датам: видно, что ближайший платёж в пятницу,
    а прошлый просрочен на неделю.

    Деньги принимает всё та же кнопка «Принять долг»: платёж закрывает
    части по очереди, с самой ранней. Отдельной кассы для рассрочки нет —
    иначе выручка считалась бы в двух местах.
    """
    membership = models.ForeignKey(Membership, on_delete=models.CASCADE,
                                   related_name="installments")
    due_date = models.DateField("Срок оплаты")
    amount   = models.DecimalField("Сумма", max_digits=10, decimal_places=0, default=0)
    paid     = models.DecimalField("Оплачено", max_digits=10, decimal_places=0, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Платёж по рассрочке"
        verbose_name_plural = "Платежи по рассрочке"
        ordering = ["due_date", "id"]
        indexes = [models.Index(fields=["membership", "due_date"])]

    def __str__(self):
        return f"{self.membership_id}: {self.amount} до {self.due_date:%d.%m.%Y}"

    @property
    def left(self):
        return max(Decimal("0"), self.amount - self.paid)

    @property
    def is_paid(self):
        return self.left <= 0

    @property
    def is_overdue(self):
        return not self.is_paid and self.due_date < timezone.localdate()

    @property
    def days_late(self):
        return (timezone.localdate() - self.due_date).days if self.is_overdue else 0


class Visit(TimeStampedModel):
    """Приход клиента в зал — и удачный, и отказ."""
    club       = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="visits")
    member     = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="visits")
    membership = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="visits")
    trainer    = models.ForeignKey(Trainer, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="visits", verbose_name="С тренером")
    visit_time = models.DateTimeField("Время", default=timezone.now)
    success    = models.BooleanField("Пропущен", default=True)
    reason     = models.CharField("Причина отказа", max_length=200, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Посещение"
        verbose_name_plural = "Посещения"
        ordering = ["-visit_time"]
        indexes = [models.Index(fields=["club", "visit_time"])]

    def __str__(self):
        who = self.member.full_name if self.member else "неизвестный"
        return f"{who} — {self.visit_time:%d.%m %H:%M}"


class Payment(TimeStampedModel):
    class Method(models.TextChoices):
        CASH = "cash", "Наличные"
        CARD = "card", "Карта"
        ONLINE = "online", "Перевод"

    class Kind(models.TextChoices):
        MEMBERSHIP = "membership", "Абонемент"
        SESSION = "session", "Тренировка"
        CARD_SALE = "card", "Карта доступа"
        DEBT = "debt", "Погашение долга"
        OTHER = "other", "Прочее"

    club       = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="payments")
    member     = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="payments")
    membership = models.ForeignKey(Membership, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="payments")
    amount     = models.DecimalField("Сумма", max_digits=10, decimal_places=0)
    method     = models.CharField("Способ", max_length=10, choices=Method.choices, default=Method.CASH)
    kind       = models.CharField("За что", max_length=12, choices=Kind.choices, default=Kind.MEMBERSHIP)
    note       = models.CharField("Примечание", max_length=300, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Платёж"
        verbose_name_plural = "Платежи"
        ordering = ["-id"]
        indexes = [models.Index(fields=["club", "created_at"])]

    def __str__(self):
        return f"{self.amount} сом — {self.get_kind_display()}"


class Expense(TimeStampedModel):
    """Расходы клуба: коммуналка, ремонт, зарплата, инвентарь."""
    class Category(models.TextChoices):
        UTILITIES = "utilities", "Коммунальные"
        REPAIR    = "repair", "Ремонт"
        SALARY    = "salary", "Зарплата"
        EQUIPMENT = "equipment", "Инвентарь"
        RENT      = "rent", "Аренда"
        MARKETING = "marketing", "Реклама"
        OTHER     = "other", "Прочее"

    club       = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="expenses")
    category   = models.CharField("Категория", max_length=12, choices=Category.choices,
                                  default=Category.OTHER)
    amount     = models.DecimalField("Сумма", max_digits=12, decimal_places=0)
    spent_on   = models.DateField("Дата", default=timezone.localdate)
    note       = models.CharField("На что", max_length=300, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Расход"
        verbose_name_plural = "Расходы"
        ordering = ["-spent_on", "-id"]
        indexes = [models.Index(fields=["club", "spent_on"])]

    def __str__(self):
        return f"{self.get_category_display()} — {self.amount} сом"


# ── Заявки (CRM) и запись к тренеру ─────────────────────────────────────────

class Lead(TimeStampedModel):
    """Заявка с сайта или звонка — и её путь до продажи."""
    class Status(models.TextChoices):
        NEW      = "new", "Новая"
        WORKING  = "working", "В работе"
        BOOKED   = "booked", "Записан"
        CAME     = "came", "Пришёл"
        SOLD     = "sold", "Купил"
        LOST     = "lost", "Отказ"

    class Source(models.TextChoices):
        SITE   = "site", "Сайт"
        PHONE  = "phone", "Звонок"
        INSTA  = "insta", "Instagram"
        WALKIN = "walkin", "Пришёл сам"
        OTHER  = "other", "Другое"

    club    = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="leads")
    name    = models.CharField("Имя", max_length=150, blank=True, default="")
    phone   = models.CharField("Телефон", max_length=30)
    source  = models.CharField("Источник", max_length=10, choices=Source.choices, default=Source.SITE)
    section = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="leads", verbose_name="Интересует секция")
    trainer = models.ForeignKey(Trainer, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="leads", verbose_name="К тренеру")
    status  = models.CharField("Статус", max_length=10, choices=Status.choices, default=Status.NEW)
    comment = models.TextField("Комментарий", blank=True, default="")
    # Когда перезвонить: без этого заявки теряются молча
    next_contact_at = models.DateTimeField("Связаться", null=True, blank=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="fitness_leads",
                                    verbose_name="Ответственный")
    member  = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="leads", verbose_name="Стал клиентом")
    tg_messages = models.JSONField("Сообщения в Telegram", default=dict, blank=True)

    class Meta:
        verbose_name = "Заявка"
        verbose_name_plural = "Заявки"
        ordering = ["-id"]
        indexes = [models.Index(fields=["club", "status"])]

    def __str__(self):
        return f"{self.name or 'Без имени'} · {self.phone} ({self.get_status_display()})"


class LeadNote(TimeStampedModel):
    """Что сделали по заявке — история звонков и договорённостей."""
    lead    = models.ForeignKey(Lead, on_delete=models.CASCADE, related_name="notes")
    text    = models.TextField("Что сделали")
    author  = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Запись по заявке"
        verbose_name_plural = "Записи по заявкам"
        ordering = ["-id"]

    def __str__(self):
        return f"{self.lead_id}: {self.text[:40]}"


class TrainerBooking(TimeStampedModel):
    """Запись к тренеру — из неё складывается шахматка."""
    class Status(models.TextChoices):
        NEW       = "new", "Новая"
        CONFIRMED = "confirmed", "Подтверждена"
        CAME      = "came", "Пришёл"
        NO_SHOW   = "no_show", "Не пришёл"
        CANCELLED = "cancelled", "Отменена"

    club    = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="bookings")
    trainer = models.ForeignKey(Trainer, on_delete=models.CASCADE, related_name="bookings")
    member  = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="bookings")
    lead    = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="bookings")
    client_name = models.CharField("Имя", max_length=150, blank=True, default="")
    phone   = models.CharField("Телефон", max_length=30, blank=True, default="")
    date    = models.DateField("Дата")
    time_from = models.TimeField("Время")
    duration_min = models.PositiveSmallIntegerField("Длительность, мин", default=60)
    status  = models.CharField("Статус", max_length=10, choices=Status.choices, default=Status.NEW)
    comment = models.CharField("Комментарий", max_length=300, blank=True, default="")
    price   = models.DecimalField("Стоимость", max_digits=10, decimal_places=0, default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")
    tg_messages = models.JSONField("Сообщения в Telegram", default=dict, blank=True)

    class Meta:
        verbose_name = "Запись к тренеру"
        verbose_name_plural = "Записи к тренерам"
        ordering = ["date", "time_from"]
        indexes = [models.Index(fields=["club", "date"]),
                   models.Index(fields=["trainer", "date"])]

    def __str__(self):
        return f"{self.trainer.name} · {self.date:%d.%m} {self.time_from:%H:%M} · {self.who}"

    @property
    def who(self):
        if self.member_id:
            return self.member.full_name
        return self.client_name or self.phone or "Гость"

    @property
    def time_to(self):
        from datetime import datetime, timedelta as _td
        base = datetime.combine(self.date, self.time_from)
        return (base + _td(minutes=self.duration_min or 60)).time()

# ── Групповые занятия ───────────────────────────────────────────────────────

class TrainingGroup(TimeStampedModel):
    """Группа — живой состав людей, который ходит тренироваться вместе.

    Секция это дисциплина («Бокс»), а группа это конкретные люди у
    конкретного тренера: «Бокс · дети 10–12 · вечер». Раньше в расписании
    стояло занятие, но кто именно на него ходит, нигде не было написано —
    состав держали в голове или в тетради. Теперь у группы есть список
    людей, своё расписание и свой тренер, и в шахматке видно, кто когда
    тренируется и с кем.
    """
    club    = models.ForeignKey(FitnessClub, on_delete=models.CASCADE,
                                related_name="training_groups")
    section = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="training_groups", verbose_name="Секция")
    trainer = models.ForeignKey(Trainer, null=True, blank=True, on_delete=models.SET_NULL,
                                related_name="training_groups", verbose_name="Тренер")
    name     = models.CharField("Название", max_length=150,
                                help_text="«Дети 10–12», «Взрослые вечер», «Начинающие»")
    note     = models.CharField("Пометка", max_length=200, blank=True, default="",
                                help_text="Возраст, уровень, зал — что важно помнить")
    capacity = models.PositiveSmallIntegerField("Мест в группе", default=14)
    # Свой чат группы: у детских групп это чат родителей, и напоминание
    # о тренировке им нужнее, чем общему чату зала. Не заполнен — шлём в
    # чат зала, чтобы напоминание не пропало.
    tg_chat_id = models.CharField("Чат группы в Telegram", max_length=50,
                                  blank=True, default="")
    tg_thread_id = models.PositiveIntegerField("Тема в чате", null=True, blank=True)
    is_active = models.BooleanField("Набор идёт", default=True)
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Группа"
        verbose_name_plural = "Группы"
        ordering = ["sort_order", "id"]

    def __str__(self):
        head = self.section.name + " · " if self.section_id else ""
        return f"{head}{self.name}"

    @property
    def title(self):
        """Как группу называют вслух: «Бокс · дети 10–12»."""
        return str(self)

    def roster(self):
        """Кто сейчас в группе."""
        return (self.links.filter(is_active=True)
                .select_related("member")
                .order_by("member__full_name"))

    @property
    def size(self):
        return self.links.filter(is_active=True).count()

    @property
    def free(self):
        return max(0, self.capacity - self.size)

    def schedule(self):
        return self.slots.filter(is_active=True).order_by("weekday", "time_from")


class GroupMember(TimeStampedModel):
    """Человек в группе. Ушёл — связь выключаем, а не удаляем: по истории
    видно, кто в группе занимался раньше."""
    group  = models.ForeignKey(TrainingGroup, on_delete=models.CASCADE, related_name="links")
    member = models.ForeignKey(Member, on_delete=models.CASCADE, related_name="group_links")
    joined_on = models.DateField("В группе с", default=timezone.localdate)
    left_on   = models.DateField("Вышел", null=True, blank=True)
    is_active = models.BooleanField("В группе", default=True)

    class Meta:
        verbose_name = "Состав группы"
        verbose_name_plural = "Состав групп"
        unique_together = [("group", "member")]
        ordering = ["member__full_name"]

    def __str__(self):
        return f"{self.member.full_name} — {self.group}"


class GroupClass(TimeStampedModel):
    """Групповое занятие в расписании: йога в 19:00 на 12 мест.

    Расписание задаётся по дням недели — так его ведут в клубах, — а
    записи и отметки о приходе привязаны к конкретной дате.
    """
    club     = models.ForeignKey(FitnessClub, on_delete=models.CASCADE, related_name="classes")
    section  = models.ForeignKey(Section, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="classes", verbose_name="Секция")
    # Занятие группы: состав брать не из записей, а из списка группы.
    # Открытое занятие (куда записываются по одному) группы не имеет.
    group    = models.ForeignKey("TrainingGroup", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="slots",
                                 verbose_name="Группа")
    trainer  = models.ForeignKey(Trainer, null=True, blank=True, on_delete=models.SET_NULL,
                                 related_name="classes", verbose_name="Тренер")
    name     = models.CharField("Название", max_length=150)
    weekday  = models.PositiveSmallIntegerField("День недели", choices=[
        (0, "Понедельник"), (1, "Вторник"), (2, "Среда"), (3, "Четверг"),
        (4, "Пятница"), (5, "Суббота"), (6, "Воскресенье"),
    ])
    time_from = models.TimeField("Начало")
    duration_min = models.PositiveSmallIntegerField("Длительность, мин", default=60)
    capacity = models.PositiveSmallIntegerField("Мест", default=12)
    price    = models.DecimalField("Цена разового (сом)", max_digits=10, decimal_places=0, default=0)
    room     = models.CharField("Зал", max_length=100, blank=True, default="")
    is_active = models.BooleanField("В расписании", default=True)
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        verbose_name = "Групповое занятие"
        verbose_name_plural = "Групповые занятия"
        ordering = ["weekday", "time_from"]

    def __str__(self):
        return f"{self.name} — {self.get_weekday_display()} {self.time_from:%H:%M}"

    def taken_on(self, day):
        return self.bookings.filter(date=day).exclude(
            status=ClassBooking.Status.CANCELLED).count()

    def free_on(self, day):
        return max(0, self.capacity - self.taken_on(day))

    def day_state(self, day):
        """Состояние этой тренировки в конкретный день (может не быть)."""
        return self.days.filter(date=day).first()

    def is_cancelled_on(self, day):
        st = self.day_state(day)
        return bool(st and st.is_cancelled)

    @property
    def who(self):
        """Кто ходит: название группы или «открытая запись»."""
        return self.group.title if self.group_id else "открытая запись"

    @property
    def seats(self):
        """Мест: у группы — её размер, у открытого занятия — своё число."""
        return self.group.capacity if self.group_id else self.capacity


class ClassDay(TimeStampedModel):
    """Что с тренировкой в конкретный день: отменена ли и напоминали ли.

    Расписание задано по дням недели, но жизнь вносит правки: праздник,
    карантин, тренер заболел. Раньше отменить одну тренировку было нельзя
    — только убрать её из расписания целиком, а потом вернуть. Здесь
    хранится состояние одной даты, и здесь же отметка об отправленном
    напоминании, чтобы повторный запуск не слал его второй раз.
    """
    group_class = models.ForeignKey(GroupClass, on_delete=models.CASCADE,
                                    related_name="days")
    date = models.DateField("Дата")
    is_cancelled = models.BooleanField("Отменена", default=False)
    reason = models.CharField("Причина", max_length=200, blank=True, default="")
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="+")
    reminded_at = models.DateTimeField("Напомнили", null=True, blank=True)

    class Meta:
        verbose_name = "День занятия"
        verbose_name_plural = "Дни занятий"
        unique_together = [("group_class", "date")]
        ordering = ["-date"]
        indexes = [models.Index(fields=["date", "is_cancelled"])]

    def __str__(self):
        mark = "отменена" if self.is_cancelled else "идёт"
        return f"{self.group_class.name} {self.date:%d.%m} — {mark}"


class OwedVisit(TimeStampedModel):
    """Занятие в долг: пришёл, а абонемента нет или он заморожен.

    Не пустить ребёнка на тренировку из-за того, что мать забыла продлить
    абонемент, в клубе никто не станет — его отмечают пришедшим, и
    посещение повисает в воздухе. Теперь оно записывается долгом: видно,
    кто сколько должен, и потом долг закрывают — списывают с нового
    абонемента или прощают, с причиной.
    """
    class Reason(models.TextChoices):
        NO_PASS = "no_pass", "Нет действующего абонемента"
        FROZEN  = "frozen", "Абонемент заморожен"
        OTHER   = "other", "Другое"

    club   = models.ForeignKey(FitnessClub, on_delete=models.CASCADE,
                               related_name="owed_visits")
    member = models.ForeignKey(Member, on_delete=models.CASCADE,
                               related_name="owed_visits")
    date   = models.DateField("Дата занятия", default=timezone.localdate)
    group_class = models.ForeignKey(GroupClass, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="owed_visits")
    training_group = models.ForeignKey(TrainingGroup, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="owed_visits")
    reason = models.CharField("Почему в долг", max_length=10, choices=Reason.choices,
                              default=Reason.NO_PASS)
    note   = models.CharField("Пометка", max_length=200, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    is_settled  = models.BooleanField("Закрыт", default=False)
    settled_on  = models.DateField("Когда закрыт", null=True, blank=True)
    settled_from = models.ForeignKey(Membership, null=True, blank=True,
                                     on_delete=models.SET_NULL, related_name="settled_debts",
                                     verbose_name="Списано с абонемента")
    settle_note = models.CharField("Причина закрытия", max_length=200, blank=True, default="")
    settled_by  = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                    on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Занятие в долг"
        verbose_name_plural = "Занятия в долг"
        ordering = ["-date", "-id"]
        indexes = [models.Index(fields=["member", "is_settled"]),
                   models.Index(fields=["club", "is_settled"])]
        # Один долг на человека за одно занятие в один день: повторная
        # отметка не должна удваивать долг.
        unique_together = [("member", "group_class", "date")]

    def __str__(self):
        mark = "закрыт" if self.is_settled else "не закрыт"
        return f"{self.member.full_name} — {self.date:%d.%m} ({mark})"


class ClassBooking(TimeStampedModel):
    """Запись на групповое занятие на конкретную дату."""
    class Status(models.TextChoices):
        BOOKED    = "booked", "Записан"
        CAME      = "came", "Пришёл"
        NO_SHOW   = "no_show", "Не пришёл"
        CANCELLED = "cancelled", "Отменена"

    group_class = models.ForeignKey(GroupClass, on_delete=models.CASCADE, related_name="bookings")
    date   = models.DateField("Дата")
    member = models.ForeignKey(Member, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="class_bookings")
    lead   = models.ForeignKey(Lead, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="class_bookings")
    client_name = models.CharField("Имя", max_length=150, blank=True, default="")
    phone  = models.CharField("Телефон", max_length=30, blank=True, default="")
    status = models.CharField("Статус", max_length=10, choices=Status.choices,
                              default=Status.BOOKED)
    comment = models.CharField("Комментарий", max_length=300, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "Запись на занятие"
        verbose_name_plural = "Записи на занятия"
        ordering = ["date", "id"]
        indexes = [models.Index(fields=["group_class", "date"])]

    def __str__(self):
        return f"{self.group_class.name} {self.date:%d.%m} — {self.who}"

    @property
    def who(self):
        if self.member_id:
            return self.member.full_name
        return self.client_name or self.phone or "Гость"



class MembershipDeletion(TimeStampedModel):
    """След от удалённого абонемента: что было и почему убрали.

    Абонемент — денежная запись. Удалять её бесследно нельзя: через
    месяц никто не вспомнит, почему у клиента пропал проданный
    абонемент, а платежи по нему в выручке клуба остались. Поэтому
    перед удалением сюда складывается слепок и объяснительная.

    Объяснительная тут и живёт. Слать её только в телеграм было бы
    самообманом: чат настроен не у каждого зала, а спрашивают всегда
    постфактум.
    """
    club   = models.ForeignKey(FitnessClub, on_delete=models.CASCADE,
                               related_name="membership_deletions")
    # Клиента могли удалить следом — имя храним строкой, чтобы запись
    # оставалась читаемой и после этого.
    member = models.ForeignKey(Member, null=True, blank=True,
                               on_delete=models.SET_NULL,
                               related_name="membership_deletions")
    member_name  = models.CharField("Клиент", max_length=200)
    plan_name    = models.CharField("Тариф", max_length=200)
    section_name = models.CharField("Направление", max_length=150,
                                    blank=True, default="")

    start_date = models.DateField("Начало", null=True, blank=True)
    end_date   = models.DateField("Окончание", null=True, blank=True)
    sold_on    = models.DateField("Продан", null=True, blank=True)

    price           = models.DecimalField("Цена", max_digits=10, decimal_places=0, default=0)
    discount_amount = models.DecimalField("Скидка", max_digits=10, decimal_places=0, default=0)
    paid_amount     = models.DecimalField("Оплачено", max_digits=10, decimal_places=0, default=0)
    debt_amount     = models.DecimalField("Долг", max_digits=10, decimal_places=0, default=0)

    # Что осталось висеть без абонемента: по этим числам видно, насколько
    # удаление затронуло отчёты.
    visits_count = models.PositiveIntegerField("Приходов было", default=0)
    payments_sum = models.DecimalField("Платежей на сумму", max_digits=10,
                                       decimal_places=0, default=0)

    reason     = models.TextField("Объяснительная")
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="+",
                                   verbose_name="Кто удалил")

    class Meta:
        verbose_name = "Удалённый абонемент"
        verbose_name_plural = "Удалённые абонементы"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["club", "-created_at"])]

    def __str__(self):
        return f"{self.member_name} — {self.plan_name} (удалён)"
