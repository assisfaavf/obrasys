from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.forms.models import inlineformset_factory
from django.test import TestCase
from django.urls import reverse

from catalog.forms import (
    BudgetImportUploadForm,
    BudgetItemAdditionalMaterialForm,
    BudgetItemAdditionalMaterialInlineFormSet,
)
from catalog.models import (
    BudgetImportJobStatus,
    BudgetImportMode,
    BudgetItem,
    BudgetItemAdditionalMaterial,
    Discipline,
    Unit,
)
from catalog.services.budget_import import (
    IMPORT_TEMPLATE_NAME,
    MAX_CSV_BYTES,
    apply_import_job,
    build_preview_data,
    create_preview_job,
    parse_decimal,
)
from catalog.utils import strip_manufacturer_hint
from core.models import Client, Project
from utils.paths import get_template_path


class DecimalNormalizationTests(TestCase):
    def test_parse_decimal_accepts_comma_and_dot_formats(self):
        self.assertEqual(parse_decimal("1.234,56", empty_is_zero=False), Decimal("1234.56"))
        self.assertEqual(parse_decimal("1,234.56", empty_is_zero=False), Decimal("1234.56"))
        self.assertEqual(parse_decimal("1234,56", empty_is_zero=False), Decimal("1234.56"))
        self.assertEqual(parse_decimal("", empty_is_zero=True), Decimal("0"))

    def test_parse_decimal_preserves_three_and_four_decimal_numbers(self):
        self.assertEqual(parse_decimal("0,500", empty_is_zero=False), Decimal("0.500"))
        self.assertEqual(parse_decimal("0.500", empty_is_zero=False), Decimal("0.500"))
        self.assertEqual(parse_decimal("0.125", empty_is_zero=False), Decimal("0.125"))
        self.assertEqual(parse_decimal("1,250", empty_is_zero=False), Decimal("1.250"))
        self.assertEqual(parse_decimal("1.250", empty_is_zero=False), Decimal("1.250"))
        self.assertEqual(parse_decimal("12,3456", empty_is_zero=False), Decimal("12.3456"))
        self.assertEqual(parse_decimal("12.3456", empty_is_zero=False), Decimal("12.3456"))

    def test_parse_decimal_handles_multi_thousands_and_rejects_malformed_groups(self):
        self.assertEqual(parse_decimal("1.234.567", empty_is_zero=False), Decimal("1234567"))
        self.assertEqual(parse_decimal("1,234,567", empty_is_zero=False), Decimal("1234567"))
        self.assertEqual(parse_decimal("1.234.567,890", empty_is_zero=False), Decimal("1234567.890"))
        self.assertEqual(parse_decimal("1,234,567.890", empty_is_zero=False), Decimal("1234567.890"))

        for invalid in ("", "1.2,34", "1,2.34", "1.2.3", "1,2,3", "abc"):
            with self.subTest(raw=invalid):
                with self.assertRaises(ValueError):
                    parse_decimal(invalid, empty_is_zero=False)

    def test_strip_manufacturer_hint_removes_trailing_fabricator_suggestions(self):
        self.assertEqual(
            strip_manufacturer_hint("Bacia sanitária convencional - FAB. ASTRA OU EQUIVALENTE"),
            "Bacia sanitária convencional",
        )
        self.assertEqual(
            strip_manufacturer_hint("Tubo PVC soldável MARCA: TIGRE, AMANCO"),
            "Tubo PVC soldável",
        )
        self.assertEqual(
            strip_manufacturer_hint("Registro de pressão (FAB. DECA OU EQUIVALENTE)"),
            "Registro de pressão",
        )
        self.assertEqual(
            strip_manufacturer_hint("Tubo PVC (50mm) - FAB. TIGRE"),
            "Tubo PVC (50mm)",
        )
        self.assertEqual(
            strip_manufacturer_hint("Registro de esfera (MARCA DECA)"),
            "Registro de esfera",
        )
        self.assertEqual(
            strip_manufacturer_hint("Tubo PVC 50mm - MARCA TIGRE"),
            "Tubo PVC 50mm",
        )

    def test_strip_manufacturer_hint_preserves_legitimate_words(self):
        preserved_cases = (
            "Fita de marcação",
            "Tubo fabricado em PVC",
            "Caixa pré-fabricada de concreto",
            "Tubo sem marca",
            "Fita para marca d'água",
            "Tubo PVC (sem marca)",
        )
        for text in preserved_cases:
            with self.subTest(text=text):
                self.assertEqual(strip_manufacturer_hint(text), text)


class BudgetImportServiceTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(name="Cliente Teste")
        self.project = Project.objects.create(name="Projeto Teste", client=self.client_obj)
        self.unit = Unit.objects.create(code="M2", name="Metro quadrado")

    def _make_csv(self, lines: list[str]) -> bytes:
        content = "\n".join(lines)
        return content.encode("utf-8")

    def test_upsert_by_eap_updates_existing_item(self):
        BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Descricao antiga",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("1"),
        )

        csv_content = self._make_csv(
            [
                "ITEM,MATERIAL / SERVICO,UD,QUANT,P. UNIT MAT,P. UNIT MDO",
                "1.1,Descricao nova,H,15,2.50,3.75",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="orcamento.csv",
            csv_content=csv_content,
            created_by=None,
        )

        summary = apply_import_job(job)

        self.assertEqual(summary["created"], 0)
        self.assertEqual(summary["updated"], 1)

        item = BudgetItem.objects.get(project=self.project, eap_code="1.1")
        self.assertEqual(item.description, "Descricao nova")
        self.assertEqual(item.qty_contracted, Decimal("15"))
        self.assertEqual(item.pu_material, Decimal("2.50"))
        self.assertEqual(item.pu_labor, Decimal("3.75"))
        self.assertEqual(item.unit.code, "H")

    def test_replace_all_deactivates_missing_items(self):
        BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Item A",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("1"),
            is_active=True,
        )
        missing_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.2",
            description="Item B",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("1"),
            is_active=True,
        )

        csv_content = self._make_csv(
            [
                "ITEM,MATERIAL / SERVICO,UD,QUANT,P. UNIT MAT,P. UNIT MDO",
                "1.1,Item A atualizado,M2,11,1.10,1.20",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.REPLACE_ALL,
            original_filename="orcamento_replace.csv",
            csv_content=csv_content,
            created_by=None,
        )

        summary = apply_import_job(job)

        self.assertEqual(summary["deactivated"], 1)
        missing_item.refresh_from_db()
        self.assertFalse(missing_item.is_active)

    def test_official_import_template_builds_preview_without_errors(self):
        csv_content = get_template_path(IMPORT_TEMPLATE_NAME).read_bytes()

        preview = build_preview_data(csv_content)

        self.assertEqual(preview["rows_total"], 3)
        self.assertEqual(preview["missing_fields"], [])
        self.assertEqual(preview["errors"], [])
        self.assertTrue(all(row["valid"] for row in preview["normalized_rows"]))

    def test_preview_and_import_strip_trailing_manufacturer_hint_from_description(self):
        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.1;Tubo PVC soldavel - FAB.TIGRE, AMANCO;M;15;2.50;3.75",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="orcamento.csv",
            csv_content=csv_content,
            created_by=None,
        )

        preview_rows = job.preview_json["preview_rows"]
        self.assertEqual(preview_rows[0]["description"], "Tubo PVC soldavel")

        summary = apply_import_job(job)

        self.assertEqual(summary["created"] + summary["updated"], 1)
        self.assertEqual(summary["errors"], [])
        item = BudgetItem.objects.get(project=self.project, eap_code="1.1")
        self.assertEqual(item.description, "Tubo PVC soldavel")

    def test_import_preserves_three_decimal_contracted_quantities(self):
        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.1;Cabo flexivel 2,5mm;M;0,500;2,1250;1,0500",
                "1.2;Fita de marcação;M;1.250;3.50;0.75",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="decimais.csv",
            csv_content=csv_content,
            created_by=None,
        )

        summary = apply_import_job(job)

        self.assertEqual(summary["created"], 2)
        self.assertEqual(summary["errors"], [])
        item_1 = BudgetItem.objects.get(project=self.project, eap_code="1.1")
        item_2 = BudgetItem.objects.get(project=self.project, eap_code="1.2")
        self.assertEqual(item_1.qty_contracted, Decimal("0.500"))
        self.assertEqual(item_1.pu_material, Decimal("2.1250"))
        self.assertEqual(item_1.pu_labor, Decimal("1.0500"))
        self.assertEqual(item_2.description, "Fita de marcação")
        self.assertEqual(item_2.qty_contracted, Decimal("1.250"))

    def test_preview_flags_duplicate_eap_code_in_same_csv(self):
        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.1;Item original;M;10;1,00;2,00",
                "1.1;Item duplicado;M;20;3,00;4,00",
            ]
        )
        preview = build_preview_data(csv_content)

        self.assertTrue(preview["normalized_rows"][0]["valid"])
        self.assertFalse(preview["normalized_rows"][1]["valid"])
        self.assertTrue(
            any("duplicado" in err for err in preview["normalized_rows"][1]["errors"])
        )

    def test_preview_validates_field_lengths_and_decimal_precision(self):
        long_eap = "1" * 41
        long_desc = "A" * 256
        long_unit = "U" * 21
        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                f"{long_eap};{long_desc};{long_unit};1,2345;2,12345;10000000000",
            ]
        )
        preview = build_preview_data(csv_content)
        errors = preview["normalized_rows"][0]["errors"]

        self.assertFalse(preview["normalized_rows"][0]["valid"])
        self.assertTrue(any("eap_code excede 40" in e for e in errors))
        self.assertTrue(any("description excede 255" in e for e in errors))
        self.assertTrue(any("unit excede 20" in e for e in errors))
        self.assertTrue(any("qty_contracted excede 3 casas decimais" in e for e in errors))
        self.assertTrue(any("pu_material excede 4 casas decimais" in e for e in errors))
        self.assertTrue(any("pu_labor excede o limite numerico" in e for e in errors))

    def test_preview_rejects_oversized_csv_and_row_limit(self):
        oversized = b"a" * (MAX_CSV_BYTES + 1)
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="grande.csv",
            csv_content=oversized,
            created_by=None,
        )
        self.assertEqual(job.status, BudgetImportJobStatus.ERROR)
        self.assertIn("excede o limite", job.summary_json["error_message"])

        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.1;Item 1;M;1;1;1",
                "1.2;Item 2;M;1;1;1",
                "1.3;Item 3;M;1;1;1",
            ]
        )
        with patch("catalog.services.budget_import.MAX_CSV_ROWS", 2):
            with self.assertRaises(ValueError):
                build_preview_data(csv_content)

    def test_reapplying_applied_job_raises_without_corrupting_status(self):
        csv_content = self._make_csv(
            [
                "ITEM,MATERIAL / SERVICO,UD,QUANT,P. UNIT MAT,P. UNIT MDO",
                "1.1,Item unico,M2,10,1.00,2.00",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="unico.csv",
            csv_content=csv_content,
            created_by=None,
        )
        first_summary = apply_import_job(job)
        self.assertEqual(job.status, BudgetImportJobStatus.APPLIED)

        with self.assertRaises(ValueError):
            apply_import_job(job)

        job.refresh_from_db()
        self.assertEqual(job.status, BudgetImportJobStatus.APPLIED)
        self.assertEqual(job.summary_json, first_summary)
        self.assertNotIn("error_message", job.summary_json)

    def test_replace_all_blocks_when_no_valid_rows_and_preserves_existing_items(self):
        existing_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Item ativo",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("1"),
            is_active=True,
        )
        csv_content = self._make_csv(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.2;Item invalido;M2;-5;1,00;1,00",
            ]
        )
        job = create_preview_job(
            project=self.project,
            mode=BudgetImportMode.REPLACE_ALL,
            original_filename="invalido.csv",
            csv_content=csv_content,
            created_by=None,
        )

        with self.assertRaises(ValueError):
            apply_import_job(job)

        existing_item.refresh_from_db()
        self.assertTrue(existing_item.is_active)
        job.refresh_from_db()
        self.assertEqual(job.status, BudgetImportJobStatus.PREVIEW)


class BudgetImportAdminTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="admin-import",
            password="secret123",
            email="admin-import@example.com",
        )
        self.client.force_login(self.user)

    def test_new_import_page_displays_template_download_link(self):
        response = self.client.get(reverse("admin:catalog_budgetimportjob_new_import"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("admin:catalog_budgetimportjob_download_template"))
        self.assertContains(response, "Baixar modelo CSV")

    def test_download_template_returns_official_csv_file(self):
        response = self.client.get(reverse("admin:catalog_budgetimportjob_download_template"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn(IMPORT_TEMPLATE_NAME, response["Content-Disposition"])
        content = response.content
        self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
        decoded = content.decode("utf-8-sig")
        self.assertIn("ITEM;MATERIAL / SERVIÇO;UD;QUANT;P. UNIT MAT;P. UNIT MDO", decoded)

    def test_upload_form_rejects_csv_larger_than_limit(self):
        client_obj = Client.objects.create(name="Cliente Upload")
        project = Project.objects.create(name="Projeto Upload", client=client_obj)
        uploaded = SimpleUploadedFile("grande.csv", b"x" * (MAX_CSV_BYTES + 1), content_type="text/csv")

        form = BudgetImportUploadForm(
            data={"project": project.pk, "mode": BudgetImportMode.UPSERT_BY_EAP},
            files={"csv_file": uploaded},
        )

        self.assertFalse(form.is_valid())
        self.assertIn("csv_file", form.errors)

    def test_change_page_renders_preview_errors_and_summary_as_html_tables(self):
        client_obj = Client.objects.create(name="Cliente Preview Tabela")
        project = Project.objects.create(name="Projeto Preview Tabela", client=client_obj)
        csv_content = "\n".join(
            [
                "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO",
                "1.1;Fita <script>alert(1)</script> de marcação;M;0,500;2,1250;1,0500",
                "1.2;Linha invalida;M;-5;1,00;1,00",
            ]
        ).encode("utf-8")
        job = create_preview_job(
            project=project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="preview_tabela.csv",
            csv_content=csv_content,
            created_by=self.user,
        )

        change_url = reverse("admin:catalog_budgetimportjob_change", args=[job.pk])
        response = self.client.get(change_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<table class="budget-import-table">')
        self.assertContains(response, "Válido")
        self.assertContains(response, "Inválido")
        self.assertContains(response, "0.500")
        self.assertContains(response, "&lt;script&gt;alert(1)&lt;/script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertNotContains(response, "<pre>[")

        apply_url = reverse("admin:catalog_budgetimportjob_apply_import", args=[job.pk])
        apply_response = self.client.post(apply_url, follow=True)
        self.assertEqual(apply_response.status_code, 200)
        self.assertContains(apply_response, "budget-import-summary-table")
        self.assertContains(apply_response, "Criados")
        self.assertContains(apply_response, "Pulados")

        job.refresh_from_db()
        self.assertEqual(job.status, BudgetImportJobStatus.APPLIED)

        # Re-posting apply on an already applied job must keep APPLIED status.
        reapply_response = self.client.post(apply_url, follow=True)
        self.assertEqual(reapply_response.status_code, 200)
        job.refresh_from_db()
        self.assertEqual(job.status, BudgetImportJobStatus.APPLIED)

    def test_budget_import_admin_custom_views_enforce_permissions(self):
        user_model = get_user_model()
        staff_without_perms = user_model.objects.create_user(
            username="staff-sem-perm-catalog",
            password="secret123",
            is_staff=True,
        )
        client_obj = Client.objects.create(name="Cliente Perm")
        project = Project.objects.create(name="Projeto Perm", client=client_obj)
        csv_content = (
            "ITEM;MATERIAL / SERVICO;UD;QUANT;P. UNIT MAT;P. UNIT MDO\n"
            "1.1;Cabo;M;10;1,00;2,00\n"
        ).encode("utf-8")
        job = create_preview_job(
            project=project,
            mode=BudgetImportMode.UPSERT_BY_EAP,
            original_filename="perm.csv",
            csv_content=csv_content,
            created_by=self.user,
        )

        self.client.force_login(staff_without_perms)

        self.assertEqual(
            self.client.get(reverse("admin:catalog_budgetimportjob_new_import")).status_code,
            403,
        )
        self.assertEqual(
            self.client.get(reverse("admin:catalog_budgetimportjob_download_template")).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse("admin:catalog_budgetimportjob_apply_import", args=[job.pk])).status_code,
            403,
        )
        job.refresh_from_db()
        self.assertEqual(job.status, BudgetImportJobStatus.PREVIEW)


class BudgetItemDisplayTests(TestCase):
    def test_budget_item_can_reference_registered_discipline(self):
        client = Client.objects.create(name="Cliente Disciplina")
        project = Project.objects.create(name="Projeto Disciplina", client=client)
        unit = Unit.objects.create(code="un", name="Unidade")
        discipline = Discipline.objects.create(name="Eletrica", code="ELE")

        item = BudgetItem.objects.create(
            project=project,
            eap_code="1.1",
            description="Eletroduto",
            unit=unit,
            qty_contracted=Decimal("1"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
            discipline=discipline,
        )

        self.assertEqual(item.discipline, discipline)
        self.assertEqual(str(item.discipline), "ELE - Eletrica")

    def test_budget_item_str_includes_eap_description_and_unit(self):
        client = Client.objects.create(name="Cliente Display")
        project = Project.objects.create(name="Projeto Display", client=client)
        unit = Unit.objects.create(code="un", name="Unidade")
        item = BudgetItem.objects.create(
            project=project,
            eap_code="1.3.2",
            description="Quadro de distribuicao - pavimento tipo",
            unit=unit,
            qty_contracted=Decimal("1"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )

        self.assertEqual(str(item), "1.3.2 — Quadro de distribuicao - pavimento tipo [un]")

    def test_budget_item_save_strips_trailing_manufacturer_hint(self):
        client = Client.objects.create(name="Cliente Save")
        project = Project.objects.create(name="Projeto Save", client=client)
        unit = Unit.objects.create(code="m", name="Metro")

        item = BudgetItem.objects.create(
            project=project,
            eap_code="2.4.1",
            description="Tubo de queda FABRICANTE: TIGRE OU EQUIVALENTE",
            unit=unit,
            qty_contracted=Decimal("1"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("5"),
        )

        self.assertEqual(item.description, "Tubo de queda")


class BudgetItemAdditionalMaterialTests(TestCase):
    def setUp(self):
        self.client_obj = Client.objects.create(name="Cliente Adicional")
        self.project = Project.objects.create(name="Projeto Adicional", client=self.client_obj)
        self.other_project = Project.objects.create(name="Projeto Outro", client=self.client_obj)
        self.unit = Unit.objects.create(code="un", name="Unidade")
        self.parent_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.1",
            description="Caixa octogonal",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("2"),
            pu_labor=Decimal("1"),
        )
        self.same_project_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.2",
            description="Parafuso",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("0"),
        )
        self.other_project_item = BudgetItem.objects.create(
            project=self.other_project,
            eap_code="2.2",
            description="Parafuso outro projeto",
            unit=self.unit,
            qty_contracted=Decimal("10"),
            pu_material=Decimal("1"),
            pu_labor=Decimal("0"),
        )

    def test_blocks_parent_item_equal_to_additional_item(self):
        relation = BudgetItemAdditionalMaterial(
            parent_item=self.parent_item,
            additional_item=self.parent_item,
            quantity_per_unit=Decimal("2.0000"),
        )

        with self.assertRaises(ValidationError):
            relation.full_clean()

    def test_allows_additional_material_from_same_project(self):
        relation = BudgetItemAdditionalMaterial.objects.create(
            parent_item=self.parent_item,
            additional_item=self.same_project_item,
            quantity_per_unit=Decimal("2.0000"),
        )

        self.assertEqual(relation.additional_item, self.same_project_item)

    def test_blocks_additional_material_from_different_project(self):
        relation = BudgetItemAdditionalMaterial(
            parent_item=self.parent_item,
            additional_item=self.other_project_item,
            quantity_per_unit=Decimal("2.0000"),
        )

        with self.assertRaises(ValidationError):
            relation.full_clean()

    def test_additional_material_form_queryset_is_limited_to_parent_project(self):
        form = BudgetItemAdditionalMaterialForm(parent_item=self.parent_item)

        self.assertIn(self.same_project_item, form.fields["additional_item"].queryset)
        self.assertNotIn(self.parent_item, form.fields["additional_item"].queryset)
        self.assertNotIn(self.other_project_item, form.fields["additional_item"].queryset)

    def test_additional_material_inline_empty_form_keeps_project_limited_queryset(self):
        formset_class = inlineformset_factory(
            BudgetItem,
            BudgetItemAdditionalMaterial,
            fk_name="parent_item",
            form=BudgetItemAdditionalMaterialForm,
            formset=BudgetItemAdditionalMaterialInlineFormSet,
            fields=("additional_item", "quantity_per_unit", "note", "is_active"),
            extra=1,
        )
        formset = formset_class(instance=self.parent_item)

        queryset = formset.empty_form.fields["additional_item"].queryset
        self.assertIn(self.same_project_item, queryset)
        self.assertNotIn(self.parent_item, queryset)
        self.assertNotIn(self.other_project_item, queryset)

    def test_additional_material_form_excludes_supply_items_and_blocks_supply_parent(self):
        discipline = Discipline.objects.create(name="Hidraulica", code="HID")
        supply_item = BudgetItem.objects.create(
            project=self.project,
            eap_code="2.3",
            description="Cola PVC",
            unit=self.unit,
            qty_contracted=Decimal("5"),
            pu_material=Decimal("10"),
            pu_labor=Decimal("0"),
            discipline=discipline,
            is_supply=True,
        )

        form_for_regular = BudgetItemAdditionalMaterialForm(parent_item=self.parent_item)
        self.assertIn(self.same_project_item, form_for_regular.fields["additional_item"].queryset)
        self.assertNotIn(supply_item, form_for_regular.fields["additional_item"].queryset)

        form_for_supply = BudgetItemAdditionalMaterialForm(parent_item=supply_item)
        self.assertEqual(form_for_supply.fields["additional_item"].queryset.count(), 0)

    def test_database_check_constraints_block_self_reference_and_non_positive_qty(self):
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BudgetItemAdditionalMaterial.objects.bulk_create(
                    [
                        BudgetItemAdditionalMaterial(
                            parent_item=self.parent_item,
                            additional_item=self.parent_item,
                            quantity_per_unit=Decimal("1.0000"),
                        )
                    ]
                )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                BudgetItemAdditionalMaterial.objects.bulk_create(
                    [
                        BudgetItemAdditionalMaterial(
                            parent_item=self.parent_item,
                            additional_item=self.same_project_item,
                            quantity_per_unit=Decimal("0.0000"),
                        )
                    ]
                )
