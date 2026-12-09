# Acabados por tipo de casa (2/3): pasa la configuración actual al modelo nuevo.
from django.db import migrations


def backfill(apps, schema_editor):
    """Deja cada tipo de casa vendiendo exactamente lo mismo que antes.

    - Cada casa ofrece todas las opciones de su proyecto, al precio del catálogo.
    - Las categorías que la casa marcaba como obligatorias siguen obligatorias;
      las demás quedan opcionales.
    - Las categorías donde alguna venta ya tiene varias opciones permiten
      elegir varias, para no romper esos contratos al editarlos.
    - Una opción de $0 pasa a ser la "incluida" de su categoría (la primera
      por nombre), para que venga marcada en la venta.
    """
    HouseType = apps.get_model("inventory", "HouseType")
    FinishCategory = apps.get_model("inventory", "FinishCategory")
    FinishOption = apps.get_model("inventory", "FinishOption")
    HouseTypeCategory = apps.get_model("inventory", "HouseTypeCategory")
    HouseTypeFinish = apps.get_model("inventory", "HouseTypeFinish")
    SaleFinish = apps.get_model("sales", "SaleFinish")

    for house_type in HouseType.objects.all():
        required = set(house_type.required_finish_categories.values_list("id", flat=True))
        categories = FinishCategory.objects.filter(project_id=house_type.project_id)
        HouseTypeCategory.objects.bulk_create(
            [
                HouseTypeCategory(
                    house_type=house_type,
                    category=category,
                    mode="REQUIRED" if category.id in required else "OPTIONAL",
                )
                for category in categories
            ],
            ignore_conflicts=True,
        )
        HouseTypeFinish.objects.bulk_create(
            [
                HouseTypeFinish(house_type=house_type, option=option, price=None)
                for option in FinishOption.objects.filter(category__project_id=house_type.project_id)
            ],
            ignore_conflicts=True,
        )

    seen = {}
    multi = set()
    for sale_id, category_id in SaleFinish.objects.exclude(finish__category=None).values_list(
        "sale_id", "finish__category_id"
    ):
        key = (sale_id, category_id)
        if key in seen:
            multi.add(category_id)
        seen[key] = True
    FinishCategory.objects.filter(id__in=multi).update(allow_multiple=True)

    for category in FinishCategory.objects.all():
        free = (
            FinishOption.objects.filter(category=category, price=0, is_active=True)
            .order_by("name")
            .first()
        )
        if free:
            FinishOption.objects.filter(pk=free.pk).update(is_included=True)


class Migration(migrations.Migration):

    dependencies = [
        ("inventory", "0016_finishes_per_house_type"),
        ("sales", "0022_sale_addendum"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
