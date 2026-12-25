from django.contrib import admin, messages
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth import get_user_model
from django.shortcuts import redirect, render
from django.urls import path
from django import forms
from django.contrib.admin.widgets import AutocompleteSelect
from django.db import transaction
from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html
from datetime import timedelta
from .models import Restaurant, Branch, Membership, PromoCode, Banner, PlaceCategory, Review, TeamMember, FoodCategory
from catalog.models import MenuSet, Item, BranchMenuSet, BranchItem
from catalog.models import BranchItem as CatalogBranchItem
from catalog.services import sync_branch_menu, ensure_links_for_branch_item
from integrations.admin import BranchTelegramLinkInline

class BranchItemItemSelect(AutocompleteSelect):
    def __init__(self, field, admin_site, branch_id, attrs=None):
        self.branch_id = str(branch_id)
        super().__init__(field, admin_site, attrs)

    def url_parameters(self):
        params = super().url_parameters()
        params["branch_id"] = self.branch_id
        return params




class BranchMenuSetInline(admin.TabularInline):
    model = BranchMenuSet
    extra = 0
    fields = ("menu_set", "is_active")
    autocomplete_fields = ("menu_set",)

  


class BranchItemForm(forms.ModelForm):
    class Meta:
        model = BranchItem
        fields = ("item", "price", "is_available", "sort_order")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # запретим менять item у существующих строк
        if self.instance and self.instance.pk:
            self.fields["item"].disabled = True


class BranchItemInline(admin.TabularInline):
    model = BranchItem
    form = BranchItemForm
    extra = 1

    fields = ("item", "menusets", "price", "is_available", "sort_order")
    readonly_fields = ("menusets",)
    autocomplete_fields = ("item",)

    @admin.display(description="Меню-сеты")
    def menusets(self, obj):
        if not obj.pk or not obj.item_id:
            return "—"
        sets = []
        seen = set()
        for ic in obj.item.item_categories.all():
            ms = ic.category.menu_set.name
            if ms not in seen:
                seen.add(ms)
                sets.append(ms)
        if not sets:
            return "—"
        s = ", ".join(sets[:2])
        return s + ("…" if len(sets) > 2 else "")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("item").prefetch_related(
            "item__item_categories__category__menu_set"
        )

    def get_formset(self, request, obj=None, **kwargs):
        fs = super().get_formset(request, obj, **kwargs)
        if obj is not None:
            # queryset “на всякий случай”, если отключишь autocomplete
            fs.form.base_fields["item"].queryset = Item.objects.filter(restaurant=obj.restaurant)

            # ВАЖНО: передаём ПОЛЕ BranchItem.item (а не remote_field!)
            db_field = CatalogBranchItem._meta.get_field("item")
            fs.form.base_fields["item"].widget = BranchItemItemSelect(db_field, self.admin_site, obj.pk)

        return fs






class TelegramConnectedFilter(admin.SimpleListFilter):
    """Фильтр «филиалы без Telegram».

    Нужен, чтобы ссылка с главной («33 филиала без Telegram») вела не на
    весь список из полусотни точек, а ровно на те, у которых проблема.
    """
    title = "Telegram"
    parameter_name = "tg"

    def lookups(self, request, model_admin):
        return (("no", "Нет получателей — заказы не дойдут"),
                ("yes", "Подключён"))

    def queryset(self, request, queryset):
        if self.value() == "no":
            return queryset.filter(tg_count=0)
        if self.value() == "yes":
            return queryset.filter(tg_count__gt=0)
        return queryset


@admin.action(description="Синхронизировать меню (создать категории/блюда/связи)")
def sync_menu_action(modeladmin, request, queryset):
    for branch in queryset:
        stats = sync_branch_menu(branch)
        modeladmin.message_user(
            request,
            f"{branch.name_ru}: MenuSet={stats['menu_sets']}, Категории+{stats['branch_categories']}, "
            f"Блюда+{stats['branch_items']}, Связи+{stats['links']}",
            level=messages.SUCCESS
        )


    # остальное как у тебя
