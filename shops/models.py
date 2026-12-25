from django.db import models
from django.utils.text import slugify
from decimal import Decimal
from django.db import models, transaction
from django.utils.text import slugify
from django.utils import timezone
from django.conf import settings
from django.core.validators import MinValueValidator, MaxValueValidator
from io import BytesIO
from django.core.files.base import ContentFile
from decimal import Decimal
from django.core.validators import MaxValueValidator, MinValueValidator
from PIL import Image, ImageOps
import os
import secrets


def _compress(field, max_size=(1200, 900), quality=85):
    """Compress and convert an image field to WebP. Returns (name, content) or None."""
    if not field or not hasattr(field, "file"):
        return None
    # Skip already-committed files (only process new uploads)
    if getattr(field, "_committed", True):
        return None
    try:
        field.file.seek(0)
        img = Image.open(field.file)
        # Телефон почти всегда снимает «в альбом», а как повернуть кадр
        # пишет в EXIF-тег Orientation. Pillow этот тег не применяет, и при
        # пересохранении в WebP он терялся — фото с айфона вставало боком.
        # exif_transpose разворачивает пиксели так, как задумано съёмкой.
        img = ImageOps.exif_transpose(img) or img
        img = img.convert("RGB")
        img.thumbnail(max_size, Image.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="WEBP", quality=quality, method=6)
        buf.seek(0)
        name = os.path.splitext(os.path.basename(field.name))[0] + ".webp"
        return name, ContentFile(buf.read())
    except Exception:
        return None

class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        abstract = True

class ShopCategory(TimeStampedModel):
    """Чем торгует магазин: «Цветы», «Сладости», «Бытовая химия».

    Это не StoreCategory — та делит товары внутри одного магазина
    («Волосы», «Стирка»), а эта делит сами магазины на платформе,
    как категории кухни делят кафе. У магазина категорий может быть
    несколько: цветочная лавка с десертами — обычное дело.
    """
    slug       = models.SlugField(max_length=60, unique=True)
    name_ru    = models.CharField("Название", max_length=80)
    name_ky    = models.CharField("Название (кырг.)", max_length=80, blank=True, default="")
    name_en    = models.CharField("Название (англ.)", max_length=80, blank=True, default="")
    # Значки нарисованы в templates/public_site/_shop_icons.html:
    # эмодзи на главной выглядят как наклейки и разные на разных телефонах.
    icon_key   = models.CharField("Значок", max_length=40, blank=True, default="")
    color      = models.CharField("Цвет (HEX)", max_length=9, default="#8B5CF6")
    image      = models.ImageField("Своя картинка", upload_to="shop_categories/",
                                   blank=True, null=True,
                                   help_text="Если загрузить — покажем вместо векторного значка.")
    sort_order = models.PositiveSmallIntegerField("Порядок", default=0)
    is_active  = models.BooleanField("Активна", default=True)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "Категория магазинов"
        verbose_name_plural = "Категории магазинов"

    def __str__(self):
        return self.name_ru

    @property
    def color_light(self):
        """Осветлённый тон для второго цвета значка."""
        try:
            h = self.color.lstrip("#")
            r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
        except (ValueError, IndexError):
            r, g, b = 139, 92, 246
        mix = lambda c: int(c + (255 - c) * 0.52)
        return "#%02X%02X%02X" % (mix(r), mix(g), mix(b))


