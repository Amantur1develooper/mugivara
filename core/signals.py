# -*- coding: utf-8 -*-
"""Категории кухни пересчитываются сами, когда меняется меню."""

from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver


def _schedule(restaurant_id):
    from core.food_tagger import schedule_retag
    schedule_retag(restaurant_id)


@receiver(post_save, sender="catalog.Item")
@receiver(post_delete, sender="catalog.Item")
def _item_changed(sender, instance, **kwargs):
    _schedule(instance.restaurant_id)


@receiver(post_save, sender="catalog.Category")
@receiver(post_delete, sender="catalog.Category")
def _section_changed(sender, instance, **kwargs):
    menu_set = getattr(instance, "menu_set", None)
    _schedule(getattr(menu_set, "restaurant_id", None))


@receiver(post_save, sender="reservations.Floor")
@receiver(post_delete, sender="reservations.Floor")
def _hall_changed(sender, instance, **kwargs):
    # Зал со столами — признак именно ресторана, а не точки навынос.
    branch = getattr(instance, "branch", None)
    _schedule(getattr(branch, "restaurant_id", None))
