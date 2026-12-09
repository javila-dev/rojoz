from django.core.management.base import BaseCommand
from django.http import Http404

from sales.freeze import addendum_pdf_bytes, capture_snapshot, freeze_documents
from sales.models import Sale, SaleAddendum


class Command(BaseCommand):
    help = (
        "Guarda los PDF congelados (contrato, pagaré, cronograma y actas firmadas) "
        "de los contratos aprobados que aún no los tienen."
    )

    def handle(self, *args, **options):
        from sales.addendum_views import render_addendum_pdf

        sales = Sale.objects.filter(status=Sale.State.APPROVED).select_related(
            "project", "house_type", "payment_plan"
        )
        frozen = failed = 0
        for sale in sales:
            if not sale.is_frozen:
                capture_snapshot(sale)
            errors = freeze_documents(sale)
            if errors:
                failed += 1
                self.stderr.write(f"{sale.prefixed_contract_number or sale.id}: no se guardó {', '.join(errors)}")
            else:
                frozen += 1

        addenda = SaleAddendum.objects.filter(status=SaleAddendum.Status.SIGNED, generated_pdf="").select_related(
            "sale__project", "sale__house_type"
        )
        addenda_count = 0
        for addendum in addenda:
            try:
                addendum_pdf_bytes(addendum, render_addendum_pdf)
                addenda_count += 1
            except Http404:
                continue

        self.stdout.write(
            self.style.SUCCESS(
                f"Contratos revisados: {frozen} | con errores: {failed} | actas guardadas: {addenda_count}"
            )
        )