@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = (
        "id", "restaurant", "name_ru", "is_active", "telegram",
        "delivery_enabled", "min_order_amount", "delivery_fee",
    )
    list_filter         = (TelegramConnectedFilter, "restaurant", "is_active",
                           "delivery_enabled")
    list_select_related = ("restaurant",)
    list_per_page       = 30
    save_on_top         = True
    search_fields       = ("name_ru", "name_ky", "name_en", "address", "phone")
    inlines             = (BranchMenuSetInline, BranchTelegramLinkInline, BranchItemInline)
    actions             = (sync_menu_action,)
    readonly_fields     = ("created_at", "updated_at")

    change_form_template = "admin/core/branch/change_form.html"

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            tg_count=Count("tg_recipients",
                           filter=Q(tg_recipients__is_active=True),
                           distinct=True),
        )

    @admin.display(description="Telegram", ordering="tg_count")
    def telegram(self, obj):
        # Филиал без активного получателя просто не узнает о заказе, а
        # снаружи это выглядит как «сайт не работает». Поэтому красным.
        if obj.tg_count:
            return format_html('<span style="color:#2b7a4b">{}</span>', obj.tg_count)
        return format_html('<b style="color:#c0392b">{}</b>', "нет")

    fieldsets = (
        ("Основное", {"fields": (
            "restaurant", "name_ru", "name_ky", "name_en",
            "address", "phone", "whatsapp", "map_url", "external_url",
            "is_active",
        )}),
        ("Доставка", {"fields": (
            "delivery_enabled", "min_order_amount", "delivery_fee",
            "pos_delivery_fee_enabled", "free_delivery_from",
        )}),
        ("Оплата", {"fields": ("pay_cash_enabled", "pay_online_enabled")}),
        ("Печать", {"fields": ("print_on_accept",)}),
        ("Режим работы", {"fields": (
            "is_open_24h", "open_time", "close_time", "work_days",
        )}),
        ("Медиа", {"fields": ("cover_photo", "promo_photo")}),
        ("Координаты", {"fields": ("lat", "lon"), "classes": ("collapse",)}),
        ("Служебное", {"fields": ("created_at", "updated_at"), "classes": ("collapse",)}),
    )

    def save_formset(self, request, form, formset, change):
        # Сохраняем inline как обычно
        super().save_formset(request, form, formset, change)

        # Если это inline BranchItem — делаем автосвязи категорий для новых блюд
        if formset.model is BranchItem:
            for obj in getattr(formset, "new_objects", []):
                ensure_links_for_branch_item(obj)

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/sync-menu/",
                self.admin_site.admin_view(self.sync_menu_view),
                name="core_branch_sync_menu",
            ),
            path(
                "<path:object_id>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="core_branch_duplicate",
            ),
        ]
        return custom + urls

    def sync_menu_view(self, request, object_id):
        branch = self.get_object(request, object_id)
        stats = sync_branch_menu(branch)
        self.message_user(
            request,
            f"Готово: MenuSet={stats['menu_sets']}, Категории+{stats['branch_categories']}, "
            f"Блюда+{stats['branch_items']}, Связи+{stats['links']}",
            level=messages.SUCCESS,
        )
        return redirect(request.META.get("HTTP_REFERER", "../"))

    def duplicate_view(self, request, object_id):
        from catalog.models import BranchMenuSet, BranchItem, BranchCategory, BranchCategoryItem

        original = self.get_object(request, object_id)
        if original is None:
            self.message_user(request, "Филиал не найден.", level=messages.ERROR)
            return redirect("..")

        if not request.user.is_superuser:
            self.message_user(request, "Только суперпользователи могут дублировать филиалы.", level=messages.ERROR)
            return redirect("..")

        class DuplicateForm(forms.Form):
            name_ru  = forms.CharField(label="Название (рус)", max_length=200,
                                       initial=original.name_ru + " (копия)")
            name_ky  = forms.CharField(label="Название (кыргызча)", max_length=200,
                                       required=False, initial=original.name_ky)
            name_en  = forms.CharField(label="Название (eng)", max_length=200,
                                       required=False, initial=original.name_en)
            address  = forms.CharField(label="Адрес", max_length=300,
                                       required=False, initial=original.address)
            phone    = forms.CharField(label="Телефон", max_length=50,
                                       required=False, initial=original.phone)
            copy_prices = forms.BooleanField(
                label="Скопировать цены (если не отмечено — цены будут 0)",
                required=False, initial=True,
            )

        if request.method == "POST":
            form = DuplicateForm(request.POST)
            if form.is_valid():
                d = form.cleaned_data
                with transaction.atomic():
                    # 1. Новый филиал
                    new_branch = Branch.objects.create(
                        restaurant=original.restaurant,
                        name_ru=d["name_ru"],
                        name_ky=d["name_ky"],
                        name_en=d["name_en"],
                        address=d["address"],
                        phone=d["phone"],
                        is_active=original.is_active,
                        delivery_enabled=original.delivery_enabled,
                        min_order_amount=original.min_order_amount,
                        delivery_fee=original.delivery_fee,
                        free_delivery_from=original.free_delivery_from,
                        is_open_24h=original.is_open_24h,
                        open_time=original.open_time,
                        close_time=original.close_time,
                        cover_photo=original.cover_photo,
                        external_url=original.external_url,
                    )

                    # 2. MenuSets
                    for bms in original.branch_menu_sets.all():
                        BranchMenuSet.objects.create(
                            branch=new_branch,
                            menu_set=bms.menu_set,
                            is_active=bms.is_active,
                        )

                    # 3. BranchItem — те же Item, но новые записи (цены опционально)
                    old_to_new_bi = {}  # old BranchItem.id → new BranchItem
                    for bi in original.branch_items.select_related("item").all():
                        new_bi = BranchItem.objects.create(
                            branch=new_branch,
                            item=bi.item,
                            price=bi.price if d["copy_prices"] else 0,
                            is_available=bi.is_available,
                            sort_order=bi.sort_order,
                            delivery_available=bi.delivery_available,
                        )
                        old_to_new_bi[bi.id] = new_bi

                    # 4. BranchCategory — те же Category
                    old_to_new_bc = {}  # old BranchCategory.id → new BranchCategory
                    for bc in original.branch_categories.select_related("category").all():
                        new_bc = BranchCategory.objects.create(
                            branch=new_branch,
                            category=bc.category,
                            sort_order=bc.sort_order,
                            is_active=bc.is_active,
                        )
                        old_to_new_bc[bc.id] = new_bc

                    # 5. BranchCategoryItem — связи категорий и блюд
                    for bc in original.branch_categories.prefetch_related("items_in_category__branch_item").all():
                        new_bc = old_to_new_bc.get(bc.id)
                        if not new_bc:
                            continue
                        for bci in bc.items_in_category.all():
                            new_bi = old_to_new_bi.get(bci.branch_item_id)
                            if new_bi:
                                BranchCategoryItem.objects.create(
                                    branch_category=new_bc,
                                    branch_item=new_bi,
                                    sort_order=bci.sort_order,
                                )

                self.message_user(
                    request,
                    f"Филиал «{new_branch.name_ru}» успешно создан! "
                    f"Скопировано блюд: {len(old_to_new_bi)}, категорий: {len(old_to_new_bc)}.",
                    level=messages.SUCCESS,
                )
                return redirect(f"../../{new_branch.id}/change/")
        else:
            form = DuplicateForm()

        context = {
            **self.admin_site.each_context(request),
            "title": f"Дублировать филиал: {original}",
            "original": original,
            "form": form,
            "opts": self.model._meta,
        }
        return render(request, "admin/core/branch/duplicate.html", context)


