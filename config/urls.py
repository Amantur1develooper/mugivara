from django.contrib import admin
from django.urls import path, include
from django.conf.urls.i18n import i18n_patterns
from config import settings
from public_site.views_table import table_call_waiter, table_cart_update, table_add_to_cart, table_create_order, table_menu, table_cart, table_checkout, table_success
from django.conf.urls.static import static

from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView
from rest_framework_simplejwt.views import TokenRefreshView
from api.auth_views import register_view, login_view, me_view, change_password_view
from hotels.views import room_request_page, room_request_submit
from core import admin_views

urlpatterns = [
    path("i18n/", __import__("django.conf.urls.i18n").conf.urls.i18n.set_language, name="set_language"),
    # Телеграм-бот барбершопа: кнопки под записью и мини-приложение.
    # Намеренно вне i18n_patterns — Telegram не ходит по редиректам языка.
    path("tg/barbershop/", include(("barbershop.tg_urls", "barbershop_tg"),
                                   namespace="barbershop_tg")),
    path("tg/karting/", include(("simracing.tg_urls", "simracing_tg"),
                                namespace="simracing_tg")),
    path("tg/shop/", include(("shops.tg_urls", "shops_tg"), namespace="shops_tg")),

    path("api/print/",    include("printing.urls")),
    path("api/sr-print/", include("simracing.print_urls")),
    path("api/shop-print/", include("shops.print_urls")),
    path("api/bs-print/",   include("barbershop.print_urls")),

    # Swagger / OpenAPI
    path("api/schema/",  SpectacularAPIView.as_view(),                        name="schema"),
    path("api/docs/",    SpectacularSwaggerView.as_view(url_name="schema"),   name="swagger-ui"),

    # Auth
    path("api/auth/register/",        register_view,              name="api-register"),
    path("api/auth/login/",           login_view,                 name="api-login"),
    path("api/auth/refresh/",         TokenRefreshView.as_view(), name="api-token-refresh"),
    path("api/auth/me/",              me_view,                    name="api-me"),
    path("api/auth/change-password/", change_password_view,       name="api-change-password"),

    # REST API v1
    path("api/v1/", include("api.v1.urls")),

    # ── QR-стол: без языкового префикса, без редиректа на язык браузера ──────
    path("t/<str:token>/menu/",                       table_menu,         name="table_menu"),
    path("t/<str:token>/cart/",                       table_cart,         name="table_cart"),
    path("t/<str:token>/cart/update/",                table_cart_update,  name="table_cart_update"),
    path("t/<str:token>/call-waiter/",                table_call_waiter,  name="table_call_waiter"),
    path("t/<str:token>/add/<int:branch_item_id>/",   table_add_to_cart,  name="table_add_to_cart"),
    path("t/<str:token>/checkout/",                   table_checkout,     name="table_checkout"),
    path("t/<str:token>/success/<int:order_id>/",     table_success,      name="table_success"),
    path("t/<str:token>/order/create/",               table_create_order, name="table_create_order"),

    # ── QR в номере отеля: без языкового префикса ──────────────────────────
    path("room/<str:code>/",        room_request_page,   name="hotel_room_request"),
    path("room/<str:code>/submit/", room_request_submit, name="hotel_room_request_submit"),
]

urlpatterns += i18n_patterns(
    # Свои страницы админки — строго ДО admin.site.urls, иначе их съест
    # catch-all самой админки. admin_view даёт вход и проверку прав.
    path("admin/venues/", admin.site.admin_view(admin_views.venues),
         name="admin_venues"),
    path("admin/", admin.site.urls),

    path("pharmacy/", include(("pharmacy.urls", "pharmacy"), namespace="pharmacy")),
    path("shops/", include(("shops.urls", "shops"), namespace="shops")),
    path("hotels/", include(("hotels.urls", "hotels"), namespace="hotels")),
    path("markets/", include(("markets.urls", "markets"), namespace="markets")),
    path("legal/", include(("legal.urls", "legal"), namespace="legal")),
    path("agency/", include(("agency.urls", "agency"), namespace="agency")),
    path("entertainment/karaoke/", include(("karaoke.urls", "karaoke"), namespace="karaoke")),
    path("barbershop/", include(("barbershop.urls", "barbershop"), namespace="barbershop")),
    path("fitness/", include(("fitness.urls", "fitness"), namespace="fitness")),
    path("simracing/", include(("simracing.urls", "simracing"), namespace="simracing")),
    path("eco/", include(("eco.urls", "eco"), namespace="eco")),
    path("printshop/", include(("printshop.urls", "printshop"), namespace="printshop")),
    path("realty/", include(("realestate.urls", "realestate"), namespace="realestate")),
    path("autosalon/", include(("autosalon.urls", "autosalon"), namespace="autosalon")),
    path("metal/", include(("metalwork.urls", "metalwork"), namespace="metalwork")),
    path("cabinet/", include(("dashboard.urls", "dashboard"), namespace="dashboard")),
    # Кабинет фитнес-клуба: своё приложение, но внутри общего /cabinet/,
    # чтобы адреса и вход были такими же, как у других направлений.
    path("cabinet/fitness/", include(("fitness.dash_urls", "fitness_dash"),
                                     namespace="fitness_dash")),
    path("rcabinet/", include(("realestate.cabinet_urls", "rcabinet"), namespace="rcabinet")),
    path("acabinet/", include(("autosalon.cabinet_urls", "acabinet"), namespace="acabinet")),
    path("mcabinet/", include(("metalwork.cabinet_urls", "mcabinet"), namespace="mcabinet")),
    path("", include("public_site.urls")),
)


if settings.DEBUG:
    # ВАЖНО: статика в DEV лучше так (из STATICFILES_DIRS и static/ внутри приложений)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    
admin.site.site_header = "Администрирование Webordo"
admin.site.site_title = "Webordo"
admin.site.index_title = "Панель управления"