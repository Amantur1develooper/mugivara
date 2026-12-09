# -*- coding: utf-8 -*-
"""Снимает заморозку с абонементов, у которых её срок уже вышел.

Кабинет делает это и сам — на главной, в списке клиентов и на проходе, —
так что без команды ничего не сломается. Она нужна для клубов, где в
кабинет заходят раз в неделю: раз в сутки по крону состояние остаётся
правильным, даже если страницу никто не открывал.

    python manage.py fitness_thaw
    python manage.py fitness_thaw --dry-run

В крон:
    0 1 * * * cd /var/www/mugivara && .venv/bin/python manage.py fitness_thaw
"""
from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = "Снимает заморозку у абонементов, у которых вышел её срок"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true",
                            help="только показать, кого разморозит")

    def handle(self, *args, **opts):
        from fitness.models import Membership
        from fitness.services import thaw_expired

        today = timezone.localdate()
        due = (Membership.objects
               .filter(is_frozen=True, freeze_until__lte=today)
               .select_related("member", "plan"))

        for ms in due:
            self.stdout.write(f"{ms.member.full_name} — «{ms.plan.name}», "
                              f"заморозка с {ms.freeze_start:%d.%m.%Y} "
                              f"на {ms.freeze_days} дн.")

        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING(
                f"Это пробный запуск. Разморозил бы: {due.count()}"))
            return

        n = thaw_expired(today=today)
        self.stdout.write(self.style.SUCCESS(f"Разморожено абонементов: {n}"))
