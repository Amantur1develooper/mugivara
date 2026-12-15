from decimal import Decimal, InvalidOperation
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
from django.views.decorators.http import require_POST
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from urllib.parse import quote
from django.db.models import Sum, Count, Q, Max
from django.db import models as _models
from django.db import transaction

from . import stock as shop_stock
from core.phones import normalize as normalize_phone
from .models import (
    Store, StoreBranch, StoreCategory, StoreProduct,
    StoreStock, StoreOrder, StoreOrderItem, StoreMembership,
    Warehouse, WarehouseStock,
    StoreConstructor, StoreConstructorGroup, StoreConstructorIngredient, StoreConstructorOrderItem,
    ShopPrintConfig, ShopPrintJob, StorePromotion,
)
from . import orders as order_ops
from . import tg as shop_tg
from .print_jobs import create_order_print_job
from . import constructor_utils
from .pricing import PromoResolver
from . import access

LOGIN_URL = "dashboard:login"


# ── helpers ───────────────────────────────────────────────────────────────────

def _fmt(value):
    """Decimal → int если целое, иначе float без лишних нулей."""
    try:
        d = Decimal(str(value))
        return int(d) if d == d.to_integral_value() else float(d.normalize())
    except Exception:
        return value

def _user_stores(user):
    # Как и у ресторанов: суперадмин видит в кабинете все магазины,
    # иначе магазин без владельца недоступен никому. Отключённые записи
    # (is_active=False) доступа не дают — иначе «выключить сотрудника»
    # ничего бы не значило.
    if user.is_superuser:
        return Store.objects.all()
    ids = (StoreMembership.objects.filter(user=user, is_active=True)
           .values_list("store_id", flat=True))
    return Store.objects.filter(id__in=ids)


def _has_store_access(user, store, perm=None):
    """Пускать ли человека в магазин — и в этот раздел кабинета.

    perm=None значит «достаточно любого доступа», как проверяли всегда.
    Имя раздела из shops.access.PERMS сужает проверку.
    """
    return access.has_perm(user, getattr(store, "id", store), perm)


def _tg_id(raw):
    """Chat ID из формы: пусто → None, иначе целое. У групп оно отрицательное,
    поэтому обычный isdigit() не подходит."""
    raw = (raw or "").strip().replace(" ", "")
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _has_branch_access(user, branch, perm=None):
    """Пускать ли человека в эту точку — и в этот раздел.

    Главное отличие от прежней версии: кассир, которому выдали доступ к
    одной точке, во вторую больше не попадёт. Раньше проверка смотрела
    только на магазин, и ссылка на чужой филиал открывалась у всех.
    """
    return access.branch_allowed(user, branch, perm)


def _dec(val, default="0"):
    try:
        return Decimal(val or default)
    except InvalidOperation:
        return Decimal(default)


# ── HOME ──────────────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_home(request):
    if request.user.is_superuser:
        stores = Store.objects.all().prefetch_related("branches")
    else:
        stores = _user_stores(request.user).prefetch_related("branches")

    from django.db.models import Count as _Count, Q as _Q

    data = []
    for store in stores:
        branches_qs = store.branches.filter(is_active=True).order_by("name_ru")
        # Кассиру, которого пустили на одну точку, остальные точки магазина
        # в списке не показываем: иначе он видит и чужую выручку в плитках,
        # и ссылки, по которым его всё равно не пустят.
        branches_qs = access.filter_branches(request.user, branches_qs, store.id)
        branches_qs = branches_qs.annotate(
            total_products=_Count("stocks", distinct=True),
            out_of_stock=_Count("stocks", filter=_Q(stocks__qty=0), distinct=True),
            low_stock=_Count(
                "stocks",
                filter=_Q(stocks__qty__gt=0, stocks__qty__lte=3),
                distinct=True,
            ),
        )
        branches = list(branches_qs)
        new_orders = StoreOrder.objects.filter(
            branch__in=branches, status=StoreOrder.Status.NEW
        ).count()
        data.append({
            "store": store,
            "branches": branches,
            "new_orders": new_orders,
            # Кнопка «Сотрудники» — только владельцу: остальным её незачем
            # видеть, а нажать они всё равно не смогут.
            "can_staff": access.is_owner(request.user, store.id),
        })

    return render(request, "dashboard/shops/home.html", {"data": data})


# ── STORE EDIT ────────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_store_edit(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="settings"):
        return redirect("dashboard:shop_home")

    if request.method == "POST":
        name = request.POST.get("name_ru", "").strip()
        if name:
            store.name_ru = name
        store.about_ru = request.POST.get("about_ru", "").strip()
        store.youtube_url = request.POST.get("youtube_url", "").strip()
        store.order_phone = request.POST.get("order_phone", "").strip()
        store.is_active = request.POST.get("is_active") == "on"
        store.sell_out_of_stock_all = request.POST.get("sell_out_of_stock_all") == "on"
        if request.FILES.get("logo"):
            store.logo = request.FILES["logo"]
        store.save()
        messages.success(request, "Данные магазина сохранены")
        return redirect("dashboard:shop_store_edit", store_id=store.id)

    return render(request, "dashboard/shops/store_edit.html", {"store": store})