class Store(models.Model):
    place_category = models.ForeignKey(
        "core.PlaceCategory", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="stores",
        verbose_name="Категория платформы",
    )
    shop_categories = models.ManyToManyField(
        ShopCategory, blank=True, related_name="stores",
        verbose_name="Категории магазина",
        help_text="Можно выбрать несколько: «Цветы» + «Сладости» + «Подарки».",
    )
    # Пустая дата = категории надо пересчитать: магазин только завели или
    # хозяин поменял ассортимент. Пересчёт идёт сам, см. shops/shop_tagger.py.
    shop_tagged_at = models.DateTimeField("Категории пересчитаны", null=True,
                                          blank=True, default=None, editable=False)
    shop_categories_auto = models.BooleanField(
        "Категории ставит алгоритм", default=True,
        help_text="Снимите, если проставили категории вручную — тогда "
                  "алгоритм перестанет их трогать.",
    )
    name_ru = models.CharField(max_length=200)
    name_ky = models.CharField(max_length=200, blank=True, default="")
    name_en = models.CharField(max_length=200, blank=True, default="")
    slug = models.SlugField(max_length=220, unique=True, blank=True)
    logo = models.ImageField(upload_to="stores/logos/", blank=True, null=True)
    about_ru = models.TextField(blank=True, default="")
    about_ky = models.TextField(blank=True, default="")
    about_en = models.TextField(blank=True, default="")
    youtube_url    = models.URLField("YouTube канал",    blank=True, default="")
    instagram_url  = models.URLField("Instagram (1)",   blank=True, default="")
    instagram_url_2 = models.URLField("Instagram (2)",  blank=True, default="")
    order_phone    = models.CharField("Телефон для индивидуальных заказов", max_length=32, blank=True, default="")
    # Общий выключатель учёта остатков. Нужен магазинам, где товар всегда
    # доступен — заколки, мелочёвка, позиции под заказ: иначе на каждую
    # пришлось бы ставить галочку вручную. По умолчанию выключен, чтобы
    # магазины с настоящим складом работали как раньше.
    sell_out_of_stock_all = models.BooleanField(
        "Все товары без учёта остатка", default=False,
        help_text="Все товары магазина остаются доступны для заказа, даже когда остаток нулевой. "
                  "Стоп-лист продолжает работать и имеет приоритет. "
                  "Если выключено — то же самое можно включить отдельному товару.",
    )
    # Рейтинг ставит администратор платформы вручную — это редакторская
    # оценка, а не среднее по отзывам: отзывов на площадке нет, а считать
    # рейтинг по заказам нечестно, магазины приходят в разное время.
    # По нему же магазины выстраиваются в списке и на главной.
    rating = models.DecimalField(
        "Рейтинг", max_digits=3, decimal_places=1, default=0,
        validators=[MinValueValidator(Decimal("0")), MaxValueValidator(Decimal("5"))],
        help_text="От 0 до 5, можно с десятой долей: 4.8. "
                  "0 — не показывать звёздочку, такие магазины идут в конце списка.",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Магазин"
        verbose_name_plural = "Магазины"
        ordering = ["-rating", "name_ru"]
        indexes = [
            models.Index(fields=["is_active", "-rating"], name="store_active_rating_idx"),
        ]

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name_ru)[:220]
        result = _compress(self.logo)
        if result:
            name, content = result
            self.logo.save(name, content, save=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name_ru


class StoreBranch(TimeStampedModel):
    class City(models.TextChoices):
        BISHKEK = "bishkek", "Бишкек"
        OSH     = "osh",     "Ош"
        OTHER   = "other",   "Другой город"

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="branches")
    city  = models.CharField("Город", max_length=20, choices=City.choices, default=City.OSH)
    name_ru = models.CharField(max_length=200)
    name_ky = models.CharField(max_length=200, blank=True, default="")
    name_en = models.CharField(max_length=200, blank=True, default="")
    address = models.CharField(max_length=255, blank=True, default="")
    phone = models.CharField(max_length=32, blank=True, default="")
    map_url = models.URLField(blank=True, default="")
    cover_photo = models.ImageField(upload_to="stores/branches/", blank=True, null=True)

    # настройки доставки
    delivery_enabled = models.BooleanField(default=False)
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    tg_group_chat_id = models.BigIntegerField(null=True, blank=True)   # группа
    tg_thread_id     = models.IntegerField(null=True, blank=True)      # если форум-топик
    tg_manager_chat_id = models.BigIntegerField(null=True, blank=True) # личка менеджера
    phone2 = models.CharField("WhatsApp 2", max_length=32, blank=True, default="")
    lat = models.DecimalField("Широта",  max_digits=10, decimal_places=7, null=True, blank=True)
    lon = models.DecimalField("Долгота", max_digits=10, decimal_places=7, null=True, blank=True)

    is_active = models.BooleanField(default=True)

    show_stock_qty = models.BooleanField(
        "Показывать количество товара покупателям", default=True,
        help_text="Если выключить — в витрине и карточке товара не будет видно остаток («В наличии: N»), "
                   "только факт наличия/отсутствия.",
    )

    # часы работы
    is_open_24h = models.BooleanField("Круглосуточно", default=False)
    open_time   = models.TimeField("Время открытия", null=True, blank=True)
    close_time  = models.TimeField("Время закрытия", null=True, blank=True)
    # рабочие дни: строка вида "0,1,2,3,4,5,6" (0=пн, 6=вс), пусто = все дни
    work_days   = models.CharField("Рабочие дни", max_length=20, blank=True, default="")

    def is_open_now(self) -> bool:
        if not self.is_active:
            return False
        if self.is_open_24h:
            return True
        from django.utils import timezone
        now = timezone.localtime()
        # проверяем день недели (0=пн … 6=вс)
        if self.work_days:
            allowed = {int(d) for d in self.work_days.split(",") if d.strip().isdigit()}
            if now.weekday() not in allowed:
                return False
        if not self.open_time or not self.close_time:
            return False
        t = now.time()
        if self.open_time < self.close_time:
            return self.open_time <= t < self.close_time
        return t >= self.open_time or t < self.close_time

    def save(self, *args, **kwargs):
        result = _compress(self.cover_photo)
        if result:
            name, content = result
            self.cover_photo.save(name, content, save=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.store} — {self.name_ru}"

    class Meta:
        verbose_name = "Точка магазина"
        verbose_name_plural = "Точки магазинов"


