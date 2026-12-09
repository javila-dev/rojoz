import csv
from datetime import date
from decimal import Decimal
import json
from django.db.models import Sum
from django.test import override_settings
from django.urls import reverse

from django.db.models import Sum

from finance.models import (
    CommissionPayment,
    CommissionRole,
    PaymentApplication,
    PaymentReceipt,
    TreasuryReceiptRequestState,
    reapply_receipts_from,
)
from sales.models import ContractParty, PaymentPlan, PaymentSchedule, Sale, SaleLog
from users.models import RoleCode
from tests.base import BaseAppTestCase
from tests.factories import Factory


class CommissionLiquidationTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Test")
        self.house_type = Factory.house_type(project=self.project, name="Tipo A")
        self.treasury_user = self.make_user(
            role=RoleCode.TESORERIA,
            username="tesoreria",
        )
        self.login_as(self.treasury_user)
        self.grant_permissions(
            RoleCode.TESORERIA,
            [
                "finance:sale_commission_scale_list",
                "finance:commission_liquidation_queue",
                "finance:commission_liquidate_sale",
            ],
        )

    def _create_sale(
        self,
        status=Sale.State.APPROVED,
        final_price=Decimal("390000000.00"),
        contract_number=1,
    ):
        return Factory.sale(
            project=self.project,
            house_type=self.house_type,
            contract_number=contract_number,
            final_price=final_price,
            status=status,
        )

    def _create_receipt(self, sale, amount):
        method = Factory.payment_method(project=self.project, name="Transferencia")
        return Factory.receipt(
            sale=sale,
            created_by=self.treasury_user,
            payment_method=method,
            amount=amount,
            date_paid_value=date(2026, 2, 11),
        )

    def test_sale_commission_scale_list_calculates_progress_and_pending(self):
        sale = self._create_sale(contract_number=101)
        role = CommissionRole.objects.create(name="Asesor Principal")
        Factory.commission_scale(sale=sale, user=self.treasury_user, role=role, percentage="3.00")
        self._create_receipt(sale, "5000000.00")

        response = self.client.get(
            reverse("finance:sale_commission_scale_list", kwargs={"sale_id": sale.id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["liquidation_percent"], Decimal("6.41"))
        self.assertEqual(response.context["total_pending_to_liquidate"], Decimal("749970.00"))
        self.assertEqual(len(response.context["commission_rows"]), 1)

    def test_sale_commission_scale_list_caps_liquidation_at_100_percent(self):
        sale = self._create_sale(contract_number=102)
        role = CommissionRole.objects.create(name="Asesor Tope")
        Factory.commission_scale(
            sale=sale,
            user=self.treasury_user,
            role=role,
            percentage="10.00",
        )
        self._create_receipt(sale, "90000000.00")

        response = self.client.get(
            reverse("finance:sale_commission_scale_list", kwargs={"sale_id": sale.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["liquidation_percent"], Decimal("100.00"))
        self.assertEqual(response.context["target_remaining"], Decimal("0.00"))

    def test_sale_commission_scale_list_not_approved_sale_has_zero_liquidation(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=103)
        role = CommissionRole.objects.create(name="Asesor Pendiente")
        Factory.commission_scale(sale=sale, user=self.treasury_user, role=role, percentage="5.00")
        self._create_receipt(sale, "5000000.00")

        response = self.client.get(
            reverse("finance:sale_commission_scale_list", kwargs={"sale_id": sale.id})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["liquidation_percent"], Decimal("0.00"))
        self.assertEqual(response.context["total_pending_to_liquidate"], Decimal("0.00"))

    def test_commission_liquidation_queue_marks_ready_sales(self):
        ready_sale = self._create_sale(contract_number=201)
        idle_sale = self._create_sale(contract_number=202)
        role_a = CommissionRole.objects.create(name="Asesor A")
        role_b = CommissionRole.objects.create(name="Asesor B")

        Factory.commission_scale(sale=ready_sale, user=self.treasury_user, role=role_a, percentage="2.50")
        Factory.commission_scale(sale=idle_sale, user=self.treasury_user, role=role_b, percentage="2.50")
        self._create_receipt(ready_sale, "5000000.00")

        response = self.client.get(reverse("finance:commission_liquidation_queue"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["sales_count"], 2)
        self.assertEqual(response.context["ready_count"], 1)
        self.assertGreater(response.context["total_pending"], Decimal("0"))

    def test_commission_liquidate_sale_is_idempotent(self):
        sale = self._create_sale(contract_number=301)
        advisor_2 = self.make_user(role=RoleCode.ASESOR, username="asesor2")
        role_a = CommissionRole.objects.create(name="Asesor Senior")
        role_b = CommissionRole.objects.create(name="Coordinador")

        Factory.commission_scale(sale=sale, user=self.treasury_user, role=role_a, percentage="10.00")
        Factory.commission_scale(sale=sale, user=advisor_2, role=role_b, percentage="5.00")
        self._create_receipt(sale, "39000000.00")

        url = reverse("finance:commission_liquidate_sale", kwargs={"sale_id": sale.id})
        first = self.client.post(url, {"next": "detail"})
        self.assertEqual(first.status_code, 302)
        self.assertEqual(CommissionPayment.objects.count(), 2)
        self.assertEqual(
            SaleLog.objects.filter(sale=sale, action=SaleLog.Action.NOTE).count(),
            1,
        )

        second = self.client.post(url, {"next": "detail"})
        self.assertEqual(second.status_code, 302)
        self.assertEqual(CommissionPayment.objects.count(), 2)
        self.assertEqual(
            SaleLog.objects.filter(sale=sale, action=SaleLog.Action.NOTE).count(),
            1,
        )

    def test_commission_liquidate_sale_get_redirects_to_queue(self):
        sale = self._create_sale(contract_number=302)
        response = self.client.get(
            reverse("finance:commission_liquidate_sale", kwargs={"sale_id": sale.id})
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("finance:commission_liquidation_queue"))


class PaymentReceiptApplicationTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(
            name="Proyecto Recaudos",
            payment_grace_days=0,
            mora_rate_monthly=Decimal("3.0000"),
        )
        self.house_type = Factory.house_type(project=self.project, name="Tipo Recaudos")
        self.user = self.make_user(role=RoleCode.TESORERIA, username="recaudos_user")

        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=Sale.State.APPROVED,
            contract_number=900,
        )
        self.plan = PaymentPlan.objects.create(
            sale=self.sale,
            project=self.project,
            price_total=Decimal("390000000.00"),
            initial_amount=Decimal("0.00"),
            initial_percent=Decimal("0.00"),
            initial_months=1,
            initial_periodicity=PaymentPlan.Periodicity.MONTHLY,
            financed_amount=Decimal("390000000.00"),
            finance_months=12,
            finance_periodicity=PaymentPlan.Periodicity.MONTHLY,
            finance_rate_monthly=Decimal("1.5000"),
            amortization_type=PaymentPlan.Amortization.FRENCH,
            max_initial_months=12,
            max_finance_months=240,
        )

    def test_apply_to_schedule_orders_mora_then_interest_then_capital(self):
        item_1 = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=1,
            numero_cuota=1,
            fecha=date(2026, 1, 1),
            concepto="FN",
            valor_total=Decimal("1100.00"),
            capital=Decimal("1000.00"),
            interes=Decimal("100.00"),
            saldo=Decimal("389999000.00"),
        )
        item_2 = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=2,
            numero_cuota=2,
            fecha=date(2026, 3, 1),
            concepto="FN",
            valor_total=Decimal("2200.00"),
            capital=Decimal("2000.00"),
            interes=Decimal("200.00"),
            saldo=Decimal("389997000.00"),
        )
        receipt = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            amount="1500.00",
            date_paid_value=date(2026, 1, 31),
        )

        receipt.apply_to_schedule()

        item_1_mora = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_1,
                concept=PaymentApplication.Concept.MORA,
            )
            .values_list("amount", flat=True)
            .first()
        )
        item_1_interes = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_1,
                concept=PaymentApplication.Concept.INTERES,
            )
            .values_list("amount", flat=True)
            .first()
        )
        item_1_capital = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_1,
                concept=PaymentApplication.Concept.CAPITAL,
            )
            .values_list("amount", flat=True)
            .first()
        )
        item_2_capital = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_2,
                concept=PaymentApplication.Concept.CAPITAL,
            )
            .values_list("amount", flat=True)
            .first()
        )

        self.assertEqual(item_1_mora, Decimal("30.00"))
        self.assertEqual(item_1_interes, Decimal("100.00"))
        self.assertEqual(item_1_capital, Decimal("1000.00"))
        self.assertEqual(item_2_capital, Decimal("170.00"))
        self.assertEqual(receipt.surplus, Decimal("0.00"))


    def test_apply_to_schedule_skip_mora(self):
        item_1 = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=1,
            numero_cuota=1,
            fecha=date(2026, 1, 1),
            concepto="FN",
            valor_total=Decimal("1100.00"),
            capital=Decimal("1000.00"),
            interes=Decimal("100.00"),
            saldo=Decimal("389999000.00"),
        )
        item_2 = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=2,
            numero_cuota=2,
            fecha=date(2026, 3, 1),
            concepto="FN",
            valor_total=Decimal("2200.00"),
            capital=Decimal("2000.00"),
            interes=Decimal("200.00"),
            saldo=Decimal("389997000.00"),
        )
        receipt = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            amount="1500.00",
            date_paid_value=date(2026, 1, 31),
            condonacion_mora=True,
        )

        receipt.apply_to_schedule()

        self.assertFalse(
            PaymentApplication.objects.filter(
                receipt=receipt,
                concept=PaymentApplication.Concept.MORA,
            ).exists()
        )
        item_1_capital = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_1,
                concept=PaymentApplication.Concept.CAPITAL,
            )
            .values_list("amount", flat=True)
            .first()
        )
        item_2_capital = (
            PaymentApplication.objects.filter(
                receipt=receipt,
                schedule_item=item_2,
                concept=PaymentApplication.Concept.CAPITAL,
            )
            .values_list("amount", flat=True)
            .first()
        )
        self.assertEqual(item_1_capital, Decimal("1000.00"))
        self.assertEqual(item_2_capital, Decimal("200.00"))
        self.assertEqual(receipt.surplus, Decimal("0.00"))

    def test_reapply_from_middle_receipt(self):
        item_1 = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=1,
            numero_cuota=1,
            fecha=date(2026, 1, 1),
            concepto="FN",
            valor_total=Decimal("1100.00"),
            capital=Decimal("1000.00"),
            interes=Decimal("100.00"),
            saldo=Decimal("389999000.00"),
        )
        PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=2,
            numero_cuota=2,
            fecha=date(2026, 3, 1),
            concepto="FN",
            valor_total=Decimal("2200.00"),
            capital=Decimal("2000.00"),
            interes=Decimal("200.00"),
            saldo=Decimal("389997000.00"),
        )
        method = Factory.payment_method(project=self.project, name="Efectivo")
        receipt_first = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            payment_method=method,
            amount="130.00",
            date_paid_value=date(2026, 1, 31),
        )
        receipt_first.apply_to_schedule()
        receipt_middle = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            payment_method=method,
            amount="600.00",
            date_paid_value=date(2026, 2, 15),
        )
        receipt_middle.apply_to_schedule()
        receipt_last = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            payment_method=method,
            amount="1670.00",
            date_paid_value=date(2026, 3, 15),
        )
        receipt_last.apply_to_schedule()

        self.assertTrue(
            PaymentApplication.objects.filter(
                receipt=receipt_middle,
                concept=PaymentApplication.Concept.MORA,
            ).exists()
        )

        reapply_receipts_from(receipt_middle, waive_mora_for_target=True)

        receipt_middle.refresh_from_db()
        receipt_last.refresh_from_db()
        self.assertTrue(receipt_middle.condonacion_mora)
        self.assertFalse(
            PaymentApplication.objects.filter(
                receipt=receipt_middle,
                concept=PaymentApplication.Concept.MORA,
            ).exists()
        )
        self.assertTrue(
            PaymentApplication.objects.filter(
                receipt=receipt_last,
                concept=PaymentApplication.Concept.MORA,
            ).exists()
        )
        receipts = [receipt_first, receipt_middle, receipt_last]
        total_applied = PaymentApplication.objects.filter(
            receipt__in=receipts
        ).aggregate(t=Sum("amount"))["t"] or Decimal("0")
        total_surplus = PaymentReceipt.objects.filter(pk__in=[r.pk for r in receipts]).aggregate(
            t=Sum("surplus")
        )["t"] or Decimal("0")
        total_received = sum(r.amount for r in receipts)
        self.assertEqual(total_applied + total_surplus, total_received)

    def test_apply_to_schedule_sets_surplus_on_overpayment(self):
        PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=1,
            numero_cuota=1,
            fecha=date(2026, 2, 1),
            concepto="FN",
            valor_total=Decimal("100.00"),
            capital=Decimal("100.00"),
            interes=Decimal("0.00"),
            saldo=Decimal("389999900.00"),
        )
        receipt = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            amount="200.00",
            date_paid_value=date(2026, 2, 1),
        )

        receipt.apply_to_schedule()

        self.assertEqual(receipt.surplus, Decimal("100.00"))


