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
        ('core', '0043_restaurant_suspended'),
    ]

    operations = [
        migrations.AlterField(
            model_name='branch',
            name='address',
            field=models.CharField(blank=True, max_length=300, verbose_name='Адрес'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='close_time',
            field=models.TimeField(blank=True, null=True, verbose_name='Закрытие'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='cover_photo',
            field=models.ImageField(blank=True, null=True, upload_to='branches/covers/', verbose_name='Обложка точки'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='delivery_enabled',
            field=models.BooleanField(default=False, verbose_name='Доставка включена'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='delivery_fee',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=10, verbose_name='Стоимость доставки'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Точка работает'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='is_open_24h',
            field=models.BooleanField(default=False, verbose_name='Круглосуточно'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='min_order_amount',
            field=models.DecimalField(decimal_places=2, default=0, max_digits=10, verbose_name='Минимальный заказ'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='name_en',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название точки (English)'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='name_ky',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название точки (кыргызча)'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='name_ru',
            field=models.CharField(max_length=200, verbose_name='Название точки'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='open_time',
            field=models.TimeField(blank=True, null=True, verbose_name='Открытие'),
        ),
        migrations.AlterField(
            model_name='branch',
            name='restaurant',
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='branches', to='core.restaurant', verbose_name='Заведение'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='about_en',
            field=models.TextField(blank=True, default='', verbose_name='О заведении (English)'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='about_ky',
            field=models.TextField(blank=True, default='', verbose_name='О заведении (кыргызча)'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='about_ru',
            field=models.TextField(blank=True, default='', verbose_name='О заведении'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='is_active',
            field=models.BooleanField(default=True, verbose_name='Показывать на сайте'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='logo',
            field=models.ImageField(blank=True, null=True, upload_to='restaurants/logos/', verbose_name='Логотип'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='name_en',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название (English)'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='name_ky',
            field=models.CharField(blank=True, default='', max_length=200, verbose_name='Название (кыргызча)'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='name_ru',
            field=models.CharField(max_length=200, verbose_name='Название'),
        ),
        migrations.AlterField(
            model_name='restaurant',
            name='slug',
            field=models.SlugField(max_length=220, unique=True, verbose_name='Адрес в ссылке'),
        ),
    ]
