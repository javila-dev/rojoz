from decimal import Decimal
import json
from unittest.mock import MagicMock, patch
from urllib.error import URLError

from django.urls import reverse

from inventory.models import FinishCategory, FinishOption, HouseTypeCategory, HouseTypeFinish
from sales.models import ContractParty, PaymentPlan, PaymentSchedule, Sale, SaleLog
from users.models import RoleCode
from users.models import IntegrationSettings
from tests.base import BaseAppTestCase
from tests.factories import Factory


class SalesFlowTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Sur")
        self.house_type = Factory.house_type(project=self.project, name="Tipo B")
        self.user = self.make_user(role=RoleCode.DIRECTOR, username="comercial")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.DIRECTOR,
            [
                "sales:contract_approve",
                "sales:contract_party_list",
                "sales:sale_flow_finishes",
                "sales:sale_flow_third_party_search",
                "sales:sale_flow_payment_preview",
                "sales:sale_flow_payment_confirm",
                "sales:contract_detail",
            ],
        )
        IntegrationSettings.objects.create(
            projects_api_url="https://api.example.com",
            projects_api_key="token-test",
        )

    def _create_sale(self, status=Sale.State.PENDING, contract_number=10):
        return Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=status,
            contract_number=contract_number,
        )

    def test_contract_approve_changes_status_and_creates_log(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=11)

        response = self.client.post(
            reverse("sales:contract_approve", kwargs={"pk": sale.id})
        )
        self.assertEqual(response.status_code, 302)

        sale.refresh_from_db()
        self.assertEqual(sale.status, Sale.State.APPROVED)
        self.assertTrue(
            SaleLog.objects.filter(sale=sale, action=SaleLog.Action.APPROVED).exists()
        )

    def test_contract_approve_rejects_get_method(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=12)
        response = self.client.get(
            reverse("sales:contract_approve", kwargs={"pk": sale.id})
        )
        self.assertEqual(response.status_code, 405)

    def _mock_adjudicaciones_api(self, mock_urlopen, total=40):
        """Simula la API externa paginada que ignora el parámetro search."""
        from urllib.parse import parse_qs, urlparse

        items = [
            {
                "id": f"ADJ-{n:03d}",
                "inmueble_id": f"INM-{n:03d}",
                "inmueble": {"id_inmueble": f"INM-{n:03d}"},
                "titulares": [{"nombre": f"TITULAR {n:03d}"}],
                "estado": "ACTIVA",
                "fecha": "2026-01-01",
            }
            for n in range(1, total + 1)
        ]

        def mocked_call(req, timeout=30):
            query = parse_qs(urlparse(req.full_url).query)
            page = int(query.get("page", ["1"])[0])
            page_size = int(query.get("page_size", ["15"])[0])
            total_pages = -(-len(items) // page_size)
            start = (page - 1) * page_size
            response = MagicMock()
            response.read.return_value = json.dumps(
                {
                    "adjudicaciones": items[start:start + page_size],
                    "pagination": {
                        "page": page,
                        "page_size": page_size,
                        "total_pages": total_pages,
                        "total_records": len(items),
                    },
                }
            ).encode("utf-8")
            cm = MagicMock()
            cm.__enter__.return_value = response
            cm.__exit__.return_value = False
            return cm

        mock_urlopen.side_effect = mocked_call

    @patch("sales.views.urlopen")
    def test_sale_flow_lots_search_covers_all_pages(self, mock_urlopen):
        self.grant_permissions(RoleCode.DIRECTOR, ["sales:sale_flow_lots"])
        self._mock_adjudicaciones_api(mock_urlopen, total=40)
        url = reverse("sales:sale_flow_lots", kwargs={"project_id": self.project.id})

        # Sin búsqueda solo se ve la primera página de la API.
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        ids = [a["id"] for a in response.context["adjudicaciones"]]
        self.assertNotIn("ADJ-037", ids)

        # Un registro de la última página aparece al buscarlo.
        response = self.client.get(url, {"search": "adj-037"})
        self.assertEqual(response.status_code, 200)
        ids = [a["id"] for a in response.context["adjudicaciones"]]
        self.assertEqual(ids, ["ADJ-037"])
        self.assertEqual(response.context["pagination"]["total_records"], 1)

        # Limpiar la búsqueda vuelve al listado completo paginado por la API.
        response = self.client.get(url, {"search": ""})
        self.assertEqual(response.context["pagination"]["total_records"], 40)
        self.assertEqual(len(response.context["adjudicaciones"]), 15)

    @patch("sales.views.urlopen")
    def test_sale_flow_lots_search_paginates_filtered_results(self, mock_urlopen):
        self.grant_permissions(RoleCode.DIRECTOR, ["sales:sale_flow_lots"])
        self._mock_adjudicaciones_api(mock_urlopen, total=40)
        url = reverse("sales:sale_flow_lots", kwargs={"project_id": self.project.id})

        # "TITULAR 0" coincide con los 40 registros: 3 páginas de 15.
        response = self.client.get(url, {"search": "titular 0", "page_size": "15"})
        pagination = response.context["pagination"]
        self.assertEqual(pagination["total_records"], 40)
        self.assertEqual(pagination["total_pages"], 3)
        self.assertEqual(len(response.context["adjudicaciones"]), 15)
        next_link = response.context["pagination_links"]["next"]
        self.assertIn("search=titular+0", next_link)
        self.assertIn("page=2", next_link)

        response = self.client.get(url, {"search": "titular 0", "page_size": "15", "page": "3"})
        ids = [a["id"] for a in response.context["adjudicaciones"]]
        self.assertEqual(ids, [f"ADJ-{n:03d}" for n in range(31, 41)])
        self.assertIn("prev", response.context["pagination_links"])
        self.assertNotIn("next", response.context["pagination_links"])

    def test_sale_flow_payment_preview_requires_house_type_in_session(self):
        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_preview",
                kwargs={"project_id": self.project.id, "adjudicacion_id": "ADJ-1"},
            ),
            data=json.dumps({"payment_parameters": {}}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("No hay tipo de casa seleccionado", response.json()["error"])

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_preview_success(self, mock_urlopen):
        session = self.client.session
        session[f"sale_flow:{self.project.id}:ADJ-2"] = {
            "house_type_id": str(self.house_type.id),
            "finish_option_ids": [],
            "discount_amount": 0,
        }
        session.save()

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"resumen": {"meses_cuota_inicial": 3, "meses_financiacion": 12}}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_preview",
                kwargs={"project_id": self.project.id, "adjudicacion_id": "ADJ-2"},
            ),
            data=json.dumps(
                {
                    "payment_parameters": {"initial_amount": 10000000},
                    "semantic_schedule": {"initial": "3 cuotas"},
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("resumen", response.json())

    @patch("sales.views.urlopen", side_effect=URLError("upstream down"))
    def test_sale_flow_payment_preview_handles_webhook_error(self, _mock_urlopen):
        session = self.client.session
        session[f"sale_flow:{self.project.id}:ADJ-3"] = {
            "house_type_id": str(self.house_type.id),
            "finish_option_ids": [],
            "discount_amount": 0,
        }
        session.save()

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_preview",
                kwargs={"project_id": self.project.id, "adjudicacion_id": "ADJ-3"},
            ),
            data=json.dumps({"payment_parameters": {}}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 502)
        self.assertIn("No se pudo generar la previsualización", response.json()["error"])

    def _set_confirm_session(
        self,
        adjudicacion_id="ADJ-CONFIRM",
        *,
        preview_payload=None,
        payment_parameters=None,
        edit_sale_id=None,
    ):
        if preview_payload is None:
            preview_payload = {
                "resumen": {
                    "meses_cuota_inicial": 3,
                    "meses_financiacion": 12,
                },
                "items": [
                    {
                        "n": 1,
                        "numero_cuota": 1,
                        "fecha": "2026-03-01",
                        "concepto": "CI",
                        "valor_total": "10000000.00",
                        "capital": "10000000.00",
                        "interes": "0.00",
                        "saldo": "380000000.00",
                    }
                ],
            }
        if payment_parameters is None:
            payment_parameters = {
                "initial_amount": "10000000.00",
                "finance_amount": "380000000.00",
            }

        session = self.client.session
        data = {
            "house_type_id": str(self.house_type.id),
            "finish_option_ids": [],
            "titular_ids": [],
            "payment_parameters": payment_parameters,
            "semantic_schedule": {},
            "preview_payload": preview_payload,
            "discount_amount": 0,
        }
        if edit_sale_id:
            data["edit_sale_id"] = str(edit_sale_id)
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"] = data
        session.save()
        return adjudicacion_id

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_creates_sale_plan_and_schedule(self, mock_urlopen):
        adjudicacion_id = self._set_confirm_session("ADJ-CREATE")
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {
                            "id_inmueble": "INM-API-1",
                            "lote": "12",
                            "manzana": "B",
                            "matricula": "123-ABC",
                        },
                        "titulares": [],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 302)
        sale = Sale.objects.filter(project=self.project, adjudicacion_id=adjudicacion_id).first()
        self.assertIsNotNone(sale)
        self.assertEqual(sale.status, Sale.State.PENDING)
        plan = PaymentPlan.objects.filter(sale=sale).first()
        self.assertIsNotNone(plan)
        self.assertEqual(PaymentSchedule.objects.filter(payment_plan=plan).count(), 1)

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_normalizes_parties_from_adjudicacion(self, mock_urlopen):
        adjudicacion_id = self._set_confirm_session("ADJ-NORM")
        session = self.client.session
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"]["titular_ids"] = ["12.345-678,9"]
        session.save()

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {"id_inmueble": "INM-API-2"},
                        "titulares": [
                            {
                                "id": "12.345-678,9",
                                "tipo_documento": "13",
                                "nombre_completo": "JUAN-PEREZ, 123",
                                "nombres": "JUAN-123",
                                "apellidos": "PEREZ, 456",
                                "telefono": "(604) 444-55-66",
                                "celular": "300-123-45-67",
                                "celular2": "301.555.22.11",
                            }
                        ],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 302)
        sale = Sale.objects.filter(project=self.project, adjudicacion_id=adjudicacion_id).first()
        self.assertIsNotNone(sale)
        self.assertEqual(sale.parties.count(), 1)
        party = sale.parties.first()
        self.assertEqual(party.document_number, "123456789")
        self.assertEqual(party.full_name, "JUAN PEREZ")
        self.assertEqual(party.first_names, "JUAN")
        self.assertEqual(party.last_names, "PEREZ")
        self.assertEqual(party.mobile, "3001234567")
        self.assertEqual(party.mobile_alt, "3015552211")

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_adds_external_party_from_andina(self, mock_urlopen):
        adjudicacion_id = self._set_confirm_session("ADJ-EXT")
        session = self.client.session
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"]["titular_ids"] = []
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"]["external_party_ids"] = ["98.765.432-1"]
        session.save()

        def mocked_call(req, timeout=30):
            response = MagicMock()
            if "/api/adjudicaciones" in req.full_url:
                response.read.return_value = json.dumps(
                    {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {"id_inmueble": "INM-EXT"}, "titulares": []}]}
                ).encode("utf-8")
            elif "/api/terceros" in req.full_url:
                response.read.return_value = json.dumps(
                    {
                        "tercero": {
                            "id": "98.765.432-1",
                            "tipo_documento": "13",
                            "nombre_completo": "CARLOS-EXTERNO, 999",
                            "nombres": "CARLOS-555",
                            "apellidos": "EXTERNO, 999",
                            "celular": "310-000-11-22",
                            "email": "externo@example.com",
                            "ciudad": "Monteria",
                            "sagrilaft": {"declara_renta": True},
                        }
                    }
                ).encode("utf-8")
            else:
                response.read.return_value = json.dumps({}).encode("utf-8")
            cm = MagicMock()
            cm.__enter__.return_value = response
            cm.__exit__.return_value = False
            return cm

        mock_urlopen.side_effect = mocked_call

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 302)
        sale = Sale.objects.filter(project=self.project, adjudicacion_id=adjudicacion_id).first()
        self.assertIsNotNone(sale)
        self.assertEqual(sale.parties.count(), 1)
        party = sale.parties.first()
        self.assertEqual(party.document_number, "987654321")
        self.assertEqual(party.full_name, "CARLOS EXTERNO")
        self.assertEqual(party.mobile, "3100001122")

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_reconciles_titular_ids_without_moving_to_external(self, mock_urlopen):
        adjudicacion_id = "ADJ-RECON"
        session = self.client.session
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"] = {
            "house_type_id": str(self.house_type.id),
            "finish_option_ids": [],
            "titular_ids": ["123456789"],
            "external_parties": [],
            "external_party_ids": [],
            "payment_parameters": {},
            "semantic_schedule": {},
            "preview_payload": None,
            "discount_amount": 0,
        }
        session.save()

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {"id_inmueble": "INM-RECON"},
                        "titulares": [
                            {
                                "id": "12.345-678,9",
                                "nombre_completo": "Titular Uno",
                            }
                        ],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.get(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn("12.345-678,9", response.context["selected_titular_ids"])
        self.assertEqual(response.context["selected_external_parties"], [])

        session = self.client.session
        state = session[f"sale_flow:{self.project.id}:{adjudicacion_id}"]
        self.assertEqual(state.get("titular_ids"), ["12.345-678,9"])
        self.assertEqual(state.get("external_party_ids"), [])

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_validates_discount_using_house_type_limit(self, mock_urlopen):
        self.project.max_discount_percent = 50
        self.project.save(update_fields=["max_discount_percent"])
        self.house_type.max_discount_percent = 1
        self.house_type.save(update_fields=["max_discount_percent"])
        adjudicacion_id = "ADJ-DISC-HOUSE-TYPE"

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {"id_inmueble": "INM-DISC-1"},
                        "titulares": [{"id": "111"}],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
            data={
                "house_type": str(self.house_type.id),
                "titulares": ["111"],
                "discount_amount": "8.000.000",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "El descuento supera el máximo permitido (1.00%).")

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_ignores_project_discount_limit(self, mock_urlopen):
        self.project.max_discount_percent = 1
        self.project.save(update_fields=["max_discount_percent"])
        self.house_type.max_discount_percent = 10
        self.house_type.save(update_fields=["max_discount_percent"])
        adjudicacion_id = "ADJ-DISC-PROJECT-IGNORED"

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {"id_inmueble": "INM-DISC-2"},
                        "titulares": [{"id": "111"}],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
            data={
                "house_type": str(self.house_type.id),
                "titulares": ["111"],
                "discount_amount": "8.000.000",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            reverse(
                "sales:sale_flow_payment",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
        )

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_validates_required_categories_by_house_type(self, mock_urlopen):
        category = FinishCategory.objects.create(
            project=self.project,
            name="Pisos",
            order=1,
            is_active=True,
        )
        option = FinishOption.objects.create(
            category=category,
            name="Porcelanato",
            price="1800000",
            unit="m2",
            is_active=True,
        )
        HouseTypeCategory.objects.create(
            house_type=self.house_type, category=category, mode=HouseTypeCategory.Mode.REQUIRED
        )
        HouseTypeFinish.objects.create(house_type=self.house_type, option=option)
        adjudicacion_id = "ADJ-REQ-CAT"

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "adjudicaciones": [
                    {
                        "id": adjudicacion_id,
                        "inmueble": {"id_inmueble": "INM-REQ-CAT"},
                        "titulares": [{"id": "111"}],
                    }
                ]
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        missing_response = self.client.post(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
            data={
                "house_type": str(self.house_type.id),
                "titulares": ["111"],
                "discount_amount": "0",
            },
        )
        self.assertEqual(missing_response.status_code, 200)
        self.assertContains(
            missing_response,
            "Debes seleccionar un acabado en las categorías obligatorias: Pisos",
        )

        ok_response = self.client.post(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
            data={
                "house_type": str(self.house_type.id),
                "titulares": ["111"],
                "finish_options": [str(option.id)],
                "discount_amount": "0",
            },
        )
        self.assertEqual(ok_response.status_code, 302)
        self.assertEqual(
            ok_response.url,
            reverse(
                "sales:sale_flow_payment",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
        )

    @patch("sales.views.urlopen")
    def test_sale_flow_third_party_search_returns_results(self, mock_urlopen):
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {
                "pagination": {"page": 1, "page_size": 15, "total_pages": 1, "total_records": 1},
                "terceros": [
                    {
                        "id": "11.222.333-4",
                        "tipo_documento": "13",
                        "nombre_completo": "Maria Tercera",
                        "celular": "3001234567",
                        "email": "maria@example.com",
                        "ciudad": "Medellin",
                    }
                ],
            }
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.get(
            reverse("sales:sale_flow_third_party_search"),
            {"search": "maria"},
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(len(data.get("terceros", [])), 1)
        self.assertEqual(data["terceros"][0]["id"], "112223334")

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_rejects_month_limits(self, mock_urlopen):
        self.project.max_initial_months = 2
        self.project.max_finance_months = 6
        self.project.save(update_fields=["max_initial_months", "max_finance_months"])
        adjudicacion_id = self._set_confirm_session(
            "ADJ-LIMITS",
            preview_payload={
                "resumen": {
                    "meses_cuota_inicial": 3,
                    "meses_financiacion": 12,
                },
                "items": [],
            },
        )
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {}, "titulares": []}]}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("superan el máximo permitido", response.json()["error"])

    def _finishes_post(self, mock_urlopen, adjudicacion_id, finish_option_ids):
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {"id_inmueble": adjudicacion_id}, "titulares": [{"id": "111"}]}]}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response
        return self.client.post(
            reverse(
                "sales:sale_flow_finishes",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            ),
            data={
                "house_type": str(self.house_type.id),
                "titulares": ["111"],
                "finish_options": [str(value) for value in finish_option_ids],
                "discount_amount": "0",
            },
        )

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_keeps_only_options_offered_by_house_type(self, mock_urlopen):
        pisos = FinishCategory.objects.create(project=self.project, name="Pisos", order=1)
        offered = FinishOption.objects.create(category=pisos, name="Porcelanato", price="1800000")
        other = FinishCategory.objects.create(project=self.project, name="Domótica", order=2)
        not_offered = FinishOption.objects.create(category=other, name="Kit", price="3000000")
        HouseTypeFinish.objects.create(house_type=self.house_type, option=offered)

        response = self._finishes_post(mock_urlopen, "ADJ-OFFERED", [offered.id, not_offered.id])

        self.assertEqual(response.status_code, 302)
        state = self.client.session[f"sale_flow:{self.project.id}:ADJ-OFFERED"]
        self.assertEqual(state["finish_option_ids"], [str(offered.id)])

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_allows_one_option_per_category_unless_multiple(self, mock_urlopen):
        pisos = FinishCategory.objects.create(project=self.project, name="Pisos", order=1)
        a = FinishOption.objects.create(category=pisos, name="Cerámica", price="0")
        b = FinishOption.objects.create(category=pisos, name="Porcelanato", price="1800000")
        HouseTypeFinish.objects.bulk_create(
            [HouseTypeFinish(house_type=self.house_type, option=a), HouseTypeFinish(house_type=self.house_type, option=b)]
        )

        response = self._finishes_post(mock_urlopen, "ADJ-SINGLE", [a.id, b.id])
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Solo puedes elegir una opción en: Pisos")

        pisos.allow_multiple = True
        pisos.save(update_fields=["allow_multiple"])
        response = self._finishes_post(mock_urlopen, "ADJ-MULTI", [a.id, b.id])
        self.assertEqual(response.status_code, 302)

    @patch("sales.views.urlopen")
    def test_sale_flow_finishes_hides_category_not_offered_by_house_type(self, mock_urlopen):
        domotica = FinishCategory.objects.create(project=self.project, name="Domótica", order=1)
        kit = FinishOption.objects.create(category=domotica, name="Kit", price="3000000")
        HouseTypeFinish.objects.create(house_type=self.house_type, option=kit)
        HouseTypeCategory.objects.create(
            house_type=self.house_type, category=domotica, mode=HouseTypeCategory.Mode.NOT_OFFERED
        )

        response = self._finishes_post(mock_urlopen, "ADJ-HIDDEN", [kit.id])

        self.assertEqual(response.status_code, 302)
        state = self.client.session[f"sale_flow:{self.project.id}:ADJ-HIDDEN"]
        self.assertEqual(state["finish_option_ids"], [])

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_uses_house_type_finish_price(self, mock_urlopen):
        pisos = FinishCategory.objects.create(project=self.project, name="Pisos", order=1)
        catalog = FinishOption.objects.create(category=pisos, name="Porcelanato", price="1800000")
        cocina = FinishCategory.objects.create(project=self.project, name="Cocina", order=2)
        default_priced = FinishOption.objects.create(category=cocina, name="Mesón cuarzo", price="3500000")
        HouseTypeFinish.objects.create(house_type=self.house_type, option=catalog, price="2500000")
        HouseTypeFinish.objects.create(house_type=self.house_type, option=default_priced)

        adjudicacion_id = self._set_confirm_session("ADJ-HT-PRICE")
        session = self.client.session
        session[f"sale_flow:{self.project.id}:{adjudicacion_id}"]["finish_option_ids"] = [
            str(catalog.id),
            str(default_priced.id),
        ]
        session.save()
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {"id_inmueble": "INM-HT"}, "titulares": []}]}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )

        self.assertEqual(response.status_code, 302)
        sale = Sale.objects.get(project=self.project, adjudicacion_id=adjudicacion_id)
        snapshots = dict(sale.salefinish_set.values_list("finish__name", "price_snapshot"))
        self.assertEqual(snapshots["Porcelanato"], Decimal("2500000"))
        self.assertEqual(snapshots["Mesón cuarzo"], Decimal("3500000"))
        self.assertEqual(sale.final_price, self.house_type.base_price + Decimal("6000000"))

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_validates_required_categories_by_house_type(self, mock_urlopen):
        category = FinishCategory.objects.create(
            project=self.project,
            name="Cocina",
            order=2,
            is_active=True,
        )
        option = FinishOption.objects.create(
            category=category,
            name="Meson granito",
            price="2200000",
            unit="global",
            is_active=True,
        )
        HouseTypeCategory.objects.create(
            house_type=self.house_type, category=category, mode=HouseTypeCategory.Mode.REQUIRED
        )
        HouseTypeFinish.objects.create(house_type=self.house_type, option=option)
        adjudicacion_id = self._set_confirm_session("ADJ-CONFIRM-REQ-CAT")

        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {}, "titulares": []}]}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("categorías obligatorias", response.json()["error"])

    @patch("sales.views.urlopen")
    def test_sale_flow_payment_confirm_edit_mode_rejects_non_pending_sale(self, mock_urlopen):
        existing_sale = self._create_sale(status=Sale.State.APPROVED, contract_number=88)
        adjudicacion_id = self._set_confirm_session(
            "ADJ-EDIT-LOCK",
            edit_sale_id=existing_sale.id,
        )
        mocked_response = MagicMock()
        mocked_response.read.return_value = json.dumps(
            {"adjudicaciones": [{"id": adjudicacion_id, "inmueble": {}, "titulares": []}]}
        ).encode("utf-8")
        mock_urlopen.return_value.__enter__.return_value = mocked_response

        response = self.client.post(
            reverse(
                "sales:sale_flow_payment_confirm",
                kwargs={"project_id": self.project.id, "adjudicacion_id": adjudicacion_id},
            )
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["error"],
            "Solo se pueden editar contratos pendientes.",
        )

    def test_contract_detail_denies_advisor_not_owner(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=89)
        advisor = self.make_user(role=RoleCode.ASESOR, username="asesor_denied")
        self.grant_permissions(RoleCode.ASESOR, ["sales:contract_detail"])
        self.client.force_login(advisor)

        response = self.client.get(reverse("sales:contract_detail", kwargs={"pk": sale.id}))
        self.assertEqual(response.status_code, 403)

    def test_contract_detail_allows_advisor_owner(self):
        advisor = self.make_user(role=RoleCode.ASESOR, username="asesor_owner")
        self.grant_permissions(RoleCode.ASESOR, ["sales:contract_detail"])
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=90)
        SaleLog.objects.create(
            sale=sale,
            action=SaleLog.Action.CREATED,
            created_by=advisor,
            message="Creado por asesor",
        )
        self.client.force_login(advisor)

        response = self.client.get(reverse("sales:contract_detail", kwargs={"pk": sale.id}))
        self.assertEqual(response.status_code, 200)

    def test_contract_detail_add_party_links_new_party(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=91)

        response = self.client.post(
            reverse("sales:contract_detail", kwargs={"pk": sale.id}),
            {
                "action": "add_party",
                "document_type": "13",
                "document_number": "123456",
                "full_name": "Maria Lopez",
                "email": "maria@example.com",
                "mobile": "3001234567",
                "address": "Calle 1",
                "city_name": "Monteria",
            },
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.parties.count(), 1)
        party = sale.parties.first()
        self.assertEqual(party.document_number, "123456")
        self.assertEqual(party.full_name, "Maria Lopez")

    def test_contract_detail_add_party_reuses_existing_document(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=92)
        existing = ContractParty.objects.create(
            document_type="13",
            document_number="999999",
            full_name="Titular Existente",
        )

        response = self.client.post(
            reverse("sales:contract_detail", kwargs={"pk": sale.id}),
            {
                "action": "add_party",
                "document_type": "13",
                "document_number": "999999",
                "full_name": "Titular Actualizado",
                "email": "nuevo@example.com",
                "mobile": "3010000000",
                "address": "Cra 10",
                "city_name": "Medellin",
            },
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.parties.count(), 1)
        self.assertEqual(sale.parties.first().id, existing.id)
        existing.refresh_from_db()
        self.assertEqual(existing.full_name, "Titular Actualizado")

    def test_contract_detail_remove_party_unlinks_party(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=93)
        party = ContractParty.objects.create(
            document_type="13",
            document_number="444555",
            full_name="Tercero Temporal",
        )
        sale.parties.add(party)

        response = self.client.post(
            reverse("sales:contract_detail", kwargs={"pk": sale.id}),
            {"action": "remove_party", "party_id": party.id},
        )
        self.assertEqual(response.status_code, 302)
        sale.refresh_from_db()
        self.assertEqual(sale.parties.count(), 0)
        self.assertTrue(ContractParty.objects.filter(id=party.id).exists())

    def test_contract_detail_party_management_forbidden_when_sale_not_pending(self):
        sale = self._create_sale(status=Sale.State.APPROVED, contract_number=94)

        response = self.client.post(
            reverse("sales:contract_detail", kwargs={"pk": sale.id}),
            {
                "action": "add_party",
                "document_type": "13",
                "document_number": "111222",
                "full_name": "No Permitido",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_contract_party_list_renders_and_filters(self):
        sale = self._create_sale(status=Sale.State.PENDING, contract_number=95)
        party = ContractParty.objects.create(
            document_type="13",
            document_number="777888",
            full_name="Carlos Tercero",
            email="carlos@example.com",
        )
        sale.parties.add(party)

        response = self.client.get(reverse("sales:contract_party_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Carlos Tercero")

        filtered = self.client.get(reverse("sales:contract_party_list"), {"q": "777888"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Carlos Tercero")


class ContractListTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Norte")
        self.other_project = Factory.project(name="Proyecto Playa")
        self.house_type = Factory.house_type(project=self.project)
        self.other_house_type = Factory.house_type(project=self.other_project)
        self.pending = Factory.sale(project=self.project, house_type=self.house_type)
        self.approved = Factory.sale(
            project=self.project, house_type=self.house_type, status=Sale.State.APPROVED
        )
        self.other_pending = Factory.sale(project=self.other_project, house_type=self.other_house_type)
        self.director = self.make_user(role=RoleCode.DIRECTOR, username="director_lista")
        self.grant_permissions(
            RoleCode.DIRECTOR,
            ["sales:contract_list", "sales:contract_list_pending", "sales:contract_list_approved",
             "sales:contract_project_select", "sales:contract_list_pending"],
        )

    def _ids(self, response):
        return {c.id for c in response.context["contracts"]}

    def test_list_filters_by_project_and_status_with_counts(self):
        self.login_as(self.director)
        url = reverse("sales:contract_list")

        response = self.client.get(url, {"proyecto": self.project.pk, "estado": "pendientes"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._ids(response), {self.pending.id})
        counts = {t["key"]: t["count"] for t in response.context["tabs"]}
        self.assertEqual(counts, {"pendientes": 1, "aprobados": 1, "cerrados": 0})

        response = self.client.get(url, {"proyecto": "todos", "estado": "pendientes"})
        self.assertEqual(self._ids(response), {self.pending.id, self.other_pending.id})

    def test_project_is_remembered_in_session(self):
        self.login_as(self.director)
        url = reverse("sales:contract_list")
        self.client.get(url, {"proyecto": self.other_project.pk})
        response = self.client.get(url, {"estado": "pendientes"})
        self.assertEqual(response.context["project"], self.other_project)
        self.assertEqual(self._ids(response), {self.other_pending.id})

    def test_search_by_client_and_contract_number(self):
        party = ContractParty.objects.create(document_number="1065", full_name="Lucía Ríos")
        self.approved.parties.add(party)
        self.login_as(self.director)
        url = reverse("sales:contract_list")

        response = self.client.get(url, {"proyecto": "todos", "estado": "aprobados", "q": "lucía"})
        self.assertEqual(self._ids(response), {self.approved.id})

        response = self.client.get(
            url, {"proyecto": "todos", "estado": "pendientes", "q": str(self.pending.contract_number)}
        )
        self.assertEqual(self._ids(response), {self.pending.id})

    def test_tabs_follow_status_permissions(self):
        treasury = self.make_user(role=RoleCode.TESORERIA, username="teso_lista")
        self.grant_permissions(RoleCode.TESORERIA, ["sales:contract_list", "sales:contract_list_approved"])
        self.login_as(treasury)
        response = self.client.get(reverse("sales:contract_list"), {"proyecto": "todos", "estado": "pendientes"})
        self.assertEqual([t["key"] for t in response.context["tabs"]], ["aprobados", "cerrados"])
        self.assertEqual(self._ids(response), {self.approved.id})

    def test_advisor_only_sees_own_contracts(self):
        advisor = self.make_user(role=RoleCode.ASESOR, username="asesor_lista")
        self.grant_permissions(RoleCode.ASESOR, ["sales:contract_list", "sales:contract_list_pending"])
        SaleLog.objects.create(sale=self.pending, action=SaleLog.Action.CREATED, created_by=advisor)
        self.login_as(advisor)
        response = self.client.get(reverse("sales:contract_list"), {"proyecto": "todos", "estado": "pendientes"})
        self.assertEqual(self._ids(response), {self.pending.id})

    def test_old_routes_redirect_to_unified_list(self):
        self.login_as(self.director)
        response = self.client.get(reverse("sales:contract_list_pending", args=[self.project.pk]))
        self.assertRedirects(
            response,
            f"{reverse('sales:contract_list')}?proyecto={self.project.pk}&estado=pendientes",
            fetch_redirect_response=False,
        )
        response = self.client.get(reverse("sales:contract_project_select"))
        self.assertRedirects(response, reverse("sales:contract_list"), fetch_redirect_response=False)


class SaleAddendumInstallmentsTests(BaseAppTestCase):
    def test_cash_is_a_single_installment(self):
        from datetime import date
        from decimal import Decimal

        from sales.addenda import build_installments
        from sales.models import SaleAddendum

        cuotas = build_installments(
            Decimal("1500000"), SaleAddendum.PaymentMode.CASH, 5, date(2027, 1, 15), "MONTHLY"
        )

        self.assertEqual(len(cuotas), 1)
        self.assertEqual(cuotas[0].valor, Decimal("1500000.00"))
        self.assertEqual(cuotas[0].fecha, date(2027, 1, 15))
        self.assertEqual(cuotas[0].saldo, Decimal("0"))

    def test_installments_round_to_pesos_and_last_takes_the_remainder(self):
        from datetime import date
        from decimal import Decimal

        from sales.addenda import build_installments
        from sales.models import SaleAddendum

        cuotas = build_installments(
            Decimal("1000"), SaleAddendum.PaymentMode.INSTALLMENTS, 3, date(2027, 1, 31), "QUARTERLY"
        )

        self.assertEqual([c.valor for c in cuotas], [Decimal("333"), Decimal("333"), Decimal("334.00")])
        self.assertEqual(sum(c.valor for c in cuotas), Decimal("1000"))
        self.assertEqual([c.fecha for c in cuotas], [date(2027, 1, 31), date(2027, 4, 30), date(2027, 7, 31)])
        self.assertEqual(cuotas[-1].saldo, Decimal("0"))

    def test_no_installments_without_value_or_date(self):
        from datetime import date
        from decimal import Decimal

        from sales.addenda import build_installments

        self.assertEqual(build_installments(Decimal("0"), "CASH", 1, date(2027, 1, 1), "MONTHLY"), [])
        self.assertEqual(build_installments(Decimal("100"), "CASH", 1, None, "MONTHLY"), [])


class SaleAddendumViewTests(BaseAppTestCase):
    def setUp(self):
        from decimal import Decimal

        self.project = Factory.project(name="Proyecto Actas")
        self.house_type = Factory.house_type(project=self.project, name="Tipo Actas")
        self.user = self.make_user(role=RoleCode.DIRECTOR, username="actas")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.DIRECTOR,
            [
                "sales:contract_detail",
                "sales:addendum_create",
                "sales:addendum_edit",
                "sales:addendum_preview",
                "sales:addendum_detail",
                "sales:addendum_pdf",
            ],
        )
        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=Sale.State.APPROVED,
            contract_number=700,
        )
        PaymentPlan.objects.create(
            sale=self.sale,
            project=self.project,
            price_total=Decimal("390000000.00"),
            finance_rate_monthly=Decimal("1.0000"),
        )
        self.party = ContractParty.objects.create(full_name="Cliente Actas", document_number="1020")
        self.sale.parties.add(self.party)

    def _post_data(self, **overrides):
        data = {
            "date": "2026-12-04",
            "description": "Piscina y deck exterior",
            "payment_mode": "INSTALLMENTS",
            "installments_count": "3",
            "first_due_date": "2027-01-15",
            "periodicity": "MONTHLY",
            "items-TOTAL_FORMS": "2",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "0",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-finish": "",
            "items-0-description": "Piscina 4x8",
            "items-0-quantity": "1",
            "items-0-unit": "global",
            "items-0-unit_price": "25000000",
            "items-1-finish": "",
            "items-1-description": "Deck en madera",
            "items-1-quantity": "12.5",
            "items-1-unit": "m²",
            "items-1-unit_price": "400000",
        }
        data.update(overrides)
        return data

    def _create_addendum(self, **overrides):
        from sales.models import SaleAddendum

        response = self.client.post(
            reverse("sales:addendum_create", kwargs={"pk": self.sale.id}), self._post_data(**overrides)
        )
        return response, SaleAddendum.objects.filter(sale=self.sale).first()

    def test_create_saves_draft_with_items_and_total_without_installments(self):
        from decimal import Decimal

        from sales.models import SaleAddendum

        response, addendum = self._create_addendum()

        self.assertIsNotNone(addendum)
        self.assertRedirects(
            response,
            reverse("sales:addendum_detail", kwargs={"pk": self.sale.id, "addendum_id": addendum.id}),
        )
        self.assertEqual(addendum.number, 1)
        self.assertEqual(addendum.status, SaleAddendum.Status.DRAFT)
        self.assertEqual(addendum.total_value, Decimal("30000000.00"))
        self.assertEqual(addendum.created_by, self.user)
        self.assertEqual(list(addendum.items.values_list("description", flat=True)), ["Piscina 4x8", "Deck en madera"])
        # Un borrador no genera obligación.
        self.assertFalse(PaymentSchedule.objects.filter(addendum=addendum).exists())
        self.assertTrue(SaleLog.objects.filter(sale=self.sale, action=SaleLog.Action.NOTE).exists())

    def test_create_requires_at_least_one_item(self):
        response, addendum = self._create_addendum(**{"items-TOTAL_FORMS": "0"})

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(addendum)
        self.assertContains(response, "Agrega al menos una línea")

    def test_installments_mode_requires_two_or_more(self):
        response, addendum = self._create_addendum(installments_count="1")

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(addendum)

    def test_cannot_create_on_pending_contract(self):
        self.sale.status = Sale.State.PENDING
        self.sale.save(update_fields=["status"])

        response, addendum = self._create_addendum()

        self.assertRedirects(response, reverse("sales:contract_detail", kwargs={"pk": self.sale.id}))
        self.assertIsNone(addendum)

    def test_edit_replaces_items_and_recomputes_total(self):
        from decimal import Decimal

        _, addendum = self._create_addendum()
        first, second = addendum.items.order_by("position", "id")
        data = self._post_data(**{
            "payment_mode": "CASH",
            "items-TOTAL_FORMS": "2",
            "items-INITIAL_FORMS": "2",
            "items-0-id": str(first.id),
            "items-0-addendum": str(addendum.id),
            "items-0-unit_price": "20000000",
            "items-1-id": str(second.id),
            "items-1-addendum": str(addendum.id),
            "items-1-DELETE": "on",
        })

        response = self.client.post(
            reverse("sales:addendum_edit", kwargs={"pk": self.sale.id, "addendum_id": addendum.id}), data
        )

        self.assertEqual(response.status_code, 302)
        addendum.refresh_from_db()
        self.assertEqual(addendum.total_value, Decimal("20000000.00"))
        self.assertEqual(addendum.installments_count, 1)
        self.assertEqual(addendum.items.count(), 1)

    def test_signed_addendum_cannot_be_edited(self):
        from sales.models import SaleAddendum

        _, addendum = self._create_addendum()
        addendum.status = SaleAddendum.Status.SIGNED
        addendum.save(update_fields=["status"])

        response = self.client.post(
            reverse("sales:addendum_edit", kwargs={"pk": self.sale.id, "addendum_id": addendum.id}),
            self._post_data(**{"items-0-unit_price": "1"}),
        )

        self.assertEqual(response.status_code, 302)
        addendum.refresh_from_db()
        self.assertNotEqual(addendum.total_value, 1)

    def test_preview_returns_total_and_installments(self):
        response = self.client.post(
            reverse("sales:addendum_preview", kwargs={"pk": self.sale.id}), self._post_data()
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "30.000.000")
        self.assertContains(response, "Cuota 3")
        self.assertNotContains(response, "Cuota 4")

    def test_detail_and_contract_page_list_the_addendum(self):
        _, addendum = self._create_addendum()

        detail = self.client.get(
            reverse("sales:addendum_detail", kwargs={"pk": self.sale.id, "addendum_id": addendum.id})
        )
        contract = self.client.get(reverse("sales:contract_detail", kwargs={"pk": self.sale.id}))

        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "Cuotas que generará")
        self.assertContains(contract, "Acta No. 1")

    def test_pdf_renders(self):
        _, addendum = self._create_addendum()

        response = self.client.get(
            reverse("sales:addendum_pdf", kwargs={"pk": self.sale.id, "addendum_id": addendum.id})
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))


class SaleAddendumSignAnnulTests(BaseAppTestCase):
    def setUp(self):
        from datetime import date
        from decimal import Decimal

        from django.core.files.storage import InMemoryStorage

        from sales.models import SaleAddendum, SaleAddendumItem

        field = SaleAddendum._meta.get_field("signed_document")
        self._original_storage = field.storage
        field.storage = InMemoryStorage()

        self.project = Factory.project(name="Proyecto Firmas")
        self.house_type = Factory.house_type(project=self.project, name="Tipo Firmas")
        self.user = self.make_user(role=RoleCode.DIRECTOR, username="firmas")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.DIRECTOR,
            [
                "sales:addendum_detail",
                "sales:addendum_sign",
                "sales:addendum_annul",
                "sales:addendum_signed_document",
            ],
        )
        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            status=Sale.State.APPROVED,
            contract_number=710,
        )
        self.plan = PaymentPlan.objects.create(
            sale=self.sale,
            project=self.project,
            price_total=Decimal("390000000.00"),
            finance_rate_monthly=Decimal("1.0000"),
        )
        for n in (1, 2):
            PaymentSchedule.objects.create(
                payment_plan=self.plan,
                n=n,
                numero_cuota=n,
                fecha=date(2027, n, 1),
                concepto="FN",
                valor_total=Decimal("1000"),
                capital=Decimal("1000"),
                interes=Decimal("0"),
                saldo=Decimal("0"),
            )
        self.addendum = SaleAddendum.objects.create(
            sale=self.sale,
            date=date(2026, 12, 4),
            total_value=Decimal("1000.00"),
            payment_mode=SaleAddendum.PaymentMode.INSTALLMENTS,
            installments_count=3,
            first_due_date=date(2027, 1, 15),
            periodicity="MONTHLY",
        )
        SaleAddendumItem.objects.create(
            addendum=self.addendum, description="Pérgola", quantity=1, unit_price=Decimal("1000")
        )

    def tearDown(self):
        from sales.models import SaleAddendum

        SaleAddendum._meta.get_field("signed_document").storage = self._original_storage

    def _url(self, name):
        return reverse(name, kwargs={"pk": self.sale.id, "addendum_id": self.addendum.id})

    def _pdf(self, name="acta.pdf"):
        from django.core.files.uploadedfile import SimpleUploadedFile

        return SimpleUploadedFile(name, b"%PDF-1.4 acta firmada", content_type="application/pdf")

    def _sign(self):
        return self.client.post(self._url("sales:addendum_sign"), {"signed_document": self._pdf()})

    def test_sign_creates_addendum_installments_after_contract_ones(self):
        from decimal import Decimal

        from sales.models import SaleAddendum

        response = self._sign()

        self.assertRedirects(response, self._url("sales:addendum_detail"))
        self.addendum.refresh_from_db()
        self.assertEqual(self.addendum.status, SaleAddendum.Status.SIGNED)
        self.assertIsNotNone(self.addendum.signed_at)
        self.assertTrue(self.addendum.signed_document.name)
        items = list(self.addendum.schedule_items.order_by("n"))
        self.assertEqual([i.n for i in items], [3, 4, 5])
        self.assertEqual([i.concepto for i in items], ["AD", "AD", "AD"])
        self.assertEqual([i.capital for i in items], [Decimal("333.00"), Decimal("333.00"), Decimal("334.00")])
        self.assertTrue(all(i.interes == 0 for i in items))
        # El contrato sigue con sus mismas cuotas.
        self.assertEqual(self.plan.contract_items().count(), 2)

    def test_sign_rejects_non_pdf(self):
        from sales.models import SaleAddendum

        response = self.client.post(
            self._url("sales:addendum_sign"), {"signed_document": self._pdf("acta.docx")}
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Solo se permiten archivos PDF", status_code=400)
        self.addendum.refresh_from_db()
        self.assertEqual(self.addendum.status, SaleAddendum.Status.DRAFT)
        self.assertFalse(self.addendum.schedule_items.exists())

    def test_cannot_sign_twice(self):
        self._sign()
        self._sign()

        self.assertEqual(self.addendum.schedule_items.count(), 3)

    def test_signed_document_is_served(self):
        self._sign()

        response = self.client.get(self._url("sales:addendum_signed_document"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-1.4 acta firmada")

    def test_annul_signed_addendum_removes_its_installments(self):
        from sales.models import SaleAddendum

        self._sign()

        response = self.client.post(self._url("sales:addendum_annul"), {"reason": "El cliente desistió"})

        self.assertRedirects(response, self._url("sales:addendum_detail"))
        self.addendum.refresh_from_db()
        self.assertEqual(self.addendum.status, SaleAddendum.Status.ANNULLED)
        self.assertEqual(self.addendum.annulment_reason, "El cliente desistió")
        self.assertFalse(self.addendum.schedule_items.exists())
        self.assertEqual(self.plan.contract_items().count(), 2)

    def test_annul_requires_reason(self):
        from sales.models import SaleAddendum

        response = self.client.post(self._url("sales:addendum_annul"), {"reason": ""})

        self.assertEqual(response.status_code, 400)
        self.addendum.refresh_from_db()
        self.assertEqual(self.addendum.status, SaleAddendum.Status.DRAFT)

    def test_cannot_annul_addendum_with_payments(self):
        from datetime import date

        from sales.models import SaleAddendum

        self._sign()
        receipt = Factory.receipt(
            sale=self.sale,
            addendum=self.addendum,
            created_by=self.user,
            amount="100.00",
            date_paid_value=date(2027, 1, 10),
        )
        receipt.apply_to_schedule()

        response = self.client.post(self._url("sales:addendum_annul"), {"reason": "Error"})

        self.assertEqual(response.status_code, 302)
        self.addendum.refresh_from_db()
        self.assertEqual(self.addendum.status, SaleAddendum.Status.SIGNED)
        self.assertEqual(self.addendum.schedule_items.count(), 3)
        detail = self.client.get(self._url("sales:addendum_detail"))
        self.assertContains(detail, "no se puede anular")


class ContractFreezeTests(BaseAppTestCase):
    """Al aprobar, el contrato queda como estaba aunque cambie el catálogo."""

    TEMPLATE = (
        "{{ venta.house_type.name }}|"
        "{% for sf in acabados %}{{ sf.finish.category.name }}:{{ sf.finish.name }}:{{ sf.finish.unit }};{% endfor %}|"
        "{% for c in clientes %}{{ c.full_name }}{% endfor %}|"
        "{{ meses_inicio_obra }}"
    )

    def setUp(self):
        import shutil
        import tempfile
        from pathlib import Path

        from django.core.files.storage import InMemoryStorage

        from sales.models import SaleAddendum, SaleFinish

        self._storages = []
        for model, name in (
            (Sale, "contract_pdf"),
            (Sale, "pagare_pdf"),
            (Sale, "schedule_pdf"),
            (SaleAddendum, "generated_pdf"),
        ):
            field = model._meta.get_field(name)
            self._storages.append((field, field.storage))
            field.storage = InMemoryStorage()

        self.project = Factory.project(name="Proyecto Congelado", construction_start_months=24)
        self.house_type = Factory.house_type(project=self.project, name="Casa Original", base_price=Decimal("100000000"))
        self.category = FinishCategory.objects.create(project=self.project, name="Pisos", order=1)
        self.option = FinishOption.objects.create(
            category=self.category, name="Ceramica", price=Decimal("5000000"), unit="m2"
        )

        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / self.project.name).mkdir()
        (tmp / self.project.name / "contrato.html").write_text(self.TEMPLATE, encoding="utf-8")
        (tmp / self.project.name / "pagare.html").write_text(self.TEMPLATE, encoding="utf-8")
        settings_override = self.settings(DOCUMENTS_TEMPLATES_BASE_DIR=str(tmp))
        settings_override.enable()
        self.addCleanup(settings_override.disable)

        # WeasyPrint de mentira: el "PDF" es el HTML, para poder leerlo
        class FakeHTML:
            def __init__(self, string="", **kwargs):
                self.string = string

            def write_pdf(self, target=None, **kwargs):
                target.write(self.string.encode("utf-8"))

        patcher = patch("sales.views.HTML", FakeHTML)
        patcher.start()
        self.addCleanup(patcher.stop)

        self.user = self.make_user(role=RoleCode.DIRECTOR, username="congelado")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.DIRECTOR,
            ["sales:contract_approve", "sales:contract_detail", "sales:contract_pdf", "sales:pagare_pdf"],
        )

        self.sale = Factory.sale(
            project=self.project,
            house_type=self.house_type,
            contract_number=77,
            final_price=Decimal("103000000"),
            discount_amount=Decimal("2000000"),
        )
        SaleFinish.objects.create(sale=self.sale, finish=self.option, price_snapshot=Decimal("5000000"))
        self.party = ContractParty.objects.create(document_number="123", full_name="Ana Original")
        self.sale.parties.add(self.party)

    def tearDown(self):
        for field, storage in self._storages:
            field.storage = storage

    def _change_everything(self):
        self.house_type.name = "Casa Renombrada"
        self.house_type.base_price = Decimal("150000000")
        self.house_type.save()
        self.category.name = "Suelos"
        self.category.save()
        self.option.name = "Porcelanato"
        self.option.unit = "ml"
        self.option.save()
        self.party.full_name = "Ana Cambiada"
        self.party.save()
        self.project.construction_start_months = 36
        self.project.save()

    def _pdf(self, name="sales:contract_pdf"):
        response = self.client.get(reverse(name, kwargs={"pk": self.sale.id}))
        self.assertEqual(response.status_code, 200)
        return response.content.decode("utf-8")

    def _approve(self):
        response = self.client.post(reverse("sales:contract_approve", kwargs={"pk": self.sale.id}))
        self.assertEqual(response.status_code, 302)
        self.sale.refresh_from_db()

    def test_pending_contract_shows_live_data(self):
        self._change_everything()
        self.assertEqual(self._pdf(), "Casa Renombrada|Suelos:Porcelanato:ml;|Ana Cambiada|36")

    def test_approval_stores_documents_and_snapshot(self):
        self._approve()
        self.assertIsNotNone(self.sale.approved_at)
        self.assertEqual(self.sale.house_type_name, "Casa Original")
        # Base cobrada = precio final + descuento - acabados
        self.assertEqual(self.sale.house_type_base_price, Decimal("100000000"))
        self.assertTrue(self.sale.contract_pdf)
        self.assertTrue(self.sale.pagare_pdf)
        self.assertFalse(self.sale.schedule_pdf)  # sin plan de pago no hay cronograma

    def test_approved_contract_keeps_original_data(self):
        self._approve()
        self._change_everything()
        expected = "Casa Original|Pisos:Ceramica:m2;|Ana Original|24"
        self.assertEqual(self._pdf(), expected)
        # El pagaré no recibe acabados ni meses de obra
        self.assertEqual(self._pdf("sales:pagare_pdf"), "Casa Original||Ana Original|")

    def test_regenerated_pdf_uses_frozen_data(self):
        self._approve()
        self._change_everything()
        Sale.objects.filter(pk=self.sale.pk).update(contract_pdf="")
        self.assertEqual(self._pdf(), "Casa Original|Pisos:Ceramica:m2;|Ana Original|24")
        self.sale.refresh_from_db()
        self.assertTrue(self.sale.contract_pdf)

    def test_screens_show_frozen_names(self):
        self._approve()
        self._change_everything()
        response = self.client.get(reverse("sales:contract_detail", kwargs={"pk": self.sale.id}))
        self.assertContains(response, "Casa Original")
        self.assertContains(response, "Ceramica")
        self.assertNotContains(response, "Casa Renombrada")
        self.assertNotContains(response, "Porcelanato")
        self.sale.refresh_from_db()
        self.assertEqual(self.sale.house_base_price, Decimal("100000000"))

    def test_approve_twice_does_not_refreeze(self):
        self._approve()
        first = self.sale.approved_at
        self._change_everything()
        self._approve()
        self.assertEqual(self.sale.approved_at, first)
        self.assertEqual(self.sale.house_type_name, "Casa Original")

    def test_freeze_contracts_command_stores_missing_pdfs(self):
        from django.core.management import call_command

        self._approve()
        Sale.objects.filter(pk=self.sale.pk).update(contract_pdf="", pagare_pdf="")
        call_command("freeze_contracts", stdout=MagicMock(), stderr=MagicMock())
        self.sale.refresh_from_db()
        self.assertTrue(self.sale.contract_pdf)
        self.assertTrue(self.sale.pagare_pdf)


class AddendumFinishDropdownTests(BaseAppTestCase):
    def test_addendum_items_hide_finishes_of_inactive_categories(self):
        from sales.forms import SaleAddendumItemForm

        project = Factory.project(name="Proyecto Actas Desplegable")
        active = FinishCategory.objects.create(project=project, name="Pisos")
        inactive = FinishCategory.objects.create(project=project, name="Viejos", is_active=False)
        sellable = FinishOption.objects.create(category=active, name="Porcelanato", price=Decimal("1"))
        retired = FinishOption.objects.create(category=active, name="Retirado", price=Decimal("1"), is_active=False)
        orphan = FinishOption.objects.create(category=inactive, name="Huerfano", price=Decimal("1"))

        form = SaleAddendumItemForm(project=project)
        self.assertEqual(list(form.fields["finish"].queryset), [sellable])

        from sales.addendum_views import _finish_catalog
        self.assertEqual(set(_finish_catalog(project)), {str(sellable.pk)})
        self.assertNotIn(str(retired.pk), _finish_catalog(project))
        self.assertNotIn(str(orphan.pk), _finish_catalog(project))
