from django.contrib import admin
from unfold.admin import ModelAdmin, TabularInline

from .models import (
    Sale,
    SaleFinish,
    ContractParty,
    PaymentPlan,
    PaymentSchedule,
    SaleAddendum,
    SaleAddendumItem,
)


@admin.register(Sale)
class SaleAdmin(ModelAdmin):
    list_display = (
        "contract_number",
        "project",
        "house_type",
        "adjudicacion_id",
        "status",
        "final_price",
        "date_created",
    )
    list_filter = ("status", "project")
    search_fields = ("contract_number", "id")
    ordering = ("-date_created",)


@admin.register(SaleFinish)
class SaleFinishAdmin(ModelAdmin):
    list_display = ("sale", "finish", "price_snapshot")
    list_filter = ("finish",)
    search_fields = ("sale__id",)


@admin.register(ContractParty)
class ContractPartyAdmin(ModelAdmin):
    list_display = ("full_name", "document_type", "document_number", "email", "phone")
    search_fields = ("full_name", "document_number", "email")


class PaymentScheduleInline(TabularInline):
    model = PaymentSchedule
    extra = 0
    ordering = ("n",)


@admin.register(PaymentPlan)
class PaymentPlanAdmin(ModelAdmin):
    list_display = ("sale", "project", "status", "price_total", "created_at")
    list_filter = ("status", "project")
    search_fields = ("sale__id",)
    inlines = [PaymentScheduleInline]


class SaleAddendumItemInline(TabularInline):
    model = SaleAddendumItem
    extra = 0
    fields = ("position", "description", "finish", "quantity", "unit", "unit_price")


class AddendumScheduleInline(TabularInline):
    model = PaymentSchedule
    fk_name = "addendum"
    extra = 0
    can_delete = False
    fields = ("numero_cuota", "fecha", "concepto", "valor_total", "capital", "interes", "saldo")
    readonly_fields = fields
    ordering = ("n",)

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(SaleAddendum)
class SaleAddendumAdmin(ModelAdmin):
    list_display = ("__str__", "sale", "date", "total_value", "payment_mode", "status", "created_at")
    list_filter = ("status", "payment_mode", "sale__project")
    search_fields = ("sale__id", "sale__contract_number", "description")
    readonly_fields = ("number", "created_by", "created_at", "updated_at")
    inlines = [SaleAddendumItemInline, AddendumScheduleInline]
