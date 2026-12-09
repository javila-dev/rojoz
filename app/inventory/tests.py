from decimal import Decimal

from django.urls import reverse

from inventory.models import FinishCategory, FinishOption, HouseType, HouseTypeCategory, HouseTypeFinish
from tests.base import BaseAppTestCase
from tests.factories import Factory
from users.models import RoleCode


class InventoryFlowTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Norte")
        self.user = self.make_user(role=RoleCode.GERENTE, username="inv_manager")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.GERENTE,
            [
                "inventory:project_list",
                "inventory:house_type_list",
                "inventory:finish_category_list",
                "inventory:finish_option_list",
            ],
        )

    def test_project_list_renders(self):
        response = self.client.get(reverse("inventory:project_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Proyecto Norte")

    def test_house_type_create_from_list_view_goes_to_finishes(self):
        response = self.client.post(
            reverse("inventory:house_type_list", kwargs={"project_id": self.project.id}),
            {
                "name": "Casa Premium",
                "base_price": "250000000",
                "max_discount_percent": "0",
            },
        )
        house_type = HouseType.objects.get(project=self.project, name="Casa Premium")
        self.assertRedirects(
            response,
            reverse("inventory:house_type_finishes", kwargs={"project_id": self.project.id, "pk": house_type.id}),
            fetch_redirect_response=False,
        )

    def test_house_type_create_supports_colombian_currency_format(self):
        response = self.client.post(
            reverse("inventory:house_type_list", kwargs={"project_id": self.project.id}),
            {"name": "Casa Formato", "base_price": "250.000.000", "max_discount_percent": "0"},
        )
        self.assertEqual(response.status_code, 302)
        house_type = HouseType.objects.get(project=self.project, name="Casa Formato")
        self.assertEqual(house_type.base_price, Decimal("250000000"))

    def test_finish_category_and_option_create(self):
        category_response = self.client.post(
            reverse(
                "inventory:finish_category_list",
                kwargs={"project_id": self.project.id},
            ),
            {"name": "Pisos", "order": 1, "is_active": True},
        )
        self.assertEqual(category_response.status_code, 302)
        category = FinishCategory.objects.get(project=self.project, name="Pisos")

        option_response = self.client.post(
            reverse(
                "inventory:finish_option_list",
                kwargs={"project_id": self.project.id},
            ),
            {
                "category": category.id,
                "name": "Porcelanato",
                "price": "1800000",
                "unit": "m2",
                "is_active": True,
            },
        )
        self.assertEqual(option_response.status_code, 302)
        option = FinishOption.objects.get(category=category, name="Porcelanato")
        self.assertEqual(option.price, Decimal("1800000"))



class HouseTypeFinishesTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Acabados")
        self.user = self.make_user(role=RoleCode.GERENTE, username="inv_acabados")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.GERENTE,
            ["inventory:house_type_finishes", "inventory:finish_option_list", "inventory:finish_option_edit"],
        )
        self.one_floor = Factory.house_type(project=self.project, name="Casa 1 piso")
        self.two_floors = Factory.house_type(project=self.project, name="Casa 2 pisos")
        self.pisos = FinishCategory.objects.create(project=self.project, name="Pisos", order=1)
        self.ceramica = FinishOption.objects.create(category=self.pisos, name="Cerámica", price=Decimal("0"), is_included=True)
        self.porcelanato = FinishOption.objects.create(category=self.pisos, name="Porcelanato", price=Decimal("4800000"))
        self.domotica = FinishCategory.objects.create(project=self.project, name="Domótica", order=2)
        self.kit = FinishOption.objects.create(category=self.domotica, name="Kit básico", price=Decimal("3000000"))

    def _url(self, house_type):
        return reverse("inventory:house_type_finishes", kwargs={"project_id": self.project.id, "pk": house_type.id})

    def test_page_renders_catalog(self):
        response = self.client.get(self._url(self.two_floors))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Porcelanato")
        self.assertContains(response, "Copiar de otra casa")

    def test_save_offers_prices_and_modes(self):
        response = self.client.post(
            self._url(self.two_floors),
            {
                "action": "save",
                f"mode_{self.pisos.id}": "REQUIRED",
                f"mode_{self.domotica.id}": "NOT_OFFERED",
                f"offer_{self.ceramica.id}": "on",
                f"offer_{self.porcelanato.id}": "on",
                f"price_{self.porcelanato.id}": "8.400.000",
                f"offer_{self.kit.id}": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            self.two_floors.category_modes(),
            {self.pisos.id: "REQUIRED", self.domotica.id: "NOT_OFFERED"},
        )
        # Domótica no se ofrece en esta casa: no entra en los precios de venta.
        self.assertEqual(
            self.two_floors.finish_prices(),
            {self.ceramica.id: Decimal("0"), self.porcelanato.id: Decimal("8400000")},
        )

    def test_price_equal_to_catalog_follows_catalog(self):
        self.client.post(
            self._url(self.one_floor),
            {"action": "save", f"offer_{self.porcelanato.id}": "on", f"price_{self.porcelanato.id}": "4.800.000"},
        )
        offer = HouseTypeFinish.objects.get(house_type=self.one_floor, option=self.porcelanato)
        self.assertIsNone(offer.price)
        self.porcelanato.price = Decimal("5000000")
        self.porcelanato.save()
        self.assertEqual(self.one_floor.finish_prices()[self.porcelanato.id], Decimal("5000000"))

    def test_unchecked_option_is_no_longer_offered(self):
        HouseTypeFinish.objects.create(house_type=self.one_floor, option=self.kit)
        self.client.post(self._url(self.one_floor), {"action": "save"})
        self.assertFalse(HouseTypeFinish.objects.filter(house_type=self.one_floor).exists())

    def test_copy_replaces_configuration(self):
        HouseTypeFinish.objects.create(house_type=self.two_floors, option=self.porcelanato, price=Decimal("8400000"))
        HouseTypeCategory.objects.create(house_type=self.two_floors, category=self.pisos, mode="REQUIRED")
        HouseTypeFinish.objects.create(house_type=self.one_floor, option=self.kit)

        response = self.client.post(self._url(self.one_floor), {"action": "copy", "source": self.two_floors.id})

        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.one_floor.finish_prices(), {self.porcelanato.id: Decimal("8400000")})
        self.assertEqual(self.one_floor.category_modes(), {self.pisos.id: "REQUIRED"})
        # La casa de origen no cambia.
        self.assertEqual(self.two_floors.finish_prices(), {self.porcelanato.id: Decimal("8400000")})

    def test_copy_from_other_project_is_ignored(self):
        other = Factory.house_type(project=Factory.project(name="Otro"))
        self.client.post(self._url(self.one_floor), {"action": "copy", "source": other.id})
        self.assertEqual(self.one_floor.finish_prices(), {})

    def test_offer_full_catalog(self):
        self.client.post(self._url(self.one_floor), {"action": "offer_all"})
        self.assertEqual(
            set(self.one_floor.finish_prices()),
            {self.ceramica.id, self.porcelanato.id, self.kit.id},
        )

    def test_new_option_is_offered_in_selected_house_types(self):
        response = self.client.post(
            reverse("inventory:finish_option_list", kwargs={"project_id": self.project.id}),
            {
                "category": self.pisos.id,
                "name": "Madera laminada",
                "price": "6000000",
                "is_active": True,
                "house_types": [self.two_floors.id],
            },
        )
        self.assertEqual(response.status_code, 302)
        madera = FinishOption.objects.get(name="Madera laminada")
        self.assertIn(madera.id, self.two_floors.finish_prices())
        self.assertNotIn(madera.id, self.one_floor.finish_prices())

    def test_editing_option_keeps_house_price_override(self):
        HouseTypeFinish.objects.create(house_type=self.two_floors, option=self.porcelanato, price=Decimal("8400000"))
        response = self.client.post(
            reverse("inventory:finish_option_edit", kwargs={"project_id": self.project.id, "pk": self.porcelanato.id}),
            {
                "category": self.pisos.id,
                "name": "Porcelanato",
                "price": "5000000",
                "is_active": True,
                "house_types": [self.one_floor.id, self.two_floors.id],
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.two_floors.finish_prices()[self.porcelanato.id], Decimal("8400000"))
        self.assertEqual(self.one_floor.finish_prices()[self.porcelanato.id], Decimal("5000000"))


class InventoryListFilterTests(BaseAppTestCase):
    def setUp(self):
        self.project = Factory.project(name="Proyecto Filtros")
        self.other = Factory.project(name="Otro Proyecto", city="Cartagena")
        self.user = self.make_user(role=RoleCode.GERENTE, username="inv_filtros")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.GERENTE, ["inventory:project_list", "inventory:finish_option_list"]
        )

    def test_project_list_search(self):
        response = self.client.get(reverse("inventory:project_list"), {"q": "cartagena"})
        self.assertEqual(list(response.context["projects"]), [self.other])

    def test_finish_option_list_filters_by_category_and_keeps_project_scope(self):
        pisos = FinishCategory.objects.create(project=self.project, name="Pisos")
        puertas = FinishCategory.objects.create(project=self.project, name="Puertas")
        foreign = FinishCategory.objects.create(project=self.other, name="Pisos")
        porcelanato = FinishOption.objects.create(category=pisos, name="Porcelanato", price=Decimal("1"))
        FinishOption.objects.create(category=puertas, name="Puerta roble", price=Decimal("1"))
        FinishOption.objects.create(category=foreign, name="Porcelanato", price=Decimal("1"))
        url = reverse("inventory:finish_option_list", kwargs={"project_id": self.project.pk})

        response = self.client.get(url, {"q": "porcelanato"})
        self.assertEqual(list(response.context["options"]), [porcelanato])
        response = self.client.get(url, {"categoria": puertas.pk})
        self.assertEqual([o.name for o in response.context["options"]], ["Puerta roble"])
        # Una categoría de otro proyecto no filtra (se ignora).
        response = self.client.get(url, {"categoria": foreign.pk})
        self.assertIsNone(response.context["category"])
        self.assertEqual(len(response.context["options"]), 2)