# ── BRANCH EDIT ───────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_branch_edit(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")

    if request.method == "POST":
        branch.name_ru          = request.POST.get("name_ru", branch.name_ru).strip()
        branch.address          = request.POST.get("address", "").strip()
        # Телефоны приводим к международному виду: на них держатся ссылки
        # WhatsApp, а местный набор «0700…» они не понимают.
        for field in ("phone", "phone2"):
            value, err = normalize_phone(request.POST.get(field, ""))
            if err:
                messages.error(request, f"{'Телефон' if field == 'phone' else 'WhatsApp 2'}: {err}")
            else:
                setattr(branch, field, value)
        branch.map_url          = request.POST.get("map_url", "").strip()
        branch.city             = request.POST.get("city", branch.city).strip()
        lat_raw = request.POST.get("lat", "").strip()
        lon_raw = request.POST.get("lon", "").strip()
        branch.lat = lat_raw if lat_raw else None
        branch.lon = lon_raw if lon_raw else None
        branch.show_stock_qty   = request.POST.get("show_stock_qty") == "on"
        branch.delivery_enabled = request.POST.get("delivery_enabled") == "on"
        branch.delivery_fee     = _dec(request.POST.get("delivery_fee"))
        branch.min_order_amount = _dec(request.POST.get("min_order_amount"))
        # часы работы
        branch.is_open_24h = request.POST.get("is_open_24h") == "on"
        ot = request.POST.get("open_time", "").strip()
        ct = request.POST.get("close_time", "").strip()
        branch.open_time  = ot or None
        branch.close_time = ct or None
        work_days_list = request.POST.getlist("work_days")
        branch.work_days = ",".join(work_days_list)
        # Telegram: уведомления о заказах. Поля на модели были давно, но задать
        # их можно было только через админку Django — владелец магазина до них
        # не доставал, поэтому уведомления на практике никому не приходили.
        branch.tg_group_chat_id   = _tg_id(request.POST.get("tg_group_chat_id"))
        branch.tg_thread_id       = _tg_id(request.POST.get("tg_thread_id"))
        branch.tg_manager_chat_id = _tg_id(request.POST.get("tg_manager_chat_id"))

        if request.FILES.get("cover_photo"):
            branch.cover_photo = request.FILES["cover_photo"]
        branch.save()
        messages.success(request, "Настройки филиала сохранены")
        return redirect("dashboard:shop_branch_edit", branch_id=branch.id)

    work_days_list = branch.work_days.split(",") if branch.work_days else ["0","1","2","3","4","5","6"]
    try:
        print_cfg = branch.print_config
    except ShopPrintConfig.DoesNotExist:
        print_cfg = None
    return render(request, "dashboard/shops/branch_edit.html", {
        "branch": branch, "store": branch.store,
        "work_days_list": work_days_list,
        "print_cfg": print_cfg,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_branch_toggle(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")
    branch.is_active = not branch.is_active
    branch.save(update_fields=["is_active"])
    return redirect("dashboard:shop_home")


# ── PRODUCTS ──────────────────────────────────────────────────────────────────

def _stock_totals(stocks):
    """Итоги по набору остатков: позиций, единиц, сумма в ценах и в себестоимости."""
    retail = cost = units = Decimal("0")
    zero = low = 0
    for s in stocks:
        qty = s.qty or Decimal("0")
        units  += qty
        retail += qty * (s.product.price or Decimal("0"))
        cost   += qty * (s.product.cost_price or Decimal("0"))
        if qty <= 0:
            zero += 1
        elif qty < 3:
            low += 1
    margin = retail - cost

    def money(v):
        """«1 283 115» — шестизначную сумму без разделителей не прочитать."""
        return f"{int(v):,}".replace(",", "\u00a0")

    return {
        "count":  len(stocks),
        "units":  units,
        "retail": retail,
        "cost":   cost,
        # потенциальная прибыль, если остаток продадут по текущим ценам
        "margin": margin,
        "retail_fmt": money(retail),
        "cost_fmt":   money(cost),
        "margin_fmt": money(margin),
        "units_fmt":  money(units) if units == units.to_integral_value() else f"{units.normalize():f}",
        "zero":   zero,
        "low":    low,
    }


@login_required(login_url=LOGIN_URL)
def shop_product_list(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return redirect("dashboard:shop_home")

    stocks = list(
        StoreStock.objects
        .filter(branch=branch)
        .select_related("product", "product__category")
        .order_by("product__category__sort_order", "product__id")
    )
    # Скрытую категорию тоже показываем, если в ней есть товары этого филиала:
    # раньше список шёл только по активным категориям, и выключенная категория
    # уносила с собой все свои товары — в кабинете их было не найти и не
    # вернуть, хотя в базе и в кассе они лежали на месте.
    stock_cat_ids = {s.product.category_id for s in stocks if s.product.category_id}
    categories = list(
        branch.store.categories
        .filter(Q(is_active=True) | Q(id__in=stock_cat_ids))
        .order_by("sort_order", "id")
    )

    # Группируем по категориям (включая пустые!)
    stock_map = {}
    for s in stocks:
        cid = s.product.category_id or 0
        stock_map.setdefault(cid, []).append(s)

    # Сколько товара лежит и на какую сумму. Считаем две суммы: по цене
    # продажи — столько магазин выручит, если продаст весь остаток; по
    # себестоимости — столько в этом остатке заморожено денег. Владельцу
    # нужны обе: первая отвечает «сколько это стоит», вторая «сколько я вложил».
    totals = _stock_totals(stocks)

    cat_sections = []
    for cat in categories:
        rows = stock_map.get(cat.id, [])
        cat_sections.append({"cat": cat, "stocks": rows, "totals": _stock_totals(rows)})
    uncat_stocks = stock_map.get(0, [])

    return render(request, "dashboard/shops/product_list.html", {
        "branch":       branch,
        "store":        branch.store,
        "stocks":       stocks,
        "categories":   categories,
        "cat_sections": cat_sections,
        "uncat_stocks": uncat_stocks,
        "uncat_totals": _stock_totals(uncat_stocks),
        "totals":       totals,
    })


@login_required(login_url=LOGIN_URL)
def shop_stock_export(request, branch_id):
    """Остатки филиала в .xlsx: что лежит, сколько и на какую сумму.

    Выгрузка, а не печать страницы: владельцу обычно нужно свести остаток
    с бухгалтерией или отправить учредителю, а для этого числа должны быть
    числами, по которым считает сам Excel.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return redirect("dashboard:shop_home")

    stocks = list(
        StoreStock.objects
        .filter(branch=branch)
        .select_related("product", "product__category")
        .order_by("product__category__sort_order", "product__category_id", "product__id")
    )

    wb = Workbook()
    ws = wb.active
    ws.title = "Остатки"

    head_fill = PatternFill("solid", fgColor="2F3B47")
    head_font = Font(bold=True, color="FFFFFF", size=11)
    cat_fill  = PatternFill("solid", fgColor="EEF1F4")
    total_fill = PatternFill("solid", fgColor="FFF4E5")
    thin = Side(style="thin", color="D5D9DE")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    money = "#,##0.00"
    number = "#,##0.###"

    title = f"{branch.store.name_ru} — {branch.name_ru}"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([f"Остатки на {timezone.localtime():%d.%m.%Y %H:%M}"])
    ws["A2"].font = Font(size=10, color="6B7280")
    ws.append([])

    columns = [
        ("Категория", 24), ("Товар", 40), ("Штрих-код", 16), ("Ед.", 8),
        ("Остаток", 12), ("Цена", 12), ("Себестоимость", 15),
        ("Сумма по цене", 16), ("Сумма по себестоимости", 22), ("Прибыль в остатке", 18),
    ]
    header_row = 4
    ws.append([c[0] for c in columns])
    for i, (_name, width) in enumerate(columns, start=1):
        ws.column_dimensions[get_column_letter(i)].width = width
        cell = ws.cell(row=header_row, column=i)
        cell.fill, cell.font, cell.border = head_fill, head_font, border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.freeze_panes = f"A{header_row + 1}"

    def write_rows(rows, cat_name):
        if not rows:
            return
        r = ws.max_row + 1
        ws.cell(row=r, column=1, value=cat_name).font = Font(bold=True)
        for i in range(1, len(columns) + 1):
            ws.cell(row=r, column=i).fill = cat_fill
        for st in rows:
            pr = st.product
            qty   = float(st.qty or 0)
            price = float(pr.price or 0)
            cost  = float(pr.cost_price or 0)
            ws.append([
                cat_name, pr.name_ru, pr.barcode, pr.get_unit_display(),
                qty, price, cost, qty * price, qty * cost, qty * (price - cost),
            ])
            row = ws.max_row
            ws.cell(row=row, column=5).number_format = number
            for col in (6, 7, 8, 9, 10):
                ws.cell(row=row, column=col).number_format = money
            for col in range(1, len(columns) + 1):
                ws.cell(row=row, column=col).border = border

    by_cat = {}
    for st in stocks:
        by_cat.setdefault(st.product.category, []).append(st)
    for cat in branch.store.categories.filter(is_active=True).order_by("sort_order", "id"):
        write_rows(by_cat.get(cat, []), cat.name_ru)
    write_rows(by_cat.get(None, []), "Без категории")

    t = _stock_totals(stocks)
    ws.append([])
    r = ws.max_row + 1
    ws.cell(row=r, column=1, value="ИТОГО").font = Font(bold=True, size=12)
    # «Позиций: 281», а не «281 позиций» — склонение числительного обошли,
    # чтобы не тащить в выгрузку правила русской грамматики
    ws.cell(row=r, column=2, value=f"Позиций: {t['count']}")
    ws.cell(row=r, column=5, value=float(t["units"])).number_format = number
    ws.cell(row=r, column=8,  value=float(t["retail"])).number_format = money
    ws.cell(row=r, column=9,  value=float(t["cost"])).number_format = money
    ws.cell(row=r, column=10, value=float(t["margin"])).number_format = money
    for col in range(1, len(columns) + 1):
        c = ws.cell(row=r, column=col)
        c.fill, c.border = total_fill, border
        c.font = Font(bold=True, size=11)

    ws.append([])
    ws.append(["Нулевой остаток, позиций", t["zero"]])
    ws.append(["Остаток меньше 3, позиций", t["low"]])

    safe = "".join(ch if ch.isalnum() or ch in " -_" else "_"
                   for ch in f"{branch.store.name_ru}-{branch.name_ru}").strip()
    filename = f"ostatki-{safe}-{timezone.localdate():%Y-%m-%d}.xlsx"

    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    # filename* с UTF-8: без него браузер режет кириллицу в имени файла
    response["Content-Disposition"] = (
        f"attachment; filename=stock.xlsx; filename*=UTF-8''{quote(filename)}")
    wb.save(response)
    return response


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_photo_rotate(request, stock_id):
    """Повернуть фото товара на 90°.

    Нужна даже при исправленном EXIF: часть снимков приходит вообще без
    тега ориентации (скриншоты, пересланное через мессенджер, фото из
    старых каталогов), и развернуть их автоматически не по чему.

    Файл перезаписываем на том же пути, а в ответе отдаём адрес с меткой
    времени — иначе браузер покажет из кэша старую, неповёрнутую картинку.
    """
    import time
    from io import BytesIO
    from PIL import Image, ImageOps
    from django.core.files.base import ContentFile

    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)

    product = stock.product
    if not product.photo:
        return JsonResponse({"ok": False, "error": "У товара нет фото"})

    # ROTATE_90 — против часовой («влево»), ROTATE_270 — по часовой («вправо»)
    turn = (Image.Transpose.ROTATE_90 if request.POST.get("dir") == "left"
            else Image.Transpose.ROTATE_270)
    try:
        with product.photo.open("rb") as fh:
            img = Image.open(fh)
            img = (ImageOps.exif_transpose(img) or img).convert("RGB")
            img = img.transpose(turn)
            buf = BytesIO()
            img.save(buf, format="WEBP", quality=85, method=6)
        buf.seek(0)
        name = product.photo.name
        storage = product.photo.storage
        if storage.exists(name):
            storage.delete(name)
        storage.save(name, ContentFile(buf.read()))
    except Exception:
        return JsonResponse({"ok": False, "error": "Не удалось повернуть фото"})

    return JsonResponse({"ok": True, "photo_url": f"{product.photo.url}?v={int(time.time())}"})


@login_required(login_url=LOGIN_URL)
def shop_price_tags(request, branch_id):
    """Ценники филиала одним PDF: печатают, режут и ставят к товару.

    Печатаем всё, у чего есть цена. Товары с нулевой ценой пропускаем —
    ценник без цены на полке хуже, чем его отсутствие; ?all=1 включает их
    в выдачу, если нужно напечатать заготовки.
    """
    from io import BytesIO
    from .pricetags import DEFAULT_LAYOUT, LAYOUTS, build_pdf

    branch = get_object_or_404(StoreBranch.objects.select_related("store"), id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return redirect("dashboard:shop_home")

    stocks = (StoreStock.objects
              .filter(branch=branch, product__is_active=True)
              .select_related("product", "product__category")
              .order_by("product__category__sort_order", "product__category_id",
                        "product__name_ru"))

    cat = (request.GET.get("cat") or "").strip()
    if cat.isdigit():
        stocks = stocks.filter(product__category_id=int(cat))
    include_zero = request.GET.get("all") == "1"

    rows = []
    for st in stocks:
        p = st.product
        if not include_zero and not p.price:
            continue
        rows.append({
            "name":  p.name_ru,
            "price": p.price,
            "unit":  f"за {p.get_unit_display()}",
        })

    buf = BytesIO()
    # размер ценника: ?size=big — прежние 90×50 под старые держатели
    size = (request.GET.get("size") or "").strip()
    size = size if size in LAYOUTS else DEFAULT_LAYOUT
    build_pdf(buf, rows, title=f"Ценники — {branch.store.name_ru}, {branch.name_ru}",
              layout=size)
    buf.seek(0)

    safe = "".join(ch if ch.isalnum() or ch in " -_" else "_"
                   for ch in f"{branch.store.name_ru}-{branch.name_ru}").strip()
    filename = f"cenniki-{safe}-{timezone.localdate():%Y-%m-%d}.pdf"
    response = HttpResponse(buf.getvalue(), content_type="application/pdf")
    response["Content-Disposition"] = (
        f"attachment; filename=pricetags.pdf; filename*=UTF-8''{quote(filename)}")
    return response


# ── СТОП-ЛИСТ ────────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_stop_list(request, branch_id):
    """Быстрый список товаров филиала с переключателем «стоп» — временно
    не продавать, не трогая остаток на складе."""
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return redirect("dashboard:shop_home")

    stocks = (
        StoreStock.objects
        # товары «только для Собери сам» (sell_direct=False) тут не нужны —
        # они и так не продаются напрямую, стоп-лист для них не имеет смысла.
        .filter(branch=branch, product__sell_direct=True)
        .select_related("product", "product__category")
        .order_by("product__category__sort_order", "product__id")
    )
    stopped_count = sum(1 for s in stocks if s.is_stopped)

    return render(request, "dashboard/shops/stop_list.html", {
        "branch": branch,
        "store": branch.store,
        "stocks": stocks,
        "stopped_count": stopped_count,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_stop_toggle(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    stock.is_stopped = not stock.is_stopped
    stock.save(update_fields=["is_stopped"])
    return JsonResponse({"ok": True, "is_stopped": stock.is_stopped})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_stock_update(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    try:
        qty = Decimal(request.POST.get("qty", ""))
        if qty < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректное значение"})
    stock.qty = qty
    stock.save(update_fields=["qty"])
    return JsonResponse({"ok": True, "qty": _fmt(stock.qty)})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_price_update(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    try:
        price = Decimal(request.POST.get("price", ""))
        if price < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректная цена"})
    stock.product.price = price
    stock.product.save(update_fields=["price"])
    return JsonResponse({"ok": True, "price": _fmt(price)})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_cost_price_update(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="stock"):
        return JsonResponse({"ok": False}, status=403)
    try:
        cost_price = Decimal(request.POST.get("cost_price", ""))
        if cost_price < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректная себестоимость"})
    product = stock.product
    product.cost_price = cost_price
    product.save(update_fields=["cost_price"])
    return JsonResponse({
        "ok": True,
        "cost_price": _fmt(product.cost_price),
        "margin": _fmt(product.margin),
        "margin_pct": _fmt(product.margin_pct),
    })


# ── PRODUCT ADD / EDIT / DELETE / TOGGLE ─────────────────────────────────────

@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_add(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)

    name_ru = request.POST.get("name_ru", "").strip()
    if not name_ru:
        return JsonResponse({"ok": False, "error": "Укажите название товара"})

    category_id = request.POST.get("category_id") or None
    category = None
    if category_id:
        try:
            category = StoreCategory.objects.get(id=category_id, store=branch.store)
        except StoreCategory.DoesNotExist:
            pass

    product = StoreProduct(
        store=branch.store,
        category=category,
        name_ru=name_ru,
        name_ky=request.POST.get("name_ky", "").strip(),
        name_en=request.POST.get("name_en", "").strip(),
        description_ru=request.POST.get("description_ru", "").strip(),
        price=_dec(request.POST.get("price", "0")),
        cost_price=_dec(request.POST.get("cost_price", "0")),
        unit=request.POST.get("unit", "pcs"),
        barcode=request.POST.get("barcode", "").strip(),
        is_active=True,
    )
    if request.FILES.get("photo"):
        product.photo = request.FILES["photo"]
    product.save()

    qty = _dec(request.POST.get("qty", "0"))
    stock = StoreStock.objects.create(branch=branch, product=product, qty=qty)

    return JsonResponse({
        "ok": True,
        "stock_id": stock.id,
        "cost_price": _fmt(product.cost_price),
        "margin": _fmt(product.margin),
        "margin_pct": _fmt(product.margin_pct),
        "product_id": product.id,
        "name_ru": product.name_ru,
        "name_ky": product.name_ky,
        "name_en": product.name_en,
        "price": _fmt(product.price),
        "qty": _fmt(stock.qty),
        "unit": product.unit,
        "unit_display": product.get_unit_display(),
        "photo_url": product.photo.url if product.photo else "",
        "is_active": product.is_active,
        "category_id": category.id if category else 0,
        "barcode": product.barcode,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_edit(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)

    product = stock.product
    name_ru = request.POST.get("name_ru", "").strip()
    if name_ru:
        product.name_ru = name_ru
    product.name_ky = request.POST.get("name_ky", "").strip()
    product.name_en = request.POST.get("name_en", "").strip()
    product.description_ru = request.POST.get("description_ru", product.description_ru).strip()
    product.price = _dec(request.POST.get("price", str(product.price)))
    product.cost_price = _dec(request.POST.get("cost_price", str(product.cost_price)))
    product.unit = request.POST.get("unit", product.unit)

    category_id = request.POST.get("category_id") or None
    if category_id:
        try:
            product.category = StoreCategory.objects.get(id=category_id, store=stock.branch.store)
        except StoreCategory.DoesNotExist:
            product.category = None
    else:
        product.category = None

    product.barcode = request.POST.get("barcode", "").strip()
    if request.FILES.get("photo"):
        product.photo = request.FILES["photo"]
    product.save()

    stock.qty = _dec(request.POST.get("qty", str(stock.qty)))
    stock.save(update_fields=["qty"])

    return JsonResponse({
        "ok": True,
        "name_ru": product.name_ru,
        "name_ky": product.name_ky,
        "name_en": product.name_en,
        "price": _fmt(product.price),
        "cost_price": _fmt(product.cost_price),
        "margin": _fmt(product.margin),
        "margin_pct": _fmt(product.margin_pct),
        "qty": _fmt(stock.qty),
        "unit_display": product.get_unit_display(),
        "photo_url": product.photo.url if product.photo else "",
        "category_id": product.category_id or 0,
        "barcode": product.barcode,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_delete(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    try:
        stock.product.delete()
    except Exception:
        return JsonResponse({"ok": False, "error": "Товар используется в заказах и не может быть удалён"})
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_toggle(request, stock_id):
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    p = stock.product
    p.is_active = not p.is_active
    p.save(update_fields=["is_active"])
    return JsonResponse({"ok": True, "is_active": p.is_active})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_sell_toggle(request, stock_id):
    """Вкл/выкл «продаётся отдельно» — выключенный товар пропадает из витрины
    и обычной сетки кассы, но остаётся доступен как ингредиент в «Собери сам»."""
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    p = stock.product
    p.sell_direct = not p.sell_direct
    p.save(update_fields=["sell_direct"])
    return JsonResponse({"ok": True, "sell_direct": p.sell_direct})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_product_preorder_toggle(request, stock_id):
    """Вкл/выкл «продавать без остатка» — товар остаётся доступен для покупки
    (на сайте и в кассе), даже если остаток на складе филиала равен нулю."""
    stock = get_object_or_404(StoreStock, id=stock_id)
    if not _has_branch_access(request.user, stock.branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    p = stock.product
    p.sell_out_of_stock = not p.sell_out_of_stock
    p.save(update_fields=["sell_out_of_stock"])
    return JsonResponse({"ok": True, "sell_out_of_stock": p.sell_out_of_stock})


# ── ОТДЕЛЬНЫЙ СКЛАД СЕТИ (не привязан к филиалу) ─────────────────────────────

def _get_or_create_warehouse(store):
    wh = store.warehouses.filter(is_active=True).order_by("id").first()
    if not wh:
        wh = Warehouse.objects.create(store=store, name="Основной склад")
    return wh


@login_required(login_url=LOGIN_URL)
def shop_warehouse(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="stock"):
        return redirect("dashboard:shop_home")

    warehouse = _get_or_create_warehouse(store)

    # На складе должна быть строка под каждый товар сети (даже с qty=0)
    existing_ids = set(warehouse.stocks.values_list("product_id", flat=True))
    missing = store.products.exclude(id__in=existing_ids)
    if missing.exists():
        WarehouseStock.objects.bulk_create(
            [WarehouseStock(warehouse=warehouse, product=p) for p in missing],
            ignore_conflicts=True,
        )

    wstocks = list(
        WarehouseStock.objects
        .filter(warehouse=warehouse)
        .select_related("product", "product__category")
        .order_by("product__category__sort_order", "product__id")
    )
    branches = list(store.branches.filter(is_active=True).order_by("name_ru"))

    # Остатки по филиалам — чтобы сразу видеть, где склад сети, а где что лежит в точках,
    # и можно было двигать товар в обе стороны.
    branch_stocks_map = {}
    for s in StoreStock.objects.filter(branch__store=store).only("id", "branch_id", "product_id", "qty"):
        branch_stocks_map.setdefault(s.product_id, {})[s.branch_id] = {"id": s.id, "qty": s.qty}

    for ws in wstocks:
        per_branch = []
        for b in branches:
            info = branch_stocks_map.get(ws.product_id, {}).get(b.id)
            per_branch.append({
                "branch": b,
                "stock_id": info["id"] if info else None,
                "qty": info["qty"] if info else Decimal("0"),
            })
        ws.per_branch = per_branch

    return render(request, "dashboard/shops/warehouse.html", {
        "store": store,
        "warehouse": warehouse,
        "wstocks": wstocks,
        "branches": branches,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_warehouse_stock_update(request, wstock_id):
    wstock = get_object_or_404(WarehouseStock, id=wstock_id)
    if not _has_store_access(request.user, wstock.warehouse.store, perm="stock"):
        return JsonResponse({"ok": False}, status=403)
    try:
        qty = Decimal(request.POST.get("qty", ""))
        if qty < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректное значение"})
    wstock.qty = qty
    wstock.save(update_fields=["qty"])
    return JsonResponse({"ok": True, "qty": _fmt(wstock.qty)})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_warehouse_cost_update(request, wstock_id):
    wstock = get_object_or_404(WarehouseStock, id=wstock_id)
    if not _has_store_access(request.user, wstock.warehouse.store, perm="stock"):
        return JsonResponse({"ok": False}, status=403)
    try:
        cost_price = Decimal(request.POST.get("cost_price", ""))
        if cost_price < 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Некорректная себестоимость"})
    product = wstock.product
    product.cost_price = cost_price
    product.save(update_fields=["cost_price"])
    return JsonResponse({
        "ok": True,
        "cost_price": _fmt(product.cost_price),
        "margin": _fmt(product.margin),
        "margin_pct": _fmt(product.margin_pct),
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_warehouse_transfer(request, wstock_id):
    """Переместить количество со склада в остаток филиала."""
    wstock = get_object_or_404(WarehouseStock, id=wstock_id)
    store = wstock.warehouse.store
    if not _has_store_access(request.user, store, perm="stock"):
        return JsonResponse({"ok": False}, status=403)

    branch_id = request.POST.get("branch_id")
    branch = get_object_or_404(StoreBranch, id=branch_id, store=store)
    try:
        qty = Decimal(request.POST.get("qty", ""))
        if qty <= 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Укажите количество для перемещения"})

    if qty > wstock.qty:
        return JsonResponse({"ok": False, "error": "На складе недостаточно товара"})

    wstock.qty = wstock.qty - qty
    wstock.save(update_fields=["qty"])

    branch_stock, _created = StoreStock.objects.get_or_create(
        branch=branch, product=wstock.product, defaults={"qty": 0},
    )
    branch_stock.qty = branch_stock.qty + qty
    branch_stock.save(update_fields=["qty"])

    return JsonResponse({
        "ok": True,
        "warehouse_qty": _fmt(wstock.qty),
        "branch_qty": _fmt(branch_stock.qty),
        "branch_name": branch.name_ru,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_warehouse_pull(request, stock_id):
    """Переместить количество из остатка филиала обратно на склад сети."""
    stock = get_object_or_404(StoreStock, id=stock_id)
    store = stock.branch.store
    if not _has_store_access(request.user, store, perm="stock"):
        return JsonResponse({"ok": False}, status=403)

    try:
        qty = Decimal(request.POST.get("qty", ""))
        if qty <= 0:
            raise ValueError
    except Exception:
        return JsonResponse({"ok": False, "error": "Укажите количество для перемещения"})

    if qty > stock.qty:
        return JsonResponse({"ok": False, "error": "В филиале недостаточно товара"})

    stock.qty = stock.qty - qty
    stock.save(update_fields=["qty"])

    warehouse = _get_or_create_warehouse(store)
    wstock, _created = WarehouseStock.objects.get_or_create(
        warehouse=warehouse, product=stock.product, defaults={"qty": 0},
    )
    wstock.qty = wstock.qty + qty
    wstock.save(update_fields=["qty"])

    return JsonResponse({
        "ok": True,
        "branch_qty": _fmt(stock.qty),
        "warehouse_qty": _fmt(wstock.qty),
    })


# ── ПЕЧАТЬ ЧЕКОВ НА ФИЗИЧЕСКИЙ ПРИНТЕР ───────────────────────────────────────

@require_POST
@login_required(login_url=LOGIN_URL)
def shop_print_save(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")
    cfg, _created = ShopPrintConfig.objects.get_or_create(branch=branch)
    cfg.enabled         = request.POST.get("enabled") == "1"
    cfg.windows_printer = request.POST.get("windows_printer", "").strip()
    cfg.print_mode      = request.POST.get("print_mode", "image")
    cfg.codepage        = request.POST.get("codepage", "cp866")
    if request.POST.get("regen_token"):
        import secrets
        cfg.token = secrets.token_urlsafe(32)
    cfg.save()
    messages.success(request, "Настройки печати сохранены")
    return redirect("dashboard:shop_branch_edit", branch_id=branch.id)


@login_required(login_url=LOGIN_URL)
def shop_print_config_dl(request, branch_id):
    """Скачать shop_config.json для агента печати."""
    import json as _json
    from django.http import HttpResponse
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")
    cfg, _created = ShopPrintConfig.objects.get_or_create(branch=branch)
    server_url = request.scheme + "://" + request.get_host()
    data = {
        "server_url": server_url,
        "token": cfg.token,
        "printer": cfg.windows_printer or "XPrinter XP-80C",
        "poll_interval": 3,
        "heartbeat_interval": 30,
        "print_mode": cfg.print_mode,
        "codepage": cfg.codepage,
        "print_width": 384,
    }
    content = _json.dumps(data, ensure_ascii=False, indent=2)
    resp = HttpResponse(content, content_type="application/json")
    resp["Content-Disposition"] = 'attachment; filename="shop_config.json"'
    return resp


@login_required(login_url=LOGIN_URL)
def shop_print_agent_dl(request, branch_id):
    """Скачать shop_agent.py."""
    from django.http import FileResponse, HttpResponse
    from pathlib import Path
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")
    agent_path = Path(__file__).resolve().parent / "shop_agent.py"
    if not agent_path.exists():
        return HttpResponse("shop_agent.py not found on server", status=404)
    resp = FileResponse(open(agent_path, "rb"), content_type="text/plain")
    resp["Content-Disposition"] = 'attachment; filename="shop_agent.py"'
    return resp


# ── CATEGORY LIST PAGE ───────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_category_list(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return redirect("dashboard:shop_home")
    categories = branch.store.categories.order_by("sort_order", "id")
    # product count per category
    from django.db.models import Count
    counts = (
        StoreStock.objects
        .filter(branch=branch, product__is_active=True)
        .values("product__category_id")
        .annotate(n=Count("id"))
    )
    count_map = {r["product__category_id"]: r["n"] for r in counts}
    cats_with_count = [(cat, count_map.get(cat.id, 0)) for cat in categories]
    return render(request, "dashboard/shops/category_list.html", {
        "branch": branch,
        "store": branch.store,
        "cats_with_count": cats_with_count,
    })


# ── CATEGORY ADD / RENAME / DELETE ────────────────────────────────────────────

@require_POST
@login_required(login_url=LOGIN_URL)
def shop_category_add(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name_ru", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Укажите название категории"})
    max_order = branch.store.categories.aggregate(m=Max("sort_order"))["m"] or 0
    cat = StoreCategory.objects.create(
        store=branch.store,
        name_ru=name,
        sort_order=max_order + 10,
        is_active=True,
    )
    return JsonResponse({"ok": True, "id": cat.id, "name_ru": cat.name_ru})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_category_rename(request, category_id):
    cat = get_object_or_404(StoreCategory, id=category_id)
    if not _has_store_access(request.user, cat.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name_ru", "").strip()
    if not name:
        return JsonResponse({"ok": False, "error": "Название не может быть пустым"})
    cat.name_ru = name
    cat.save(update_fields=["name_ru"])
    return JsonResponse({"ok": True, "name_ru": cat.name_ru})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_category_delete(request, category_id):
    cat = get_object_or_404(StoreCategory, id=category_id)
    if not _has_store_access(request.user, cat.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    cat.delete()   # StoreProduct.category = SET_NULL, товары остаются
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_category_reorder(request, branch_id):
    """Принимает order=id1,id2,id3 и обновляет sort_order категорий."""
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    ids_raw = request.POST.get("order", "")
    try:
        ids = [int(x) for x in ids_raw.split(",") if x.strip()]
    except ValueError:
        return JsonResponse({"ok": False, "error": "bad ids"})
    store = branch.store
    for i, cat_id in enumerate(ids):
        StoreCategory.objects.filter(id=cat_id, store=store).update(sort_order=i * 10)
    return JsonResponse({"ok": True})


# ── ORDERS ────────────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_orders(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="orders"):
        return redirect("dashboard:shop_home")

    status_filter = request.GET.get("status", "")
    qs = StoreOrder.objects.filter(branch=branch).prefetch_related("items__product", "constructor_items")
    if status_filter:
        qs = qs.filter(status=status_filter)
    orders = qs.order_by("-created_at")[:100]

    return render(request, "dashboard/shops/orders.html", {
        "branch": branch,
        "store": branch.store,
        "orders": orders,
        "status_filter": status_filter,
        "status_choices": StoreOrder.Status.choices,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_order_status(request, order_id):
    order = get_object_or_404(StoreOrder, id=order_id)
    if not _has_branch_access(request.user, order.branch, perm="orders"):
        return redirect("dashboard:shop_home")
    new_status = request.POST.get("status")
    if new_status in dict(StoreOrder.Status.choices):
        for note in order_ops.apply_status(order, new_status, actor="кабинет"):
            if "не хватило" in note.lower() or "нехват" in note.lower():
                messages.warning(request, note)
    return redirect("dashboard:shop_orders", branch_id=order.branch_id)


# ── АКЦИИ (скидка по дням недели) ────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_promotions(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="catalog"):
        return redirect("dashboard:shop_home")

    promotions = (
        StorePromotion.objects
        .filter(store=store)
        .prefetch_related("categories")
        .order_by("weekday", "-discount_percent")
    )
    categories = store.categories.filter(is_active=True).order_by("sort_order", "name_ru")

    import json as _j
    weekday_labels = [label for _val, label in StorePromotion.Weekday.choices]

    return render(request, "dashboard/shops/promotions.html", {
        "store": store,
        "promotions": promotions,
        "categories": categories,
        "weekdays": StorePromotion.Weekday.choices,
        "weekdays_json": _j.dumps(weekday_labels, ensure_ascii=False),
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_promotion_add(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)

    name = (request.POST.get("name") or "").strip()
    try:
        weekday = int(request.POST.get("weekday"))
        assert 0 <= weekday <= 6
    except (TypeError, ValueError, AssertionError):
        return JsonResponse({"ok": False, "error": "Выберите день недели"})

    try:
        percent = int(request.POST.get("discount_percent"))
        assert 1 <= percent <= 90
    except (TypeError, ValueError, AssertionError):
        return JsonResponse({"ok": False, "error": "Скидка должна быть от 1 до 90%"})

    apply_to_all = request.POST.get("apply_to_all") == "1"
    cat_ids = [int(c) for c in request.POST.getlist("categories") if c.isdigit()]

    if not apply_to_all and not cat_ids:
        return JsonResponse({"ok": False, "error": "Выберите категории или включите «На все товары»"})

    promo = StorePromotion.objects.create(
        store=store, name=name, weekday=weekday,
        apply_to_all=apply_to_all, discount_percent=percent, is_active=True,
    )
    if not apply_to_all:
        cats = StoreCategory.objects.filter(store=store, id__in=cat_ids)
        promo.categories.set(cats)

    return JsonResponse({
        "ok": True, "id": promo.id,
        "weekday_display": promo.get_weekday_display(),
        "scope": "На все товары" if apply_to_all else ", ".join(c.name_ru for c in promo.categories.all()),
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_promotion_toggle(request, promo_id):
    promo = get_object_or_404(StorePromotion, id=promo_id)
    if not _has_store_access(request.user, promo.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    promo.is_active = not promo.is_active
    promo.save(update_fields=["is_active"])
    return JsonResponse({"ok": True, "is_active": promo.is_active})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_promotion_delete(request, promo_id):
    promo = get_object_or_404(StorePromotion, id=promo_id)
    if not _has_store_access(request.user, promo.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    promo.delete()
    return JsonResponse({"ok": True})


# ── КОНСТРУКТОР «СОБЕРИ САМ» ────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_constructor_list(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="catalog"):
        return redirect("dashboard:shop_home")

    constructors = (
        StoreConstructor.objects
        .filter(store=store)
        .prefetch_related("groups__ingredients__product")
        .order_by("sort_order", "id")
    )
    products = (
        StoreProduct.objects
        .filter(store=store, is_active=True)
        .select_related("category")
        .order_by("category__sort_order", "name_ru")
    )
    return render(request, "dashboard/shops/constructor.html", {
        "store": store,
        "constructors": constructors,
        "products": products,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_add(request, store_id):
    store = get_object_or_404(Store, id=store_id)
    if not _has_store_access(request.user, store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    name = request.POST.get("name", "").strip()
    desc = request.POST.get("description", "").strip()
    bp   = _dec(request.POST.get("base_price", "0"))
    if not name:
        return JsonResponse({"ok": False, "error": "Введите название"})
    cx = StoreConstructor.objects.create(store=store, name=name, description=desc, base_price=bp)
    photo = request.FILES.get("photo")
    if photo:
        cx.photo = photo
        cx.save()
    return JsonResponse({"ok": True, "id": cx.id, "name": cx.name, "base_price": _fmt(cx.base_price),
                          "photo_url": cx.photo.url if cx.photo else ""})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_photo_update(request, cx_id):
    cx = get_object_or_404(StoreConstructor, id=cx_id)
    if not _has_store_access(request.user, cx.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    photo = request.FILES.get("photo")
    if not photo:
        return JsonResponse({"ok": False, "error": "Нет файла"})
    cx.photo = photo
    cx.save()
    return JsonResponse({"ok": True, "photo_url": cx.photo.url})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_delete(request, cx_id):
    cx = get_object_or_404(StoreConstructor, id=cx_id)
    if not _has_store_access(request.user, cx.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    cx.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_toggle(request, cx_id):
    cx = get_object_or_404(StoreConstructor, id=cx_id)
    if not _has_store_access(request.user, cx.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    cx.is_active = not cx.is_active
    cx.save(update_fields=["is_active"])
    return JsonResponse({"ok": True, "is_active": cx.is_active})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_group_add(request, cx_id):
    cx = get_object_or_404(StoreConstructor, id=cx_id)
    if not _has_store_access(request.user, cx.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    name  = request.POST.get("name", "").strip()
    min_s = int(request.POST.get("min_select", 1) or 1)
    max_s = int(request.POST.get("max_select", 1) or 1)
    if not name:
        return JsonResponse({"ok": False, "error": "Введите название группы"})
    g = StoreConstructorGroup.objects.create(constructor=cx, name=name, min_select=min_s, max_select=max_s)
    return JsonResponse({"ok": True, "id": g.id, "name": g.name, "min_select": g.min_select, "max_select": g.max_select})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_group_update(request, group_id):
    g = get_object_or_404(StoreConstructorGroup, id=group_id)
    if not _has_store_access(request.user, g.constructor.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    try:
        min_s = int(request.POST.get("min_select", g.min_select))
        max_s = int(request.POST.get("max_select", g.max_select))
    except (ValueError, TypeError):
        return JsonResponse({"ok": False, "error": "Неверные значения"})
    g.min_select = min_s
    g.max_select = max_s
    g.save(update_fields=["min_select", "max_select"])
    return JsonResponse({"ok": True, "min_select": g.min_select, "max_select": g.max_select})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_group_delete(request, group_id):
    g = get_object_or_404(StoreConstructorGroup, id=group_id)
    if not _has_store_access(request.user, g.constructor.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    g.delete()
    return JsonResponse({"ok": True})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_ingredient_add(request, group_id):
    """Добавить товар магазина как элемент группы конструктора."""
    g = get_object_or_404(StoreConstructorGroup, id=group_id)
    store = g.constructor.store
    if not _has_store_access(request.user, store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    product = get_object_or_404(StoreProduct, id=request.POST.get("product_id"), store=store)
    if StoreConstructorIngredient.objects.filter(group=g, product=product).exists():
        return JsonResponse({"ok": False, "error": "Уже добавлено"})
    write_off = _dec(request.POST.get("write_off_qty", "1"), "1")
    ing = StoreConstructorIngredient.objects.create(group=g, product=product, write_off_qty=write_off)
    return JsonResponse({
        "ok": True, "id": ing.id,
        "name": product.name_ru,
        "price": _fmt(ing.display_price),
        "photo_url": product.photo.url if product.photo else "",
        "write_off_qty": _fmt(ing.write_off_qty),
        "product_id": product.id,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_ingredient_update(request, ing_id):
    """Обновить цену (override) и/или кол-во списания со склада филиала."""
    ing = get_object_or_404(StoreConstructorIngredient, id=ing_id)
    if not _has_store_access(request.user, ing.group.constructor.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    price_raw = request.POST.get("price_override", None)
    if price_raw is not None:
        price_raw = price_raw.strip()
        if price_raw == "":
            ing.price_override = None
        else:
            try:
                ing.price_override = Decimal(price_raw)
            except InvalidOperation:
                return JsonResponse({"ok": False, "error": "Неверная цена"})
    wq_raw = request.POST.get("write_off_qty", None)
    if wq_raw is not None:
        ing.write_off_qty = _dec(wq_raw, "1")
    ing.save()
    return JsonResponse({"ok": True, "price": _fmt(ing.display_price), "write_off_qty": _fmt(ing.write_off_qty)})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_constructor_ingredient_delete(request, ing_id):
    ing = get_object_or_404(StoreConstructorIngredient, id=ing_id)
    if not _has_store_access(request.user, ing.group.constructor.store, perm="catalog"):
        return JsonResponse({"ok": False}, status=403)
    ing.delete()
    return JsonResponse({"ok": True})


# ── POS ───────────────────────────────────────────────────────────────────────

def _constructors_json(store):
    """Данные конструкторов «Собери сам» (аналог CX_DATA в меню ресторана).
    Общая логика вынесена в constructor_utils — использует и касса, и витрина."""
    return constructor_utils.constructors_json(store)


@login_required(login_url=LOGIN_URL)
def shop_pos(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="pos"):
        return redirect("dashboard:shop_home")

    categories = list(branch.store.categories.filter(is_active=True).order_by("sort_order", "id"))
    stocks = list(
        StoreStock.objects
        # sell_direct=False — товар только для «Собери сам» (лента, упаковка и т.п.),
        # в обычной сетке кассы для прямой продажи не показывается.
        .filter(branch=branch, product__is_active=True, product__sell_direct=True)
        .select_related("product", "product__category")
        .order_by("product__category__sort_order", "product__id")
    )
    # Акция на сегодня — считаем один раз и подставляем цену в каждую позицию кассы
    promo = PromoResolver(branch.store)
    for s in stocks:
        s.promo_price, s.promo_percent = promo.price_for(s.product)
    # Live online orders (NEW / CONFIRMED)
    live_orders = (
        StoreOrder.objects
        .filter(branch=branch, status__in=[StoreOrder.Status.NEW, StoreOrder.Status.CONFIRMED])
        .prefetch_related("items__product", "constructor_items")
        .order_by("created_at")
    )
    has_constructors = StoreConstructor.objects.filter(store=branch.store, is_active=True).exists()
    return render(request, "dashboard/shops/pos.html", {
        "branch":      branch,
        "store":       branch.store,
        "categories":  categories,
        "stocks":      stocks,
        "live_orders": live_orders,
        "has_constructors":  has_constructors,
        "constructors_json": _constructors_json(branch.store) if has_constructors else "{}",
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_pos_order_create(request, branch_id):
    import json as _j
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="pos"):
        return JsonResponse({"ok": False}, status=403)

    try:
        data = _j.loads(request.body)
    except Exception:
        return JsonResponse({"ok": False, "error": "bad json"}, status=400)

    items_data     = data.get("items", [])
    cx_items_data  = data.get("cx_items", [])
    payment_method = data.get("payment", "cash")
    comment        = (data.get("comment") or "").strip()

    if not items_data and not cx_items_data:
        return JsonResponse({"ok": False, "error": "Нет позиций"}, status=400)

    # Продажа на кассе — одна операция: заказ, позиции, списание со склада
    # и итоги. Без этого сигнал о новом заказе срабатывал сразу после
    # создания пустой строки заказа, и в Telegram уходила карточка без
    # товаров и с нулевой суммой.
    with transaction.atomic():
        order = StoreOrder.objects.create(
            branch=branch,
            order_type=StoreOrder.Type.PICKUP,
            mode=StoreOrder.Mode.IN_STORE,
            status=StoreOrder.Status.DONE,
            payment_method=payment_method,
            comment=comment,
            phone="-",
        )

        promo = PromoResolver(branch.store)
        subtotal = Decimal("0")
        for it in items_data:
            try:
                # Отдельная точка сохранения на позицию: сбой одной строки не
                # должен рушить всю продажу, а внутри общей транзакции без неё
                # следующий запрос упал бы на «сломанной» транзакции.
                with transaction.atomic():
                    stock = StoreStock.objects.select_related("product", "product__category").get(
                        id=int(it["stock_id"]), branch=branch, product__is_active=True
                    )
                    if stock.is_stopped or not stock.product.sell_direct:
                        continue
                    qty = max(Decimal("1"), Decimal(str(it.get("qty", 1))))
                    price = promo.price_for(stock.product)[0]
                    line = price * qty
                    StoreOrderItem.objects.create(
                        order=order, product=stock.product,
                        qty=qty, unit=stock.product.unit, price=price, line_total=line,
                    )
                    subtotal += line
                    # Decrement stock (don't go below 0)
                    stock.qty = max(Decimal("0"), stock.qty - qty)
                    stock.save(update_fields=["qty"])
            except Exception:
                continue

        # ── «Собери сам»: считаем цену на сервере и списываем со склада филиала ──
        if cx_items_data:
            for cx_it in cx_items_data:
                try:
                    cx = StoreConstructor.objects.get(id=int(cx_it["cx_id"]), store=branch.store, is_active=True)
                except (StoreConstructor.DoesNotExist, KeyError, ValueError, TypeError):
                    continue
                qty = max(Decimal("1"), Decimal(str(cx_it.get("qty", 1))))
                selections = cx_it.get("selections") or {}

                unit_price = cx.base_price
                snapshot = []
                wh_deductions = {}  # product_id -> qty to deduct

                for g in cx.groups.all():
                    sel_map = selections.get(str(g.id)) or {}
                    ings_snap = []
                    for ing_id_str, ing_qty in sel_map.items():
                        ing_qty = int(ing_qty or 0)
                        if ing_qty <= 0:
                            continue
                        try:
                            ci = StoreConstructorIngredient.objects.select_related("product").get(
                                id=int(ing_id_str), group=g, is_active=True,
                            )
                        except (StoreConstructorIngredient.DoesNotExist, ValueError):
                            continue
                        unit_price += ci.display_price * ing_qty
                        ings_snap.append({
                            "id": ci.id, "name": ci.product.name_ru,
                            "price": _fmt(ci.display_price), "qty": ing_qty,
                            "product_id": ci.product_id, "write_off_qty": _fmt(ci.write_off_qty),
                        })
                        wh_deductions[ci.product_id] = wh_deductions.get(ci.product_id, Decimal("0")) \
                            + (ci.write_off_qty * ing_qty)
                    if ings_snap:
                        snapshot.append({"gid": g.id, "gname": g.name, "ings": ings_snap})

                line_total = unit_price * qty
                StoreConstructorOrderItem.objects.create(
                    order=order, constructor=cx, constructor_name_snapshot=cx.name,
                    qty=qty, unit_price=unit_price, line_total=line_total,
                    ingredients_snapshot=snapshot,
                )
                subtotal += line_total

                # Списываем со склада филиала (не уходим в минус)
                for product_id, ded_qty in wh_deductions.items():
                    total_qty = ded_qty * qty
                    bs, _created = StoreStock.objects.get_or_create(
                        branch=branch, product_id=product_id, defaults={"qty": 0},
                    )
                    bs.qty = max(Decimal("0"), bs.qty - total_qty)
                    bs.save(update_fields=["qty"])

        order.subtotal = subtotal
        order.total    = subtotal
        order.save(update_fields=["subtotal", "total"])

    # Печать чека на физический принтер (если для филиала включена)
    try:
        create_order_print_job(order)
    except Exception:
        pass

    return JsonResponse({"ok": True, "order_id": order.id, "total": str(subtotal)})


@login_required(login_url=LOGIN_URL)
def shop_pos_live_orders(request, branch_id):
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="pos"):
        return JsonResponse({"ok": False}, status=403)

    orders = (
        StoreOrder.objects
        .filter(branch=branch, status__in=[StoreOrder.Status.NEW, StoreOrder.Status.CONFIRMED])
        .prefetch_related("items__product", "constructor_items")
        .order_by("created_at")
    )
    result = []
    for o in orders:
        items = [
            {"name": oi.product.name_ru, "qty": str(oi.qty), "line": str(oi.line_total)}
            for oi in o.items.all()
        ]
        items += [
            {"name": "🧩 " + (coi.constructor_name_snapshot or "Собери сам"),
             "qty": str(coi.qty), "line": str(coi.line_total)}
            for coi in o.constructor_items.all()
        ]
        result.append({
            "id":      o.id,
            "status":  o.status,
            "type":    o.order_type,
            "name":    o.name,
            "phone":   o.phone,
            "address": o.address,
            "total":   str(o.total),
            "payment": o.payment_method,
            "comment": o.comment,
            "created": o.created_at.strftime("%H:%M"),
            "items": items,
        })
    return JsonResponse({"ok": True, "orders": result})


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_pos_order_status(request, branch_id, order_id):
    order = get_object_or_404(StoreOrder, id=order_id, branch_id=branch_id)
    if not _has_branch_access(request.user, order.branch, perm="pos"):
        return JsonResponse({"ok": False}, status=403)
    new_status = request.POST.get("status")
    notes = []
    if new_status in dict(StoreOrder.Status.choices):
        # То же самое, что кнопка в списке заказов и в Telegram: склад, чек,
        # карточка в чате. Раньше касса меняла только статус, и заказ
        # подтверждался «наполовину».
        notes = order_ops.apply_status(order, new_status, actor="касса")
    return JsonResponse({"ok": True, "status": order.status,
                         "notes": [n for n in notes if n]})


@login_required(login_url=LOGIN_URL)
def shop_pos_receipt(request, order_id):
    order = get_object_or_404(
        StoreOrder.objects.prefetch_related("items__product").select_related("branch__store"),
        id=order_id,
    )
    if not _has_branch_access(request.user, order.branch, perm="pos"):
        return redirect("dashboard:shop_home")
    return render(request, "dashboard/shops/receipt.html", {"order": order})


@login_required(login_url=LOGIN_URL)
def shop_pos_history(request, branch_id):
    from datetime import date as _date, datetime as _dt
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="reports"):
        return redirect("dashboard:shop_home")

    today = _date.today()
    date_str = request.GET.get("date", str(today))
    try:
        sel_date = _dt.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        sel_date = today

    orders = (
        StoreOrder.objects
        .filter(branch=branch, created_at__date=sel_date)
        .prefetch_related("items__product", "constructor_items")
        .order_by("-created_at")
    )

    return render(request, "dashboard/shops/pos_history.html", {
        "branch":   branch,
        "store":    branch.store,
        "orders":   orders,
        "sel_date": sel_date,
        "today":    today,
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_pos_order_cancel(request, order_id):
    order = get_object_or_404(StoreOrder, id=order_id)
    if not _has_branch_access(request.user, order.branch, perm="pos"):
        return JsonResponse({"ok": False}, status=403)

    if order.status == StoreOrder.Status.CANCELED:
        return JsonResponse({"ok": False, "error": "Уже отменён"})

    # Restore stock for done (closed) POS orders
    if order.status == StoreOrder.Status.DONE:
        for oi in order.items.select_related("product").all():
            try:
                stock = StoreStock.objects.get(branch=order.branch, product=oi.product)
                stock.qty += oi.qty
                stock.save(update_fields=["qty"])
            except StoreStock.DoesNotExist:
                pass

        # Возврат ингредиентов «Собери сам» на склад филиала
        cx_items = order.constructor_items.all()
        if cx_items:
            for coi in cx_items:
                qty = coi.qty
                for sel in (coi.ingredients_snapshot or []):
                    for ing in sel.get("ings", []):
                        product_id = ing.get("product_id")
                        write_off = Decimal(str(ing.get("write_off_qty", 1)))
                        ing_qty = Decimal(str(ing.get("qty", 1)))
                        if not product_id:
                            continue
                        bs, _created = StoreStock.objects.get_or_create(
                            branch=order.branch, product_id=product_id, defaults={"qty": 0},
                        )
                        bs.qty += write_off * ing_qty * qty
                        bs.save(update_fields=["qty"])

    order.status = StoreOrder.Status.CANCELED
    order.save(update_fields=["status"])

    return JsonResponse({"ok": True})


# ── BRANCH DUPLICATE ─────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_branch_duplicate(request, branch_id):
    """
    Только для суперпользователей.
    GET  — страница подтверждения с выбором целевого магазина.
    POST — создаёт полную копию филиала: новые категории, товары (название,
           описание, цена, фото) и остатки. Всё автономно в БД.
    """
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch, perm="settings"):
        return redirect("dashboard:shop_home")

    all_stores = _user_stores(request.user).order_by("name_ru") if not request.user.is_superuser else Store.objects.all().order_by("name_ru")

    if request.method == "GET":
        return render(request, "dashboard/shops/branch_duplicate.html", {
            "branch": branch,
            "store": branch.store,
            "all_stores": all_stores,
        })

    # POST — выполняем копирование
    target_store_id = request.POST.get("target_store_id")
    new_name = request.POST.get("new_name", "").strip() or f"{branch.name_ru} (копия)"

    try:
        target_store = Store.objects.get(pk=target_store_id)
    except (Store.DoesNotExist, TypeError, ValueError):
        target_store = branch.store

    if not _has_store_access(request.user, target_store, perm="settings"):
        messages.error(request, "Нет доступа к выбранному магазину")
        return redirect("dashboard:shop_branch_duplicate", branch_id=branch.id)

    # 1. Новый филиал
    new_branch = StoreBranch.objects.create(
        store=target_store,
        name_ru=new_name,
        city=branch.city,
        address=branch.address,
        phone=branch.phone,
        phone2=branch.phone2,
        map_url=branch.map_url,
        lat=branch.lat,
        lon=branch.lon,
        delivery_enabled=branch.delivery_enabled,
        delivery_fee=branch.delivery_fee,
        min_order_amount=branch.min_order_amount,
        tg_group_chat_id=branch.tg_group_chat_id,
        tg_thread_id=branch.tg_thread_id,
        tg_manager_chat_id=branch.tg_manager_chat_id,
        is_active=False,
    )

    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    import os

    def _copy_file(src_field, dest_field):
        """Надёжно копирует файл через default_storage (работает с любым бэкендом)."""
        if not src_field:
            return
        try:
            fname = os.path.basename(src_field.name)
            with default_storage.open(src_field.name, "rb") as f:
                dest_field.save(fname, ContentFile(f.read()), save=True)
        except Exception:
            pass

    # 2. Копируем обложку филиала
    if branch.cover_photo:
        _copy_file(branch.cover_photo, new_branch.cover_photo)

    # 3. Полностью дублируем категории, товары и остатки
    stocks = StoreStock.objects.filter(branch=branch).select_related(
        "product", "product__category"
    )
    cat_map = {}  # old StoreCategory.pk → new StoreCategory

    for stock in stocks:
        old_product = stock.product
        old_cat = old_product.category

        # Категория — переиспользуем существующую или создаём новую
        if old_cat:
            if old_cat.pk not in cat_map:
                new_cat, _ = StoreCategory.objects.get_or_create(
                    store=target_store,
                    name_ru=old_cat.name_ru,
                    defaults={
                        "name_ky": old_cat.name_ky,
                        "name_en": old_cat.name_en,
                        "sort_order": old_cat.sort_order,
                        "is_active": old_cat.is_active,
                    },
                )
                cat_map[old_cat.pk] = new_cat
            new_cat = cat_map[old_cat.pk]
        else:
            new_cat = None

        # Товар — новая независимая запись со всеми полями
        new_product = StoreProduct.objects.create(
            store=target_store,
            category=new_cat,
            name_ru=old_product.name_ru,
            name_ky=old_product.name_ky,
            name_en=old_product.name_en,
            description_ru=old_product.description_ru,
            description_ky=old_product.description_ky,
            description_en=old_product.description_en,
            price=old_product.price,
            unit=old_product.unit,
            barcode=old_product.barcode,
            is_active=old_product.is_active,
        )

        # Фото товара — копируем через default_storage (не зависит от курсора файла)
        if old_product.photo:
            _copy_file(old_product.photo, new_product.photo)

        # Остаток на складе нового филиала
        StoreStock.objects.create(
            branch=new_branch,
            product=new_product,
            qty=stock.qty,
        )

    total = StoreStock.objects.filter(branch=new_branch).count()
    messages.success(
        request,
        f"Филиал «{new_branch.name_ru}» создан — скопировано {total} товаров. "
        "Откройте настройки и активируйте его когда будете готовы."
    )
    return redirect("dashboard:shop_branch_edit", branch_id=new_branch.id)


# ── STORE DUPLICATE (clone entire network) ───────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_store_duplicate(request, store_id):
    """Только для суперпользователей. Клонирует весь магазин: все филиалы,
    категории, товары (с фото), остатки — полностью независимые записи в БД."""
    if not request.user.is_superuser:
        return redirect("dashboard:shop_home")

    source_store = get_object_or_404(Store, id=store_id)

    if request.method == "GET":
        branches = source_store.branches.prefetch_related(
            "stocks__product"
        ).order_by("name_ru")
        total_products = StoreStock.objects.filter(branch__store=source_store).count()
        return render(request, "dashboard/shops/store_duplicate.html", {
            "store": source_store,
            "branches": branches,
            "total_products": total_products,
        })

    # POST
    new_name = request.POST.get("new_name", "").strip() or f"{source_store.name_ru} (копия)"
    new_slug = request.POST.get("new_slug", "").strip()
    if not new_slug:
        from django.utils.text import slugify
        base = slugify(new_name)[:200]
        new_slug = base
        n = 1
        while Store.objects.filter(slug=new_slug).exists():
            new_slug = f"{base}-{n}"; n += 1

    if Store.objects.filter(slug=new_slug).exists():
        messages.error(request, f"Slug «{new_slug}» уже занят — выберите другой.")
        return redirect("dashboard:shop_store_duplicate", store_id=source_store.id)

    from django.core.files.base import ContentFile
    from django.core.files.storage import default_storage
    import os

    def _copy_file(src_field, dest_field):
        if not src_field:
            return
        try:
            fname = os.path.basename(src_field.name)
            with default_storage.open(src_field.name, "rb") as f:
                dest_field.save(fname, ContentFile(f.read()), save=True)
        except Exception:
            pass

    # 1. Новый магазин
    new_store = Store.objects.create(
        name_ru=new_name,
        slug=new_slug,
        about_ru=source_store.about_ru,
        youtube_url=source_store.youtube_url,
        instagram_url=source_store.instagram_url,
        instagram_url_2=source_store.instagram_url_2,
        order_phone=source_store.order_phone,
        is_active=False,
    )
    if source_store.logo:
        _copy_file(source_store.logo, new_store.logo)

    # 2. Добавляем членство суперпользователя
    StoreMembership.objects.get_or_create(user=request.user, store=new_store)

    branches_created = 0
    products_created = 0

    for branch in source_store.branches.all().order_by("id"):
        new_branch = StoreBranch.objects.create(
            store=new_store,
            name_ru=branch.name_ru,
            name_ky=branch.name_ky,
            name_en=branch.name_en,
            city=branch.city,
            address=branch.address,
            phone=branch.phone,
            phone2=branch.phone2,
            map_url=branch.map_url,
            lat=branch.lat,
            lon=branch.lon,
            delivery_enabled=branch.delivery_enabled,
            delivery_fee=branch.delivery_fee,
            min_order_amount=branch.min_order_amount,
            tg_group_chat_id=branch.tg_group_chat_id,
            tg_thread_id=branch.tg_thread_id,
            tg_manager_chat_id=branch.tg_manager_chat_id,
            is_active=False,
        )
        if branch.cover_photo:
            _copy_file(branch.cover_photo, new_branch.cover_photo)
        branches_created += 1

        stocks = StoreStock.objects.filter(branch=branch).select_related(
            "product", "product__category"
        )
        cat_map = {}

        for stock in stocks:
            old_product = stock.product
            old_cat = old_product.category

            if old_cat:
                if old_cat.pk not in cat_map:
                    new_cat = StoreCategory.objects.create(
                        store=new_store,
                        name_ru=old_cat.name_ru,
                        name_ky=old_cat.name_ky,
                        name_en=old_cat.name_en,
                        sort_order=old_cat.sort_order,
                        is_active=old_cat.is_active,
                    )
                    cat_map[old_cat.pk] = new_cat
                new_cat = cat_map[old_cat.pk]
            else:
                new_cat = None

            new_product = StoreProduct.objects.create(
                store=new_store,
                category=new_cat,
                name_ru=old_product.name_ru,
                name_ky=old_product.name_ky,
                name_en=old_product.name_en,
                description_ru=old_product.description_ru,
                description_ky=old_product.description_ky,
                description_en=old_product.description_en,
                price=old_product.price,
                unit=old_product.unit,
                barcode=old_product.barcode,
                is_active=old_product.is_active,
            )
            if old_product.photo:
                _copy_file(old_product.photo, new_product.photo)

            StoreStock.objects.create(
                branch=new_branch,
                product=new_product,
                qty=stock.qty,
            )
            products_created += 1

    messages.success(
        request,
        f"Сеть «{new_store.name_ru}» создана: {branches_created} филиал(ов), "
        f"{products_created} товаров. Активируйте магазин в настройках когда будете готовы."
    )
    return redirect("dashboard:shop_store_edit", store_id=new_store.id)


# ── BARCODE LOOKUP ────────────────────────────────────────────────────────────

@login_required(login_url=LOGIN_URL)
def shop_barcode_lookup(request, branch_id):
    """GET ?barcode=XXX — ищет товар в магазине по штрих-коду."""
    branch = get_object_or_404(StoreBranch, id=branch_id)
    if not _has_branch_access(request.user, branch):
        return JsonResponse({"ok": False}, status=403)

    code = request.GET.get("barcode", "").strip()
    if not code:
        return JsonResponse({"ok": False, "error": "empty"})

    try:
        stock = StoreStock.objects.select_related("product").get(
            branch=branch, product__barcode=code
        )
        p = stock.product
        return JsonResponse({
            "ok": True,
            "found": True,
            "stock_id": stock.id,
            "product_id": p.id,
            "name_ru": p.name_ru,
            "price": _fmt(p.price),
            "qty": _fmt(stock.qty),
            "unit_display": p.get_unit_display(),
            "photo_url": p.photo.url if p.photo else "",
            "barcode": p.barcode,
        })
    except StoreStock.DoesNotExist:
        return JsonResponse({"ok": True, "found": False, "barcode": code})


# ── СОТРУДНИКИ МАГАЗИНА ───────────────────────────────────────────────────────
#
# Сделано по образцу ресторанного dashboard/views.py: владелец заводит
# человеку логин с паролем, выбирает роль, точку и галочки разделов.
# Чтобы пустить кассира на две точки из пяти, ему заводят две записи —
# по записи на точку, unique_together это допускает.

def _clear_nav_cache(user_id):
    """Сбросить кэш бокового меню: иначе выданный доступ появится не сразу."""
    from dashboard.context_processors import clear_nav_cache
    clear_nav_cache(user_id)


def _store_owner_or_redirect(request, store_id):
    """Магазин, если человек вправе распоряжаться его персоналом."""
    store = get_object_or_404(Store, id=store_id)
    if not access.is_owner(request.user, store.id):
        messages.error(request, "Управлять сотрудниками может только владелец магазина.")
        return None, redirect("dashboard:shop_home")
    return store, None


def _store_perms_from_post(request):
    """Галочки разделов из формы."""
    return {f"can_{perm}": request.POST.get(f"can_{perm}") == "on"
            for perm in access.PERMS}


def _store_branch_or_none(store, raw):
    """Филиал из формы: пусто — все точки. Вторым значением — ошибка."""
    raw = (raw or "").strip()
    if not raw:
        return None, None
    if not raw.isdigit():
        return None, "Выберите точку из списка."
    branch = StoreBranch.objects.filter(store=store, id=int(raw)).first()
    if branch is None:
        return None, "Такой точки у магазина нет."
    return branch, None


@login_required(login_url=LOGIN_URL)
def shop_staff_list(request, store_id):
    store, deny = _store_owner_or_redirect(request, store_id)
    if deny:
        return deny

    rows = (StoreMembership.objects
            .filter(store=store)
            .select_related("user", "branch")
            .order_by("role", "user__username"))
    branches = StoreBranch.objects.filter(store=store).order_by("name_ru")

    import json
    return render(request, "dashboard/shops/staff.html", {
        "store": store,
        "rows": rows,
        "branches": branches,
        "roles": [(v, l) for v, l in StoreMembership.Role.choices
                  if v != StoreMembership.Role.OWNER],
        "perm_labels": [(p, access.PERM_LABELS[p]) for p in access.PERMS],
        # В шаблон уходит готовый JSON: ключи — члены TextChoices, и
        # питоновский repr словаря выдал бы «<Role.CASHIER: …>».
        "role_defaults": json.dumps(
            {str(role): sorted(perms) for role, perms in access.ROLE_DEFAULTS.items()},
            ensure_ascii=False),
    })


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_staff_add(request, store_id):
    from django.contrib.auth import get_user_model
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    store, deny = _store_owner_or_redirect(request, store_id)
    if deny:
        return deny

    User = get_user_model()
    username = (request.POST.get("username") or "").strip()
    password = request.POST.get("password") or ""
    role     = (request.POST.get("role") or "").strip()

    back = redirect("dashboard:shop_staff_list", store_id=store.id)

    if not username:
        messages.error(request, "Введите логин сотрудника.")
        return back
    if role not in dict(StoreMembership.Role.choices) or role == StoreMembership.Role.OWNER:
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

    branch, err = _store_branch_or_none(store, request.POST.get("branch"))
    if err:
        messages.error(request, err)
        return back

    with transaction.atomic():
        user = User.objects.create_user(username=username, password=password)
        StoreMembership.objects.create(
            user=user, store=store, branch=branch, role=role,
            **_store_perms_from_post(request))

    _clear_nav_cache(user.id)
    where = branch.name_ru if branch else "все точки"
    messages.success(request, f"Сотрудник «{username}» добавлен ({where}).")
    return back


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_staff_edit(request, store_id, membership_id):
    store, deny = _store_owner_or_redirect(request, store_id)
    if deny:
        return deny

    back = redirect("dashboard:shop_staff_list", store_id=store.id)
    m = get_object_or_404(StoreMembership, id=membership_id, store=store)

    # Владельца через эту форму не трогаем: иначе можно отобрать доступ
    # у себя же и остаться без кабинета.
    if m.is_owner:
        messages.error(request, "Права владельца через эту страницу не меняются.")
        return back

    role = (request.POST.get("role") or "").strip()
    if role not in dict(StoreMembership.Role.choices) or role == StoreMembership.Role.OWNER:
        messages.error(request, "Выберите роль.")
        return back

    branch, err = _store_branch_or_none(store, request.POST.get("branch"))
    if err:
        messages.error(request, err)
        return back

    # Тот же человек не должен получить две записи на одну точку:
    # unique_together этого не допустит, а сообщение должно быть понятным.
    clash = (StoreMembership.objects
             .filter(user=m.user, store=store, branch=branch)
             .exclude(id=m.id).exists())
    if clash:
        messages.error(request, "У этого сотрудника уже есть доступ к такой точке.")
        return back

    m.role = role
    m.branch = branch
    m.is_active = request.POST.get("is_active") == "on"
    for field, value in _store_perms_from_post(request).items():
        setattr(m, field, value)
    m.save()

    _clear_nav_cache(m.user_id)
    messages.success(request, f"Доступ сотрудника «{m.user.username}» обновлён.")
    return back


@require_POST
@login_required(login_url=LOGIN_URL)
def shop_staff_password(request, store_id, membership_id):
    from django.contrib.auth.password_validation import validate_password
    from django.core.exceptions import ValidationError

    store, deny = _store_owner_or_redirect(request, store_id)
    if deny:
        return deny

    back = redirect("dashboard:shop_staff_list", store_id=store.id)
    m = get_object_or_404(StoreMembership, id=membership_id, store=store)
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
@login_required(login_url=LOGIN_URL)
def shop_staff_delete(request, store_id, membership_id):
    store, deny = _store_owner_or_redirect(request, store_id)
    if deny:
        return deny

    back = redirect("dashboard:shop_staff_list", store_id=store.id)
    m = get_object_or_404(StoreMembership, id=membership_id, store=store)
    if m.is_owner:
        messages.error(request, "Владельца нельзя убрать из собственного магазина.")
        return back

    name, user_id = m.user.username, m.user_id
    m.delete()
    _clear_nav_cache(user_id)
    messages.success(request, f"Доступ сотрудника «{name}» удалён.")
    return back
