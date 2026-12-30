from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from catalog.models import Unit
from core.models import Client, Project, ProjectMembership
from stock.models import (
    Material,
    StockLocation,
    StockLocationType,
    StockMovementType,
    StockReceipt,
    StockReceiptItem,
)
from stock.price_history import (
    get_material_price_history,
    get_materials_price_summary,
    get_price_history_overview,
)
from stock.services import register_stock_movement


class StockPriceHistoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_preco")
        cls.client_obj = Client.objects.create(name="Cliente Preco")
        cls.project_a = Project.objects.create(name="Obra A Preco", client=cls.client_obj)
        cls.project_b = Project.objects.create(name="Obra B Preco", client=cls.client_obj)
        cls.unit_m = Unit.objects.create(code="M_PR", name="Metro")
        cls.unit_un = Unit.objects.create(code="UN_PR", name="Unidade")

        cls.loc_a = StockLocation.objects.create(
            code="ALM-A", name="Almoxarifado A", location_type=StockLocationType.PROJECT, project=cls.project_a,
        )
        cls.loc_b = StockLocation.objects.create(
            code="ALM-B", name="Almoxarifado B", location_type=StockLocationType.PROJECT, project=cls.project_b,
        )

        cls.mat_tube = Material.objects.create(
            code="TUB-PR", name="Tubo PVC 50mm", unit=cls.unit_m, project=cls.project_a, brand="Tigre",
        )
        cls.mat_socket = Material.objects.create(
            code="TOM-PR", name="Tomada 10A", unit=cls.unit_un, project=cls.project_a,
        )
        cls.mat_other = Material.objects.create(
            code="OUT-PR", name="Material Obra B", unit=cls.unit_un, project=cls.project_b,
        )

        # Compra 1 do Tubo: 2 VR x R$ 60,00 = 12 M => R$ 10,00 / M (Fornecedor Alfa, 10/10/2026)
        cls._add_confirmed_purchase(
            access_key="1" * 44,
            invoice_number="1001",
            source="Fornecedor Alfa",
            received_on=date(2026, 10, 10),
            confirmed_at=datetime(2026, 10, 10, 10, 0, tzinfo=dt_timezone.utc),
            location=cls.loc_a,
            material=cls.mat_tube,
            original_unit="VR",
            original_qty=Decimal("2.0000"),
            original_unit_price=Decimal("60.0000"),
            confirmed_qty=Decimal("12.000"),
        )
        # Compra 2 do Tubo: 2 VR x R$ 75,00 = 12 M => R$ 12,50 / M (+25,00%, Fornecedor Beta, 20/11/2026)
        cls._add_confirmed_purchase(
            access_key="2" * 44,
            invoice_number="1002",
            source="Fornecedor Beta",
            received_on=date(2026, 11, 20),
            confirmed_at=datetime(2026, 11, 20, 10, 0, tzinfo=dt_timezone.utc),
            location=cls.loc_a,
            material=cls.mat_tube,
            original_unit="VR",
            original_qty=Decimal("2.0000"),
            original_unit_price=Decimal("75.0000"),
            confirmed_qty=Decimal("12.000"),
        )
        # Compra 1 da Tomada: R$ 10,00 / UN
        cls._add_confirmed_purchase(
            access_key="3" * 44,
            invoice_number="1003",
            source="Fornecedor Alfa",
            received_on=date(2026, 10, 15),
            confirmed_at=datetime(2026, 10, 15, 10, 0, tzinfo=dt_timezone.utc),
            location=cls.loc_a,
            material=cls.mat_socket,
            original_unit="UN",
            original_qty=Decimal("10.0000"),
            original_unit_price=Decimal("10.0000"),
            confirmed_qty=Decimal("10.000"),
        )
        # Compra 2 da Tomada: R$ 8,00 / UN (-20,00%)
        cls._add_confirmed_purchase(
            access_key="4" * 44,
            invoice_number="1004",
            source="Fornecedor Gama",
            received_on=date(2026, 11, 25),
            confirmed_at=datetime(2026, 11, 25, 10, 0, tzinfo=dt_timezone.utc),
            location=cls.loc_a,
            material=cls.mat_socket,
            original_unit="UN",
            original_qty=Decimal("10.0000"),
            original_unit_price=Decimal("8.0000"),
            confirmed_qty=Decimal("10.000"),
        )
        # Compra em Obra B (isolamento de obra)
        cls._add_confirmed_purchase(
            access_key="5" * 44,
            invoice_number="2001",
            source="Fornecedor Obra B",
            received_on=date(2026, 11, 1),
            confirmed_at=datetime(2026, 11, 1, 10, 0, tzinfo=dt_timezone.utc),
            location=cls.loc_b,
            material=cls.mat_other,
            original_unit="UN",
            original_qty=Decimal("5.0000"),
            original_unit_price=Decimal("50.0000"),
            confirmed_qty=Decimal("5.000"),
        )
        # Compra pendente (nao confirmada) NAO deve entrar no historico de precos
        draft_receipt = StockReceipt.objects.create(
            access_key="6" * 44,
            invoice_number="9999",
            source="Fornecedor Pendente",
            received_on=date(2026, 12, 1),
            destination=cls.loc_a,
            created_by=cls.admin,
        )
        StockReceiptItem.objects.create(
            receipt=draft_receipt,
            number=1,
            description="Tubo PVC 50mm",
            original_unit="VR",
            original_quantity=Decimal("1.0000"),
            original_unit_price=Decimal("999.0000"),
            material=cls.mat_tube,
        )

    @classmethod
    def _add_confirmed_purchase(
        cls,
        *,
        access_key,
        invoice_number,
        source,
        received_on,
        confirmed_at,
        location,
        material,
        original_unit,
        original_qty,
        original_unit_price,
        confirmed_qty,
    ):
        receipt = StockReceipt.objects.create(
            access_key=access_key,
            invoice_number=invoice_number,
            source=source,
            issued_on=received_on,
            received_on=received_on,
            destination=location,
            created_by=cls.admin,
            confirmed_by=cls.admin,
            confirmed_at=confirmed_at,
        )
        movement = register_stock_movement(
            material=material,
            location=location,
            quantity=confirmed_qty,
            movement_type=StockMovementType.PURCHASE_IN,
            created_by=cls.admin,
            note=f"NF-e {invoice_number}",
        )
        StockReceiptItem.objects.create(
            receipt=receipt,
            number=1,
            description=material.name,
            original_unit=original_unit,
            original_quantity=original_qty,
            original_unit_price=original_unit_price,
            material=material,
            confirmed_quantity=confirmed_qty,
            confirmed_unit=material.unit.code,
            movement=movement,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_price_summary_computes_current_previous_and_variation_in_one_query(self):
        with self.assertNumQueries(1):
            summary = get_materials_price_summary([self.mat_tube.pk, self.mat_socket.pk])

        tube = summary[self.mat_tube.pk]
        self.assertEqual(tube["current_price"], Decimal("12.5000"))
        self.assertEqual(tube["current_formatted"], "R$ 12,50")
        self.assertEqual(tube["previous_price"], Decimal("10.0000"))
        self.assertEqual(tube["delta_formatted"], "+25,00%")
        self.assertEqual(tube["direction"], "up")
        self.assertEqual(tube["purchases_count"], 2)

        socket = summary[self.mat_socket.pk]
        self.assertEqual(socket["current_formatted"], "R$ 8,00")
        self.assertEqual(socket["delta_formatted"], "-20,00%")
        self.assertEqual(socket["direction"], "down")

    def test_material_price_history_orders_newest_first_with_suppliers_and_kpis(self):
        history = get_material_price_history(self.mat_tube, project_id=self.project_a.pk)
        self.assertEqual(history["purchases_count"], 2)
        self.assertEqual(history["suppliers_count"], 2)
        self.assertEqual(history["current_formatted"], "R$ 12,50")
        self.assertEqual(history["previous_formatted"], "R$ 10,00")
        self.assertEqual(history["delta_formatted"], "+25,00%")
        self.assertEqual(history["overall_delta_formatted"], "+25,00%")
        self.assertEqual(history["min_formatted"], "R$ 10,00")
        self.assertEqual(history["max_formatted"], "R$ 12,50")
        self.assertEqual(history["avg_formatted"], "R$ 11,25")
        self.assertEqual(history["entries"][0]["supplier"], "Fornecedor Beta")
        self.assertEqual(history["entries"][0]["delta_formatted"], "+25,00%")
        self.assertEqual(history["entries"][1]["supplier"], "Fornecedor Alfa")
        self.assertEqual(history["entries"][1]["delta_formatted"], "-")

    def test_project_stock_home_and_balances_show_current_price_and_variation(self):
        for url in (
            reverse("stock:project_stock", args=[self.project_a.pk]),
            reverse("stock:project_stock_balances", args=[self.project_a.pk]),
            reverse("stock:report_by_location"),
            reverse("stock:report_by_material"),
        ):
            resp = self.client.get(url)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, "R$ 12,50")
            self.assertContains(resp, "+25,00%")
            self.assertContains(resp, "R$ 8,00")
            self.assertContains(resp, "-20,00%")
            self.assertNotContains(resp, "R$ 999,00")

    def test_price_history_views_render_overview_filters_and_material_detail(self):
        index_url = reverse("stock:project_price_history", args=[self.project_a.pk])
        resp = self.client.get(index_url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Tubo PVC 50mm")
        self.assertContains(resp, "Tomada 10A")
        self.assertContains(resp, "Fornecedor Beta")
        self.assertContains(resp, "Fornecedor Gama")
        self.assertNotContains(resp, "Material Obra B")
        self.assertNotContains(resp, "Fornecedor Pendente")

        # Filtro por fornecedor
        filtered = self.client.get(index_url, {"supplier": "Gama"})
        self.assertEqual(filtered.status_code, 200)
        self.assertContains(filtered, "Tomada 10A")
        self.assertNotContains(filtered, "Tubo PVC 50mm")

        # Detalhe por material
        detail_url = reverse("stock:project_material_price_history", args=[self.project_a.pk, self.mat_tube.pk])
        detail_resp = self.client.get(detail_url)
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "Fornecedor Alfa")
        self.assertContains(detail_resp, "Fornecedor Beta")
        self.assertContains(detail_resp, "NF-e 1001")
        self.assertContains(detail_resp, "NF-e 1002")
        self.assertContains(detail_resp, "10/10/2026")
        self.assertContains(detail_resp, "20/11/2026")
        self.assertContains(detail_resp, "+25,00%")

    def test_price_history_enforces_rbac_and_project_isolation(self):
        User = get_user_model()
        restricted = User.objects.create_user(username="almox_obra_a", is_staff=True)
        restricted.user_permissions.add(
            Permission.objects.get(content_type__app_label="stock", codename="view_stockbalance"),
        )
        ProjectMembership.objects.create(user=restricted, project=self.project_a)
        self.client.force_login(restricted)

        # Acesso permitido na Obra A
        self.assertEqual(
            self.client.get(reverse("stock:project_price_history", args=[self.project_a.pk])).status_code,
            200,
        )
        # Bloqueado na Obra B
        self.assertEqual(
            self.client.get(reverse("stock:project_price_history", args=[self.project_b.pk])).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(
                reverse("stock:report_material_price_history", args=[self.mat_other.pk]),
            ).status_code,
            403,
        )
        # Visao global filtra apenas projetos permitidos
        global_overview = get_price_history_overview(project=None, user=restricted)
        mat_names = {row["material_name"] for row in global_overview["summary_rows"]}
        self.assertIn("Tubo PVC 50mm", mat_names)
        self.assertNotIn("Material Obra B", mat_names)
