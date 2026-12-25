"""Русские названия моделей в админке.

Только Meta.verbose_name: AlterModelOptions вообще не доходит до базы,
таблицы не трогаются. Миграция нужна, чтобы состояние моделей сошлось и
makemigrations перестал её предлагать.

Зачем: в меню админки эти модели назывались «Store branchs», «Drug
categorys», «Order items» — по-английски и с неправильным множественным
числом, которое Django достроил сам.
"""

from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('pharmacy', '0004_pharmacy_place_category'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='drug',
            options={'verbose_name': 'Препарат', 'verbose_name_plural': 'Препараты'},
        ),
        migrations.AlterModelOptions(
            name='drugcategory',
            options={'ordering': ('sort_order', 'id'), 'verbose_name': 'Категория препаратов', 'verbose_name_plural': 'Категории препаратов'},
        ),
        migrations.AlterModelOptions(
            name='drugincategory',
            options={'ordering': ('sort_order', 'id'), 'verbose_name': 'Препарат в категории', 'verbose_name_plural': 'Препараты в категориях'},
        ),
        migrations.AlterModelOptions(
            name='pharmacy',
            options={'verbose_name': 'Аптека', 'verbose_name_plural': 'Аптеки'},
        ),
        migrations.AlterModelOptions(
            name='pharmacybranch',
            options={'verbose_name': 'Филиал аптеки', 'verbose_name_plural': 'Филиалы аптек'},
        ),
    ]
