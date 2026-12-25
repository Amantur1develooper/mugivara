"""Опечатки в названиях моделей.

«Каraоке-заведение» было написано наполовину латиницей, «Этажы» и
«Блюды Филиал» — неправильным множественным числом. Только
Meta.verbose_name: до базы AlterModelOptions не доходит.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('reservations', '0011_alter_branchstafftoken_options'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='floor',
            options={'ordering': ('sort_order', 'id'), 'verbose_name': 'Этаж', 'verbose_name_plural': 'Этажи'},
        ),
        migrations.AlterModelOptions(
            name='place',
            options={'verbose_name': 'Место', 'verbose_name_plural': 'Места'},
        ),
    ]
