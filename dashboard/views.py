from integrations.dispatch import send_now
import json
import secrets as _secrets
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST
from django.http import JsonResponse, HttpResponse
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from django.db.models import Count, Max, Sum, Q
from datetime import timedelta
from django.urls import reverse
from core.models import Restaurant, Branch, Membership, PromoCode, PageView, Review
from core import access
from core.phones import normalize as normalize_phone
from catalog.models import (
    BranchItem, BranchCategory, BranchCategoryItem,
    Item, ItemCategory, Category, MenuSet, BranchMenuSet,
    DishConstructor, ConstructorGroup, ConstructorIngredient,
)
from catalog.services import ensure_links_for_branch_item
from reservations.models import Floor, Place


def _int_or_none(raw):
    raw = (raw or "").strip()
    return int(raw) if raw.isdigit() else None


def _decimal_or_none(raw):
    raw = (raw or "").strip().replace(",", ".")
    if not raw:
        return None
    try:
        return Decimal(raw)
    except InvalidOperation:
        return None


def _user_restaurants(user):
    # Суперадмину кабинет показывает все заведения: иначе ресторан без
    # владельца (например, заведённый импортом) не видно вообще никому,
    # и настроить его некому. У картинга и барбершопов так было изначально.
    if user.is_superuser:
        return Restaurant.objects.all()
    ids = (Membership.objects.filter(user=user, is_active=True)
           .values_list("restaurant_id", flat=True))
    return Restaurant.objects.filter(id__in=ids)


def _has_branch_access(user, branch, perm=None):
    """Пускать ли человека в филиал — и в этот раздел кабинета.

    perm — ключ из core.access.PERMS (pos / orders / menu / reports /
    settings) либо None, когда хватает любого доступа к заведению.
    Проверка филиала здесь не формальность: сотруднику можно выдать
    доступ к одной точке, и чужую он открывать не должен.
    """
    # Суперадмин открывает любой филиал: иначе заведение, заведённое импортом
    # без владельца, становится недоступным вообще никому.
    if user.is_superuser:
        return True
    return access.branch_allowed(user, branch, perm)


def _restaurant_access(user, restaurant, perm=None):
    """То же для страниц уровня заведения, без конкретного филиала."""
    if user.is_superuser:
        return True
    return access.has_perm(user, restaurant.id, perm)


# Переименование видно гостям на витрине, поэтому его оставляем владельцу и
# управляющему. Пустая роль — наследие записей, созданных до появления ролей:
# у таких пользователей есть доступ ко всей остальной странице настроек, и
# отнимать у них только переименование было бы произвольно.
RENAME_FORBIDDEN_ROLES = {Membership.Role.CASHIER, Membership.Role.KITCHEN}


def _can_rename_branch(user, branch):
    if user.is_superuser:
        return True
    roles = set(
        Membership.objects
        .filter(user=user, restaurant=branch.restaurant)
        .values_list("role", flat=True)
    )
    return bool(roles) and bool(roles - RENAME_FORBIDDEN_ROLES)


# ── AUTH ─────────────────────────────────────────────────────────────────────

def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard:home")

    if request.method == "POST":
        user = authenticate(
            request,
            username=request.POST.get("username", "").strip(),
            password=request.POST.get("password", ""),
        )
        if user:
            login(request, user)
            return redirect("dashboard:home")
        messages.error(request, "Неверный логин или пароль")

    return render(request, "dashboard/login.html")


def logout_view(request):
    logout(request)
    return redirect("dashboard:login")


@login_required(login_url="dashboard:login")
def profile_view(request):
    """Профиль: телефон и смена собственного пароля.

    Пароль раньше менялся только через админку платформы, то есть через
    нас. Старый пароль спрашиваем обязательно: иначе чужой забытый
    открытый кабинет превращается в угон учётной записи.
    """
    from django.contrib.auth import update_session_auth_hash
    from django.contrib.auth.password_validation import validate_password
    from core.models import UserProfile

    profile, _ = UserProfile.objects.get_or_create(
        user=request.user,
        defaults={"phone": ""},
    )
    error = None
    success = False
    pw_error = None
    pw_success = False

    if request.method == "POST" and request.POST.get("form") == "password":
        old_pw = request.POST.get("old_password") or ""
        new_pw = request.POST.get("new_password") or ""
        new_pw2 = request.POST.get("new_password2") or ""
        if not request.user.check_password(old_pw):
            pw_error = "Текущий пароль введён неверно."
        elif new_pw != new_pw2:
            pw_error = "Новые пароли не совпадают."
        else:
            try:
                validate_password(new_pw, user=request.user)
            except ValidationError as e:
                pw_error = " ".join(e.messages)
            else:
                request.user.set_password(new_pw)
                request.user.save(update_fields=["password"])
                # Без этого Django разлогинит человека сразу после смены.
                update_session_auth_hash(request, request.user)
                pw_success = True
    elif request.method == "POST":
        phone = request.POST.get("phone", "").strip()
        if not phone.startswith("+996") or len(phone) < 10:
            error = "Введите номер в формате +996XXXXXXXXX (минимум 10 символов)"
        else:
            profile.phone = phone
            profile.save(update_fields=["phone"])
            success = True

    return render(request, "dashboard/profile.html", {
        "profile": profile,
        "error": error,
        "success": success,
        "pw_error": pw_error,
        "pw_success": pw_success,
    })


# ── HOME ─────────────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def home(request):
    from orders.models import Order

    from django.db.models import Prefetch

    now = timezone.now()
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start  = today_start - timedelta(days=today_start.weekday())
    month_start = today_start.replace(day=1)

    # Филиалы забираем уже отфильтрованными. Обычный prefetch тут не
    # помогал: .filter(is_active=True) на предзагруженной связи ходит в
    # базу заново, по запросу на каждое заведение.
    # Филиалы сразу обрезаем по доступу: сотруднику, которого пустили на
    # одну точку, остальные на главной видеть незачем.
    branch_qs = access.filter_branches(
        request.user, Branch.objects.filter(is_active=True).order_by("name_ru"))
    restaurants = list(_user_restaurants(request.user).prefetch_related(
        Prefetch("branches", queryset=branch_qs, to_attr="active_branches")))

    # Выручка и число заказов за день, неделю и месяц — одним запросом на
    # все заведения сразу. Раньше их было шесть на каждое: у владельца
    # полутора десятков точек главная открывалась заметно медленно.
    totals = {}
    if restaurants:
        rows = (Order.objects
                .filter(branch__restaurant__in=[r.id for r in restaurants],
                        branch__is_active=True)
                .exclude(status=Order.Status.CANCELLED)
                .values("branch__restaurant_id")
                .annotate(
                    today=Sum("total_amount", filter=Q(created_at__gte=today_start)),
                    week=Sum("total_amount", filter=Q(created_at__gte=week_start)),
                    month=Sum("total_amount", filter=Q(created_at__gte=month_start)),
                    today_cnt=Count("id", filter=Q(created_at__gte=today_start)),
                    week_cnt=Count("id", filter=Q(created_at__gte=week_start)),
                    month_cnt=Count("id", filter=Q(created_at__gte=month_start)),
                ))
        totals = {row["branch__restaurant_id"]: row for row in rows}

    data = []
    for r in restaurants:
        row = totals.get(r.id, {})
        perms = access.perms_of(request.user, r.id)
        data.append({
            "restaurant": r,
            "branches": r.active_branches,
            # Заведение без заказов в запрос не попало, и пустые суммы
            # приходят как None — в шаблоне нужен ноль.
            "rev": {key: (row.get(key) or 0) for key in
                    ("today", "week", "month", "today_cnt", "week_cnt", "month_cnt")},
            # Что человеку показывать: кнопки разделов, которых ему не
            # открыли, на главной только путают.
            "p": {perm: True for perm in perms},
            "is_owner": access.is_owner(request.user, r.id),
        })

    from karaoke.models import KaraokeVenue, KaraokeMembership
    user = request.user
    if user.is_staff or user.is_superuser:
        karaoke_venues = list(KaraokeVenue.objects.prefetch_related("rooms").all())
    else:
        ids = KaraokeMembership.objects.filter(user=user).values_list("venue_id", flat=True)
        karaoke_venues = list(KaraokeVenue.objects.filter(id__in=ids).prefetch_related("rooms"))

    # Фитнес-клубы, к которым человека пустили. Без них сотрудник клуба
    # входил и видел «заведений нет»: доступ ему дали, а на главной он его
    # не находил и адрес кабинета приходилось присылать отдельно.
    from fitness.access import my_clubs
    clubs = list(my_clubs(user))

    # Человеку с одним только фитнесом главная не нужна — отправляем сразу
    # в клуб, как если бы это был его единственный кабинет.
    if clubs and not data and not karaoke_venues:
        if len(clubs) == 1:
            return redirect("fitness_dash:home", club_id=clubs[0].id)
        return redirect("fitness_dash:clubs")

    return render(request, "dashboard/home.html",
                  {"data": data, "karaoke_venues": karaoke_venues,
                   "fitness_clubs": clubs})


# ── ПЕРСОНАЛ ЗАВЕДЕНИЯ ───────────────────────────────────────────────────────
#
# Владелец заводит сотрудников сам: логин, пароль, филиал и галочки
# разделов. Раньше это умел только админ платформы через Django-админку,
# и каждого кассира приходилось заводить через нас.

def _staff_or_redirect(request, restaurant_id):
    """Заведение, если человек вправе распоряжаться его персоналом."""
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not access.is_owner(request.user, restaurant.id):
        messages.error(request, "Управлять персоналом может только владелец заведения.")
        return None, redirect("dashboard:home")
    return restaurant, None


def _perms_from_post(request):
    """Галочки разделов из формы."""
    return {f"can_{perm}": request.POST.get(f"can_{perm}") == "on"
            for perm in access.PERMS}


@login_required(login_url="dashboard:login")
def staff_list(request, restaurant_id):
    restaurant, deny = _staff_or_redirect(request, restaurant_id)
    if deny:
        return deny

    rows = (Membership.objects
            .filter(restaurant=restaurant)
            .select_related("user", "branch")
            .order_by("role", "user__username"))
    branches = Branch.objects.filter(restaurant=restaurant).order_by("name_ru")

    return render(request, "dashboard/staff.html", {
        "restaurant": restaurant,
        "rows": rows,
        "branches": branches,
        "roles": Membership.Role.choices,
        "perm_labels": [(p, access.PERM_LABELS[p]) for p in access.PERMS],
        # В шаблон уходит готовый JSON: ключи — это члены TextChoices, и
        # питоновский repr словаря выдал бы «<Role.CASHIER: …>».
        "role_defaults": json.dumps(
            {str(role): sorted(perms) for role, perms in access.ROLE_DEFAULTS.items()},
            ensure_ascii=False),
    })


@require_POST
@login_required(login_url="dashboard:login")
def staff_add(request, restaurant_id):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password

    restaurant, deny = _staff_or_redirect(request, restaurant_id)
    if deny:
        return deny

    User = get_user_model()
    username = (request.POST.get("username") or "").strip()
    password = request.POST.get("password") or ""
    role     = (request.POST.get("role") or "").strip()
    branch_id = _int_or_none(request.POST.get("branch"))

    back = redirect("dashboard:staff_list", restaurant_id=restaurant.id)

    if not username:
        messages.error(request, "Введите логин сотрудника.")
        return back
    if role not in dict(Membership.Role.choices):
        messages.error(request, "Выберите роль.")
        return back
    if User.objects.filter(username__iexact=username).exists():
        messages.error(request, f"Логин «{username}» уже занят — придумайте другой.")
        return back
    try:
        validate_password(password)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
        return back

    branch = None
    if branch_id:
        branch = Branch.objects.filter(restaurant=restaurant, id=branch_id).first()
        if branch is None:
            messages.error(request, "Такого филиала у заведения нет.")
            return back

    with transaction.atomic():
        user = User.objects.create_user(username=username, password=password)
        Membership.objects.create(
            user=user, restaurant=restaurant, branch=branch, role=role,
            **_perms_from_post(request))

    from dashboard.context_processors import clear_nav_cache
    clear_nav_cache(user.id)
    where = branch.name_ru if branch else "все филиалы"
    messages.success(request, f"Сотрудник «{username}» добавлен ({where}).")
    return back


@require_POST
@login_required(login_url="dashboard:login")
def staff_edit(request, restaurant_id, membership_id):
    restaurant, deny = _staff_or_redirect(request, restaurant_id)
    if deny:
        return deny

    back = redirect("dashboard:staff_list", restaurant_id=restaurant.id)
    m = get_object_or_404(Membership, id=membership_id, restaurant=restaurant)

    # Владельца не трогаем через эту форму: иначе можно случайно отобрать
    # доступ у себя же и остаться без кабинета.
    if m.is_owner:
        messages.error(request, "Права владельца через эту страницу не меняются.")
        return back

    role = (request.POST.get("role") or "").strip()
    if role not in dict(Membership.Role.choices):
        messages.error(request, "Выберите роль.")
        return back

    branch_id = _int_or_none(request.POST.get("branch"))
    branch = None
    if branch_id:
        branch = Branch.objects.filter(restaurant=restaurant, id=branch_id).first()
        if branch is None:
            messages.error(request, "Такого филиала у заведения нет.")
            return back

    # Тот же человек не должен получить две записи на один филиал:
    # unique_together этого не допустит, а сообщение должно быть понятным.
    clash = (Membership.objects
             .filter(user=m.user, restaurant=restaurant, branch=branch)
             .exclude(id=m.id).exists())
    if clash:
        messages.error(request, "У этого сотрудника уже есть доступ к такому филиалу.")
        return back

    m.role = role
    m.branch = branch
    m.is_active = request.POST.get("is_active") == "on"
    for field, value in _perms_from_post(request).items():
        setattr(m, field, value)
    m.save()

    from dashboard.context_processors import clear_nav_cache
    clear_nav_cache(m.user_id)
    messages.success(request, f"Доступ сотрудника «{m.user.username}» обновлён.")
    return back


@require_POST
@login_required(login_url="dashboard:login")
def staff_password(request, restaurant_id, membership_id):
    from django.contrib.auth.password_validation import validate_password

    restaurant, deny = _staff_or_redirect(request, restaurant_id)
    if deny:
        return deny

    back = redirect("dashboard:staff_list", restaurant_id=restaurant.id)
    m = get_object_or_404(Membership, id=membership_id, restaurant=restaurant)
    if m.is_owner:
        messages.error(request, "Пароль владельца меняется в его собственном профиле.")
        return back

    password = request.POST.get("password") or ""
    try:
        validate_password(password, user=m.user)
    except ValidationError as e:
        messages.error(request, " ".join(e.messages))
        return back

    m.user.set_password(password)
    m.user.save(update_fields=["password"])
    messages.success(request, f"Пароль сотрудника «{m.user.username}» изменён.")
    return back


@require_POST
@login_required(login_url="dashboard:login")
def staff_delete(request, restaurant_id, membership_id):
    restaurant, deny = _staff_or_redirect(request, restaurant_id)
    if deny:
        return deny

    back = redirect("dashboard:staff_list", restaurant_id=restaurant.id)
    m = get_object_or_404(Membership, id=membership_id, restaurant=restaurant)
    if m.is_owner:
        messages.error(request, "Владельца нельзя убрать из собственного заведения.")
        return back

    name, user_id = m.user.username, m.user_id
    m.delete()
    from dashboard.context_processors import clear_nav_cache
    clear_nav_cache(user_id)
    messages.success(request, f"Доступ сотрудника «{name}» удалён.")
    return back


# ── RESTAURANT ───────────────────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def restaurant_create(request):
    if not request.user.is_superuser:
        messages.error(request, "Недостаточно прав для создания ресторана.")
        return redirect("dashboard:home")

    from django.utils.text import slugify
    import uuid
    from catalog.models import MenuSet, BranchMenuSet

    name = request.POST.get("name_ru", "").strip()
    if not name:
        messages.error(request, "Введите название")
        return redirect("dashboard:home")

    # Уникальный slug
    base_slug = slugify(name) or "restaurant"
    slug = base_slug
    if Restaurant.objects.filter(slug=slug).exists():
        slug = f"{base_slug}-{uuid.uuid4().hex[:6]}"

    restaurant = Restaurant.objects.create(name_ru=name, slug=slug, is_active=True)
    Membership.objects.create(user=request.user, restaurant=restaurant)

    branch = Branch.objects.create(restaurant=restaurant, name_ru=name, is_active=True)

    menu_set = MenuSet.objects.create(restaurant=restaurant, name="Основное меню", is_active=True)
    BranchMenuSet.objects.create(branch=branch, menu_set=menu_set)

    messages.success(request, f"Ресторан «{name}» создан")
    return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)


