from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from billing.models import MeasurementLine, MeasurementLineKind, MeasurementPeriod, WorkflowStatus
from billing.services.measurement_lines import add_or_merge_contracted_line, update_history_entry
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, BudgetItemAdditionalMaterial, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from stock.issues import allocate_issue_item, confirm_issue, create_issue, measure_withdrawal_item
from stock.material_matching import description_key
from stock.models import (
    Material, MaterialEapReference, MeasurementStockAction, MeasurementStockPosting, MeasurementStockRule,
    ProjectStockSettings, StockBalance, StockLocation, StockMovement, StockMovementType,
)
from stock.services import register_stock_movement


class ProjectInventoryTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(username="estoque")
        client = Client.objects.create(name="Cliente")
        cls.project = Project.objects.create(name="Palatium", client=client)
        cls.other_project = Project.objects.create(name="Outra obra", client=client)
        cls.date = date(2026, 12, 17)
        cls.site = ProjectLocation.objects.create(project=cls.project, code="201", name="Apartamento")
        cls.warehouse = StockLocation.objects.create(
            project=cls.project, location_type="PROJECT", code="PAL", name="Palatium", application_issues_enabled=True,
        )
        cls.other_warehouse = StockLocation.objects.create(
            project=cls.other_project, location_type="PROJECT", code="OUT", name="Outra obra",
        )
        cls.unit = Unit.objects.create(code="UN", name="Unidade")
        cls.discipline = Discipline.objects.create(name="Hidráulica")
        cls.material = Material.objects.create(code="PAL-1", name="Joelho PVC 25 mm", project=cls.project, unit=cls.unit)
        cls.other_material = Material.objects.create(
            code="OUT-1", name="Joelho da outra obra", project=cls.other_project, unit=cls.unit,
        )
        cls.item = BudgetItem.objects.create(
            project=cls.project, description=cls.material.name, eap_code="3.1", unit=cls.unit,
            qty_contracted=100, discipline=cls.discipline,
        )
        cls.period = MeasurementPeriod.objects.create(
            project=cls.project, number=1, ref_month=cls.date.replace(day=1), start_date=cls.date.replace(day=1),
            end_date=cls.date,
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("stock:project_stock", args=[self.project.pk])

    def enable(self):
        return ProjectStockSettings.objects.create(project=self.project, warehouse=self.warehouse)

    def add(self, quantity, *, item=None, additional=False):
        line, _ = add_or_merge_contracted_line(
            period=self.period, item=item or self.item, location=self.site, qty_period=Decimal(quantity),
            application_date=self.date, created_by=self.user, use_additional_materials=additional,
        )
        return line

    def seed(self, quantity, *, material=None, warehouse=None):
        return register_stock_movement(
            material=material or self.material, location=warehouse or self.warehouse,
            movement_type=StockMovementType.IN, quantity=Decimal(quantity), created_by=self.user,
        )

    def balance(self, *, material=None, warehouse=None):
        return StockBalance.objects.get(material=material or self.material, location=warehouse or self.warehouse).quantity

    def test_normal_measurement_consumes_only_the_delta_and_reverses_on_delete(self):
        self.enable()
        self.seed("20")
        line = self.add("6")
        self.assertEqual(self.balance(), 14)
        history = line.histories.get()
        update_history_entry(history=history, quantity_added=Decimal("8"), application_date=self.date, created_by=self.user)
        update_history_entry(history=history, quantity_added=Decimal("5"), application_date=self.date, created_by=self.user)
        line.refresh_from_db()
        line.save()
        self.assertEqual(self.balance(), 15)
        self.assertEqual(list(StockMovement.objects.filter(measurement=self.period).order_by("pk").values_list(
            "movement_type", "quantity",
        )), [("MEASUREMENT_OUT", 6), ("MEASUREMENT_OUT", 2), ("MEASUREMENT_OUT_REVERSAL", 3)])
        line.delete()
        self.assertEqual(self.balance(), 20)
        self.assertFalse(MeasurementStockPosting.objects.exists())

    def test_measured_supply_uses_discipline_and_location_and_debits_only_supply_stock(self):
        self.enable()
        office = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="ESC", name="Escritório")
        area = ProjectLocation.objects.create(project=self.project, code="PR-A", name="Prumada A")
        supply = Material.objects.create(
            code="PAL-INS", name=self.material.name, project=self.project, unit=self.unit, is_supply=True,
        )
        eap = BudgetItem.objects.create(
            project=self.project, eap_code="INS.1", description=supply.name, discipline=self.discipline,
            unit=self.unit, qty_contracted=20, pu_material=Decimal("5"), is_supply=True,
        )
        self.seed("20")
        self.seed("10", material=supply, warehouse=office)
        url = reverse("billing:measurement_detail", args=[self.period.pk])
        data = {
            "action": "add_supply", "supply-item": eap.pk, "supply-qty_period": "4",
            "supply-application_date": self.date.isoformat(),
        }
        invalid = self.client.post(url, data)
        self.assertIn("location", invalid.context["supply_form"].errors)
        self.assertFalse(self.period.lines.exists())
        self.assertEqual(self.balance(material=supply, warehouse=office), 10)
        data["supply-location"] = area.pk
        self.assertRedirects(self.client.post(url, data), url)
        line = self.period.lines.get()
        self.assertEqual((line.item.discipline, line.location, line.qty_period), (self.discipline, area, 4))
        self.assertEqual(line.histories.get().application_reference, "")
        self.assertEqual(self.balance(material=supply, warehouse=office), 6)
        self.assertEqual(self.balance(), 20)
        self.assertEqual(StockMovement.objects.get(measurement=self.period).location, office)
        page = self.client.get(url)
        self.assertContains(page, "Insumos medidos")
        self.assertContains(page, "Prumada A")
        self.assertNotIn(eap, page.context["contracted_form"].fields["item"].queryset)
        self.assertIn(eap, page.context["supply_form"].fields["item"].queryset)
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])
        filtered = self.client.get(balances_url, {"stock_location": office.pk, "stock_kind": "supply"})
        self.assertEqual([(row["material"], row["quantity"]) for row in filtered.context["balances"]], [(supply, 6)])
        update_history_entry(
            history=line.histories.get(), quantity_added=Decimal("5"), application_date=self.date, created_by=self.user,
        )
        self.assertEqual(self.balance(material=supply, warehouse=office), 5)
        line.delete()
        self.assertEqual(self.balance(material=supply, warehouse=office), 10)
        self.assertEqual(self.balance(), 20)

    def test_same_measurement_uses_each_material_warehouse_and_preserves_the_withdrawal(self):
        self.enable()
        office = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="ESC", name="Escritório")
        ground = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="TER", name="Térreo")
        pipe = Material.objects.create(code="PAL-TUBO", name="Tubo PVC", project=self.project, unit=self.unit)
        pipe_item = BudgetItem.objects.create(
            project=self.project, eap_code="3.2", description=pipe.name, unit=self.unit, qty_contracted=100,
        )
        self.seed("25")
        self.seed("20", warehouse=office)
        self.seed("25", material=pipe, warehouse=ground)
        for material, warehouse in ((self.material, office), (pipe, ground)):
            self.assertRedirects(self.client.post(self.url, {
                "action": "material_warehouse", "material_warehouse-material": material.pk,
                "material_warehouse-warehouse": warehouse.pk,
            }), self.url)
        issue = create_issue(
            request_id=uuid4(), location=office, user=self.user, withdrawal=True,
            header=dict(application_date=self.date, responsible="Equipe"),
            lines=[(self.material, Decimal("10"))],
        )
        item = issue.items.get()
        confirm_issue(issue.pk, {item.pk: Decimal("10")}, self.user)
        measure_withdrawal_item(
            item.pk, request_id=uuid4(), period=self.period, budget_item=self.item, project_location=self.site,
            application_date=self.date, quantity=Decimal("6"), measured_quantity=None, reason="",
            excess_justification="", user=self.user,
        )
        self.assertEqual(self.balance(warehouse=office), 10)
        self.assertFalse(StockMovement.objects.filter(measurement=self.period).exists())
        self.add("2")
        self.add("4", item=pipe_item)
        self.assertEqual(self.balance(warehouse=office), 8)
        self.assertEqual(self.balance(material=pipe, warehouse=ground), 21)
        self.assertEqual(self.balance(), 25)
        self.assertEqual(set(StockMovement.objects.filter(measurement=self.period).values_list("location_id", "quantity")),
                         {(office.pk, Decimal("2")), (ground.pk, Decimal("4"))})
        measurement_stock = self.client.get(reverse("stock:project_measurement_issues", args=[self.project.pk, self.period.pk]))
        self.assertContains(measurement_stock, "Movimentações automáticas")
        self.assertContains(measurement_stock, "Escritório")
        self.assertContains(measurement_stock, "Térreo")
        transition_measurement_status(self.period, WorkflowStatus.CANCELLED, self.user, "Cancelada para teste")
        self.assertEqual(self.balance(warehouse=office), 10)
        self.assertEqual(self.balance(material=pipe, warehouse=ground), 25)

    def test_material_stored_in_only_one_warehouse_is_identified_without_configuration(self):
        self.enable()
        office = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="ESC", name="Escritório")
        self.seed("6", warehouse=office)
        self.seed("10", warehouse=self.other_warehouse)
        line = self.add("4")
        posting = MeasurementStockPosting.objects.get(line=line)
        self.assertEqual(posting.pending_reason, "")
        self.assertEqual(posting.warehouse, office)
        self.assertEqual(self.balance(warehouse=office), 2)
        self.assertEqual(self.balance(warehouse=self.other_warehouse), 10)
        self.assertFalse(StockBalance.objects.filter(location=self.warehouse).exists())
        self.assertEqual(StockMovement.objects.get(measurement=self.period).location, office)

    def test_multiple_warehouses_with_stock_wait_for_preferred_origin(self):
        self.enable()
        self.seed("20")
        office = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="ESC", name="Escritório")
        self.seed("1", warehouse=office)
        line = self.add("3")
        posting = MeasurementStockPosting.objects.get(line=line)
        self.assertIn("saldo em mais de um almoxarifado", posting.pending_reason)
        self.assertEqual(self.balance(), 20)
        invalid = self.client.post(self.url, {
            "action": "material_warehouse", "material_warehouse-material": self.material.pk,
            "material_warehouse-warehouse": self.other_warehouse.pk,
        })
        self.assertEqual(invalid.context["material_warehouse_form"].errors.as_data()["warehouse"][0].code, "invalid_choice")
        self.assertRedirects(self.client.post(self.url, {
            "action": "material_warehouse", "material_warehouse-material": self.material.pk,
            "material_warehouse-warehouse": office.pk,
        }), self.url)
        self.client.post(self.url, {"action": "retry", "posting": posting.pk})
        posting.refresh_from_db()
        self.assertIn("Escritório", posting.pending_reason)
        self.assertEqual(self.balance(), 20)
        self.seed("7", warehouse=office)
        self.client.post(self.url, {"action": "retry", "posting": posting.pk})
        posting.refresh_from_db()
        self.assertEqual(posting.pending_reason, "")
        self.assertEqual(posting.warehouse, office)
        self.assertEqual(self.balance(warehouse=office), 5)

    def test_material_without_stock_waits_and_uses_new_warehouse_balance_on_retry(self):
        self.enable()
        office = StockLocation.objects.create(project=self.project, location_type="PROJECT", code="ESC", name="Escritório")
        line = self.add("3")
        posting = MeasurementStockPosting.objects.get(line=line)
        self.assertIn("sem saldo nos almoxarifados ativos", posting.pending_reason)
        self.assertFalse(StockMovement.objects.filter(measurement=self.period).exists())
        self.seed("4", warehouse=office)
        self.client.post(self.url, {"action": "retry", "posting": posting.pk})
        posting.refresh_from_db()
        self.assertEqual(posting.pending_reason, "")
        self.assertEqual(posting.warehouse, office)
        self.assertEqual(self.balance(warehouse=office), 1)

    def test_activation_keeps_existing_amounts_and_posts_new_contributions(self):
        self.seed("20")
        old = self.add("5")
        self.enable()
        line = self.add("2")
        self.assertEqual(old.pk, line.pk)
        self.assertEqual(self.balance(), 18)
        self.assertEqual(MeasurementStockPosting.objects.get().baseline_quantity, 5)

    def test_stock_shortage_stays_visible_and_retry_after_receipt_is_idempotent(self):
        self.enable()
        line = self.add("6")
        posting = MeasurementStockPosting.objects.get(line=line)
        self.assertIn("negativo", posting.pending_reason)
        self.assertContains(self.client.get(self.url), "Pendências das medições")
        self.seed("10")
        retry = {"action": "retry", "posting": posting.pk}
        self.assertRedirects(self.client.post(self.url, retry), self.url)
        line.refresh_from_db()
        line.save()
        posting.refresh_from_db()
        self.assertEqual(posting.pending_reason, "")
        self.assertEqual(self.balance(), 4)
        self.assertEqual(StockMovement.objects.filter(measurement=self.period).count(), 1)

    def test_configured_entry_uses_its_factor_and_cancel_only_reverses_the_measured_entry(self):
        self.enable()
        other_unit = Unit.objects.create(code="EMB", name="Embalagem")
        self.item.unit = other_unit
        self.item.save()
        MeasurementStockRule.objects.create(
            item=self.item, material=self.material, action=MeasurementStockAction.RECEIVE, factor=Decimal("2"),
        )
        line = self.add("3")
        self.assertEqual(self.balance(), 6)
        self.seed("4")
        transition_measurement_status(self.period, WorkflowStatus.CANCELLED, self.user, "Cancelada")
        self.assertEqual(self.balance(), 4)
        self.assertEqual(MeasurementStockPosting.objects.get(line=line).quantity, 0)

    def test_linking_a_confirmed_physical_issue_reconciles_the_automatic_debit(self):
        self.enable()
        self.seed("20")
        line = self.add("6")
        history = line.histories.get()
        issue = create_issue(
            request_id=uuid4(), location=self.warehouse, user=self.user,
            header=dict(project_location=self.site, discipline=self.discipline, application_date=self.date, responsible="Estoque"),
            lines=[(self.material, Decimal("10"))],
        )
        item = issue.items.get()
        confirm_issue(issue.pk, {item.pk: Decimal("10")}, self.user)
        self.assertEqual(self.balance(), 4)
        allocate_issue_item(item.pk, history.pk, Decimal("6"), None, "", self.user)
        self.assertEqual(self.balance(), 10)
        transition_measurement_status(self.period, WorkflowStatus.FINALIZED, self.user)
        transition_measurement_status(self.period, WorkflowStatus.DRAFT, self.user)
        transition_measurement_status(self.period, WorkflowStatus.CANCELLED, self.user, "Cancelada")
        self.assertEqual(self.balance(), 10)

    def test_eap_is_resolved_without_matching_the_exact_name(self):
        self.enable()
        self.seed("20")
        self.item.description = "Joelho da medição"
        self.item.save()
        MaterialEapReference.objects.create(
            material=self.material, eap_code=self.item.eap_code, stock_description=self.material.name,
            description_key=description_key(self.material.name), source_unit="UN",
        )
        self.add("3")
        self.assertEqual(self.balance(), 17)

    def test_additional_lines_reconcile_the_aggregate_without_reposting_on_history_rebuild(self):
        self.enable()
        self.seed("20")
        material = Material.objects.create(code="PAL-2", name="Luva", project=self.project, unit=self.unit)
        self.seed("20", material=material)
        extra = BudgetItem.objects.create(project=self.project, eap_code="3.2", description=material.name, unit=self.unit, qty_contracted=100)
        BudgetItemAdditionalMaterial.objects.create(parent_item=self.item, additional_item=extra, quantity_per_unit=Decimal("2"))
        line = self.add("3", additional=True)
        self.assertEqual(self.balance(material=material), 14)
        history = line.histories.get()
        update_history_entry(
            history=history, quantity_added=Decimal("3"), application_date=self.date, uses_additional_materials=True,
        )
        self.assertEqual(self.balance(material=material), 14)
        self.assertEqual(StockMovement.objects.filter(material=material, measurement=self.period).count(), 1)

    def test_cross_project_transfer_is_idempotent_and_does_not_change_measurement(self):
        self.seed("12")
        line = self.add("5")
        data = {
            "action": "movement", "movement-request_id": uuid4(), "movement-movement_type": "TRANSFER",
            "movement-location": self.warehouse.pk, "movement-material": self.material.pk, "movement-quantity": "5",
            "movement-target_location": self.other_warehouse.pk, "movement-target_material": self.other_material.pk,
            "movement-note": "Remessa para obra vizinha",
        }
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, data), self.url)
        self.assertEqual(self.balance(), 7)
        self.assertEqual(self.balance(material=self.other_material, warehouse=self.other_warehouse), 5)
        self.assertEqual(StockMovement.objects.filter(movement_type=StockMovementType.TRANSFER).count(), 1)
        line.refresh_from_db()
        self.assertEqual(line.qty_period, 5)
        self.assertFalse(StockMovement.objects.filter(measurement=self.period).exists())

    def test_standalone_entry_uses_only_the_local_warehouse_with_stale_destination_fields(self):
        url = reverse("stock:project_stock", args=[self.other_project.pk])
        request_id = uuid4()
        data = {
            "action": "movement", "movement-request_id": request_id, "movement-movement_type": "IN",
            "movement-location": self.other_warehouse.pk, "movement-material": self.other_material.pk,
            "movement-quantity": "10", "movement-target_location": self.other_warehouse.pk,
            "movement-target_material": self.other_material.pk, "movement-note": "Entrada avulsa",
        }
        self.assertRedirects(self.client.post(url, data), url)
        self.assertEqual(self.balance(material=self.other_material, warehouse=self.other_warehouse), 10)
        movement = StockMovement.objects.get(project_operation_id=request_id)
        self.assertEqual(movement.movement_type, StockMovementType.IN)
        self.assertIsNone(movement.target_location_id)
        self.assertIsNone(movement.target_material_id)
        self.assertIsNone(movement.measurement_id)

    def test_standalone_transfer_requires_a_destination(self):
        self.seed("10")
        request_id = uuid4()
        response = self.client.post(self.url, {
            "action": "movement", "movement-request_id": request_id, "movement-movement_type": "TRANSFER",
            "movement-location": self.warehouse.pk, "movement-material": self.material.pk,
            "movement-quantity": "5", "movement-note": "Remessa para obra vizinha",
        })
        self.assertContains(response, "Selecione o almoxarifado de destino.")
        self.assertFalse(StockMovement.objects.filter(project_operation_id=request_id).exists())
        self.assertEqual(self.balance(), 10)

    def test_stock_balance_views_render_the_same_balances_for_each_project_warehouse(self):
        second_warehouse = StockLocation.objects.create(
            project=self.project, location_type="PROJECT", code="PAL-2", name="Depósito da torre B",
        )
        self.seed("10")
        self.seed("3.5", warehouse=second_warehouse)
        self.seed("99", material=self.other_material, warehouse=self.other_warehouse)
        report_url = reverse("stock:project_stock_report", args=[self.project.pk])
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])

        for url in (self.url, balances_url, report_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertTemplateUsed(response, "stock/project/_warehouse_balances.html")
                self.assertContains(response, "<td>10</td>", html=True)
                self.assertContains(response, "<td>3,500</td>", html=True)
                self.assertCountEqual(
                    [(row["location_name"], row["material_name"], row["quantity"], row["unit"])
                     for row in response.context["balances"]],
                    [
                        (self.warehouse.name, self.material.name, Decimal("10"), self.unit.code),
                        (second_warehouse.name, self.material.name, Decimal("3.5"), self.unit.code),
                    ],
                )
        self.assertContains(self.client.get(report_url), "Movimentações da obra")

    def test_stock_balance_views_show_an_empty_state_when_only_another_project_has_stock(self):
        self.seed("99", material=self.other_material, warehouse=self.other_warehouse)
        report_url = reverse("stock:project_stock_report", args=[self.project.pk])
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])
        for url in (self.url, balances_url, report_url):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertContains(response, "Nenhum material com saldo.")
                self.assertEqual(response.context["balances"], [])

    def test_stock_menu_opens_a_dedicated_warehouse_balance_page(self):
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])
        self.assertContains(
            self.client.get(self.url), f'<a class="button" href="{balances_url}">Saldo por almoxarifado</a>', html=True,
        )
        response = self.client.get(balances_url)
        self.assertContains(response, '<h1 id="saldo-por-almoxarifado">Saldo por almoxarifado</h1>', html=True)
        self.assertContains(response, f'<a href="{self.url}">Voltar ao estoque da obra</a>', html=True)
        self.assertNotContains(response, "Movimentações da obra")

    def test_dedicated_balances_filter_by_warehouse_and_partial_material_name(self):
        second_warehouse = StockLocation.objects.create(
            project=self.project, location_type="PROJECT", code="PAL-2", name="Depósito da torre B",
        )
        other_item = Material.objects.create(code="PAL-LUVA", name="Luva PVC", project=self.project, unit=self.unit)
        self.seed("10")
        self.seed("3.5", warehouse=second_warehouse)
        self.seed("4", material=other_item, warehouse=second_warehouse)
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])
        first_balance = (self.warehouse.pk, self.material.pk)
        second_balance = (second_warehouse.pk, self.material.pk)
        sleeve_balance = (second_warehouse.pk, other_item.pk)

        for filters, expected in (
            ({"stock_location": second_warehouse.pk}, [second_balance, sleeve_balance]),
            ({"material_name": "cimento"}, []),
            ({"material_name": "  jOeLhO  "}, [first_balance, second_balance]),
            ({"stock_location": second_warehouse.pk, "material_name": "joelho"}, [second_balance]),
            ({}, [first_balance, second_balance, sleeve_balance]),
        ):
            with self.subTest(filters=filters):
                response = self.client.get(balances_url, filters)
                self.assertEqual(response.status_code, 200)
                self.assertCountEqual(
                    [(row["location"].pk, row["material"].pk) for row in response.context["balances"]], expected,
                )
                if not expected:
                    self.assertContains(response, "Nenhum material com saldo para os filtros selecionados.")
                    self.assertContains(response, f'<a href="{balances_url}">Limpar filtros</a>', html=True)

    def test_dedicated_balances_reject_foreign_warehouse_filter(self):
        self.seed("10")
        self.seed("99", material=self.other_material, warehouse=self.other_warehouse)
        balances_url = reverse("stock:project_stock_balances", args=[self.project.pk])
        response = self.client.get(balances_url, {"stock_location": self.other_warehouse.pk})

        self.assertContains(response, "Selecione um almoxarifado desta obra.")
        self.assertNotContains(response, self.other_warehouse.code)
        self.assertEqual(response.context["balances"], [])

    def test_project_routes_keep_warehouses_scoped(self):
        self.assertContains(self.client.get(reverse("billing:project_detail", args=[self.project.pk])), self.url)
        self.assertEqual(self.client.get(reverse("stock:reports_home")).status_code, 200)
        receipt_catalog = reverse("stock:project_receipt_catalog", args=[self.project.pk, self.other_warehouse.pk])
        self.assertEqual(self.client.get(receipt_catalog).status_code, 404)
        issue_create = reverse("stock:project_issue_create", args=[self.other_project.pk, self.warehouse.pk])
        self.assertEqual(self.client.get(issue_create).status_code, 404)