class StoreCategory(models.Model):
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="categories")
    name_ru = models.CharField(max_length=200)
    name_ky = models.CharField(max_length=200, blank=True, default="")
    name_en = models.CharField(max_length=200, blank=True, default="")
    sort_order = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "Категория товаров"
        verbose_name_plural = "Категории товаров"
        ordering = ("sort_order", "id")

    def __str__(self):
        return f"{self.store}: {self.name_ru}"


class StoreProduct(models.Model):
    class Unit(models.TextChoices):
        PCS = "pcs", "шт"
        KG = "kg", "кг"
        L = "l", "л"

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="products")
    category = models.ForeignKey(StoreCategory, on_delete=models.SET_NULL, null=True, related_name="products")
    name_ru = models.CharField(max_length=200)
    name_ky = models.CharField(max_length=200, blank=True, default="")
    name_en = models.CharField(max_length=200, blank=True, default="")
    description_ru = models.TextField(blank=True, default="")
    description_ky = models.TextField(blank=True, default="")
    description_en = models.TextField(blank=True, default="")
    photo = models.ImageField(upload_to="stores/products/", blank=True, null=True)
    unit = models.CharField(max_length=10, choices=Unit.choices, default=Unit.PCS)
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    cost_price = models.DecimalField(
        "Себестоимость", max_digits=10, decimal_places=2, default=0,
        help_text="Закупочная цена товара — по ней считается маржа",
    )
    barcode = models.CharField("Штрих-код", max_length=64, blank=True, default="")

    is_active = models.BooleanField(default=True)
    sell_direct = models.BooleanField(
        "Продаётся отдельно", default=True,
        help_text="Если выключено — товар не показывается в витрине и в обычной сетке кассы, "
                   "но остаётся доступен как ингредиент в «Собери сам» (например лента, упаковка).",
    )
    sell_out_of_stock = models.BooleanField(
        "Продавать без остатка (под заказ)", default=False,
        help_text="Товар остаётся в наличии для покупателей, даже если остаток на складе филиала "
                   "равен нулю — полезно для товаров под заказ/предзаказ. Стоп-лист по-прежнему "
                   "работает и имеет приоритет.",
    )

    @property
    def unlimited(self):
        """Продаётся ли товар без оглядки на остаток.

        Либо включено у самого товара, либо общим выключателем магазина.
        Везде, где раньше смотрели только на sell_out_of_stock, нужно
        спрашивать это свойство — иначе общая настройка работать не будет.
        """
        return bool(self.sell_out_of_stock or self.store.sell_out_of_stock_all)

    def save(self, *args, **kwargs):
        result = _compress(self.photo)
        if result:
            name, content = result
            self.photo.save(name, content, save=False)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name_ru

    @property
    def margin(self):
        """Маржа с одной единицы товара (цена продажи − себестоимость)."""
        return (self.price or 0) - (self.cost_price or 0)

    @property
    def margin_pct(self):
        """Маржа в % от цены продажи."""
        if not self.price:
            return 0
        return round((self.margin / self.price) * 100, 1)

    class Meta:
        verbose_name = "Товар"
        verbose_name_plural = "Товары"


