# -*- coding: utf-8 -*-
"""Автоматическая раскладка заведений по категориям кухни.

Руками проставить тип кухни полусотне заведений — долго и потом
забывается при добавлении нового. Поэтому смотрим на то, что у
заведения уже есть: название, разделы меню и сами блюда. Решение
алгоритма — не приговор: категории остаются обычным полем, в админке
и в кабинете их можно поправить.
"""
import re


# ── Справочник категорий ────────────────────────────────────────────────────
# name_kw — слова в названии заведения (сильный признак). Ищутся с начала
#           слова, поэтому «пицц» ловит «Пиццбург». Если нужно слово целиком,
#           допишите \b в конце — иначе «бар» поймает «Баракат».
# kw      — слова в разделах меню и в названиях блюд, обычной подстрокой
RULES = [
    dict(slug="restaurants", name_ru="Рестораны", name_ky="Ресторандар",
         name_en="Restaurants", icon_key="cloche", color="#FF6B35", sort_order=10,
         name_kw=["ресторан", "restaurant"],
         kw=[]),

    dict(slug="oriental", name_ru="Восточная", name_ky="Чыгыш ашканасы",
         name_en="Oriental", icon_key="teapot", color="#C2410C", sort_order=20,
         name_kw=["чайхана", "чайхона", "ошхана", "ашкана", "chaihana", "plov", "плов"],
         kw=["плов", "палоо", "самса", "самсы", "лагман", "манты", "мантов", "бешбармак",
             "шорпо", "куурдак", "боорсок", "лепеш", "чучвара", "ханум",
             "хинкал", "долма", "димлама", "димляма", "тандыр", "ашлянфу",
             "гюро", "уйгурск", "дунганск", "национальн", "казан", "шурпа",
             "кесме", "бозо", "максым", "чалап"]),

    dict(slug="asian", name_ru="Азиатская", name_ky="Азия ашканасы",
         name_en="Asian", icon_key="noodles", color="#DC2626", sort_order=30,
         name_kw=[r"wok\b", r"вок\b", "рамен", "азия", "asian"],
         kw=["рамен", "удон", "фунчоза", "том ям", "том-ям", "пад тай", "пад-тай",
             "бибимбап", "кимчи", "терияки", "гёдза", "гедза", "дим сам", "димсам",
             "спринг ролл", "спринг-ролл", "корейск", "китайск", "японск",
             "тайск", "вьетнамск", "вок", "якитори", "мисо", "соба"]),

    dict(slug="fastfood", name_ru="Фастфуд", name_ky="Фастфуд",
         name_en="Fast food", icon_key="fries", color="#EA580C", sort_order=40,
         name_kw=["фаст", "fast"],
         kw=["фастфуд", "фаст-фуд", "фаст фуд", "хот-дог", "хотдог", "хот дог",
             "наггетс", "картофель фри", "картошка фри", "стрипсы", "твистер",
             "лонгер", "сэндвич", "сендвич", "снек"]),

    dict(slug="burgers", name_ru="Бургеры", name_ky="Бургерлер",
         name_en="Burgers", icon_key="burger", color="#F59E0B", sort_order=50,
         name_kw=["бургер", "burger"],
         kw=["бургер", "burger", "чизбургер", "гамбургер"]),

    dict(slug="shaurma", name_ru="Шаурма", name_ky="Шаурма",
         name_en="Shawarma", icon_key="wrap", color="#B45309", sort_order=60,
         name_kw=["шаурм", "шаверм", "лаваш", "донер", "shawarma", "doner"],
         # Корень, а не слово целиком: иначе «Шаурмы» и «Шаурмак» мимо.
         kw=["шаурм", "шаверм", "донер", "дöner", "в лаваше"]),

    dict(slug="sandwiches", name_ru="Сэндвичи", name_ky="Сэндвичтер",
         name_en="Sandwiches", icon_key="sandwich", color="#16A34A", sort_order=65,
         # «~» — искать где угодно: сэндвичные любят писать название с
         # опечаткой («SONWICH»), и по началу слова такое не поймать.
         name_kw=["сэндвич", "сендвич", "сандвич", "~wich", "subway", "панини",
                  "бутерброд"],
         kw=["сэндвич", "сендвич", "сандвич", "sandwich", "панини", "чиабатт",
             "багет", "сабвей", "бутерброд", "тортилья", "буррито", "кесадиль",
             "клаб-сэндвич", "крок-месье"]),

    dict(slug="pizza", name_ru="Пицца", name_ky="Пицца",
         name_en="Pizza", icon_key="pizza", color="#E11D48", sort_order=70,
         name_kw=["пицц", "pizz"],
         kw=["пицца", "пиццы", "pizza", "кальцоне", "пепперони", "маргарита"]),

    dict(slug="sushi", name_ru="Суши и роллы", name_ky="Суши жана роллдор",
         name_en="Sushi", icon_key="sushi", color="#0EA5E9", sort_order=80,
         name_kw=["суши", "sushi", "ролл"],
         kw=["суши", "ролл", "roll", "сашими", "нигири", "темаки", "филадельфи",
             "калифорни", "маки", "гункан", "урамаки"]),

    dict(slug="grill", name_ru="Шашлык и гриль", name_ky="Шашлык жана гриль",
         name_en="Grill", icon_key="skewer", color="#78350F", sort_order=90,
         name_kw=["мангал", "mangal", "гриль", "grill", "кебап", "кебаб",
                  "kebab", "kebap", "шашлык", "shashlyk", "bbq", "стейк", "steak"],
         kw=["шашлык", "мангал", "гриль", "барбекю", "bbq", "люля", "кебаб",
             "кебап", "на углях", "шампур", "стейк", "рибай", "медальон",
             "на мангале", "ребрышк", "ребрышки"]),

    dict(slug="coffee", name_ru="Кофейни", name_ky="Кофеканалар",
         name_en="Coffee", icon_key="cup", color="#92400E", sort_order=100,
         name_kw=["coffee", "кофе", "кофейн", "espresso"],
         kw=["кофе", "капучино", "латте", "эспрессо", "американо", "раф",
             "флэт уайт", "флет уайт", "какао", "coffee", "матча", "гляссе"]),

    dict(slug="desserts", name_ru="Десерты", name_ky="Десерттер",
         name_en="Desserts", icon_key="cupcake", color="#DB2777", sort_order=110,
         name_kw=["джелатери", "кондитер", "пекарн", "dessert", "сладост", "bakery"],
         kw=["десерт", "торт", "пирожное", "чизкейк", "мороженое", "джелато",
             "круассан", "выпечка", "пекарн", "эклер", "маффин", "брауни",
             "вафл", "блинчик", "блины", "панкейк", "тирамису", "медовик"]),

    dict(slug="breakfast", name_ru="Завтраки", name_ky="Эртең мененки тамак",
         name_en="Breakfast", icon_key="egg", color="#EAB308", sort_order=120,
         name_kw=[],
         kw=["завтрак", "омлет", "сырники", "яичниц", "скрэмбл", "каша",
             "гранола", "овсян", "бенедикт"]),

    dict(slug="bars", name_ru="Бары", name_ky="Барлар",
         name_en="Bars", icon_key="cocktail", color="#7C3AED", sort_order=130,
         name_kw=[r"бар\b", r"паб\b", r"pub\b", "lounge"],
         kw=["пиво", "виски", "вино ", "винная", "ликер", "ликёр", " ром ",
             "джин ", "текила", "настойка", "глинтвейн", "алкоголь",
             "коктейли алкогольные", "разливное"]),
]

