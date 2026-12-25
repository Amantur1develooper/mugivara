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
        ('booking', '0002_reservation_released_at_alter_reservation_end_at_and_more'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='reservation',
            options={'verbose_name': 'Бронь стола', 'verbose_name_plural': 'Брони столов'},
        ),
    ]
