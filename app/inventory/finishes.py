"""Acabados según el tipo de casa.

El catálogo (categorías y opciones) es del proyecto. Cada tipo de casa dice qué
opciones ofrece, a qué precio y si cada categoría es obligatoria, opcional o no
se ofrece. Todo lo que calcula precios de acabados en una venta pasa por aquí.
"""
from decimal import Decimal

from django.db import transaction

from .models import FinishCategory, FinishOption, HouseTypeCategory, HouseTypeFinish

Mode = HouseTypeCategory.Mode


def sale_config(house_type):
    """Configuración de una casa para el paso de acabados de la venta (JSON)."""
    return {
        "modes": {str(cid): mode for cid, mode in house_type.category_modes().items()},
        "prices": {str(oid): str(price) for oid, price in house_type.finish_prices().items()},
    }


def priced_options(house_type, option_ids, *, offered_only=False):
    """Opciones seleccionadas con su precio para esta casa en ``effective_price``.

    Con ``offered_only`` se descartan las que la casa no ofrece hoy. Sin él se
    conservan con el precio del catálogo (por ejemplo, si la configuración cambió
    a mitad de una venta).
    """
    prices = house_type.finish_prices()
    options = list(
        FinishOption.objects.filter(
            id__in=list(option_ids or []),
            category__project_id=house_type.project_id,
            is_active=True,
        )
        .select_related("category")
        .order_by("category__order", "category__name", "name")
    )
    result = []
    for option in options:
        if option.id in prices:
            option.effective_price = prices[option.id]
        elif offered_only:
            continue
        else:
            option.effective_price = option.price or Decimal("0")
        result.append(option)
    return result


def finishes_total(options):
    return sum((option.effective_price or Decimal("0") for option in options), Decimal("0"))


def selection_error(house_type, options):
    """Mensaje de error si la selección no cumple las reglas de la casa, o None."""
    prices = house_type.finish_prices()
    modes = house_type.category_modes()

    by_category = {}
    for option in options:
        by_category.setdefault(option.category_id, []).append(option)

    too_many = [
        group[0].category.name
        for group in by_category.values()
        if len(group) > 1 and not group[0].category.allow_multiple
    ]
    if too_many:
        return "Solo puedes elegir una opción en: " + ", ".join(too_many)

    offered_categories = set(
        FinishOption.objects.filter(id__in=prices.keys()).values_list("category_id", flat=True)
    )
    required = FinishCategory.objects.filter(
        project_id=house_type.project_id,
        is_active=True,
        id__in=[cid for cid, mode in modes.items() if mode == Mode.REQUIRED],
    ).order_by("order", "name")
    missing = [
        category.name
        for category in required
        if category.id in offered_categories and category.id not in by_category
    ]
    if missing:
        return "Debes seleccionar un acabado en las categorías obligatorias: " + ", ".join(missing)
    return None


@transaction.atomic
def copy_finishes(source, target):
    """Reemplaza la configuración de acabados de ``target`` por la de ``source``."""
    target.category_rules.all().delete()
    target.finish_offers.all().delete()
    HouseTypeCategory.objects.bulk_create(
        HouseTypeCategory(house_type=target, category_id=rule.category_id, mode=rule.mode)
        for rule in source.category_rules.all()
    )
    HouseTypeFinish.objects.bulk_create(
        HouseTypeFinish(house_type=target, option_id=offer.option_id, price=offer.price)
        for offer in source.finish_offers.all()
    )


def offer_full_catalog(house_type):
    """Ofrece en la casa todas las opciones del catálogo que aún no ofrece."""
    current = set(house_type.finish_offers.values_list("option_id", flat=True))
    missing = FinishOption.objects.filter(category__project_id=house_type.project_id).exclude(id__in=current)
    HouseTypeFinish.objects.bulk_create(
        HouseTypeFinish(house_type=house_type, option=option) for option in missing
    )