@admin.register(PlaceCategory)
class PlaceCategoryAdmin(admin.ModelAdmin):
    list_display  = ("slug", "name_ru", "sort_order", "is_active",
                     "supports_catalog", "supports_ordering", "supports_booking")
    list_editable = ("sort_order", "is_active")
    search_fields = ("slug", "name_ru")
    ordering      = ("sort_order", "id")
    fieldsets = (
        (None, {"fields": (
            ("slug", "sort_order", "is_active"),
            ("name_ru", "name_ky", "name_en"),
            ("subtitle_ru", "subtitle_ky", "subtitle_en"),
            "icon",
        )}),
        ("Флаги поведения", {"fields": (
            ("supports_catalog", "supports_ordering", "supports_booking"),
            ("item_noun_ru", "item_noun_ky", "item_noun_en"),
        )}),
    )


@admin.register(FoodCategory)
class FoodCategoryAdmin(admin.ModelAdmin):
    list_display  = ("sort_order", "name_ru", "slug", "icon_key", "color", "venues", "is_active")
    list_display_links = ("name_ru",)
    list_editable = ("sort_order", "is_active")
    search_fields = ("name_ru", "slug")
    ordering      = ("sort_order", "id")

    @admin.display(description="Заведений")
    def venues(self, obj):
        return obj.restaurants.count()