class HideInactiveTests(BaseAppTestCase):
    """Las tablas de configuración ocultan lo inactivo salvo con el interruptor."""

    def setUp(self):
        self.project = Factory.project(name="Proyecto Inactivos")
        self.user = self.make_user(role=RoleCode.GERENTE, username="inv_inactivos")
        self.login_as(self.user)
        self.grant_permissions(
            RoleCode.GERENTE, ["inventory:finish_category_list", "inventory:finish_option_list"]
        )
        self.pisos = FinishCategory.objects.create(project=self.project, name="Pisos")
        self.viejos = FinishCategory.objects.create(project=self.project, name="Viejos", is_active=False)
        self.ceramica = FinishOption.objects.create(category=self.pisos, name="Ceramica", price=Decimal("0"))
        self.retirada = FinishOption.objects.create(
            category=self.pisos, name="Retirada", price=Decimal("0"), is_active=False
        )
        self.huerfana = FinishOption.objects.create(category=self.viejos, name="Huerfana", price=Decimal("0"))

    def test_categories_hide_inactive_by_default(self):
        url = reverse("inventory:finish_category_list", kwargs={"project_id": self.project.id})
        response = self.client.get(url)
        self.assertEqual(list(response.context["categories"]), [self.pisos])
        self.assertEqual(response.context["hidden_inactive"], 1)
        self.assertContains(response, "Mostrar inactivos")

        response = self.client.get(url, {"inactivos": "1"})
        self.assertCountEqual(response.context["categories"], [self.pisos, self.viejos])

    def test_options_hide_inactive_and_options_of_inactive_categories(self):
        url = reverse("inventory:finish_option_list", kwargs={"project_id": self.project.id})
        response = self.client.get(url)
        self.assertEqual(list(response.context["options"]), [self.ceramica])
        self.assertEqual(response.context["hidden_inactive"], 2)
        self.assertEqual(response.context["categories"], [self.pisos])

        response = self.client.get(url, {"inactivos": "1"})
        self.assertCountEqual(response.context["options"], [self.ceramica, self.retirada, self.huerfana])
        self.assertContains(response, "(categoría inactiva)")


class FinishOptionFormCategoryTests(BaseAppTestCase):
    def test_category_dropdown_hides_inactive_except_current(self):
        from inventory.forms import FinishOptionForm

        project = Factory.project(name="Proyecto Desplegable")
        active = FinishCategory.objects.create(project=project, name="Pisos")
        inactive = FinishCategory.objects.create(project=project, name="Viejos", is_active=False)

        form = FinishOptionForm(project=project)
        self.assertEqual(list(form.fields["category"].queryset), [active])

        option = FinishOption.objects.create(category=inactive, name="Antigua", price=Decimal("0"))
        form = FinishOptionForm(instance=option, project=project)
        self.assertCountEqual(form.fields["category"].queryset, [active, inactive])
