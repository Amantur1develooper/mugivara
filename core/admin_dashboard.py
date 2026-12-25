# -*- coding: utf-8 -*-
"""Данные для главной страницы админки и для реестра заведений.

Зачем отдельным модулем. В админке 128 моделей в 26 приложениях, и
стандартная главная — это стена ссылок по алфавиту: чтобы понять, что
происходит с платформой, по ней надо кликать. Здесь собраны те
несколько чисел и списков, ради которых владелец вообще заходит в
админку: сколько клиентов, кто отключён за неоплату, какие филиалы не
получают заказы в Telegram, что ждёт модерации.

Второе, что здесь живёт, — ЕДИНЫЙ СПИСОК ЗАВЕДЕНИЙ. Каждое направление
(кафе, магазин, зал, отель…) — своя модель в своём приложении, и найти
клиента, не зная, в каком он направлении, сейчас нельзя. VERTICALS
сводит все шестнадцать моделей к одному виду.

Запросы намеренно простые: таблицы маленькие, страница открывается
редко, а понятный код здесь дороже экономии десятка COUNT-ов.
"""
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Optional

from django.apps import apps
from django.db.models import Count, Q, Sum
from django.urls import NoReverseMatch, reverse
from django.utils import timezone


# ── Направления: шестнадцать моделей, приведённые к одному виду ──────────────

@dataclass(frozen=True)
class Vertical:
    key: str            # для фильтра в адресной строке
    label: str          # как показываем человеку
    app: str            # app_label
    model: str          # имя модели
    name_field: str     # «name» или «name_ru» — единого правила в проекте нет
    public_url: str     # имя маршрута публичной страницы (принимает slug)
    branches: Optional[str] = None   # related_name филиалов, если они есть
    staff: Optional[str] = None      # related_name доступов сотрудников

    def get_model(self):
        return apps.get_model(self.app, self.model)

    @property
    def admin_changelist(self) -> str:
        return f"admin:{self.app}_{self.model.lower()}_changelist"


VERTICALS = (
    Vertical("restaurants", "Кафе и рестораны", "core", "Restaurant",
             "name_ru", "public_site:restaurant_detail", "branches", "membership"),
    Vertical("shops", "Магазины", "shops", "Store",
             "name_ru", "shops:store_detail", "branches", "memberships"),
    Vertical("fitness", "Фитнес-клубы", "fitness", "FitnessClub",
             "name", "fitness:club", None, "staff"),
    Vertical("hotels", "Отели", "hotels", "Hotel",
             "name_ru", "hotels:hotel_detail", "branches", "memberships"),
    Vertical("barbershop", "Барбершопы", "barbershop", "Barbershop",
             "name", "barbershop:venue", None, "memberships"),
    Vertical("karaoke", "Караоке", "karaoke", "KaraokeVenue",
             "name", "karaoke:karaoke_detail", None, "memberships"),
    Vertical("pharmacy", "Аптеки", "pharmacy", "Pharmacy",
             "name_ru", "pharmacy:pharmacy_detail", "branches", "memberships"),
    Vertical("printshop", "Полиграфия", "printshop", "PrintCenter",
             "name_ru", "printshop:center_detail", "branches", "memberships"),
    Vertical("simracing", "Симрейсинг", "simracing", "SimRacingVenue",
             "name", "simracing:venue", None, "memberships"),
    Vertical("autosalon", "Автосалоны", "autosalon", "AutoDealership",
             "name", "autosalon:dealership_detail", None, "memberships"),
    Vertical("realestate", "Недвижимость", "realestate", "RealtyAgency",
             "name", "realestate:agency_detail", None, "memberships"),
    Vertical("metalwork", "Металлоконструкции", "metalwork", "MetalCompany",
             "name", "metalwork:company_detail", None, "memberships"),
    Vertical("legal", "Юристы", "legal", "LegalOrg",
             "name", "legal:legal_detail", None, "memberships"),
    Vertical("agency", "Агентства", "agency", "Agency",
             "name", "agency:agency_detail", None, "memberships"),
    Vertical("eco", "Эко-проекты", "eco", "EcoProject",
             "name", "eco:eco_detail", None, "memberships"),
    Vertical("markets", "Рынки", "markets", "Market",
             "name_ru", "markets:market_detail", None, None),
)

VERTICALS_BY_KEY = {v.key: v for v in VERTICALS}


def _safe_reverse(name, **kwargs) -> str:
    """Адрес или пустая строка: кривая ссылка не должна ронять админку."""
    try:
        return reverse(name, kwargs=kwargs) if kwargs else reverse(name)
    except NoReverseMatch:
        return ""


# ── Реестр заведений ────────────────────────────────────────────────────────

