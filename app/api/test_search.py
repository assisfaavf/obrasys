from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from billing.models import (
    MeasurementPeriod,
    PredefinedEnvironment,
    PredefinedEnvironmentDiscipline,
)
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation, ProjectMembership
from core.rbac import ROLE_ENGINEER, ROLE_FINANCE, ROLE_WAREHOUSE, seed_rbac_groups
from rdo.models import DailyWorkLog
from stock.models import (
    Material,
    MaterialAlias,
    MaterialEapReference,
    StockLocation,
    StockLocationType,
)

User = get_user_model()


class AsyncSearchAPITests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        self.admin = User.objects.create_superuser(
            username="search_admin",
            email="search_admin@example.com",
            password="secret",
        )
        self.client_obj = Client.objects.create(name="Cliente Busca", document="11222333000144")
        self.project_a = Project.objects.create(client=self.client_obj, name="Obra A Busca")
        self.project_b = Project.objects.create(client=self.client_obj, name="Obra B Busca")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.disc_elec = Discipline.objects.create(name="Eletrica")
        self.disc_hidr = Discipline.objects.create(name="Hidraulica")

        self.item_cable = BudgetItem.objects.create(
            project=self.project_a,
            discipline=self.disc_elec,
            eap_code="01.01",
            description="Cabo flexivel 2,5mm preto",
            unit=self.unit_m,
            qty_contracted=Decimal("500.000"),
            pu_material=Decimal("4.0000"),
            pu_labor=Decimal("2.0000"),
        )
        self.item_pipe = BudgetItem.objects.create(
            project=self.project_a,
            discipline=self.disc_hidr,
            eap_code="02.01",
            description="Tubo PVC soldavel 25mm",
            unit=self.unit_m,
            qty_contracted=Decimal("200.000"),
            pu_material=Decimal("6.0000"),
            pu_labor=Decimal("3.0000"),
        )
        self.item_supply = BudgetItem.objects.create(
            project=self.project_a,
            discipline=self.disc_elec,
            eap_code="03.01",
            description="Fita isolante 20m",
            unit=self.unit_un,
            qty_contracted=Decimal("30.000"),
            pu_material=Decimal("8.0000"),
            pu_labor=Decimal("0.0000"),
            is_supply=True,
        )
        self.item_inactive = BudgetItem.objects.create(
            project=self.project_a,
            discipline=self.disc_elec,
            eap_code="01.99",
            description="Cabo inativo obsoleto",
            unit=self.unit_m,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("1.0000"),
            pu_labor=Decimal("1.0000"),
            is_active=False,
        )
        self.item_proj_b = BudgetItem.objects.create(
            project=self.project_b,
            discipline=self.disc_elec,
            eap_code="01.01",
            description="Cabo flexivel Obra B",
            unit=self.unit_m,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("5.0000"),
            pu_labor=Decimal("2.0000"),
        )

        self.central_loc = StockLocation.objects.create(
            project=None,
            code="CENTRAL",
            name="Deposito Central",
            location_type=StockLocationType.CENTRAL,
            is_active=True,
        )
        self.proj_a_loc = StockLocation.objects.create(
            project=self.project_a,
            code="ALM-A",
            name="Almoxarifado Obra A",
            location_type=StockLocationType.PROJECT,
            is_active=True,
        )
        self.proj_b_loc = StockLocation.objects.create(
            project=self.project_b,
            code="ALM-B",
            name="Almoxarifado Obra B",
            location_type=StockLocationType.PROJECT,
            is_active=True,
        )

        self.mat_central = Material.objects.create(
            project=None,
            code="CEN-001",
            name="Disjuntor DIN 20A",
            brand="Steck",
            category="Protecao",
            unit=self.unit_un,
        )
        self.mat_a = Material.objects.create(
            project=self.project_a,
            code="OBRA-A-001",
            name="Cabo Flexivel 2,5mm",
            brand="Sil",
            category="Condutores",
            unit=self.unit_m,
        )
        MaterialAlias.objects.create(material=self.mat_a, alias="Fio 2.5mm flex")
        MaterialEapReference.objects.create(material=self.mat_a, eap_code="01.01")
        self.mat_b = Material.objects.create(
            project=self.project_b,
            code="OBRA-B-001",
            name="Cabo Flexivel Obra B",
            brand="Corfio",
            unit=self.unit_m,
        )

    def _create_role_user(self, username: str, role_name: str, projects=None):
        user = User.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="secret",
            is_staff=True,
        )
        user.groups.add(Group.objects.get(name=role_name))
        if projects is not None:
            for project in projects:
                ProjectMembership.objects.create(user=user, project=project)
        return user

    def test_budget_items_search_filters_and_validation(self):
        self.client.force_login(self.admin)
        url = reverse("api:search-budget-items")

        # Multi-term search scoped to project A and non-supply active items
        resp = self.client.get(url, {"project": self.project_a.pk, "is_supply": "false", "q": "cabo 2,5"})
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual([r["id"] for r in data["results"]], [self.item_cable.pk])
        self.assertFalse(data["has_more"])

        # Filter by discipline
        resp_disc = self.client.get(url, {"project": self.project_a.pk, "discipline": self.disc_hidr.pk})
        self.assertEqual(resp_disc.status_code, 200)
        self.assertEqual([r["id"] for r in resp_disc.json()["results"]], [self.item_pipe.pk])

        # Filter supplies
        resp_supply = self.client.get(url, {"project": self.project_a.pk, "is_supply": "true"})
        self.assertEqual(resp_supply.status_code, 200)
        supply_results = resp_supply.json()["results"]
        self.assertEqual([r["id"] for r in supply_results], [self.item_supply.pk])
        self.assertIn("Eletrica ·", supply_results[0]["label"])

        # Invalid query params -> 400 (no 500)
        self.assertEqual(self.client.get(url, {"project": "abc"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"page": "0"}).status_code, 400)
        self.assertEqual(self.client.get(url, {"is_supply": "maybe"}).status_code, 400)

    def test_budget_items_search_scales_with_1000_plus_items_in_single_query(self):
        bulk_items = [
            BudgetItem(
                project=self.project_a,
                discipline=self.disc_elec,
                eap_code=f"99.{idx:04d}",
                description=f"Condulete aluminio tipo E #{idx:04d}",
                unit=self.unit_un,
                qty_contracted=Decimal("10.000"),
                pu_material=Decimal("12.0000"),
                pu_labor=Decimal("5.0000"),
            )
            for idx in range(1, 1051)
        ]
        BudgetItem.objects.bulk_create(bulk_items)

        self.client.force_login(self.admin)
        url = reverse("api:search-budget-items")

        # First page of 25 (session/auth queries excluded by doing one warm request or checking <= 3)
        self.client.get(url, {"project": self.project_a.pk, "page_size": 1})
        with self.assertNumQueries(3):
            # 1 session + 1 user + 1 budget item search query (no COUNT(*)!)
            resp = self.client.get(url, {"project": self.project_a.pk, "page": 1, "page_size": 25})
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(len(payload["results"]), 25)
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["page"], 1)

        # Page size clamped to max 50
        resp_max = self.client.get(url, {"project": self.project_a.pk, "page_size": 200})
        self.assertEqual(len(resp_max.json()["results"]), 50)
        self.assertEqual(resp_max.json()["page_size"], 50)

        # Exact search inside 1,050+ items
        resp_match = self.client.get(url, {"project": self.project_a.pk, "q": "Condulete #0987"})
        self.assertEqual(resp_match.status_code, 200)
        self.assertEqual(len(resp_match.json()["results"]), 1)
        self.assertEqual(resp_match.json()["results"][0]["code"], "99.0987")

    def test_materials_search_by_location_alias_eap_and_1000_plus_catalog(self):
        self.client.force_login(self.admin)
        url = reverse("api:search-materials")

        # Project warehouse returns only Project A materials; matches alias and EAP
        resp_alias = self.client.get(url, {"location": self.proj_a_loc.pk, "q": "Fio 2.5mm"})
        self.assertEqual(resp_alias.status_code, 200)
        self.assertEqual([r["id"] for r in resp_alias.json()["results"]], [self.mat_a.pk])

        resp_eap = self.client.get(url, {"location": self.proj_a_loc.pk, "q": "01.01"})
        self.assertEqual(resp_eap.status_code, 200)
        self.assertEqual([r["id"] for r in resp_eap.json()["results"]], [self.mat_a.pk])

        # Central location returns only central catalog materials
        resp_central = self.client.get(url, {"location": self.central_loc.pk})
        self.assertEqual(resp_central.status_code, 200)
        self.assertEqual([r["id"] for r in resp_central.json()["results"]], [self.mat_central.pk])

        # Non-existent location returns empty list cleanly
        resp_missing = self.client.get(url, {"location": 999999})
        self.assertEqual(resp_missing.status_code, 200)
        self.assertEqual(resp_missing.json()["results"], [])

        # Bulk 1,050 materials pagination test
        Material.objects.bulk_create(
            [
                Material(
                    project=self.project_a,
                    code=f"BULK-MAT-{idx:04d}",
                    name=f"Parafuso sextavado M8 #{idx:04d}",
                    brand="Ciser",
                    unit=self.unit_un,
                )
                for idx in range(1, 1051)
            ]
        )
        resp_p1 = self.client.get(url, {"location": self.proj_a_loc.pk, "page": 1, "page_size": 25})
        self.assertEqual(resp_p1.status_code, 200)
        self.assertEqual(len(resp_p1.json()["results"]), 25)
        self.assertTrue(resp_p1.json()["has_more"])

        resp_exact = self.client.get(url, {"location": self.proj_a_loc.pk, "q": "Parafuso #0777"})
        self.assertEqual(resp_exact.status_code, 200)
        self.assertEqual(len(resp_exact.json()["results"]), 1)
        self.assertEqual(resp_exact.json()["results"][0]["code"], "BULK-MAT-0777")

    def test_rbac_and_project_scoping_for_search_endpoints(self):
        engineer_a = self._create_role_user("eng_search_a", ROLE_ENGINEER, projects=[self.project_a])
        warehouse_a = self._create_role_user("alm_search_a", ROLE_WAREHOUSE, projects=[self.project_a])
        finance_a = self._create_role_user("fin_search_a", ROLE_FINANCE, projects=[self.project_a])

        budget_url = reverse("api:search-budget-items")
        material_url = reverse("api:search-materials")

        # Unauthenticated blocked
        self.assertEqual(self.client.get(budget_url).status_code, 403)
        self.assertEqual(self.client.get(material_url).status_code, 403)

        # Engineer scoped to Project A
        self.client.force_login(engineer_a)
        self.assertEqual(self.client.get(budget_url, {"project": self.project_a.pk}).status_code, 200)
        self.assertEqual(self.client.get(budget_url, {"project": self.project_b.pk}).status_code, 403)
        unfiltered_ids = {r["id"] for r in self.client.get(budget_url).json()["results"]}
        self.assertNotIn(self.item_proj_b.pk, unfiltered_ids)

        # Almoxarife scoped to Project A can search central + Project A, blocked on Project B location
        self.client.force_login(warehouse_a)
        self.assertEqual(self.client.get(material_url, {"location": self.proj_a_loc.pk}).status_code, 200)
        self.assertEqual(self.client.get(material_url, {"location": self.central_loc.pk}).status_code, 200)
        self.assertEqual(self.client.get(material_url, {"location": self.proj_b_loc.pk}).status_code, 403)

        # Financeiro lacks stock.view_material -> 403 on material search, allowed on budget item search
        self.client.force_login(finance_a)
        self.assertEqual(self.client.get(material_url, {"location": self.proj_a_loc.pk}).status_code, 403)
        self.assertEqual(self.client.get(budget_url, {"project": self.project_a.pk}).status_code, 200)

    def test_target_forms_render_progressive_async_search_attributes_and_fallback_select(self):
        self.client.force_login(self.admin)
        period = MeasurementPeriod.objects.create(
            project=self.project_a,
            number=1,
            ref_month=date(2026, 4, 1),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        env = PredefinedEnvironment.objects.create(project=self.project_a, name="Sala Padrao")
        PredefinedEnvironmentDiscipline.objects.create(environment=env, discipline=self.disc_elec)
        rdo = DailyWorkLog.objects.create(
            project=self.project_a,
            log_date=date(2026, 4, 10),
            responsible_name="Eng. Busca",
            created_by=self.admin,
        )

        budget_api = reverse("api:search-budget-items")
        material_api = reverse("api:search-materials")

        pages = [
            (reverse("billing:measurement_detail", args=[period.pk]), budget_api),
            (reverse("billing:measurement_bulk_materials_add", args=[period.pk]), budget_api),
            (reverse("billing:measurement_environment_materials_add", args=[period.pk]), budget_api),
            (reverse("billing:predefined_environment_detail", args=[env.pk]), budget_api),
            (reverse("rdo:daily_log_detail", args=[rdo.pk]), budget_api),
            (reverse("stock:project_receipts", args=[self.project_a.pk]), material_api),
        ]
        for page_url, expected_api in pages:
            with self.subTest(page=page_url):
                resp = self.client.get(page_url)
                self.assertEqual(resp.status_code, 200)
                self.assertContains(resp, "obrasys_async_search.js")
                self.assertContains(resp, f'data-async-search-url="{expected_api}"')
