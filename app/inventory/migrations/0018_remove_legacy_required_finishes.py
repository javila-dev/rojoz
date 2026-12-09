# Acabados por tipo de casa (3/3): quita los campos de "obligatoria" anteriores.
# - FinishCategory.is_required nunca se validaba en la venta.
# - HouseType.required_finish_categories ahora vive en HouseTypeCategory.
from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0017_backfill_finishes_per_house_type"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="finishcategory",
            name="is_required",
        ),
        migrations.RemoveField(
            model_name="housetype",
            name="required_finish_categories",
        ),
    ]