class StorePromotion(TimeStampedModel):
    """Акция сети: в выбранный день недели скидка N% на все товары или на
    выбранные категории. Действует во всех филиалах магазина."""

    class Weekday(models.IntegerChoices):
        MON = 0, "Понедельник"
        TUE = 1, "Вторник"
        WED = 2, "Среда"
        THU = 3, "Четверг"
        FRI = 4, "Пятница"
        SAT = 5, "Суббота"
        SUN = 6, "Воскресенье"

    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="promotions")
    name = models.CharField("Название", max_length=200, blank=True, default="")
    weekday = models.PositiveSmallIntegerField("День недели", choices=Weekday.choices)
    apply_to_all = models.BooleanField("На все товары", default=False)
    categories = models.ManyToManyField(
        StoreCategory, blank=True, related_name="promotions", verbose_name="Категории",
    )
    discount_percent = models.PositiveSmallIntegerField(
        "Скидка, %", validators=[MinValueValidator(1), MaxValueValidator(90)],
    )
    is_active = models.BooleanField("Активна", default=True)

    class Meta:
        ordering = ["weekday", "-discount_percent"]
        verbose_name = "Акция"
        verbose_name_plural = "Акции"

    def __str__(self):
        scope = "на все товары" if self.apply_to_all else f"{self.categories.count()} категорий"
        return f"{self.store}: -{self.discount_percent}% ({self.get_weekday_display()}, {scope})"


class StoreStock(models.Model):
    branch = models.ForeignKey(StoreBranch, on_delete=models.CASCADE, related_name="stocks")
    product = models.ForeignKey(StoreProduct, on_delete=models.CASCADE, related_name="stocks")
    qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)  # 1.000, 0.500 и т.д.
    is_stopped = models.BooleanField(
        "Стоп-лист", default=False,
        help_text="Временно не продаётся в этом филиале (стоп-лист) — остаток при этом не обнуляется.",
    )

    class Meta:
        verbose_name = "Остаток на точке"
        verbose_name_plural = "Остатки на точках"
        unique_together = ("branch", "product")

    @property
    def is_orderable(self):
        """Можно ли купить товар прямо сейчас: не в стоп-листе, и (есть остаток
        ИЛИ у товара включено «Продавать без остатка»)."""
        if self.is_stopped:
            return False
        return self.qty > 0 or self.product.unlimited

    def __str__(self):
        return f"{self.branch}: {self.product} = {self.qty}"


class Warehouse(TimeStampedModel):
    """Отдельный склад сети — не привязан к конкретному филиалу.
    Товар сюда поступает от поставщика и потом распределяется по филиалам."""
    store     = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="warehouses")
    name      = models.CharField("Название склада", max_length=150, default="Основной склад")
    address   = models.CharField("Адрес", max_length=300, blank=True, default="")
    is_active = models.BooleanField("Активен", default=True)

    class Meta:
        verbose_name        = "Склад"
        verbose_name_plural = "Склады"

    def __str__(self):
        return f"{self.store} — {self.name}"


