from decimal import Decimal

from django import forms
from django.db.models import Q

from .models import Project, HouseType, FinishCategory, FinishOption, HouseTypeFinish


class ProjectSettingsForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = [
            "name",
            "city",
            "penalty_percentage",
            "payment_grace_days",
            "structural_guarantee_years",
            "construction_start_months",
            "construction_duration_months",
            "include_contract_house_plan",
            "max_initial_months",
            "max_finance_months",
            "finance_rate_monthly",
            "mora_rate_monthly",
            "amortization_type",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "input input-bordered w-full"}),
            "city": forms.TextInput(attrs={"class": "input input-bordered w-full"}),
            "penalty_percentage": forms.NumberInput(attrs={"class": "input input-bordered w-full", "step": "0.01"}),
            "payment_grace_days": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "structural_guarantee_years": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "construction_start_months": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "construction_duration_months": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "include_contract_house_plan": forms.CheckboxInput(attrs={"class": "checkbox"}),
            "max_initial_months": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "max_finance_months": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "finance_rate_monthly": forms.NumberInput(attrs={"class": "input input-bordered w-full", "step": "0.0001"}),
            "mora_rate_monthly": forms.NumberInput(attrs={"class": "input input-bordered w-full", "step": "0.0001"}),
            "amortization_type": forms.Select(attrs={"class": "select select-bordered w-full"}),
        }


class HouseTypeForm(forms.ModelForm):
    base_price = forms.CharField(
        required=True,
        widget=forms.TextInput(attrs={"class": "input input-bordered w-full", "inputmode": "numeric", "data-currency": "true"}),
    )

    def _parse_currency(self, value):
        if value in (None, ""):
            return None
        if isinstance(value, (int, float, Decimal)):
            return Decimal(str(value))
        raw = "".join(ch for ch in str(value) if ch.isdigit())
        if not raw:
            return None
        return Decimal(raw)

    def clean_base_price(self):
        value = self.cleaned_data.get("base_price")
        return self._parse_currency(value)

    class Meta:
        model = HouseType
        fields = [
            "name",
            "description",
            "base_price",
            "max_discount_percent",
            "area",
            "rooms",
            "bathrooms",
            "construction_duration_months",
        ]
        widgets = {
            "name": forms.TextInput(attrs={"class": "input input-bordered w-full"}),
            "description": forms.Textarea(attrs={"class": "textarea textarea-bordered w-full", "rows": 3}),
            "max_discount_percent": forms.NumberInput(attrs={"class": "input input-bordered w-full", "step": "0.01"}),
            "area": forms.NumberInput(attrs={"class": "input input-bordered w-full", "step": "0.01"}),
            "rooms": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "bathrooms": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "construction_duration_months": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
        }

    def __init__(self, *args, **kwargs):
        kwargs.pop("project", None)
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.base_price is not None:
            self.initial["base_price"] = f"{self.instance.base_price:.0f}"


class FinishCategoryForm(forms.ModelForm):
    class Meta:
        model = FinishCategory
        fields = ["name", "order", "allow_multiple", "is_active"]
        widgets = {
            "name": forms.TextInput(attrs={"class": "input input-bordered w-full"}),
            "order": forms.NumberInput(attrs={"class": "input input-bordered w-full"}),
            "allow_multiple": forms.CheckboxInput(attrs={"class": "checkbox"}),
            "is_active": forms.CheckboxInput(attrs={"class": "checkbox"}),
        }


