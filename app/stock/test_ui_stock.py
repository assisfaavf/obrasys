from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from catalog.models import Unit
from core.models import Client, Project
from stock.models import (
    Material,
    StockLocation,
    StockLocationType,
    StockMovementType,
    StockReceipt,
    StockReceiptItem,
)
from stock.services import register_stock_movement


class UiStockAndReceivingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_ui3", password="x")
        cls.client_obj = Client.objects.create(name="Cliente UI-3")
        cls.project = Project.objects.create(name="Obra UI-3", client=cls.client_obj)
        cls.loc = StockLocation.objects.create(
            code="ALM-UI3",
            name="Almoxarifado UI-3",
            location_type=StockLocationType.PROJECT,
            project=cls.project,
            application_issues_enabled=True,
        )
        cls.unit = Unit.objects.create(code="UN", name="Unidade")
        cls.material = Material.objects.create(
            code="MAT-UI3",
            name="Disjuntor UI-3",
            unit=cls.unit,
            project=cls.project,
        )
        register_stock_movement(
            material=cls.material,
            location=cls.loc,
            movement_type=StockMovementType.IN,
            quantity=Decimal("15"),
            created_by=cls.admin,
            note="Entrada teste UI-3",
        )
        cls.receipt_pending = StockReceipt.objects.create(
            access_key="2" * 44,
            invoice_number="5501",
            supplier_document="12345678000199",
            source="Fornecedor UI-3",
            issued_on=date(2026, 12, 20),
            received_on=date(2026, 12, 21),
            destination=cls.loc,
            created_by=cls.admin,
        )
        StockReceiptItem.objects.create(
            receipt=cls.receipt_pending,
            number=1,
            supplier_code="DJ-32",
            description="DISJUNTOR 32A",
            original_unit="UN",
            original_quantity=Decimal("10"),
            original_unit_price=Decimal("35.00"),
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_project_stock_home_renders_grouped_toolbar_and_warehouse_table(self):
        resp = self.client.get(reverse("stock:project_stock", args=[self.project.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "stock-toolbar")
        self.assertContains(resp, "Consultas")
        self.assertContains(resp, "warehouse-balances-table")
        self.assertContains(resp, "admin-accordion")

    def test_receiving_index_and_review_render_tabs_meta_grid_and_sticky_actions(self):
        index_resp = self.client.get(reverse("stock:project_receipts", args=[self.project.pk]))
        self.assertEqual(index_resp.status_code, 200)
        self.assertContains(index_resp, "data-ui-tabs")
        self.assertContains(index_resp, 'aria-controls="tab-receiving-nfe"')
        self.assertContains(index_resp, 'aria-controls="tab-receiving-manual"')
        self.assertContains(index_resp, "status-pill-info")

        review_resp = self.client.get(
            reverse("stock:project_receipt_review", args=[self.project.pk, self.receipt_pending.pk])
        )
        self.assertEqual(review_resp.status_code, 200)
        self.assertContains(review_resp, "meta-grid")
        self.assertContains(review_resp, "receipt-item-card")
        self.assertContains(review_resp, "sticky-actions")

    def test_price_history_and_issues_use_design_system_without_inline_kpi_hacks(self):
        ph_resp = self.client.get(reverse("stock:project_price_history", args=[self.project.pk]))
        self.assertEqual(ph_resp.status_code, 200)
        self.assertContains(ph_resp, "kpi-card")
        self.assertNotContains(ph_resp, "grid-template-columns: repeat(auto-fit")

        ph_detail = self.client.get(
            reverse("stock:project_material_price_history", args=[self.project.pk, self.material.pk])
        )
        self.assertEqual(ph_detail.status_code, 200)
        self.assertContains(ph_detail, "kpi-card")
        self.assertNotContains(ph_detail, "grid-template-columns: repeat(auto-fit")

        issues_resp = self.client.get(reverse("stock:project_issues", args=[self.project.pk]))
        self.assertEqual(issues_resp.status_code, 200)
        self.assertContains(issues_resp, "stock-data-table")