class WarehouseStock(models.Model):
    warehouse = models.ForeignKey(Warehouse, on_delete=models.CASCADE, related_name="stocks")
    product   = models.ForeignKey(StoreProduct, on_delete=models.CASCADE, related_name="warehouse_stocks")
    qty       = models.DecimalField(max_digits=12, decimal_places=3, default=0)

    class Meta:
        unique_together = ("warehouse", "product")
        verbose_name        = "Остаток на складе"
        verbose_name_plural = "Остатки на складе"

    def __str__(self):
        return f"{self.warehouse}: {self.product} = {self.qty}"















class StoreOrder(TimeStampedModel):
    class Type(models.TextChoices):
        DELIVERY = "delivery", "Доставка"
        PICKUP = "pickup", "В магазине"

    class Pay(models.TextChoices):
        CASH = "cash", "Наличные"
        ONLINE = "online", "Онлайн"
        
    class Mode(models.TextChoices):
        DELIVERY = "delivery", "Доставка"
        IN_STORE = "in_store", "В магазине"

    class Status(models.TextChoices):
        NEW = "new", "Новый"
        CONFIRMED = "confirmed", "Подтвержден"
        DONE = "done", "Завершен"
        CANCELED = "canceled", "Отменен"

    branch = models.ForeignKey(StoreBranch, on_delete=models.CASCADE, related_name="orders")
    order_type = models.CharField(max_length=20, choices=Type.choices, default=Type.DELIVERY)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    mode = models.CharField(max_length=20, choices=Mode.choices, default=Mode.DELIVERY)
    name = models.CharField(max_length=120, blank=True, default="")
    phone = models.CharField(max_length=20)  # +996XXXXXXXXX
    address = models.CharField(max_length=255, blank=True, default="")  # обязательно только для доставки
    comment = models.TextField(blank=True, default="")
    payment_method = models.CharField(max_length=20, choices=Pay.choices, default=Pay.CASH)

    subtotal = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    # Заказ на доставку не трогает склад, пока его не подтвердили: до звонка
    # менеджера он может отмениться, а товар всё это время числился бы
    # проданным и пропадал из витрины.
    #
    # План списания фиксируем в момент оформления — {product_id: количество},
    # включая ингредиенты «Собери сам». Пересчитывать его при подтверждении
    # нельзя: состав конструктора к тому времени могли поменять, и со склада
    # ушло бы не то, что человек заказал.
    stock_plan = models.JSONField("План списания со склада", default=dict, blank=True)
    stock_written_off = models.BooleanField("Списано со склада", default=False)

    # Карточки заказа в Telegram: {chat_id: message_id}. Заказ уходит сразу в
    # несколько чатов (группа, личка менеджера), и при смене статуса надо
    # переписать каждую копию, а не слать новое сообщение в каждый чат.
    tg_messages = models.JSONField("Сообщения в Telegram", default=dict, blank=True)

    def __str__(self):
        return f"#{self.id} {self.branch} {self.order_type} {self.total}"


class StoreOrderItem(TimeStampedModel):
    order = models.ForeignKey(StoreOrder, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(StoreProduct, on_delete=models.PROTECT)
    qty = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    unit = models.CharField(max_length=10, default="pcs")
    price = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total = models.DecimalField(max_digits=10, decimal_places=2, default=0)

    def __str__(self):
        return f"{self.order_id}: {self.product} x {self.qty}"


# ── КОНСТРУКТОР «СОБЕРИ САМ» (букеты, наборы и т.п.) ─────────────────────────

class StoreConstructor(TimeStampedModel):
    """«Собери сам» для магазина: букет, подарочный набор и т.п.
    Ингредиенты — это товары сети (StoreProduct), списываются со склада (Warehouse)."""
    store       = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="constructors")
    name        = models.CharField("Название", max_length=200)
    description = models.TextField("Описание", blank=True, default="")
    photo       = models.ImageField("Фото", upload_to="stores/constructors/", blank=True, null=True)
    base_price  = models.DecimalField("Базовая цена (сом)", max_digits=10, decimal_places=0, default=0,
                                      help_text="Цена без учёта выбранных ингредиентов")
    is_active   = models.BooleanField("Активен", default=True)
    sort_order  = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name        = "Конструктор («Собери сам»)"
        verbose_name_plural = "Конструкторы («Собери сам»)"

    def __str__(self):
        return f"{self.store} / {self.name}"


