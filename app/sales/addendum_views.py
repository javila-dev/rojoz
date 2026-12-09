"""Vistas de actas de adicional (obra o acabados contratados después de firmar)."""

from datetime import date
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.db.models import Max
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template import engines
from weasyprint import HTML

from inventory.models import FinishOption

from .addenda import (
    AddendumError,
    addendum_installments,
    addendum_payments_exist,
    annul_addendum,
    build_installments,
    sign_addendum,
)
from .forms import (
    SaleAddendumAnnulForm,
    SaleAddendumForm,
    SaleAddendumItemFormSet,
    SaleAddendumSignForm,
)
from .models import Sale, SaleAddendum, SaleLog

ITEMS_PREFIX = "items"
ADDENDUM_TEMPLATE_NAME = "acta_adicional.html"


def _get_sale(pk):
    return get_object_or_404(Sale.objects.select_related("project", "house_type"), pk=pk)


def _get_addendum(sale, addendum_id):
    return get_object_or_404(
        SaleAddendum.objects.select_related("sale", "created_by").prefetch_related("items__finish"),
        pk=addendum_id,
        sale=sale,
    )


def addenda_blocked_reason(sale):
    """Motivo por el que la venta no admite actas nuevas ("" si las admite)."""
    if sale.status != Sale.State.APPROVED:
        return "Solo se pueden crear actas de adicional en contratos aprobados."
    if not hasattr(sale, "payment_plan"):
        return "El contrato no tiene plan de pago."
    return ""


def _bind_forms(request, sale, addendum):
    data = request.POST if request.method == "POST" else None
    form = SaleAddendumForm(data, instance=addendum)
    formset = SaleAddendumItemFormSet(
        data, instance=addendum, prefix=ITEMS_PREFIX, project=sale.project
    )
    return form, formset


def _items_total(formset):
    """Suma de las líneas válidas y no eliminadas (sirve también con errores)."""
    total = Decimal("0")
    for f in formset.forms:
        data = getattr(f, "cleaned_data", None) or {}
        if data.get("DELETE"):
            continue
        quantity, price = data.get("quantity"), data.get("unit_price")
        if quantity is not None and price is not None:
            total += quantity * price
    return total.quantize(Decimal("0.01"))


def _finish_catalog(project, house_type=None):
    """Acabados activos del proyecto para autocompletar las líneas del acta.

    El precio sugerido es el de la casa del contrato cuando esa casa ofrece el
    acabado; si no, el del catálogo.
    """
    options = FinishOption.objects.filter(category__project=project, is_active=True, category__is_active=True)
    prices = house_type.finish_prices() if house_type else {}
    return {
        str(option.pk): {
            "name": option.name,
            "price": str((prices.get(option.pk, option.price) or Decimal("0")).quantize(Decimal("1"))),
            "unit": option.unit or "",
        }
        for option in options
    }


def _next_addendum_number(sale):
    last = SaleAddendum.objects.filter(sale=sale).aggregate(m=Max("number"))["m"] or 0
    return last + 1


def _render_form(request, sale, addendum, form, formset):
    is_new = addendum.pk is None
    has_errors = form.is_bound and (
        bool(form.errors) or bool(formset.non_form_errors()) or any(f.errors for f in formset.forms)
    )
    return render(
        request,
        "sales/addendum_form.html",
        {
            "contract": sale,
            "addendum": addendum,
            "form": form,
            "formset": formset,
            "finish_catalog": _finish_catalog(sale.project, sale.house_type),
            "is_new": is_new,
            "number": _next_addendum_number(sale) if is_new else addendum.number,
            "parties": sale.parties.all(),
            "has_errors": has_errors,
        },
    )