def venue_rows(*, query: str = "", vertical: str = "", status: str = ""):
    """Все заведения платформы одним списком.

    query    — поиск по названию и слагу;
    vertical — ключ направления из VERTICALS;
    status   — active / inactive / suspended.
    """
    rows = []
    wanted = ([VERTICALS_BY_KEY[vertical]] if vertical in VERTICALS_BY_KEY
              else list(VERTICALS))

    for v in wanted:
        model = v.get_model()
        qs = model.objects.all()

        if query:
            qs = qs.filter(Q(**{f"{v.name_field}__icontains": query})
                           | Q(slug__icontains=query))

        annotations = {}
        if v.branches:
            annotations["branch_count"] = Count(v.branches, distinct=True)
        if v.staff:
            annotations["staff_count"] = Count(v.staff, distinct=True)
        if annotations:
            qs = qs.annotate(**annotations)

        suspendable = "is_suspended" in {f.name for f in model._meta.get_fields()}
        if status == "suspended":
            if not suspendable:
                continue
            qs = qs.filter(is_suspended=True)
        elif status == "active":
            qs = qs.filter(is_active=True)
            if suspendable:
                qs = qs.filter(is_suspended=False)
        elif status == "inactive":
            qs = qs.filter(is_active=False)

        for obj in qs.order_by(v.name_field):
            is_suspended = bool(suspendable and obj.is_suspended)
            rows.append({
                "vertical": v,
                "obj": obj,
                "name": getattr(obj, v.name_field) or f"#{obj.pk}",
                "slug": obj.slug,
                "logo": getattr(obj, "logo", None),
                "is_active": obj.is_active,
                "is_suspended": is_suspended,
                # Три состояния, а не галочка: «работает», «выключено
                # руками» и «отключено за неоплату» — это разные вещи,
                # и путать их в списке клиентов нельзя.
                "state": ("suspended" if is_suspended
                          else "active" if obj.is_active else "inactive"),
                "branch_count": getattr(obj, "branch_count", None),
                "staff_count": getattr(obj, "staff_count", None),
                "public_url": _safe_reverse(v.public_url, slug=obj.slug),
                "admin_url": _safe_reverse(
                    f"admin:{v.app}_{v.model.lower()}_change", object_id=obj.pk),
            })

    rows.sort(key=lambda r: (r["vertical"].label, r["name"].lower()))
    return rows


def vertical_counts():
    """Сколько заведений в каждом направлении — для плиток и фильтра."""
    out = []
    for v in VERTICALS:
        model = v.get_model()
        total = model.objects.count()
        if not total:
            continue
        out.append({
            "vertical": v,
            "total": total,
            "active": model.objects.filter(is_active=True).count(),
            "url": _safe_reverse(v.admin_changelist),
        })
    out.sort(key=lambda r: -r["total"])
    return out


# ── Цифры главной страницы ──────────────────────────────────────────────────

def _branch_models():
    return (("core", "Branch"), ("shops", "StoreBranch"),
            ("pharmacy", "PharmacyBranch"), ("hotels", "HotelBranch"),
            ("printshop", "PrintBranch"))


def _catalog_models():
    return (("catalog", "Item"), ("shops", "StoreProduct"),
            ("printshop", "PrintProduct"), ("pharmacy", "Drug"),
            ("metalwork", "MetalProduct"))


def dashboard_stats():
    Order = apps.get_model("orders", "Order")
    Restaurant = apps.get_model("core", "Restaurant")
    User = apps.get_model("auth", "User")

    today = timezone.localdate()
    week_ago = today - timedelta(days=6)

    venues_total = venues_active = 0
    for v in VERTICALS:
        model = v.get_model()
        venues_total += model.objects.count()
        venues_active += model.objects.filter(is_active=True).count()

    orders_today = Order.objects.filter(created_at__date=today)
    orders_week = Order.objects.filter(created_at__date__gte=week_ago)

    # Выручку считаем только по закрытым заказам: новый и отменённый
    # заказ деньгами ещё не стал, а показывать их в сумме — врать себе.
    revenue_today = (orders_today.filter(status=Order.Status.CLOSED)
                     .aggregate(s=Sum("total_amount"))["s"] or Decimal("0"))

    return {
        "venues_total": venues_total,
        "venues_active": venues_active,
        "venues_suspended": Restaurant.objects.filter(is_suspended=True).count(),
        "branches": sum(apps.get_model(a, m).objects.count()
                        for a, m in _branch_models()),
        "catalog_items": sum(apps.get_model(a, m).objects.count()
                             for a, m in _catalog_models()),
        "orders_today": orders_today.count(),
        "orders_week": orders_week.count(),
        "orders_new": Order.objects.filter(status=Order.Status.NEW).count(),
        "revenue_today": revenue_today,
        "users": User.objects.count(),
        "staff_users": User.objects.filter(is_staff=True).count(),
    }


