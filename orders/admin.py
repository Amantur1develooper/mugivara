from integrations.dispatch import send_now
from django.contrib import admin
from django.utils.html import format_html

from .models import Order, OrderItem, ConstructorOrderItem
from integrations.tasks import notify_order_status


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 0
    can_delete = False
    readonly_fields = ("item", "qty", "price_snapshot", "old_price_snapshot", "line_total", "created_at")


class ConstructorOrderItemInline(admin.TabularInline):
    model = ConstructorOrderItem
    extra = 0
    can_delete = False
    readonly_fields = (
        "constructor", "constructor_name_snapshot",
        "qty", "unit_price", "line_total", "ingredients_snapshot",
    )


def _set_status_with_notify(queryset, new_status: str):
    for order in queryset:
        old = order.status
        if old == new_status:
            continue
        order.status = new_status
        order.save(update_fields=["status"])
        send_now(notify_order_status, order.id, old, new_status)


@admin.action(description="Перевести в «Принят»")
def mark_accepted(modeladmin, request, queryset):
    _set_status_with_notify(queryset, Order.Status.ACCEPTED)


@admin.action(description="Перевести в «Готовится»")
def mark_cooking(modeladmin, request, queryset):
    _set_status_with_notify(queryset, Order.Status.COOKING)


@admin.action(description="Перевести в «Готов»")
def mark_ready(modeladmin, request, queryset):
    _set_status_with_notify(queryset, Order.Status.READY)


@admin.action(description="Перевести в «Закрыт»")
def mark_closed(modeladmin, request, queryset):
    _set_status_with_notify(queryset, Order.Status.CLOSED)


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = (
        "id", "created", "branch", "type", "status_badge",
        "customer_name", "customer_phone",
        "payment_method", "payment_status",
        "promo_code", "promo_discount",
        "total_amount",
    )

    #: Цвет статуса в списке. «Новый» и «Отменён» — то, на что смотрят
    #: в первую очередь, поэтому они и выделены, а не раскрашено всё.
    STATUS_COLORS = {
        Order.Status.NEW:       ("#c0392b", "#fdecea"),
        Order.Status.ACCEPTED:  ("#b26a00", "#fff4e5"),
        Order.Status.COOKING:   ("#b26a00", "#fff4e5"),
        Order.Status.READY:     ("#2b7a4b", "#e8f6ed"),
        Order.Status.CLOSED:    ("#70707f", "#f0f0f5"),
        Order.Status.CANCELLED: ("#c0392b", "#fdecea"),
    }

    # created_at живёт в абстрактной TimeStampedModel, от которой
    # наследуются 105 моделей: ставить там verbose_name значит породить
    # миграцию в семнадцати приложениях ради подписи колонки. Дешевле
    # подписать её здесь.
    @admin.display(description="Создан", ordering="created_at")
    def created(self, obj):
        return obj.created_at

    @admin.display(description="Статус", ordering="status")
    def status_badge(self, obj):
        color, bg = self.STATUS_COLORS.get(obj.status, ("#70707f", "#f0f0f5"))
        return format_html(
            '<span style="display:inline-block;padding:2px 9px;border-radius:999px;'
            'font-size:11px;font-weight:700;color:{};background:{}">{}</span>',
            color, bg, obj.get_status_display(),
        )
    list_filter   = ("status", "type", "payment_method", "payment_status", "branch__restaurant", "branch")
    search_fields = ("id", "customer_phone", "customer_name", "delivery_address")
    date_hierarchy      = "created_at"
    list_per_page       = 30
    list_select_related = ("branch", "branch__restaurant")
    save_on_top         = True
    inlines = (OrderItemInline, ConstructorOrderItemInline)
    actions = (mark_accepted, mark_cooking, mark_ready, mark_closed)
    readonly_fields = ("total_amount", "created_at", "updated_at")

    fieldsets = (
        ("Заказ", {
            "fields": ("branch", "type", "status", "total_amount", "created_at", "updated_at"),
        }),
        ("Клиент", {
            "fields": ("customer_name", "customer_phone", "delivery_address", "comment"),
        }),
        ("Оплата", {
            "fields": ("payment_method", "payment_status"),
        }),
    )


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display  = ("id", "order", "item", "qty", "price_snapshot", "line_total")
    list_filter   = ("order__branch__restaurant", "order__branch")
    search_fields = ("item__name_ru", "order__customer_name", "order__customer_phone")
    list_per_page       = 50
    list_select_related = ("order", "order__branch", "item")
    readonly_fields = ("order", "item", "qty", "price_snapshot", "line_total", "created_at")