@admin.register(Restaurant)
class RestaurantAdmin(admin.ModelAdmin):
    # Список заведений — главная рабочая таблица платформы, поэтому в ней
    # сразу видно не только название, но и живёт ли клиент: сколько у него
    # точек и сколько заказов прошло за неделю. Заведение с тремя точками
    # и нулём заказов — это тот, кому надо звонить.
    list_display  = ("name_ru", "slug", "place_category", "cuisines",
                     "branch_count", "orders_week", "rating",
                     "is_active", "is_suspended", "site_link")
    list_display_links = ("name_ru",)
    # Правится прямо в списке: отключить и включить за неоплату нужно
    # быстро, заходить в карточку ради одной галочки долго.
    list_editable = ("rating", "is_active", "is_suspended")
    search_fields = ("name_ru", "slug")
    list_filter   = ("is_active", "is_suspended", "place_category", "food_categories")
    ordering      = ("-rating",)
    list_per_page = 50
    filter_horizontal = ("food_categories",)
    actions       = ("suspend_for_debt", "unsuspend")

    @admin.display(description="Точек", ordering="branch_count")
    def branch_count(self, obj):
        return obj.branch_count

    @admin.display(description="Заказов за 7 дней", ordering="orders_week")
    def orders_week(self, obj):
        # format_html без аргументов в Django 6 кидает TypeError, поэтому
        # текст всегда передаётся параметром, даже когда он постоянный.
        if not obj.orders_week:
            return format_html('<span style="color:#c0392b">{}</span>', 0)
        return obj.orders_week

    @admin.display(description="Сайт")
    def site_link(self, obj):
        if not obj.slug:
            return "—"
        url = reverse("public_site:restaurant_detail", kwargs={"slug": obj.slug})
        return format_html('<a href="{}" target="_blank" rel="noopener">открыть</a>', url)

    @admin.action(description="Отключить за неоплату")
    def suspend_for_debt(self, request, queryset):
        n = queryset.update(is_suspended=True)
        self.message_user(request, f"Отключено за неоплату: {n}")

    @admin.action(description="Включить обратно (оплачено)")
    def unsuspend(self, request, queryset):
        n = queryset.update(is_suspended=False)
        self.message_user(request, f"Включено обратно: {n}")

    @admin.display(description="Кухня")
    def cuisines(self, obj):
        return ", ".join(c.name_ru for c in obj.food_categories.all()) or "—"

    def save_model(self, request, obj, form, change):
        # Запоминаем, что было, чтобы отличить ручную правку категорий от
        # сохранения заведения по другому поводу.
        self._cats_before = (set(obj.food_categories.values_list("id", flat=True))
                             if obj.pk else set())
        super().save_model(request, obj, form, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj = form.instance
        after = set(obj.food_categories.values_list("id", flat=True))
        if after != getattr(self, "_cats_before", set()):
            # Человек поправил категории руками — алгоритм больше их не трогает.
            Restaurant.objects.filter(pk=obj.pk).update(food_categories_auto=False)

    def get_queryset(self, request):
        # distinct=True обязателен: два Count по разным обратным связям в
        # одном запросе иначе перемножают строки джойна и дают чушь.
        week_ago = timezone.localdate() - timedelta(days=6)
        return (super().get_queryset(request)
                .prefetch_related("food_categories")
                .annotate(
                    branch_count=Count("branches", distinct=True),
                    orders_week=Count(
                        "branches__orders",
                        filter=Q(branches__orders__created_at__date__gte=week_ago),
                        distinct=True,
                    ),
                ))

    fieldsets = (
        (None, {"fields": (
            ("name_ru", "name_ky", "name_en"),
            ("slug", "place_category"),
            "food_categories",
            "food_categories_auto",
            ("logo", "cover"),
            ("is_active", "rating"),
        )}),
        ("Контакты", {"fields": (
            ("phone", "whatsapp"),
        )}),
        ("О нас", {"fields": ("about_ru", "about_ky", "about_en")}),
    )



@admin.register(PromoCode)
class PromoCodeAdmin(admin.ModelAdmin):
    list_display        = ("code", "branch", "discount_type", "discount_value", "valid_until", "is_active", "used_count", "max_uses")
    list_filter         = ("discount_type", "is_active", "branch__restaurant")
    list_select_related = ("branch", "branch__restaurant")
    list_per_page       = 30
    search_fields       = ("code", "branch__name_ru", "branch__restaurant__name_ru")
    list_editable       = ("is_active",)


@admin.register(Banner)
class BannerAdmin(admin.ModelAdmin):
    list_display    = ("title", "is_active", "sort_order", "click_count")
    list_filter     = ("is_active",)
    readonly_fields = ("click_count",)
    fields = (
        "title", "is_active", "sort_order",
        "image_wide", "image_tablet", "image_mobile",
        "link_url", "click_count",
    )


@admin.register(TeamMember)
class TeamMemberAdmin(admin.ModelAdmin):
    list_display  = ("photo_preview", "name_ru", "role_ru", "phone", "email", "is_active", "sort_order")
    list_filter   = ("is_active",)
    search_fields = ("name_ru", "name_ky", "name_en", "role_ru", "email", "phone")
    fieldsets = (
        ("Фото", {"fields": ("photo", "photo_preview")}),
        ("Имя", {"fields": ("name_ru", "name_ky", "name_en")}),
        ("Должность", {"fields": ("role_ru", "role_ky", "role_en")}),
        ("О себе", {"fields": ("bio_ru", "bio_ky", "bio_en")}),
        ("Контакты", {"fields": ("phone", "email", "whatsapp_url", "instagram_url")}),
        ("Показ на сайте", {"fields": ("is_active", "sort_order")}),
    )
    readonly_fields = ("photo_preview",)

    @admin.display(description="Фото")
    def photo_preview(self, obj):
        if obj.photo:
            return format_html('<img src="{}" style="width:64px;height:64px;object-fit:cover;border-radius:12px">', obj.photo.url)
        return "—"


@admin.register(Membership)
class MembershipAdmin(admin.ModelAdmin):
    list_display        = ("id", "user", "restaurant", "branch", "role", "created_at")
    list_filter         = ("role", "restaurant", "branch")
    list_select_related = ("user", "restaurant", "branch")
    list_per_page       = 30
    search_fields       = ("user__username", "restaurant__name_ru", "branch__name_ru")
    autocomplete_fields = ("user", "restaurant", "branch")


# ── Inline членств в карточке пользователя ──────────────────────────────────

class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 1
    fields = ("restaurant", "branch", "role")
    autocomplete_fields = ("restaurant", "branch")
    verbose_name = "Доступ к ресторану"
    verbose_name_plural = "Доступы к ресторанам"


User = get_user_model()

# отменяем дефолтную регистрацию UserAdmin чтобы добавить inline
admin.site.unregister(User)

@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = (MembershipInline,)
    list_display = ("username", "email", "first_name", "last_name", "is_staff", "restaurants_list")

    @admin.display(description="Рестораны")
    def restaurants_list(self, obj):
        names = (
            Membership.objects
            .filter(user=obj)
            .select_related("restaurant")
            .values_list("restaurant__name_ru", flat=True)
            .distinct()
        )
        return ", ".join(names) if names else "—"


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):
    list_display  = ("created_at", "author", "branch", "short", "is_published")
    list_filter   = ("branch__restaurant", "is_published")
    list_editable = ("is_published",)
    list_select_related = ("branch", "branch__restaurant")
    search_fields = ("nickname", "phone", "text")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "order")

    @admin.display(description="Отзыв")
    def short(self, obj):
        return obj.text[:70] + ("…" if len(obj.text) > 70 else "")
