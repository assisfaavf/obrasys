from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from billing.models import (
    MeasurementLine,
    MeasurementLineHistory,
    MeasurementLineKind,
    MeasurementPeriod,
    WorkflowStatus,
)
from billing.services.rdo_import import (
    build_rdo_import_preview,
    import_rdo_materials_to_measurement,
    make_rdo_group_key,
)
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation, ProjectMembership
from core.rbac import ROLE_ENGINEER, ROLE_FINANCE, ROLE_WAREHOUSE, seed_rbac_groups
from rdo.models import DailyWorkLog, DailyWorkMaterialEntry
from stock.models import (
    Material,
    MaterialEapReference,
    MeasurementStockPosting,
    ProjectStockSettings,
    StockBalance,
    StockLocation,
    StockLocationType,
    StockMovement,
    StockMovementType,
)
from stock.services import register_stock_movement

User = get_user_model()


class RdoToMeasurementImportTests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        self.admin = User.objects.create_superuser(
            username="rdo_admin",
            email="rdo_admin@example.com",
            password="secret",
        )
        self.client_obj = Client.objects.create(name="Construtora Alpha", document="12345678000199")
        self.project = Project.objects.create(
            client=self.client_obj,
            name="Residencial Teste RDO",
        )
        self.other_project = Project.objects.create(
            client=self.client_obj,
            name="Outra Obra",
        )
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.unit_un = Unit.objects.create(code="un", name="Unidade")
        self.discipline = Discipline.objects.create(name="Eletrica")

        self.loc_a = ProjectLocation.objects.create(
            project=self.project,
            code="TORRE-A",
            name="Torre A",
            order_index=1,
        )
        self.loc_b = ProjectLocation.objects.create(
            project=self.project,
            code="TORRE-B",
            name="Torre B",
            order_index=2,
        )
        self.item_cable = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.01",
            description="Cabo flexivel 2,5mm",
            unit=self.unit_m,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("4.5000"),
            pu_labor=Decimal("2.0000"),
        )
        self.item_outlet = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.02",
            description="Tomada 10A",
            unit=self.unit_un,
            qty_contracted=Decimal("20.000"),
            pu_material=Decimal("15.0000"),
            pu_labor=Decimal("10.0000"),
        )
        self.item_supply = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="02.01",
            description="Fita isolante (insumo)",
            unit=self.unit_un,
            qty_contracted=Decimal("50.000"),
            pu_material=Decimal("8.0000"),
            pu_labor=Decimal("0.0000"),
            is_supply=True,
        )
        self.item_inactive = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.99",
            description="Item desativado",
            unit=self.unit_un,
            qty_contracted=Decimal("10.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
            is_active=False,
        )

        self.period = MeasurementPeriod.objects.create(
            project=self.project,
            number=1,
            ref_month=date(2026, 4, 1),
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )

        self.rdo_day1 = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 4, 5),
            responsible_name="Eng. Maria",
            created_by=self.admin,
        )
        self.rdo_day2 = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 4, 12),
            responsible_name="Eng. Maria",
            created_by=self.admin,
        )
        self.rdo_outside = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 5, 2),
            responsible_name="Eng. Maria",
            created_by=self.admin,
        )

        self.entry_cable_1 = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day1,
            item=self.item_cable,
            location=self.loc_a,
            quantity=Decimal("25.500"),
            notes="Pavimento 1",
        )
        self.entry_cable_2 = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day2,
            item=self.item_cable,
            location=self.loc_a,
            quantity=Decimal("14.500"),
            notes="Pavimento 2",
        )
        self.entry_outlet = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day2,
            item=self.item_outlet,
            location=self.loc_b,
            quantity=Decimal("10.000"),
        )
        self.entry_free_text = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day1,
            item=None,
            description_snapshot="Prego 18x27 avulso",
            unit_snapshot="kg",
            location=self.loc_a,
            quantity=Decimal("2.000"),
        )
        self.entry_inactive = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day2,
            item=self.item_inactive,
            location=self.loc_a,
            quantity=Decimal("1.000"),
        )
        self.entry_outside = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_outside,
            item=self.item_cable,
            location=self.loc_a,
            quantity=Decimal("5.000"),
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

    def test_preview_groups_entries_and_flags_invalid(self):
        preview = build_rdo_import_preview(
            self.period,
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertEqual(preview["total_entries_in_range"], 5)
        self.assertEqual(preview["eligible_entries_count"], 3)
        self.assertEqual(preview["eligible_groups_count"], 2)
        self.assertEqual(preview["invalid_entries_count"], 2)
        self.assertEqual(preview["already_imported_count"], 0)

        groups_by_key = {group["group_key"]: group for group in preview["groups"]}
        cable_key = make_rdo_group_key(self.item_cable.pk, self.loc_a.pk)
        outlet_key = make_rdo_group_key(self.item_outlet.pk, self.loc_b.pk)

        self.assertIn(cable_key, groups_by_key)
        self.assertEqual(groups_by_key[cable_key]["total_qty"], Decimal("40.000"))
        self.assertEqual(groups_by_key[cable_key]["entry_count"], 2)
        self.assertFalse(groups_by_key[cable_key]["requires_excess_justification"])

        self.assertIn(outlet_key, groups_by_key)
        self.assertEqual(groups_by_key[outlet_key]["total_qty"], Decimal("10.000"))
        self.assertEqual(groups_by_key[outlet_key]["entry_count"], 1)

        invalid_ids = {row["entry"].pk for row in preview["invalid_entries"]}
        self.assertEqual(invalid_ids, {self.entry_free_text.pk, self.entry_inactive.pk})

    def test_end_to_end_view_import_merges_and_prevents_duplicates(self):
        self.client.force_login(self.admin)
        url = reverse("billing:measurement_rdo_import", args=[self.period.pk])

        # GET preview
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "Cabo flexivel 2,5mm")
        self.assertContains(resp, "Prego 18x27 avulso")
        self.assertContains(resp, "Sem item do orçamento (EAP) vinculado no RDO.")

        # POST import both eligible groups
        cable_key = make_rdo_group_key(self.item_cable.pk, self.loc_a.pk)
        outlet_key = make_rdo_group_key(self.item_outlet.pk, self.loc_b.pk)
        post_data = {
            "start_date": "2026-04-01",
            "end_date": "2026-04-30",
            "selected_groups": [cable_key, outlet_key],
            f"group_entries_{cable_key}": f"{self.entry_cable_1.pk},{self.entry_cable_2.pk}",
            f"group_entries_{outlet_key}": str(self.entry_outlet.pk),
            "application_reference": "Quinzena 1",
            "note": "Conferido em campo",
        }
        post_resp = self.client.post(url, data=post_data)
        self.assertRedirects(post_resp, reverse("billing:measurement_detail", args=[self.period.pk]))

        # Verify merged cable line + histories with traceability
        cable_line = MeasurementLine.objects.get(
            period=self.period,
            item=self.item_cable,
            location=self.loc_a,
        )
        self.assertEqual(cable_line.qty_period, Decimal("40.000"))
        self.assertEqual(cable_line.excess_qty, Decimal("0.000"))

        histories = list(cable_line.histories.order_by("application_date", "id"))
        self.assertEqual(len(histories), 2)
        self.assertEqual(histories[0].source_rdo_entry_id, self.entry_cable_1.pk)
        self.assertEqual(histories[0].application_date, date(2026, 4, 5))
        self.assertEqual(histories[0].quantity_added, Decimal("25.500"))
        self.assertEqual(histories[0].application_reference, "Quinzena 1")
        self.assertEqual(histories[1].source_rdo_entry_id, self.entry_cable_2.pk)
        self.assertEqual(histories[1].application_date, date(2026, 4, 12))
        self.assertEqual(histories[1].quantity_added, Decimal("14.500"))

        # Verify line edit page renders RDO origin link
        line_edit_resp = self.client.get(reverse("billing:line_edit", args=[cable_line.pk]))
        self.assertEqual(line_edit_resp.status_code, 200)
        self.assertContains(line_edit_resp, reverse("rdo:daily_log_detail", args=[self.rdo_day1.pk]))

        # Re-submitting exact same entries must be idempotent (zero duplication)
        second_result = import_rdo_materials_to_measurement(
            period=self.period,
            entry_ids=[self.entry_cable_1.pk, self.entry_cable_2.pk, self.entry_outlet.pk],
            user=self.admin,
        )
        self.assertEqual(second_result["imported_entries"], 0)
        self.assertEqual(second_result["skipped_entries"], 3)
        cable_line.refresh_from_db()
        self.assertEqual(cable_line.qty_period, Decimal("40.000"))

        # Also blocked in a second DRAFT period while period 1 is active
        period_2 = MeasurementPeriod.objects.create(
            project=self.project,
            number=2,
            ref_month=date(2026, 5, 1),
            start_date=date(2026, 5, 1),
            end_date=date(2026, 5, 31),
        )
        p2_preview = build_rdo_import_preview(
            period_2,
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        self.assertEqual(p2_preview["eligible_entries_count"], 0)
        self.assertEqual(p2_preview["already_imported_count"], 3)

        p2_result = import_rdo_materials_to_measurement(
            period=period_2,
            entry_ids=[self.entry_cable_1.pk],
            user=self.admin,
        )
        self.assertEqual(p2_result["imported_entries"], 0)
        self.assertEqual(p2_result["skipped_entries"], 1)

        # If period 1 is CANCELLED, entries become eligible again in period 2
        transition_measurement_status(
            self.period,
            WorkflowStatus.CANCELLED,
            user=self.admin,
            note="Cancelada para reemissao",
        )
        p2_after_cancel = import_rdo_materials_to_measurement(
            period=period_2,
            entry_ids=[self.entry_cable_1.pk],
            user=self.admin,
        )
        self.assertEqual(p2_after_cancel["imported_entries"], 1)
        self.assertEqual(
            MeasurementLine.objects.get(period=period_2, item=self.item_cable).qty_period,
            Decimal("25.500"),
        )

    def test_deleting_draft_line_releases_rdo_entries_for_reimport(self):
        result = import_rdo_materials_to_measurement(
            period=self.period,
            entry_ids=[self.entry_outlet.pk],
            user=self.admin,
        )
        self.assertEqual(result["imported_entries"], 1)
        line = MeasurementLine.objects.get(period=self.period, item=self.item_outlet)
        line.delete()

        reimport = import_rdo_materials_to_measurement(
            period=self.period,
            entry_ids=[self.entry_outlet.pk],
            user=self.admin,
        )
        self.assertEqual(reimport["imported_entries"], 1)
        self.assertEqual(reimport["skipped_entries"], 0)

    def test_excess_requires_justification_and_accepts_group_or_shared(self):
        extra_entry = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day1,
            item=self.item_outlet,
            location=self.loc_b,
            quantity=Decimal("15.000"),
        )
        # Total outlet = 10 + 15 = 25 > contracted 20 (excess = 5)
        preview = build_rdo_import_preview(
            self.period,
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        outlet_key = make_rdo_group_key(self.item_outlet.pk, self.loc_b.pk)
        outlet_group = next(g for g in preview["groups"] if g["group_key"] == outlet_key)
        self.assertTrue(outlet_group["requires_excess_justification"])
        self.assertEqual(outlet_group["projected_excess_qty"], Decimal("5.000"))

        with self.assertRaises(ValidationError) as ctx:
            import_rdo_materials_to_measurement(
                period=self.period,
                entry_ids=[self.entry_outlet.pk, extra_entry.pk],
                user=self.admin,
            )
        self.assertIn("Tomada 10A", " ".join(ctx.exception.messages))

        result = import_rdo_materials_to_measurement(
            period=self.period,
            entry_ids=[self.entry_outlet.pk, extra_entry.pk],
            user=self.admin,
            group_excess_justifications={outlet_key: "Pontos adicionais solicitados pelo cliente"},
        )
        self.assertEqual(result["imported_entries"], 2)
        line = MeasurementLine.objects.get(period=self.period, item=self.item_outlet)
        self.assertEqual(line.qty_period, Decimal("25.000"))
        self.assertEqual(line.excess_qty, Decimal("5.000"))
        self.assertEqual(line.excess_justification, "Pontos adicionais solicitados pelo cliente")

    def test_stock_integration_and_supply_import_compatibility(self):
        supply_entry = DailyWorkMaterialEntry.objects.create(
            daily_log=self.rdo_day1,
            item=self.item_supply,
            location=self.loc_a,
            quantity=Decimal("6.000"),
        )
        # Before stock integration is enabled, supply entry is flagged invalid
        preview_without_stock = build_rdo_import_preview(
            self.period,
            start_date=date(2026, 4, 1),
            end_date=date(2026, 4, 30),
        )
        invalid_map = {row["entry"].pk: row["reasons"] for row in preview_without_stock["invalid_entries"]}
        self.assertIn(supply_entry.pk, invalid_map)

        # Enable project stock integration + warehouse + material balances
        warehouse = StockLocation.objects.create(
            project=self.project,
            code="ALM-RDO",
            name="Almoxarifado Obra RDO",
            location_type=StockLocationType.PROJECT,
            is_active=True,
        )
        ProjectStockSettings.objects.create(project=self.project, warehouse=warehouse)

        mat_cable = Material.objects.create(
            project=self.project,
            code="MAT-CABO",
            name="Cabo flexivel 2,5mm",
            unit=self.unit_m,
            is_supply=False,
        )
        MaterialEapReference.objects.create(material=mat_cable, eap_code="01.01")
        register_stock_movement(
            material=mat_cable,
            location=warehouse,
            movement_type=StockMovementType.IN,
            quantity=Decimal("100.000"),
            created_by=self.admin,
        )

        mat_supply = Material.objects.create(
            project=self.project,
            code="MAT-FITA",
            name="Fita isolante (insumo)",
            unit=self.unit_un,
            is_supply=True,
        )
        MaterialEapReference.objects.create(material=mat_supply, eap_code="02.01")
        register_stock_movement(
            material=mat_supply,
            location=warehouse,
            movement_type=StockMovementType.IN,
            quantity=Decimal("20.000"),
            created_by=self.admin,
        )

        # Import both regular material (2 entries merged) and supply entry
        result = import_rdo_materials_to_measurement(
            period=self.period,
            entry_ids=[self.entry_cable_1.pk, self.entry_cable_2.pk, supply_entry.pk],
            user=self.admin,
            application_reference="Ref ignorada em insumo",
        )
        self.assertEqual(result["imported_entries"], 3)
        self.assertEqual(result["lines_affected"], 2)

        cable_line = MeasurementLine.objects.get(period=self.period, item=self.item_cable)
        supply_line = MeasurementLine.objects.get(period=self.period, item=self.item_supply)

        cable_posting = MeasurementStockPosting.objects.get(line=cable_line)
        supply_posting = MeasurementStockPosting.objects.get(line=supply_line)
        self.assertEqual(cable_posting.pending_reason, "")
        self.assertEqual(cable_posting.quantity, Decimal("40.000"))
        self.assertEqual(supply_posting.pending_reason, "")
        self.assertEqual(supply_posting.quantity, Decimal("6.000"))

        self.assertEqual(
            StockBalance.objects.get(material=mat_cable, location=warehouse).quantity,
            Decimal("60.000"),
        )
        self.assertEqual(
            StockBalance.objects.get(material=mat_supply, location=warehouse).quantity,
            Decimal("14.000"),
        )
        self.assertTrue(
            StockMovement.objects.filter(
                material=mat_supply,
                location=warehouse,
                movement_type=StockMovementType.MEASUREMENT_OUT,
                measurement=self.period,
                quantity=Decimal("6.000"),
            ).exists()
        )

    def test_rbac_project_isolation_and_non_draft_blocking(self):
        engineer_allowed = self._create_role_user("eng_rdo_ok", ROLE_ENGINEER, projects=[self.project])
        engineer_other = self._create_role_user("eng_rdo_other", ROLE_ENGINEER, projects=[self.other_project])
        finance_user = self._create_role_user("fin_rdo", ROLE_FINANCE, projects=[self.project])
        warehouse_user = self._create_role_user("alm_rdo", ROLE_WAREHOUSE, projects=[self.project])

        import_url = reverse("billing:measurement_rdo_import", args=[self.period.pk])
        detail_url = reverse("billing:measurement_detail", args=[self.period.pk])

        # Engineer with project access can see link and open import screen
        self.client.force_login(engineer_allowed)
        self.assertContains(self.client.get(detail_url), import_url)
        self.assertEqual(self.client.get(import_url).status_code, 200)

        # Engineer from another project -> 403
        self.client.force_login(engineer_other)
        self.assertEqual(self.client.get(import_url).status_code, 403)

        # Financeiro -> cannot see link and gets 403
        self.client.force_login(finance_user)
        self.assertNotContains(self.client.get(detail_url), import_url)
        self.assertEqual(self.client.get(import_url).status_code, 403)

        # Almoxarife -> 403
        self.client.force_login(warehouse_user)
        self.assertEqual(self.client.get(import_url).status_code, 403)

        # Cross-project RDO entry rejected by service
        other_rdo = DailyWorkLog.objects.create(
            project=self.other_project,
            log_date=date(2026, 4, 10),
            responsible_name="Eng. Outro",
        )
        other_entry = DailyWorkMaterialEntry.objects.create(
            daily_log=other_rdo,
            description_snapshot="Material outra obra",
            quantity=Decimal("1.000"),
        )
        with self.assertRaises(ValidationError):
            import_rdo_materials_to_measurement(
                period=self.period,
                entry_ids=[other_entry.pk],
                user=self.admin,
            )

        # Non-DRAFT period blocked in service and redirected in view
        MeasurementPeriod.objects.filter(pk=self.period.pk).update(workflow_status=WorkflowStatus.FINALIZED)
        self.period.refresh_from_db()
        with self.assertRaises(ValidationError):
            import_rdo_materials_to_measurement(
                period=self.period,
                entry_ids=[self.entry_cable_1.pk],
                user=self.admin,
            )
        self.client.force_login(engineer_allowed)
        resp = self.client.get(import_url)
        self.assertRedirects(resp, detail_url)
