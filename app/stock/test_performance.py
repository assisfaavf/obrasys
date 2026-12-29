from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from billing.models import MeasurementLine, MeasurementLineKind, MeasurementPeriod
from catalog.models import BudgetItem, Unit
from catalog.units import canonical_unit_code, default_unit_name, default_unit_order
from core.models import Client, Project
from stock.material_classifier import infer_material_attributes
from stock.material_matching import description_key, project_description_key
from stock.measurement_posting import _selection
from stock.models import (
    Material,
    MaterialAlias,
    MaterialEapReference,
    MaterialSupplierReference,
    StockLocation,
    StockLocationType,
    StockMovementType,
)
from stock.receiving import create_receipt
from stock.services import register_stock_movement
from stock.stock_reports import get_stock_movements_report


@override_settings(ROOT_URLCONF="config.urls")
class StockPerformanceRegressionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="stock-perf-qa",
            email="stockperf@example.com",
            password="secret",
        )
        self.client.force_login(self.user)
        self.client_obj = Client.objects.create(name="Cliente Stock Perf")
        self.project = Project.objects.create(name="Obra Stock Perf", client=self.client_obj)
        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.warehouse = StockLocation.objects.create(
            code="ALM-PERF",
            name="Almoxarifado Perf",
            location_type=StockLocationType.PROJECT,
            project=self.project,
            is_active=True,
        )
        self.other_warehouse = StockLocation.objects.create(
            code="ALM-PERF-2",
            name="Almoxarifado Perf 2",
            location_type=StockLocationType.PROJECT,
            project=self.project,
            is_active=True,
        )

    def test_stock_reports_home_uses_low_constant_queries_independent_of_movements_count(self):
        material = Material.objects.create(
            code="PERF-MAT-1", name="Cabo Perf", unit=self.unit_m, project=self.project,
        )
        for idx in range(5):
            register_stock_movement(
                material=material,
                location=self.warehouse,
                movement_type=StockMovementType.IN,
                quantity=Decimal("2.000"),
                note=f"Mov {idx}",
                created_by=self.user,
            )

        url = reverse("stock:reports_home")
        with CaptureQueriesContext(connection) as ctx_small:
            resp_small = self.client.get(url)
        self.assertEqual(resp_small.status_code, 200)
        self.assertEqual(resp_small.context["summary"]["movement_count"], 5)
        self.assertEqual(len(resp_small.context["summary"]["latest_movements"]), 5)

        for idx in range(30):
            register_stock_movement(
                material=material,
                location=self.warehouse,
                movement_type=StockMovementType.IN,
                quantity=Decimal("1.000"),
                note=f"Mov extra {idx}",
                created_by=self.user,
            )

        with CaptureQueriesContext(connection) as ctx_large:
            resp_large = self.client.get(url)
        self.assertEqual(resp_large.status_code, 200)
        self.assertEqual(resp_large.context["summary"]["movement_count"], 35)
        self.assertEqual(len(resp_large.context["summary"]["latest_movements"]), 10)
        self.assertEqual(len(ctx_large), len(ctx_small))

    def test_stock_movements_report_paginates_and_preserves_full_filtered_totals(self):
        material = Material.objects.create(
            code="PERF-PAG-1", name="Tubo Paginado", unit=self.unit_un, project=self.project,
        )
        for idx in range(105):
            register_stock_movement(
                material=material,
                location=self.warehouse,
                movement_type=StockMovementType.IN,
                quantity=Decimal("2.000"),
                note=f"Entrada {idx}",
                created_by=self.user,
            )

        # Service pagination
        page_1 = get_stock_movements_report({}, page=1, per_page=100)
        page_2 = get_stock_movements_report({}, page=2, per_page=100)
        self.assertEqual(page_1["count"], 105)
        self.assertEqual(page_1["total_quantity"], Decimal("210.000"))
        self.assertEqual(len(page_1["rows"]), 100)
        self.assertEqual(len(page_2["rows"]), 5)

        # View pagination preserves totals and renders controls
        url = reverse("stock:report_movements")
        resp_p1 = self.client.get(url)
        self.assertEqual(resp_p1.status_code, 200)
        self.assertEqual(len(resp_p1.context["report"]["rows"]), 100)
        self.assertEqual(resp_p1.context["report"]["count"], 105)
        self.assertContains(resp_p1, "Pagina 1 de 2")
        self.assertContains(resp_p1, "Proxima")

        resp_p2 = self.client.get(url, {"page": "2"})
        self.assertEqual(resp_p2.status_code, 200)
        self.assertEqual(len(resp_p2.context["report"]["rows"]), 5)
        self.assertContains(resp_p2, "Pagina 2 de 2")
        self.assertContains(resp_p2, "Anterior")

    def _seed_invoice_catalog_and_lines(self, count: int, prefix: str):
        materials = []
        lines = []
        for idx in range(1, count + 1):
            mat = Material.objects.create(
                code=f"{prefix}-M-{idx:03d}",
                name=f"Material NF {prefix} {idx:03d}",
                unit=self.unit_un,
                project=self.project,
            )
            materials.append(mat)
            if idx % 3 == 0:
                MaterialSupplierReference.objects.create(
                    material=mat,
                    supplier_document="12345678000199",
                    supplier_code=f"SUP-{prefix}-{idx:03d}",
                    access_key=f"{prefix[-1]}{'1' * 43}"[:44],
                    item_number=idx,
                )
            elif idx % 3 == 1:
                MaterialEapReference.objects.create(
                    material=mat,
                    eap_code=f"9.{idx:03d}",
                    stock_description=f"Desc EAP {prefix} {idx:03d}",
                    description_key=description_key(f"Desc EAP {prefix} {idx:03d}"),
                    source_unit="un",
                )
            else:
                MaterialAlias.objects.create(
                    material=mat,
                    alias=f"Alias {prefix} {idx:03d}",
                    supplier="Fornecedor Perf",
                )

            if idx % 3 == 0:
                desc = f"Item Qualquer {idx}"
                sup_code = f"SUP-{prefix}-{idx:03d}"
            elif idx % 3 == 1:
                desc = f"Desc EAP {prefix} {idx:03d}"
                sup_code = f"UNMATCHED-{idx}"
            else:
                desc = f"Alias {prefix} {idx:03d}"
                sup_code = f"UNMATCHED-{idx}"

            lines.append(
                {
                    "number": idx,
                    "supplier_code": sup_code,
                    "description": desc,
                    "original_unit": "un",
                    "original_quantity": Decimal("5.0000"),
                }
            )
        return materials, lines

    def test_nfe_create_review_and_catalog_use_constant_queries_as_invoice_items_grow(self):
        mats_small, lines_small = self._seed_invoice_catalog_and_lines(3, "S1")
        with CaptureQueriesContext(connection) as ctx_create_small:
            receipt_small, _ = create_receipt(
                data={
                    "access_key": "1" * 44,
                    "invoice_number": "1001",
                    "source": "Fornecedor Perf",
                    "supplier_document": "12345678000199",
                    "issued_on": date(2026, 5, 1),
                    "received_on": date(2026, 5, 2),
                    "destination": self.warehouse,
                },
                lines=lines_small,
                user=self.user,
            )

        review_small_url = reverse("stock:project_receipt_review", args=[self.project.pk, receipt_small.pk])
        with CaptureQueriesContext(connection) as ctx_review_small:
            resp_review_small = self.client.get(review_small_url)
        self.assertEqual(resp_review_small.status_code, 200)

        catalog_small_url = reverse(
            "stock:project_receipt_review_catalog",
            args=[self.project.pk, receipt_small.pk, self.other_warehouse.pk],
        )
        with CaptureQueriesContext(connection) as ctx_catalog_small:
            resp_cat_small = self.client.get(catalog_small_url)
        self.assertEqual(resp_cat_small.status_code, 200)

        # Now repeat with 20 items on the invoice (6.6x more items)
        mats_large, lines_large = self._seed_invoice_catalog_and_lines(20, "L2")
        with CaptureQueriesContext(connection) as ctx_create_large:
            receipt_large, _ = create_receipt(
                data={
                    "access_key": "2" * 44,
                    "invoice_number": "1002",
                    "source": "Fornecedor Perf",
                    "supplier_document": "12345678000199",
                    "issued_on": date(2026, 5, 1),
                    "received_on": date(2026, 5, 2),
                    "destination": self.warehouse,
                },
                lines=lines_large,
                user=self.user,
            )

        # All 20 items matched their exact expected material
        saved_by_num = {item.number: item.material_id for item in receipt_large.items.all()}
        for idx, mat in enumerate(mats_large, start=1):
            self.assertEqual(saved_by_num[idx], mat.pk)

        review_large_url = reverse("stock:project_receipt_review", args=[self.project.pk, receipt_large.pk])
        with CaptureQueriesContext(connection) as ctx_review_large:
            resp_review_large = self.client.get(review_large_url)
        self.assertEqual(resp_review_large.status_code, 200)

        catalog_large_url = reverse(
            "stock:project_receipt_review_catalog",
            args=[self.project.pk, receipt_large.pk, self.other_warehouse.pk],
        )
        with CaptureQueriesContext(connection) as ctx_catalog_large:
            resp_cat_large = self.client.get(catalog_large_url)
        self.assertEqual(resp_cat_large.status_code, 200)

        # Query counts must stay constant O(1) independent of item count!
        self.assertEqual(len(ctx_create_large), len(ctx_create_small))
        self.assertEqual(len(ctx_review_large), len(ctx_review_small))
        self.assertEqual(len(ctx_catalog_large), len(ctx_catalog_small))

    def test_material_description_key_indexed_lookup_eliminates_full_table_scan(self):
        target = Material.objects.create(
            code="KEY-TARGET",
            name="Disjuntor Bipolar 32A, fab. Schneider",
            unit=self.unit_un,
            project=self.project,
        )
        self.assertEqual(target.description_key, project_description_key("Disjuntor Bipolar 32A"))

        # Updating name with update_fields=["name"] refreshes description_key automatically
        target.name = "Disjuntor Bipolar 40A"
        target.save(update_fields=["name"])
        target.refresh_from_db()
        self.assertEqual(target.description_key, project_description_key("Disjuntor Bipolar 40A"))

        # Seed extra noise materials in the same project
        for idx in range(15):
            Material.objects.create(
                code=f"NOISE-{idx:02d}",
                name=f"Outro Material {idx}",
                unit=self.unit_un,
                project=self.project,
            )

        budget_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="7.1.01",
            description="Disjuntor Bipolar 40A",
            unit=self.unit_un,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
        )
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        line = MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=budget_item,
            qty_period=Decimal("2.000"),
        )

        with CaptureQueriesContext(connection) as ctx:
            selected_material, _action, _factor, reason = _selection(line)

        self.assertEqual(selected_material, target)
        self.assertEqual(reason, "")
        sql_blob = "\n".join(q["sql"] for q in ctx.captured_queries)
        self.assertIn("description_key", sql_blob)

    def test_unit_si_standardization_and_common_first_ordering(self):
        self.assertEqual(canonical_unit_code("MT"), "m")
        self.assertEqual(canonical_unit_code("PC"), "un")
        self.assertEqual(canonical_unit_code("M2"), "m²")
        self.assertEqual(canonical_unit_code("LT"), "L")
        self.assertEqual(canonical_unit_code("VARA"), "vr")
        self.assertEqual(canonical_unit_code("PA"), "par")
        self.assertEqual(default_unit_name("kg"), "Quilograma")
        self.assertEqual(default_unit_name("L"), "Litro")

        unit_gl = Unit.objects.create(code="gl", name="Galão")
        unit_kg = Unit.objects.create(code="kg", name="Quilograma")
        unit_vr = Unit.objects.create(code="vr", name="Vara")
        ordered_codes = list(Unit.objects.values_list("code", flat=True))
        # un (10), m (20), vr (30), kg (40), gl (90) — most common first, not alphabetical!
        self.assertEqual(ordered_codes, ["un", "m", "vr", "kg", "gl"])
        self.assertLess(default_unit_order("un"), default_unit_order("m"))
        self.assertLess(unit_vr.display_order, unit_kg.display_order)
        self.assertLess(unit_kg.display_order, unit_gl.display_order)

    def test_material_classifier_infers_attributes_and_disambiguates_nfe_by_brand(self):
        inferred_cable = infer_material_attributes(
            "CABO FLEXIVEL 2,5MM PRETO FAB. COBRECOM",
            raw_unit="MT",
        )
        self.assertEqual(inferred_cable["unit_code"], "m")
        self.assertEqual(inferred_cable["item_type"], "Cabo")
        self.assertEqual(inferred_cable["category"], "Elétrica")
        self.assertEqual(inferred_cable["brand"], "COBRECOM")

        inferred_pipe = infer_material_attributes(
            "Tubo PVC Esgoto 100mm Tigre",
            raw_unit="VARA",
        )
        self.assertEqual(inferred_pipe["unit_code"], "vr")
        self.assertEqual(inferred_pipe["item_type"], "Tubo")
        self.assertEqual(inferred_pipe["category"], "PVC")
        self.assertEqual(inferred_pipe["brand"], "TIGRE")

        # Disambiguate two equivalent materials by brand
        mat_tigre = Material.objects.create(
            code="TUB-T", name="Tubo PVC 50mm", brand="TIGRE", item_type="Tubo", unit=self.unit_un, project=self.project,
        )
        Material.objects.create(
            code="TUB-A", name="Tubo PVC 50mm", brand="AMANCO", item_type="Tubo", unit=self.unit_un, project=self.project,
        )
        receipt, _ = create_receipt(
            data={
                "access_key": "8" * 44,
                "invoice_number": "8801",
                "source": "Fornecedor Teste",
                "supplier_document": "12345678000199",
                "issued_on": date(2026, 6, 1),
                "received_on": date(2026, 6, 2),
                "destination": self.warehouse,
            },
            lines=[
                {
                    "number": 1,
                    "supplier_code": "X-1",
                    "description": "PVC TUBO 50MM TIGRE",
                    "original_unit": "UN",
                    "original_quantity": Decimal("12.0000"),
                }
            ],
            user=self.user,
        )
        self.assertEqual(receipt.items.get().material, mat_tigre)

        # Review page renders placeholder quantity, factor toggle, hidden reason, and inferred data attributes
        review_resp = self.client.get(reverse("stock:project_receipt_review", args=[self.project.pk, receipt.pk]))
        self.assertEqual(review_resp.status_code, 200)
        self.assertContains(review_resp, 'placeholder="12"')
        self.assertContains(review_resp, "data-factor-toggle")
        self.assertContains(review_resp, "data-factor-group hidden")
        self.assertContains(review_resp, "data-reason-group hidden")
        self.assertContains(review_resp, 'data-inferred-item-type="Tubo"')
        self.assertContains(review_resp, 'data-inferred-brand="TIGRE"')

    def test_nfe_review_matches_commercial_description_and_prefills_unmatched_new_material(self):
        unit_vr = Unit.objects.create(code="vr", name="Vara")
        cabo_25 = Material.objects.create(
            code="QA-C25", name="Cabo Flexivel 2,5mm Preto", unit=self.unit_m, project=self.project,
        )
        Material.objects.create(
            code="QA-C40", name="Cabo Flexivel 4,0mm Azul", unit=self.unit_m, project=self.project,
        )
        receipt, _ = create_receipt(
            data={
                "access_key": "7" * 44,
                "invoice_number": "48712",
                "source": "Nordeste Materiais Ltda",
                "supplier_document": "04567890000142",
                "issued_on": date(2026, 12, 28),
                "received_on": date(2026, 12, 29),
                "destination": self.warehouse,
            },
            lines=[
                {
                    "number": 1,
                    "supplier_code": "7896501202501",
                    "description": "CABO FLEXIVEL 750V 2,5MM2 PRETO ROLO 100M COBRECOM",
                    "original_unit": "MT",
                    "original_quantity": Decimal("300.0000"),
                },
                {
                    "number": 2,
                    "supplier_code": "10110100",
                    "description": "TUBO PVC ESGOTO SERIE NORMAL 100MM BARRA 6M AMANCO",
                    "original_unit": "VARA",
                    "original_quantity": Decimal("18.0000"),
                },
            ],
            user=self.user,
        )

        review_resp = self.client.get(reverse("stock:project_receipt_review", args=[self.project.pk, receipt.pk]))
        self.assertEqual(review_resp.status_code, 200)
        forms = review_resp.context["forms"]

        # Item 1 matched existing stock material (and did NOT prefill new_material)
        self.assertEqual(forms[0]["material"].value(), cabo_25.pk)
        self.assertFalse(forms[0]["new_material_name"].value())

        # Item 2 had no catalog match -> server pre-filled new_material_* fields directly!
        self.assertIsNone(forms[1]["material"].value())
        self.assertEqual(forms[1]["new_material_name"].value(), "TUBO PVC ESGOTO SERIE NORMAL 100MM BARRA 6M AMANCO")
        self.assertEqual(str(forms[1]["new_material_unit"].value()), str(unit_vr.pk))
        self.assertEqual(forms[1]["new_material_item_type"].value(), "Tubo")
        self.assertEqual(forms[1]["new_material_category"].value(), "PVC")
        self.assertEqual(forms[1]["new_material_brand"].value(), "AMANCO")

    def test_material_classifier_handles_real_brazilian_nfe_abbreviations_and_suppliers(self):
        cases = [
            ("TEE p/ Gas 20 - 20 - 20mm", "UN", "ASTRA S/A. INDUSTRIA E COMERCIO", "un", "Tê", "Gás", "ASTRA"),
            ("MEDID GAS G0.6 BSP 1/2\"", "PC", "LAO INDUSTRIA LTDA.", "un", "Medidor", "Gás", "LAO"),
            ("BASE REG DE GAVETA 1 DN25-B", "PEÇ", "Dexco S.A.", "un", "Registro", "Hidrossanitário", "DECA"),
            ("TORN DE BOIA 11/2 DN40-B", "PEÇ", "Dexco S.A.", "un", "Torneira", "Louças e Metais", "DECA"),
            ("ELETR.PRE.ZINC.LEVE 3/4'C/RL-TP", "BRS", "ELECON INDUSTRIA E COMERCIO LTDA", "vr", "Eletroduto", "Ferro Galvanizado", "ELECON"),
            ("CONDULETE EM ALUMINIO TIPO E DE 3/4", "UN", "TRAMONTINA ELETRIK S.A.", "un", "Condulete", "Elétrica", "TRAMONTINA"),
            ("JOEL 90 SOLD C/BUC LAT RE 25x1/2 TIG", "UN", "M. A. FROTA & CIA LTDA", "un", "Joelho", "PVC", ""),
            ("ADAPT SOLD CURT C/B. ROSC 32x1\" TIGR", "UN", "M. A. FROTA & CIA LTDA", "un", "Adaptador", "PVC", "TIGRE"),
            ("TE 90 AQUATHERM 35 X 28", "UN", "M. A. FROTA & CIA LTDA", "un", "Tê", "PVC", "TIGRE"),
            ("JUNCAO SIMPLES DE 100x50 TIGRE", "UN", "M. A. FROTA & CIA LTDA", "un", "Junção", "Hidrossanitário", "TIGRE"),
            ("CAP SR DE 50 MM TIGRE", "UN", "M. A. FROTA & CIA LTDA", "un", "Cap/Tampão", "PVC", "TIGRE"),
            ("CAMPAINHA ELETRONICA BIVOLT 110/220V", "UN", "TRAMONTINA ELETRIK S.A.", "un", "Campainha", "Elétrica", "TRAMONTINA"),
        ]
        for desc, raw_unit, source, exp_unit, exp_type, exp_cat, exp_brand in cases:
            with self.subTest(desc=desc):
                res = infer_material_attributes(desc, raw_unit=raw_unit, source=source)
                self.assertEqual(res["unit_code"], exp_unit)
                self.assertEqual(res["item_type"], exp_type)
                self.assertEqual(res["category"], exp_cat)
                if exp_brand:
                    self.assertEqual(res["brand"], exp_brand)

    def test_movements_report_hides_44_digit_nfe_key_in_display_but_keeps_db_audit(self):
        material = Material.objects.create(
            code="MOV-NOTE-1", name="Disjuntor Teste", unit=self.unit_un, project=self.project,
        )
        access_key = "23260511223344000188550010000222001000022200"
        movement = register_stock_movement(
            material=material,
            location=self.warehouse,
            movement_type=StockMovementType.PURCHASE_IN,
            quantity=Decimal("5.000"),
            note=f"NF-e 22200, chave {access_key}, item 1 | Distribuidora QA",
            created_by=self.user,
        )
        self.assertIn(access_key, movement.note)

        resp = self.client.get(reverse("stock:report_movements"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "NF-e 22200, item 1 | Distribuidora QA")
        self.assertNotContains(resp, access_key)
