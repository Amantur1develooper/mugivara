"""Опечатки в названиях моделей.

«Каraоке-заведение» было написано наполовину латиницей, «Этажы» и
«Блюды Филиал» — неправильным множественным числом. Только
Meta.verbose_name: до базы AlterModelOptions не доходит.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0026_russian_field_labels'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='branchitem',
            options={'verbose_name': 'Блюдо на точке (цена)', 'verbose_name_plural': 'Блюда на точках (цены)'},
        ),
        migrations.AlterModelOptions(
            name='menuset',
            options={'verbose_name': 'Меню-сет', 'verbose_name_plural': 'Меню-сеты'},
        ),
    ]
