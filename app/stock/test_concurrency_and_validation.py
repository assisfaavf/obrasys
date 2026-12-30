from datetime import date
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from billing.models import MeasurementPeriod
from billing.services.measurement_lines import add_or_merge_contracted_line
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from stock.initial_import import (
    confirm_initial_stock_import,
    parse_initial_stock_file,
    validate_initial_stock_import,
)
from stock.issues import allocate_issue_item, confirm_issue, create_issue, return_issue_item, unlink_issue_allocation
from stock.models import (
    InitialStockImport,
    Material,
    ProjectStockSettings,
    StockBalance,
    StockImport,
    StockImportItemStatus,
    StockLocation,
    StockLocationType,
    StockMovement,
    StockMovementType,
    StockTransferImport,
    StockTransferImportItemStatus,
)
from stock.purchase_import import parse_stock_import_file
from stock.services import register_stock_movement
from stock.spreadsheet_utils import MAX_IMPORT_BYTES, parse_spreadsheet_decimal
from stock.stock_transfer import validate_stock_transfer
from stock.transfer_import import parse_stock_transfer_file

NFE_XML_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
  <NFe>
    <infNFe Id="NFe{key}" versao="4.00">
      <ide>
        <mod>55</mod>
        <serie>1</serie>
        <nNF>1234</nNF>
        <dhEmi>2026-05-10T10:00:00-03:00</dhEmi>
        <tpAmb>1</tpAmb>
      </ide>
      <emit>
        <CNPJ>12345678000199</CNPJ>
        <xNome>Fornecedor QA Ltda</xNome>
      </emit>
      <det nItem="1">
        <prod>
          <cProd>FORN-01</cProd>
          <xProd>Cabo Flexivel 2,5mm</xProd>
          <uCom>M</uCom>
          <qCom>10.0000</qCom>
          <vUnCom>2.5000</vUnCom>
          <vProd>25.00</vProd>
        </prod>
      </det>
    </infNFe>
  </NFe>
  <protNFe versao="4.00">
    <infProt>
      <tpAmb>1</tpAmb>
      <chNFe>{key}</chNFe>
      <cStat>100</cStat>
    </infProt>
  </protNFe>
