import json
from decimal import Decimal
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from catalog.models import Unit
from core.models import Client, Project
from stock.models import (
    Material, MaterialAlias, MaterialSupplierReference, MaterialUnitConversion, StockBalance, StockLocation,
    StockMovement, StockReceipt,
)
from stock.receiving import confirm_receipt, parse_invoice
from stock.services import register_stock_movement


KEY = "1" * 44


def invoice_xml(key=KEY, second_number=2, status="100"):
    def item(number, code, description, unit, quantity):
        return (
            f'<det nItem="{number}"><prod><cProd>{code}</cProd><xProd>{description}</xProd>'
            f"<uCom>{unit}</uCom><qCom>{quantity}</qCom></prod></det>"
        )

    return (
        '<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">'
        f'<NFe><infNFe Id="NFe{key}"><ide><mod>55</mod><tpAmb>1</tpAmb>'
        "<nNF>123</nNF><dhEmi>2026-07-20T08:00:00-03:00</dhEmi></ide>"
        "<emit><CNPJ>12345678000199</CNPJ><xNome>Fornecedor Teste</xNome></emit>"
        f'{item(1, "FORN-01", "Tubo Teste", "VR", "2.0000")}'
        f'{item(second_number, "FORN-02", "Joelho Teste", "UN", "4.0000")}'
        f"</infNFe></NFe><protNFe><infProt><chNFe>{key}</chNFe><tpAmb>1</tpAmb>"
        f"<cStat>{status}</cStat></infProt></protNFe></nfeProc>"
    ).encode()


class StockReceivingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username="recebimento")
        cls.location = StockLocation.objects.create(code="ALM", name="Almoxarifado")
        metres = Unit.objects.create(code="M", name="Metro")
        units = Unit.objects.create(code="UN", name="Unidade")
        cls.tube = Material.objects.create(code="TUB", name="Tubo Teste", unit=metres)
        cls.elbow = Material.objects.create(code="JOE", name="Joelho Teste", unit=units)
        project = Project.objects.create(name="Palatium", client=Client.objects.create(name="Cliente"))
        cls.palatium = StockLocation.objects.create(code="PAL", name="Palatium", location_type="PROJECT", project=project)
        cls.pal_tube = Material.objects.create(code="PAL-TUB", name="Tubo Teste", unit=metres, project=project)
        cls.url = reverse("stock:receipts")

    def setUp(self):
        self.client.force_login(self.user)

    def upload(self, content=None, destination=None):
        return self.client.post(self.url, {
            "action": "invoice",
            "invoice-destination": (destination or self.location).pk,
            "invoice-received_on": "2026-07-20",
            "invoice-xml": SimpleUploadedFile("nota.xml", content or invoice_xml()),
        })

    def review_data(self, receipt):
        first, second = receipt.items.all()
        return {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{first.pk}-factor": "6",
            f"item-{first.pk}-reason": "Vara de 6 m",
            f"item-{second.pk}-material": self.elbow.pk,
        }

    def test_xml_receipt_validation_and_atomic_stock_confirmation(self):
        response = self.upload()
        self.assertEqual(response.status_code, 302)
        receipt = StockReceipt.objects.get(access_key=KEY)
        self.assertEqual(receipt.items.get(number=1).material, self.tube)
        self.assertFalse(StockMovement.objects.exists())
        location = response.url
        review = self.client.get(location)
        self.assertContains(review, "Conferir recebimento")
        self.assertContains(review, "4 UN")
        self.assertNotContains(review, "4,0000 UN")
        self.assertContains(review, "2,0000 VR")

        data = self.review_data(receipt)
        invalid = {key: value for key, value in data.items() if not key.endswith("-reason")}
        self.assertContains(self.client.post(location, invalid), "Informe o motivo")
        self.assertFalse(StockMovement.objects.exists())

        self.assertRedirects(self.client.post(location, data), location)
        self.assertRedirects(self.client.post(location, data), location)
        confirmed = self.client.get(location)
        self.assertContains(confirmed, "<td>4 UN</td>", count=2, html=True)
        self.assertContains(confirmed, "<td>12,00 M</td>", html=True)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertEqual(StockBalance.objects.get(material=self.tube, location=self.location).quantity, Decimal("12"))
        first = receipt.items.get(number=1)
        self.assertEqual(first.original_unit, "VR")
        self.assertEqual(first.original_quantity, Decimal("2"))
        self.assertEqual(first.confirmed_unit, "M")
        self.assertEqual(first.conversion_factor, Decimal("6"))
        self.assertIn(KEY, first.movement.note)
        download = self.client.get(reverse("stock:receipt_xml", args=[receipt.pk]))
        self.assertEqual(download.content, invoice_xml())
        self.assertIn("attachment", download["Content-Disposition"])

    def test_invoice_display_preserves_a_fractional_quantity_in_units(self):
        content = invoice_xml().replace(b"<qCom>4.0000</qCom>", b"<qCom>4.1250</qCom>")
        uploaded = self.upload(content)
        self.assertContains(self.client.get(uploaded.url), "4,1250 UN")
        receipt = StockReceipt.objects.get(access_key=KEY)
        self.assertRedirects(self.client.post(uploaded.url, self.review_data(receipt)), uploaded.url)
        self.assertContains(self.client.get(uploaded.url), "<td>4,125 UN</td>", html=True)

    def test_reference_import_is_repeatable_and_suggests_the_project_catalog_without_posting_history(self):
        payload = {
            "materials": [{"code": "PAL-STD", "name": "Tubo padronizado da obra", "unit": "M"}],
            "references": [{
                "material": "PAL-STD", "supplier_document": "12345678000199", "supplier_code": "001160",
                "access_key": "5" * 44, "item_number": 1,
            }],
            "equivalences": [{"material": "PAL-STD", "source_unit": "MT", "reason": "Entrada conferida."}],
        }
        with patch("pathlib.Path.read_text", return_value=json.dumps(payload)):
            for apply in (False, True, True):
                call_command("import_receiving_references", "conferidos.json", project_id=self.palatium.project_id,
                             apply=apply, stdout=StringIO())
                self.assertEqual(MaterialSupplierReference.objects.count(), int(apply))
                self.assertEqual(MaterialUnitConversion.objects.count(), int(apply))
                self.assertEqual(Material.objects.filter(code="PAL-STD").count(), int(apply))
        self.assertFalse(StockReceipt.objects.exists())
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())

        original = invoice_xml().replace(b"FORN-01", b"001160").replace(b"Tubo Teste", b"Nome fiscal abreviado")
        original = original.replace(b"<uCom>VR</uCom>", b"<uCom>MT</uCom>")
        uploaded = self.upload(original, destination=self.palatium)
        item = StockReceipt.objects.get(access_key=KEY).items.get(number=1)
        self.assertEqual(item.material.code, "PAL-STD")
        self.assertContains(self.client.get(uploaded.url), "Regra cadastrada: × 1 para M.")

        self.upload(original.replace(KEY.encode(), ("4" * 44).encode()))
        self.assertIsNone(StockReceipt.objects.get(access_key="4" * 44).items.get(number=1).material)

    def test_conflicting_supplier_references_leave_the_item_for_review(self):
        other = Material.objects.create(
            code="PAL-DIVERGENTE", name="Outro material", unit=self.elbow.unit, project=self.palatium.project,
        )
        for material, key in ((self.pal_tube, "6"), (other, "7")):
            MaterialSupplierReference.objects.create(
                material=material, supplier_document="12345678000199", supplier_code="FORN-01",
                access_key=key * 44, item_number=1,
            )
        self.upload(destination=self.palatium)
        self.assertIsNone(StockReceipt.objects.get(access_key=KEY).items.get(number=1).material)

    def test_approved_quotation_can_suggest_a_material_for_a_future_invoice(self):
        payload = {
            "materials": [{"code": self.pal_tube.code, "name": self.pal_tube.name, "unit": "M"}],
            "references": [{
                "material": self.pal_tube.code, "supplier_document": "12345678000199", "supplier_code": "FORN-01",
                "quotation_number": "PEDIDO-01", "item_number": 1,
            }],
        }
        with patch("pathlib.Path.read_text", return_value=json.dumps(payload)):
            for _ in range(2):
                call_command("import_receiving_references", "orcamento.json", project_id=self.palatium.project_id,
                             apply=True, stdout=StringIO())
        reference = MaterialSupplierReference.objects.get()
        self.assertEqual(reference.quotation_number, "PEDIDO-01")
        self.assertEqual(reference.access_key, "")
        self.assertFalse(StockReceipt.objects.exists())
        self.assertFalse(StockMovement.objects.exists())

        content = invoice_xml().replace(b"Tubo Teste", b"Descricao diferente no XML")
        self.upload(content, destination=self.palatium)
        self.assertEqual(StockReceipt.objects.get(access_key=KEY).items.get(number=1).material, self.pal_tube)
        another_supplier = content.replace(KEY.encode(), ("8" * 44).encode()).replace(b"12345678000199", b"98765432000199")
        self.upload(another_supplier, destination=self.palatium)
        self.assertIsNone(StockReceipt.objects.get(access_key="8" * 44).items.get(number=1).material)
        self.assertFalse(StockMovement.objects.exists())

    def test_reference_import_rejects_a_row_with_both_invoice_and_quotation(self):
        payload = {
            "materials": [{"code": self.pal_tube.code, "name": self.pal_tube.name, "unit": "M"}],
            "references": [{
                "material": self.pal_tube.code, "supplier_document": "12345678000199", "supplier_code": "FORN-01",
                "access_key": KEY, "quotation_number": "PEDIDO-01", "item_number": 1,
            }],
        }
        with patch("pathlib.Path.read_text", return_value=json.dumps(payload)):
            with self.assertRaisesMessage(CommandError, "Informe a chave da NF-e ou o número do orçamento"):
                call_command("import_receiving_references", "revisao.json", project_id=self.palatium.project_id,
                             apply=True, stdout=StringIO())
        self.assertFalse(MaterialSupplierReference.objects.exists())

    def test_invoice_displays_metres_with_two_decimal_places_and_brazilian_separators(self):
        content = invoice_xml().replace(b"<uCom>VR</uCom><qCom>2.0000", b"<uCom>M</uCom><qCom>1234.5650")
        uploaded = self.upload(content)
        self.assertContains(self.client.get(uploaded.url), "1.234,57 M")

        receipt = StockReceipt.objects.get(access_key=KEY)
        line = receipt.items.get(number=1)
        data = self.review_data(receipt)
        del data[f"item-{line.pk}-factor"]
        del data[f"item-{line.pk}-reason"]
        self.assertRedirects(self.client.post(uploaded.url, data), uploaded.url)
        self.assertContains(self.client.get(uploaded.url), "<td>1.234,57 M</td>", count=2, html=True)
        line.refresh_from_db()
        self.assertEqual(line.confirmed_quantity, Decimal("1234.565"))

    def distributed_receipt(self):
        project = self.palatium.project
        office = StockLocation.objects.create(code="PAL-ESC", name="Escritório", location_type="PROJECT", project=project)
        elbow = Material.objects.create(code="PAL-JOE", name="Joelho Teste", unit=self.elbow.unit, project=project)
        self.upload(destination=self.palatium)
        receipt = StockReceipt.objects.get(access_key=KEY)
        tube_line, elbow_line = receipt.items.all()
        data = {
            "destination": self.palatium.pk,
            "split_destinations": "on",
            f"item-{tube_line.pk}-material": self.pal_tube.pk,
            f"item-{tube_line.pk}-item_destination": office.pk,
            f"item-{tube_line.pk}-factor": "6",
            f"item-{tube_line.pk}-reason": "Vara de 6 m",
            f"item-{elbow_line.pk}-material": elbow.pk,
        }
        url = reverse("stock:project_receipt_review", args=[project.pk, receipt.pk])
        return receipt, office, data, url

    def test_project_invoice_posts_each_item_to_its_warehouse_and_reuses_its_history(self):
        receipt, office, data, url = self.distributed_receipt()
        self.assertContains(self.client.get(url), "Distribuir entre almoxarifados")
        self.assertRedirects(self.client.post(url, data), url)
        self.assertRedirects(self.client.post(url, data), url)
        self.assertCountEqual(list(StockMovement.objects.values_list("location_id", "quantity")), [
            (office.pk, Decimal("12")), (self.palatium.pk, Decimal("4")),
        ])
        self.assertCountEqual(list(StockBalance.objects.values_list("location_id", "quantity")), [
            (office.pk, Decimal("12")), (self.palatium.pk, Decimal("4")),
        ])
        confirmed = self.client.get(url)
        self.assertContains(confirmed, "<td>Escritório</td>", html=True)
        self.assertContains(confirmed, "<td>Palatium</td>", html=True)
        self.assertContains(self.client.get(reverse("stock:project_receipts", args=[self.palatium.project_id])), "2 almoxarifados")

        next_key = "2" * 44
        next_invoice = invoice_xml(next_key).replace(b"Tubo Teste", b"Descricao nova do mesmo produto")
        self.upload(next_invoice, destination=self.palatium)
        next_receipt = StockReceipt.objects.get(access_key=next_key)
        first = next_receipt.items.get(number=1)
        self.assertEqual(first.material, self.pal_tube)
        next_review = self.client.get(reverse("stock:project_receipt_review", args=[self.palatium.project_id, next_receipt.pk]))
        self.assertContains(next_review, "Histórico do fornecedor: × 6 para M")

    def test_project_invoice_rejects_foreign_or_inactive_item_warehouses_without_posting_any_line(self):
        receipt, office, data, url = self.distributed_receipt()
        office.is_active = False
        office.save(update_fields=["is_active"])
        warehouse_field = f"item-{receipt.items.get(number=1).pk}-item_destination"
        for invalid_location in (self.location, office):
            with self.subTest(location=invalid_location.code):
                response = self.client.post(url, {**data, warehouse_field: invalid_location.pk})
                self.assertContains(response, "Selecione um almoxarifado ativo desta obra.")
                self.assertFalse(StockMovement.objects.exists())
        receipt.refresh_from_db()
        self.assertIsNone(receipt.confirmed_at)

    def test_project_invoice_ignores_item_overrides_when_split_is_unchecked(self):
        receipt, _, data, url = self.distributed_receipt()
        data.pop("split_destinations")
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(StockMovement.objects.filter(location=self.palatium).count(), 2)
        self.assertEqual(StockMovement.objects.count(), 2)

    def conversion(self, material=None, source_unit="VR", factor="6"):
        material = material or self.tube
        return MaterialUnitConversion.objects.create(
            material=material, target_unit=material.unit, source_unit=source_unit,
            factor=Decimal(factor), reason="Comprimento cadastrado para este material",
        )

    def test_registered_fixed_conversion_is_previewed_applied_and_audited(self):
        rule = self.conversion()
        response = self.upload()
        receipt = StockReceipt.objects.get(access_key=KEY)
        first, second = receipt.items.all()
        page = self.client.get(response.url)
        self.assertContains(page, "Regra cadastrada: × 6 para M.")
        token = page.context["forms"][0]["conversion_token"].value()
        self.assertRedirects(self.client.post(response.url, {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{first.pk}-conversion_token": token,
            f"item-{second.pk}-material": self.elbow.pk,
        }), response.url)
        first.refresh_from_db()
        self.assertEqual(first.applied_conversion, rule)
        self.assertEqual(first.conversion_factor, Decimal("6"))
        self.assertEqual(first.review_note, rule.reason)
        self.assertEqual(first.confirmed_quantity, Decimal("12"))
        self.assertEqual(first.movement.quantity, Decimal("12"))
        self.assertEqual(StockBalance.objects.get(material=self.tube, location=self.location).quantity, Decimal("12"))

    def test_unit_equivalence_is_scoped_to_the_selected_material_and_destination(self):
        rule = self.conversion(self.pal_tube, source_unit="MT", factor="1")
        response = self.upload(invoice_xml().replace(b"<uCom>VR", b"<uCom>MT"), destination=self.palatium)
        receipt = StockReceipt.objects.get(access_key=KEY)
        first, second = receipt.items.all()
        token = self.client.get(response.url).context["forms"][0]["conversion_token"].value()
        palatium_catalog = self.client.get(
            reverse("stock:receipt_review_catalog", args=[receipt.pk, self.palatium.pk]),
        ).json()
        self.assertEqual(palatium_catalog["conversions"][str(self.pal_tube.pk)]["mt"]["token"], token)
        other_catalog = self.client.get(
            reverse("stock:receipt_review_catalog", args=[receipt.pk, self.location.pk]),
        ).json()
        self.assertEqual(other_catalog["conversions"], {})
        self.assertContains(self.client.post(response.url, {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{first.pk}-conversion_token": token,
            f"item-{second.pk}-material": self.elbow.pk,
        }), "A regra de conversão mudou")
        self.assertFalse(StockMovement.objects.exists())

        pal_elbow = Material.objects.create(
            code="PAL-JOE", name=self.elbow.name, unit=self.elbow.unit, project=self.palatium.project,
        )
        self.assertRedirects(self.client.post(response.url, {
            "destination": self.palatium.pk,
            f"item-{first.pk}-material": self.pal_tube.pk,
            f"item-{first.pk}-conversion_token": token,
            f"item-{second.pk}-material": pal_elbow.pk,
        }), response.url)
        first.refresh_from_db()
        self.assertEqual(first.applied_conversion, rule)
        self.assertEqual(first.original_unit, "MT")
        self.assertEqual(first.confirmed_unit, "M")
        self.assertEqual(first.confirmed_quantity, first.original_quantity)

    def test_change_to_rule_requires_review_and_manual_override_requires_reason(self):
        rule = self.conversion()
        response = self.upload()
        receipt = StockReceipt.objects.get(access_key=KEY)
        first, second = receipt.items.all()
        token = self.client.get(response.url).context["forms"][0]["conversion_token"].value()
        data = {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{first.pk}-conversion_token": token,
            f"item-{second.pk}-material": self.elbow.pk,
        }
        rule.factor = Decimal("3")
        rule.save()
        self.assertContains(self.client.post(response.url, data), "A regra de conversão mudou")
        data[f"item-{first.pk}-quantity"] = "5"
        self.assertContains(self.client.post(response.url, data), "Informe o motivo")
        self.assertFalse(StockMovement.objects.exists())
        data[f"item-{first.pk}-reason"] = "Quantidade conferida nesta entrega"
        self.assertRedirects(self.client.post(response.url, data), response.url)
        first.refresh_from_db()
        self.assertIsNone(first.applied_conversion_id)
        self.assertEqual(first.confirmed_quantity, Decimal("5"))

    def test_kilograms_without_a_registered_rule_require_the_count_for_the_delivery(self):
        self.tube.unit = Unit.objects.create(code="VR", name="Vara")
        self.tube.save(update_fields=["unit"])
        content = invoice_xml().replace(b"<uCom>VR</uCom><qCom>2.0000", b"<uCom>KG</uCom><qCom>157.0000")
        response = self.upload(content)
        receipt = StockReceipt.objects.get(access_key=KEY)
        first, second = receipt.items.all()
        self.assertIsNone(self.client.get(response.url).context["forms"][0]["conversion_token"].value())
        data = {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{second.pk}-material": self.elbow.pk,
        }
        self.assertContains(self.client.post(response.url, data), "Informe a quantidade convertida")
        self.assertFalse(StockMovement.objects.exists())
        data[f"item-{first.pk}-quantity"] = "5"
        data[f"item-{first.pk}-reason"] = "Cinco varas contadas nesta entrega"
        self.assertRedirects(self.client.post(response.url, data), response.url)
        first.refresh_from_db()
        self.assertEqual(first.original_quantity, Decimal("157"))
        self.assertEqual(first.confirmed_quantity, Decimal("5"))
        self.assertEqual(first.confirmed_unit, "VR")

    def test_conversion_rules_validate_target_factor_and_normalized_uniqueness(self):
        self.conversion(source_unit="PÇ", factor="1")
        with self.assertRaisesMessage(ValidationError, "Já existe uma regra"):
            self.conversion(source_unit="PC", factor="1")
        with self.assertRaises(ValidationError):
            self.conversion(factor="0")
        with self.assertRaisesMessage(ValidationError, "Use a unidade atual"):
            MaterialUnitConversion.objects.create(
                material=self.tube, source_unit="VR", target_unit=self.elbow.unit,
                factor=Decimal("6"), reason="Unidade inválida para o material",
            )

    def test_historical_seed_previews_and_reuses_only_unambiguous_unit_equivalences(self):
        pal_elbow = Material.objects.create(
            code="PAL-JOE", name=self.elbow.name, unit=self.elbow.unit, project=self.palatium.project,
        )
        for key, source, counted in (("2", "MT", "2"), ("3", "MT", "3"), ("4", "KG", "1")):
            content = invoice_xml(key=key * 44).replace(b"<uCom>VR", f"<uCom>{source}".encode())
            content = content.replace(b"<uCom>UN", b"<uCom>UND")
            response = self.upload(content, destination=self.palatium)
            receipt = StockReceipt.objects.get(access_key=key * 44)
            first, second = receipt.items.all()
            self.assertRedirects(self.client.post(response.url, {
                "destination": self.palatium.pk,
                f"item-{first.pk}-material": self.pal_tube.pk,
                f"item-{first.pk}-quantity": counted,
                f"item-{first.pk}-reason": "Quantidade conferida nesta nota",
                f"item-{second.pk}-material": pal_elbow.pk,
                f"item-{second.pk}-quantity": "4",
                f"item-{second.pk}-reason": "Unidade equivalente",
            }), response.url)

        output = StringIO()
        command = "seed_receipt_unit_conversions"
        call_command(command, project_id=self.palatium.project_id, stdout=output)
        self.assertIn("PAL-JOE | UND → UN | fator 1", output.getvalue())
        self.assertIn("Vínculos com divergência: 1", output.getvalue())
        self.assertFalse(MaterialUnitConversion.objects.exists())

        balances = list(StockBalance.objects.values_list("pk", "quantity"))
        for _ in range(2):
            call_command(command, project_id=self.palatium.project_id, apply=True, stdout=StringIO())
        saved = MaterialUnitConversion.objects.get()
        self.assertEqual(saved.material, pal_elbow)
        self.assertEqual(saved.source_unit, "UND")
        self.assertEqual(StockMovement.objects.count(), 6)
        self.assertEqual(list(StockBalance.objects.values_list("pk", "quantity")), balances)

    def historical_note(self, key, unit="VR", original="2", **review):
        xml = invoice_xml(key=key * 44).replace(b"<uCom>VR</uCom><qCom>2.0000",
                                               f"<uCom>{unit}</uCom><qCom>{original}".encode())
        response = self.upload(xml)
        receipt = StockReceipt.objects.get(access_key=key * 44)
        first, second = receipt.items.all()
        data = {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{second.pk}-material": self.elbow.pk,
        }
        if review:
            data.update({f"item-{first.pk}-{field}": value for field, value in review.items()})
            data[f"item-{first.pk}-reason"] = "Conferência da entrega"
            self.assertRedirects(self.client.post(response.url, data), response.url)
            first.refresh_from_db()
        return response.url, first, data

    def test_next_invoice_reuses_a_confirmed_factor_and_records_its_source(self):
        self.tube.item_type = "Tubo"
        self.tube.category = "Hidráulica"
        self.tube.brand = "Marca teste"
        self.tube.save()
        _, previous, _ = self.historical_note("1", factor="6")
        url, current, data = self.historical_note("2", original="3")

        page = self.client.get(url)
        self.assertContains(page, "Histórico do fornecedor: × 6 para M")
        self.assertContains(page, "Tubo · Hidráulica · Marca teste")
        token = page.context["forms"][0]["conversion_token"].value()
        catalog = self.client.get(
            reverse("stock:receipt_review_catalog", args=[current.receipt_id, self.location.pk]),
        ).json()
        self.assertEqual(catalog["historical_conversions"][str(current.pk)][str(self.tube.pk)]["token"], token)

        data[f"item-{current.pk}-conversion_token"] = token
        self.assertRedirects(self.client.post(url, data), url)
        self.assertRedirects(self.client.post(url, data), url)
        current.refresh_from_db()
        self.assertEqual(current.learned_from, previous)
        self.assertEqual(current.conversion_factor, Decimal("6"))
        self.assertEqual(current.confirmed_quantity, Decimal("18"))
        self.assertContains(self.client.get(url), "Fator do histórico")
        self.assertEqual(StockMovement.objects.count(), 4)
        next_url, _, _ = self.historical_note("3", original="4")
        next_token = self.client.get(next_url).context["forms"][0]["conversion_token"].value()
        self.assertTrue(next_token.startswith(f"historico:{previous.pk}:"))

    def test_two_consistent_deliveries_can_supply_a_factor_from_final_quantities(self):
        self.historical_note("1", quantity="12")
        url, _, _ = self.historical_note("2", original="3")
        page = self.client.get(url)
        self.assertContains(page, "O histórico ainda não confirma um fator fixo")
        self.assertIsNone(page.context["forms"][0]["conversion_token"].value())

        self.historical_note("3", original="4", quantity="24")
        page = self.client.get(url)
        self.assertContains(page, "Histórico do fornecedor: × 6 para M")

    def test_weight_to_count_history_requires_a_new_count_even_with_a_prior_factor(self):
        self.tube.unit = Unit.objects.create(code="VR", name="Vara")
        self.tube.save(update_fields=["unit"])
        self.historical_note("1", unit="KG", original="150", factor="0.04")
        url, item, data = self.historical_note("2", unit="KG", original="40")
        page = self.client.get(url)
        self.assertContains(page, "O histórico tem conversão entre peso e outra unidade")
        self.assertIsNone(page.context["forms"][0]["conversion_token"].value())
        self.assertContains(self.client.post(url, data), "Informe a quantidade convertida")
        data[f"item-{item.pk}-quantity"] = "4"
        data[f"item-{item.pk}-reason"] = "Quatro varas contadas nesta entrega"
        self.assertRedirects(self.client.post(url, data), url)
        item.refresh_from_db()
        self.assertEqual(item.confirmed_quantity, Decimal("4"))
        self.assertIsNone(item.learned_from_id)

    def test_conflicting_receipts_invalidate_a_historical_suggestion(self):
        self.historical_note("1", factor="6")
        url, item, data = self.historical_note("2")
        data[f"item-{item.pk}-conversion_token"] = self.client.get(url).context["forms"][0]["conversion_token"].value()
        self.historical_note("3", factor="3")

        page = self.client.post(url, data)
        self.assertContains(page, "O histórico de conversão mudou")
        self.assertContains(page, "Há conversões diferentes no histórico")
        item.refresh_from_db()
        self.assertIsNone(item.movement_id)

        self.conversion(factor="6")
        self.assertContains(self.client.get(url), "Regra cadastrada: × 6 para M.")

    def test_history_suggests_a_confirmed_equivalence_only_for_the_same_supplier_product(self):
        self.historical_note("1", unit="MT", quantity="2")
        url, _, _ = self.historical_note("2", unit="MT")
        self.assertContains(self.client.get(url), "Histórico do fornecedor: × 1 para M")

        for key, old, new in (("3", b"12345678000199", b"12345678000299"), ("4", b"FORN-01", b"FORN-OTHER")):
            xml = invoice_xml(key=key * 44).replace(b"<uCom>VR", b"<uCom>MT").replace(old, new)
            response = self.upload(xml)
            self.assertIsNone(self.client.get(response.url).context["forms"][0]["conversion_token"].value())

    def test_disabling_a_rule_also_disables_historical_autofill_for_that_unit(self):
        self.historical_note("1", factor="6")
        url, item, data = self.historical_note("2")
        data[f"item-{item.pk}-conversion_token"] = self.client.get(url).context["forms"][0]["conversion_token"].value()
        rule = self.conversion()
        rule.is_active = False
        rule.save()

        page = self.client.post(url, data)
        self.assertContains(page, "A conversão cadastrada está desativada")
        self.assertContains(page, "O histórico de conversão mudou")
        item.refresh_from_db()
        self.assertIsNone(item.movement_id)

    def test_material_classification_is_kept_from_manual_entry_through_confirmation(self):
        response = self.client.post(self.url, self.manual_data(**{
            "materials-0-new_material_name": "Tubo com classificação",
            "materials-0-new_material_unit": self.pal_tube.unit_id,
            "materials-0-new_material_item_type": "Tubo",
            "materials-0-new_material_category": "Hidráulica",
            "materials-0-new_material_brand": "Marca teste",
            "materials-0-original_unit": "M",
        }))
        item = StockReceipt.objects.get().items.get()
        self.assertEqual(item.new_material_attributes, {"item_type": "Tubo", "category": "Hidráulica", "brand": "Marca teste"})
        review = self.client.get(response.url)
        self.assertEqual(review.context["forms"][0]["new_material_item_type"].value(), "Tubo")
        self.assertRedirects(self.client.post(response.url, {
            "destination": self.palatium.pk,
            f"item-{item.pk}-new_material_name": "Tubo com classificação",
            f"item-{item.pk}-new_material_unit": self.pal_tube.unit_id,
            f"item-{item.pk}-new_material_item_type": "Tubo",
            f"item-{item.pk}-new_material_category": "Hidráulica",
            f"item-{item.pk}-new_material_brand": "Marca teste",
        }), response.url)
        item.refresh_from_db()
        self.assertEqual((item.material.item_type, item.material.category, item.material.brand),
                         ("Tubo", "Hidráulica", "Marca teste"))

    def test_same_key_is_blocked_in_another_location_before_and_after_confirmation(self):
        response = self.upload()
        receipt = StockReceipt.objects.get()
        other = StockLocation.objects.create(code="OUTRO", name="Outro")
        self.assertEqual(self.upload(destination=other).url, response.url)
        self.client.post(response.url, self.review_data(receipt))
        self.assertEqual(self.upload(destination=other).url, response.url)
        self.assertEqual(StockReceipt.objects.count(), 1)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertFalse(StockBalance.objects.filter(location=other).exists())

    def test_screen_offers_both_sources_and_reuses_supplier_code_after_review(self):
        index = self.client.get(self.url)
        self.assertContains(index, "Importar XML da NF-e")
        self.assertContains(index, "Registrar entrada sem nota")
        response = self.upload()
        receipt = StockReceipt.objects.get()
        other = StockLocation.objects.create(code="OUTRO", name="Outro")
        self.assertRedirects(self.client.post(response.url, {
            **self.review_data(receipt), "destination": other.pk,
        }), response.url)
        receipt.refresh_from_db()
        self.assertEqual(receipt.destination, other)
        next_key = "2" * 44
        renamed = invoice_xml(key=next_key).replace(b"Tubo Teste", b"Novo nome comercial")
        self.assertEqual(self.upload(renamed).status_code, 302)
        self.assertEqual(StockReceipt.objects.get(access_key=next_key).items.get(number=1).material, self.tube)

    def test_invalid_xml_and_duplicate_item_number_are_rejected(self):
        for content in (b"<invalid", invoice_xml(second_number=1), invoice_xml(status="135"),
                        b'<!DOCTYPE test [<!ENTITY test "forbidden">]><test>&test;</test>'):
            with self.subTest(content=content[:40]):
                self.assertEqual(self.upload(content).status_code, 200)
        self.assertFalse(StockReceipt.objects.exists())
        with self.assertRaises(ValidationError):
            parse_invoice(invoice_xml().replace(b"<chNFe>", b"<chNFe>0"))

    def test_spreadsheet_receipt_does_not_offer_an_xml_download(self):
        response = self.upload()
        receipt = StockReceipt.objects.get(access_key=KEY)
        StockReceipt.objects.filter(pk=receipt.pk).update(original_xml=None)
        review = self.client.get(response.url)
        self.assertContains(review, "Planilha de NF-e, sem XML original anexado.")
        self.assertNotContains(review, "Baixar XML original")
        self.assertEqual(self.client.get(reverse("stock:receipt_xml", args=[receipt.pk])).status_code, 404)

    def test_equivalent_is_preselected_even_on_existing_pending_receipt(self):
        self.tube.name = "Tubo PVC 25mm"
        self.tube.brand = "Tigre"
        self.tube.save()
        response = self.upload(invoice_xml().replace(b"Tubo Teste", b"PVC TIGRE TUBO 25 MM"))
        receipt = StockReceipt.objects.get()
        item = receipt.items.get(number=1)
        self.assertEqual(item.material, self.tube)
        item.material = None
        item.save(update_fields=["material"])

        review = self.client.get(response.url)
        self.assertEqual(review.context["forms"][0]["material"].value(), self.tube.pk)
        self.assertContains(review, "data-material-query")
        self.assertContains(self.client.get(self.url), "data-material-query")

    def test_ambiguous_or_different_measurements_are_not_preselected(self):
        self.tube.name = "Tubo PVC 1/2"
        self.tube.save()
        Material.objects.create(code="TUB2", name="PVC tubo 1/2", unit=self.tube.unit)
        self.upload(invoice_xml().replace(b"Tubo Teste", b"1/2 tubo PVC"))
        self.upload(invoice_xml(key="2" * 44).replace(b"Tubo Teste", b"Tubo PVC 1.2"))
        self.assertFalse(StockReceipt.objects.filter(items__number=1, items__material__isnull=False).exists())

    def test_manual_entry_preserves_source_and_uses_quantity_counted(self):
        data = {
            "action": "manual",
            "manual-destination": self.location.pk,
            "manual-received_on": "2026-07-20",
            "manual-request_id": str(uuid4()),
            "manual-source": "Entrega direta",
            "manual-reason": "Doacao",
            "materials-TOTAL_FORMS": "2",
            "materials-INITIAL_FORMS": "0",
            "materials-0-material": self.tube.pk,
            "materials-0-original_unit": "KG",
            "materials-0-original_quantity": "40",
            "materials-1-material": self.elbow.pk,
            "materials-1-original_unit": "UN",
            "materials-1-original_quantity": "3",
        }
        response = self.client.post(self.url, data)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.client.post(self.url, data).url, response.url)
        receipt = StockReceipt.objects.get()
        first, second = receipt.items.all()
        self.assertFalse(StockMovement.objects.exists())
        self.assertRedirects(self.client.post(response.url, {
            "destination": self.location.pk,
            f"item-{first.pk}-material": self.tube.pk,
            f"item-{first.pk}-quantity": "24",
            f"item-{first.pk}-reason": "Quatro varas de seis metros",
            f"item-{second.pk}-material": self.elbow.pk,
        }), response.url)
        first.refresh_from_db()
        self.assertEqual(first.movement.movement_type, "IN")
        self.assertEqual(first.movement.quantity, Decimal("24"))
        self.assertIn("Doacao", first.movement.note)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_palatium_catalog_ignores_other_catalogs_in_choices_aliases_and_supplier_history(self):
        central = self.upload()
        self.client.post(central.url, self.review_data(StockReceipt.objects.get(access_key=KEY)))
        MaterialAlias.objects.create(alias="Tubo Teste", supplier="Fornecedor Teste", material=self.tube)
        MaterialAlias.objects.create(alias="Joelho Teste", supplier="", material=self.elbow)
        key = "2" * 44
        response = self.upload(invoice_xml(key=key), destination=self.palatium)
        receipt = StockReceipt.objects.get(access_key=key)
        first, second = receipt.items.all()
        self.assertEqual(first.material, self.pal_tube)
        self.assertIsNone(second.material)

        review = self.client.get(response.url)
        self.assertEqual(review.context["forms"][0]["material"].value(), self.pal_tube.pk)
        self.assertContains(review, "PAL-TUB")
        self.assertNotContains(review, "JOE -")
        catalog = self.client.get(reverse("stock:receipt_review_catalog", args=[receipt.pk, self.palatium.pk])).json()
        self.assertEqual([entry["id"] for entry in catalog["materials"]], [self.pal_tube.pk])
        self.assertEqual(catalog["suggestions"], {str(first.pk): self.pal_tube.pk})
        changed = self.client.get(reverse("stock:receipt_review_catalog", args=[receipt.pk, self.location.pk])).json()
        self.assertEqual(changed["suggestions"], {str(first.pk): self.tube.pk, str(second.pk): self.elbow.pk})

        invalid = self.client.post(response.url, {**self.review_data(receipt), "destination": self.palatium.pk})
        self.assertContains(invalid, "Selecione um material do catalogo do destino.")
        self.assertFalse(StockBalance.objects.filter(location=self.palatium).exists())
        with self.assertRaisesMessage(ValidationError, "material indisponivel no catalogo do destino"):
            confirm_receipt(receipt.pk, {
                first.pk: {"material": self.tube}, second.pk: {"material": self.elbow},
            }, self.user, destination_id=self.palatium.pk)

    def manual_data(self, **overrides):
        return {
            "action": "manual", "manual-destination": self.palatium.pk,
            "manual-received_on": "2026-07-20", "manual-request_id": str(uuid4()),
            "manual-source": "Entrega direta", "manual-reason": "Doacao",
            "materials-TOTAL_FORMS": "1", "materials-INITIAL_FORMS": "0",
            "materials-0-original_unit": "UN", "materials-0-original_quantity": "3",
            **overrides,
        }

    def test_manual_catalog_blocks_another_catalog_and_creates_only_at_confirmation(self):
        catalog = self.client.get(reverse("stock:receipt_catalog", args=[self.palatium.pk])).json()
        self.assertEqual([entry["id"] for entry in catalog["materials"]], [self.pal_tube.pk])
        self.assertContains(
            self.client.post(self.url, self.manual_data(**{"materials-0-material": self.elbow.pk})),
            "Selecione um material do catalogo do destino.",
        )
        self.assertFalse(StockReceipt.objects.exists())

        response = self.client.post(self.url, self.manual_data(**{
            "materials-0-new_material_name": "Joelho Teste",
            "materials-0-new_material_unit": self.elbow.unit_id,
        }))
        self.assertEqual(response.status_code, 302)
        item = StockReceipt.objects.get().items.get()
        self.assertIsNone(item.material_id)
        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual(Material.objects.filter(name="Joelho Teste").count(), 1)
        review = self.client.get(response.url)
        self.assertEqual(review.context["forms"][0]["new_material_name"].value(), "Joelho Teste")
        self.assertRedirects(self.client.post(response.url, {
            "destination": self.palatium.pk, f"item-{item.pk}-new_material_name": "Joelho Teste",
            f"item-{item.pk}-new_material_unit": self.elbow.unit_id,
        }), response.url)
        item.refresh_from_db()
        self.assertEqual(item.material.project_id, self.palatium.project_id)
        self.assertEqual(StockBalance.objects.get(material=item.material, location=self.palatium).quantity, 3)
        self.assertNotEqual(item.material_id, self.elbow.pk)

    def test_xml_new_material_and_movement_roll_back_together(self):
        response = self.upload(destination=self.palatium)
        receipt = StockReceipt.objects.get()
        first, second = receipt.items.all()
        data = {
            **self.review_data(receipt), "destination": self.palatium.pk,
            f"item-{first.pk}-material": self.pal_tube.pk, f"item-{second.pk}-material": "",
            f"item-{second.pk}-new_material_name": "Joelho novo",
            f"item-{second.pk}-new_material_unit": self.elbow.unit_id,
        }
        with patch("stock.receiving.register_stock_movement", side_effect=self._fail_second()):
            self.assertContains(self.client.post(response.url, data), "Falha na movimentacao")
        self.assertFalse(Material.objects.filter(name="Joelho novo").exists())
        self.assertFalse(StockMovement.objects.exists())
        self.assertRedirects(self.client.post(response.url, data), response.url)
        self.assertEqual(Material.objects.get(name="Joelho novo").project_id, self.palatium.project_id)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_new_material_does_not_duplicate_existing_registration_in_destination(self):
        response = self.client.post(self.url, self.manual_data(**{
            "materials-0-new_material_name": "TUBO TESTE",
            "materials-0-new_material_unit": self.pal_tube.unit_id,
        }))
        item = StockReceipt.objects.get().items.get()
        review = self.client.post(response.url, {
            "destination": self.palatium.pk, f"item-{item.pk}-new_material_name": "TUBO TESTE",
            f"item-{item.pk}-new_material_unit": self.pal_tube.unit_id,
            f"item-{item.pk}-quantity": "3", f"item-{item.pk}-reason": "Quantidade convertida",
        })
        self.assertContains(review, "este material ja existe no destino")
        self.assertFalse(StockMovement.objects.exists())
        self.assertEqual(Material.objects.filter(project_id=self.palatium.project_id).count(), 1)

    def test_receiving_does_not_grant_material_creation_permission(self):
        staff = get_user_model().objects.create_user(username="recebedor", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="stock", codename="add_stockmovement"))
        self.client.force_login(staff)
        self.assertNotContains(self.client.get(self.url), "Cadastrar novo material no destino")
        self.assertContains(self.client.post(self.url, self.manual_data(**{
            "materials-0-new_material_name": "Novo",
            "materials-0-new_material_unit": self.elbow.unit_id,
        })), "Voce nao tem permissao para cadastrar materiais.")
        self.assertFalse(StockReceipt.objects.exists())

    def test_a_failure_on_second_movement_rolls_back_first(self):
        response = self.upload()
        receipt = StockReceipt.objects.get()
        with patch("stock.receiving.register_stock_movement", side_effect=self._fail_second()):
            self.assertContains(self.client.post(response.url, self.review_data(receipt)), "Falha na movimentacao")
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())
        receipt.refresh_from_db()
        self.assertIsNone(receipt.confirmed_at)

    def _fail_second(self):
        calls = 0

        def register(**kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise ValidationError("Falha na movimentacao")
            return register_stock_movement(**kwargs)

        return register

    def test_permission_is_required_for_post(self):
        staff = get_user_model().objects.create_user(username="leitura", is_staff=True)
        self.client.force_login(staff)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.upload().status_code, 403)
        self.assertFalse(StockReceipt.objects.exists())

    def test_save_partial_draft_preserves_selections_without_moving_stock_and_confirms_later(self):
        secondary = StockLocation.objects.create(
            code="PAL-2", name="Palatium Secundario", location_type="PROJECT", project=self.palatium.project,
        )
        project_url = reverse("stock:project_receipts", args=[self.palatium.project_id])
        uploaded = self.client.post(project_url, {
            "action": "invoice",
            "invoice-destination": self.palatium.pk,
            "invoice-received_on": "2026-07-20",
            "invoice-xml": SimpleUploadedFile("nota.xml", invoice_xml()),
        })
        self.assertEqual(uploaded.status_code, 302)
        receipt = StockReceipt.objects.get(access_key=KEY)
        first, second = receipt.items.all()
        review_url = uploaded.url

        # Salva rascunho parcial: item 1 com fator/motivo/almoxarifado diferente; item 2 com rascunho de novo material incompleto
        draft_post = self.client.post(review_url, {
            "action": "save_draft",
            "destination": self.palatium.pk,
            "split_destinations": "on",
            f"item-{first.pk}-material": self.pal_tube.pk,
            f"item-{first.pk}-item_destination": secondary.pk,
            f"item-{first.pk}-factor": "6",
            f"item-{first.pk}-reason": "Vara de 6 m (rascunho)",
            f"item-{second.pk}-material": "",
            f"item-{second.pk}-new_material_name": "Joelho Rascunho",
            f"item-{second.pk}-new_material_unit": "",
            f"item-{second.pk}-new_material_brand": "Tigre",
        })
        self.assertRedirects(draft_post, review_url)

        # Nenhuma movimentacao, saldo ou material novo criado ainda
        receipt.refresh_from_db()
        self.assertIsNone(receipt.confirmed_at)
        self.assertIsNotNone(receipt.draft_saved_at)
        self.assertTrue(receipt.draft_split_destinations)
        self.assertFalse(StockMovement.objects.exists())
        self.assertFalse(StockBalance.objects.exists())
        self.assertFalse(Material.objects.filter(name="Joelho Rascunho").exists())

        # Lista de recebimentos indica "Rascunho salvo"
        index_resp = self.client.get(project_url)
        self.assertContains(index_resp, "Rascunho salvo")

        # Ao reabrir a tela, todas as selecoes do rascunho sao restauradas
        reloaded = self.client.get(review_url)
        self.assertContains(reloaded, "Rascunho salvo")
        self.assertContains(reloaded, "Vara de 6 m (rascunho)")
        self.assertContains(reloaded, "Joelho Rascunho")
        self.assertContains(reloaded, "Tigre")
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.draft_destination_id, secondary.pk)
        self.assertEqual(first.draft_factor, Decimal("6"))
        self.assertEqual(second.draft_new_material_name, "Joelho Rascunho")
        self.assertEqual(second.new_material_attributes, {"brand": "Tigre"})

        # Agora completa o item 2 e confirma definitivamente
        confirm_post = self.client.post(review_url, {
            "action": "confirm",
            "destination": self.palatium.pk,
            "split_destinations": "on",
            f"item-{first.pk}-material": self.pal_tube.pk,
            f"item-{first.pk}-item_destination": secondary.pk,
            f"item-{first.pk}-factor": "6",
            f"item-{first.pk}-reason": "Vara de 6 m (rascunho)",
            f"item-{second.pk}-material": "",
            f"item-{second.pk}-new_material_name": "Joelho Rascunho",
            f"item-{second.pk}-new_material_unit": self.elbow.unit_id,
            f"item-{second.pk}-new_material_brand": "Tigre",
        })
        self.assertRedirects(confirm_post, review_url)
        receipt.refresh_from_db()
        self.assertIsNotNone(receipt.confirmed_at)
        self.assertEqual(StockMovement.objects.count(), 2)
        self.assertEqual(
            StockBalance.objects.get(material=self.pal_tube, location=secondary).quantity,
            Decimal("12"),
        )
        created_mat = Material.objects.get(name="Joelho Rascunho", project=self.palatium.project)
        self.assertEqual(
            StockBalance.objects.get(material=created_mat, location=self.palatium).quantity,
            Decimal("4"),
        )

    def test_nfe_review_displays_last_unit_price_and_percentage_delta(self):
        def priced_xml(key, n_nf, tube_price, elbow_price):
            return (
                '<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">'
                f'<NFe><infNFe Id="NFe{key}"><ide><mod>55</mod><tpAmb>1</tpAmb>'
                f"<nNF>{n_nf}</nNF><dhEmi>2026-07-20T08:00:00-03:00</dhEmi></ide>"
                "<emit><CNPJ>12345678000199</CNPJ><xNome>Fornecedor Preco</xNome></emit>"
                '<det nItem="1"><prod><cProd>FORN-01</cProd><xProd>Tubo Teste</xProd>'
                f"<uCom>VR</uCom><qCom>2.0000</qCom><vUnCom>{tube_price}</vUnCom></prod></det>"
                '<det nItem="2"><prod><cProd>FORN-02</cProd><xProd>Joelho Teste</xProd>'
                f"<uCom>UN</uCom><qCom>4.0000</qCom><vUnCom>{elbow_price}</vUnCom></prod></det>"
                f"</infNFe></NFe><protNFe><infProt><chNFe>{key}</chNFe><tpAmb>1</tpAmb>"
                "<cStat>100</cStat></infProt></protNFe></nfeProc>"
            ).encode()

        # NF-e 1: Tubo 60,00 / VR (fator 6 => 10,00 / M); Joelho 5,00 / UN
        key_1 = "8" * 44
        up_1 = self.upload(priced_xml(key_1, "501", "60.0000", "5.0000"))
        receipt_1 = StockReceipt.objects.get(access_key=key_1)
        self.assertRedirects(self.client.post(up_1.url, self.review_data(receipt_1)), up_1.url)

        # NF-e 2: Tubo 75,00 / VR (com historico/fator 6 => 12,50 / M => +25,00%); Joelho 4,00 / UN (-20,00%)
        key_2 = "9" * 44
        up_2 = self.upload(priced_xml(key_2, "502", "75.0000", "4.0000"))
        receipt_2 = StockReceipt.objects.get(access_key=key_2)
        item_1, item_2 = receipt_2.items.all()
        self.assertEqual(item_1.original_unit_price, Decimal("75.0000"))
        self.assertEqual(item_2.original_unit_price, Decimal("4.0000"))

        # Salva rascunho com fator 6 no item 1 para conferir comparacao ja na unidade de estoque (M)
        self.client.post(up_2.url, {
            "action": "save_draft",
            "destination": self.location.pk,
            f"item-{item_1.pk}-material": self.tube.pk,
            f"item-{item_1.pk}-factor": "6",
            f"item-{item_1.pk}-reason": "Vara de 6 m",
            f"item-{item_2.pk}-material": self.elbow.pk,
        })

        review = self.client.get(up_2.url)
        self.assertEqual(review.status_code, 200)
        self.assertContains(review, "R$ 10,00")
        self.assertContains(review, "+25,00%")
        self.assertContains(review, "R$ 5,00")
        self.assertContains(review, "-20,00%")
        self.assertContains(review, "NF-e 501")

        # Catalog endpoint tambem expoe price_history para atualizacao dinamica no front-end
        catalog_resp = self.client.get(
            reverse("stock:receipt_review_catalog", args=[receipt_2.pk, self.location.pk]),
        )
        self.assertEqual(catalog_resp.status_code, 200)
        payload = catalog_resp.json()
        self.assertEqual(payload["price_history"][str(self.tube.pk)]["unit_price"], "10.0000")
        self.assertEqual(payload["price_history"][str(self.elbow.pk)]["unit_price"], "5.0000")