@override_settings(TESORERIA_API_TOKEN="test-token")
class TreasuryAPIWrapperTests(BaseAppTestCase):
    def setUp(self):
        self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer test-token"
        self.project = Factory.project(name="Proyecto API")
        self.house_type = Factory.house_type(project=self.project, name="Tipo API")
        self.user = self.make_user(role=RoleCode.TESORERIA, username="teso_api")
        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=Sale.State.APPROVED,
            contract_number=333,
            final_price=Decimal("1000000.00"),
        )
        self.method = Factory.payment_method(project=self.project, name="Transferencia")
        PaymentPlan.objects.create(
            sale=self.sale,
            project=self.project,
            price_total=Decimal("1000000.00"),
            initial_amount=Decimal("0.00"),
            initial_percent=Decimal("0.00"),
            initial_months=1,
            initial_periodicity=PaymentPlan.Periodicity.MONTHLY,
            financed_amount=Decimal("1000000.00"),
            finance_months=4,
            finance_periodicity=PaymentPlan.Periodicity.MONTHLY,
            finance_rate_monthly=Decimal("1.0000"),
            amortization_type=PaymentPlan.Amortization.FRENCH,
            max_initial_months=12,
            max_finance_months=240,
        )
        for idx in range(1, 5):
            PaymentSchedule.objects.create(
                payment_plan=self.sale.payment_plan,
                n=idx,
                numero_cuota=idx,
                fecha=date(2026, idx, 15),
                concepto="FN",
                valor_total=Decimal("250000.00"),
                capital=Decimal("250000.00"),
                interes=Decimal("0.00"),
                saldo=Decimal("1000000.00") - Decimal(idx * 250000),
            )

    def test_api_rejects_missing_or_invalid_token(self):
        self.client.defaults.pop("HTTP_AUTHORIZATION")
        response = self.client.get("/api/tesoreria/solicitudes/pendientes")
        self.assertEqual(response.status_code, 401)

        response = self.client.get(
            "/api/tesoreria/solicitudes/pendientes",
            HTTP_AUTHORIZATION="Bearer otro-token",
        )
        self.assertEqual(response.status_code, 401)

        response = self.client.get(
            "/api/tesoreria/solicitudes/pendientes",
            HTTP_X_API_KEY="test-token",
        )
        self.assertEqual(response.status_code, 200)

        # Rutas legadas de n8n: token, no redirección al login de sesión.
        response = self.client.get("/finance/api/pending-receipts")
        self.assertEqual(response.status_code, 401)
        response = self.client.get(
            "/finance/api/pending-receipts",
            HTTP_AUTHORIZATION="Bearer test-token",
        )
        self.assertEqual(response.status_code, 200)

    @override_settings(TESORERIA_API_TOKEN="")
    def test_api_disabled_when_token_not_configured(self):
        response = self.client.get("/api/tesoreria/solicitudes/pendientes")
        self.assertEqual(response.status_code, 503)

    def test_pending_requests_maps_items(self):
        create_resp = self.client.post(
            "/api/tesoreria/solicitudes",
            data=json.dumps(
                {
                    "id": "sol-test-1",
                    "sale_id": str(self.sale.id),
                    "cliente": "Juan Perez",
                    "valor": 250000,
                    "fecha_pago": "2026-01-15",
                    "soporte_url": "https://files/soporte.pdf",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)

        response = self.client.get("/api/tesoreria/solicitudes/pendientes")
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["items"][0]["id"], "sol-test-1")

    def test_validate_with_blocking_alert_sets_blocked_status(self):
        TreasuryReceiptRequestState.objects.create(
            external_request_id="sol-9",
            sale=self.sale,
            project_name=self.project.name,
            client_name="Cliente 1",
            amount_reported=Decimal("2000000.00"),
            payment_date=date(2026, 1, 15),
        )
        response = self.client.post(
            "/api/tesoreria/solicitudes/sol-9/validar",
            data='{"fecha_pago":"2026-01-15","valor":2000000}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["resultado"], "bloqueo")
        state = TreasuryReceiptRequestState.objects.get(external_request_id="sol-9")
        self.assertEqual(state.status, TreasuryReceiptRequestState.Status.BLOCKED)


    def test_manual_review_approval_enables_receipt_generation(self):
        TreasuryReceiptRequestState.objects.create(
            external_request_id="sol-manual",
            sale=self.sale,
            project_name=self.project.name,
            client_name="Cliente Manual",
            amount_reported=Decimal("1000000.00"),
            payment_date=date(2026, 1, 15),
        )

        validate_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-manual/validar",
            data='{"fecha_pago":"2026-01-15","valor":1000000}',
            content_type="application/json",
        )
        self.assertEqual(validate_response.status_code, 200)
        self.assertEqual(validate_response.json()["resultado"], "con_alertas")

        manual_response = self.client.patch(
            "/finance/api/receipt-request/sol-manual/status",
            data=json.dumps({"requiere_revision_manual": True, "motivo_revision": "Revisión completada"}),
            content_type="application/json",
        )
        self.assertEqual(manual_response.status_code, 200)
        payload = manual_response.json()
        self.assertEqual(payload["status"], TreasuryReceiptRequestState.Status.VALIDATED)
        self.assertEqual(payload["validation_result"], TreasuryReceiptRequestState.ValidationResult.SIN_ALERTAS)
        self.assertTrue(payload["form_token"])

        create_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-manual/generar-recibo",
            data=json.dumps({"valor": 1000000, "fecha_pago": "2026-01-15", "form_token": payload["form_token"]}),
            content_type="application/json",
        )
        self.assertEqual(create_response.status_code, 200)

    def test_generate_receipt_after_successful_validation_is_idempotent(self):
        TreasuryReceiptRequestState.objects.create(
            external_request_id="sol-10",
            sale=self.sale,
            project_name=self.project.name,
            client_name="Cliente 2",
            amount_reported=Decimal("250000.00"),
            payment_date=date(2026, 1, 15),
        )
        validate_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-10/validar",
            data='{"fecha_pago":"2026-01-15","valor":250000}',
            content_type="application/json",
        )
        self.assertEqual(validate_response.status_code, 200)

        form_token = validate_response.json()["form_token"]
        create_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-10/generar-recibo",
            data=json.dumps({"valor": 250000, "fecha_pago": "2026-01-15", "form_token": form_token}),
            content_type="application/json",
        )
        second_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-10/generar-recibo",
            data=json.dumps({"valor": 250000, "fecha_pago": "2026-01-15"}),
            content_type="application/json",
        )
        self.assertEqual(create_response.status_code, 200)
        self.assertEqual(second_response.status_code, 200)
        self.assertEqual(second_response.json()["idempotent"], True)

    def test_generate_receipt_honors_condonacion_mora(self):
        self.project.payment_grace_days = 0
        self.project.mora_rate_monthly = Decimal("3.0000")
        self.project.save(update_fields=["payment_grace_days", "mora_rate_monthly"])

        create_resp = self.client.post(
            "/api/tesoreria/solicitudes",
            data=json.dumps(
                {
                    "id": "sol-condonacion",
                    "sale_id": str(self.sale.id),
                    "cliente": "Cliente Condonacion",
                    "valor": 250000,
                    "fecha_pago": "2026-02-15",
                    "condonacion_mora": True,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(create_resp.status_code, 201)

        validate_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-condonacion/validar",
            data='{"fecha_pago":"2026-02-15","valor":250000}',
            content_type="application/json",
        )
        self.assertEqual(validate_response.status_code, 200)
        form_token = validate_response.json()["form_token"]

        create_response = self.client.post(
            "/api/tesoreria/solicitudes/sol-condonacion/generar-recibo",
            data=json.dumps(
                {"valor": 250000, "fecha_pago": "2026-02-15", "form_token": form_token}
            ),
            content_type="application/json",
        )
        self.assertEqual(create_response.status_code, 200)

        state = TreasuryReceiptRequestState.objects.get(external_request_id="sol-condonacion")
        receipt = PaymentReceipt.objects.get(pk=create_response.json()["id"])
        self.assertEqual(state.linked_receipt_id, receipt.id)
        self.assertTrue(receipt.condonacion_mora)
        self.assertFalse(
            PaymentApplication.objects.filter(
                receipt=receipt,
                concept=PaymentApplication.Concept.MORA,
            ).exists()
        )


class ReceiptRequestListFilterTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.TESORERIA, username="teso_list")
        self.login_as(self.user)
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_request_list"])
        self.project_a = Factory.project(name="Proyecto Alfa")
        self.project_b = Factory.project(name="Proyecto Beta")
        house_a = Factory.house_type(project=self.project_a)
        house_b = Factory.house_type(project=self.project_b)
        self.sale_a = Factory.sale(project=self.project_a, house_type=house_a, contract_number=7001)
        self.sale_b = Factory.sale(project=self.project_b, house_type=house_b, contract_number=7002)

    def _request(self, ext_id, sale, **kwargs):
        defaults = {
            "external_request_id": ext_id,
            "sale": sale,
            "project_name": sale.project.name,
            "client_name": "Cliente",
            "advisor_name": "Asesor",
            "amount_reported": Decimal("100000.00"),
            "payment_date": date(2026, 3, 10),
        }
        defaults.update(kwargs)
        return TreasuryReceiptRequestState.objects.create(**defaults)

    def _ids(self, response):
        return {item.external_request_id for item in response.context["requests"]}

    def test_filters_by_status_project_dates_and_query(self):
        self._request("sol-1", self.sale_a, client_name="Ana Gómez", advisor_name="Pedro Pérez")
        self._request(
            "sol-2",
            self.sale_b,
            status=TreasuryReceiptRequestState.Status.BLOCKED,
            payment_date=date(2026, 5, 1),
        )
        self._request("sol-3", self.sale_a, payment_date=date(2026, 1, 5))
        url = reverse("finance:receipt_request_list")

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._ids(response), {"sol-1", "sol-2", "sol-3"})
        self.assertFalse(response.context["filters_active"])

        response = self.client.get(url, {"status": "BLOCKED"})
        self.assertEqual(self._ids(response), {"sol-2"})

        response = self.client.get(url, {"proyecto": self.project_a.pk})
        self.assertEqual(self._ids(response), {"sol-1", "sol-3"})

        response = self.client.get(url, {"desde": "2026-02-01", "hasta": "2026-04-30"})
        self.assertEqual(self._ids(response), {"sol-1"})

        # Búsqueda por asesor (nueva), por cliente y por número de contrato.
        self.assertEqual(self._ids(self.client.get(url, {"q": "pedro"})), {"sol-1"})
        self.assertEqual(self._ids(self.client.get(url, {"q": "ana gómez"})), {"sol-1"})
        self.assertEqual(self._ids(self.client.get(url, {"q": "7002"})), {"sol-2"})

        response = self.client.get(url, {"q": "nadie"})
        self.assertTrue(response.context["filters_active"])
        self.assertContains(response, "Ninguna solicitud coincide con los filtros.")

    def test_invalid_filter_values_are_ignored(self):
        self._request("sol-x", self.sale_a)
        response = self.client.get(
            reverse("finance:receipt_request_list"),
            {"status": "NOPE", "proyecto": "abc", "desde": "31/12/2026"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._ids(response), {"sol-x"})
        self.assertFalse(response.context["filters_active"])

    def test_paginates_requests(self):
        for idx in range(30):
            self._request(f"sol-p{idx}", self.sale_a)
        url = reverse("finance:receipt_request_list")
        first = self.client.get(url)
        self.assertEqual(len(first.context["requests"]), 25)
        self.assertEqual(first.context["page_obj"].paginator.count, 30)
        second = self.client.get(url, {"page": 2})
        self.assertEqual(len(second.context["requests"]), 5)


class ReceiptProjectListFilterTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.TESORERIA, username="teso_recaudos")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.TESORERIA,
            [
                "finance:receipt_project_list",
                "finance:receipt_project_export_excel",
                "finance:receipt_project_export_pdf",
            ],
        )
        self.project = Factory.project(name="Proyecto Recaudo")
        house = Factory.house_type(project=self.project)
        self.method = Factory.payment_method(project=self.project, name="Transferencia")
        self.sale_ana = Factory.sale(project=self.project, house_type=house, contract_number=8101)
        self.sale_luis = Factory.sale(project=self.project, house_type=house, contract_number=8102)
        self.sale_ana.parties.add(
            ContractParty.objects.create(full_name="Ana María Gómez", document_number="1010")
        )
        self.sale_luis.parties.add(
            ContractParty.objects.create(full_name="Luis Torres", document_number="2020")
        )
        self.receipt_ana = self._receipt(self.sale_ana, "1000000.00")
        self.receipt_luis = self._receipt(self.sale_luis, "2000000.00")

    def _receipt(self, sale, amount, **kwargs):
        kwargs.setdefault("payment_method", self.method)
        return Factory.receipt(
            sale=sale,
            created_by=self.user,
            amount=amount,
            **kwargs,
        )

    def _url(self, name="finance:receipt_project_list"):
        return reverse(name, kwargs={"project_id": self.project.pk})

    def test_query_filters_by_client_contract_and_receipt_number(self):
        response = self.client.get(self._url(), {"q": "ana gómez"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["receipts"]), [self.receipt_ana])
        self.assertEqual(response.context["total_paid"], Decimal("1000000.00"))

        response = self.client.get(self._url(), {"q": "8102"})
        self.assertEqual(list(response.context["receipts"]), [self.receipt_luis])

        response = self.client.get(self._url(), {"q": str(self.receipt_ana.pk)})
        self.assertIn(self.receipt_ana, list(response.context["receipts"]))

        response = self.client.get(self._url(), {"q": "nadie"})
        self.assertEqual(list(response.context["receipts"]), [])
        self.assertContains(response, "Ningún recibo coincide con los filtros.")

    def test_totals_use_full_filtered_queryset_not_page(self):
        for _ in range(26):
            self._receipt(self.sale_luis, "10.00")
        response = self.client.get(self._url())
        self.assertEqual(len(response.context["receipts"]), 25)
        self.assertEqual(response.context["page_obj"].paginator.count, 28)
        self.assertEqual(response.context["total_paid"], Decimal("3000260.00"))

    def test_excel_export_applies_query_and_ignores_pagination(self):
        for _ in range(26):
            self._receipt(self.sale_luis, "10.00")
        response = self.client.get(
            self._url("finance:receipt_project_export_excel"), {"q": "torres", "page": 2}
        )
        self.assertEqual(response.status_code, 200)
        rows = list(csv.reader(response.content.decode("utf-8").splitlines()))
        self.assertEqual(rows[0][0], "Recibo")
        # 27 recibos de Luis (1 + 26), ninguno de Ana, sin cortar por página.
        self.assertEqual(len(rows) - 1, 27)
        self.assertNotIn(str(self.receipt_ana.pk), [row[0] for row in rows[1:]])

    def test_excel_export_keeps_date_and_method_filters(self):
        other_method = Factory.payment_method(project=self.project, name="Efectivo")
        old = self._receipt(self.sale_ana, "5.00", date_paid_value=date(2025, 1, 1))
        cash = self._receipt(self.sale_ana, "7.00", payment_method=other_method)
        response = self.client.get(
            self._url("finance:receipt_project_export_excel"),
            {"from": "2026-01-01", "method": other_method.pk},
        )
        ids = [row[0] for row in csv.reader(response.content.decode("utf-8").splitlines())][1:]
        self.assertEqual(ids, [str(cash.pk)])
        self.assertNotIn(str(old.pk), ids)


class CommissionLiquidationQueueFilterTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.TESORERIA, username="teso_cola")
        self.login_as(self.user)
        self.grant_permissions(RoleCode.TESORERIA, ["finance:commission_liquidation_queue"])
        self.advisor = self.make_user(
            role=RoleCode.ASESOR, username="asesor_cola", first_name="Marta", last_name="Ríos"
        )
        self.project_a = Factory.project(name="Proyecto Cola A")
        self.project_b = Factory.project(name="Proyecto Cola B")
        role = Factory.commission_role(name="Asesor cola")
        self.ready = self._sale(self.project_a, 9101)
        self.idle = self._sale(self.project_a, 9102)
        self.other = self._sale(self.project_b, 9103)
        Factory.commission_scale(sale=self.ready, user=self.advisor, role=role)
        Factory.commission_scale(sale=self.idle, user=self.user, role=role)
        Factory.commission_scale(sale=self.other, user=self.user, role=role)
        method = Factory.payment_method(project=self.project_a)
        Factory.receipt(sale=self.ready, created_by=self.user, payment_method=method)

    def _sale(self, project, number):
        return Factory.sale(
            project=project,
            house_type=Factory.house_type(project=project),
            status=Sale.State.APPROVED,
            contract_number=number,
        )

    def _sales(self, response):
        return {row["sale"].contract_number for row in response.context["rows"]}

    def test_filters_by_state_project_and_query(self):
        url = reverse("finance:commission_liquidation_queue")

        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._sales(response), {9101, 9102, 9103})
        counts = {opt["key"]: opt["count"] for opt in response.context["state_options"]}
        self.assertEqual(counts, {"lista": 1, "sin_saldo": 2, "liquidada": 0})

        response = self.client.get(url, {"estado": "lista"})
        self.assertEqual(self._sales(response), {9101})
        self.assertEqual(response.context["ready_count"], 1)
        self.assertEqual(response.context["sales_count"], 1)

        response = self.client.get(url, {"estado": "sin_saldo"})
        self.assertEqual(self._sales(response), {9102, 9103})
        self.assertEqual(response.context["total_pending"], Decimal("0"))

        response = self.client.get(url, {"proyecto": self.project_b.pk})
        self.assertEqual(self._sales(response), {9103})

        # Búsqueda por asesor de la escala y por número de contrato.
        self.assertEqual(self._sales(self.client.get(url, {"q": "marta"})), {9101})
        self.assertEqual(self._sales(self.client.get(url, {"q": "#9102"})), {9102})

        response = self.client.get(url, {"q": "nadie"})
        self.assertEqual(self._sales(response), set())
        self.assertContains(response, "Ninguna venta coincide con los filtros.")

    def test_paginates_rows(self):
        role = Factory.commission_role()
        for number in range(9200, 9225):
            Factory.commission_scale(sale=self._sale(self.project_a, number), user=self.user, role=role)
        url = reverse("finance:commission_liquidation_queue")
        first = self.client.get(url)
        self.assertEqual(len(first.context["rows"]), 25)
        self.assertEqual(first.context["sales_count"], 28)
        self.assertEqual(len(self.client.get(url, {"page": 2}).context["rows"]), 3)


class FinanceCatalogFilterTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.ADMIN, username="fin_catalogos")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.ADMIN,
            ["finance:advisor_list", "finance:commission_role_list", "finance:payment_method_list"],
        )

    def test_advisor_list_filters_by_query_and_state(self):
        active = self.make_user(role=RoleCode.ASESOR, username="asesor_activo", nit="900123")
        inactive = self.make_user(role=RoleCode.ASESOR, username="asesor_inactivo", is_active=False)
        url = reverse("finance:advisor_list")
        response = self.client.get(url, {"q": "900123"})
        self.assertEqual(list(response.context["advisors"]), [active])
        response = self.client.get(url, {"estado": "inactivo"})
        self.assertEqual(list(response.context["advisors"]), [inactive])

    def test_payment_method_list_keeps_project_scope(self):
        project = Factory.project()
        other = Factory.project()
        mine = Factory.payment_method(project=project, name="Consignación")
        Factory.payment_method(project=other, name="Consignación")
        response = self.client.get(
            reverse("finance:payment_method_list", kwargs={"project_id": project.pk}),
            {"q": "consig"},
        )
        self.assertEqual(list(response.context["methods"]), [mine])


class SaleAddendumScheduleTests(BaseAppTestCase):
    """Actas de adicional: sus cuotas no se mezclan con las del contrato."""

    def setUp(self):
        from sales.models import SaleAddendum

        self.project = Factory.project(
            name="Proyecto Adicionales",
            payment_grace_days=0,
            mora_rate_monthly=Decimal("3.0000"),
        )
        self.house_type = Factory.house_type(project=self.project, name="Tipo Adicionales")
        self.user = self.make_user(role=RoleCode.TESORERIA, username="adicionales_user")
        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=Sale.State.APPROVED,
            contract_number=950,
        )
        self.plan = PaymentPlan.objects.create(
            sale=self.sale,
            project=self.project,
            price_total=Decimal("3000.00"),
            financed_amount=Decimal("3000.00"),
            finance_rate_monthly=Decimal("0.0000"),
        )
        self.contract_item = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            n=1,
            numero_cuota=1,
            fecha=date(2026, 3, 1),
            concepto="FN",
            valor_total=Decimal("3000.00"),
            capital=Decimal("3000.00"),
            interes=Decimal("0.00"),
            saldo=Decimal("0.00"),
        )
        self.addendum = SaleAddendum.objects.create(
            sale=self.sale,
            date=date(2025, 12, 1),
            description="Piscina",
            total_value=Decimal("1000.00"),
            status=SaleAddendum.Status.SIGNED,
        )
        # Vence antes que la cuota del contrato a propósito.
        self.addendum_item = PaymentSchedule.objects.create(
            payment_plan=self.plan,
            addendum=self.addendum,
            n=2,
            numero_cuota=1,
            fecha=date(2026, 1, 1),
            concepto="AD",
            valor_total=Decimal("1000.00"),
            capital=Decimal("1000.00"),
            interes=Decimal("0.00"),
            saldo=Decimal("0.00"),
        )

    def test_addendum_numbers_are_consecutive_per_sale(self):
        from sales.models import SaleAddendum

        second = SaleAddendum.objects.create(sale=self.sale, date=date(2026, 1, 5))
        other_sale = Factory.sale(project=self.project, house_type=self.house_type)
        first_other = SaleAddendum.objects.create(sale=other_sale, date=date(2026, 1, 5))

        self.assertEqual(self.addendum.number, 1)
        self.assertEqual(second.number, 2)
        self.assertEqual(first_other.number, 1)

    def test_plan_splits_contract_and_addendum_items(self):
        self.assertEqual(list(self.plan.contract_items()), [self.contract_item])
        self.assertEqual(list(self.plan.addendum_items()), [self.addendum_item])

    def test_contract_receipt_does_not_touch_addendum_installments(self):
        receipt = Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            amount="500.00",
            date_paid_value=date(2026, 2, 1),
        )
        receipt.apply_to_schedule()

        self.assertFalse(
            PaymentApplication.objects.filter(schedule_item=self.addendum_item).exists()
        )
        self.assertEqual(self.contract_item.paid_capital, Decimal("500.00"))

    def test_addendum_receipt_applies_mora_and_capital_only_to_its_installments(self):
        receipt = Factory.receipt(
            sale=self.sale,
            addendum=self.addendum,
            created_by=self.user,
            amount="1100.00",
            date_paid_value=date(2026, 1, 31),
        )
        receipt.apply_to_schedule()

        self.assertEqual(self.addendum_item.paid_mora, Decimal("30.00"))
        self.assertEqual(self.addendum_item.paid_capital, Decimal("1000.00"))
        self.assertEqual(self.addendum_item.paid_interes, Decimal("0"))
        self.assertFalse(
            PaymentApplication.objects.filter(schedule_item=self.contract_item).exists()
        )
        receipt.refresh_from_db()
        self.assertEqual(receipt.surplus, Decimal("70.00"))

    def test_addendum_receipts_do_not_count_for_commissions(self):
        from finance.views import _compute_sale_liquidation_snapshot

        Factory.receipt(
            sale=self.sale,
            addendum=self.addendum,
            created_by=self.user,
            amount="1000.00",
        )
        Factory.receipt(sale=self.sale, created_by=self.user, amount="200.00")

        snapshot = _compute_sale_liquidation_snapshot(self.sale)

        self.assertEqual(snapshot["sale_total_value"], Decimal("3000.00"))
        self.assertEqual(snapshot["total_paid"], Decimal("200.00"))

    def test_treasury_pending_capital_ignores_addendum(self):
        from finance.api_views import _pending_capital_for_sale

        pending, items = _pending_capital_for_sale(self.sale)

        self.assertEqual(pending, Decimal("3000.00"))
        self.assertEqual(items, [self.contract_item])