</nfeProc>
"""


class StockConcurrencyAndValidationTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="stock-conc-super",
            password="secret123",
            email="stock-conc@example.com",
        )
        self.client.force_login(self.user)

        self.client_obj = Client.objects.create(name="Cliente Stock Conc")
        self.project_a = Project.objects.create(name="Obra A", client=self.client_obj)
        self.project_b = Project.objects.create(name="Obra B", client=self.client_obj)
        self.unit_un = Unit.objects.create(code="UN", name="Unidade")
        self.unit_m = Unit.objects.create(code="M", name="Metro")
        self.central = StockLocation.objects.create(
            code="CENTRAL-C",
            name="Central",
            location_type=StockLocationType.CENTRAL,
        )
        self.loc_a = StockLocation.objects.create(
            code="OBRA-A",
            name="Almoxarifado A",
            location_type=StockLocationType.PROJECT,
            project=self.project_a,
            application_issues_enabled=True,
        )
        self.loc_b = StockLocation.objects.create(
            code="OBRA-B",
            name="Almoxarifado B",
            location_type=StockLocationType.PROJECT,
            project=self.project_b,
            application_issues_enabled=True,
        )

    def test_transfer_acquires_locks_in_canonical_location_material_order(self):
        material = Material.objects.create(code="MAT-LOCK", name="Cabo Lock", unit=self.unit_m)
        register_stock_movement(
            material=material, location=self.central, movement_type=StockMovementType.IN, quantity=Decimal("20"),
        )
        register_stock_movement(
            material=material, location=self.loc_a, movement_type=StockMovementType.IN, quantity=Decimal("20"),
        )

        # Transfer from higher PK location to lower PK location must still succeed cleanly
        # and acquire locks in canonical ascending (location_id, material_id) order.
        higher_loc, lower_loc = (
            (self.loc_a, self.central) if self.loc_a.id > self.central.id else (self.central, self.loc_a)
        )
        acquired_pairs = []
        original_get_or_create = StockBalance.objects.get_queryset().get_or_create

        def spy_get_or_create(qs, *args, **kwargs):
            acquired_pairs.append((kwargs["location"].id, kwargs["material"].id))
            return original_get_or_create(*args, **kwargs)

        with patch("django.db.models.query.QuerySet.get_or_create", autospec=True, side_effect=spy_get_or_create):
            register_stock_movement(
                material=material,
                location=higher_loc,
                target_location=lower_loc,
                movement_type=StockMovementType.TRANSFER,
                quantity=Decimal("5"),
                created_by=self.user,
            )

        self.assertEqual(acquired_pairs, sorted(acquired_pairs))
        self.assertEqual(StockBalance.objects.get(material=material, location=higher_loc).quantity, Decimal("15.000"))
        self.assertEqual(StockBalance.objects.get(material=material, location=lower_loc).quantity, Decimal("25.000"))

    def test_duplicate_nfe_uploaded_under_different_project_redirects_without_404(self):
        key = "23260512345678000199550010000012341000012345"
        xml_bytes = NFE_XML_TEMPLATE.format(key=key).encode("utf-8")

        resp_a = self.client.post(
            reverse("stock:project_receipts", args=[self.project_a.pk]),
            {
                "action": "invoice",
                "invoice-destination": str(self.loc_a.pk),
                "invoice-received_on": "2026-05-11",
                "invoice-xml": SimpleUploadedFile("nfe.xml", xml_bytes, content_type="application/xml"),
            },
            follow=True,
        )
        self.assertEqual(resp_a.status_code, 200)

        resp_b = self.client.post(
            reverse("stock:project_receipts", args=[self.project_b.pk]),
            {
                "action": "invoice",
                "invoice-destination": str(self.loc_b.pk),
                "invoice-received_on": "2026-05-11",
                "invoice-xml": SimpleUploadedFile("nfe_dup.xml", xml_bytes, content_type="application/xml"),
            },
            follow=True,
        )
        self.assertEqual(resp_b.status_code, 200)
        self.assertContains(resp_b, "outro destino")

    def test_return_issue_blocks_inactive_warehouse_and_unlink_preserves_user(self):
        discipline = Discipline.objects.create(name="Eletrica Conc", code="ELC")
        site = ProjectLocation.objects.create(project=self.project_a, code="101", name="Apto 101")
        ProjectStockSettings.objects.create(project=self.project_a, warehouse=self.loc_a)
        mat = Material.objects.create(
            code="MAT-ISS", name="Caixa Conc", unit=self.unit_un, project=self.project_a,
        )
        budget_item = BudgetItem.objects.create(
            project=self.project_a,
            eap_code="1.1.01",
            description="Caixa Conc",
            unit=self.unit_un,
            qty_contracted=Decimal("20"),
            pu_material=Decimal("5"),
            pu_labor=Decimal("2"),
            discipline=discipline,
        )
        register_stock_movement(
            material=mat, location=self.loc_a, movement_type=StockMovementType.IN, quantity=Decimal("20"),
        )
        period = MeasurementPeriod.objects.create(
            project=self.project_a,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        line, _ = add_or_merge_contracted_line(
            period=period, item=budget_item, location=site, qty_period=Decimal("5"), created_by=self.user,
        )
        history = line.histories.first()

        issue = create_issue(
            request_id=uuid4(),
            location=self.loc_a,
            header={
                "project_location": site,
                "discipline": discipline,
                "application_date": date(2026, 5, 10),
                "responsible": "Encarregado",
            },
            lines=[(mat, Decimal("5"))],
            user=self.user,
        )
        issue_item = issue.items.get()
        confirm_issue(issue.pk, {issue_item.pk: Decimal("5")}, self.user)
        allocation = allocate_issue_item(issue_item.pk, history.pk, Decimal("5"), Decimal("5"), "", self.user)

        unlink_issue_allocation(allocation, user=self.user)
        latest_posting_movement = (
            StockMovement.objects.filter(material=mat, movement_type=StockMovementType.MEASUREMENT_OUT)
            .order_by("-id")
            .first()
        )
        self.assertIsNotNone(latest_posting_movement)
        self.assertEqual(latest_posting_movement.created_by, self.user)

        # Deactivate warehouse and verify return is blocked.
        self.loc_a.is_active = False
        self.loc_a.save(update_fields=["is_active"])
        with self.assertRaises(ValidationError):
            return_issue_item(issue_item.pk, uuid4(), Decimal("1"), "Sobra", self.user)

    def test_purchase_import_material_header_semicolon_csv_us_br_decimals_and_project_isolation(self):
        self.assertEqual(parse_spreadsheet_decimal("1,234.56", places=Decimal("0.01")), Decimal("1234.56"))
        self.assertEqual(parse_spreadsheet_decimal("1.234,56", places=Decimal("0.01")), Decimal("1234.56"))

        mat_a = Material.objects.create(
            code="MAT-PA", name="Tubo Obra A", unit=self.unit_m, project=self.project_a,
        )
        Material.objects.create(
            code="MAT-PB", name="Tubo Obra B", unit=self.unit_m, project=self.project_b,
        )

        csv_text = (
            "Material;Quantidade;Valor Unitario\n"
            "Tubo Obra A;1.250,500;1,234.5678\n"
            "Tubo Obra B;2;10,00\n"
        )
        batch = StockImport.objects.create(
            supplier="Fornecedor",
            destination_location=self.loc_a,
            project=self.project_a,
            original_file=SimpleUploadedFile("compra.csv", csv_text.encode("utf-8"), content_type="text/csv"),
            created_by=self.user,
        )
        items = parse_stock_import_file(batch)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].original_description, "Tubo Obra A")
        self.assertEqual(items[0].material, mat_a)
        self.assertEqual(items[0].original_quantity, Decimal("1250.500"))
        self.assertEqual(items[0].unit_price, Decimal("1234.5678"))
        self.assertEqual(items[0].status, StockImportItemStatus.OK)
        # Project B material must NOT match inside Project A batch.
        self.assertIsNone(items[1].material)
        self.assertEqual(items[1].status, StockImportItemStatus.PENDING_MATERIAL)

    def test_transfer_import_catches_cumulative_over_allocation_and_blocks_cross_project(self):
        mat_a = Material.objects.create(
            code="MAT-TA", name="Cabo Obra A", unit=self.unit_m, project=self.project_a,
        )
        loc_a2 = StockLocation.objects.create(
            code="OBRA-A2", name="Almoxarifado A2", location_type=StockLocationType.PROJECT, project=self.project_a,
        )
        register_stock_movement(
            material=mat_a, location=self.loc_a, movement_type=StockMovementType.IN, quantity=Decimal("5.000"),
        )

        # Cross-project transfer blocked in validate_stock_transfer.
        with self.assertRaises(ValidationError):
            validate_stock_transfer(
                material=mat_a,
                origin=self.loc_a,
                destination=self.loc_b,
                quantity=Decimal("1.000"),
            )

        # Semicolon CSV with repeated material totaling 6 > 5 available.
        csv_text = (
            "Material;Quantidade\n"
            "Cabo Obra A;3,000\n"
            "Cabo Obra A;3,000\n"
        )
        transfer = StockTransferImport.objects.create(
            origin_location=self.loc_a,
            destination_location=loc_a2,
            original_file=SimpleUploadedFile("transf.csv", csv_text.encode("utf-8"), content_type="text/csv"),
            created_by=self.user,
        )
        items = parse_stock_transfer_file(transfer)
        self.assertEqual(items[0].status, StockTransferImportItemStatus.OK)
        self.assertEqual(items[1].status, StockTransferImportItemStatus.INSUFFICIENT_STOCK)
        self.assertEqual(items[1].available_quantity, Decimal("2.000"))

    def test_initial_import_validation_has_no_side_effect_and_handles_inactive_central(self):
        self.central.delete()
        StockLocation.objects.create(
            code="CENTRAL",
            name="Central Inativa",
            location_type=StockLocationType.CENTRAL,
            is_active=False,
        )
        csv_text = "CODIGO_ITEM;DESCRICAO;UNIDADE;ESTOQUE_EMPRESA\n01;Tubo;UN;5\n"
        batch = InitialStockImport.objects.create(
            original_file=SimpleUploadedFile("carga.csv", csv_text.encode("utf-8"), content_type="text/csv"),
            created_by=self.user,
        )
        parse_initial_stock_file(batch)
        errors = validate_initial_stock_import(batch)
        self.assertTrue(any("inativo" in err for err in errors))
        with self.assertRaises(ValidationError):
            confirm_initial_stock_import(batch, user=self.user)

    def test_spreadsheet_upload_rejects_oversized_file(self):
        batch = StockImport.objects.create(
            supplier="Fornecedor",
            destination_location=self.central,
            original_file=SimpleUploadedFile("huge.csv", b"x" * (MAX_IMPORT_BYTES + 1), content_type="text/csv"),
            created_by=self.user,
        )
        with self.assertRaises(ValidationError):
            parse_stock_import_file(batch)

    def test_stock_reports_handle_invalid_params_and_missing_show_zero_without_500(self):
        urls = (
            reverse("stock:reports_home"),
            reverse("stock:report_by_project"),
            reverse("stock:report_by_location"),
            reverse("stock:report_matrix"),
            reverse("stock:report_movements"),
        )
        bad_params_list = (
            {"project": "abc", "material": "abc", "stock_location": "xyz", "user": "foo", "show_zero": "1"},
            {"project": "999999", "material": "999999", "stock_location": "999999", "user": "999999", "show_zero": "1"},
        )
        for url in urls:
            for params in bad_params_list:
                with self.subTest(url=url, params=params):
                    response = self.client.get(url, params)
                    self.assertEqual(response.status_code, 200)

    def test_stock_import_admin_inlines_render_compact_table_with_autocomplete(self):
        mat = Material.objects.create(code="MAT-ADM", name="Cabo Admin", unit=self.unit_m, project=None)
        register_stock_movement(
            material=mat, location=self.central, movement_type=StockMovementType.IN, quantity=Decimal("50"),
        )
        transfer = StockTransferImport.objects.create(
            origin_location=self.central,
            destination_location=self.loc_a,
            original_file=SimpleUploadedFile(
                "transf_adm.csv",
                b"Codigo;Material;Unidade;Quantidade\nMAT-ADM;Cabo Admin;m;10\n",
                content_type="text/csv",
            ),
            created_by=self.user,
        )
        parse_stock_transfer_file(transfer)

        response = self.client.get(reverse("admin:stock_stocktransferimport_change", args=[transfer.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "admin_stock_import_inline.css")
        self.assertContains(response, "stock-import-inline")
        self.assertContains(response, "admin-autocomplete")
        self.assertContains(response, "Item da planilha")
        self.assertContains(response, "Saldo origem")