@login_required(login_url="dashboard:login")
def restaurant_edit(request, restaurant_id):
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")

    if request.method == "POST":
        name = request.POST.get("name_ru", "").strip()
        if name:
            restaurant.name_ru = name
        restaurant.about_ru     = request.POST.get("about_ru", "").strip()
        restaurant.external_url = request.POST.get("external_url", "").strip()
        for field in ("phone", "whatsapp"):
            value, err = normalize_phone(request.POST.get(field, ""))
            if err:
                messages.error(request, f"{'Телефон' if field == 'phone' else 'WhatsApp'}: {err}")
            else:
                setattr(restaurant, field, value)
        restaurant.instagram    = request.POST.get("instagram", "").strip()
        restaurant.telegram     = request.POST.get("telegram", "").strip()
        restaurant.map_url      = request.POST.get("map_url", "").strip()
        restaurant.tiktok       = request.POST.get("tiktok", "").strip()

        logo = request.FILES.get("logo")
        if logo:
            restaurant.logo = logo

        restaurant.save()
        messages.success(request, "Данные ресторана сохранены")
        return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)

    from printing.models import PrinterGroup
    printer_groups = list(
        PrinterGroup.objects.filter(restaurant=restaurant).prefetch_related("printers")
    )
    branches = list(restaurant.branches.order_by("id"))

    return render(request, "dashboard/restaurant_edit.html", {
        "restaurant": restaurant,
        "is_owner": access.is_owner(request.user, restaurant.id),
        "printer_groups": printer_groups,
        "print_agents": _print_agents(restaurant, branches, printer_groups),
        "print_branches": branches,
        "print_multi_branch": len(branches) > 1,
    })


def _print_agents(restaurant, branches, printer_groups):
    """Данные для карточек агентов печати.

    Агент = одна точка с принтером. У каждого свой токен, свой список
    обслуживаемых филиалов и свои имена принтеров в Windows: группы
    («кухня», «бар») общие на ресторан, а устройства у точек разные.
    """
    from printing.models import RestaurantPrintConfig

    configs = list(
        RestaurantPrintConfig.objects
        .filter(restaurant=restaurant)
        .prefetch_related("branches")
        .order_by("id")
    )
    if not configs:
        # первый агент заводим сами — иначе на пустом ресторане не на что
        # смотреть и некуда нажимать
        cfg = RestaurantPrintConfig.objects.create(restaurant=restaurant)
        if branches:
            cfg.branches.set(branches)
        configs = [cfg]

    # филиал может обслуживать только один включённый агент, иначе чек
    # напечатают оба; подсвечиваем такие пересечения
    seen, clashing = {}, set()
    for cfg in configs:
        if not cfg.enabled:
            continue
        for bid in cfg.served_branch_ids():
            if bid in seen:
                clashing.add(bid)
            seen[bid] = cfg.id

    agents = []
    for cfg in configs:
        served = cfg.served_branch_ids()
        rows = []
        for b in branches:
            rows.append({
                "id": b.id, "name": b.name_ru, "address": b.address,
                "checked": (not served) or (b.id in served),
                "clash": b.id in clashing and (not served or b.id in served),
            })
        groups = []
        for g in printer_groups:
            # имя принтера именно этой точки; общий (без филиала) — запасной
            active = [p for p in g.printers.all() if p.is_active]
            mine = next((p for p in active if p.branch_id and p.branch_id in served), None)
            shared = next((p for p in active if not p.branch_id), None)
            groups.append({
                "id": g.id, "name": g.name, "display_name": g.display_name,
                "windows_name": (mine or shared).windows_name if (mine or shared) else "",
            })
        agents.append({
            "cfg": cfg,
            "branch_rows": rows,
            "groups": groups,
            "serves_all": not served,
            "warn_all_branches": len(branches) > 1 and (not served or len(served) > 1),
        })
    return agents


# ── PRINT CONFIG SAVE ─────────────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def restaurant_print_save(request, restaurant_id, config_id=None):
    from printing.models import RestaurantPrintConfig, PrinterGroup, Printer
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")

    if config_id:
        cfg = get_object_or_404(RestaurantPrintConfig, id=config_id, restaurant=restaurant)
    else:
        # у ресторана может быть несколько агентов, поэтому не get_or_create:
        # он бросил бы MultipleObjectsReturned. Старые ссылки без id ведут
        # на первого агента.
        cfg = (RestaurantPrintConfig.objects.filter(restaurant=restaurant)
               .order_by("id").first()
               or RestaurantPrintConfig.objects.create(restaurant=restaurant))
    cfg.name = request.POST.get("agent_name", "").strip()[:100]
    cfg.enabled = request.POST.get("printing_enabled") == "on"

    # Принтер итоговых чеков
    receipt_group_id = request.POST.get("receipt_printer_group_id") or None
    if receipt_group_id:
        try:
            cfg.receipt_printer_group = PrinterGroup.objects.get(
                id=int(receipt_group_id), restaurant=restaurant
            )
        except (PrinterGroup.DoesNotExist, ValueError):
            cfg.receipt_printer_group = None
    else:
        cfg.receipt_printer_group = None
    cfg.save()

    # Филиалы, которые обслуживает агент. Если не отмечен ни один — оставляем
    # как было: пустой список означал бы «все», и владелец, случайно сняв все
    # галочки, молча вернул бы себе прежнюю путаницу.
    branch_ids = [int(x) for x in request.POST.getlist("print_branch_id") if x.isdigit()]
    if branch_ids:
        picked = restaurant.branches.filter(id__in=branch_ids)
        cfg.branches.set(picked)
        # филиал обслуживает ровно один агент: иначе оба увидят одно задание
        # и чек напечатается дважды
        moved, emptied = [], []
        for other in RestaurantPrintConfig.objects.filter(
                restaurant=restaurant).exclude(id=cfg.id).prefetch_related("branches"):
            overlap = other.served_branch_ids() & set(branch_ids)
            if not overlap:
                continue
            other.branches.remove(*picked.filter(id__in=overlap))
            moved.append(other.name or f"агент #{other.id}")
            if not other.branches.exists() and other.enabled:
                # пустой список филиалов трактуется как «все», поэтому агент
                # без точек не оставляем включённым — иначе он молча начал бы
                # забирать чужие чеки
                other.enabled = False
                other.save(update_fields=["enabled"])
                emptied.append(other.name or f"агент #{other.id}")
        if moved:
            text = ("Филиалы отключены у: " + ", ".join(moved)
                    + " — один филиал может печатать только один агент.")
            if emptied:
                text += (" Без филиалов остались и выключены: " + ", ".join(emptied) + ".")
            messages.info(request, text)

    # Сохраняем группы принтеров. Имя принтера в Windows своё у каждой точки,
    # поэтому пишем его на филиал этого агента, а не на весь ресторан.
    target_branch = cfg.branches.order_by("id").first()
    group_codes = request.POST.getlist("group_code")
    group_names = request.POST.getlist("group_display")
    printer_names = request.POST.getlist("printer_windows_name")

    for code, display, win_name in zip(group_codes, group_names, printer_names):
        code = code.strip().lower()
        display = display.strip()
        win_name = win_name.strip()
        if not code or not display:
            continue
        group, _ = PrinterGroup.objects.get_or_create(
            restaurant=restaurant, name=code,
            defaults={"display_name": display},
        )
        group.display_name = display
        group.save(update_fields=["display_name"])
        if win_name:
            Printer.objects.update_or_create(
                restaurant=restaurant, group=group, branch=target_branch,
                defaults={"windows_name": win_name, "is_active": True},
            )

    messages.success(request, "Настройки печати сохранены")
    return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)


# ── ДОБАВИТЬ / УДАЛИТЬ АГЕНТА ────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def restaurant_print_agent_add(request, restaurant_id):
    """Заводит второй (третий…) агент — отдельный принтер в другой точке."""
    from printing.models import RestaurantPrintConfig
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")

    taken = set()
    for c in RestaurantPrintConfig.objects.filter(restaurant=restaurant):
        taken |= c.served_branch_ids()
    free = restaurant.branches.exclude(id__in=taken).order_by("id")

    cfg = RestaurantPrintConfig.objects.create(
        restaurant=restaurant,
        name=free.first().name_ru if free.exists() else "",
    )
    # сразу предлагаем незанятую точку — обычно ради неё агент и заводят
    if free.exists():
        cfg.branches.set([free.first()])
    messages.success(request, "Агент добавлен. Укажите филиал и имя принтера, затем сохраните.")
    return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)


@require_POST
@login_required(login_url="dashboard:login")
def restaurant_print_agent_delete(request, restaurant_id, config_id):
    from printing.models import RestaurantPrintConfig
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")
    RestaurantPrintConfig.objects.filter(id=config_id, restaurant=restaurant).delete()
    messages.success(request, "Агент удалён. Его токен больше не действует.")
    return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)


# ── PRINT GROUP DELETE ────────────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def restaurant_print_group_delete(request, restaurant_id, group_id):
    from printing.models import PrinterGroup
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")
    PrinterGroup.objects.filter(id=group_id, restaurant=restaurant).delete()
    return redirect("dashboard:restaurant_edit", restaurant_id=restaurant.id)


# ── DOWNLOAD PRINT CONFIG & AGENT ─────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def restaurant_print_download_config(request, restaurant_id, config_id=None):
    """Скачать готовый config.json для агента."""
    import json as _json
    from printing.models import RestaurantPrintConfig, PrinterGroup, Printer
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")

    if config_id:
        cfg = get_object_or_404(RestaurantPrintConfig, id=config_id, restaurant=restaurant)
    else:
        # у ресторана может быть несколько агентов, поэтому не get_or_create:
        # он бросил бы MultipleObjectsReturned. Старые ссылки без id ведут
        # на первого агента.
        cfg = (RestaurantPrintConfig.objects.filter(restaurant=restaurant)
               .order_by("id").first()
               or RestaurantPrintConfig.objects.create(restaurant=restaurant))
    groups = PrinterGroup.objects.filter(restaurant=restaurant).prefetch_related("printers")

    # имена принтеров именно этой точки: в config.json агента должно попасть
    # то устройство, которое стоит рядом с ним
    served = cfg.served_branch_ids()
    printers = {}
    for g in groups:
        active = list(g.printers.filter(is_active=True))
        mine = next((p for p in active if p.branch_id and p.branch_id in served), None)
        shared = next((p for p in active if not p.branch_id), None)
        pick = mine or shared
        printers[g.name] = pick.windows_name if pick else "Имя принтера в Windows"

    server_url = request.build_absolute_uri("/").rstrip("/")

    data = {
        "server_url": server_url,
        "token": cfg.token,
        "poll_interval": 3,
        "heartbeat_interval": 30,
        "printers": printers if printers else {"kitchen": "XPrinter XP-80C"},
    }

    content = _json.dumps(data, ensure_ascii=False, indent=2)
    response = HttpResponse(content, content_type="application/json")
    response["Content-Disposition"] = 'attachment; filename="config.json"'
    return response


@login_required(login_url="dashboard:login")
def restaurant_print_download_agent(request, restaurant_id):
    """Отдаёт актуальный agent.py из printer_agent/."""
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _restaurant_access(request.user, restaurant, "settings"):
        return redirect("dashboard:home")

    from pathlib import Path as _Path
    agent_path = _Path(__file__).resolve().parent / "agent.py"
    try:
        content = agent_path.read_bytes()
    except FileNotFoundError:
        from django.http import HttpResponseServerError
        return HttpResponseServerError("agent.py не найден на сервере")

    response = HttpResponse(content, content_type="text/x-python; charset=utf-8")
    response["Content-Disposition"] = 'attachment; filename="agent.py"'
    return response