class SaleAddendumReceiptDestinationTests(BaseAppTestCase):
    """Recibos y solicitudes de tesorería con destino: contrato o acta de adicional."""

    def setUp(self):
        from django.core.files.storage import InMemoryStorage

        from sales.models import SaleAddendum

        SaleAddendumScheduleTests.setUp(self)
        self.draft = SaleAddendum.objects.create(
            sale=self.sale,
            date=date(2026, 1, 5),
            description="Pérgola",
            total_value=Decimal("500.00"),
        )
        self.method = Factory.payment_method(project=self.project, name="Transferencia")

        field = PaymentReceipt._meta.get_field("evidence")
        original_storage = field.storage
        field.storage = InMemoryStorage()
        self.addCleanup(setattr, field, "storage", original_storage)

    def _evidence(self, content=b"%PDF-1.4 soporte adicional"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile("soporte.pdf", content, content_type="application/pdf")

    def _request_state(self, external_id, amount, *, addendum=None, payment_date=date(2026, 1, 1)):
        return TreasuryReceiptRequestState.objects.create(
            external_request_id=external_id,
            sale=self.sale,
            addendum=addendum,
            project_name=self.project.name,
            client_name="Cliente Adicional",
            amount_reported=Decimal(amount),
            payment_date=payment_date,
        )

    # ── Formulario de recibo ─────────────────────────────────────

    def test_receipt_form_offers_contract_and_signed_addenda_only(self):
        from finance.forms import CONTRACT_DESTINATION_LABEL, PaymentReceiptForm

        form = PaymentReceiptForm(sale=self.sale)
        field = form.fields["addendum"]
        self.assertEqual(list(field.queryset), [self.addendum])
        self.assertEqual(field.empty_label, CONTRACT_DESTINATION_LABEL)

        other_sale = Factory.sale(project=self.project, house_type=self.house_type)
        self.assertNotIn("addendum", PaymentReceiptForm(sale=other_sale).fields)

    def test_receipt_create_with_addendum_applies_only_to_its_installments(self):
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_create"])
        self.login_as(self.user)

        response = self.client.post(
            reverse("finance:receipt_create", args=[self.sale.pk]),
            {
                "addendum": self.addendum.pk,
                "amount": "1.000",
                "date_paid": "2026-01-01",
                "payment_method": self.method.pk,
                "notes": "",
                "evidence": self._evidence(),
            },
        )

        self.assertRedirects(
            response,
            reverse("finance:receipt_list", args=[self.sale.pk]),
            fetch_redirect_response=False,
        )
        receipt = PaymentReceipt.objects.get(sale=self.sale)
        self.assertEqual(receipt.addendum, self.addendum)
        self.assertEqual(self.addendum_item.paid_capital, Decimal("1000.00"))
        self.assertEqual(self.contract_item.paid_capital, Decimal("0"))

    def test_receipt_create_rejects_draft_addendum(self):
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_create"])
        self.login_as(self.user)

        response = self.client.post(
            reverse("finance:receipt_create", args=[self.sale.pk]),
            {
                "addendum": self.draft.pk,
                "amount": "500",
                "date_paid": "2026-01-01",
                "payment_method": self.method.pk,
                "evidence": self._evidence(b"%PDF-1.4 borrador"),
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn("addendum", response.context["form"].errors)
        self.assertFalse(PaymentReceipt.objects.filter(sale=self.sale).exists())

    def test_receipt_create_preselects_addendum_from_query(self):
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_create"])
        self.login_as(self.user)

        response = self.client.get(
            reverse("finance:receipt_create", args=[self.sale.pk]) + f"?acta={self.addendum.pk}"
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["form"]["addendum"].value(), self.addendum.pk)
        self.assertContains(response, "Destino del pago")

    # ── Solicitudes de tesorería ─────────────────────────────────

    def test_request_form_rejects_addendum_from_other_sale(self):
        from finance.forms import TreasuryReceiptRequestForm

        other_sale = Factory.sale(
            project=self.project, house_type=self.house_type, status=Sale.State.APPROVED
        )
        form = TreasuryReceiptRequestForm(
            data={
                "sale": other_sale.pk,
                "addendum": self.addendum.pk,
                "amount_reported": "1.000",
                "payment_date": "2026-01-01",
            },
            files={"support_evidence": self._evidence()},
        )

        self.assertFalse(form.is_valid())
        self.assertIn("addendum", form.errors)

    def test_request_form_lists_signed_addenda_with_their_contract(self):
        from finance.forms import TreasuryReceiptRequestForm

        choices = TreasuryReceiptRequestForm().addendum_choices()

        self.assertEqual(
            [(c["id"], c["sale_id"]) for c in choices],
            [(str(self.addendum.pk), str(self.sale.pk))],
        )
        self.assertIn("Piscina", choices[0]["label"])

    def test_validation_uses_addendum_pending_capital(self):
        from finance.api_views import _pending_capital_for_sale, _validate_business_rules

        pending, items = _pending_capital_for_sale(self.sale, self.addendum)
        self.assertEqual(pending, Decimal("1000.00"))
        self.assertEqual(items, [self.addendum_item])

        too_much = self._request_state("sol-ad-mucho", "1200.00", addendum=self.addendum)
        alerts = _validate_business_rules(too_much, Decimal("1200.00"), date(2026, 1, 1))
        self.assertEqual([a["code"] for a in alerts], ["VALOR_MAYOR_CAPITAL_PENDIENTE"])
        self.assertIn("acta de adicional No. 1", alerts[0]["message"])

        exact = self._request_state("sol-ad-justo", "1000.00", addendum=self.addendum)
        self.assertEqual(_validate_business_rules(exact, Decimal("1000.00"), date(2026, 1, 1)), [])

    def test_validation_blocks_annulled_addendum(self):
        from finance.api_views import _validate_business_rules, _validation_result_from_alerts
        from sales.models import SaleAddendum

        state = self._request_state("sol-ad-anulada", "1000.00", addendum=self.addendum)
        SaleAddendum.objects.filter(pk=self.addendum.pk).update(status=SaleAddendum.Status.ANNULLED)
        state.refresh_from_db()

        alerts = _validate_business_rules(state, Decimal("1000.00"), date(2026, 1, 1))

        self.assertEqual([a["code"] for a in alerts], ["ACTA_NO_VIGENTE"])
        self.assertEqual(
            _validation_result_from_alerts(alerts),
            TreasuryReceiptRequestState.ValidationResult.BLOQUEO,
        )

    def test_receipt_from_request_keeps_destination(self):
        from types import SimpleNamespace

        from finance.views import _create_receipt_from_request

        state = self._request_state("sol-ad-recibo", "1000.00", addendum=self.addendum)

        receipt, error = _create_receipt_from_request(
            SimpleNamespace(user=self.user), state, str(self.method.pk)
        )

        self.assertEqual(error, "")
        self.assertEqual(receipt.addendum, self.addendum)
        self.assertEqual(self.addendum_item.paid_capital, Decimal("1000.00"))
        self.assertEqual(self.contract_item.paid_capital, Decimal("0"))

    def test_receipt_from_request_refuses_annulled_addendum(self):
        from types import SimpleNamespace

        from finance.views import _create_receipt_from_request
        from sales.models import SaleAddendum

        state = self._request_state("sol-ad-no", "1000.00", addendum=self.addendum)
        SaleAddendum.objects.filter(pk=self.addendum.pk).update(status=SaleAddendum.Status.ANNULLED)
        state.refresh_from_db()

        receipt, error = _create_receipt_from_request(
            SimpleNamespace(user=self.user), state, str(self.method.pk)
        )

        self.assertIsNone(receipt)
        self.assertIn("solo las actas firmadas", error)
        self.assertFalse(PaymentReceipt.objects.filter(sale=self.sale).exists())

    # ── Saldos y pantallas ───────────────────────────────────────

    def _pay_contract_and_addendum(self):
        Factory.receipt(
            sale=self.sale,
            created_by=self.user,
            payment_method=self.method,
            amount="500.00",
            date_paid_value=date(2026, 1, 1),
        ).apply_to_schedule()
        Factory.receipt(
            sale=self.sale,
            addendum=self.addendum,
            created_by=self.user,
            payment_method=self.method,
            amount="1000.00",
            date_paid_value=date(2026, 1, 1),
        ).apply_to_schedule()

    def test_sale_balance_splits_contract_and_signed_addenda(self):
        from finance.balances import sale_balance

        self._pay_contract_and_addendum()

        balance = sale_balance(self.sale, Decimal("3000.00"))

        self.assertTrue(balance["has_addenda"])
        self.assertEqual(
            [r["addendum"] for r in balance["addenda"]["rows"]], [self.addendum]
        )  # el borrador no cuenta
        self.assertEqual(balance["contract"]["paid"], Decimal("500.00"))
        self.assertEqual(balance["contract"]["pending"], Decimal("2500.00"))
        self.assertEqual(balance["addenda"]["paid"], Decimal("1000.00"))
        self.assertEqual(balance["addenda"]["pending"], Decimal("0.00"))
        self.assertEqual(balance["total"]["value"], Decimal("4000.00"))
        self.assertEqual(balance["total"]["paid"], Decimal("1500.00"))
        self.assertEqual(balance["total"]["pending"], Decimal("2500.00"))

    def test_receipt_list_shows_destination_and_breakdown(self):
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_list"])
        self.login_as(self.user)
        self._pay_contract_and_addendum()

        response = self.client.get(reverse("finance:receipt_list", args=[self.sale.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Resumen de cartera")
        self.assertContains(response, "Cuotas del adicional No. 1")
        self.assertContains(response, "Adicional No. 1")
        self.assertEqual(response.context["balance"]["total"]["paid"], Decimal("1500.00"))

    def test_account_statement_pdf_renders_with_addenda(self):
        self.grant_permissions(RoleCode.TESORERIA, ["finance:account_statement_pdf"])
        self.login_as(self.user)
        self._pay_contract_and_addendum()

        response = self.client.get(reverse("finance:account_statement_pdf", args=[self.sale.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_portal_shows_contract_addenda_and_total(self):
        from portal.helpers import SESSION_KEY, sale_summary

        self.sale.final_price = Decimal("3000.00")
        self.sale.save(update_fields=["final_price"])
        self.sale.parties.add(
            ContractParty.objects.create(full_name="Clara Ruiz", document_number="7070")
        )
        self._pay_contract_and_addendum()

        summary = sale_summary(self.sale)
        self.assertEqual(summary["totals"]["value"], Decimal("4000.00"))
        self.assertEqual(summary["totals"]["paid"], Decimal("1500.00"))
        self.assertEqual(summary["totals"]["pending"], Decimal("2500.00"))
        self.assertEqual(summary["total_paid"], Decimal("500.00"))

        session = self.client.session
        session[SESSION_KEY] = "7070"
        session.save()
        response = self.client.get(reverse("portal:payments", args=[self.sale.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Contrato y adicionales")
        self.assertContains(response, "Adicional No. 1")

    def test_portal_next_installment_includes_addenda(self):
        from portal.helpers import sale_summary

        self.assertEqual(sale_summary(self.sale)["next_installment"], self.addendum_item)


@override_settings(TESORERIA_API_TOKEN="test-token")
class SaleAddendumTreasuryAPITests(BaseAppTestCase):
    """La API de n8n acepta el acta de adicional como destino de la solicitud."""

    def setUp(self):
        from sales.models import SaleAddendum

        SaleAddendumScheduleTests.setUp(self)
        self.client.defaults["HTTP_AUTHORIZATION"] = "Bearer test-token"
        self.method = Factory.payment_method(project=self.project, name="Transferencia")
        self.draft = SaleAddendum.objects.create(
            sale=self.sale, date=date(2026, 1, 5), description="Pérgola", total_value=Decimal("500.00")
        )

    def _create(self, **extra):
        payload = {
            "sale_id": str(self.sale.pk),
            "valor": 1000,
            "fecha_pago": "2026-01-01",
            "cliente": "Cliente API",
            **extra,
        }
        return self.client.post(
            "/api/tesoreria/solicitudes", data=json.dumps(payload), content_type="application/json"
        )

    def test_request_with_acta_numero_generates_addendum_receipt(self):
        created = self._create(id="sol-api-ad", acta_numero=1)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["destino"], "adicional")
        self.assertEqual(created.json()["acta_numero"], 1)

        validated = self.client.post(
            "/api/tesoreria/solicitudes/sol-api-ad/validar",
            data='{"fecha_pago":"2026-01-01","valor":1000}',
            content_type="application/json",
        )
        self.assertEqual(validated.json()["resultado"], "sin_alertas")

        generated = self.client.post(
            "/api/tesoreria/solicitudes/sol-api-ad/generar-recibo",
            data=json.dumps({"form_token": validated.json()["form_token"], "forma_pago": self.method.pk}),
            content_type="application/json",
        )

        self.assertEqual(generated.status_code, 200)
        self.assertEqual(generated.json()["destino"], "adicional")
        receipt = PaymentReceipt.objects.get(pk=generated.json()["id"])
        self.assertEqual(receipt.addendum, self.addendum)
        self.assertEqual(self.addendum_item.paid_capital, Decimal("1000.00"))
        self.assertEqual(self.contract_item.paid_capital, Decimal("0"))

    def test_request_without_acta_goes_to_contract(self):
        created = self._create(id="sol-api-contrato")

        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.json()["destino"], "contrato")
        state = TreasuryReceiptRequestState.objects.get(external_request_id="sol-api-contrato")
        self.assertIsNone(state.addendum)

    def test_request_rejects_unsigned_or_unknown_acta(self):
        self.assertEqual(self._create(id="sol-borrador", acta_numero=2).status_code, 409)
        self.assertEqual(self._create(id="sol-inexistente", acta_numero=9).status_code, 400)
        self.assertEqual(self._create(id="sol-id-malo", acta_id="abc").status_code, 400)
        self.assertFalse(
            TreasuryReceiptRequestState.objects.filter(
                external_request_id__in=["sol-borrador", "sol-inexistente", "sol-id-malo"]
            ).exists()
        )

    def test_pending_requests_report_destination(self):
        self._create(id="sol-pend-ad", acta_id=self.addendum.pk)

        items = self.client.get("/api/tesoreria/solicitudes/pendientes").json()["items"]

        item = next(i for i in items if i["id"] == "sol-pend-ad")
        self.assertEqual(item["destino"], "adicional")
        self.assertEqual(item["acta_id"], self.addendum.pk)


class FinanceCatalogInactiveToggleTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.ADMIN, username="fin_inactivos")
        self.login_as(self.user)
        self.grant_permissions(RoleCode.ADMIN, ["finance:payment_method_list"])

    def test_payment_methods_hide_inactive_unless_toggled(self):
        project = Factory.project()
        active = Factory.payment_method(project=project, name="Transferencia")
        inactive = Factory.payment_method(project=project, name="Cheque", is_active=False)
        url = reverse("finance:payment_method_list", kwargs={"project_id": project.pk})

        response = self.client.get(url)
        self.assertEqual(list(response.context["methods"]), [active])
        self.assertEqual(response.context["hidden_inactive"], 1)

        response = self.client.get(url, {"inactivos": "1"})
        self.assertCountEqual(response.context["methods"], [active, inactive])
