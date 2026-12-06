# -*- coding: utf-8 -*-
"""Рисует логотип юридической организации и ставит его в поле «Логотип».

Знак рисуется геометрией, а не берётся из интернета: у большинства
организаций логотипа нет, а чужую картинку ставить нельзя. Получается
монограмма — весы и инициалы золотом по тёмно-синему, те же цвета, что
у запасного знака в шаблонах, так что страница не меняет вид, когда
картинку всё-таки загружают.

    python manage.py draw_legal_logo kunguroff-partners
    python manage.py draw_legal_logo kunguroff-partners --initials "K&P"
    python manage.py draw_legal_logo kunguroff-partners --force
    python manage.py draw_legal_logo kunguroff-partners --out /tmp/logo.png

Уже стоящий логотип не затирается без --force: его мог загрузить сам
клиент, и нарисованная монограмма ему не замена.

Шрифт берём из репозитория (shops/fonts) — системные на сервере другие,
и логотип бы поехал. Нет шрифта — рисуем знак без инициалов.
"""
import io
import re

from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError

SIZE = 512          # итоговая сторона PNG
SS = 4              # рисуем крупнее и уменьшаем — так ровные края
BG_TOP = (0x13, 0x21, 0x3A)
BG_BOTTOM = (0x27, 0x47, 0x7A)
GOLD = (0xE8, 0xC7, 0x7E)

SKIP_WORDS = {"и", "and", "the", "of", "по"}


def initials_for(name):
    """«Kunguroff & Partners» → «K&P», «Контора» → «К»."""
    words = [w for w in re.split(r"[^0-9A-Za-zА-Яа-яЁё]+", name or "") if w]
    letters = [w[0].upper() for w in words if w.lower() not in SKIP_WORDS][:2]
    if not letters:
        return ""
    joiner = "&" if re.search(r"&|\band\b", name or "", re.I) else ""
    return joiner.join(letters)


class Canvas:
    """Тонкая обёртка над ImageDraw: координаты в сетке 1000×1000.

    Pillow рисует линии плоскими концами, поэтому на стыках сами
    дорисовываем круги — иначе на сгибах весов остаются зазубрины.
    """

    def __init__(self, draw, unit):
        self.d = draw
        self.u = unit

    def _p(self, x, y):
        return (x * self.u, y * self.u)

    def seg(self, p1, p2, w, color):
        r = w * self.u / 2
        self.d.line([self._p(*p1), self._p(*p2)], fill=color, width=int(w * self.u))
        for p in (p1, p2):
            x, y = self._p(*p)
            self.d.ellipse([x - r, y - r, x + r, y + r], fill=color)

    def poly(self, points, w, color):
        for a, b in zip(points, points[1:]):
            self.seg(a, b, w, color)

    def circle(self, c, r, w, color):
        x, y = self._p(*c)
        rr = r * self.u
        self.d.ellipse([x - rr, y - rr, x + rr, y + rr],
                       outline=color, width=max(1, int(w * self.u)))

    def quad(self, p0, p1, p2, w, color, steps=36):
        """Квадратичная кривая — у Pillow её нет, считаем точки сами."""
        pts = []
        for i in range(steps + 1):
            t = i / steps
            k = (1 - t)
            pts.append((k * k * p0[0] + 2 * k * t * p1[0] + t * t * p2[0],
                        k * k * p0[1] + 2 * k * t * p1[1] + t * t * p2[1]))
        self.poly(pts, w, color)


def _font(size):
    from pathlib import Path

    from django.conf import settings
    from PIL import ImageFont

    path = Path(settings.BASE_DIR) / "shops" / "fonts" / "DejaVuSansCondensed-Bold.ttf"
    if not path.exists():
        return None
    try:
        return ImageFont.truetype(str(path), size)
    except OSError:
        return None


