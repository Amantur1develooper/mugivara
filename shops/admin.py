from decimal import Decimal

from django.contrib import admin
from django.shortcuts import redirect, render
from django.urls import path
from django import forms
from django.db import transaction
from django.contrib import messages

from .models import (ShopCategory, Store, StoreBranch, StoreCategory, StoreProduct, StoreStock,
                     StoreMembership, Warehouse, WarehouseStock,
                     StoreConstructor, StoreConstructorGroup, StoreConstructorIngredient)


@admin.register(StoreMembership)
class StoreMembershipAdmin(admin.ModelAdmin):
    list_display = ("user", "store", "role")
    list_filter  = ("role", "store")
    search_fields = ("user__username", "store__name_ru")


@admin.register(Store)
class StoreAdmin(admin.ModelAdmin):
    # rating и is_active правятся прямо в списке: расставить оценки
    # десятку магазинов, открывая каждый по отдельности, — занятие на полчаса
    list_display = ("name_ru", "rating", "stars", "slug", "is_active")
    list_display_links = ("name_ru",)
    list_editable = ("rating", "is_active")
    list_filter = ("is_active",)
    ordering = ("-rating", "name_ru")
    search_fields = ("name_ru", "name_ky", "name_en", "slug")
    prepopulated_fields = {"slug": ("name_ru",)}
    filter_horizontal = ("shop_categories",)
    fields = ("place_category", "shop_categories", "shop_categories_auto",
              "name_ru", "name_ky", "name_en", "slug", "logo", "about_ru",
              "youtube_url", "instagram_url", "instagram_url_2", "order_phone",
              "rating", "is_active")

    @admin.display(description="Как выглядит")
    def stars(self, obj):
        if not obj.rating:
            return "—"
        full = int(obj.rating)
        half = (obj.rating - full) >= Decimal("0.5")
        return "★" * full + ("⯨" if half else "") + f"  {obj.rating:.1f}"


@admin.register(ShopCategory)
class ShopCategoryAdmin(admin.ModelAdmin):
    """Справочник категорий магазинов — витрина платформы.

    Порядок и активность правятся прямо в списке: это и есть вся
    работа со справочником, открывать каждую категорию незачем.
    """
    list_display = ("swatch", "name_ru", "slug", "icon_key", "shops_count",
                    "sort_order", "is_active")
    list_display_links = ("name_ru",)
    list_editable = ("sort_order", "is_active")
    list_filter = ("is_active",)
    ordering = ("sort_order", "id")
    search_fields = ("name_ru", "name_ky", "name_en", "slug")
    prepopulated_fields = {"slug": ("name_ru",)}

    @admin.display(description="Цвет")
    def swatch(self, obj):
        from django.utils.html import format_html
        return format_html(
            '<span style="display:inline-block;width:18px;height:18px;'
            'border-radius:5px;background:{};border:1px solid rgba(0,0,0,.15)"></span>',
            obj.color)

    @admin.display(description="Магазинов")
    def shops_count(self, obj):
        return obj.stores.filter(is_active=True).count()


