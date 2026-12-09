import hashlib
from decimal import Decimal

from django import forms
from django.db.models import Q

from core.normalization import normalize_document_number, normalize_person_name
from inventory.models import FinishOption

from .models import ContractParty, SaleAddendum, SaleAddendumItem, SaleDocument


class SaleDocumentForm(forms.ModelForm):
    class Meta:
        model = SaleDocument
        fields = ["document", "description"]
        widgets = {
            "document": forms.ClearableFileInput(
                attrs={"class": "file-input file-input-bordered w-full", "accept": ".pdf"}
            ),
            "description": forms.TextInput(
                attrs={"class": "input input-bordered w-full"}
            ),
        }

    def __init__(self, *args, **kwargs):
        self.sale = kwargs.pop("sale", None)
        super().__init__(*args, **kwargs)

    def clean_document(self):
        f = self.cleaned_data.get("document")
        if not f:
            return f
        if not f.name.lower().endswith(".pdf"):
            raise forms.ValidationError("Solo se permiten archivos PDF.")
        file_hash = self._compute_hash(f)
        self._file_hash = file_hash
        if self.sale and SaleDocument.objects.filter(sale=self.sale, file_hash=file_hash).exists():
            raise forms.ValidationError("Este archivo ya fue registrado para esta venta.")
        return f

    @staticmethod
    def _compute_hash(file_obj):
        hasher = hashlib.sha256()
        for chunk in file_obj.chunks():
            hasher.update(chunk)
        return hasher.hexdigest()


class ContractPartyForm(forms.ModelForm):
    class Meta:
        model = ContractParty
        fields = [
            "document_type",
            "document_number",
            "full_name",
            "email",
            "mobile",
            "address",
            "city_name",
        ]
        widgets = {
            "document_type": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Tipo doc (ej: 13)"}
            ),
            "document_number": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Número de documento"}
            ),
            "full_name": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Nombre completo"}
            ),
            "email": forms.EmailInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "correo@dominio.com"}
            ),
            "mobile": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Celular"}
            ),
            "address": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Dirección"}
            ),
            "city_name": forms.TextInput(
                attrs={"class": "input input-bordered w-full", "placeholder": "Ciudad"}
            ),
        }

    def clean_document_number(self):
        value = normalize_document_number(self.cleaned_data.get("document_number") or "")
        if not value:
            raise forms.ValidationError("El documento es obligatorio.")
        return value

    def clean_full_name(self):
        value = normalize_person_name(self.cleaned_data.get("full_name") or "")
        if not value:
            raise forms.ValidationError("El nombre completo es obligatorio y solo puede contener letras.")
        return value


# ---------------------------------------------------------------------------
# Actas de adicional
# ---------------------------------------------------------------------------