def render(initials=""):
    """PNG-байты логотипа SIZE×SIZE."""
    from PIL import Image, ImageDraw

    px = SIZE * SS
    img = Image.new("RGB", (px, px), BG_TOP)
    d = ImageDraw.Draw(img)

    # ── Фон: градиент по диагонали ────────────────────────────────────────
    # Считаем по строкам со сдвигом, чтобы свет шёл из левого верхнего угла.
    for y in range(px):
        t = y / (px - 1)
        d.line([(0, y), (px, y)],
               fill=tuple(int(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM)))

    # ── Тонкая золотая рамка ──────────────────────────────────────────────
    frame = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    fd = ImageDraw.Draw(frame)
    inset = int(px * 0.055)
    fd.rounded_rectangle([inset, inset, px - inset, px - inset],
                         radius=int(px * 0.075), outline=GOLD + (74,),
                         width=max(1, int(px * 0.004)))
    img = Image.alpha_composite(img.convert("RGBA"), frame).convert("RGB")
    d = ImageDraw.Draw(img)

    c = Canvas(d, px / 1000)
    has_text = bool(initials)

    # ── Весы ──────────────────────────────────────────────────────────────
    # Та же геометрия, что у значка #ls-scales в шаблонах: сетка 24
    # растянута в квадрат 520 и поставлена по центру. Без инициалов знак
    # опускаем ниже — иначе он висит в верхней половине.
    k, ox = 520 / 24.0, 240.0
    oy = 170.0 if has_text else 240.0
    f = lambda x, y: (ox + x * k, oy + y * k)
    w = 1.6 * k                            # обводка 1.6 сетки значка

    c.circle(f(12, 4.4), 1.3 * k, w, GOLD)
    c.seg(f(12, 5.7), f(12, 19), w, GOLD)
    c.seg(f(8.8, 19), f(15.2, 19), w, GOLD)
    c.seg(f(3.6, 7.6), f(20.4, 7.6), w, GOLD)
    c.seg(f(5.2, 7.6), f(5.2, 9.8), w, GOLD)
    c.seg(f(18.8, 7.6), f(18.8, 9.8), w, GOLD)
    c.quad(f(2.2, 9.8), f(5.2, 14.4), f(8.2, 9.8), w, GOLD)
    c.quad(f(15.8, 9.8), f(18.8, 14.4), f(21.8, 9.8), w, GOLD)

    # ── Инициалы ──────────────────────────────────────────────────────────
    if has_text:
        font = _font(int(px * 0.155))
        if font is not None:
            track = int(px * 0.012)          # разрядка: монограмма дышит
            widths = [d.textlength(ch, font=font) for ch in initials]
            total = sum(widths) + track * (len(initials) - 1)
            x = (px - total) / 2
            top = px * 0.735
            for ch, cw in zip(initials, widths):
                d.text((x, top), ch, font=font, fill=GOLD, anchor="lt")
                x += cw + track

    buf = io.BytesIO()
    img.resize((SIZE, SIZE), Image.LANCZOS).save(buf, format="PNG", optimize=True)
    return buf.getvalue()


class Command(BaseCommand):
    help = "Рисует логотип (весы + инициалы) для юр. организации"

    def add_arguments(self, parser):
        parser.add_argument("slug", help="slug организации, например kunguroff-partners")
        parser.add_argument("--initials", default="",
                            help="что написать под знаком; по умолчанию — из названия")
        parser.add_argument("--force", action="store_true",
                            help="перерисовать, даже если логотип уже стоит")
        parser.add_argument("--out", default="",
                            help="сохранить в файл и не трогать базу")

    def handle(self, *args, **opts):
        from legal.models import LegalOrg

        try:
            org = LegalOrg.objects.get(slug=opts["slug"])
        except LegalOrg.DoesNotExist:
            raise CommandError(f"Организация со slug «{opts['slug']}» не найдена")

        initials = opts["initials"] or initials_for(org.name)
        png = render(initials)

        if opts["out"]:
            with open(opts["out"], "wb") as fh:
                fh.write(png)
            self.stdout.write(self.style.SUCCESS(
                f"Логотип «{initials}» сохранён: {opts['out']} ({len(png)} байт)"))
            return

        if org.logo and not opts["force"]:
            self.stdout.write(self.style.WARNING(
                f"У «{org.name}» логотип уже стоит ({org.logo.name}) — не меняю. "
                "Перерисовать: --force"))
            return

        org.logo.save(f"{org.slug}.png", ContentFile(png), save=True)
        self.stdout.write(self.style.SUCCESS(
            f"Логотип «{initials}» готов: {org.logo.name} ({len(png)} байт)"))