def _save_addendum(request, sale, addendum):
    form, formset = _bind_forms(request, sale, addendum)
    if request.method != "POST":
        return _render_form(request, sale, addendum, form, formset)

    form_ok = form.is_valid()
    formset_ok = formset.is_valid()
    if form_ok and formset_ok:
        total = _items_total(formset)
        installments = build_installments(
            total,
            form.cleaned_data["payment_mode"],
            form.cleaned_data["installments_count"],
            form.cleaned_data["first_due_date"],
            form.cleaned_data["periodicity"],
        )
        if any(cuota.valor <= 0 for cuota in installments):
            form.add_error("installments_count", "Hay más cuotas que pesos en el valor del acta.")
            form_ok = False

    if not (form_ok and formset_ok):
        return _render_form(request, sale, addendum, form, formset)

    is_new = addendum.pk is None
    with transaction.atomic():
        addendum = form.save(commit=False)
        addendum.total_value = total
        if is_new:
            addendum.created_by = request.user
        addendum.save()
        formset.instance = addendum
        formset.save()
        for position, item_form in enumerate(formset.live_forms(), start=1):
            item = item_form.instance
            if item.pk and item.position != position:
                item.position = position
                item.save(update_fields=["position"])
        SaleLog.objects.create(
            sale=sale,
            action=SaleLog.Action.NOTE,
            message=(
                f"Acta de adicional No. {addendum.number} "
                f"{'creada' if is_new else 'actualizada'} por ${addendum.total_value:,.0f}."
            ),
            metadata={"addendum_id": addendum.pk},
            created_by=request.user,
        )

    messages.success(
        request,
        f"Acta de adicional No. {addendum.number} guardada como borrador. "
        "Siguiente paso: descárgala en PDF para que el cliente la firme.",
    )
    return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)


def addendum_create(request, pk):
    sale = _get_sale(pk)
    blocked = addenda_blocked_reason(sale)
    if blocked:
        messages.error(request, blocked)
        return redirect("sales:contract_detail", pk=sale.pk)

    addendum = SaleAddendum(sale=sale, date=date.today())
    return _save_addendum(request, sale, addendum)


def addendum_edit(request, pk, addendum_id):
    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    if addendum.status != SaleAddendum.Status.DRAFT:
        messages.error(request, "Solo se pueden editar actas en borrador.")
        return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)
    return _save_addendum(request, sale, addendum)


def addendum_preview(request, pk):
    """Recalcula total y cuotas con lo que hay en el formulario (HTMX)."""
    if request.method != "POST":
        raise Http404()
    sale = _get_sale(pk)
    form, formset = _bind_forms(request, sale, SaleAddendum(sale=sale))
    form.is_valid()
    formset.is_valid()
    total = _items_total(formset)
    data = form.cleaned_data
    installments = build_installments(
        total,
        data.get("payment_mode"),
        data.get("installments_count"),
        data.get("first_due_date"),
        data.get("periodicity"),
    )
    lines = sum(
        1
        for f in formset.forms
        if not (getattr(f, "cleaned_data", None) or {}).get("DELETE")
        and (getattr(f, "cleaned_data", None) or {}).get("unit_price")
    )
    return render(
        request,
        "sales/partials/addendum_preview.html",
        {
            "total": total,
            "installments": installments,
            "lines": lines,
            "is_cash": data.get("payment_mode") == SaleAddendum.PaymentMode.CASH,
            "has_date": bool(data.get("first_due_date")),
        },
    )


def _render_detail(request, sale, addendum, sign_form=None, annul_form=None, open_modal=""):
    schedule_items = list(addendum.schedule_items.order_by("n", "fecha"))
    is_draft = addendum.status == SaleAddendum.Status.DRAFT
    is_annulled = addendum.status == SaleAddendum.Status.ANNULLED
    has_payments = not is_annulled and addendum_payments_exist(addendum)
    return render(
        request,
        "sales/addendum_detail.html",
        {
            "contract": sale,
            "addendum": addendum,
            "items": addendum.items.all(),
            # Firmada: las cuotas reales del cronograma. Borrador: las que generaría.
            "schedule_items": schedule_items,
            "installments": [] if schedule_items or is_annulled else addendum_installments(addendum),
            "can_edit": is_draft,
            "can_sign": is_draft and sale.status == Sale.State.APPROVED,
            "can_annul": not is_annulled and not has_payments,
            "has_payments": has_payments,
            "sign_form": sign_form or SaleAddendumSignForm(),
            "annul_form": annul_form or SaleAddendumAnnulForm(),
            "open_modal": open_modal,
        },
        status=400 if open_modal else 200,
    )


def addendum_detail(request, pk, addendum_id):
    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    return _render_detail(request, sale, addendum)