class SaleAddendumForm(forms.ModelForm):
    class Meta:
        model = SaleAddendum
        fields = [
            "date",
            "description",
            "payment_mode",
            "installments_count",
            "first_due_date",
            "periodicity",
        ]
        widgets = {
            "date": forms.DateInput(attrs={"type": "date", "class": "input input-bordered w-full"}, format="%Y-%m-%d"),
            "description": forms.Textarea(
                attrs={
                    "class": "textarea textarea-bordered w-full",
                    "rows": 3,
                    "placeholder": "Qué se va a construir o instalar, alcance y condiciones particulares.",
                }
            ),
            "payment_mode": forms.Select(attrs={"class": "select select-bordered w-full"}),
            "installments_count": forms.NumberInput(attrs={"class": "input input-bordered w-full", "min": 1}),
            "first_due_date": forms.DateInput(
                attrs={"type": "date", "class": "input input-bordered w-full"}, format="%Y-%m-%d"
            ),
            "periodicity": forms.Select(attrs={"class": "select select-bordered w-full"}),
        }
        labels = {
            "first_due_date": "Fecha de pago (o de la primera cuota)",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["first_due_date"].required = True

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("payment_mode") == SaleAddendum.PaymentMode.CASH:
            cleaned["installments_count"] = 1
        elif (cleaned.get("installments_count") or 0) < 2:
            self.add_error("installments_count", "En cuotas deben ser al menos 2. Para un solo pago usa Contado.")
        return cleaned


class SaleAddendumItemForm(forms.ModelForm):
    class Meta:
        model = SaleAddendumItem
        fields = ["finish", "description", "quantity", "unit", "unit_price"]
        widgets = {
            "finish": forms.Select(attrs={"class": "select select-bordered w-full", "data-addendum-finish": ""}),
            "description": forms.TextInput(
                attrs={
                    "class": "input input-bordered w-full",
                    "placeholder": "Ej: Pérgola en madera sobre la terraza",
                    "data-addendum-description": "",
                }
            ),
            "quantity": forms.NumberInput(
                attrs={
                    "class": "input input-bordered w-full text-right tabular-nums",
                    "step": "0.01",
                    "min": "0.01",
                    "inputmode": "decimal",
                    "data-addendum-quantity": "",
                }
            ),
            "unit": forms.TextInput(
                attrs={
                    "class": "input input-bordered w-full",
                    "placeholder": "und, m², global",
                    "list": "addendum-units",
                    "data-addendum-unit": "",
                }
            ),
            "unit_price": forms.NumberInput(
                attrs={
                    "class": "input input-bordered w-full text-right tabular-nums",
                    "step": "1",
                    "min": "0",
                    "inputmode": "numeric",
                    "placeholder": "0",
                    "data-addendum-price": "",
                }
            ),
        }

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        field = self.fields["finish"]
        field.required = False
        field.empty_label = "Escribir a mano"
        queryset = FinishOption.objects.none()
        if project is not None:
            # Acabados vendibles: activos y de categoría activa. Se conserva el
            # que ya tenga la línea, para poder editar actas antiguas.
            available = Q(is_active=True, category__is_active=True)
            if self.instance and self.instance.finish_id:
                available |= Q(pk=self.instance.finish_id)
            queryset = (
                FinishOption.objects.filter(category__project=project)
                .filter(available)
                .select_related("category")
                .order_by("category__order", "name")
            )
        field.queryset = queryset
        # Agrupado por categoría para que cada opción muestre solo el acabado.
        groups = {}
        for option in queryset:
            category = option.category.name if option.category else "Sin categoría"
            groups.setdefault(category, []).append((str(option.pk), option.name))
        field.choices = [("", field.empty_label), *groups.items()]
        # Los precios se guardan con centavos; en pantalla basta el entero ($ 95000, no 95000,00).
        price = self.instance.unit_price if self.instance.pk else None
        if price is not None and price == price.to_integral_value():
            self.initial["unit_price"] = price.quantize(Decimal("1"))

    def clean_quantity(self):
        quantity = self.cleaned_data.get("quantity")
        if quantity is not None and quantity <= 0:
            raise forms.ValidationError("La cantidad debe ser mayor a cero.")
        return quantity

    def clean_unit_price(self):
        price = self.cleaned_data.get("unit_price")
        if price is not None and price < 0:
            raise forms.ValidationError("El valor no puede ser negativo.")
        return price


class BaseSaleAddendumItemFormSet(forms.BaseInlineFormSet):
    def __init__(self, *args, project=None, **kwargs):
        self.project = project
        super().__init__(*args, **kwargs)

    def get_form_kwargs(self, index):
        kwargs = super().get_form_kwargs(index)
        kwargs["project"] = self.project
        return kwargs

    def live_forms(self):
        return [
            form
            for form in self.forms
            if form.cleaned_data and not form.cleaned_data.get("DELETE")
        ]

    def clean(self):
        super().clean()
        if any(self.errors):
            return
        total = sum(
            (form.cleaned_data["quantity"] * form.cleaned_data["unit_price"]) for form in self.live_forms()
        )
        if not self.live_forms():
            raise forms.ValidationError("Agrega al menos una línea al acta.")
        if total <= 0:
            raise forms.ValidationError("El valor total del acta debe ser mayor a cero.")


SaleAddendumItemFormSet = forms.inlineformset_factory(
    SaleAddendum,
    SaleAddendumItem,
    form=SaleAddendumItemForm,
    formset=BaseSaleAddendumItemFormSet,
    extra=0,
    can_delete=True,
)


class SaleAddendumSignForm(forms.Form):
    signed_document = forms.FileField(
        label="Acta firmada (PDF)",
        widget=forms.ClearableFileInput(
            attrs={"class": "file-input file-input-bordered w-full", "accept": ".pdf,application/pdf"}
        ),
    )

    def clean_signed_document(self):
        f = self.cleaned_data["signed_document"]
        if not f.name.lower().endswith(".pdf"):
            raise forms.ValidationError("Solo se permiten archivos PDF.")
        return f


class SaleAddendumAnnulForm(forms.Form):
    reason = forms.CharField(
        label="Motivo de la anulación",
        max_length=255,
        widget=forms.TextInput(
            attrs={"class": "input input-bordered w-full", "placeholder": "Ej: el cliente desistió del adicional"}
        ),
    )