BY_SLUG = {r["slug"]: r for r in RULES}

# Категория должна означать «этим заведение известно», а не «такое слово
# встретилось в меню». Поэтому смотрим не на количество совпадений, а на их
# долю: пять роллов в меню на двести блюд суши-баром заведение не делают.
MIN_SHARE = 0.07        # доля блюд категории в меню
MIN_DISHES = 4          # и не меньше скольких блюд
SMALL_MENU = 15         # у коротких меню требования мягче
SMALL_SHARE, SMALL_DISHES = 0.15, 2
MIN_SECTIONS = 2        # либо два отдельных раздела меню…
SEC_MIN_SHARE = 0.04    # …но и они должны что-то значить в меню
MAX_CUISINES = 4        # сколько кухонь максимум показываем у одного заведения


def _norm(text):
    return (text or "").replace("ё", "е").lower()


def _name_hit(name, patterns):
    """Совпадение с начала слова: «пицц» ловит «Пиццбург», но «бар» не
    должен ловить «Баракат» — для таких слов в правиле стоит \b.

    Шаблон с «~» в начале ищется где угодно внутри слова: заведения любят
    играть с написанием («SONWICH», «Wichcraft»), и начало слова там не
    помогает.
    """
    for p in (_norm(x) for x in patterns):
        if p.startswith("~"):
            if p[1:] in name:
                return True
        elif re.search(r"\b" + p, name):
            return True
    return False


def analyse(venue_name, section_names, dish_names, has_hall=False):
    """Разбор одного заведения.

    venue_name — только название (без «о нас»: там почти у всех написано
    «наш ресторан», и признак перестаёт что-либо значить).
    Возвращает список словарей по убыванию уверенности.
    """
    name = _norm(venue_name)
    sections = [_norm(x) for x in section_names]
    dishes = [_norm(x) for x in dish_names]
    total = len(dishes)
    small = total < SMALL_MENU

    rows = []
    for rule in RULES:
        kws = [_norm(k) for k in rule["kw"]]
        name_hit = _name_hit(name, rule["name_kw"])
        sec = sum(1 for s in sections if kws and any(k in s for k in kws))
        hits = sum(1 for d in dishes if kws and any(k in d for k in kws))
        share = (hits / total) if total else 0.0

        if small:
            enough_dishes = hits >= SMALL_DISHES and share >= SMALL_SHARE
        else:
            enough_dishes = hits >= MIN_DISHES and share >= MIN_SHARE
        # Два раздела меню — признак, но только если за ними стоят блюда:
        # «Пицца маки» в суши-баре пиццерией его не делает.
        ok = name_hit or enough_dishes or (sec >= MIN_SECTIONS and share >= SEC_MIN_SHARE)

        rows.append({
            "slug": rule["slug"], "ok": ok, "name_hit": name_hit,
            "sections": sec, "hits": hits, "share": share,
            # Название заведения весит больше любой доли меню: владелец сам
            # сказал, что он пиццерия.
            "rank": (120 if name_hit else 0) + share * 100 + sec * 5,
        })

    # Зал со столами — признак именно ресторана, а не точки навынос.
    for row in rows:
        if row["slug"] == "restaurants" and has_hall:
            row["ok"] = True
            row["rank"] = max(row["rank"], 1)

    rows.sort(key=lambda r: -r["rank"])
    return rows