class FinishOptionForm(forms.ModelForm):
    price = forms.CharField(
        required=True,
        widget=forms.TextInput(attrs={"class": "input input-bordered w-full", "inputmode": "numeric", "data-currency": "true"}),
    )
    max_value_per_unit = forms.CharField(
        required=False,
        widget=forms.TextInput(attrs={"class": "input input-bordered w-full", "inputmode": "numeric", "data-currency": "true"}),
    )
    house_types = forms.ModelMultipleChoiceField(
        label="Se ofrece en",
        queryset=HouseType.objects.none(),
        required=False,
        widget=forms.CheckboxSelectMultiple(attrs={"class": "checkbox checkbox-sm"}),
        help_text="Tipos de casa que ofrecen esta opción. El precio de cada casa se ajusta en su pestaña Acabados.",
    )

    class Meta:
        model = FinishOption
        fields = ["category", "name", "unit", "price", "is_included", "max_value_per_unit", "description", "is_active"]
        widgets = {
            "category": forms.Select(attrs={"class": "select select-bordered w-full"}),
            "name": forms.TextInput(attrs={"class": "input input-bordered w-full"}),
            "unit": forms.TextInput(attrs={"class": "input input-bordered w-full", "placeholder": "Ej: m², unidad, ml"}),
            "price": forms.TextInput(attrs={"class": "input input-bordered w-full", "inputmode": "numeric", "data-currency": "true"}),
            "max_value_per_unit": forms.TextInput(attrs={"class": "input input-bordered w-full", "inputmode": "numeric", "data-currency": "true"}),
            "description": forms.Textarea(attrs={"class": "textarea textarea-bordered w-full", "rows": 3}),
            "is_included": forms.CheckboxInput(attrs={"class": "checkbox"}),
        }

    def __init__(self, *args, project=None, **kwargs):
        super().__init__(*args, **kwargs)
        if project is None and self.instance and self.instance.pk and self.instance.category_id:
            project = self.instance.category.project
        self.project = project
        if project is not None:
            # Solo categorías activas (y la actual, si se edita una opción de una categoría inactiva)
            active_categories = Q(is_active=True)
            if self.instance and self.instance.category_id:
                active_categories |= Q(pk=self.instance.category_id)
            self.fields["category"].queryset = (
                FinishCategory.objects.filter(project=project).filter(active_categories).order_by("order", "name")
            )
            self.fields["category"].empty_label = "Elige una categoría"
            self.fields["category"].label_from_instance = lambda category: category.name
            house_types = HouseType.objects.filter(project=project).order_by("name")
            self.fields["house_types"].queryset = house_types
            self.fields["house_types"].label_from_instance = lambda house_type: house_type.name
            if self.instance and self.instance.pk:
                self.initial["house_types"] = list(
                    self.instance.house_type_offers.values_list("house_type_id", flat=True)
                )
            else:
                self.initial["house_types"] = list(house_types.values_list("id", flat=True))
        if self.instance and self.instance.pk:
            if self.instance.price is not None:
                self.initial["price"] = f"{self.instance.price:.0f}"
            if self.instance.max_value_per_unit is not None:
                self.initial["max_value_per_unit"] = f"{self.instance.max_value_per_unit:.0f}"

    def _parse_currency(self, value):
        if value in (None, ""):
            return None
        if isinstance(value, (int, float, Decimal)):
            return Decimal(str(value))
        raw = "".join(ch for ch in str(value) if ch.isdigit())
        if not raw:
            return None
        return Decimal(raw)

    def clean_price(self):
        value = self.cleaned_data.get("price")
        return self._parse_currency(value)

    def clean_max_value_per_unit(self):
        value = self.cleaned_data.get("max_value_per_unit")
        return self._parse_currency(value)

    def save_offers(self):
        """Ofrece la opción en las casas marcadas y la quita de las desmarcadas.

        Las casas que ya la ofrecían conservan su precio propio.
        """
        option = self.instance
        selected = {ht.id for ht in self.cleaned_data.get("house_types") or []}
        current = set(option.house_type_offers.values_list("house_type_id", flat=True))
        option.house_type_offers.exclude(house_type_id__in=selected).delete()
        HouseTypeFinish.objects.bulk_create(
            HouseTypeFinish(house_type_id=ht_id, option=option) for ht_id in selected - current
        )
