"""Опечатки в названиях моделей.

«Каraоке-заведение» было написано наполовину латиницей, «Этажы» и
«Блюды Филиал» — неправильным множественным числом. Только
Meta.verbose_name: до базы AlterModelOptions не доходит.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('karaoke', '0006_karaokemenucategory_name_en_and_more'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='karaokevenue',
            options={'ordering': ['sort_order', 'name'], 'verbose_name': 'Караоке-заведение', 'verbose_name_plural': 'Караоке-заведения'},
        ),
    ]