def pick(rows):
    """Из разбора — список slug'ов, от сильного к слабому."""
    # «Рестораны» — это тип заведения, а не кухня, поэтому он идёт
    # отдельно и не занимает место среди кухонь.
    cuisines = [r["slug"] for r in rows if r["ok"] and r["slug"] != "restaurants"]
    out = cuisines[:MAX_CUISINES]
    if any(r["ok"] and r["slug"] == "restaurants" for r in rows):
        out.append("restaurants")
    return out


def ensure_categories():
    """Создаёт справочник категорий, не затирая правки названий и цветов."""
    from core.models import FoodCategory
    created = 0
    for rule in RULES:
        obj, is_new = FoodCategory.objects.get_or_create(
            slug=rule["slug"],
            defaults=dict(
                name_ru=rule["name_ru"], name_ky=rule["name_ky"],
                name_en=rule["name_en"], icon_key=rule["icon_key"],
                color=rule["color"], sort_order=rule["sort_order"],
            ),
        )
        if is_new:
            created += 1
        elif not obj.icon_key:
            obj.icon_key = rule["icon_key"]
            obj.save(update_fields=["icon_key"])
    return created


# ── Пересчёт для одного заведения ───────────────────────────────────────────

def retag(restaurant):
    """Пересчитывает категории одного заведения по его меню.

    Три запроса: разделы, блюда, залы. Вызывается из фона после правки
    меню, поэтому ответ страницы это не задерживает.
    """
    from django.utils import timezone
    from catalog.models import Category, Item
    from core.models import FoodCategory
    from reservations.models import Floor

    sections = list(Category.objects
                    .filter(menu_set__restaurant=restaurant)
                    .values_list("name_ru", flat=True))
    dishes = list(Item.objects.filter(restaurant=restaurant)
                  .values_list("name_ru", flat=True))
    has_hall = Floor.objects.filter(is_active=True, branch__is_active=True,
                                    branch__restaurant=restaurant).exists()

    slugs = pick(analyse(
        " ".join([restaurant.name_ru, restaurant.name_ky, restaurant.name_en]),
        sections, dishes, has_hall=has_hall,
    ))
    cats = list(FoodCategory.objects.filter(slug__in=slugs))
    restaurant.food_categories.set(cats)
    # update(), а не save(): save() дёрнул бы сигналы и auto_now на updated_at
    type(restaurant).objects.filter(pk=restaurant.pk).update(
        food_tagged_at=timezone.now())
    return [c.slug for c in cats]


# ── Автопересчёт после правки меню ──────────────────────────────────────────
# Правок подряд бывает много: владелец добавляет блюда по одному. Поэтому
# помечаем заведение «надо пересчитать» и ждём несколько секунд — вся серия
# правок схлопывается в один пересчёт.

_RETAG_DELAY = 8          # секунд
_scheduled = set()        # id заведений, пересчёт которых уже запланирован
_scheduled_lock = __import__("threading").Lock()


def schedule_retag(restaurant_id):
    """Помечает заведение и ставит отложенный пересчёт."""
    from core.models import Restaurant

    if not restaurant_id:
        return
    # Метку ставим сразу и в базе: если процесс перезапустят, заведение
    # останется «грязным» и его подберёт команда tag_food_categories.
    Restaurant.objects.filter(pk=restaurant_id).update(food_tagged_at=None)

    with _scheduled_lock:
        if restaurant_id in _scheduled:
            return
        _scheduled.add(restaurant_id)

    from core.background import run_in_background
    run_in_background(_delayed_retag, restaurant_id)


def _delayed_retag(restaurant_id):
    import time

    from django.conf import settings

    from core.models import Restaurant
    # Пауза нужна, чтобы серия правок схлопнулась в один пересчёт.
    # Под тестами задача выполняется сразу в том же потоке, и восемь
    # секунд сна превратили бы прогон в бесконечный.
    if not getattr(settings, "RUN_BACKGROUND_INLINE", False):
        time.sleep(_RETAG_DELAY)
    with _scheduled_lock:
        _scheduled.discard(restaurant_id)
    r = (Restaurant.objects
         .filter(pk=restaurant_id, is_active=True, food_categories_auto=True)
         .first())
    if r:
        retag(r)
