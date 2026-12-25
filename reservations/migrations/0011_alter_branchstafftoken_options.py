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
        ('reservations', '0010_booking_duration_minutes'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='branchstafftoken',
            options={'verbose_name': 'Ссылка для персонала', 'verbose_name_plural': 'Ссылки для персонала'},
        ),
    ]
