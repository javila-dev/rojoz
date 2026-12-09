# Acabados por tipo de casa (1/3): tablas y campos nuevos.

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('inventory', '0015_project_include_contract_house_plan'),
    ]

    operations = [
        migrations.AddField(
            model_name='finishcategory',
            name='allow_multiple',
            field=models.BooleanField(default=False, help_text='Si está apagado, en la venta solo se puede elegir una opción de esta categoría.', verbose_name='Permite elegir varias opciones'),
        ),
        migrations.AddField(
            model_name='finishoption',
            name='is_included',
            field=models.BooleanField(default=False, help_text='Es la opción estándar: en la venta viene marcada por defecto.', verbose_name='Incluida'),
        ),
        migrations.AlterField(
            model_name='finishoption',
            name='max_value_per_unit',
            field=models.DecimalField(blank=True, decimal_places=2, help_text='Solo informativo: se imprime en el contrato junto a la unidad (ej. $80.000 / m²).', max_digits=12, null=True, verbose_name='Valor tope para el contrato'),
        ),
        migrations.AlterField(
            model_name='finishoption',
            name='price',
            field=models.DecimalField(decimal_places=2, help_text='Valor adicional al precio base. Cada tipo de casa puede usar otro precio.', max_digits=12, verbose_name='Precio por defecto'),
        ),
        migrations.CreateModel(
            name='HouseTypeCategory',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('mode', models.CharField(choices=[('REQUIRED', 'Obligatoria'), ('OPTIONAL', 'Opcional'), ('NOT_OFFERED', 'No se ofrece')], default='OPTIONAL', max_length=12)),
                ('category', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='house_type_rules', to='inventory.finishcategory')),
                ('house_type', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='category_rules', to='inventory.housetype')),
            ],
            options={
                'verbose_name': 'Categoría de acabado por tipo de casa',
                'verbose_name_plural': 'Categorías de acabado por tipo de casa',
                'constraints': [models.UniqueConstraint(fields=('house_type', 'category'), name='unique_house_type_category')],
            },
        ),
        migrations.CreateModel(
            name='HouseTypeFinish',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('price', models.DecimalField(blank=True, decimal_places=2, help_text='Vacío = precio por defecto del catálogo.', max_digits=12, null=True, verbose_name='Precio en este tipo de casa')),
                ('house_type', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='finish_offers', to='inventory.housetype')),
                ('option', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='house_type_offers', to='inventory.finishoption')),
            ],
            options={
                'verbose_name': 'Acabado por tipo de casa',
                'verbose_name_plural': 'Acabados por tipo de casa',
                'constraints': [models.UniqueConstraint(fields=('house_type', 'option'), name='unique_house_type_option')],
            },
        ),
    ]