def addendum_sign(request, pk, addendum_id):
    """Registra el acta firmada por el cliente y crea sus cuotas."""
    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    if request.method != "POST":
        return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)

    form = SaleAddendumSignForm(request.POST, request.FILES)
    if not form.is_valid():
        return _render_detail(request, sale, addendum, sign_form=form, open_modal="sign")
    try:
        addendum = sign_addendum(
            addendum, signed_document=form.cleaned_data["signed_document"], user=request.user
        )
    except AddendumError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(
            request,
            f"Acta No. {addendum.number} firmada. Sus cuotas ya están en el cronograma del contrato.",
        )
        _freeze_signed_addendum(request, sale, addendum)
    return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)


def _freeze_signed_addendum(request, sale, addendum):
    """Guarda el acta tal como quedó al firmarla (si hay plantilla)."""
    from .freeze import addendum_pdf_bytes

    addendum.sale = sale
    try:
        addendum_pdf_bytes(addendum, render_addendum_pdf, request)
    except Http404:
        pass  # Sin plantilla: no hay acta generada que guardar.


def addendum_annul(request, pk, addendum_id):
    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    if request.method != "POST":
        return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)

    form = SaleAddendumAnnulForm(request.POST)
    if not form.is_valid():
        return _render_detail(request, sale, addendum, annul_form=form, open_modal="annul")
    try:
        annul_addendum(addendum, reason=form.cleaned_data["reason"], user=request.user)
    except AddendumError as exc:
        messages.error(request, str(exc))
    else:
        messages.success(request, f"Acta No. {addendum.number} anulada.")
    return redirect("sales:addendum_detail", pk=sale.pk, addendum_id=addendum.pk)


def addendum_signed_document(request, pk, addendum_id):
    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    if not addendum.signed_document:
        raise Http404("El acta no tiene documento firmado.")
    return FileResponse(
        addendum.signed_document.open("rb"),
        as_attachment=False,
        filename=f"acta-adicional-firmada-{addendum.code}.pdf",
        content_type="application/pdf",
    )


def _addendum_template(project_name):
    """Plantilla del proyecto si existe; si no, la genérica de pdf_templates."""
    base_dir = Path(
        getattr(settings, "DOCUMENTS_TEMPLATES_BASE_DIR", Path(settings.BASE_DIR) / "pdf_templates")
    )
    project_template = base_dir / project_name / ADDENDUM_TEMPLATE_NAME
    if project_template.exists():
        return base_dir, engines["django"].from_string(project_template.read_text(encoding="utf-8"))
    generic = base_dir / ADDENDUM_TEMPLATE_NAME
    if generic.exists():
        return base_dir, engines["django"].from_string(generic.read_text(encoding="utf-8"))
    raise Http404("Plantilla de acta de adicional no encontrada")


def render_addendum_pdf(addendum, request=None):
    from .freeze import contract_data
    from .views import _normalize_asset_urls

    sale = addendum.sale
    schedule_items = list(addendum.schedule_items.order_by("n", "fecha"))
    if schedule_items:
        cuotas = [
            {"numero_cuota": item.numero_cuota, "fecha": item.fecha, "valor": item.valor_total, "saldo": item.saldo}
            for item in schedule_items
        ]
    else:
        cuotas = [
            {"numero_cuota": c.numero_cuota, "fecha": c.fecha, "valor": c.valor, "saldo": c.saldo}
            for c in addendum_installments(addendum)
        ]

    base_dir, template = _addendum_template(sale.project.name)
    context = {
        "venta": sale,
        "proyecto": sale.project,
        # Terceros y tipo de casa como quedaron al aprobar el contrato
        "clientes": contract_data(sale).clientes,
        "acta": addendum,
        "items": addendum.items.all(),
        "cuotas": cuotas,
        "es_contado": addendum.payment_mode == SaleAddendum.PaymentMode.CASH,
    }
    html_content = _normalize_asset_urls(template.render(context, request=request))

    buffer = BytesIO()
    HTML(string=html_content, base_url=str(base_dir)).write_pdf(target=buffer)
    return buffer.getvalue()


def addendum_pdf(request, pk, addendum_id):
    from .freeze import addendum_pdf_bytes

    sale = _get_sale(pk)
    addendum = _get_addendum(sale, addendum_id)
    if addendum.status == SaleAddendum.Status.ANNULLED:
        raise Http404("El acta está anulada.")
    addendum.sale = sale

    content = addendum_pdf_bytes(addendum, render_addendum_pdf, request)
    filename = f"acta-adicional-{addendum.code}.pdf"
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response
