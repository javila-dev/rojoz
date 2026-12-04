"""Lógica de las actas de adicional (cálculo de cuotas, numeración)."""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal

from dateutil.relativedelta import relativedelta
from django.db import transaction
from django.db.models import Max
from django.utils import timezone

from .models import PaymentPlan, PaymentSchedule, Sale, SaleAddendum, SaleLog

PERIODICITY_MONTHS = {
    PaymentPlan.Periodicity.MONTHLY: 1,
    PaymentPlan.Periodicity.BIMONTHLY: 2,
    PaymentPlan.Periodicity.QUARTERLY: 3,
    PaymentPlan.Periodicity.SEMIANNUAL: 6,
}

ADDENDUM_CONCEPT = "AD"


@dataclass(frozen=True)
class AddendumInstallment:
    numero_cuota: int
    fecha: date
    valor: Decimal
    saldo: Decimal


def build_installments(total, payment_mode, installments_count, first_due_date, periodicity):
    """Reparte el valor del acta en cuotas iguales, sin interés.

    Las cuotas van en pesos enteros; el residuo del redondeo se suma a la
    última para que el total cuadre exacto. De contado es una sola cuota.
    """
    total = Decimal(total or 0).quantize(Decimal("0.01"))
    if total <= 0 or first_due_date is None:
        return []

    if payment_mode == SaleAddendum.PaymentMode.CASH:
        count = 1
    else:
        count = max(int(installments_count or 1), 1)

    step = PERIODICITY_MONTHS.get(periodicity, 1)
    base = (total / count).quantize(Decimal("1"), rounding=ROUND_DOWN)
    installments = []
    remaining = total
    for i in range(count):
        valor = base if i < count - 1 else remaining
        remaining -= valor
        installments.append(
            AddendumInstallment(
                numero_cuota=i + 1,
                fecha=first_due_date + relativedelta(months=step * i),
                valor=valor,
                saldo=remaining,
            )
        )
    return installments


def addendum_installments(addendum):
    """Cuotas que generaría (o generó) el acta con sus datos actuales."""
    return build_installments(
        addendum.total_value,
        addendum.payment_mode,
        addendum.installments_count,
        addendum.first_due_date,
        addendum.periodicity,
    )


class AddendumError(Exception):
    """Operación no permitida sobre un acta de adicional."""


def addendum_payments_exist(addendum):
    """True si el acta ya recibió pagos (recibos con su destino o abonos a sus cuotas)."""
    from finance.models import PaymentApplication

    if addendum.receipts.exists():
        return True
    return PaymentApplication.objects.filter(schedule_item__addendum=addendum).exists()


def sign_addendum(addendum, *, signed_document, user):
    """Registra el acta firmada y crea sus cuotas AD en el cronograma de la venta.

    Desde aquí nace la obligación: las cuotas cuentan para cartera y mora.
    """
    with transaction.atomic():
        addendum = SaleAddendum.objects.select_for_update().select_related("sale").get(pk=addendum.pk)
        sale = addendum.sale
        if addendum.status != SaleAddendum.Status.DRAFT:
            raise AddendumError("Solo se puede registrar la firma de un acta en borrador.")
        if sale.status != Sale.State.APPROVED:
            raise AddendumError("El contrato no está aprobado.")
        plan = getattr(sale, "payment_plan", None)
        if plan is None:
            raise AddendumError("El contrato no tiene plan de pago.")
        installments = addendum_installments(addendum)
        if not installments:
            raise AddendumError("El acta no tiene valor o fecha de pago.")

        last_n = plan.schedule_items.aggregate(m=Max("n"))["m"] or 0
        PaymentSchedule.objects.bulk_create(
            [
                PaymentSchedule(
                    payment_plan=plan,
                    addendum=addendum,
                    n=last_n + cuota.numero_cuota,
                    numero_cuota=cuota.numero_cuota,
                    fecha=cuota.fecha,
                    concepto=ADDENDUM_CONCEPT,
                    valor_total=cuota.valor,
                    capital=cuota.valor,
                    interes=Decimal("0"),
                    saldo=cuota.saldo,
                )
                for cuota in installments
            ]
        )

        addendum.signed_document = signed_document
        addendum.signed_at = timezone.now()
        addendum.status = SaleAddendum.Status.SIGNED
        addendum.save(update_fields=["signed_document", "signed_at", "status", "updated_at"])
        SaleLog.objects.create(
            sale=sale,
            action=SaleLog.Action.NOTE,
            message=(
                f"Acta de adicional No. {addendum.number} firmada: "
                f"{len(installments)} cuota(s) por ${addendum.total_value:,.0f}."
            ),
            metadata={"addendum_id": addendum.pk},
            created_by=user,
        )
    return addendum


def annul_addendum(addendum, *, reason, user):
    """Anula el acta y retira sus cuotas del cronograma, si no tiene pagos."""
    with transaction.atomic():
        addendum = SaleAddendum.objects.select_for_update().select_related("sale").get(pk=addendum.pk)
        if addendum.status == SaleAddendum.Status.ANNULLED:
            raise AddendumError("El acta ya está anulada.")
        if addendum_payments_exist(addendum):
            raise AddendumError(
                "El acta ya tiene pagos registrados; no se puede anular sin reversar primero esos recibos."
            )
        removed = addendum.schedule_items.count()
        addendum.schedule_items.all().delete()
        addendum.status = SaleAddendum.Status.ANNULLED
        addendum.annulled_at = timezone.now()
        addendum.annulment_reason = reason
        addendum.save(update_fields=["status", "annulled_at", "annulment_reason", "updated_at"])
        SaleLog.objects.create(
            sale=addendum.sale,
            action=SaleLog.Action.NOTE,
            message=f"Acta de adicional No. {addendum.number} anulada: {reason}"[:255],
            metadata={"addendum_id": addendum.pk, "removed_installments": removed},
            created_by=user,
        )
    return addendum
