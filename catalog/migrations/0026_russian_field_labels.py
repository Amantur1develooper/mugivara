"""Русские подписи полей в админке.

Только verbose_name: в базе ничего не меняется, таблицы не трогаются,
данные не переписываются. Миграция нужна лишь потому, что Django держит
подписи полей в состоянии моделей и без неё makemigrations будет
предлагать её снова и снова.

Зачем: до этого админка подписывала владельцу колонки «name ru»,
«is active», «total amount» — по-английски и по именам полей базы.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('catalog', '0025_branchitem_is_signature'),
        ('core', '0044_russian_field_labels'),
    ]

    operations = [
        migrations.AlterField(
            model_name='item',
            name='base_price',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=10, verbose_name='Базовая цена'),
        ),
        migrations.AlterField(
            model_name='item',
            name='description_en',
            field=models.TextField(blank=True, default='', verbose_name='Описание (English)'),
        ),
        migrations.AlterField(
            model_name='item',
            name='description_ky',
            field=models.TextField(blank=True, default='', verbose_name='Описание (кыргызча)'),
        ),
        migrations.AlterField(
            model_name='item',
            name='description_ru',
            field=models.TextField(blank=True, default='', verbose_name='Описание'),
        ),
        migrations.AlterField(
            model_name='item',
            name='name_en',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название (English)'),
        ),
        migrations.AlterField(
            model_name='item',
            name='name_ky',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название (кыргызча)'),
        ),
        migrations.AlterField(
            model_name='item',
            name='name_ru',
            field=models.CharField(max_length=200, verbose_name='Название'),
        ),
        migrations.AlterField(
            model_name='item',
            name='photo',
            field=models.ImageField(blank=True, null=True, upload_to='items/photos/', verbose_name='Фото'),
        ),
        migrations.AlterField(
            model_name='item',
            name='restaurant',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='items', to='core.restaurant', verbose_name='Заведение'),
        ),
    ]
