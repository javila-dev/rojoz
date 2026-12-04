"""Bandeja de solicitudes de recibo: aprobar, rechazar y eliminar."""
from datetime import date
from decimal import Decimal
import json

from django.urls import reverse

from finance.models import PaymentReceipt, TreasuryReceiptRequestState
from sales.models import PaymentPlan, PaymentSchedule, Sale
from users.models import RoleCode
from tests.base import BaseAppTestCase
from tests.factories import Factory


ACTION_KEYS = [
    "finance:receipt_request_list",
    "finance:receipt_request_detail",
    "finance:receipt_request_validate_action",
    "finance:receipt_request_generate_action",
    "finance:receipt_request_mark_manual_action",
    "finance:receipt_request_approve_action",
    "finance:receipt_request_reject_action",
    "finance:receipt_request_delete",
]

Status = TreasuryReceiptRequestState.Status


class ReceiptRequestActionTests(BaseAppTestCase):
    def setUp(self):
        self.user = self.make_user(role=RoleCode.TESORERIA, username="teso_actions")
        self.login_as(self.user)
        self.grant_permissions(RoleCode.TESORERIA, ACTION_KEYS)
        self.project = Factory.project(name="Proyecto Acciones")
        house = Factory.house_type(project=self.project)
        self.sale = Factory.sale(
            project=self.project,
            house_type=house,
            status=Sale.State.APPROVED,
            contract_number=8100,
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

    def _request(self, ext_id="sol-acc", **kwargs):
        defaults = {
            "external_request_id": ext_id,
            "sale": self.sale,
            "project_name": self.project.name,
            "client_name": "Cliente Acciones",
            "amount_reported": Decimal("250000.00"),
            "payment_date": date(2026, 1, 15),
            "created_by": self.user,
        }
        defaults.update(kwargs)
        return TreasuryReceiptRequestState.objects.create(**defaults)

    def _url(self, name, item):
        return reverse(f"finance:{name}", args=[item.external_request_id])

    # ── Eliminar ────────────────────────────────────────────────────────

    def test_delete_pending_request_with_post(self):
        item = self._request()
        response = self.client.post(self._url("receipt_request_delete", item))
        self.assertRedirects(response, reverse("finance:receipt_request_list"))
        self.assertFalse(TreasuryReceiptRequestState.objects.filter(pk=item.pk).exists())

    def test_delete_with_get_does_not_delete(self):
        item = self._request()
        response = self.client.get(self._url("receipt_request_delete", item))
        self.assertRedirects(response, self._url("receipt_request_detail", item))
        self.assertTrue(TreasuryReceiptRequestState.objects.filter(pk=item.pk).exists())

    def test_delete_rejected_and_blocked_requests(self):
        rejected = self._request("sol-rej", status=Status.REJECTED)
        blocked = self._request("sol-blk", status=Status.BLOCKED)
        self.client.post(self._url("receipt_request_delete", rejected))
        self.client.post(self._url("receipt_request_delete", blocked))
        self.assertFalse(
            TreasuryReceiptRequestState.objects.filter(pk__in=[rejected.pk, blocked.pk]).exists()
        )

    def test_delete_is_blocked_when_request_generated_a_receipt(self):
        receipt = Factory.receipt(
            sale=self.sale, created_by=self.user, payment_method=self.method, amount="250000.00"
        )
        item = self._request(status=Status.RECEIPT_CREATED, linked_receipt=receipt)

        response = self.client.post(self._url("receipt_request_delete", item), follow=True)

        self.assertTrue(TreasuryReceiptRequestState.objects.filter(pk=item.pk).exists())
        self.assertTrue(PaymentReceipt.objects.filter(pk=receipt.pk).exists())
        self.assertContains(response, f"ya generó el recibo #{receipt.pk}")

    def test_delete_is_blocked_for_receipt_created_without_link(self):
        item = self._request(status=Status.RECEIPT_CREATED)
        self.client.post(self._url("receipt_request_delete", item))
        self.assertTrue(TreasuryReceiptRequestState.objects.filter(pk=item.pk).exists())

    def test_delete_requires_permission(self):
        asesor = self.make_user(role=RoleCode.ASESOR, username="asesor_sin_borrar")
        self.grant_permissions(
            RoleCode.ASESOR,
            ["finance:receipt_request_list", "finance:receipt_request_detail"],
        )
        self.login_as(asesor)
        item = self._request()

        response = self.client.post(self._url("receipt_request_delete", item))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(TreasuryReceiptRequestState.objects.filter(pk=item.pk).exists())
        # Tampoco ve los botones de acción en la bandeja.
        page = self.client.get(reverse("finance:receipt_request_list"))
        self.assertNotContains(page, 'data-action="delete"')
        self.assertNotContains(page, 'data-action="approve"')

    def test_delete_returns_to_safe_next_only(self):
        item = self._request("sol-next-1")
        list_url = reverse("finance:receipt_request_list") + "?status=PENDING"
        response = self.client.post(self._url("receipt_request_delete", item), {"next": list_url})
        self.assertRedirects(response, list_url)

        other = self._request("sol-next-2")
        response = self.client.post(
            self._url("receipt_request_delete", other), {"next": "https://evil.example/"}
        )
        self.assertRedirects(response, reverse("finance:receipt_request_list"))

    # ── Aprobar ─────────────────────────────────────────────────────────

    def test_approve_pending_without_alerts_generates_receipt(self):
        item = self._request()
        response = self.client.post(
            self._url("receipt_request_approve_action", item),
            {"payment_method_id": self.method.pk},
        )
        self.assertRedirects(response, self._url("receipt_request_detail", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.RECEIPT_CREATED)
        self.assertIsNotNone(item.linked_receipt_id)
        self.assertEqual(item.linked_receipt.amount, Decimal("250000.00"))
        self.assertEqual(item.linked_receipt.payment_method, self.method)
        # Con recibo ya no se puede eliminar.
        self.assertFalse(item.can_delete)

    def test_approve_with_alerts_stops_in_manual_review_then_approves(self):
        # Pagar todo el contrato toca más de dos cuotas futuras: alerta manual.
        item = self._request(amount_reported=Decimal("1000000.00"))
        url = self._url("receipt_request_approve_action", item)

        self.client.post(url)
        item.refresh_from_db()
        self.assertEqual(item.status, Status.REQUIRES_MANUAL)
        self.assertFalse(PaymentReceipt.objects.filter(sale=self.sale).exists())

        self.client.post(url)
        item.refresh_from_db()
        self.assertEqual(item.status, Status.RECEIPT_CREATED)
        self.assertEqual(PaymentReceipt.objects.filter(sale=self.sale).count(), 1)

    def test_approve_blocked_by_business_rules_creates_nothing(self):
        item = self._request(amount_reported=Decimal("2000000.00"))
        self.client.post(self._url("receipt_request_approve_action", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.BLOCKED)
        self.assertFalse(PaymentReceipt.objects.exists())

        # Una bloqueada no se aprueba de nuevo sin corregir el valor.
        self.client.post(self._url("receipt_request_approve_action", item))
        self.assertFalse(PaymentReceipt.objects.exists())

    def test_approve_twice_does_not_duplicate_receipt(self):
        item = self._request()
        url = self._url("receipt_request_approve_action", item)
        self.client.post(url)
        self.client.post(url)
        self.assertEqual(PaymentReceipt.objects.filter(sale=self.sale).count(), 1)

    # ── Rechazar ────────────────────────────────────────────────────────

    def test_reject_marks_request_and_prevents_receipt(self):
        item = self._request()
        # Validada (con token) antes de rechazar: el rechazo debe invalidarla.
        self.client.post(self._url("receipt_request_validate_action", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.VALIDATED)
        token = item.form_token

        response = self.client.post(
            self._url("receipt_request_reject_action", item),
            {"review_reason": "Soporte ilegible"},
        )
        self.assertRedirects(response, self._url("receipt_request_detail", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.REJECTED)
        self.assertEqual(item.review_reason, "Soporte ilegible")
        self.assertEqual(item.form_token, "")

        self.client.post(self._url("receipt_request_approve_action", item))
        self.client.post(self._url("receipt_request_generate_action", item), {"form_token": token})
        self.assertFalse(PaymentReceipt.objects.exists())
        item.refresh_from_db()
        self.assertEqual(item.status, Status.REJECTED)

    def test_rejected_request_is_not_open_in_counters(self):
        self._request("sol-open")
        self._request("sol-closed", status=Status.REJECTED)
        response = self.client.get(reverse("finance:receipt_request_list"))
        self.assertEqual(response.context["status_counts"]["REJECTED"], 1)
        self.assertEqual(
            TreasuryReceiptRequestState.objects.exclude(
                status__in=TreasuryReceiptRequestState.CLOSED_STATUSES
            ).count(),
            1,
        )

    def test_cannot_reject_request_with_receipt(self):
        item = self._request(status=Status.RECEIPT_CREATED)
        self.client.post(self._url("receipt_request_reject_action", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.RECEIPT_CREATED)

    # ── Flujo anterior intacto ──────────────────────────────────────────

    def test_validate_then_generate_still_works(self):
        item = self._request()
        self.client.post(self._url("receipt_request_validate_action", item))
        item.refresh_from_db()
        self.assertEqual(item.status, Status.VALIDATED)
        self.client.post(
            self._url("receipt_request_generate_action", item), {"form_token": item.form_token}
        )
        item.refresh_from_db()
        self.assertEqual(item.status, Status.RECEIPT_CREATED)
        self.assertIsNotNone(item.linked_receipt_id)

    def test_list_and_detail_show_actions_by_state(self):
        self._request("sol-pend")
        self._request("sol-done", status=Status.RECEIPT_CREATED)
        response = self.client.get(reverse("finance:receipt_request_list"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        # Solo la pendiente ofrece aprobar / rechazar / eliminar.
        self.assertEqual(content.count('data-action="approve"'), 1)
        self.assertEqual(content.count('data-action="reject"'), 1)
        self.assertEqual(content.count('data-action="delete"'), 1)
        self.assertIn("payment-methods-data", content)

        pending = TreasuryReceiptRequestState.objects.get(external_request_id="sol-pend")
        detail = self.client.get(self._url("receipt_request_detail", pending))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, 'data-action="delete"')


class ReceiptRequestPermissionMigrationTests(BaseAppTestCase):
    def test_new_actions_follow_generate_permission(self):
        import importlib

        from django.apps import apps as django_apps

        from users.models import RolePermission

        migration = importlib.import_module("users.migrations.0014_grant_receipt_request_actions")
        self.grant_permissions(RoleCode.TESORERIA, ["finance:receipt_request_generate_action"])
        self.grant_permissions(RoleCode.ASESOR, ["finance:receipt_request_list"])

        migration.grant_receipt_request_actions(django_apps, None)

        granted = set(
            RolePermission.objects.filter(
                permission_key="finance:receipt_request_delete", allowed=True
            ).values_list("role_code", flat=True)
        )
        self.assertEqual(granted, {RoleCode.TESORERIA})