# ── CATEGORY PRINTER GROUP ────────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
@require_POST
@login_required(login_url="dashboard:login")
def item_printer_group(request, bci_id):
    """AJAX: назначить группу принтера отдельному блюду (BranchCategoryItem)."""
    from printing.models import PrinterGroup
    bci = get_object_or_404(BranchCategoryItem, id=bci_id)
    if not _has_branch_access(request.user, bci.branch_category.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    group_id = request.POST.get("group_id") or None
    if group_id:
        try:
            group = PrinterGroup.objects.get(
                id=group_id, restaurant=bci.branch_category.branch.restaurant
            )
            bci.printer_group = group
        except PrinterGroup.DoesNotExist:
            return JsonResponse({"ok": False, "error": "Группа не найдена"})
    else:
        bci.printer_group = None

    bci.save(update_fields=["printer_group"])
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def category_printer_group(request, bc_id):
    """AJAX: назначить группу принтера категории."""
    from printing.models import PrinterGroup
    bc = get_object_or_404(BranchCategory, id=bc_id)
    if not _has_branch_access(request.user, bc.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    group_id = request.POST.get("group_id") or None
    if group_id:
        try:
            group = PrinterGroup.objects.get(
                id=group_id, restaurant=bc.branch.restaurant
            )
            bc.printer_group = group
        except PrinterGroup.DoesNotExist:
            return JsonResponse({"ok": False, "error": "Группа не найдена"})
    else:
        bc.printer_group = None

    bc.save(update_fields=["printer_group"])
    return JsonResponse({"ok": True})


# ── BRANCH SETTINGS ──────────────────────────────────────────────────────────

# ── Чат филиала для уведомлений ─────────────────────────────────────────────

def _branch_tg(branch):
    """Основной получатель филиала и описание остальных.

    Записей может быть несколько (группа, личка управляющего). В настройках
    показываем первую группу — её и правят в 99% случаев, — а про остальные
    пишем строкой, чтобы владелец не удивлялся дублям в других чатах.
    """
    from integrations.models import TelegramRecipient
    recs = list(TelegramRecipient.objects.filter(branch=branch).order_by("id"))
    if not recs:
        return None, ""
    main = next((r for r in recs if str(r.chat_id).startswith("-")), recs[0])
    others = [r for r in recs if r.id != main.id]
    extra = ", ".join(f"«{r.title or r.chat_id}»" for r in others)
    return main, extra


def _tg_chat_neighbours(branch, chat_id):
    """Другие филиалы того же заведения с этим же чатом.

    Один чат на несколько филиалов — нормально, сообщения приходят за оба.
    Ненормально другое: одну запись переносят с филиала на филиал, и тогда
    работает только последний сохранённый. Поэтому показываем соседей.
    """
    from integrations.models import TelegramRecipient
    if not chat_id:
        return []
    return [r.branch for r in (TelegramRecipient.objects
            .filter(branch__restaurant=branch.restaurant, chat_id=chat_id)
            .exclude(branch=branch)
            .select_related("branch"))]


def _save_branch_tg(branch, chat_id, thread_id):
    """Сохраняет номер чата из настроек филиала."""
    from integrations.models import TelegramRecipient
    chat_id = (chat_id or "").strip()
    thread = (thread_id or "").strip()
    main, _ = _branch_tg(branch)

    if not chat_id:
        # Поле очистили — выключаем получателя, но не удаляем:
        # вернуть номер обратно проще, чем вспоминать его заново.
        if main:
            main.is_active = False
            main.save(update_fields=["is_active"])
        return

    thread_val = None
    if thread.isdigit():
        thread_val = int(thread)

    if main:
        main.chat_id = chat_id
        main.message_thread_id = thread_val
        main.is_active = True
        main.notify_new_orders = True
        main.save(update_fields=["chat_id", "message_thread_id",
                                 "is_active", "notify_new_orders"])
        return

    TelegramRecipient.objects.create(
        branch=branch, chat_id=chat_id, message_thread_id=thread_val,
        kind="group" if chat_id.startswith("-") else "private",
        title=branch.name_ru, is_active=True, notify_new_orders=True)


@login_required(login_url="dashboard:login")
def branch_edit(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "settings"):
        return redirect("dashboard:home")

    if request.method == "POST":
        def dec(key, default="0"):
            # запятая как разделитель: русская раскладка и локализованный вывод
            # формы дают «1,5», и без замены Decimal на этом падал
            raw = (request.POST.get(key) or default).strip().replace("\xa0", "").replace(" ", "").replace(",", ".")
            try:
                return Decimal(raw)
            except InvalidOperation:
                return Decimal(default)

        def coord(key, limit):
            """Широта/долгота из текстового поля.

            Поле свободное: туда попадают «40,5283», «40.5283, 72.7985»
            и просто ссылка на карту. Раньше строка уходила в DecimalField
            как есть и роняла сохранение всей страницы настроек с 500 —
            причём форма сама подставляла значение с запятой, так что
            достаточно было открыть настройки и нажать «Сохранить».
            Возвращаем (значение, ошибка).
            """
            raw = (request.POST.get(key) or "").strip().replace("\xa0", "").replace(" ", "")
            if not raw:
                return None, None
            raw = raw.replace(",", ".")
            # «40.5283.72.7985» — вставили обе координаты в одно поле
            if raw.count(".") > 1:
                return None, "похоже, в одно поле вставлены обе координаты"
            try:
                value = Decimal(raw)
            except InvalidOperation:
                return None, "это не число"
            if not (-limit <= value <= limit):
                return None, f"значение должно быть от -{limit} до {limit}"
            return value, None

        branch.delivery_enabled          = request.POST.get("delivery_enabled") == "on"
        branch.min_order_amount          = dec("min_order_amount")
        branch.delivery_fee              = dec("delivery_fee")
        branch.delivery_fee_negotiable   = request.POST.get("delivery_fee_negotiable") == "on"
        branch.pos_delivery_fee_enabled  = request.POST.get("pos_delivery_fee_enabled") == "on"
        branch.free_delivery_from        = dec("free_delivery_from")
        branch.is_open_24h         = request.POST.get("is_open_24h") == "on"
        branch.pay_cash_enabled    = request.POST.get("pay_cash_enabled") == "on"
        branch.pay_online_enabled  = request.POST.get("pay_online_enabled") == "on"
        branch.print_on_accept     = request.POST.get("print_on_accept") == "on"
        branch.pos_open_receipt    = request.POST.get("pos_open_receipt") == "on"

        ot = request.POST.get("open_time", "").strip()
        ct = request.POST.get("close_time", "").strip()
        branch.open_time  = ot or None
        branch.close_time = ct or None
        work_days_list = request.POST.getlist("work_days")
        branch.work_days = ",".join(work_days_list)

        branch.external_url = request.POST.get("external_url", "").strip()

        if _can_rename_branch(request.user, branch):
            # пустое русское название оставило бы точку безымянной и в кабинете,
            # и в списке филиалов — такой ввод игнорируем
            name_ru = request.POST.get("name_ru", "").strip()[:200]
            if name_ru:
                branch.name_ru = name_ru
            elif "name_ru" in request.POST:
                messages.error(request, "Название на русском не может быть пустым — оставил прежнее")
            branch.name_ky = request.POST.get("name_ky", branch.name_ky).strip()[:200]
            branch.name_en = request.POST.get("name_en", branch.name_en).strip()[:200]

        # Контакты точки: на этот номер уходит заказ именно этого филиала.
        # Номер приводим к международному виду — на нём держится ссылка
        # WhatsApp, а «0700…» она не понимает.
        for field, limit in (("phone", 50), ("whatsapp", 60)):
            value, err = normalize_phone(request.POST.get(field, ""))
            if err:
                messages.error(request, f"{'Телефон' if field == 'phone' else 'WhatsApp'}: {err}")
            else:
                setattr(branch, field, value[:limit])
        branch.address  = request.POST.get("address", branch.address).strip()[:300]

        # Ссылку на карту обычно копируют из приложения 2ГИС, и там она
        # приходит без схемы — «2gis.kg/osh/firm/...». В href такая строка
        # ведёт на несуществующую страницу самого кабинета, поэтому схему
        # дописываем сами, а совсем непохожее на адрес не сохраняем, чтобы
        # кнопка «Как добраться» не вела в никуда.
        if "map_url" in request.POST:
            link = request.POST.get("map_url", "").strip()[:200]
            if link and "://" not in link:
                link = "https://" + link
            if link:
                try:
                    URLValidator()(link)
                except ValidationError:
                    messages.error(request, "Ссылка на карту не похожа на адрес — "
                                            "не сохранил её. Остальное записано.")
                    link = branch.map_url
            branch.map_url = link

        # Тему оформления меняет только администратор: это платная доп. услуга,
        # и неверный код просто вернул бы филиал на стандартное меню.
        if request.user.is_superuser and "template_slug" in request.POST:
            branch.template_slug = request.POST.get("template_slug", "").strip()

        lat, lat_err = coord("lat", 90)
        lon, lon_err = coord("lon", 180)
        if lat_err or lon_err:
            # координаты не сохраняем, но и всю форму из-за них не теряем:
            # человек правил часы работы, а не карту
            bad = ", ".join(filter(None, [
                f"широта — {lat_err}" if lat_err else "",
                f"долгота — {lon_err}" if lon_err else "",
            ]))
            messages.error(request, f"Координаты не сохранены ({bad}). Остальные настройки записаны.")
        else:
            branch.lat = lat
            branch.lon = lon

        photo = request.FILES.get("promo_photo")
        if photo:
            branch.promo_photo = photo

        cover = request.FILES.get("cover_photo")
        if cover:
            branch.cover_photo = cover

        branch.save()

        # Фирменное блюдо — то, которым филиал представлен на главной
        # Webordo. Пусто — подберётся само по заказам.
        if "signature_item" in request.POST:
            raw = (request.POST.get("signature_item") or "").strip()
            BranchItem.objects.filter(branch=branch, is_signature=True).update(
                is_signature=False)
            if raw:
                BranchItem.objects.filter(branch=branch, id=raw).update(
                    is_signature=True)

        # Чат для уведомлений. У кафе получатели живут отдельной таблицей,
        # но владельцу это знать незачем: в настройках одно поле, которое
        # правит основную запись или создаёт её.
        _save_branch_tg(branch, request.POST.get("tg_chat_id"),
                        request.POST.get("tg_thread_id"))

        c = getattr(branch, "photo_compression", None)
        if c:
            messages.success(
                request,
                f"Настройки сохранены | Фото акции: {c['before_kb']} KB → {c['after_kb']} KB "
                f"(−{c['saved_pct']}%, {c['orig_size']} → {c['new_size']})"
            )
        else:
            messages.success(request, "Настройки филиала сохранены")
        return redirect("dashboard:branch_edit", branch_id=branch.id)

    work_days_list = branch.work_days.split(",") if branch.work_days else ["0","1","2","3","4","5","6"]
    tg_main, tg_extra = _branch_tg(branch)
    tg_same = _tg_chat_neighbours(branch, tg_main.chat_id if tg_main else "")
    # Список для выбора фирменного блюда: только то, что в продаже.
    signature_items = (
        BranchItem.objects
        .filter(branch=branch, is_available=True)
        .select_related("item")
        .order_by("item__name_ru")
    )
    signature_id = next((bi.id for bi in signature_items if bi.is_signature), None)

    return render(request, "dashboard/branch_edit.html", {
        "branch": branch,
        "signature_items": signature_items,
        "signature_id": signature_id,
        "work_days_list": work_days_list,
        "tg_chat_id": tg_main.chat_id if tg_main else "",
        "tg_thread_id": tg_main.message_thread_id if tg_main else "",
        "tg_extra": tg_extra,
        "tg_same": ", ".join(b.name_ru for b in tg_same),
        "can_rename": _can_rename_branch(request.user, branch),
    })


# ── ОТЗЫВЫ ───────────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def branch_reviews(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "orders"):
        return redirect("dashboard:home")

    rows = Review.objects.filter(branch=branch).order_by("-created_at")
    shown = (request.GET.get("show") or "").strip()
    if shown == "hidden":
        rows = rows.filter(is_published=False)
    elif shown == "noreply":
        rows = rows.filter(reply="")

    return render(request, "dashboard/branch_reviews.html", {
        "branch": branch,
        "rows": list(rows[:300]),
        "shown": shown,
        "total":   Review.objects.filter(branch=branch).count(),
        "hidden":  Review.objects.filter(branch=branch, is_published=False).count(),
        "noreply": Review.objects.filter(branch=branch, reply="").count(),
    })


@login_required(login_url="dashboard:login")
def restaurant_reviews(request, restaurant_id):
    """Отзывы по всем филиалам ресторана — чтобы не ходить по каждому отдельно."""
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _has_restaurant_access(request.user, restaurant, "orders"):
        return redirect("dashboard:home")

    branches = list(Branch.objects.filter(restaurant=restaurant).order_by("name_ru"))
    base = Review.objects.filter(branch__restaurant=restaurant).select_related("branch")

    rows = base
    branch_f = (request.GET.get("branch") or "").strip()
    if branch_f.isdigit():
        rows = rows.filter(branch_id=int(branch_f))

    shown = (request.GET.get("show") or "").strip()
    if shown == "hidden":
        rows = rows.filter(is_published=False)
    elif shown == "noreply":
        rows = rows.filter(reply="")

    q = (request.GET.get("q") or "").strip()
    if q:
        rows = rows.filter(Q(text__icontains=q) | Q(nickname__icontains=q) | Q(phone__icontains=q))

    return render(request, "dashboard/restaurant_reviews.html", {
        "restaurant": restaurant,
        "branches": branches,
        "rows": list(rows.order_by("-created_at")[:300]),
        "shown": shown, "branch_f": branch_f, "q": q,
        "total":   base.count(),
        "hidden":  base.filter(is_published=False).count(),
        "noreply": base.filter(reply="").count(),
    })


@require_POST
@login_required(login_url="dashboard:login")
def review_add(request, branch_id):
    """Отзыв, записанный со слов гостя: по телефону, в зале, из мессенджера."""
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "orders"):
        return redirect("dashboard:home")

    text = (request.POST.get("text") or "").strip()
    if not text:
        messages.error(request, "Отзыв без текста не сохранить")
    else:
        Review.objects.create(
            branch=branch,
            nickname=(request.POST.get("nickname") or "").strip()[:60],
            phone=(request.POST.get("phone") or "").strip()[:50],
            text=text[:4000],
            reply=(request.POST.get("reply") or "").strip()[:4000],
            is_published=request.POST.get("is_published") == "on",
        )
        messages.success(request, "Отзыв добавлен")
    return redirect(request.META.get("HTTP_REFERER")
                    or reverse("dashboard:branch_reviews", args=[branch.id]))


@require_POST
@login_required(login_url="dashboard:login")
def review_update(request, review_id):
    """Ответ заведения и показ/скрытие. Текст самого отзыва не трогаем:
    правка чужих слов — это уже не отзыв."""
    review = get_object_or_404(Review, id=review_id)
    if not _has_branch_access(request.user, review.branch, "orders"):
        return redirect("dashboard:home")
    action = request.POST.get("action") or "save"
    if action == "toggle":
        review.is_published = not review.is_published
        review.save(update_fields=["is_published"])
        messages.success(request, "Отзыв скрыт с витрины" if not review.is_published
                                  else "Отзыв снова виден на витрине")
    elif action == "delete":
        review.delete()
        messages.success(request, "Отзыв удалён")
    elif action == "edit":
        # Правка слов гостя — крайний случай: опечатка, мат, чужой номер.
        # Поэтому отдельной кнопкой, а не вместе с ответом.
        text = (request.POST.get("text") or "").strip()
        if text:
            review.text = text[:4000]
        review.nickname = (request.POST.get("nickname") or "").strip()[:60]
        review.phone = (request.POST.get("phone") or "").strip()[:50]
        review.save(update_fields=["text", "nickname", "phone"])
        messages.success(request, "Отзыв изменён")
    else:
        review.reply = (request.POST.get("reply") or "").strip()[:4000]
        review.save(update_fields=["reply"])
        messages.success(request, "Ответ сохранён")
    return redirect(request.META.get("HTTP_REFERER")
                    or reverse("dashboard:branch_reviews", args=[review.branch_id]))


# ── BRANCH MENU (prices + list) ───────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def branch_items(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return redirect("dashboard:home")

    categories = (
        BranchCategory.objects
        .filter(branch=branch, is_active=True)
        .select_related("category")
        .order_by("sort_order", "id")
    )

    from printing.models import PrinterGroup
    printer_groups = list(PrinterGroup.objects.filter(restaurant=branch.restaurant))

    menu = []
    for bc in categories:
        items = (
            BranchCategoryItem.objects
            .filter(branch_category=bc)
            .select_related("branch_item__item", "printer_group")
            .order_by("sort_order", "id")
        )
        menu.append({"category": bc, "items": list(items)})

    return render(request, "dashboard/branch_items.html", {
        "branch": branch,
        "menu": menu,
        "printer_groups": printer_groups,
    })


# ── ADD ITEM ─────────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def item_add(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return redirect("dashboard:home")

    restaurant = branch.restaurant
    categories = (
        BranchCategory.objects
        .filter(branch=branch, is_active=True)
        .select_related("category")
        .order_by("sort_order", "id")
    )

    if request.method == "POST":
        name = request.POST.get("name_ru", "").strip()
        if not name:
            messages.error(request, "Укажите название блюда")
            return redirect("dashboard:item_add", branch_id=branch.id)

        try:
            price = Decimal(request.POST.get("price") or "0")
        except InvalidOperation:
            price = Decimal("0")

        description = request.POST.get("description_ru", "").strip()
        photo = request.FILES.get("photo")

        # Названия блюд уникальны в пределах ресторана, а филиалов у него
        # несколько. Если блюдо уже заведено (пусть и для другой точки) —
        # не плодим второе, а подключаем существующее к этому филиалу.
        # Раньше тут была просто вставка, и повтор названия ронял страницу в 500.
        item = Item.objects.filter(restaurant=restaurant, name_ru=name).first()
        if item and BranchItem.objects.filter(branch=branch, item=item).exists():
            messages.error(
                request,
                f"Блюдо «{name}» уже есть в этом филиале. "
                f"Измените название или отредактируйте существующее.",
            )
            return redirect("dashboard:item_add", branch_id=branch.id)

        if item is None:
            item = Item(restaurant=restaurant, name_ru=name)
        item.name_ky = request.POST.get("name_ky", "").strip()
        item.name_en = request.POST.get("name_en", "").strip()
        item.description_ru = description
        item.description_ky = request.POST.get("description_ky", "").strip()
        item.description_en = request.POST.get("description_en", "").strip()
        item.base_price = price
        item.calories = _int_or_none(request.POST.get("calories"))
        item.protein = _decimal_or_none(request.POST.get("protein"))
        item.fat = _decimal_or_none(request.POST.get("fat"))
        item.carbs = _decimal_or_none(request.POST.get("carbs"))
        if photo:
            item.photo = photo
        item.save()

        # создаём BranchItem
        bi = BranchItem.objects.create(
            branch=branch,
            item=item,
            price=price,
            is_available=True,
        )

        # привязываем к категории если выбрана
        branch_cat_id = request.POST.get("branch_category_id")

        # создание новой категории inline
        if branch_cat_id == "__new__":
            new_cat_ru = request.POST.get("new_cat_ru", "").strip()
            if new_cat_ru:
                # Ищем или создаём глобальную Category в MenuSet ресторана
                menu_set = MenuSet.objects.filter(restaurant=restaurant).first()
                if not menu_set:
                    menu_set = MenuSet.objects.create(restaurant=restaurant, name="Меню")
                # Привязываем MenuSet к филиалу если ещё не привязан
                BranchMenuSet.objects.get_or_create(branch=branch, menu_set=menu_set)
                cat, _ = Category.objects.get_or_create(
                    menu_set=menu_set,
                    name_ru=new_cat_ru,
                    defaults={
                        "name_ky": request.POST.get("new_cat_ky", "").strip() or new_cat_ru,
                        "name_en": request.POST.get("new_cat_en", "").strip() or new_cat_ru,
                    },
                )
                max_order = BranchCategory.objects.filter(branch=branch).aggregate(m=Max("sort_order"))["m"] or 0
                bc, _ = BranchCategory.objects.get_or_create(
                    branch=branch,
                    category=cat,
                    defaults={"sort_order": max_order + 1, "is_active": True},
                )
                BranchCategoryItem.objects.get_or_create(
                    branch_category=bc, branch_item=bi, defaults={"sort_order": 0}
                )
                ItemCategory.objects.get_or_create(item=item, category=cat, defaults={"sort_order": 0})
            else:
                ensure_links_for_branch_item(bi)

        elif branch_cat_id:
            try:
                bc = BranchCategory.objects.get(id=branch_cat_id, branch=branch)
                ItemCategory.objects.get_or_create(
                    item=item, category=bc.category, defaults={"sort_order": 0}
                )
                BranchCategoryItem.objects.get_or_create(
                    branch_category=bc, branch_item=bi, defaults={"sort_order": 0}
                )
            except BranchCategory.DoesNotExist:
                pass
        else:
            ensure_links_for_branch_item(bi)

        messages.success(request, f"Блюдо «{name}» добавлено")
        return redirect("dashboard:branch_items", branch_id=branch.id)

    return render(request, "dashboard/item_add.html", {
        "branch": branch,
        "categories": categories,
    })


# ── EDIT ITEM ─────────────────────────────────────────────────────────────────



# ── Размеры блюда ───────────────────────────────────────────────────────────

def _save_item_sizes(request, bi):
    """Сохраняет таблицу размеров блюда из формы настроек.

    Строки приходят тремя списками одинаковой длины: id (пусто — новая),
    название и цена. Строка с пустым названием считается удалённой — так
    «убрать размер» не требует отдельной кнопки подтверждения.
    """
    from catalog.models import BranchItemSize

    ids = request.POST.getlist("size_id")
    names = request.POST.getlist("size_name")
    prices = request.POST.getlist("size_price")
    factors = request.POST.getlist("size_factor")
    if not names:
        return

    default_raw = (request.POST.get("size_default") or "").strip()
    keep = []
    for idx, (raw_id, name, price) in enumerate(zip(ids, names, prices)):
        name = (name or "").strip()[:60]
        if not name:
            continue
        try:
            value = Decimal((price or "0").replace(",", "."))
        except InvalidOperation:
            value = Decimal("0")
        # Множитель расхода по техкарте: пусто или мусор — считаем за 1,
        # то есть «как в техкарте», это безопасное значение.
        raw_factor = factors[idx] if idx < len(factors) else "1"
        try:
            factor = Decimal((raw_factor or "1").replace(",", "."))
        except InvalidOperation:
            factor = Decimal("1")
        if factor <= 0:
            factor = Decimal("1")
        is_default = (default_raw == str(idx))

        size = None
        if raw_id.isdigit():
            size = BranchItemSize.objects.filter(id=int(raw_id), branch_item=bi).first()
        if size:
            size.name, size.price = name, value
            size.tc_factor = factor
            size.is_default = is_default
            size.sort_order = idx
            size.is_active = True
            size.save(update_fields=["name", "price", "tc_factor", "is_default",
                                     "sort_order", "is_active", "updated_at"])
        else:
            size = BranchItemSize.objects.create(
                branch_item=bi, name=name, price=value, tc_factor=factor,
                is_default=is_default, sort_order=idx)
        keep.append(size.id)

    # Размеры, которых в форме не осталось, удаляем: заказы хранят название
    # размера строкой, поэтому история от этого не портится.
    bi.sizes.exclude(id__in=keep).delete()

    # Ни один не помечен — пусть по умолчанию будет первый, иначе на сайте
    # выбор был бы случайным.
    if keep and not bi.sizes.filter(is_default=True).exists():
        first = bi.sizes.order_by("sort_order", "id").first()
        first.is_default = True
        first.save(update_fields=["is_default"])

@login_required(login_url="dashboard:login")
def item_edit(request, branch_item_id):
    bi = get_object_or_404(BranchItem, id=branch_item_id)
    if not _has_branch_access(request.user, bi.branch, "menu"):
        return redirect("dashboard:home")

    item = bi.item
    branch = bi.branch

    current_bci = bi.categories_in_branch.select_related("branch_category").first()
    current_cat_id = current_bci.branch_category_id if current_bci else None

    # Текущая категория блюда должна попасть в список выбора, даже если она
    # скрыта (is_active=False) — иначе <select> не сможет показать её выбранной,
    # по умолчанию откатится на «Без категории», и ЛЮБОЕ сохранение формы
    # (хоть просто ради скидки) тихо отвяжет блюдо от категории и уберёт его
    # из меню доставки/самовывоза.
    branch_categories = (
        BranchCategory.objects
        .filter(branch=branch)
        .filter(Q(is_active=True) | Q(id=current_cat_id))
        .select_related("category")
        .order_by("sort_order", "id")
    )

    if request.method == "POST":
        name = request.POST.get("name_ru", "").strip()
        if name and name != item.name_ru:
            # имя занято другим блюдом ресторана — иначе сохранение упало бы в 500
            if Item.objects.filter(restaurant=item.restaurant, name_ru=name).exclude(id=item.id).exists():
                messages.error(request, f"Блюдо «{name}» уже есть в меню. Выберите другое название.")
                return redirect("dashboard:item_edit", branch_item_id=bi.id)
            item.name_ru = name
        item.name_ky = request.POST.get("name_ky", "").strip()
        item.name_en = request.POST.get("name_en", "").strip()
        item.description_ru = request.POST.get("description_ru", "").strip()
        item.description_ky = request.POST.get("description_ky", "").strip()
        item.description_en = request.POST.get("description_en", "").strip()
        item.calories = _int_or_none(request.POST.get("calories"))
        item.protein = _decimal_or_none(request.POST.get("protein"))
        item.fat = _decimal_or_none(request.POST.get("fat"))
        item.carbs = _decimal_or_none(request.POST.get("carbs"))

        try:
            bi.price = Decimal(request.POST.get("price") or "0")
        except InvalidOperation:
            pass

        old_price_raw = (request.POST.get("old_price") or "").strip()
        if old_price_raw:
            try:
                bi.old_price = Decimal(old_price_raw)
            except InvalidOperation:
                pass
        else:
            bi.old_price = None
        bi.promo_label = request.POST.get("promo_label", "").strip()[:20]
        bi.label = request.POST.get("label", "").strip()[:20]
        bi.is_signature = request.POST.get("is_signature") == "on"

        bi.is_available = request.POST.get("is_available") == "on"
        # «Только в зале» — блюдо скрыто из онлайн-меню (доставка/самовывоз),
        # но доступно по QR за столом и в кассе
        bi.delivery_available = request.POST.get("dine_in_only") != "on"

        photo = request.FILES.get("photo")
        if photo:
            item.photo = photo

        # Часы подачи блюда: пусто — подаём весь день
        bi.available_from = _time_or_none(request.POST.get("available_from"))
        bi.available_to = _time_or_none(request.POST.get("available_to"))

        item.save()
        bi.save(update_fields=["price", "old_price", "promo_label", "label",
                               "is_signature", "is_available", "delivery_available",
                               "available_from", "available_to", "updated_at"])

        # Фирменное блюдо у филиала одно: иначе непонятно, чем заведение
        # представлено на главной.
        if bi.is_signature:
            BranchItem.objects.filter(branch=branch, is_signature=True).exclude(
                id=bi.id).update(is_signature=False)

        # Update category assignment
        new_cat_id = request.POST.get("branch_category_id", "").strip()
        if new_cat_id:
            try:
                new_bc = BranchCategory.objects.get(id=int(new_cat_id), branch=branch)
                # Remove from all other categories in this branch, assign to new one
                bi.categories_in_branch.exclude(branch_category=new_bc).delete()
                BranchCategoryItem.objects.get_or_create(branch_category=new_bc, branch_item=bi)
            except (BranchCategory.DoesNotExist, ValueError):
                pass
        else:
            # "Без категории" — remove all category assignments
            bi.categories_in_branch.all().delete()

        _save_item_sizes(request, bi)

        messages.success(request, "Блюдо обновлено")
        return redirect("dashboard:branch_items", branch_id=bi.branch_id)

    return render(request, "dashboard/item_edit.html", {
        "bi": bi,
        "item": item,
        "branch_categories": branch_categories,
        "current_cat_id": current_cat_id,
        "sizes": list(bi.sizes.all()),
    })


# ── AJAX: update price ────────────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def update_item_price(request, branch_item_id):
    bi = get_object_or_404(BranchItem, id=branch_item_id)
    if not _has_branch_access(request.user, bi.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    try:
        price = Decimal(request.POST.get("price", ""))
        if price < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректная цена"})

    bi.price = price
    bi.save(update_fields=["price", "updated_at"])
    return JsonResponse({"ok": True, "price": str(bi.price)})


# ── AJAX: toggle availability ─────────────────────────────────────────────────

@require_POST
@login_required(login_url="dashboard:login")
def toggle_item(request, branch_item_id):
    bi = get_object_or_404(BranchItem, id=branch_item_id)
    if not _has_branch_access(request.user, bi.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    bi.is_available = not bi.is_available
    bi.save(update_fields=["is_available", "updated_at"])
    return JsonResponse({"ok": True, "is_available": bi.is_available})


# ── PROMO CODES ───────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def promo_list(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "settings"):
        return redirect("dashboard:home")

    if request.method == "POST":
        code = request.POST.get("code", "").strip().upper()
        discount_type = request.POST.get("discount_type", "")
        discount_value = Decimal(request.POST.get("discount_value") or "0")
        valid_until = request.POST.get("valid_until") or None
        max_uses = int(request.POST.get("max_uses") or 0)

        if not code:
            messages.error(request, "Введите промокод")
        elif PromoCode.objects.filter(branch=branch, code=code).exists():
            messages.error(request, f"Промокод «{code}» уже существует")
        else:
            PromoCode.objects.create(
                branch=branch,
                code=code,
                discount_type=discount_type,
                discount_value=discount_value,
                valid_until=valid_until,
                max_uses=max_uses,
                is_active=True,
            )
            messages.success(request, f"Промокод «{code}» создан")
        return redirect("dashboard:promo_list", branch_id=branch.id)

    promos = PromoCode.objects.filter(branch=branch).order_by("-created_at")
    today = timezone.localdate()
    return render(request, "dashboard/promo_list.html", {
        "branch": branch,
        "promos": promos,
        "today": today,
        "discount_types": PromoCode.DiscountType.choices,
    })


@require_POST
@login_required(login_url="dashboard:login")
def promo_toggle(request, promo_id):
    promo = get_object_or_404(PromoCode, id=promo_id)
    if not _has_branch_access(request.user, promo.branch, "settings"):
        return redirect("dashboard:home")
    promo.is_active = not promo.is_active
    promo.save(update_fields=["is_active", "updated_at"])
    return redirect("dashboard:promo_list", branch_id=promo.branch_id)


@require_POST
@login_required(login_url="dashboard:login")
def promo_delete(request, promo_id):
    promo = get_object_or_404(PromoCode, id=promo_id)
    if not _has_branch_access(request.user, promo.branch, "settings"):
        return redirect("dashboard:home")
    promo.delete()
    messages.success(request, "Промокод удалён")
    return redirect("dashboard:promo_list", branch_id=promo.branch_id)



# ── ANALYTICS ────────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def analytics(request):
    from orders.models import Order
    from shops.models import StoreOrder, StoreMembership
    from pharmacy.models import PharmacyOrder, PharmacyMembership
    from hotels.models import HotelBooking, HotelMembership
    from barbershop.models import Appointment as BarberAppointment, BarbershopMembership
    from karaoke.models import KaraokeBooking, KaraokeMembership
    from simracing.models import SimRacingAppointment, SimRacingMembership
    from printshop.models import PrintOrder, PrintMembership
    from realestate.models import RealtyMembership
    from agency.models import AgencyMembership
    from django.db.models import Sum

    user     = request.user
    is_super = user.is_superuser

    now = timezone.now()
    period = request.GET.get("period", "30")
    try:
        days = int(period)
    except ValueError:
        days = 30
    days = max(1, min(days, 365))
    since = now - timedelta(days=days)

    # ── ID организаций пользователя ───────────────────────────────────────────
    if is_super:
        my_restaurant_ids = my_hotel_ids = my_store_ids = my_pharmacy_ids = None
        my_barber_ids = my_karaoke_ids = my_simracing_ids = my_printshop_ids = None
        my_realty_ids = my_agency_ids = None
    else:
        my_restaurant_ids = sorted(access.restaurant_ids_with(user, "reports") or [])
        my_hotel_ids      = list(HotelMembership.objects.filter(user=user).values_list("hotel_id", flat=True))
        my_store_ids      = list(StoreMembership.objects.filter(user=user).values_list("store_id", flat=True))
        my_pharmacy_ids   = list(PharmacyMembership.objects.filter(user=user).values_list("pharmacy_id", flat=True))
        my_barber_ids     = list(BarbershopMembership.objects.filter(user=user).values_list("barbershop_id", flat=True))
        my_karaoke_ids    = list(KaraokeMembership.objects.filter(user=user).values_list("venue_id", flat=True))
        my_simracing_ids  = list(SimRacingMembership.objects.filter(user=user).values_list("venue_id", flat=True))
        my_printshop_ids  = list(PrintMembership.objects.filter(user=user).values_list("center_id", flat=True))
        my_realty_ids     = list(RealtyMembership.objects.filter(user=user).values_list("agency_id", flat=True))
        my_agency_ids     = list(AgencyMembership.objects.filter(user=user).values_list("agency_id", flat=True))

    # ── Посещаемость ──────────────────────────────────────────────────────────
    pv_qs = PageView.objects.filter(timestamp__gte=since)

    allowed_sections = None
    if not is_super:
        allowed_sections = set()
        if my_restaurant_ids: allowed_sections.add("restaurant")
        if my_hotel_ids:      allowed_sections.add("hotels")
        if my_store_ids:      allowed_sections.add("shops")
        if my_pharmacy_ids:   allowed_sections.add("pharmacy")
        if my_barber_ids:     allowed_sections.add("barbershop")
        if my_karaoke_ids:    allowed_sections.add("karaoke")
        if my_simracing_ids:  allowed_sections.add("simracing")
        if my_printshop_ids:  allowed_sections.add("printshop")
        if my_realty_ids:     allowed_sections.add("realty")
        if my_agency_ids:     allowed_sections.add("agency")
        if allowed_sections:
            pv_qs = pv_qs.filter(section__in=allowed_sections)

    by_section = (
        pv_qs.values("section")
             .annotate(total=Count("id"), unique=Count("ip_hash", distinct=True))
             .order_by("-total")
    )
    section_labels = dict(PageView.SECTION_CHOICES)
    sections_data = [
        {
            "section": row["section"],
            "label": section_labels.get(row["section"], row["section"]),
            "total": row["total"],
            "unique": row["unique"],
        }
        for row in by_section
    ]
    total_views  = pv_qs.count()
    total_unique = pv_qs.values("ip_hash").distinct().count()

    chart_days  = min(days, 60)
    chart_since = now - timedelta(days=chart_days)
    daily_qs = (
        PageView.objects
        .filter(timestamp__gte=chart_since)
        .extra(select={"day": "DATE(timestamp)"})
        .values("day")
        .annotate(cnt=Count("id"))
        .order_by("day")
    )
    if not is_super and allowed_sections:
        daily_qs = daily_qs.filter(section__in=allowed_sections)
    daily_labels = [str(r["day"]) for r in daily_qs]
    daily_values = [r["cnt"] for r in daily_qs]

    # ── Базовые queryset-ы заказов / записей (уже отфильтрованы по доступу) ───
    def _scope(model, field, ids):
        return model.objects.all() if is_super else model.objects.filter(**{f"{field}__in": ids or []})

    rest_qs   = _scope(Order,                "branch__restaurant_id", my_restaurant_ids)
    shop_qs   = _scope(StoreOrder,           "branch__store_id",      my_store_ids)
    ph_qs     = _scope(PharmacyOrder,        "branch__pharmacy_id",   my_pharmacy_ids)
    hotel_qs  = _scope(HotelBooking,         "branch__hotel_id",      my_hotel_ids)
    barber_qs = _scope(BarberAppointment,    "barbershop_id",         my_barber_ids)
    krk_qs    = _scope(KaraokeBooking,       "venue_id",              my_karaoke_ids)
    sim_qs    = _scope(SimRacingAppointment, "venue_id",              my_simracing_ids)
    print_qs  = _scope(PrintOrder,           "branch__center_id",     my_printshop_ids)

    def _agg(qs, name_field, revenue_field, period_since):
        ann = {"cnt": Count("id")}
        if revenue_field:
            ann["revenue"] = Sum(revenue_field)
        rows_all = list(qs.values(name_field).annotate(**ann).order_by("-cnt"))
        total_all    = qs.count()
        total_period = qs.filter(created_at__gte=period_since).count()
        norm = [
            {"name": r[name_field] or "—", "cnt": r["cnt"], "revenue": r.get("revenue") or 0}
            for r in rows_all
        ]
        return norm, total_all, total_period

    rest_rows,   rest_ta,   rest_tp   = _agg(rest_qs,   "branch__restaurant__name_ru",  "total_amount",   since)
    shop_rows,   shop_ta,   shop_tp   = _agg(shop_qs,   "branch__store__name_ru",       "total",          since)
    ph_rows,     ph_ta,     ph_tp     = _agg(ph_qs,     "branch__pharmacy__name_ru",    "total_amount",   since)
    hotel_rows,  hotel_ta,  hotel_tp  = _agg(hotel_qs,  "branch__hotel__name_ru",       "total",          since)
    barber_rows, barber_ta, barber_tp = _agg(barber_qs, "barbershop__name",             "price_snapshot", since)
    krk_rows,    krk_ta,    krk_tp    = _agg(krk_qs,    "venue__name",                  None,             since)
    sim_rows,    sim_ta,    sim_tp    = _agg(sim_qs,    "venue__name",                  "total_price",    since)
    print_rows,  print_ta,  print_tp  = _agg(print_qs,  "branch__center__name_ru",      "total",          since)

    grand_period = rest_tp + shop_tp + ph_tp + hotel_tp + barber_tp + krk_tp + sim_tp + print_tp
    grand_all    = rest_ta + shop_ta + ph_ta + hotel_ta + barber_ta + krk_ta + sim_ta + print_ta

    all_order_sections = [
        {"icon": "🍽",  "label": "Рестораны",  "total_period": rest_tp,   "total_all": rest_ta,   "rows_all": rest_rows},
        {"icon": "🏪",  "label": "Магазины",   "total_period": shop_tp,   "total_all": shop_ta,   "rows_all": shop_rows},
        {"icon": "💊",  "label": "Аптеки",     "total_period": ph_tp,     "total_all": ph_ta,     "rows_all": ph_rows},
        {"icon": "🏨",  "label": "Отели",      "total_period": hotel_tp,  "total_all": hotel_ta,  "rows_all": hotel_rows},
        {"icon": "✂️",  "label": "Барбершопы", "total_period": barber_tp, "total_all": barber_ta, "rows_all": barber_rows},
        {"icon": "🎤",  "label": "Караоке",    "total_period": krk_tp,    "total_all": krk_ta,    "rows_all": krk_rows},
        {"icon": "🏎️",  "label": "Картинг", "total_period": sim_tp,    "total_all": sim_ta,    "rows_all": sim_rows},
        {"icon": "🖨️",  "label": "Полиграфия", "total_period": print_tp,  "total_all": print_ta,  "rows_all": print_rows},
    ]

    # Обычный пользователь видит только разделы, к которым у него есть доступ и данные
    if not is_super:
        order_sections = [s for s in all_order_sections if s["total_all"] > 0]
    else:
        order_sections = all_order_sections

    return render(request, "dashboard/analytics.html", {
        "period": days,
        "is_super": is_super,
        "sections_data": sections_data,
        "total_views": total_views,
        "total_unique": total_unique,
        "daily_labels": daily_labels,
        "daily_values": daily_values,
        "order_sections": order_sections,
        "grand_period": grand_period,
        "grand_all": grand_all,
    })


# ── БАЗА КЛИЕНТОВ ────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def clients(request):
    """Единая база клиентов по всем бизнесам пользователя. Суперадмин — все клиенты."""
    import re
    from django.db.models import Q, F, Func, Value
    from orders.models import Order
    from shops.models import StoreOrder, StoreMembership
    from pharmacy.models import PharmacyOrder, PharmacyMembership
    from hotels.models import HotelBooking, HotelMembership
    from barbershop.models import Appointment as BarberAppointment, BarbershopMembership
    from karaoke.models import KaraokeBooking, KaraokeMembership
    from simracing.models import SimRacingAppointment, SimRacingMembership
    from printshop.models import PrintOrder, PrintMembership

    user = request.user
    is_super = user.is_superuser
    q = (request.GET.get("q") or "").strip()
    digits = re.sub(r"\D", "", q)
    # локальный номер (последние 9 цифр) — чтобы «+996 700…», «0700…», «700…» совпадали
    phone_tail = digits[-9:] if len(digits) >= 9 else digits

    if is_super:
        ids = {}
    else:
        ids = {
            "rest":   sorted(access.restaurant_ids_with(user, "reports") or []),
            "shop":   list(StoreMembership.objects.filter(user=user).values_list("store_id", flat=True)),
            "ph":     list(PharmacyMembership.objects.filter(user=user).values_list("pharmacy_id", flat=True)),
            "hotel":  list(HotelMembership.objects.filter(user=user).values_list("hotel_id", flat=True)),
            "barber": list(BarbershopMembership.objects.filter(user=user).values_list("barbershop_id", flat=True)),
            "krk":    list(KaraokeMembership.objects.filter(user=user).values_list("venue_id", flat=True)),
            "sim":    list(SimRacingMembership.objects.filter(user=user).values_list("venue_id", flat=True)),
            "print":  list(PrintMembership.objects.filter(user=user).values_list("center_id", flat=True)),
        }

    #  key,      label,        icon, Model,               scope_field,             name,            phone,            amount,           org_name
    SOURCES = [
        ("rest",  "Ресторан",   "🍽",  Order,               "branch__restaurant_id", "customer_name", "customer_phone", "total_amount",   "branch__restaurant__name_ru"),
        ("shop",  "Магазин",    "🏪",  StoreOrder,          "branch__store_id",      "name",          "phone",          "total",          "branch__store__name_ru"),
        ("ph",    "Аптека",     "💊",  PharmacyOrder,       "branch__pharmacy_id",   "customer_name", "customer_phone", "total_amount",   "branch__pharmacy__name_ru"),
        ("hotel", "Отель",      "🏨",  HotelBooking,        "branch__hotel_id",      "customer_name", "customer_phone", "total",          "branch__hotel__name_ru"),
        ("barber","Барбершоп",  "✂️",  BarberAppointment,   "barbershop_id",         "customer_name", "customer_phone", "price_snapshot", "barbershop__name"),
        ("krk",   "Караоке",    "🎤",  KaraokeBooking,      "venue_id",              "customer_name", "customer_phone", None,             "venue__name"),
        ("sim",   "Картинг", "🏎️",  SimRacingAppointment,"venue_id",              "customer_name", "customer_phone", "total_price",    "venue__name"),
        ("print", "Полиграфия", "🖨️",  PrintOrder,          "branch__center_id",     "name",          "phone",          "total",          "branch__center__name_ru"),
    ]

    cap = 400 if q else 120
    cmap = {}
    for key, label, icon, Model, scope_field, nf, pf, af, orgf in SOURCES:
        if not is_super and not ids.get(key):
            continue
        qs = Model.objects.all() if is_super else Model.objects.filter(**{f"{scope_field}__in": ids[key]})
        if q:
            if len(digits) >= 3:
                # сравниваем только цифры телефона — чтобы «+996 700…», «0700…», «700…» находились одинаково
                qs = qs.annotate(_pd=Func(F(pf), Value(r"[^0-9]"), Value(""), Value("g"),
                                          function="regexp_replace"))
                qs = qs.filter(Q(**{f"{nf}__icontains": q}) | Q(_pd__icontains=phone_tail))
            else:
                qs = qs.filter(Q(**{f"{nf}__icontains": q}) | Q(**{f"{pf}__icontains": q}))
        vals = [nf, pf, "created_at", orgf, "id", "status"]
        if af:
            vals.append(af)
        for r in qs.order_by("-created_at").values(*vals)[:cap]:
            name  = (r.get(nf) or "").strip()
            phone = (r.get(pf) or "").strip()
            pdig  = re.sub(r"\D", "", phone)[-9:]
            gkey  = pdig or ("n:" + name.lower())
            if not name and not pdig:
                continue
            c = cmap.setdefault(gkey, {"phone": "", "names": set(), "orgs": set(),
                                       "count": 0, "sum": 0.0, "last": None, "records": []})
            if name:
                c["names"].add(name)
            if phone and not c["phone"]:
                c["phone"] = phone
            org = r.get(orgf) or "—"
            c["orgs"].add(f"{icon} {org}")
            amt = float(r.get(af) or 0) if af else 0.0
            c["count"] += 1
            c["sum"]   += amt
            dt = r.get("created_at")
            if dt and (c["last"] is None or dt > c["last"]):
                c["last"] = dt
            c["records"].append({"biz": label, "icon": icon, "org": org,
                                 "date": dt, "amount": amt, "status": r.get("status") or ""})

    def _ts(d):
        return d.timestamp() if d else 0

    clients_list = []
    for gkey, c in cmap.items():
        c["records"].sort(key=lambda x: _ts(x["date"]), reverse=True)
        clients_list.append({
            "phone":   c["phone"] or "—",
            "name":    " / ".join(sorted(c["names"])[:3]) or "Без имени",
            "orgs":    sorted(c["orgs"]),
            "count":   c["count"],
            "sum":     c["sum"],
            "last":    c["last"],
            "records": c["records"][:60],
        })
    clients_list.sort(key=lambda x: _ts(x["last"]), reverse=True)

    return render(request, "dashboard/clients.html", {
        "q": q,
        "is_super": is_super,
        "clients": clients_list[:100],
        "total_found": len(clients_list),
    })


# ── ORDERS ANALYTICS ─────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def orders_analytics(request):
    from orders.models import Order, OrderItem
    from django.db.models import Sum, Count
    from django.utils import timezone
    from datetime import timedelta, date

    user     = request.user
    is_super = user.is_superuser

    # ── фильтры ──────────────────────────────────────────────────────────────
    period = request.GET.get("period", "30")
    try:
        days = int(period)
    except ValueError:
        days = 30
    days = max(1, min(days, 365))

    now   = timezone.now()
    since = now - timedelta(days=days)

    # ── доступные рестораны ───────────────────────────────────────────────────
    if is_super:
        restaurants = Restaurant.objects.filter(branches__orders__isnull=False).distinct().order_by("name_ru")
        restaurant_id = request.GET.get("restaurant")
        if restaurant_id and restaurant_id.isdigit():
            order_qs = Order.objects.filter(branch__restaurant_id=int(restaurant_id))
        else:
            order_qs = Order.objects.all()
            restaurant_id = None
    else:
        my_ids = sorted(access.restaurant_ids_with(user, "reports") or [])
        restaurants = Restaurant.objects.filter(id__in=my_ids).order_by("name_ru")
        order_qs    = Order.objects.filter(branch__restaurant_id__in=my_ids)
        restaurant_id = None

    # ── применяем фильтр по периоду ───────────────────────────────────────────
    order_qs_period = order_qs.filter(created_at__gte=since)

    # ── разделение: доставка / в заведении ───────────────────────────────────
    delivery_count = order_qs_period.filter(type=Order.Type.DELIVERY).count()
    inplace_count  = order_qs_period.exclude(type=Order.Type.DELIVERY).count()

    otype = request.GET.get("otype", "all")
    if otype == "delivery":
        order_qs_period = order_qs_period.filter(type=Order.Type.DELIVERY)
    elif otype == "inplace":
        order_qs_period = order_qs_period.exclude(type=Order.Type.DELIVERY)
    else:
        otype = "all"

    # ── KPI ──────────────────────────────────────────────────────────────────
    total_orders  = order_qs_period.count()
    # Выручка — только стоимость блюд (без доставки)
    total_revenue = (
        OrderItem.objects
        .filter(order__in=order_qs_period)
        .aggregate(s=Sum("line_total"))["s"] or 0
    )
    total_items   = (
        OrderItem.objects
        .filter(order__in=order_qs_period)
        .aggregate(s=Sum("qty"))["s"] or 0
    )

    # ── топ блюд за период ────────────────────────────────────────────────────
    top_items = (
        OrderItem.objects
        .filter(order__in=order_qs_period)
        .values("item__name_ru")
        .annotate(qty_total=Sum("qty"), order_count=Count("order", distinct=True))
        .order_by("-qty_total")[:30]
    )

    # ── динамика по дням ──────────────────────────────────────────────────────
    chart_days  = min(days, 60)
    chart_since = now - timedelta(days=chart_days)
    chart_qs = order_qs.filter(created_at__gte=chart_since)
    if otype == "delivery":
        chart_qs = chart_qs.filter(type=Order.Type.DELIVERY)
    elif otype == "inplace":
        chart_qs = chart_qs.exclude(type=Order.Type.DELIVERY)
    daily_qs = (
        chart_qs
        .extra(select={"day": 'DATE("orders_order"."created_at")'})
        .values("day")
        .annotate(cnt=Count("id", distinct=True), revenue=Sum("items__line_total"))
        .order_by("day")
    )
    chart_labels  = [str(r["day"]) for r in daily_qs]
    chart_orders  = [r["cnt"] for r in daily_qs]
    chart_revenue = [float(r["revenue"] or 0) for r in daily_qs]

    # ── список всех заказов (пагинация) ───────────────────────────────────────
    from django.core.paginator import Paginator

    orders_list = (
        order_qs_period
        .select_related("branch", "branch__restaurant")
        .prefetch_related("items__item")
        .annotate(items_total=Sum("items__line_total"))
        .order_by("-created_at")
    )
    paginator = Paginator(orders_list, 30)
    page_num  = request.GET.get("page", 1)
    page_obj  = paginator.get_page(page_num)

    return render(request, "dashboard/orders.html", {
        "period":        days,
        "is_super":      is_super,
        "restaurants":   restaurants,
        "restaurant_id": restaurant_id,
        "total_orders":  total_orders,
        "total_revenue": total_revenue,
        "total_items":   total_items,
        "top_items":     list(top_items),
        "chart_labels":  chart_labels,
        "chart_orders":  chart_orders,
        "chart_revenue": chart_revenue,
        "page_obj":      page_obj,
        "otype":          otype,
        "delivery_count": delivery_count,
        "inplace_count":  inplace_count,
    })


# ── CATEGORIES ────────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def branch_categories(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return redirect("dashboard:home")

    active_bcs = list(
        BranchCategory.objects
        .filter(branch=branch)
        .select_related("category__menu_set", "printer_group")
        .order_by("sort_order", "id")
    )
    added_cat_ids = {bc.category_id for bc in active_bcs}

    all_cats = (
        Category.objects
        .filter(menu_set__restaurant=branch.restaurant)
        .select_related("menu_set")
        .order_by("menu_set__name", "name_ru")
    )
    available_cats = [c for c in all_cats if c.id not in added_cat_ids]

    from printing.models import PrinterGroup
    printer_groups = list(PrinterGroup.objects.filter(restaurant=branch.restaurant))

    return render(request, "dashboard/branch_categories.html", {
        "branch": branch,
        "categories": active_bcs,
        "available_cats": available_cats,
        "printer_groups": printer_groups,
    })


def _time_or_none(raw):
    """«08:00» → time(8, 0); пусто или мусор → None (подаём весь день)."""
    from django.utils.dateparse import parse_time
    try:
        return parse_time((raw or "").strip()) or None
    except ValueError:
        return None


@require_POST
@login_required(login_url="dashboard:login")
def category_hours(request, bc_id):
    """Часы подачи раздела: «завтраки до 11:00»."""
    bc = get_object_or_404(BranchCategory, id=bc_id)
    if not _has_branch_access(request.user, bc.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    bc.available_from = _time_or_none(request.POST.get("available_from"))
    bc.available_to = _time_or_none(request.POST.get("available_to"))
    bc.save(update_fields=["available_from", "available_to", "updated_at"])
    return JsonResponse({"ok": True, "text": bc.serving_window_text})


@require_POST
@login_required(login_url="dashboard:login")
def category_add(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    category_id = request.POST.get("category_id")
    try:
        cat = Category.objects.select_related("menu_set").get(
            id=category_id, menu_set__restaurant=branch.restaurant
        )
        max_order = BranchCategory.objects.filter(branch=branch).aggregate(
            m=Max("sort_order")
        )["m"] or 0
        bc, created = BranchCategory.objects.get_or_create(
            branch=branch,
            category=cat,
            defaults={"sort_order": max_order + 10, "is_active": True},
        )
        return JsonResponse({
            "ok": True,
            "bc_id": bc.id,
            "cat_id": cat.id,
            "name": cat.name_ru,
            "menu_set": cat.menu_set.name,
            "sort_order": bc.sort_order,
            "is_active": bc.is_active,
        })
    except Category.DoesNotExist:
        return JsonResponse({"ok": False, "error": "Категория не найдена"})


@require_POST
@login_required(login_url="dashboard:login")
def category_create(request, branch_id):
    """Create a brand-new Category for the restaurant and add it to the branch."""
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return JsonResponse({"ok": False}, status=403)

    name_ru = request.POST.get("name_ru", "").strip()
    if not name_ru:
        return JsonResponse({"ok": False, "error": "Введите название категории"})

    name_ky = request.POST.get("name_ky", "").strip()
    name_en = request.POST.get("name_en", "").strip()

    menu_set = (
        MenuSet.objects.filter(restaurant=branch.restaurant, is_active=True)
        .order_by("id")
        .first()
    )
    if not menu_set:
        return JsonResponse({"ok": False, "error": "У ресторана нет ни одного меню-сета"})

    cat = Category.objects.create(
        menu_set=menu_set,
        name_ru=name_ru,
        name_ky=name_ky,
        name_en=name_en,
    )

    max_order = BranchCategory.objects.filter(branch=branch).aggregate(m=Max("sort_order"))["m"] or 0
    bc = BranchCategory.objects.create(
        branch=branch,
        category=cat,
        sort_order=max_order + 10,
        is_active=True,
    )

    return JsonResponse({
        "ok": True,
        "bc_id": bc.id,
        "cat_id": cat.id,
        "name": cat.name_ru,
        "menu_set": menu_set.name,
        "sort_order": bc.sort_order,
    })


@require_POST
@login_required(login_url="dashboard:login")
def category_edit(request, cat_id):
    """Edit name fields of a Category (must belong to a restaurant the user can access)."""
    cat = get_object_or_404(Category, id=cat_id)
    if not _restaurant_access(request.user, cat.menu_set.restaurant, "menu"):
        return JsonResponse({"ok": False}, status=403)

    name_ru = request.POST.get("name_ru", "").strip()
    if not name_ru:
        return JsonResponse({"ok": False, "error": "Название не может быть пустым"})

    cat.name_ru = name_ru
    cat.name_ky = request.POST.get("name_ky", "").strip()
    cat.name_en = request.POST.get("name_en", "").strip()
    cat.save(update_fields=["name_ru", "name_ky", "name_en", "updated_at"])

    return JsonResponse({"ok": True, "name_ru": cat.name_ru, "name_ky": cat.name_ky, "name_en": cat.name_en})


@require_POST
@login_required(login_url="dashboard:login")
def category_toggle(request, bc_id):
    bc = get_object_or_404(BranchCategory, id=bc_id)
    if not _has_branch_access(request.user, bc.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    bc.is_active = not bc.is_active
    bc.save(update_fields=["is_active", "updated_at"])
    return JsonResponse({"ok": True, "is_active": bc.is_active})


@require_POST
@login_required(login_url="dashboard:login")
def category_reorder(request, bc_id):
    bc = get_object_or_404(BranchCategory, id=bc_id)
    if not _has_branch_access(request.user, bc.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    try:
        sort_order = int(request.POST.get("sort_order", bc.sort_order))
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "error": "invalid"})
    bc.sort_order = sort_order
    bc.save(update_fields=["sort_order", "updated_at"])
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def category_remove(request, bc_id):
    bc = get_object_or_404(BranchCategory, id=bc_id)
    if not _has_branch_access(request.user, bc.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    bc.delete()
    return JsonResponse({"ok": True})


# ── MENU SETS (сеты категорий) ────────────────────────────────────────────────

def _has_restaurant_access(user, restaurant, perm="menu"):
    """Сеты категорий — это меню, поэтому по умолчанию спрашиваем его."""
    return _restaurant_access(user, restaurant, perm)


@login_required(login_url="dashboard:login")
def menu_sets(request, restaurant_id):
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _has_restaurant_access(request.user, restaurant):
        return redirect("dashboard:home")
    sets = (
        MenuSet.objects
        .filter(restaurant=restaurant)
        .prefetch_related("categories")
        .order_by("id")
    )
    return render(request, "dashboard/menu_sets.html", {
        "restaurant": restaurant,
        "sets": sets,
    })


@require_POST
@login_required(login_url="dashboard:login")
def menu_set_add(request, restaurant_id):
    restaurant = get_object_or_404(Restaurant, id=restaurant_id)
    if not _has_restaurant_access(request.user, restaurant):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Укажите название сета"})
    ms = MenuSet.objects.create(restaurant=restaurant, name=name, is_active=True)
    return JsonResponse({"ok": True, "id": ms.id, "name": ms.name})


@require_POST
@login_required(login_url="dashboard:login")
def menu_set_rename(request, menu_set_id):
    ms = get_object_or_404(MenuSet, id=menu_set_id)
    if not _has_restaurant_access(request.user, ms.restaurant):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Название не может быть пустым"})
    ms.name = name
    ms.save(update_fields=["name", "updated_at"])
    return JsonResponse({"ok": True, "name": ms.name})


@require_POST
@login_required(login_url="dashboard:login")
def menu_set_delete(request, menu_set_id):
    ms = get_object_or_404(MenuSet, id=menu_set_id)
    if not _has_restaurant_access(request.user, ms.restaurant):
        return JsonResponse({"ok": False}, status=403)
    ms.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def ms_category_add(request, menu_set_id):
    ms = get_object_or_404(MenuSet, id=menu_set_id)
    if not _has_restaurant_access(request.user, ms.restaurant):
        return JsonResponse({"ok": False}, status=403)
    name_ru = request.POST.get("name_ru", "").strip()
    if not name_ru:
        return JsonResponse({"ok": False, "error": "Укажите название категории"})
    cat = Category.objects.create(
        menu_set=ms,
        name_ru=name_ru,
        name_ky=request.POST.get("name_ky", "").strip(),
        name_en=request.POST.get("name_en", "").strip(),
    )
    return JsonResponse({"ok": True, "id": cat.id, "name_ru": cat.name_ru,
                         "name_ky": cat.name_ky, "name_en": cat.name_en})


@require_POST
@login_required(login_url="dashboard:login")
def ms_category_edit(request, category_id):
    cat = get_object_or_404(Category, id=category_id)
    if not _has_restaurant_access(request.user, cat.menu_set.restaurant):
        return JsonResponse({"ok": False}, status=403)
    name_ru = request.POST.get("name_ru", "").strip()
    if not name_ru:
        return JsonResponse({"ok": False, "error": "Название не может быть пустым"})
    cat.name_ru = name_ru
    cat.name_ky = request.POST.get("name_ky", "").strip()
    cat.name_en = request.POST.get("name_en", "").strip()
    cat.save(update_fields=["name_ru", "name_ky", "name_en", "updated_at"])
    return JsonResponse({"ok": True, "name_ru": cat.name_ru,
                         "name_ky": cat.name_ky, "name_en": cat.name_en})


@require_POST
@login_required(login_url="dashboard:login")
def ms_category_delete(request, category_id):
    cat = get_object_or_404(Category, id=category_id)
    if not _has_restaurant_access(request.user, cat.menu_set.restaurant):
        return JsonResponse({"ok": False}, status=403)
    cat.delete()
    return JsonResponse({"ok": True})


# ── TABLES (столики) ──────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def branch_tables(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "settings"):
        return redirect("dashboard:home")
    floors = branch.floors.prefetch_related("places").order_by("sort_order", "id")
    from reservations.models import Booking
    active_bookings = (
        Booking.objects
        .filter(branch=branch, status__in=[Booking.Status.ACTIVE, Booking.Status.ARRIVED])
        .select_related("place__floor")
        .order_by("-started_at")
    )
    return render(request, "dashboard/tables.html", {
        "branch": branch,
        "floors": floors,
        "active_bookings": active_bookings,
    })


@require_POST
@login_required(login_url="dashboard:login")
def table_toggle_active(request, table_id):
    place = get_object_or_404(Place, id=table_id)
    if not _has_branch_access(request.user, place.floor.branch, "settings"):
        return JsonResponse({"ok": False}, status=403)
    place.is_active = not place.is_active
    place.save(update_fields=["is_active"])
    return JsonResponse({"ok": True, "is_active": place.is_active})


@require_POST
@login_required(login_url="dashboard:login")
def booking_close(request, booking_id):
    from reservations.models import Booking as Bk
    from django.utils import timezone as tz
    bk = get_object_or_404(Bk, id=booking_id)
    if not _has_branch_access(request.user, bk.branch, "orders"):
        return JsonResponse({"ok": False}, status=403)
    bk.status = Bk.Status.CLOSED
    bk.closed_at = tz.now()
    bk.save(update_fields=["status", "closed_at"])
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def floor_add(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "settings"):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name", "").strip() or "Зал"
    floor = Floor.objects.create(branch=branch, name_ru=name)
    return JsonResponse({"ok": True, "id": floor.id, "name": floor.name_ru})


@require_POST
@login_required(login_url="dashboard:login")
def floor_delete(request, floor_id):
    floor = get_object_or_404(Floor, id=floor_id)
    if not _has_branch_access(request.user, floor.branch, "settings"):
        return JsonResponse({"ok": False}, status=403)
    floor.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def floor_rename(request, floor_id):
    floor = get_object_or_404(Floor, id=floor_id)
    if not _has_branch_access(request.user, floor.branch, "settings"):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Название не может быть пустым"})
    floor.name_ru = name
    floor.save(update_fields=["name_ru"])
    return JsonResponse({"ok": True, "name": floor.name_ru})


@require_POST
@login_required(login_url="dashboard:login")
def table_add(request, floor_id):
    floor = get_object_or_404(Floor, id=floor_id)
    if not _has_branch_access(request.user, floor.branch, "settings"):
        return JsonResponse({"ok": False}, status=403)

    seats = max(1, int(request.POST.get("seats") or 2))
    bulk = request.POST.get("bulk") == "1"
    created = []

    if bulk:
        prefix = request.POST.get("prefix", "Стол").strip() or "Стол"
        start  = max(1, int(request.POST.get("start") or 1))
        count  = min(50, max(1, int(request.POST.get("count") or 1)))
        for i in range(start, start + count):
            p = Place.objects.create(floor=floor, title=f"{prefix} {i}", seats=seats)
            created.append({"id": p.id, "title": p.title, "seats": p.seats, "token": p.token})
    else:
        title = request.POST.get("title", "").strip()
        if not title:
            return JsonResponse({"ok": False, "error": "Название обязательно"})
        p = Place.objects.create(floor=floor, title=title, seats=seats)
        created.append({"id": p.id, "title": p.title, "seats": p.seats, "token": p.token})

    return JsonResponse({"ok": True, "tables": created})


@require_POST
@login_required(login_url="dashboard:login")
def table_delete(request, table_id):
    place = get_object_or_404(Place, id=table_id)
    if not _has_branch_access(request.user, place.floor.branch, "settings"):
        return JsonResponse({"ok": False}, status=403)
    place.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def table_regen_token(request, table_id):
    if not request.user.is_superuser:
        return JsonResponse({"ok": False, "error": "Только суперпользователь"}, status=403)
    place = get_object_or_404(Place, id=table_id)
    new_token = request.POST.get("token", "").strip()
    if new_token:
        if Place.objects.filter(token=new_token).exclude(id=table_id).exists():
            return JsonResponse({"ok": False, "error": "Этот токен уже занят другим столом"})
        place.token = new_token
    else:
        place.token = _secrets.token_urlsafe(10)[:20]
    place.save(update_fields=["token"])
    return JsonResponse({"ok": True, "token": place.token})


# ══════════════════════════════════════════════════════════════════════════════
# POS — КАССА
# ══════════════════════════════════════════════════════════════════════════════

import json as _json
from orders.models import Order, OrderItem
from django.db.models import Prefetch as _Prefetch


@login_required(login_url="dashboard:login")
def pos(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return redirect("dashboard:home")

    categories = (
        BranchCategory.objects
        .filter(branch=branch, is_active=True)
        .select_related("category")
        .prefetch_related(
            _Prefetch(
                "items_in_category",
                queryset=(
                    BranchCategoryItem.objects
                    .select_related("branch_item__item")
                    # Размеры нужны плитке: касса показывает «от 450 сом» и
                    # спрашивает размер, иначе в чеке не видно, что пробили.
                    .prefetch_related("branch_item__sizes")
                    .filter(branch_item__is_available=True)
                    .order_by("sort_order")
                ),
            )
        )
        .order_by("sort_order")
    )

    live_orders = (
        Order.objects
        .filter(branch=branch, status__in=[
            Order.Status.NEW, Order.Status.ACCEPTED,
            Order.Status.COOKING, Order.Status.READY,
        ])
        .prefetch_related("items__item")
        .order_by("-created_at")
    )

    # Столы и открытые заказы по столам
    try:
        from reservations.models import Place
        places_qs = list(
            Place.objects
            .filter(floor__branch=branch, is_active=True)
            .order_by("floor__name", "title")
        )
        open_table_order_map = {}
        for o in live_orders:
            tid = getattr(o, "table_place_id", None)
            if tid and tid not in open_table_order_map:
                open_table_order_map[tid] = o
        for place in places_qs:
            place.open_order = open_table_order_map.get(place.id)
    except Exception:
        places_qs = []

    from catalog.models import DishConstructor
    # Конструкторы для кассы: кассир должен уметь пробить «Собери сам», а не
    # искать похожее блюдо. Берём только собранные — с активными
    # ингредиентами, иначе плитку не из чего составить.
    cx_cards = [
        cx for cx in (DishConstructor.objects
                      .filter(branch=branch, is_active=True)
                      .prefetch_related("groups__ingredients")
                      .order_by("sort_order", "id"))
        if any(any(i.is_active for i in g.ingredients.all()) for g in cx.groups.all())
    ]

    return render(request, "dashboard/pos.html", {
        "branch": branch,
        "categories": categories,
        "cx_cards": cx_cards,
        "live_orders": live_orders,
        "places": places_qs,
        "pos_delivery_fee": int(branch.delivery_fee) if branch.pos_delivery_fee_enabled else 0,
        "pos_delivery_fee_enabled": branch.pos_delivery_fee_enabled,
    })




# ── «Собери сам» на кассе ───────────────────────────────────────────────────

def _pos_prepare_cx(branch, cx_data):
    """Проверяет присланные наборы и считает их цену по базе.

    Касса — обычная страница в браузере, поэтому ни цену, ни состав из
    запроса принимать на веру нельзя: собираем всё заново по id, а чужие
    ингредиенты и ингредиенты из другого филиала отбрасываем.
    """
    from catalog.models import ConstructorIngredient, DishConstructor

    prepared = []
    for raw in cx_data or []:
        try:
            cx = (DishConstructor.objects
                  .prefetch_related("groups__ingredients")
                  .get(id=int(raw.get("cx_id")), branch=branch, is_active=True))
        except (DishConstructor.DoesNotExist, TypeError, ValueError):
            continue

        qty = max(1, min(int(raw.get("qty") or 1), 99))
        allowed = {i.id: i for g in cx.groups.all() for i in g.ingredients.all()
                   if i.is_active}

        unit = Decimal(str(cx.base_price or 0))
        snapshot = []
        for sel in (raw.get("selections") or []):
            ings = []
            for entry in (sel.get("ings") or []):
                ing = allowed.get(int(entry.get("id") or 0))
                if not ing:
                    continue
                portion = max(1, min(int(entry.get("qty") or 1), 20))
                price = Decimal(str(ing.display_price or 0))
                unit += price * portion
                ings.append({"id": ing.id, "name": ing.display_name_i18n,
                             "qty": portion, "extra_price": str(price)})
            if ings:
                snapshot.append({"gname": (sel.get("gname") or "")[:200],
                                 "ings": ings})

        if not snapshot:
            continue
        prepared.append({
            "cx": cx, "qty": qty, "unit": unit, "line": unit * qty,
            "snapshot": snapshot,
        })
    return prepared


def _pos_save_cx(order, prepared_cx):
    """Пишет наборы в заказ. Возвращает id созданных позиций для печати."""
    from orders.models import ConstructorOrderItem

    ids = []
    for pcx in prepared_cx:
        coi = ConstructorOrderItem.objects.create(
            order=order,
            constructor=pcx["cx"],
            constructor_name_snapshot=pcx["cx"].name,
            qty=pcx["qty"],
            unit_price=pcx["unit"],
            line_total=pcx["line"],
            ingredients_snapshot=pcx["snapshot"],
        )
        ids.append(coi.id)
    return ids

@require_POST
@login_required(login_url="dashboard:login")
@transaction.atomic
def pos_order_create(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    try:
        data = _json.loads(request.body)
    except Exception:
        return JsonResponse({"ok": False, "error": "bad json"}, status=400)

    items_data      = data.get("items", [])
    cx_data         = data.get("cx", [])
    order_type      = data.get("type", Order.Type.DINE_IN)
    payment_method  = data.get("payment", Order.PaymentMethod.CASH)
    customer_name   = (data.get("name") or "").strip()
    comment         = (data.get("comment") or "").strip()
    table_place_id  = data.get("table_place_id") or None
    promo_code_str  = (data.get("promo_code") or "").strip()

    if not items_data and not cx_data:
        return JsonResponse({"ok": False, "error": "Нет позиций"}, status=400)

    # Стол: если выбран — привязываем к заказу
    table_place = None
    if table_place_id and order_type == Order.Type.DINE_IN:
        from reservations.models import Place
        try:
            table_place = Place.objects.get(id=int(table_place_id), floor__branch=branch)
        except (Place.DoesNotExist, ValueError):
            pass

    _OPEN = [Order.Status.NEW, Order.Status.ACCEPTED, Order.Status.COOKING, Order.Status.READY]

    # Delivery fee: добавляем если тип=доставка и включено в настройках филиала
    applied_delivery_fee = Decimal("0")
    if (order_type == Order.Type.DELIVERY
            and branch.pos_delivery_fee_enabled
            and branch.delivery_fee > 0):
        applied_delivery_fee = branch.delivery_fee

    # Pre-calculate items and total
    total = Decimal("0")
    prepared_items = []
    for it in items_data:
        try:
            bi  = (BranchItem.objects
                   .select_related("item")
                   .prefetch_related("sizes")
                   .get(id=int(it["bi_id"]), branch=branch, is_available=True))
            qty = max(1, int(it.get("qty", 1)))

            # Размер проверяем по базе, а не берём присланную цену: касса
            # открыта в браузере, и подменить её ничего не стоит. Если у
            # блюда размеры есть, а касса их не прислала (старая открытая
            # вкладка) — считаем по размеру из настроек, иначе в чеке была
            # бы цена блюда без размера.
            size = None
            raw_size = it.get("size_id")
            if raw_size:
                size = next((z for z in bi.size_list() if z.id == int(raw_size)), None)
            if size is None:
                size = bi.default_size()

            unit = size.price if size else bi.price
            line = unit * qty
            prepared_items.append({"bi": bi, "qty": qty, "line": line,
                                   "unit": unit, "size": size})
            total += line
        except (BranchItem.DoesNotExist, ValueError, KeyError, TypeError):
            continue

    # ── «Собери сам» с кассы ──
    # Цену считаем на сервере по самим ингредиентам, а не берём из запроса:
    # касса открыта в браузере, и присланной сумме верить нельзя.
    prepared_cx = _pos_prepare_cx(branch, cx_data)
    for pcx in prepared_cx:
        total += pcx["line"]

    # После проверки могло не остаться ничего: блюда уже удалили из меню,
    # а набор пришёл без выбранных ингредиентов. Пустой заказ на ноль сом
    # заводить нельзя — он потом висит в очереди и портит отчёты.
    if not prepared_items and not prepared_cx:
        return JsonResponse(
            {"ok": False, "error": "Позиции не распознаны — обновите страницу кассы"},
            status=400)

    with transaction.atomic():
        # If a table is selected, try to add to existing open order
        existing_order = None
        if table_place:
            existing_order = (
                Order.objects
                .filter(branch=branch, table_place=table_place, status__in=_OPEN)
                .select_for_update()
                .order_by("-created_at")
                .first()
            )

        if existing_order:
            order = existing_order
            new_oi_ids = []
            for pit in prepared_items:
                oi = OrderItem.objects.create(
                    order=order, item=pit["bi"].item,
                    size_name=(pit["size"].name if pit["size"] else ""),
                    size_factor=(pit["size"].tc_factor if pit["size"] else 1),
                    qty=pit["qty"], price_snapshot=pit["unit"],
                    old_price_snapshot=(pit["bi"].old_price
                                        if pit["bi"].is_on_promo and not pit["size"] else None),
                    line_total=pit["line"],
                )
                new_oi_ids.append(oi.id)
                bi = pit["bi"]
                if bi.stock is not None:
                    bi.stock = max(0, bi.stock - pit["qty"])
                    if bi.stock == 0:
                        bi.is_available = False
                    bi.save(update_fields=["stock", "is_available"])
            new_cx_ids = _pos_save_cx(order, prepared_cx)
            order.total_amount = order.total_amount + total
            order.save(update_fields=["total_amount"])
            open_table = True
        else:
            # ── Промокод ──
            from core.promo import resolve_promo, bump_promo_use
            promo, promo_discount, applied_delivery_fee, promo_label = resolve_promo(
                branch, promo_code_str, total, applied_delivery_fee,
                allow_free_delivery=(order_type == Order.Type.DELIVERY),
            )

            order = Order.objects.create(
                branch=branch,
                type=order_type,
                status=Order.Status.NEW,
                payment_method=payment_method,
                customer_name=customer_name,
                comment=comment,
                table_place=table_place,
                promo_code=(promo.code if promo else ""),
                promo_discount=promo_discount,
            )
            for pit in prepared_items:
                OrderItem.objects.create(
                    order=order, item=pit["bi"].item,
                    size_name=(pit["size"].name if pit["size"] else ""),
                    size_factor=(pit["size"].tc_factor if pit["size"] else 1),
                    qty=pit["qty"], price_snapshot=pit["unit"],
                    old_price_snapshot=(pit["bi"].old_price
                                        if pit["bi"].is_on_promo and not pit["size"] else None),
                    line_total=pit["line"],
                )
                bi = pit["bi"]
                if bi.stock is not None:
                    bi.stock = max(0, bi.stock - pit["qty"])
                    if bi.stock == 0:
                        bi.is_available = False
                    bi.save(update_fields=["stock", "is_available"])

            _pos_save_cx(order, prepared_cx)

            if promo:
                bump_promo_use(promo)

            order.delivery_fee   = applied_delivery_fee
            order.total_amount   = total - promo_discount + applied_delivery_fee

            # Заказ в зале со столом → оставляем ОТКРЫТЫМ
            # Остальные типы → сразу закрываем
            if table_place:
                order.save(update_fields=["total_amount", "delivery_fee", "promo_code", "promo_discount"])
                open_table = True
            else:
                # Продажу на кассе сразу закрываем. Карточка уходит в группу
                # уже после коммита, поэтому там видно «Закрыт», а не «Новый».
                order.status = Order.Status.CLOSED
                order.payment_status = Order.PaymentStatus.PAID
                order.save(update_fields=["total_amount", "delivery_fee", "status", "payment_status",
                                          "promo_code", "promo_discount"])
                open_table = False

    # Облачная печать — запускаем ПОСЛЕ коммита транзакции
    _order_id   = order.id
    _ex_order   = bool(existing_order)
    _new_oi_ids = list(new_oi_ids) if existing_order else None

    def _do_print():
        try:
            from printing.jobs import create_print_jobs
            from orders.models import Order as _Order
            _order = (
                _Order.objects
                .select_related("table_place__floor", "branch__restaurant")
                .get(id=_order_id)
            )
            if _ex_order:
                create_print_jobs(_order, new_item_ids=_new_oi_ids, new_cx_ids=[])
            else:
                create_print_jobs(_order)
        except Exception as e:
            import traceback
            print("PRINT create_print_jobs ERROR (pos):", e)
            traceback.print_exc()

    transaction.on_commit(_do_print)

    # Telegram уведомление
    # Для нового заказа — сигнал integrations/signals.py отправляет уведомление автоматически.
    # Здесь отправляем только дозаказ на стол (signal не срабатывает, т.к. Order не создаётся).
    if existing_order and table_place:
        try:
            from integrations.tasks import notify_extra_order
            new_items_tg = [
                {"name": (f'{pit["bi"].item.name_ru} ({pit["size"].name})'
                          if pit["size"] else pit["bi"].item.name_ru),
                 "qty": pit["qty"]}
                for pit in prepared_items
            ]
            if new_items_tg:
                send_now(notify_extra_order, order.id, new_items_tg)
        except Exception as e:
            print("TG notify_extra_order ERROR:", e)

    _promo_code = "" if existing_order else (order.promo_code or "")
    _promo_discount = Decimal("0") if existing_order else (order.promo_discount or Decimal("0"))
    return JsonResponse({
        "ok": True,
        "order_id": order.id,
        "total": str(total - _promo_discount + applied_delivery_fee),
        "items_total": str(total),
        "delivery_fee": str(applied_delivery_fee),
        "promo_code": _promo_code,
        "promo_discount": str(_promo_discount),
        "open_table": open_table,
        "table_place_id": table_place.id if table_place else None,
    })


@require_POST
@login_required(login_url="dashboard:login")
def pos_table_close(request, order_id):
    """Закрыть счёт стола — принять оплату. Закрывает ВСЕ открытые заказы на столе."""
    order = get_object_or_404(Order, id=order_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, order.branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    if order.status == Order.Status.CLOSED:
        return JsonResponse({"ok": False, "error": "Уже закрыт"})

    try:
        data = _json.loads(request.body)
    except Exception:
        data = {}

    payment_method = data.get("payment", order.payment_method)

    _OPEN = [Order.Status.NEW, Order.Status.ACCEPTED, Order.Status.COOKING, Order.Status.READY]

    with transaction.atomic():
        if order.table_place_id:
            all_open = list(
                Order.objects.select_for_update().filter(
                    branch=order.branch,
                    table_place_id=order.table_place_id,
                    status__in=_OPEN,
                )
            )
        else:
            all_open = [order]

        # Через общий путь: он переписывает карточку заказа в Telegram.
        from orders.flow import apply_status

        combined_total = Decimal("0")
        for o in all_open:
            o.payment_method = payment_method
            o.save(update_fields=["payment_method"])
            # Чек на весь стол печатается ниже — здесь печать выключена.
            apply_status(o, Order.Status.CLOSED, actor="Касса",
                         payment_status=Order.PaymentStatus.PAID, print_docs=False)
            combined_total += o.total_amount

        order.total_amount = combined_total
        order.save(update_fields=["total_amount"])

    # Печать чека покупателя
    try:
        from printing.jobs import create_receipt_job
        create_receipt_job(order)
    except Exception:
        pass

    return JsonResponse({
        "ok": True,
        "order_id": order.id,
        "total": str(combined_total),
    })


@login_required(login_url="dashboard:login")
def pos_table_order_json(request, place_id):
    """Получить открытый заказ по столу (для подгрузки в кассу)."""
    from reservations.models import Place
    place = get_object_or_404(Place, id=place_id)
    branch = place.floor.branch
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    order = (
        Order.objects
        .filter(
            branch=branch,
            table_place=place,
            status__in=[Order.Status.NEW, Order.Status.ACCEPTED,
                        Order.Status.COOKING, Order.Status.READY],
        )
        .prefetch_related("items__item")
        .order_by("-created_at")
        .first()
    )

    if not order:
        return JsonResponse({"ok": True, "order": None})

    items = [
        {
            "name": (f"{oi.item.name_ru} ({oi.size_name})" if oi.size_name else oi.item.name_ru),
            "qty": oi.qty,
            "price": str(oi.price_snapshot),
            "line_total": str(oi.line_total),
        }
        for oi in order.items.all()
    ]
    return JsonResponse({
        "ok": True,
        "order": {
            "id": order.id,
            "total": str(order.total_amount),
            "comment": order.comment,
            "items": items,
            "created_at": order.created_at.strftime("%H:%M"),
        },
    })


@require_POST
@login_required(login_url="dashboard:login")
def pos_order_status(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, order.branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    # Статус, печать и возврат остатков — в orders/flow.py: тем же путём
    # идут кнопки в Telegram, иначе касса и чат однажды разойдутся.
    from orders.flow import apply_status

    notes = apply_status(order,
                         request.POST.get("status"),
                         actor=request.user.get_full_name() or request.user.username,
                         payment_status=request.POST.get("payment_status"))

    return JsonResponse({
        "ok": True,
        "status": order.status,
        "payment_status": order.payment_status,
    })


@login_required(login_url="dashboard:login")
def pos_live_orders(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    orders = (
        Order.objects
        .filter(branch=branch, status__in=[
            Order.Status.NEW, Order.Status.ACCEPTED,
            Order.Status.COOKING, Order.Status.READY,
        ])
        .prefetch_related("items__item", "constructor_items")
        .order_by("-created_at")
    )

    result = []
    for o in orders:
        items = [
            {"name": (f"{oi.item.name_ru} ({oi.size_name})" if oi.size_name else oi.item.name_ru), "qty": oi.qty, "line": str(oi.line_total)}
            for oi in o.items.all()
        ]
        for ci in o.constructor_items.all():
            ing_parts = []
            for sel in (ci.ingredients_snapshot or []):
                from collections import Counter
                _counts = Counter()
                for _i in sel.get("ings", []):
                    if _i.get("name"):
                        _counts[_i["name"]] += int(_i.get("qty", 1))
                ing_names = ", ".join(f"{n} ×{c}" if c > 1 else n for n, c in _counts.items())
                ing_parts.append(f"{sel['gname']}: {ing_names}")
            detail = " · ".join(ing_parts)
            items.append({
                "name": f"🧩 {ci.constructor_name_snapshot}" + (f" ({detail})" if detail else ""),
                "qty":  ci.qty,
                "line": str(ci.line_total),
            })
        result.append({
            "id":             o.id,
            "type":           o.type,
            "type_label":     o.get_type_display(),
            "status":         o.status,
            "status_label":   o.get_status_display(),
            "customer":       o.customer_name,
            "phone":          o.customer_phone,
            "address":        o.delivery_address,
            "total":          str(o.total_amount),
            "payment":        o.payment_method,
            "payment_status": o.payment_status,
            "comment":        o.comment,
            "created":        o.created_at.strftime("%H:%M"),
            "items": items,
        })

    return JsonResponse({"ok": True, "orders": result})


@login_required(login_url="dashboard:login")
def pos_receipt(request, order_id):
    order = get_object_or_404(
        Order.objects
        .prefetch_related("items__item", "constructor_items")
        .select_related("branch__restaurant", "table_place"),
        id=order_id,
    )
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, order.branch, "pos")):
        return redirect("dashboard:home")
    return render(request, "dashboard/receipt.html", {"order": order})


# ── POS Inventory ────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def pos_inventory(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return redirect("dashboard:home")

    if request.method == "POST":
        # AJAX bulk update: [{bi_id, stock}, ...]
        import json as _json2
        try:
            updates = _json2.loads(request.body)
        except Exception:
            return JsonResponse({"ok": False, "error": "bad json"}, status=400)
        for u in updates:
            try:
                bi = BranchItem.objects.get(id=int(u["bi_id"]), branch=branch)
                raw = u.get("stock")
                if raw == "" or raw is None:
                    bi.stock = None         # unlimited
                    bi.is_available = True
                else:
                    val = int(raw)
                    bi.stock = max(0, val)
                    bi.is_available = (bi.stock > 0)
                bi.save(update_fields=["stock", "is_available"])
            except Exception:
                continue
        return JsonResponse({"ok": True})

    # GET — load all branch items grouped by category
    categories = (
        BranchCategory.objects
        .filter(branch=branch, is_active=True)
        .select_related("category")
        .prefetch_related(
            _Prefetch(
                "items_in_category",
                queryset=BranchCategoryItem.objects.select_related(
                    "branch_item__item"
                ).order_by("sort_order"),
            )
        )
        .order_by("sort_order")
    )
    return render(request, "dashboard/pos_inventory.html", {
        "branch": branch,
        "categories": categories,
    })


# ── POS Report ───────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def pos_report(request, branch_id):
    from datetime import date as _date, datetime as _dt
    from django.db.models import Sum as _Sum, Q as _Q
    from django.db.models.functions import TruncDate
    from orders.models import OrderItem as _OI, ConstructorOrderItem

    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "reports")):
        return redirect("dashboard:home")

    today = _date.today()
    date_from_str = request.GET.get("from", str(today))
    date_to_str   = request.GET.get("to",   str(today))
    try:
        date_from = _dt.strptime(date_from_str, "%Y-%m-%d").date()
        date_to   = _dt.strptime(date_to_str,   "%Y-%m-%d").date()
    except ValueError:
        date_from = date_to = today
    if date_from > date_to:
        date_from, date_to = date_to, date_from

    base_qs = Order.objects.filter(
        branch=branch,
        created_at__date__gte=date_from,
        created_at__date__lte=date_to,
    )

    closed    = base_qs.filter(status=Order.Status.CLOSED)
    cancelled = base_qs.filter(status=Order.Status.CANCELLED)

    # ── Выручка = сумма позиций (line_total), без доставки ──
    # Используем сумму line_total из OrderItem + ConstructorOrderItem —
    # это единственный надёжный способ: delivery_fee в старых заказах мог
    # не сохраняться, но line_total всегда считается только по блюдам.
    def _revenue(order_qs):
        ids = order_qs.values_list("id", flat=True)
        item_rev = _OI.objects.filter(order_id__in=ids).aggregate(s=_Sum("line_total"))["s"] or Decimal("0")
        cx_rev   = ConstructorOrderItem.objects.filter(order_id__in=ids).aggregate(s=_Sum("line_total"))["s"] or Decimal("0")
        return item_rev + cx_rev

    # выручка по позициям минус скидки по промокодам (order.promo_discount)
    promo_codes_sum = closed.aggregate(s=_Sum("promo_discount"))["s"] or Decimal("0")
    promo_codes_cnt = closed.exclude(promo_code="").count()
    total_revenue   = _revenue(closed) - promo_codes_sum
    total_orders    = closed.count()
    cancelled_count = cancelled.count()
    cancelled_sum   = _revenue(cancelled)

    # ── Скидки по акциям (BranchItem.old_price на момент заказа) ──
    from django.db.models import ExpressionWrapper as _EW, F as _F, DecimalField as _DecF
    promo_lines = (
        _OI.objects
        .filter(order__in=closed, old_price_snapshot__isnull=False, old_price_snapshot__gt=_F("price_snapshot"))
        .annotate(discount_line=_EW(
            (_F("old_price_snapshot") - _F("price_snapshot")) * _F("qty"),
            output_field=_DecF(max_digits=10, decimal_places=2),
        ))
    )
    promo_discount_sum   = promo_lines.aggregate(s=_Sum("discount_line"))["s"] or Decimal("0")
    promo_items_count    = promo_lines.aggregate(s=_Sum("qty"))["s"] or 0

    # Сумма доставки по закрытым доставочным заказам
    total_delivery_fees = (
        closed.filter(type=Order.Type.DELIVERY)
        .aggregate(s=_Sum("delivery_fee"))["s"] or Decimal("0")
    )

    # ── Онлайн vs Офлайн ──
    online_qs  = closed.filter(
        _Q(table_place__isnull=False) |
        _Q(type__in=[Order.Type.DELIVERY, Order.Type.PICKUP])
    )
    offline_qs = closed.filter(
        table_place__isnull=True,
        type=Order.Type.DINE_IN,
    )
    online_revenue  = _revenue(online_qs)
    offline_revenue = _revenue(offline_qs)
    online_count    = online_qs.count()
    offline_count   = offline_qs.count()

    # ── По способу оплаты ──
    pay_cash   = _revenue(closed.filter(payment_method="cash"))
    pay_online = _revenue(closed.filter(payment_method="online"))

    # ── Топ блюд ──
    regular_items = (
        _OI.objects
        .filter(order__in=closed)
        .values("item__name_ru")
        .annotate(total_qty=_Sum("qty"), total_rev=_Sum("line_total"))
    )
    cx_items_qs = (
        ConstructorOrderItem.objects
        .filter(order__in=closed)
        .values("constructor_name_snapshot")
        .annotate(total_qty=_Sum("qty"), total_rev=_Sum("line_total"))
    )
    top_items = []
    for r in regular_items:
        top_items.append({"name": r["item__name_ru"], "qty": r["total_qty"], "rev": r["total_rev"] or Decimal("0")})
    for r in cx_items_qs:
        name = (r["constructor_name_snapshot"] or "Собери сам") + " 🧩"
        top_items.append({"name": name, "qty": r["total_qty"], "rev": r["total_rev"] or Decimal("0")})
    top_items.sort(key=lambda x: x["rev"], reverse=True)
    top_items = top_items[:20]

    # ── Разбивка по дням (через item line_total) ──
    # Собираем line_total по order_id для закрытых заказов
    closed_ids = list(closed.values_list("id", flat=True))

    item_rev_map = {
        r["order_id"]: r["s"]
        for r in _OI.objects.filter(order_id__in=closed_ids)
            .values("order_id").annotate(s=_Sum("line_total"))
    }
    cx_rev_map = {
        r["order_id"]: r["s"]
        for r in ConstructorOrderItem.objects.filter(order_id__in=closed_ids)
            .values("order_id").annotate(s=_Sum("line_total"))
    }

    order_days = (
        closed
        .annotate(day=TruncDate("created_at"))
        .values("id", "day")
        .order_by("day")
    )

    daily_agg = {}
    for row in order_days:
        day = row["day"]
        rev = (item_rev_map.get(row["id"]) or Decimal("0")) + (cx_rev_map.get(row["id"]) or Decimal("0"))
        if day not in daily_agg:
            daily_agg[day] = {"cnt": 0, "rev": Decimal("0")}
        daily_agg[day]["cnt"] += 1
        daily_agg[day]["rev"] += rev

    cancelled_daily = {
        row["day"]: row["cnt"]
        for row in cancelled
            .annotate(day=TruncDate("created_at"))
            .values("day").annotate(cnt=Count("id"))
    }
    online_daily = {
        row["day"]: row["cnt"]
        for row in online_qs
            .annotate(day=TruncDate("created_at"))
            .values("day").annotate(cnt=Count("id"))
    }
    offline_daily = {
        row["day"]: row["cnt"]
        for row in offline_qs
            .annotate(day=TruncDate("created_at"))
            .values("day").annotate(cnt=Count("id"))
    }

    daily = [
        {
            "day":       day,
            "cnt":       vals["cnt"],
            "rev":       vals["rev"],
            "cancelled": cancelled_daily.get(day, 0),
            "online":    online_daily.get(day, 0),
            "offline":   offline_daily.get(day, 0),
        }
        for day, vals in sorted(daily_agg.items())
    ]

    return render(request, "dashboard/pos_report.html", {
        "branch":           branch,
        "date_from":        date_from,
        "date_to":          date_to,
        "total_revenue":    total_revenue,
        "total_orders":     total_orders,
        "cancelled_count":  cancelled_count,
        "cancelled_sum":    cancelled_sum,
        "online_revenue":   online_revenue,
        "offline_revenue":  offline_revenue,
        "online_count":     online_count,
        "offline_count":    offline_count,
        "pay_cash":              pay_cash,
        "pay_online_amt":        pay_online,
        "top_items":             top_items,
        "daily":                 daily,
        "total_delivery_fees":   total_delivery_fees,
        "promo_discount_sum":    promo_discount_sum,
        "promo_items_count":     promo_items_count,
        "promo_codes_sum":       promo_codes_sum,
        "promo_codes_cnt":       promo_codes_cnt,
    })


# ── POS History ───────────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def pos_history(request, branch_id):
    from datetime import date as _date, datetime as _dt
    branch = get_object_or_404(Branch, id=branch_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, branch, "pos")):
        return redirect("dashboard:home")

    today = _date.today()
    date_str = request.GET.get("date", str(today))
    try:
        sel_date = _dt.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        sel_date = today

    from django.db.models import ExpressionWrapper, F, DecimalField as _Dec
    orders = (
        Order.objects
        .filter(branch=branch, created_at__date=sel_date)
        .prefetch_related("items__item", "constructor_items")
        .annotate(net_total=ExpressionWrapper(
            F("total_amount") - F("delivery_fee"),
            output_field=_Dec(max_digits=10, decimal_places=2),
        ))
        .order_by("-created_at")
    )

    return render(request, "dashboard/pos_history.html", {
        "branch":    branch,
        "orders":    orders,
        "sel_date":  sel_date,
        "today":     today,
    })


@require_POST
@login_required(login_url="dashboard:login")
def pos_order_cancel(request, order_id):
    order = get_object_or_404(Order, id=order_id)
    if not (request.user.is_staff or request.user.is_superuser or _has_branch_access(request.user, order.branch, "pos")):
        return JsonResponse({"ok": False}, status=403)

    if order.status == Order.Status.CANCELLED:
        return JsonResponse({"ok": False, "error": "Уже отменён"})

    # Restore stock for closed POS orders
    if order.status == Order.Status.CLOSED:
        for oi in order.items.select_related("item").all():
            try:
                bi = BranchItem.objects.get(branch=order.branch, item=oi.item)
                if bi.stock is not None:
                    bi.stock += oi.qty
                    bi.is_available = True
                    bi.save(update_fields=["stock", "is_available"])
            except BranchItem.DoesNotExist:
                pass

    # Общий путь: заодно перепишет карточку в Telegram, иначе отменённый
    # заказ в группе так и висел бы новым.
    from orders.flow import apply_status
    apply_status(order, Order.Status.CANCELLED,
                 actor=request.user.get_full_name() or request.user.username)

    return JsonResponse({"ok": True})


# ── КОНСТРУКТОР БЛЮД ──────────────────────────────────────────────────────────

@login_required(login_url="dashboard:login")
def constructor_list(request, branch_id):
    from catalog.models import BranchItem
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return redirect("dashboard:home")
    constructors = branch.dish_constructors.prefetch_related(
        "groups__ingredients__branch_item__item",
        "groups__ingredients__warehouse_ingredient",
    ).order_by("sort_order", "id")
    branch_items = (
        BranchItem.objects.select_related("item")
        .filter(branch=branch, is_available=True)
        .order_by("item__name_ru")
    )
    from techcards.models import Ingredient as _Ingredient
    warehouse_ingredients = (
        _Ingredient.objects
        .filter(restaurant=branch.restaurant, is_active=True)
        .order_by("name_ru")
    )
    return render(request, "dashboard/constructor.html", {
        "branch": branch,
        "constructors": constructors,
        "branch_items": branch_items,
        "warehouse_ingredients": warehouse_ingredients,
    })


@require_POST
@login_required(login_url="dashboard:login")
def constructor_add(request, branch_id):
    branch = get_object_or_404(Branch, id=branch_id)
    if not _has_branch_access(request.user, branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    name       = request.POST.get("name", "").strip()
    base_price = request.POST.get("base_price", "0").strip() or "0"
    desc       = request.POST.get("description", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Введите название"})
    from decimal import InvalidOperation
    try:
        bp = Decimal(base_price)
    except InvalidOperation:
        bp = Decimal("0")
    cx = DishConstructor.objects.create(branch=branch, name=name, base_price=bp, description=desc)
    photo = request.FILES.get("photo")
    if photo:
        cx.photo = photo
        cx.save()
    return JsonResponse({"ok": True, "id": cx.id, "name": cx.name, "base_price": str(cx.base_price),
                         "photo_url": cx.photo.url if cx.photo else ""})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_photo_update(request, cx_id):
    cx = get_object_or_404(DishConstructor, id=cx_id)
    if not _has_branch_access(request.user, cx.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    photo = request.FILES.get("photo")
    if not photo:
        return JsonResponse({"ok": False, "error": "Нет файла"})
    cx.photo = photo
    cx.save()
    return JsonResponse({"ok": True, "photo_url": cx.photo.url})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_delete(request, cx_id):
    cx = get_object_or_404(DishConstructor, id=cx_id)
    if not _has_branch_access(request.user, cx.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    cx.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_toggle(request, cx_id):
    cx = get_object_or_404(DishConstructor, id=cx_id)
    if not _has_branch_access(request.user, cx.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    cx.is_active = not cx.is_active
    cx.save(update_fields=["is_active"])
    return JsonResponse({"ok": True, "is_active": cx.is_active})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_group_add(request, cx_id):
    cx = get_object_or_404(DishConstructor, id=cx_id)
    if not _has_branch_access(request.user, cx.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    name       = request.POST.get("name", "").strip()
    min_select = int(request.POST.get("min_select", 1) or 1)
    max_select = int(request.POST.get("max_select", 1) or 1)
    if not name:
        return JsonResponse({"ok": False, "error": "Введите название группы"})
    g = ConstructorGroup.objects.create(constructor=cx, name=name, min_select=min_select, max_select=max_select)
    return JsonResponse({"ok": True, "id": g.id, "name": g.name, "min_select": g.min_select, "max_select": g.max_select})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_group_delete(request, group_id):
    g = get_object_or_404(ConstructorGroup, id=group_id)
    if not _has_branch_access(request.user, g.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    g.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_ingredient_add(request, group_id):
    g = get_object_or_404(ConstructorGroup, id=group_id)
    if not _has_branch_access(request.user, g.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    name  = request.POST.get("name", "").strip()
    desc  = request.POST.get("description", "").strip()
    price_raw = request.POST.get("price", "0").strip() or "0"
    if not name:
        return JsonResponse({"ok": False, "error": "Введите название"})
    from decimal import InvalidOperation
    try:
        price = Decimal(price_raw)
    except InvalidOperation:
        price = Decimal("0")
    photo = request.FILES.get("photo")
    ing = ConstructorIngredient(group=g, name=name, description=desc, price=price)
    if photo:
        ing.photo = photo
    ing.save()
    return JsonResponse({"ok": True, "id": ing.id, "name": ing.name, "description": ing.description,
                         "price": str(ing.price), "photo_url": ing.photo.url if ing.photo else ""})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_ingredient_from_menu(request, group_id):
    """Добавить позицию в категорию конструктора из существующего блюда меню."""
    from catalog.models import BranchItem
    g = get_object_or_404(ConstructorGroup, id=group_id)
    if not _has_branch_access(request.user, g.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    bi_id = request.POST.get("branch_item_id")
    bi = get_object_or_404(BranchItem, id=bi_id, branch=g.constructor.branch)
    # Не добавлять дублей
    if ConstructorIngredient.objects.filter(group=g, branch_item=bi).exists():
        return JsonResponse({"ok": False, "error": "Уже добавлено"})
    ing = ConstructorIngredient.objects.create(group=g, branch_item=bi)
    return JsonResponse({
        "ok": True,
        "id": ing.id,
        "name": ing.display_name,
        "description": ing.display_description,
        "price": str(ing.display_price),
        "photo_url": ing.display_photo_url,
    })


@require_POST
@login_required(login_url="dashboard:login")
def constructor_ingredient_delete(request, ing_id):
    ing = get_object_or_404(ConstructorIngredient, id=ing_id)
    if not _has_branch_access(request.user, ing.group.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    ing.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_ingredient_update(request, ing_id):
    """Обновить цену (и имя, если ручной) ингредиента."""
    ing = get_object_or_404(ConstructorIngredient, id=ing_id)
    if not _has_branch_access(request.user, ing.group.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    price_raw = request.POST.get("price", "").strip()
    if price_raw != "":
        try:
            ing.price = Decimal(price_raw)
        except Exception:
            return JsonResponse({"ok": False, "error": "Неверная цена"})
    if not ing.branch_item_id:
        name = request.POST.get("name", "").strip()
        if name:
            ing.name = name
    ing.save()
    return JsonResponse({"ok": True, "price": str(ing.display_price), "name": ing.display_name})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_ingredient_stock_update(request, ing_id):
    """Привязать позицию конструктора к ингредиенту склада."""
    ing = get_object_or_404(ConstructorIngredient, id=ing_id)
    if not _has_branch_access(request.user, ing.group.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    from techcards.models import Ingredient as _Ingredient
    wi_id = request.POST.get("warehouse_ingredient_id", "").strip()
    qty_raw = request.POST.get("write_off_qty", "1").strip() or "1"
    if wi_id:
        wi = get_object_or_404(_Ingredient, id=wi_id,
                                restaurant=ing.group.constructor.branch.restaurant)
        ing.warehouse_ingredient = wi
    else:
        ing.warehouse_ingredient = None
    try:
        ing.write_off_qty = Decimal(qty_raw)
    except Exception:
        ing.write_off_qty = Decimal("1")
    ing.save(update_fields=["warehouse_ingredient", "write_off_qty"])
    wi_name = ing.warehouse_ingredient.name_ru if ing.warehouse_ingredient else ""
    return JsonResponse({"ok": True, "wi_name": wi_name,
                         "write_off_qty": str(ing.write_off_qty)})


@require_POST
@login_required(login_url="dashboard:login")
def constructor_group_update(request, group_id):
    """Обновить min/max группы."""
    g = get_object_or_404(ConstructorGroup, id=group_id)
    if not _has_branch_access(request.user, g.constructor.branch, "menu"):
        return JsonResponse({"ok": False}, status=403)
    try:
        min_s = int(request.POST.get("min_select", g.min_select))
        max_s = int(request.POST.get("max_select", g.max_select))
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "error": "Неверные значения"})
    g.min_select = min_s
    g.max_select = max_s
    g.save()
    return JsonResponse({"ok": True, "min_select": g.min_select, "max_select": g.max_select})


# ── ОПРОС ЗАВЕДЕНИЙ: анализ ответов (только staff/superuser) ──────────────────

_SURVEY_STOPWORDS = set(
    "и в на не что как с по для это а но то же из у к о об от до или если когда "
    "все всё его их она он вы мы я бы ли уже очень просто можно нужно надо есть "
    "быть было были будет такой такие таких этого этом этой эти эту него нее "
    "себя свои свой своих тем при без ещё еще также только более менее чем "
    "чтобы который которые которых наш наша наши вам нам них им мне тебя тебе "
    "там тут здесь сейчас пока какой какая какие ну да нет каждый всего всех "
    "этих этим эта".split()
)


def _survey_top_words(responses, field, limit=8):
    import re
    from collections import Counter
    freq = Counter()
    for r in responses:
        text = (getattr(r, field) or "").lower()
        words = re.findall(r"[a-zа-яё0-9-]+", text)
        for w in words:
            if len(w) > 2 and w not in _SURVEY_STOPWORDS:
                freq[w] += 1
    return freq.most_common(limit)


@login_required(login_url="dashboard:login")
def survey_results(request):
    from public_site.models import SurveyResponse

    if not (request.user.is_staff or request.user.is_superuser):
        messages.error(request, "Недостаточно прав для просмотра опроса.")
        return redirect("dashboard:home")

    responses = list(SurveyResponse.objects.all())
    n = len(responses)
    avg_score = round(sum(r.score for r in responses) / n, 1) if n else 0

    histogram = [sum(1 for r in responses if r.score == i) for i in range(1, 11)]
    max_count = max(histogram) or 1

    skeptics   = sum(1 for r in responses if r.score <= 6)
    interested = sum(1 for r in responses if 7 <= r.score <= 8)
    ready      = sum(1 for r in responses if r.score >= 9)

    words_q1 = _survey_top_words(responses, "q1")
    words_q2 = _survey_top_words(responses, "q2")

    return render(request, "dashboard/survey_results.html", {
        "responses": responses,
        "n": n,
        "avg_score": avg_score,
        "histogram": list(zip(range(1, 11), histogram)),
        "max_count": max_count,
        "skeptics": skeptics,
        "interested": interested,
        "ready": ready,
        "words_q1": words_q1,
        "words_q2": words_q2,
    })
