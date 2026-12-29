from datetime import date, timedelta
from decimal import Decimal
import importlib.util
from io import BytesIO
from unittest import mock
import warnings

from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db.models import CheckConstraint
from django.templatetags.static import static
from django.test import TestCase
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.deprecation import RemovedInDjango60Warning
from openpyxl import Workbook

from billing.models import MeasurementLine, MeasurementPeriod, WorkflowStatus
from catalog.models import BudgetItem, Unit
from core.models import Client, Project
from stock.models import (
    InitialStockImport,
    InitialStockImportItemStatus,
    InitialStockImportStatus,
    Material,
    MaterialAlias,
    MeasurementMaterial,
    MeasurementStockConsumption,
    StockBalance,
    StockImport,
    StockImportItemStatus,
    StockImportStatus,
    StockLocation,
    StockLocationType,
    StockMovement,
    StockMovementType,
    StockTransferImport,
    StockTransferImportItemStatus,
)
from stock.initial_import import confirm_initial_stock_import, parse_initial_stock_file
from stock.purchase_import import confirm_stock_import, match_import_items, parse_stock_import_file, prepare_stock_import_items
from stock.services import register_stock_movement
from stock.stock_transfer import transfer_stock_between_locations, validate_stock_transfer
from stock.stock_reports import (
    get_stock_by_location_report,
    get_stock_by_material_report,
    get_stock_movements_report,
    get_stock_summary_report,
)
from stock.transfer_import import confirm_stock_transfer_import, parse_stock_transfer_file, prepare_stock_transfer_items


class StockCoreTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(code="un", name="Unidade")
        self.client_obj = Client.objects.create(name="Cliente Estoque")
        self.project = Project.objects.create(name="Obra Estoque", client=self.client_obj)
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin-stock",
            password="secret123",
            email="admin-stock@example.com",
        )

    def test_create_material(self):
        material = Material.objects.create(
            code="MAT-001",
            name="Cabo flexivel 2,5mm",
            brand="Prysmian",
            unit=self.unit,
        )

        self.assertEqual(str(material), "MAT-001 - Cabo flexivel 2,5mm")
        self.assertEqual(material.brand, "Prysmian")
        self.assertTrue(material.is_active)

    def test_create_central_stock_location(self):
        location = StockLocation.objects.create(
            code="CENTRAL",
            name="Estoque central",
            location_type=StockLocationType.CENTRAL,
        )

        self.assertIsNone(location.project_id)
        self.assertEqual(location.location_type, StockLocationType.CENTRAL)

    def test_create_project_stock_location(self):
        location = StockLocation.objects.create(
            code="OBRA-01",
            name="Almoxarifado da obra",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )

        self.assertEqual(location.project, self.project)
        self.assertEqual(location.location_type, StockLocationType.PROJECT)

    def test_stock_entry_creates_balance_and_movement(self):
        material = self._create_material()
        location = self._create_central_location()

        movement = register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
            note="entrada inicial",
        )

        balance = StockBalance.objects.get(material=material, location=location)
        self.assertEqual(balance.quantity, Decimal("10.000"))
        self.assertEqual(movement.balance_after, Decimal("10.000"))
        self.assertEqual(movement.note, "entrada inicial")

    def test_positive_adjustment_increases_balance(self):
        material = self._create_material()
        location = self._create_central_location()
        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.ADJUST_POSITIVE,
            quantity=Decimal("2.5"),
        )

        balance = StockBalance.objects.get(material=material, location=location)
        self.assertEqual(balance.quantity, Decimal("12.500"))
        self.assertEqual(StockMovement.objects.filter(material=material, location=location).count(), 2)

    def test_negative_adjustment_decreases_balance(self):
        material = self._create_material()
        location = self._create_central_location()
        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        movement = register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.ADJUST_NEGATIVE,
            quantity=Decimal("3"),
        )

        balance = StockBalance.objects.get(material=material, location=location)
        self.assertEqual(balance.quantity, Decimal("7.000"))
        self.assertEqual(movement.balance_after, Decimal("7.000"))

    def test_movement_cannot_make_balance_negative(self):
        material = self._create_material()
        location = self._create_central_location()

        with self.assertRaisesMessage(ValidationError, "saldo de estoque negativo"):
            register_stock_movement(
                material=material,
                location=location,
                movement_type=StockMovementType.OUT,
                quantity=Decimal("1"),
            )

        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.filter(material=material, location=location).exists())

    def test_admin_available_balance_endpoint_returns_current_and_after_quantities(self):
        self.client.force_login(self.user)
        material = self._create_material()
        location = self._create_central_location()
        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        response = self.client.get(
            reverse("admin:stock_stockmovement_available_balance"),
            {
                "material": str(material.id),
                "location": str(location.id),
                "movement_type": StockMovementType.OUT,
                "quantity": "3",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["available_quantity"], "10.000")
        self.assertEqual(response.json()["balance_after"], "7.000")

    def test_admin_movement_add_form_includes_transfer_destination(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse("admin:stock_stockmovement_add"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="target_location"')
        self.assertContains(response, static("stock/admin_stock_movement.css"))
        self.assertContains(response, static("stock/admin_stock_movement.js"))
        css_path = finders.find("stock/admin_stock_movement.css")
        self.assertIsNotNone(css_path)
        with open(css_path, encoding="utf-8") as css_file:
            self.assertIn(".field-target_location.stock-transfer-visible", css_file.read())

    def test_admin_available_balance_endpoint_calculates_transfer_origin_balance_after(self):
        self.client.force_login(self.user)
        material = self._create_material()
        location = self._create_central_location()
        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        response = self.client.get(
            reverse("admin:stock_stockmovement_available_balance"),
            {
                "material": str(material.id),
                "location": str(location.id),
                "movement_type": StockMovementType.TRANSFER,
                "quantity": "4",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["available_quantity"], "10.000")
        self.assertEqual(response.json()["balance_after"], "6.000")

    def test_admin_add_movement_uses_service_to_calculate_balance_after(self):
        self.client.force_login(self.user)
        material = self._create_material()
        location = self._create_central_location()
        register_stock_movement(
            material=material,
            location=location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        response = self.client.post(
            reverse("admin:stock_stockmovement_add"),
            {
                "material": str(material.id),
                "location": str(location.id),
                "movement_type": StockMovementType.OUT,
                "quantity": "4.000",
                "note": "saida via admin",
                "_save": "Salvar",
            },
        )

        self.assertEqual(response.status_code, 302)
        balance = StockBalance.objects.get(material=material, location=location)
        movement = StockMovement.objects.latest("id")
        self.assertEqual(balance.quantity, Decimal("6.000"))
        self.assertEqual(movement.balance_after, Decimal("6.000"))
        self.assertEqual(movement.created_by, self.user)
        self.assertEqual(movement.note, "saida via admin")

    def test_admin_add_transfer_updates_origin_and_destination_balances(self):
        self.client.force_login(self.user)
        material = self._create_material()
        origin = self._create_central_location()
        destination = StockLocation.objects.create(
            code="OBRA-01",
            name="Almoxarifado da obra",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )
        register_stock_movement(
            material=material,
            location=origin,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        response = self.client.post(
            reverse("admin:stock_stockmovement_add"),
            {
                "material": str(material.id),
                "location": str(origin.id),
                "target_location": str(destination.id),
                "movement_type": StockMovementType.TRANSFER,
                "quantity": "4.000",
                "note": "transferencia para obra",
                "_save": "Salvar",
            },
        )

        self.assertEqual(response.status_code, 302)
        movement = StockMovement.objects.latest("id")
        self.assertEqual(movement.target_location, destination)
        self.assertEqual(movement.balance_after, Decimal("6.000"))
        self.assertEqual(
            StockBalance.objects.get(material=material, location=origin).quantity,
            Decimal("6.000"),
        )
        self.assertEqual(
            StockBalance.objects.get(material=material, location=destination).quantity,
            Decimal("4.000"),
        )

    def test_quick_transfer_with_sufficient_balance(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))

        movement = transfer_stock_between_locations(
            material=material,
            origin=origin,
            destination=destination,
            quantity=Decimal("4"),
            user=self.user,
            note="envio rapido",
        )

        self.assertEqual(movement.movement_type, StockMovementType.TRANSFER)
        self.assertEqual(movement.created_by, self.user)
        self.assertIn("envio rapido", movement.note)
        self.assertEqual(StockBalance.objects.get(material=material, location=origin).quantity, Decimal("6.000"))
        self.assertEqual(StockBalance.objects.get(material=material, location=destination).quantity, Decimal("4.000"))

    def test_quick_transfer_creates_destination_balance_when_missing(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))

        transfer_stock_between_locations(material=material, origin=origin, destination=destination, quantity=Decimal("4"))

        self.assertEqual(StockBalance.objects.get(material=material, location=destination).quantity, Decimal("4.000"))

    def test_quick_transfer_blocks_same_origin_and_destination(self):
        material = self._create_material()
        origin = self._create_central_location()

        with self.assertRaisesMessage(ValidationError, "Origem e destino nao podem ser o mesmo local"):
            validate_stock_transfer(material=material, origin=origin, destination=origin, quantity=Decimal("1"))

    def test_quick_transfer_blocks_empty_quantity(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()

        with self.assertRaisesMessage(ValidationError, "Quantidade deve ser maior que zero"):
            validate_stock_transfer(material=material, origin=origin, destination=destination, quantity="")

    def test_quick_transfer_blocks_zero_quantity(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()

        with self.assertRaisesMessage(ValidationError, "Quantidade deve ser maior que zero"):
            validate_stock_transfer(material=material, origin=origin, destination=destination, quantity=Decimal("0"))

    def test_quick_transfer_blocks_negative_quantity(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()

        with self.assertRaisesMessage(ValidationError, "Quantidade deve ser maior que zero"):
            validate_stock_transfer(material=material, origin=origin, destination=destination, quantity=Decimal("-1"))

    def test_quick_transfer_blocks_quantity_greater_than_origin_balance(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("2"))

        with self.assertRaisesMessage(ValidationError, "Saldo insuficiente"):
            transfer_stock_between_locations(material=material, origin=origin, destination=destination, quantity=Decimal("3"))

    def test_quick_transfer_unit_comes_from_material(self):
        material = self._create_material()

        self.assertEqual(material.unit, material.unit)

    def test_quick_transfer_blocks_fractional_quantity_for_indivisible_unit(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("2"))

        with self.assertRaisesMessage(ValidationError, "Unidade indivisivel"):
            transfer_stock_between_locations(material=material, origin=origin, destination=destination, quantity=Decimal("1.5"))

    def test_quick_transfer_is_atomic_when_movement_fails(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))

        with mock.patch("stock.stock_transfer.register_stock_movement", side_effect=ValidationError("falha simulada")):
            with self.assertRaisesMessage(ValidationError, "falha simulada"):
                transfer_stock_between_locations(
                    material=material,
                    origin=origin,
                    destination=destination,
                    quantity=Decimal("4"),
                )

        self.assertEqual(StockBalance.objects.get(material=material, location=origin).quantity, Decimal("10.000"))
        self.assertFalse(StockBalance.objects.filter(material=material, location=destination).exists())

    def test_quick_transfer_revalidates_balance_at_confirmation(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("2"))

        with self.assertRaisesMessage(ValidationError, "Saldo insuficiente"):
            transfer_stock_between_locations(material=material, origin=origin, destination=destination, quantity=Decimal("3"))

    def test_quick_transfer_does_not_use_initial_or_purchase_movements(self):
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))

        transfer_stock_between_locations(material=material, origin=origin, destination=destination, quantity=Decimal("4"))

        self.assertFalse(StockMovement.objects.filter(movement_type=StockMovementType.INITIAL_IN).exists())
        self.assertFalse(StockMovement.objects.filter(movement_type=StockMovementType.PURCHASE_IN).exists())

    def test_quick_transfer_admin_action_opens_form(self):
        self.client.force_login(self.user)
        material = self._create_material()
        origin = self._create_central_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))
        balance = StockBalance.objects.get(material=material, location=origin)

        response = self.client.post(
            reverse("admin:stock_stockbalance_changelist"),
            {
                "action": "quick_transfer_selected_balance",
                "_selected_action": [str(balance.pk)],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(f"/{balance.pk}/quick-transfer/", response["Location"])

    def test_quick_transfer_admin_form_renders_template(self):
        self.client.force_login(self.user)
        material = self._create_material()
        origin = self._create_central_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))
        balance = StockBalance.objects.get(material=material, location=origin)

        response = self.client.get(reverse("admin:stock_stockbalance_quick_transfer", args=[balance.pk]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Transferir saldo selecionado")
        self.assertContains(response, "Confirmar transferencia")

    def test_quick_transfer_admin_view_calls_service(self):
        self.client.force_login(self.user)
        material = self._create_material()
        origin = self._create_central_location()
        destination = self._create_project_location()
        register_stock_movement(material=material, location=origin, movement_type=StockMovementType.IN, quantity=Decimal("10"))
        balance = StockBalance.objects.get(material=material, location=origin)

        with mock.patch("stock.admin.transfer_stock_between_locations") as mocked_transfer:
            mocked_transfer.return_value = StockMovement.objects.create(
                material=material,
                location=origin,
                target_location=destination,
                movement_type=StockMovementType.TRANSFER,
                quantity=Decimal("1"),
                balance_after=Decimal("9"),
                created_by=self.user,
            )
            response = self.client.post(
                reverse("admin:stock_stockbalance_quick_transfer", args=[balance.pk]),
                {
                    "destination": str(destination.pk),
                    "quantity": "1",
                    "note": "teste admin",
                },
            )

        self.assertEqual(response.status_code, 302)
        mocked_transfer.assert_called_once()

    def test_mvp_admin_hides_advanced_stock_features(self):
        hidden_admin_routes = (
            "admin:stock_materialrequest_changelist",
            "admin:stock_purchaserequest_changelist",
            "admin:stock_measurementmaterial_changelist",
            "admin:stock_measurementstockconsumption_changelist",
        )

        for route in hidden_admin_routes:
            with self.assertRaises(NoReverseMatch):
                reverse(route)

    def test_mvp_measurement_material_does_not_auto_consume_stock(self):
        material = self._create_material()
        project_location = self._create_project_location()
        period = self._create_measurement_period()
        register_stock_movement(
            material=material,
            location=project_location,
            movement_type=StockMovementType.IN,
            quantity=Decimal("10"),
        )

        MeasurementMaterial.objects.create(
            measurement=period,
            material=material,
            stock_location=project_location,
            quantity=Decimal("3"),
        )

        self.assertFalse(MeasurementStockConsumption.objects.exists())
        self.assertEqual(
            StockBalance.objects.get(material=material, location=project_location).quantity,
            Decimal("10.000"),
        )

    def test_measurement_material_in_finalized_period_does_not_auto_consume(self):
        material = self._create_material()
        project_location = self._create_project_location()
        period = self._create_measurement_period()
        period.workflow_status = WorkflowStatus.FINALIZED
        period.save(update_fields=["workflow_status"])
        register_stock_movement(material=material, location=project_location, movement_type=StockMovementType.IN, quantity=Decimal("10"))

        MeasurementMaterial.objects.create(
            measurement=period,
            material=material,
            stock_location=project_location,
            quantity=Decimal("3"),
        )

        self.assertEqual(
            StockBalance.objects.get(material=material, location=project_location).quantity,
            Decimal("10.000"),
        )
        self.assertFalse(MeasurementStockConsumption.objects.exists())

    def test_django6_check_constraints_use_condition_without_deprecation_warnings(self):
        import ast
        from pathlib import Path
        from django.conf import settings

        legacy_calls = []
        model_files = sorted(
            set(Path(settings.BASE_DIR).glob("**/models.py"))
            | set(Path(settings.BASE_DIR).glob("**/models/*.py"))
        )
        for models_file in model_files:
            tree = ast.parse(models_file.read_text(encoding="utf-8"), filename=str(models_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func_name = (
                    node.func.attr
                    if isinstance(node.func, ast.Attribute)
                    else getattr(node.func, "id", "")
                )
                if func_name == "CheckConstraint" and any(kw.arg == "check" for kw in node.keywords):
                    legacy_calls.append(f"{models_file.relative_to(settings.BASE_DIR)}:{node.lineno}")
        self.assertEqual(legacy_calls, [])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", RemovedInDjango60Warning)
            for model in apps.get_models():
                for constraint in model._meta.constraints:
                    if isinstance(constraint, CheckConstraint):
                        self.assertIsNotNone(
                            constraint.condition,
                            f"{model._meta.label}.{constraint.name} deve definir condition.",
                        )
        django6_warnings = [w for w in caught if issubclass(w.category, RemovedInDjango60Warning)]
        self.assertEqual(django6_warnings, [])

    def test_archived_stock_modules_and_assets_are_removed(self):
        self.assertIsNone(importlib.util.find_spec("stock.material_request"))
        self.assertIsNone(importlib.util.find_spec("stock.material_request_processing"))
        self.assertIsNone(finders.find("stock/admin_measurement_material.js"))

    def _create_material(self):
        return Material.objects.create(code="MAT-001", name="Cabo flexivel 2,5mm", unit=self.unit)

    def _create_central_location(self):
        return StockLocation.objects.create(
            code="CENTRAL",
            name="Estoque central",
            location_type=StockLocationType.CENTRAL,
        )

    def _create_project_location(self):
        return StockLocation.objects.create(
            code="OBRA-01",
            name="Almoxarifado da obra",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )

    def _create_measurement_period(self):
        return MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 1, 1),
            start_date=date(2026, 1, 1),
            end_date=date(2026, 1, 31),
        )

    def _create_measurement_period_with_line(self):
        period = self._create_measurement_period()
        item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Servico teste",
            unit=self.unit,
            qty_contracted=Decimal("100"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind="CONTRACTED",
            item=item,
            qty_period=Decimal("1"),
        )
        return period


class StockSimpleReportsTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(code="un", name="Unidade")
        self.client_obj = Client.objects.create(name="Cliente Relatorios")
        self.project = Project.objects.create(name="Obra Relatorios", client=self.client_obj)
        user_model = get_user_model()
        self.staff_user = user_model.objects.create_superuser(
            username="stock-report-admin",
            password="secret123",
            email="stock-report-admin@example.com",
        )
        self.normal_user = user_model.objects.create_user(username="stock-report-user", password="secret123")
        self.central = StockLocation.objects.create(
            code="CENTRAL-REL",
            name="Estoque central relatorios",
            location_type=StockLocationType.CENTRAL,
        )
        self.project_location = StockLocation.objects.create(
            code="OBRA-REL",
            name="Almoxarifado relatorios",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )
        self.material = Material.objects.create(
            code="MAT-REL-001",
            name="Tubo PVC 100mm",
            category="Hidrosanitario",
            subcategory="Tubos",
            brand="Tigre",
            unit=self.unit,
        )
        self.other_material = Material.objects.create(
            code="MAT-REL-002",
            name="Joelho 90mm",
            category="Hidrosanitario",
            subcategory="Conexoes",
            brand="Amanco",
            unit=self.unit,
        )
        self.zero_material = Material.objects.create(
            code="MAT-REL-003",
            name="Registro gaveta",
            category="Hidrosanitario",
            subcategory="Registros",
            brand="Deca",
            unit=self.unit,
        )
        StockBalance.objects.create(material=self.material, location=self.central, quantity=Decimal("30"))
        StockBalance.objects.create(material=self.material, location=self.project_location, quantity=Decimal("10"))
        StockBalance.objects.create(material=self.other_material, location=self.central, quantity=Decimal("0"))
        self.purchase_movement = register_stock_movement(
            material=self.other_material,
            location=self.project_location,
            movement_type=StockMovementType.PURCHASE_IN,
            quantity=Decimal("5"),
            created_by=self.staff_user,
            note="compra relatorio",
        )
        self.transfer_movement = register_stock_movement(
            material=self.material,
            location=self.central,
            target_location=self.project_location,
            movement_type=StockMovementType.TRANSFER,
            quantity=Decimal("3"),
            created_by=self.staff_user,
            note="transferencia relatorio",
        )
        old_date = timezone.now() - timedelta(days=5)
        StockMovement.objects.filter(pk=self.purchase_movement.pk).update(occurred_at=old_date)

    def test_location_report_lists_correct_balances(self):
        report = get_stock_by_location_report({"stock_location": str(self.central.id)})

        rows = report["rows"]
        self.assertEqual([row["material_name"] for row in rows], ["Tubo PVC 100mm"])
        self.assertEqual(rows[0]["quantity"], Decimal("27.000"))

    def test_location_report_respects_location_filter(self):
        report = get_stock_by_location_report({"stock_location": str(self.project_location.id)})

        self.assertEqual({row["location"].id for row in report["rows"]}, {self.project_location.id})

    def test_location_report_hides_zero_balances_by_default(self):
        report = get_stock_by_location_report({"stock_location": str(self.central.id)})

        self.assertNotIn("Joelho 90mm", [row["material_name"] for row in report["rows"]])

    def test_location_report_can_show_zero_balances(self):
        report = get_stock_by_location_report({"stock_location": str(self.central.id), "show_zero": "1"})

        names = [row["material_name"] for row in report["rows"]]
        self.assertIn("Joelho 90mm", names)
        self.assertIn("Registro gaveta", names)

    def test_material_report_lists_balance_by_location(self):
        report = get_stock_by_material_report({"material": str(self.material.id), "show_zero": "1"})

        locations = {row["location"].id for row in report["rows"]}
        self.assertEqual(locations, {self.central.id, self.project_location.id})

    def test_material_report_calculates_total(self):
        report = get_stock_by_material_report({"material": str(self.material.id)})

        self.assertEqual(report["total_quantity"], Decimal("40.000"))
        self.assertEqual(report["unit"], "un")

    def test_movements_report_lists_stock_movements(self):
        report = get_stock_movements_report({})

        self.assertEqual(report["count"], 2)
        self.assertIn("transferencia relatorio", [row["note"] for row in report["rows"]])

    def test_movements_report_respects_date_filter(self):
        today = timezone.localdate().isoformat()
        report = get_stock_movements_report({"date_from": today})

        self.assertEqual(report["count"], 1)
        self.assertEqual(report["rows"][0]["movement_type_code"], StockMovementType.TRANSFER)

    def test_movements_report_respects_material_filter(self):
        report = get_stock_movements_report({"material": str(self.material.id)})

        self.assertEqual(report["count"], 1)
        self.assertEqual(report["rows"][0]["material"], self.material)

    def test_movements_report_respects_stock_location_filter(self):
        report = get_stock_movements_report({"stock_location": str(self.project_location.id)})

        self.assertEqual(report["count"], 2)

    def test_summary_report_shows_basic_counters(self):
        summary = get_stock_summary_report({})

        self.assertEqual(summary["total_materials"], 3)
        self.assertEqual(summary["total_locations"], 2)
        self.assertEqual(summary["positive_balance_items"], 3)
        self.assertEqual(summary["movement_count"], 2)

    def test_report_views_require_staff_user(self):
        response = self.client.get(reverse("stock:reports_home"))
        self.assertEqual(response.status_code, 302)

        self.client.login(username="stock-report-user", password="secret123")
        response = self.client.get(reverse("stock:reports_home"))
        self.assertEqual(response.status_code, 302)

    def test_report_views_render_for_staff_user(self):
        self.client.login(username="stock-report-admin", password="secret123")

        response = self.client.get(reverse("stock:report_by_location"), {"stock_location": self.central.id})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Tubo PVC 100mm")

    def test_reports_do_not_change_balances_or_create_movements(self):
        balance_snapshot = list(StockBalance.objects.order_by("id").values_list("id", "quantity"))
        movement_count = StockMovement.objects.count()
        self.client.login(username="stock-report-admin", password="secret123")

        self.client.get(reverse("stock:report_by_location"), {"stock_location": self.central.id, "show_zero": "1"})
        self.client.get(reverse("stock:report_by_material"), {"material": self.material.id})
        self.client.get(reverse("stock:report_movements"), {"material": self.material.id})

        self.assertEqual(balance_snapshot, list(StockBalance.objects.order_by("id").values_list("id", "quantity")))
        self.assertEqual(StockMovement.objects.count(), movement_count)

    def test_location_report_returns_predictable_order(self):
        report = get_stock_by_location_report({"stock_location": str(self.central.id), "show_zero": "1"})

        self.assertEqual(
            [row["material_name"] for row in report["rows"]],
            ["Joelho 90mm", "Registro gaveta", "Tubo PVC 100mm"],
        )


class InitialStockImportTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(name="Cliente Carga Inicial")
        self.project = Project.objects.create(name="Obra Carga Inicial", client=self.client_obj)
        self.central_location = StockLocation.objects.create(
            code="CENTRAL-INI",
            name="Estoque Central da Empresa",
            location_type=StockLocationType.CENTRAL,
        )
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="initial-stock", password="secret123")

    def test_import_valid_xlsx_file(self):
        import_batch = self._create_import(
            self._xlsx_file(
                "estoque.xlsx",
                [
                    ["CODIGO_ITEM", "DESCRICAO", "UNIDADE", "ESTOQUE_EMPRESA"],
                    ["01.01.0004", "Tubo 100mm", "VARA", 3],
                ],
            )
        )

        item = import_batch.items.get()
        self.assertEqual(item.original_code, "01.01.0004")
        self.assertEqual(item.original_quantity, Decimal("3.000"))
        self.assertEqual(item.status, InitialStockImportItemStatus.NEW_MATERIAL)

    def test_import_valid_csv_file(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 40mm,VARA,0\n")
        )

        item = import_batch.items.get()
        self.assertEqual(item.original_description, "Tubo 40mm")
        self.assertEqual(item.confirmed_quantity, Decimal("0"))

    def test_confirm_creates_material_with_positive_stock(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        material = Material.objects.get(code="01")
        self.assertEqual(material.name, "Tubo 100mm")
        self.assertEqual(material.unit.code, "VARA")

    def test_confirm_creates_material_with_zero_stock(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n02,Joelho 100mm,UN,0\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        self.assertTrue(Material.objects.filter(code="02", name="Joelho 100mm").exists())

    def test_zero_stock_does_not_create_movement(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n02,Joelho 100mm,UN,0\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        self.assertFalse(StockMovement.objects.exists())

    def test_positive_stock_creates_initial_in_movement(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        movement = StockMovement.objects.get()
        self.assertEqual(movement.movement_type, StockMovementType.INITIAL_IN)
        self.assertEqual(movement.quantity, Decimal("3.000"))

    def test_central_stock_balance_is_updated(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        material = Material.objects.get(code="01")
        balance = StockBalance.objects.get(material=material, location=self.central_location)
        self.assertEqual(balance.quantity, Decimal("3.000"))

    def test_unconfirmed_import_does_not_change_stock_balance(self):
        self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        self.assertFalse(Material.objects.exists())
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_confirmed_import_cannot_be_confirmed_again(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )
        confirm_initial_stock_import(import_batch, user=self.user)

        with self.assertRaisesMessage(ValidationError, "Importacao ja confirmada"):
            confirm_initial_stock_import(import_batch, user=self.user)

        self.assertEqual(StockMovement.objects.count(), 1)

    def test_existing_material_is_not_duplicated(self):
        unit = Unit.objects.create(code="VARA", name="VARA")
        Material.objects.create(code="01", name="Tubo existente", unit=unit)
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        self.assertEqual(Material.objects.filter(code="01").count(), 1)

    def test_existing_material_is_reused_by_code(self):
        unit = Unit.objects.create(code="VARA", name="VARA")
        material = Material.objects.create(code="01", name="Tubo existente", unit=unit)
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )
        item = import_batch.items.get()

        self.assertEqual(item.material, material)

    def test_negative_quantity_marks_item_as_error(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,-2\n")
        )
        item = import_batch.items.get()

        self.assertEqual(item.status, InitialStockImportItemStatus.ERROR)
        with self.assertRaisesMessage(ValidationError, "Quantidade negativa"):
            confirm_initial_stock_import(import_batch, user=self.user)

    def test_empty_quantity_creates_material_without_entry(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        self.assertTrue(Material.objects.filter(code="01").exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_stock_movement_uses_material_unit(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        movement = StockMovement.objects.get()
        self.assertEqual(movement.material.unit.code, "VARA")

    def test_ignored_item_does_not_create_material_or_movement(self):
        import_batch = self._create_import(
            self._csv_file("estoque.csv", "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n")
        )
        item = import_batch.items.get()
        item.status = InitialStockImportItemStatus.IGNORED
        item.save(update_fields=["status", "updated_at"])

        confirm_initial_stock_import(import_batch, user=self.user)

        self.assertFalse(Material.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

    def test_duplicate_header_and_observation_lines_do_not_break_import(self):
        import_batch = self._create_import(
            self._csv_file(
                "estoque.csv",
                (
                    "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n"
                    "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n"
                    ",Observacao,,\n"
                    "01,Tubo 100mm,VARA,3\n"
                ),
            )
        )

        self.assertEqual(import_batch.items.count(), 1)
        self.assertEqual(import_batch.items.get().original_code, "01")

    def test_status_and_counters_are_updated_on_confirmation(self):
        import_batch = self._create_import(
            self._csv_file(
                "estoque.csv",
                "CODIGO_ITEM,DESCRICAO,UNIDADE,ESTOQUE_EMPRESA\n01,Tubo 100mm,VARA,3\n02,Joelho,UN,0\n",
            )
        )

        confirm_initial_stock_import(import_batch, user=self.user)

        import_batch.refresh_from_db()
        self.assertEqual(import_batch.status, InitialStockImportStatus.CONFIRMED)
        self.assertEqual(import_batch.total_rows, 2)
        self.assertEqual(import_batch.total_materials_created, 2)
        self.assertEqual(import_batch.total_movements_created, 1)

    def _create_import(self, uploaded_file):
        import_batch = InitialStockImport.objects.create(
            original_file=uploaded_file,
            destination_location=self.central_location,
            created_by=self.user,
        )
        parse_initial_stock_file(import_batch)
        return import_batch

    def _csv_file(self, name, content):
        return SimpleUploadedFile(name, content.encode("utf-8"), content_type="text/csv")

    def _xlsx_file(self, name, rows):
        workbook = Workbook()
        sheet = workbook.active
        for row in rows:
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return SimpleUploadedFile(
            name,
            output.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


class StockImportTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(code="un", name="Unidade")
        self.meter_unit = Unit.objects.create(code="m", name="Metro")
        self.client_obj = Client.objects.create(name="Cliente Importacao")
        self.project = Project.objects.create(name="Obra Importacao", client=self.client_obj)
        self.material = Material.objects.create(code="MAT-001", name="Tubo PVC 100mm", unit=self.unit)
        self.alias_material = Material.objects.create(code="MAT-002", name="Adesivo CPVC / Aquaterm", unit=self.unit)
        self.central_location = StockLocation.objects.create(
            code="CENTRAL-IMP",
            name="Estoque central importacao",
            location_type=StockLocationType.CENTRAL,
        )
        self.project_location = StockLocation.objects.create(
            code="OBRA-IMP",
            name="Almoxarifado da obra importacao",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="import-user", password="secret123")

    def test_create_stock_import(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nTubo PVC 100mm,2\n"))

        self.assertEqual(import_batch.status, StockImportStatus.PENDING_REVIEW)
        self.assertEqual(import_batch.destination_location, self.central_location)
        self.assertEqual(import_batch.items.count(), 1)

    def test_parse_valid_csv_file(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,2,un\n")
        )
        item = import_batch.items.get()

        self.assertEqual(item.original_description, "Tubo PVC 100mm")
        self.assertEqual(item.original_quantity, Decimal("2.000"))
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def test_parse_valid_xlsx_file(self):
        import_batch = self._create_import(
            self._xlsx_file("pedido.xlsx", [["descricao", "quantidade"], ["Tubo PVC 100mm", 3]])
        )
        item = import_batch.items.get()

        self.assertEqual(item.original_description, "Tubo PVC 100mm")
        self.assertEqual(item.original_quantity, Decimal("3.000"))
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def test_parse_saves_brand_supplier_and_values(self):
        import_batch = self._create_import(
            self._csv_file(
                "pedido.csv",
                "descricao,marca,quantidade,valor_unitario,valor_total,fornecedor\n"
                "Tubo PVC 100mm,Astra,2,12,24,Comercial Maia\n",
            )
        )
        item = import_batch.items.get()

        self.assertEqual(item.original_brand, "Astra")
        self.assertEqual(item.original_supplier, "Comercial Maia")
        self.assertEqual(item.unit_price, Decimal("12.0000"))
        self.assertEqual(item.total_price, Decimal("24.00"))

    def test_blank_prices_do_not_block_import(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,valor_unitario,valor_total\nTubo PVC 100mm,2,,\n")
        )
        item = import_batch.items.get()

        self.assertEqual(item.status, StockImportItemStatus.OK)
        self.assertIsNone(item.unit_price)
        self.assertIsNone(item.total_price)

    def test_match_material_by_codigo_item(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "CODIGO_ITEM,QUANTIDADE\nMAT-001,2\n"))
        item = import_batch.items.get()

        self.assertEqual(item.original_code, "MAT-001")
        self.assertEqual(item.material, self.material)
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def test_match_material_by_exact_description(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nTubo PVC 100mm,2\n"))
        item = import_batch.items.get()

        self.assertEqual(item.material, self.material)

    def test_match_material_by_normalized_description(self):
        accented_material = Material.objects.create(code="MAT-003", name="Te soldavel", unit=self.unit)

        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nTê Soldável,2\n"))
        item = import_batch.items.get()

        self.assertEqual(item.material, accented_material)
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def test_match_material_by_alias(self):
        MaterialAlias.objects.create(material=self.alias_material, alias="Adesivo Aquaterm")

        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nAdesivo Aquaterm,5\n"))
        item = import_batch.items.get()

        self.assertEqual(item.material, self.alias_material)
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def test_marks_item_pending_when_material_not_found(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nRegistro gaveta,2\n"))
        item = import_batch.items.get()

        self.assertIsNone(item.material)
        self.assertEqual(item.status, StockImportItemStatus.PENDING_MATERIAL)

    def test_marks_item_pending_when_original_unit_diverges(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,60,m\n")
        )
        item = import_batch.items.get()

        self.assertEqual(item.material, self.material)
        self.assertEqual(item.status, StockImportItemStatus.PENDING_UNIT)
        self.assertIsNone(item.confirmed_quantity)

    def test_confirm_valid_import_generates_purchase_in_movement_and_central_balance(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,2,un\n"),
            destination_location=self.central_location,
        )

        confirmed = confirm_stock_import(import_batch, user=self.user)

        self.assertEqual(len(confirmed), 1)
        movement = StockMovement.objects.get()
        self.assertEqual(movement.movement_type, StockMovementType.PURCHASE_IN)
        self.assertEqual(movement.material, self.material)
        self.assertEqual(movement.location, self.central_location)
        self.assertEqual(
            StockBalance.objects.get(material=self.material, location=self.central_location).quantity,
            Decimal("2.000"),
        )
        import_batch.refresh_from_db()
        self.assertEqual(import_batch.status, StockImportStatus.CONFIRMED)

    def test_confirm_valid_import_updates_project_stock_balance(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,4,un\n"),
            destination_location=self.project_location,
        )

        confirm_stock_import(import_batch, user=self.user)

        self.assertEqual(
            StockBalance.objects.get(material=self.material, location=self.project_location).quantity,
            Decimal("4.000"),
        )
        self.assertFalse(StockBalance.objects.filter(material=self.material, location=self.central_location).exists())

    def test_blocks_duplicate_confirmation(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,2,un\n")
        )
        confirm_stock_import(import_batch, user=self.user)

        with self.assertRaisesMessage(ValidationError, "Importacao ja confirmada"):
            confirm_stock_import(import_batch, user=self.user)

        self.assertEqual(StockMovement.objects.count(), 1)

    def test_blocks_invalid_quantity(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nTubo PVC 100mm,abc\n"))

        item = import_batch.items.get()
        self.assertEqual(item.status, StockImportItemStatus.PENDING_QUANTITY)
        with self.assertRaisesMessage(ValidationError, "item pendente"):
            confirm_stock_import(import_batch, user=self.user)

    def test_marks_invalid_quantities_as_pending(self):
        cases = ["", "0", "-1", "abc"]
        for index, raw_quantity in enumerate(cases):
            with self.subTest(raw_quantity=raw_quantity):
                import_batch = self._create_import(
                    self._csv_file(f"pedido-{index}.csv", f"descricao,quantidade\nTubo PVC 100mm,{raw_quantity}\n")
                )
                item = import_batch.items.get()

                self.assertEqual(item.status, StockImportItemStatus.PENDING_QUANTITY)
                self.assertIn("Quantidade", item.error_message)

    def test_confirmed_quantity_uses_material_unit_not_file_unit_after_manual_adjustment(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,60,m\n")
        )
        item = import_batch.items.get()
        item.confirmed_quantity = Decimal("10")
        item.status = StockImportItemStatus.OK
        item.manual_adjustment = True
        item.save()

        confirm_stock_import(import_batch, user=self.user)

        movement = StockMovement.objects.get()
        self.assertEqual(movement.quantity, Decimal("10.000"))
        self.assertEqual(item.material.unit, self.unit)
        self.assertIn("Quantidade ajustada manualmente", movement.note)

    def test_unconfirmed_import_does_not_change_stock_balance(self):
        self._create_import(self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,2,un\n"))

        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_confirm_import_does_not_use_initial_or_transfer_movement_types(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade,unidade\nTubo PVC 100mm,2,un\n")
        )

        confirm_stock_import(import_batch, user=self.user)

        movement_types = set(StockMovement.objects.values_list("movement_type", flat=True))
        self.assertEqual(movement_types, {StockMovementType.PURCHASE_IN})
        self.assertNotIn(StockMovementType.INITIAL_IN, movement_types)
        self.assertNotIn(StockMovementType.TRANSFER, movement_types)

    def test_ignored_item_does_not_generate_stock_movement(self):
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade\nTubo PVC 100mm,2\nRegistro pendente,4\n")
        )
        ignored_item = import_batch.items.get(original_description="Registro pendente")
        ignored_item.status = StockImportItemStatus.IGNORED
        ignored_item.save(update_fields=["status", "updated_at"])
        prepare_stock_import_items(import_batch)

        confirmed = confirm_stock_import(import_batch, user=self.user)

        self.assertEqual(len(confirmed), 1)
        self.assertEqual(StockMovement.objects.count(), 1)
        ignored_item.refresh_from_db()
        self.assertIsNone(ignored_item.stock_movement_id)

    def test_confirmation_is_atomic_when_one_movement_fails(self):
        second_material = Material.objects.create(code="MAT-004", name="Joelho 90mm", unit=self.unit)
        import_batch = self._create_import(
            self._csv_file("pedido.csv", "descricao,quantidade\nTubo PVC 100mm,2\nJoelho 90mm,3\n")
        )
        original_register = register_stock_movement

        def fail_on_second_call(*args, **kwargs):
            if StockMovement.objects.exists():
                raise ValidationError("Falha simulada.")
            return original_register(*args, **kwargs)

        with mock.patch("stock.purchase_import.register_stock_movement", side_effect=fail_on_second_call):
            with self.assertRaisesMessage(ValidationError, "Falha simulada"):
                confirm_stock_import(import_batch, user=self.user)

        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())
        self.assertEqual(import_batch.items.filter(status=StockImportItemStatus.CONFIRMED).count(), 0)
        self.assertTrue(second_material.is_active)

    def test_match_import_items_after_manual_alias_creation(self):
        import_batch = self._create_import(self._csv_file("pedido.csv", "descricao,quantidade\nAdesivo Aquaterm,5\n"))
        item = import_batch.items.get()
        self.assertEqual(item.status, StockImportItemStatus.PENDING_MATERIAL)
        MaterialAlias.objects.create(material=self.alias_material, alias="Adesivo Aquaterm")

        match_import_items(import_batch)

        item.refresh_from_db()
        self.assertEqual(item.material, self.alias_material)
        self.assertEqual(item.status, StockImportItemStatus.OK)

    def _create_import(self, uploaded_file, *, destination_location=None):
        import_batch = StockImport.objects.create(
            original_file=uploaded_file,
            supplier="Fornecedor Teste",
            destination_location=destination_location or self.central_location,
            created_by=self.user,
        )
        parse_stock_import_file(import_batch)
        return import_batch

    def _csv_file(self, name, content):
        return SimpleUploadedFile(name, content.encode("utf-8"), content_type="text/csv")

    def _xlsx_file(self, name, rows):
        workbook = Workbook()
        sheet = workbook.active
        for row in rows:
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return SimpleUploadedFile(
            name,
            output.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


class StockTransferImportTests(TestCase):
    def setUp(self):
        self.unit = Unit.objects.create(code="UN", name="Unidade")
        self.meter_unit = Unit.objects.create(code="M", name="Metro")
        self.client_obj = Client.objects.create(name="Cliente Transferencia")
        self.project = Project.objects.create(name="Obra Transferencia", client=self.client_obj)
        user_model = get_user_model()
        self.user = user_model.objects.create_user(username="transfer-user", password="secret123")
        self.origin = StockLocation.objects.create(
            code="CENTRAL-TR",
            name="Estoque central transferencia",
            location_type=StockLocationType.CENTRAL,
        )
        self.destination = StockLocation.objects.create(
            code="OBRA-TR",
            name="Almoxarifado transferencia",
            location_type=StockLocationType.PROJECT,
            project=self.project,
        )
        self.material = Material.objects.create(code="TR-001", name="Tubo PVC 100mm", unit=self.unit)
        self.other_material = Material.objects.create(code="TR-002", name="Cabo Flexivel 2,5mm", unit=self.meter_unit)

    def test_import_valid_xlsx_transfer_file(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._xlsx_file("transferencia.xlsx", [["CODIGO_ITEM", "DESCRICAO", "QUANTIDADE"], ["TR-001", "Tubo", 10]])
        )

        items = parse_stock_transfer_file(transfer_import)

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].status, StockTransferImportItemStatus.OK)
        self.assertEqual(items[0].confirmed_quantity, Decimal("10.000"))

    def test_import_valid_csv_transfer_file(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,DESCRICAO,QUANTIDADE\nTR-001,Tubo PVC,10\n")
        )

        items = parse_stock_transfer_file(transfer_import)

        self.assertEqual(items[0].material, self.material)
        self.assertEqual(items[0].status, StockTransferImportItemStatus.OK)

    def test_identifies_material_by_code(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,2\n")

        self.assertEqual(item.material, self.material)

    def test_identifies_material_by_normalized_description(self):
        self._set_balance(self.other_material, self.origin, Decimal("20"))
        item = self._parsed_item("DESCRICAO,QUANTIDADE\ncabo flexivel 2 5mm,2\n")

        self.assertEqual(item.material, self.other_material)

    def test_identifies_material_by_alias(self):
        MaterialAlias.objects.create(material=self.material, alias="Tubo soldavel cem milimetros")
        self._set_balance(self.material, self.origin, Decimal("20"))
        item = self._parsed_item("DESCRICAO,QUANTIDADE\nTubo soldavel cem milimetros,2\n")

        self.assertEqual(item.material, self.material)

    def test_marks_pending_material_when_not_found(self):
        item = self._parsed_item("DESCRICAO,QUANTIDADE\nMaterial inexistente,2\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.PENDING_MATERIAL)

    def test_blocks_empty_quantity(self):
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.PENDING_QUANTITY)

    def test_blocks_zero_quantity(self):
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,0\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.PENDING_QUANTITY)

    def test_blocks_negative_quantity(self):
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,-1\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.PENDING_QUANTITY)

    def test_blocks_text_quantity(self):
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,dez\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.PENDING_QUANTITY)

    def test_marks_insufficient_stock(self):
        self._set_balance(self.material, self.origin, Decimal("2"))
        item = self._parsed_item("CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")

        self.assertEqual(item.status, StockTransferImportItemStatus.INSUFFICIENT_STOCK)
        self.assertIn("Saldo insuficiente", item.error_message)

    def test_blocks_same_origin_and_destination(self):
        with self.assertRaisesMessage(ValidationError, "Origem e destino devem ser diferentes"):
            StockTransferImport.objects.create(
                original_file=self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,1\n"),
                origin_location=self.origin,
                destination_location=self.origin,
            )

    def test_confirm_valid_transfer_updates_balances_and_creates_transfer_movement(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")
        )
        parse_stock_transfer_file(transfer_import)

        confirmed = confirm_stock_transfer_import(transfer_import, user=self.user)

        self.assertEqual(len(confirmed), 1)
        movement = StockMovement.objects.get()
        self.assertEqual(movement.movement_type, StockMovementType.TRANSFER)
        self.assertEqual(movement.location, self.origin)
        self.assertEqual(movement.target_location, self.destination)
        self.assertEqual(movement.quantity, Decimal("10.000"))
        self.assertEqual(StockBalance.objects.get(material=self.material, location=self.origin).quantity, Decimal("10.000"))
        self.assertEqual(StockBalance.objects.get(material=self.material, location=self.destination).quantity, Decimal("10.000"))

    def test_transfer_import_does_not_use_purchase_or_initial_movement_types(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")
        )
        parse_stock_transfer_file(transfer_import)

        confirm_stock_transfer_import(transfer_import, user=self.user)

        self.assertFalse(StockMovement.objects.filter(movement_type=StockMovementType.PURCHASE_IN).exists())
        self.assertFalse(StockMovement.objects.filter(movement_type=StockMovementType.INITIAL_IN).exists())

    def test_blocks_duplicate_confirmation(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")
        )
        parse_stock_transfer_file(transfer_import)
        confirm_stock_transfer_import(transfer_import, user=self.user)

        with self.assertRaisesMessage(ValidationError, "ja confirmada"):
            confirm_stock_transfer_import(transfer_import, user=self.user)

    def test_ignored_item_does_not_move_stock(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\nTR-XXX,5\n")
        )
        parse_stock_transfer_file(transfer_import)
        ignored = transfer_import.items.get(row_number=3)
        ignored.status = StockTransferImportItemStatus.IGNORED
        ignored.save(update_fields=["status", "updated_at"])

        confirm_stock_transfer_import(transfer_import, user=self.user)

        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertEqual(StockBalance.objects.get(material=self.material, location=self.origin).quantity, Decimal("10.000"))

    def test_confirmation_is_atomic_when_one_item_fails(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")
        )
        parse_stock_transfer_file(transfer_import)

        with mock.patch("stock.transfer_import.register_stock_movement", side_effect=ValidationError("falha simulada")):
            with self.assertRaisesMessage(ValidationError, "falha simulada"):
                confirm_stock_transfer_import(transfer_import, user=self.user)

        self.assertEqual(StockBalance.objects.get(material=self.material, location=self.origin).quantity, Decimal("20.000"))
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(transfer_import.items.get().transfer_movement_id)

    def test_balance_is_revalidated_at_confirmation(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        transfer_import = self._create_transfer_import(
            self._csv_file("transferencia.csv", "CODIGO_ITEM,QUANTIDADE\nTR-001,10\n")
        )
        parse_stock_transfer_file(transfer_import)
        self._set_balance(self.material, self.origin, Decimal("5"))

        with self.assertRaisesMessage(ValidationError, "Saldo insuficiente"):
            confirm_stock_transfer_import(transfer_import, user=self.user)

        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual(StockBalance.objects.get(material=self.material, location=self.origin).quantity, Decimal("5.000"))

    def test_unit_comes_from_material(self):
        self._set_balance(self.material, self.origin, Decimal("20"))
        item = self._parsed_item("CODIGO_ITEM,UNIDADE,QUANTIDADE\nTR-001,CX,2\n")

        self.assertEqual(item.unit, self.material.unit)

    def _parsed_item(self, csv_content):
        transfer_import = self._create_transfer_import(self._csv_file("transferencia.csv", csv_content))
        parse_stock_transfer_file(transfer_import)
        return transfer_import.items.get()

    def _create_transfer_import(self, uploaded_file):
        return StockTransferImport.objects.create(
            original_file=uploaded_file,
            origin_location=self.origin,
            destination_location=self.destination,
            created_by=self.user,
        )

    def _set_balance(self, material, location, quantity):
        StockBalance.objects.update_or_create(
            material=material,
            location=location,
            defaults={"quantity": Decimal(quantity).quantize(Decimal("0.001"))},
        )

    def _csv_file(self, name, content):
        return SimpleUploadedFile(name, content.encode("utf-8"), content_type="text/csv")

    def _xlsx_file(self, name, rows):
        workbook = Workbook()
        sheet = workbook.active
        for row in rows:
            sheet.append(row)
        output = BytesIO()
        workbook.save(output)
        output.seek(0)
        return SimpleUploadedFile(
            name,
            output.read(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )


