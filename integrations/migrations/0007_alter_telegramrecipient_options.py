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
        ('integrations', '0006_alter_autosalontelegramrecipient_unique_together_and_more'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='telegramrecipient',
            options={'ordering': ('-is_active', 'kind', 'id'), 'verbose_name': 'Получатель в Telegram', 'verbose_name_plural': 'Получатели в Telegram'},
        ),
    ]