class StoreConstructorGroup(TimeStampedModel):
    """Шаг конструктора: «Цветы», «Упаковка», «Открытка» и т.п."""
    constructor = models.ForeignKey(StoreConstructor, on_delete=models.CASCADE, related_name="groups")
    name        = models.CharField("Название шага", max_length=200)
    min_select  = models.PositiveSmallIntegerField("Минимум выбора", default=1)
    max_select  = models.PositiveSmallIntegerField("Максимум выбора", default=1,
                                                   help_text="0 = без лимита")
    sort_order  = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name        = "Группа конструктора"
        verbose_name_plural = "Группы конструктора"

    def __str__(self):
        return f"{self.constructor.name} / {self.name}"


class StoreConstructorIngredient(TimeStampedModel):
    """Позиция внутри шага — реальный товар сети, который берётся со склада."""
    group          = models.ForeignKey(StoreConstructorGroup, on_delete=models.CASCADE, related_name="ingredients")
    product        = models.ForeignKey(StoreProduct, on_delete=models.CASCADE, related_name="+",
                                       verbose_name="Товар (списывается со склада)")
    price_override = models.DecimalField("Цена (сом), если отличается от товара", max_digits=10,
                                         decimal_places=0, null=True, blank=True)
    write_off_qty  = models.DecimalField(
        "Кол-во списания со склада (на 1 выбор)", max_digits=10, decimal_places=3, default=1,
        help_text="Например, 1 роза = списать 1 шт розы со склада",
    )
    is_active      = models.BooleanField("Активен", default=True)
    sort_order     = models.PositiveSmallIntegerField("Порядок", default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name        = "Ингредиент конструктора"
        verbose_name_plural = "Ингредиенты конструктора"

    def __str__(self):
        return f"{self.group} / {self.product}"

    @property
    def display_price(self):
        return self.price_override if self.price_override is not None else self.product.price


class StoreConstructorOrderItem(TimeStampedModel):
    """Собранная позиция («Собери сам») в заказе — снимок состава на момент заказа."""
    order       = models.ForeignKey(StoreOrder, on_delete=models.CASCADE, related_name="constructor_items")
    constructor = models.ForeignKey(StoreConstructor, on_delete=models.SET_NULL, null=True, blank=True)
    constructor_name_snapshot = models.CharField(max_length=300, blank=True, default="")
    qty         = models.DecimalField(max_digits=12, decimal_places=3, default=1)
    unit_price  = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    line_total  = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    # [{"gid":1,"gname":"Цветы","ings":[{"id":5,"name":"Роза красная","price":50,"product_id":12,"write_off_qty":1}]}]
    ingredients_snapshot = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"{self.order_id}: {self.constructor_name_snapshot or 'Собери сам'} x {self.qty}"


class ShopPrintConfig(models.Model):
    """Настройки печати чеков на физический принтер (как у ресторанов) — один принтер на филиал."""
    branch = models.OneToOneField(StoreBranch, on_delete=models.CASCADE, related_name="print_config")
    enabled = models.BooleanField("Печать включена", default=False)
    token = models.CharField(max_length=64, unique=True, editable=False)
    windows_printer = models.CharField(
        "Имя принтера в Windows", max_length=200, blank=True, default="",
        help_text="Точное имя как в списке принтеров Windows",
    )
    last_heartbeat = models.DateTimeField("Последний heartbeat", null=True, blank=True)
    print_mode = models.CharField(
        "Режим печати", max_length=10,
        choices=[("image", "Картинка (рекомендуется)"), ("text", "Текст (ESC/POS)")],
        default="image",
    )
    codepage = models.CharField("Кодовая страница", max_length=20, default="cp866")

    class Meta:
        verbose_name = "Настройки печати (магазин)"
        verbose_name_plural = "Настройки печати (магазины)"

    def save(self, *args, **kwargs):
        if not self.token:
            self.token = secrets.token_urlsafe(32)
        super().save(*args, **kwargs)

    def is_agent_online(self):
        if not self.last_heartbeat:
            return False
        return (timezone.now() - self.last_heartbeat).total_seconds() < 300

    def __str__(self):
        return f"{self.branch} — печать"


class ShopPrintJob(models.Model):
    """Задание на печать чека кассы магазина, агент забирает и печатает."""
    class Status(models.TextChoices):
        NEW        = "new",        "Новый"
        PROCESSING = "processing", "Печатается"
        PRINTED    = "printed",    "Напечатан"
        ERROR      = "error",      "Ошибка"

    branch = models.ForeignKey(StoreBranch, on_delete=models.CASCADE, related_name="print_jobs")
    order  = models.ForeignKey(StoreOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="print_jobs")
    content = models.TextField("Содержимое (plain text)")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.NEW)
    retries = models.PositiveSmallIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    printed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["created_at"]
        verbose_name = "Задание печати (магазин)"
        verbose_name_plural = "Задания печати (магазины)"

    def __str__(self):
        return f"ShopJob #{self.id} [{self.status}]"