@admin.register(StoreBranch)
class StoreBranchAdmin(admin.ModelAdmin):
    list_display = ("store", "name_ru", "city", "phone", "phone2", "is_active")
    list_filter = ("store", "city", "is_active")
    search_fields = ("name_ru", "address", "phone", "phone2")
    change_form_template = "admin/shops/storebranch/change_form.html"

    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<path:object_id>/duplicate/",
                self.admin_site.admin_view(self.duplicate_view),
                name="shops_storebranch_duplicate",
            ),
        ]
        return custom + urls

    def duplicate_view(self, request, object_id):
        original = self.get_object(request, object_id)
        if original is None:
            self.message_user(request, "Филиал не найден.", level=messages.ERROR)
            return redirect("..")

        if not request.user.is_superuser:
            self.message_user(request, "Только суперпользователи могут дублировать.", level=messages.ERROR)
            return redirect("..")

        stock_count = original.stocks.count()

        class DuplicateForm(forms.Form):
            name_ru  = forms.CharField(label="Название (рус)", max_length=200,
                                       initial=original.name_ru + " (копия)")
            name_ky  = forms.CharField(label="Название (кыргызча)", max_length=200,
                                       required=False, initial=original.name_ky)
            name_en  = forms.CharField(label="Название (eng)", max_length=200,
                                       required=False, initial=original.name_en)
            address  = forms.CharField(label="Адрес", max_length=255,
                                       required=False, initial=original.address)
            phone    = forms.CharField(label="WhatsApp (основной)", max_length=32,
                                       required=False, initial=original.phone)
            phone2   = forms.CharField(label="WhatsApp 2 (дополнительный)", max_length=32,
                                       required=False, initial=original.phone2)
            map_url  = forms.URLField(label="Ссылка на карту", required=False,
                                      initial=original.map_url)
            copy_stock = forms.BooleanField(
                label="Скопировать остатки (если не отмечено — qty будет 0)",
                required=False, initial=True,
            )

        if request.method == "POST":
            form = DuplicateForm(request.POST)
            if form.is_valid():
                d = form.cleaned_data
                with transaction.atomic():
                    new_branch = StoreBranch.objects.create(
                        store=original.store,
                        name_ru=d["name_ru"],
                        name_ky=d["name_ky"],
                        name_en=d["name_en"],
                        address=d["address"],
                        phone=d["phone"],
                        phone2=d["phone2"],
                        map_url=d["map_url"],
                        cover_photo=original.cover_photo,
                        delivery_enabled=original.delivery_enabled,
                        min_order_amount=original.min_order_amount,
                        delivery_fee=original.delivery_fee,
                        is_active=original.is_active,
                    )

                    copied = 0
                    for stock in original.stocks.select_related("product").all():
                        StoreStock.objects.create(
                            branch=new_branch,
                            product=stock.product,
                            qty=stock.qty if d["copy_stock"] else 0,
                        )
                        copied += 1

                self.message_user(
                    request,
                    f"Филиал «{new_branch.name_ru}» создан! Скопировано позиций: {copied}.",
                    level=messages.SUCCESS,
                )
                return redirect(f"../../{new_branch.id}/change/")
        else:
            form = DuplicateForm()

        context = {
            **self.admin_site.each_context(request),
            "title": f"Дублировать филиал: {original}",
            "original": original,
            "stock_count": stock_count,
            "form": form,
            "opts": self.model._meta,
        }
        return render(request, "admin/shops/storebranch/duplicate.html", context)


@admin.register(StoreCategory)
class StoreCategoryAdmin(admin.ModelAdmin):
    list_display = ("store", "name_ru", "sort_order", "is_active")
    list_filter = ("store", "is_active")
    ordering = ("store", "sort_order", "id")


@admin.register(StoreProduct)
class StoreProductAdmin(admin.ModelAdmin):
    list_display = ("store", "name_ru", "category", "unit", "cost_price", "price", "margin_display", "is_active")
    list_filter = ("store", "category", "unit", "is_active")
    search_fields = ("name_ru", "name_ky", "name_en")

    @admin.display(description="Маржа")
    def margin_display(self, obj):
        return f"{obj.margin} сом ({obj.margin_pct}%)"


@admin.register(StoreStock)
class StoreStockAdmin(admin.ModelAdmin):
    list_display = ("branch", "product", "qty")
    list_filter = ("branch", "branch__store")
    search_fields = ("product__name_ru", "branch__name_ru")


@admin.register(Warehouse)
class WarehouseAdmin(admin.ModelAdmin):
    list_display = ("store", "name", "address", "is_active")
    list_filter = ("store", "is_active")
    search_fields = ("name", "store__name_ru")


@admin.register(WarehouseStock)
class WarehouseStockAdmin(admin.ModelAdmin):
    list_display = ("warehouse", "product", "qty")
    list_filter = ("warehouse", "warehouse__store")
    search_fields = ("product__name_ru", "warehouse__name")


class StoreConstructorIngredientInline(admin.TabularInline):
    model = StoreConstructorIngredient
    extra = 1
    fields = ("product", "price_override", "write_off_qty", "is_active", "sort_order")
    autocomplete_fields = ("product",)


class StoreConstructorGroupInline(admin.TabularInline):
    model = StoreConstructorGroup
    extra = 1
    fields = ("name", "min_select", "max_select", "sort_order")


@admin.register(StoreConstructor)
class StoreConstructorAdmin(admin.ModelAdmin):
    list_display  = ("store", "name", "base_price", "is_active", "sort_order")
    list_filter   = ("store", "is_active")
    search_fields = ("name", "store__name_ru")
    inlines       = (StoreConstructorGroupInline,)


@admin.register(StoreConstructorGroup)
class StoreConstructorGroupAdmin(admin.ModelAdmin):
    list_display  = ("constructor", "name", "min_select", "max_select", "sort_order")
    list_filter   = ("constructor__store", "constructor")
    inlines       = (StoreConstructorIngredientInline,)
