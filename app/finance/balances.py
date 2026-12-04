"""Saldos de las actas de adicional de una venta.

El contrato y sus actas se muestran por separado (Contrato / Adicionales /
Total). Solo cuentan las actas firmadas: un borrador aún no obliga al cliente
y una anulada ya no tiene cuotas.
"""

from decimal import Decimal

from django.db.models import Sum

from sales.models import SaleAddendum

from .models import PaymentApplication, PaymentReceipt

ZERO = Decimal("0")


def addenda_balance(sale, *, with_schedule=False):
    """Valor, pagado y pendiente de cada acta firmada de la venta, y su suma.

    ``paid`` es lo recibido con destino al acta (incluye mora); ``pending`` es
    el capital que falta por pagar de sus cuotas.
    """
    addenda = list(
        SaleAddendum.objects.filter(sale=sale, status=SaleAddendum.Status.SIGNED).order_by("number")
    )
    paid_by_addendum = dict(
        PaymentReceipt.objects.filter(sale=sale, addendum__in=addenda)
        .values_list("addendum")
        .annotate(t=Sum("amount"))
        .values_list("addendum", "t")
    )
    capital_by_addendum = dict(
        PaymentApplication.objects.filter(
            schedule_item__addendum__in=addenda,
            concept=PaymentApplication.Concept.CAPITAL,
        )
        .values_list("schedule_item__addendum")
        .annotate(t=Sum("amount"))
        .values_list("schedule_item__addendum", "t")
    )

    rows = []
    for addendum in addenda:
        value = addendum.total_value or ZERO
        capital_paid = capital_by_addendum.get(addendum.pk) or ZERO
        row = {
            "addendum": addendum,
            "value": value,
            "paid": paid_by_addendum.get(addendum.pk) or ZERO,
            "capital_paid": capital_paid,
            "pending": max(value - capital_paid, ZERO),
        }
        if with_schedule:
            row["schedule_items"] = list(addendum.schedule_items.order_by("n", "fecha"))
        rows.append(row)

    return {
        "rows": rows,
        "value": sum((r["value"] for r in rows), ZERO),
        "paid": sum((r["paid"] for r in rows), ZERO),
        "capital_paid": sum((r["capital_paid"] for r in rows), ZERO),
        "pending": sum((r["pending"] for r in rows), ZERO),
    }


def balance_totals(contract, addenda):
    """Suma por clave de los bloques Contrato y Adicionales."""
    return {key: (contract.get(key) or ZERO) + (addenda.get(key) or ZERO) for key in contract}


def contract_capital_paid(sale):
    """Capital abonado a las cuotas del contrato (sin las de actas)."""
    return (
        PaymentApplication.objects.filter(
            receipt__sale=sale,
            schedule_item__addendum__isnull=True,
            concept=PaymentApplication.Concept.CAPITAL,
        ).aggregate(t=Sum("amount"))["t"]
        or ZERO
    )


def sale_balance(sale, contract_value, *, with_schedule=False):
    """Bloques Contrato / Adicionales / Total de una venta.

    ``contract_value`` es el valor del contrato que usa cada pantalla (precio
    final o total del plan). ``paid`` es lo recibido (incluye mora) y
    ``pending`` el capital que falta.
    """
    contract_value = contract_value or ZERO
    contract_paid = (
        PaymentReceipt.objects.filter(sale=sale).for_contract().aggregate(t=Sum("amount"))["t"]
        or ZERO
    )
    capital_paid = contract_capital_paid(sale)
    contract = {
        "value": contract_value,
        "paid": contract_paid,
        "capital_paid": capital_paid,
        "pending": contract_value - capital_paid,
    }
    addenda = addenda_balance(sale, with_schedule=with_schedule)
    return {
        "contract": contract,
        "addenda": addenda,
        "total": balance_totals(contract, addenda),
        "has_addenda": bool(addenda["rows"]),
    }
