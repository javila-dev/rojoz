"""Congela los contratos ya aprobados con los datos que tienen hoy.

No hay forma de saber cómo estaban antes, así que se toma el estado actual. La
fecha del contrato pasa a ser la de su aprobación (la del registro de
"Aprobado" en el historial, o la de creación si no lo hay). Los PDF se guardan
la primera vez que se descarguen o con `manage.py freeze_contracts`.
"""
from datetime import date
from decimal import Decimal

from django.db import migrations

PARTY_EXCLUDED = {"id", "payload"}


def _party_data(ContractParty, party):
    data = {}
    for field in ContractParty._meta.concrete_fields:
        if field.attname in PARTY_EXCLUDED:
            continue
        value = getattr(party, field.attname)
        if isinstance(value, date):
            value = value.isoformat()
        data[field.attname] = value
    return data


def backfill(apps, schema_editor):
    Sale = apps.get_model("sales", "Sale")
    SaleFinish = apps.get_model("sales", "SaleFinish")
    SaleLog = apps.get_model("sales", "SaleLog")
    ContractParty = apps.get_model("sales", "ContractParty")

    approved_ids = set(
        SaleLog.objects.filter(action="APPROVED").values_list("sale_id", flat=True)
    ) | set(Sale.objects.filter(status="APP").values_list("id", flat=True))

    sales = Sale.objects.filter(id__in=approved_ids, approved_at__isnull=True).select_related(
        "house_type", "project"
    )
    for sale in sales:
        log = (
            SaleLog.objects.filter(sale_id=sale.id, action="APPROVED")
            .order_by("created_at")
            .first()
        )
        house_type = sale.house_type
        project = sale.project
        finishes = list(SaleFinish.objects.filter(sale_id=sale.id).select_related("finish__category"))

        base_price = house_type.base_price
        if sale.final_price:
            finishes_total = sum((sf.price_snapshot or Decimal("0") for sf in finishes), Decimal("0"))
            charged = sale.final_price + (sale.discount_amount or Decimal("0")) - finishes_total
            if charged >= 0:
                base_price = charged

        sale.approved_at = log.created_at if log else sale.date_created
        sale.house_type_name = house_type.name
        sale.house_type_description = house_type.description or ""
        sale.house_type_area = house_type.area
        if sale.house_type_base_price is None:
            sale.house_type_base_price = base_price
        sale.snapshot = {
            "parties": [_party_data(ContractParty, party) for party in sale.parties.all()],
            "construction_start_months": project.construction_start_months or 24,
            "construction_duration_months": (
                house_type.construction_duration_months or project.construction_duration_months or 6
            ),
        }
        sale.save(
            update_fields=[
                "approved_at",
                "house_type_name",
                "house_type_description",
                "house_type_area",
                "house_type_base_price",
                "snapshot",
            ]
        )

        for sale_finish in finishes:
            option = sale_finish.finish
            category = option.category
            sale_finish.finish_name = option.name
            sale_finish.category_name = category.name if category else ""
            sale_finish.category_order = category.order if category else None
            sale_finish.description = option.description or ""
            sale_finish.unit = option.unit or ""
            sale_finish.max_value_per_unit = option.max_value_per_unit
        SaleFinish.objects.bulk_update(
            finishes,
            ["finish_name", "category_name", "category_order", "description", "unit", "max_value_per_unit"],
        )


class Migration(migrations.Migration):
    dependencies = [
        ("sales", "0023_contract_freeze"),
        ("inventory", "0018_remove_legacy_required_finishes"),
    ]

    operations = [
        migrations.RunPython(backfill, migrations.RunPython.noop),
    ]