class StoreMembership(models.Model):
    """Кто и что может делать в магазине.

    Сделано по образцу ресторанного core.Membership — одинаково для
    владельца, который держит и кафе, и магазин.

    Доступ разбирается на две независимые вещи:

      * ФИЛИАЛ — пустой branch значит «все точки», заполненный — только
        эта. Чтобы пустить кассира на две точки из пяти, ему заводят две
        записи: unique_together включает филиал именно для этого.
      * РАЗДЕЛ — касса, заказы, товары, склад, отчёты, настройки.

    Пустая роль — наследие записей, заведённых до появления ролей: такие
    люди магазин и создали, поэтому считаем их владельцами. Галочки
    разделов по умолчанию включены, иначе у всех, кому доступ выдали
    раньше, он молча обрезался бы при обновлении.
    """

    class Role(models.TextChoices):
        OWNER   = "owner",   "Владелец"
        MANAGER = "manager", "Менеджер"
        CASHIER = "cashier", "Кассир"

    user  = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="store_memberships")
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name="memberships")
    branch = models.ForeignKey(
        StoreBranch, on_delete=models.CASCADE, null=True, blank=True,
        related_name="memberships", verbose_name="Филиал",
        help_text="Пусто — доступ ко всем точкам магазина")
    role  = models.CharField("Роль", max_length=20, choices=Role.choices, default=Role.MANAGER)

    is_active = models.BooleanField(
        "Доступ включён", default=True,
        help_text="Снимите галочку, чтобы отключить сотрудника, не удаляя его")

    can_pos      = models.BooleanField("Касса", default=True)
    can_orders   = models.BooleanField("Заказы", default=True)
    can_catalog  = models.BooleanField("Товары и цены", default=True)
    can_stock    = models.BooleanField("Склад и себестоимость", default=True)
    can_reports  = models.BooleanField("Отчёты и история продаж", default=True)
    can_settings = models.BooleanField("Настройки магазина", default=True)

    class Meta:
        verbose_name        = "Доступ к магазину"
        verbose_name_plural = "Доступы к магазинам"
        unique_together     = ("user", "store", "branch")

    def __str__(self):
        where = f" / {self.branch.name_ru}" if self.branch else " / все точки"
        return f"{self.user} → {self.store}{where} ({self.role or 'владелец'})"

    @property
    def is_owner(self):
        return self.role in ("", self.Role.OWNER)

    @property
    def role_label(self):
        return self.get_role_display() if self.role else "Владелец"

    @property
    def where_label(self):
        return self.branch.name_ru if self.branch else "Все точки"

    def perm_rows(self):
        """[(ключ, подпись, включено)] для шаблона.

        В шаблоне нельзя обратиться к can_<ключ> по переменной, а
        выписывать шесть галочек руками — значит забыть одну при
        добавлении седьмого раздела.
        """
        from shops.access import PERMS, PERM_LABELS
        return [(p, PERM_LABELS[p], getattr(self, f"can_{p}")) for p in PERMS]
