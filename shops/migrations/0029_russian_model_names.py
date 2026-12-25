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
        ('shops', '0028_store_staff_access'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='storebranch',
            options={'verbose_name': 'Точка магазина', 'verbose_name_plural': 'Точки магазинов'},
        ),
        migrations.AlterModelOptions(
            name='storecategory',
            options={'ordering': ('sort_order', 'id'), 'verbose_name': 'Категория товаров', 'verbose_name_plural': 'Категории товаров'},
        ),
        migrations.AlterModelOptions(
            name='storeproduct',
            options={'verbose_name': 'Товар', 'verbose_name_plural': 'Товары'},
        ),
        migrations.AlterModelOptions(
            name='storestock',
            options={'verbose_name': 'Остаток на точке', 'verbose_name_plural': 'Остатки на точках'},
        ),
    ]
