from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase
from django.urls import reverse

from catalog.models import Unit
from stock.admin import (
    InitialStockImportItemInline,
    StockBalanceAdmin,
    StockImportItemInline,
    StockMovementAdmin,
    StockTransferImportItemInline,
)
from stock.models import (
    InitialStockImport,
    Material,
    StockBalance,
    StockImport,
    StockLocation,
    StockLocationType,
    StockMovement,
    StockMovementType,
    StockTransferImport,
)
from stock.services import register_stock_movement


class StockAdminSecurityAndLedgerTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.superuser = user_model.objects.create_superuser(
            username="stock-super",
            password="secret123",
            email="stock-super@example.com",
        )
        self.staff_no_perms = user_model.objects.create_user(
            username="stock-staff-noperm",
            password="secret123",
            is_staff=True,
        )
        self.unit = Unit.objects.create(code="UN", name="Unidade")
        self.material = Material.objects.create(
            code="MAT-SEC-1",
            name="Material Seguranca",
            unit=self.unit,
        )
        self.central = StockLocation.objects.create(
            code="CENTRAL-SEC",
            name="Central Seguranca",
            location_type=StockLocationType.CENTRAL,
        )
        self.movement = register_stock_movement(
            material=self.material,
            location=self.central,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
            created_by=self.superuser,
        )
        self.balance = StockBalance.objects.get(material=self.material, location=self.central)

    def test_quick_transfer_and_available_balance_require_stock_permissions(self):
        self.client.force_login(self.staff_no_perms)

        quick_transfer_url = reverse("admin:stock_stockbalance_quick_transfer", args=[self.balance.pk])
        self.assertEqual(self.client.get(quick_transfer_url).status_code, 403)
        self.assertEqual(
            self.client.post(quick_transfer_url, {"quantity": "1"}).status_code,
            403,
        )

        available_url = reverse("admin:stock_stockmovement_available_balance")
        self.assertEqual(
            self.client.get(
                available_url,
                {"material": self.material.pk, "location": self.central.pk},
            ).status_code,
            403,
        )

        # Granting view_stockbalance allows available_balance, still blocks quick_transfer.
        view_perm = Permission.objects.get(codename="view_stockbalance")
        self.staff_no_perms.user_permissions.add(view_perm)
        self.assertEqual(
            self.client.get(
                available_url,
                {"material": self.material.pk, "location": self.central.pk},
            ).status_code,
            200,
        )
        self.assertEqual(self.client.get(quick_transfer_url).status_code, 403)

    def test_quick_transfer_404_and_available_balance_invalid_ids_do_not_500(self):
        self.client.force_login(self.superuser)

        missing_url = reverse("admin:stock_stockbalance_quick_transfer", args=[999999])
        self.assertEqual(self.client.get(missing_url).status_code, 404)

        available_url = reverse("admin:stock_stockmovement_available_balance")
        response = self.client.get(available_url, {"material": "abc", "location": "xyz"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["available_quantity"], "0")

    def test_stock_balance_admin_blocks_manual_add_edit_and_delete(self):
        self.client.force_login(self.superuser)

        self.assertEqual(self.client.get(reverse("admin:stock_stockbalance_add")).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("admin:stock_stockbalance_change", args=[self.balance.pk]),
                {"quantity": "999"},
            ).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(
                reverse("admin:stock_stockbalance_delete", args=[self.balance.pk]),
                {"post": "yes"},
            ).status_code,
            403,
        )

        self.balance.refresh_from_db()
        self.assertEqual(self.balance.quantity, Decimal("10"))

        request = RequestFactory().get("/admin/stock/stockbalance/")
        request.user = self.superuser
        admin_instance = StockBalanceAdmin(StockBalance, AdminSite())
        self.assertNotIn("delete_selected", admin_instance.get_actions(request))

    def test_stock_movement_admin_blocks_delete(self):
        self.client.force_login(self.superuser)

        self.assertEqual(
            self.client.post(
                reverse("admin:stock_stockmovement_delete", args=[self.movement.pk]),
                {"post": "yes"},
            ).status_code,
            403,
        )
        self.assertTrue(StockMovement.objects.filter(pk=self.movement.pk).exists())

        request = RequestFactory().get("/admin/stock/stockmovement/")
        request.user = self.superuser
        admin_instance = StockMovementAdmin(StockMovement, AdminSite())
        self.assertNotIn("delete_selected", admin_instance.get_actions(request))

    def test_confirmed_import_inlines_are_read_only(self):
        request = RequestFactory().get("/admin/")
        request.user = self.superuser
        site = AdminSite()

        for parent_model, inline_cls in (
            (InitialStockImport, InitialStockImportItemInline),
            (StockImport, StockImportItemInline),
            (StockTransferImport, StockTransferImportItemInline),
        ):
            inline = inline_cls(parent_model, site)
            confirmed_parent = parent_model(status="CONFIRMED")
            draft_parent = parent_model(status="DRAFT")

            with self.subTest(inline=inline_cls.__name__):
                self.assertFalse(inline.has_add_permission(request, confirmed_parent))
                self.assertFalse(inline.has_change_permission(request, confirmed_parent))
                self.assertFalse(inline.has_delete_permission(request, confirmed_parent))
                self.assertTrue(inline.has_change_permission(request, draft_parent))