# ── «Требует внимания» ──────────────────────────────────────────────────────

def attention_items():
    """Список дел, а не статистика: каждая строка — что-то сломано.

    Пустой список здесь — хорошая новость, поэтому строки с нулём
    отсеиваются: напоминать не о чем.
    """
    Order = apps.get_model("orders", "Order")
    Restaurant = apps.get_model("core", "Restaurant")
    Branch = apps.get_model("core", "Branch")
    Review = apps.get_model("core", "Review")

    restaurants_url = _safe_reverse("admin:core_restaurant_changelist")
    branches_url = _safe_reverse("admin:core_branch_changelist")

    suspended = Restaurant.objects.filter(is_suspended=True).count()

    no_branches = (Restaurant.objects
                   .filter(is_active=True)
                   .annotate(n=Count("branches"))
                   .filter(n=0).count())

    # Филиал без активного получателя в Telegram — это заведение,
    # которое просто не узнает о заказе. Самая дорогая поломка на
    # платформе, и снаружи она незаметна.
    mute_branches = (Branch.objects
                     .filter(is_active=True, restaurant__is_active=True,
                             restaurant__is_suspended=False)
                     .annotate(n=Count("tg_recipients",
                                       filter=Q(tg_recipients__is_active=True)))
                     .filter(n=0).count())

    pending_reviews = Review.objects.filter(is_published=False).count()

    stuck_orders = Order.objects.filter(
        status=Order.Status.NEW,
        created_at__lt=timezone.now() - timedelta(hours=2),
    ).count()

    items = [
        {"count": suspended, "level": "danger",
         "title": "Отключены за неоплату",
         "hint": "Сайт заведения показывает заглушку. Оплатили — включите обратно.",
         "url": f"{restaurants_url}?is_suspended__exact=1" if restaurants_url else ""},
        {"count": mute_branches, "level": "danger",
         "title": "Филиалы без Telegram",
         "hint": "Заказы с сайта никому не приходят — заведение их не видит.",
         "url": f"{branches_url}?tg=no" if branches_url else ""},
        {"count": stuck_orders, "level": "warning",
         "title": "Заказы висят в «Новый» больше 2 часов",
         "hint": "Либо заведение не смотрит в Telegram, либо уведомления не дошли.",
         "url": f"{_safe_reverse('admin:orders_order_changelist')}?status__exact=new"},
        {"count": no_branches, "level": "warning",
         "title": "Заведения без филиалов",
         "hint": "Заведение заведено, но меню показывать негде.",
         "url": restaurants_url},
        {"count": pending_reviews, "level": "info",
         "title": "Отзывы ждут модерации",
         "hint": "Пока не опубликованы, их не видно на странице заведения.",
         "url": f"{_safe_reverse('admin:core_review_changelist')}?is_published__exact=0"},
    ]
    return [i for i in items if i["count"]]


# ── Группировка приложений для главной и сайдбара ───────────────────────────
# Админку открывают ради кафе, меню и заказов — всё остальное нужно
# раз в месяц. Поэтому приложения сложены по смыслу, а не по алфавиту.

APP_SECTIONS = (
    ("Кафе, меню и заказы",
     ("core", "catalog", "orders", "tables", "reservations", "booking",
      "techcards", "printing", "integrations")),
    ("Направления",
     ("shops", "fitness", "hotels", "barbershop", "karaoke", "pharmacy",
      "printshop", "simracing", "autosalon", "realestate", "metalwork",
      "legal", "agency", "eco", "markets")),
    ("Система",
     ("auth", "public_site")),
)

#: Порядок приложений в сайдбаре — тот же, что в секциях на главной,
#: чтобы одно и то же место не называлось по-разному в двух списках.
SIDEBAR_ORDER = [app for _, group in APP_SECTIONS for app in group]


def grouped_apps(app_list):
    """Разложить список приложений админки по секциям APP_SECTIONS.

    Приложение, которого нет ни в одной секции (появилось новое, а сюда
    его не дописали), попадает в последнюю — потеряться оно не должно.
    """
    by_label = {a.get("app_label"): a for a in app_list}
    placed = set()
    sections = []

    for title, labels in APP_SECTIONS:
        apps_in = [by_label[l] for l in labels if l in by_label]
        placed.update(l for l in labels if l in by_label)
        if apps_in:
            sections.append({"title": title, "apps": apps_in})

    rest = [a for label, a in by_label.items() if label not in placed]
    if rest:
        if sections:
            sections[-1]["apps"].extend(rest)
        else:
            sections.append({"title": "Прочее", "apps": rest})
    return sections
