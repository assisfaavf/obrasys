import csv
from decimal import Decimal
from importlib import import_module
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalog.models import Unit
from core.models import Client, Project
from stock.models import Material, MaterialEapReference, StockBalance, StockLocation, StockMovement, StockReceiptItem
from stock.receiving import confirm_receipt, create_receipt


class EapMaterialMatchingTests(TestCase):
    fiscal_name = 'ADAPT SOLD CURT C/B. ROSC 25X3/4 TIGRE'
    catalogue_name = 'ADAPTADOR PVC SOLDÁVEL CURTO P/REGISTRO, Ø 25 x 3/4"'

    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username="eap")
        client = Client.objects.create(name="Cliente")
        cls.project = Project.objects.create(name="Palatium", client=client)
        cls.stock = StockLocation.objects.create(code="P", name="Palatium", project=cls.project, location_type="PROJECT")
        cls.unit = Unit.objects.create(code="UN", name="Unidade")
        cls.material = Material.objects.create(code="ADA-25", name=cls.catalogue_name, project=cls.project, unit=cls.unit)
        cls.other_size = Material.objects.create(
            code="ADA-32", name=cls.catalogue_name.replace("25 x", "32 x"), project=cls.project, unit=cls.unit,
        )

    def import_rows(self, *rows, apply=False, project=None):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "eap.csv"
            with path.open("w", encoding="utf-8-sig", newline="") as file:
                writer = csv.writer(file, delimiter=";")
                writer.writerow(["EAP", "Descrição na planilha de apartamentos", "Unid.", "Item no estoque"])
                writer.writerows(rows)
            output = StringIO()
            call_command(
                "import_material_eap_references", str(path), project_id=(project or self.project).pk,
                apply=apply, stdout=output,
            )
        return output.getvalue()

    def receive(self, sequence, *, description=None, supplier=None, code=None, unit="UN", material=None, stock=None):
        today = timezone.localdate()
        stock = stock or self.stock
        receipt, created = create_receipt(
            data=dict(access_key=str(sequence).zfill(44), invoice_number=str(sequence),
                      source=f"Fornecedor {supplier or sequence}",
                      supplier_document=str(supplier or sequence).zfill(14), destination=stock,
                      issued_on=today, received_on=today),
            lines=[dict(number=1, supplier_code=code or f"SKU-{sequence}", description=description or self.fiscal_name,
                        original_unit=unit, original_quantity=Decimal(2))],
            user=self.user,
        )
        self.assertTrue(created)
        line = receipt.items.get()
        if material:
            confirm_receipt(receipt.pk, {
                line.pk: {"material": material, "quantity": Decimal(2), "factor": None, "reason": "Entrada verificada."},
            }, self.user, destination_id=stock.pk)
            line.refresh_from_db()
        return line

    def test_eap_import_is_idempotent_and_preselects_exact_fiscal_description(self):
        row = "3.1.20", self.catalogue_name + ", FAB. TIGRE, AMANCO", "UN", self.fiscal_name
        self.assertIn("Disponíveis na prévia: 1", self.import_rows(row))
        self.assertFalse(MaterialEapReference.objects.exists())
        self.assertIn("Gravados: 1", self.import_rows(row, apply=True))
        self.assertIn("Gravados: 0", self.import_rows(row, apply=True))
        self.assertEqual(MaterialEapReference.objects.get().eap_code, "3.1.20")
        item = self.receive(1, unit="Pç")
        self.assertEqual(item.material, self.material)
        self.client.force_login(self.user)
        detail = self.client.get(reverse("stock:receipt_review", args=[item.receipt_id]))
        self.assertEqual(detail.context["forms"][0]["material"].value(), self.material.pk)
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

    def test_eap_keeps_different_sizes_units_and_catalogues_apart(self):
        self.import_rows(("3.1.20", self.catalogue_name, "UN", self.fiscal_name), apply=True)
        self.assertIsNone(self.receive(1, description=self.fiscal_name.replace("25X", "32X")).material)
        self.assertIsNone(self.receive(2, unit="VR").material)
        client = self.project.client
        other_project = Project.objects.create(name="Outra obra", client=client)
        other_stock = StockLocation.objects.create(
            code="O", name="Outra obra", project=other_project, location_type="PROJECT",
        )
        other_material = Material.objects.create(
            code="OUTRA-25", name=self.catalogue_name, project=other_project, unit=self.unit,
        )
        self.assertIsNone(self.receive(3, stock=other_stock).material)
        self.import_rows(("3.1.20", self.catalogue_name, "UN", self.fiscal_name), apply=True, project=other_project)
        self.assertEqual(self.receive(4, stock=other_stock).material, other_material)

    def test_confirmed_description_can_identify_an_item_from_a_different_supplier(self):
        self.receive(1, supplier=11, code="ANTIGO", material=self.material)
        item = self.receive(2, supplier=22, code="NOVO", description=self.fiscal_name.replace("25X", "25 x "))
        self.assertEqual(item.material, self.material)
        self.assertIsNone(self.receive(3, unit="KG").material)
        self.assertIsNone(self.receive(4, description=self.fiscal_name.replace("3/4", "3,4")).material)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_pending_note_without_movement_is_not_evidence_for_another_supplier(self):
        pending = self.receive(1)
        pending.material = self.material
        pending.save(update_fields=["material"])
        self.assertIsNone(self.receive(2).material)

    def test_migration_makes_already_confirmed_legacy_descriptions_searchable(self):
        old = self.receive(1, material=self.material)
        StockReceiptItem.objects.filter(pk=old.pk).update(match_description_key="")
        self.assertIsNone(self.receive(2).material)
        migration = import_module("stock.migrations.0016_material_eap_references")
        migration.index_receipt_descriptions(apps, SimpleNamespace(connection=connection))
        self.assertEqual(self.receive(3).material, self.material)
        self.assertEqual(StockMovement.objects.count(), 1)

    def test_two_observed_destinations_leave_current_and_pending_notes_without_suggestion(self):
        self.receive(1, material=self.material)
        pending = self.receive(2)
        self.assertEqual(pending.material, self.material)
        self.receive(3, material=self.other_size)
        self.assertIsNone(self.receive(4).material)
        self.client.force_login(self.user)
        detail = self.client.get(reverse("stock:receipt_review", args=[pending.receipt_id]))
        self.assertIsNone(detail.context["forms"][0]["material"].value())

    def test_import_reports_ambiguous_alias_and_conflict_with_confirmed_note(self):
        same_alias = [
            ("3.1.20", self.catalogue_name, "UN", self.fiscal_name),
            ("3.1.21", self.other_size.name, "UN", self.fiscal_name),
        ]
        self.assertIn("Linhas para conferir: 2", self.import_rows(*same_alias, apply=True))
        self.assertFalse(MaterialEapReference.objects.exists())
        self.receive(1, material=self.other_size)
        self.assertIn("vínculo conflitante", self.import_rows(same_alias[0], apply=True))
        self.assertFalse(MaterialEapReference.objects.exists())
        self.assertEqual(self.receive(2).material, self.other_size)

    def test_eap_does_not_link_long_reduction_to_short_reduction_before_any_history(self):
        technical = "BUCHA DE REDUÇÃO PVC SOLDÁVEL CURTA, Ø 40x25mm"
        source = "BUCHA REDUCAO SOLD LONGA 40x25 TIGRE"
        Material.objects.create(code="BU-40-25", name=technical, unit=self.unit, project=self.project)
        result = self.import_rows(("3.1.25", technical, "UN", source), apply=True)
        self.assertIn("variantes curta e longa incompatíveis", result)
        self.assertFalse(MaterialEapReference.objects.exists())
        self.assertIsNone(self.receive(1, description=source).material)
