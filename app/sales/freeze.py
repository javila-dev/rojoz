"""Congelado de contratos.

Mientras un contrato está pendiente se edita y muestra los datos en vivo. Al
aprobarlo se copian en la venta los datos que imprime (tipo de casa, acabados,
terceros y plazos) y se guardan los PDF generados (contrato, pagaré y
cronograma). Desde ese momento, cambiar el catálogo, el proyecto, los terceros
o las plantillas ya no altera el contrato.
"""
import logging
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from django.core.files.base import ContentFile
from django.db import transaction
from django.http import Http404
from django.utils import timezone

from .models import ContractParty, SaleFinish

logger = logging.getLogger(__name__)

# Campos de los terceros que se copian (payload es el JSON de origen: no se imprime)
_PARTY_EXCLUDED = {"id", "payload"}


@dataclass
class ContractData:
    """Lo que necesitan las plantillas PDF, congelado o en vivo."""

    acabados: list
    clientes: list
    meses_inicio_obra: int
    meses_ejecucion: int
    fecha_inicio: date

    @property
    def meses_total(self):
        return self.meses_inicio_obra + self.meses_ejecucion


def _party_fields():
    return [f for f in ContractParty._meta.concrete_fields if f.attname not in _PARTY_EXCLUDED]


def _party_to_data(party):
    data = {}
    for field in _party_fields():
        value = getattr(party, field.attname)
        if isinstance(value, date):
            value = value.isoformat()
        data[field.attname] = value
    return data


def _party_from_data(data):
    """Tercero en memoria (sin guardar) con los datos congelados."""
    values = {}
    for field in _party_fields():
        if field.attname not in data:
            continue
        value = data[field.attname]
        if value and field.get_internal_type() == "DateField":
            value = date.fromisoformat(value)
        values[field.attname] = value
    return ContractParty(**values)


def construction_months(sale):
    project = sale.project
    start = project.construction_start_months or 24
    duration = (
        (sale.house_type.construction_duration_months if sale.house_type else 0)
        or project.construction_duration_months
        or 6
    )
    return start, duration


def _finish_sort_key(sale_finish):
    option = sale_finish.finish
    category = option.category
    return (
        (category.order if category else 0) or 0,
        (category.name if category else "") or "",
        option.name or "",
    )


def _charged_base_price(sale, finishes):
    """Precio base con el que se calculó la venta (precio final + descuento - acabados)."""
    if sale.final_price:
        finishes_total = sum((sf.price_snapshot or Decimal("0") for sf in finishes), Decimal("0"))
        base = sale.final_price + (sale.discount_amount or Decimal("0")) - finishes_total
        if base >= 0:
            return base
    return sale.house_type.base_price


def capture_snapshot(sale, *, approved_at=None):
    """Copia en la venta y sus acabados los datos que muestra el contrato."""
    house_type = sale.house_type
    finishes = list(sale.salefinish_set.select_related("finish__category"))
    start, duration = construction_months(sale)

    sale.approved_at = approved_at or sale.approved_at or timezone.now()
    sale.house_type_name = house_type.name
    sale.house_type_description = house_type.description or ""
    sale.house_type_area = house_type.area
    if sale.house_type_base_price is None:
        sale.house_type_base_price = _charged_base_price(sale, finishes)
    sale.snapshot = {
        "parties": [_party_to_data(party) for party in sale.parties.all()],
        "construction_start_months": start,
        "construction_duration_months": duration,
    }

    for sale_finish in finishes:
        option = sale_finish.finish
        category = option.category
        sale_finish.finish_name = option.name
        sale_finish.category_name = category.name if category else ""
        sale_finish.category_order = category.order if category else None
        sale_finish.description = option.description or ""
        sale_finish.unit = option.unit or ""
        sale_finish.max_value_per_unit = option.max_value_per_unit

    with transaction.atomic():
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
        SaleFinish.objects.bulk_update(
            finishes,
            ["finish_name", "category_name", "category_order", "description", "unit", "max_value_per_unit"],
        )


def contract_data(sale):
    """Datos para las plantillas PDF.

    Si el contrato está congelado, los objetos del catálogo se cargan y se les
    ponen en memoria (nunca se guardan) los valores copiados al aprobar, para
    que las plantillas existentes (venta.house_type.name, sf.finish.name...)
    impriman lo que quedó en su momento.
    """
    finishes = list(sale.salefinish_set.select_related("finish__category"))

    if not sale.is_frozen:
        finishes.sort(key=_finish_sort_key)
        start, duration = construction_months(sale)
        return ContractData(
            acabados=finishes,
            clientes=list(sale.parties.all()),
            meses_inicio_obra=start,
            meses_ejecucion=duration,
            fecha_inicio=timezone.localdate(),
        )

    house_type = sale.house_type
    house_type.name = sale.house_type_name or house_type.name
    house_type.description = sale.house_type_description
    house_type.area = sale.house_type_area
    if sale.house_type_base_price is not None:
        house_type.base_price = sale.house_type_base_price

    for sale_finish in finishes:
        option = sale_finish.finish
        option.name = sale_finish.label
        option.description = sale_finish.description
        option.unit = sale_finish.unit
        option.max_value_per_unit = sale_finish.max_value_per_unit
        if option.category is not None:
            option.category.name = sale_finish.category_label
            if sale_finish.category_order is not None:
                option.category.order = sale_finish.category_order
    finishes.sort(key=_finish_sort_key)

    snapshot = sale.snapshot or {}
    if "parties" in snapshot:
        parties = [_party_from_data(data) for data in snapshot["parties"]]
    else:
        parties = list(sale.parties.all())
    live_start, live_duration = construction_months(sale)
    return ContractData(
        acabados=finishes,
        clientes=parties,
        meses_inicio_obra=snapshot.get("construction_start_months") or live_start,
        meses_ejecucion=snapshot.get("construction_duration_months") or live_duration,
        fecha_inicio=timezone.localtime(sale.approved_at).date(),
    )


# --- Documentos -------------------------------------------------------------

def _document_specs():
    from .views import render_contract_pdf, render_pagare_pdf, render_schedule_pdf

    return (
        ("contract_pdf", "contrato", render_contract_pdf),
        ("pagare_pdf", "pagare", render_pagare_pdf),
        ("schedule_pdf", "cronograma", render_schedule_pdf),
    )


def _store(instance, field_name, file_name, content):
    getattr(instance, field_name).save(file_name, ContentFile(content), save=False)
    instance.save(update_fields=[field_name])


def freeze_documents(sale, request=None):
    """Genera y guarda los PDF del contrato. Devuelve los que no se pudieron guardar."""
    failed = []
    for field_name, label, render in _document_specs():
        if getattr(sale, field_name):
            continue
        try:
            content = render(sale, request)
        except Http404:
            # Sin plantilla o sin plan de pago: ese documento no existe para este contrato.
            continue
        try:
            _store(sale, field_name, f"{sale.id}-{label}.pdf", content)
        except Exception:
            logger.exception("No se pudo guardar el %s congelado de la venta %s", label, sale.id)
            failed.append(label)
    return failed


def frozen_pdf(sale, field_name, render, request=None):
    """Bytes de un PDF del contrato.

    Congelado: el guardado al aprobar (si falta, se genera con los datos
    congelados y se guarda). Pendiente: se genera al momento.
    """
    if not sale.is_frozen:
        return render(sale, request)

    stored = getattr(sale, field_name)
    if stored:
        try:
            with stored.open("rb") as handle:
                return handle.read()
        except Exception:
            logger.exception("No se pudo leer %s de la venta %s", field_name, sale.id)

    content = render(sale, request)
    label = dict((f, l) for f, l, _ in _document_specs()).get(field_name, field_name)
    try:
        _store(sale, field_name, f"{sale.id}-{label}.pdf", content)
    except Exception:
        logger.exception("No se pudo guardar %s de la venta %s", field_name, sale.id)
    return content


def freeze_sale(sale, request=None):
    """Congela datos y documentos. Los datos siempre; los PDF si se pueden generar."""
    capture_snapshot(sale)
    return freeze_documents(sale, request)


def addendum_pdf_bytes(addendum, render, request=None):
    """PDF de un acta: firmada, el guardado al firmar; en borrador, generado al momento."""
    from .models import SaleAddendum

    if addendum.status != SaleAddendum.Status.SIGNED:
        return render(addendum, request)
    if addendum.generated_pdf:
        try:
            with addendum.generated_pdf.open("rb") as handle:
                return handle.read()
        except Exception:
            logger.exception("No se pudo leer el acta congelada %s", addendum.pk)
    content = render(addendum, request)
    try:
        _store(addendum, "generated_pdf", f"{addendum.sale_id}-acta-{addendum.number}.pdf", content)
    except Exception:
        logger.exception("No se pudo guardar el acta congelada %s", addendum.pk)
    return content
