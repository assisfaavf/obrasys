from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import close_old_connections
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from django.urls import reverse

from billing.models import MeasurementLine, MeasurementLineHistory, MeasurementLineKind, MeasurementPeriod, WorkflowStatus
from billing.services.measurement_lines import update_history_entry
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from stock.issues import allocate_issue_item, confirm_issue, create_issue, issue_item_totals, return_issue_item
from stock.models import Material, MeasurementMaterial, ProjectStockSettings, StockBalance, StockIssue, StockIssueAllocation, StockLocation
from stock.models import StockMovement, StockMovementType
from stock.services import register_stock_movement


class StockIssueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.day = date(2026, 12, 17)
        cls.user = get_user_model().objects.create_superuser(username="almoxarife")
        cls.project = Project.objects.create(name="Palatium teste", client=Client.objects.create(name="Cliente"))
        cls.site = ProjectLocation.objects.create(project=cls.project, code="201", name="Apartamento 201")
        cls.discipline = Discipline.objects.create(name="Hidráulica")
        cls.warehouse = StockLocation.objects.create(
            code="PAL", name="Almoxarifado", project=cls.project, location_type="PROJECT", application_issues_enabled=True,
        )
        cls.unit = Unit.objects.create(code="UN", name="Unidade")
        cls.stock_material = Material.objects.create(code="J25", name="Joelho 25 mm", project=cls.project, unit=cls.unit)
        cls.budget_item = BudgetItem.objects.create(
            project=cls.project, eap_code="1.1", description=cls.stock_material.name, discipline=cls.discipline,
            unit=cls.unit, qty_contracted=40,
        )
        cls.period = MeasurementPeriod.objects.create(
            project=cls.project, number=1, ref_month=date(2026, 12, 1),
            start_date=date(2026, 12, 1), end_date=date(2026, 12, 31),
        )
        line = MeasurementLine.objects.create(
            period=cls.period, line_kind=MeasurementLineKind.CONTRACTED, item=cls.budget_item,
            location=cls.site, qty_period=10,
        )
        cls.first_history = MeasurementLineHistory.objects.create(line=line, quantity_added=6, application_date=cls.day)
        cls.second_history = MeasurementLineHistory.objects.create(line=line, quantity_added=4, application_date=cls.day)
        register_stock_movement(
            material=cls.stock_material, location=cls.warehouse, movement_type=StockMovementType.IN,
            quantity=Decimal("20"), created_by=cls.user,
        )

    def setUp(self):
        self.client.force_login(self.user)

    def balance(self):
        return StockBalance.objects.get(location=self.warehouse, material=self.stock_material).quantity

    def draft(self, *, request_id=None, history=None, lines=None):
        return create_issue(
            request_id=request_id or uuid4(), location=self.warehouse, user=self.user,
            header=dict(project_location=self.site, discipline=self.discipline, application_date=self.day, responsible="Ana"),
            lines=lines or [(self.stock_material, Decimal("10"))], history_id=history.pk if history else None,
        )

    def confirm(self, issue, quantity="10", **kwargs):
        item = issue.items.get()
        confirm_issue(issue.pk, {item.pk: Decimal(quantity)}, self.user, **kwargs)
        item.refresh_from_db()
        return item

    def create_data(self):
        return {
            "request_id": uuid4(), "project_location": self.site.pk, "discipline": self.discipline.pk,
            "application_date": self.day.isoformat(), "responsible": "Ana", "form-TOTAL_FORMS": 1, "form-INITIAL_FORMS": 0,
            "form-0-material": self.stock_material.pk, "form-0-requested_quantity": "10",
        }

    def test_stock_route_confirms_a_partial_issue_and_retries_without_a_second_debit(self):
        data = self.create_data()
        url = reverse("stock:issue_create", args=[self.warehouse.pk])
        response = self.client.post(url, data)
        issue = StockIssue.objects.get()
        expected = reverse("stock:issue_detail", args=[issue.pk])
        self.assertRedirects(response, expected)
        self.assertRedirects(self.client.post(url, data), expected)
        item = issue.items.get()
        self.assertEqual(self.balance(), 20)
        for _ in range(2):
            self.assertRedirects(self.client.post(expected, {"action": "confirm", f"item_{item.pk}": "8"}), expected)
        item.refresh_from_db()
        self.assertEqual(item.pending_quantity, Decimal("2"))
        self.assertEqual(self.balance(), 12)
        self.assertEqual(StockMovement.objects.filter(movement_type=StockMovementType.OUT).count(), 1)
        self.assertContains(self.client.get(expected), "Saída confirmada")

    def test_linking_and_splitting_a_stock_issue_from_measurement_never_posts_again(self):
        item = self.confirm(self.draft())
        url = reverse("stock:measurement_issues", args=[self.period.pk])
        self.assertContains(self.client.get(url), "10 UN livres")
        self.assertRedirects(self.client.post(url, {
            "action": "link", "history": self.first_history.pk, "item": item.pk, "quantity": "6",
        }), url)
        original = allocate_issue_item(item.pk, self.first_history.pk, Decimal("6"), None, "", self.user)
        self.assertEqual(StockIssueAllocation.objects.get(), original)
        allocate_issue_item(item.pk, self.second_history.pk, Decimal("4"), None, "", self.user)
        self.assertEqual(issue_item_totals(item)[2], 0)
        self.assertEqual(self.balance(), 10)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_withdrawal_allows_partial_application_and_return_without_a_second_debit(self):
        self.warehouse.application_issues_enabled = False
        self.warehouse.save(update_fields=["application_issues_enabled"])
        automatic_warehouse = StockLocation.objects.create(
            code="AUTO", name="Almoxarifado das medições", project=self.project, location_type="PROJECT",
        )
        ProjectStockSettings.objects.create(project=self.project, warehouse=automatic_warehouse)
        issues_url = reverse("stock:project_issues", args=[self.project.pk]) + "?retirada=1"
        create_url = reverse("stock:project_issue_create", args=[self.project.pk, self.warehouse.pk]) + "?retirada=1"
        self.assertContains(self.client.get(issues_url), create_url)
        data = self.create_data()
        del data["project_location"], data["discipline"]
        creation = self.client.post(create_url, data)
        issue = StockIssue.objects.get()
        self.assertTrue(issue.is_withdrawal)
        self.assertIsNone(issue.project_location)
        self.assertIsNone(issue.discipline)
        item = issue.items.get()
        detail = reverse("stock:project_issue_detail", args=[self.project.pk, issue.pk])
        self.assertRedirects(creation, detail)
        self.assertEqual(self.balance(), 20)
        for _ in range(2):
            self.assertRedirects(self.client.post(detail, {"action": "confirm", f"item_{item.pk}": "10"}), detail)
        item.refresh_from_db()
        self.assertEqual(self.balance(), 10)
        self.assertFalse(item.allocations.exists())
        pending = self.client.get(issues_url + "&status=pendente")
        self.assertEqual(list(pending.context["issues"]), [issue])

        site = ProjectLocation.objects.create(project=self.project, code="202", name="Apartamento 202")
        fields = {
            "request_id": uuid4(), "period": self.period.pk, "budget_item": self.budget_item.pk,
            "project_location": site.pk, "application_date": self.day.isoformat(), "quantity": "6",
        }
        application = {"action": "measure", "item": item.pk, **{f"apply-{item.pk}-{key}": value for key, value in fields.items()}}
        for _ in range(2):
            self.assertRedirects(self.client.post(detail, application), detail)
        measured = item.allocations.get().history
        self.assertEqual(measured.quantity_added, 6)
        self.assertEqual(measured.line.location, site)
        self.assertEqual(measured.line.qty_period, 6)
        self.assertEqual(list(StockMovement.objects.values_list("movement_type", flat=True)), ["OUT", "IN"])
        self.assertEqual(self.balance(), 10)

        return_data = {"action": "return", "item": item.pk, f"return-{item.pk}-request_id": uuid4(),
                       f"return-{item.pk}-quantity": "2", f"return-{item.pk}-reason": "Sobra"}
        self.assertRedirects(self.client.post(detail, return_data), detail)
        self.assertEqual(issue_item_totals(item), (2, 6, 2))
        self.assertEqual(self.balance(), 12)
        self.assertFalse(StockBalance.objects.filter(location=automatic_warehouse).exists())

        application[f"apply-{item.pk}-request_id"] = uuid4()
        application[f"apply-{item.pk}-quantity"] = "3"
        self.assertContains(self.client.post(detail, application), "excede o saldo da saída")
        measured.line.refresh_from_db()
        self.assertEqual(measured.line.qty_period, 6)
        self.assertEqual(measured.line.histories.count(), 1)
        self.assertEqual(StockMovement.objects.count(), 3)

        application[f"apply-{item.pk}-quantity"] = "2"
        application[f"apply-{item.pk}-project_location"] = self.site.pk
        self.assertRedirects(self.client.post(detail, application), detail)
        self.assertEqual(issue_item_totals(item), (2, 8, 0))
        self.assertEqual(self.balance(), 12)
        self.assertEqual(StockMovement.objects.count(), 3)
        self.assertFalse(self.client.get(issues_url + "&status=pendente").context["issues"].exists())

    def test_measurement_created_draft_uses_the_same_confirmation_route_and_rolls_back_invalid_allocation(self):
        measurement_url = reverse("stock:measurement_issues", args=[self.period.pk])
        response = self.client.get(measurement_url, {
            "action": "create", "history": self.first_history.pk, "location": self.warehouse.pk,
        })
        url = reverse("stock:issue_create", args=[self.warehouse.pk]) + f"?history={self.first_history.pk}"
        self.assertRedirects(response, url)
        draft = self.client.post(url, self.create_data())
        issue = StockIssue.objects.get()
        item = issue.items.get()
        self.assertEqual(issue.source_history_id, self.first_history.pk)
        rejected = self.client.post(draft.url, {"action": "confirm", f"item_{item.pk}": "8"})
        self.assertContains(rejected, "excede a quantidade desse histórico")
        self.assertEqual(self.balance(), 20)
        self.assertRedirects(self.client.post(draft.url, {"action": "confirm", f"item_{item.pk}": "6"}), draft.url)
        self.confirm(issue, "6")
        self.assertEqual(self.balance(), 14)
        self.assertEqual(StockIssueAllocation.objects.get().history, self.first_history)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_multi_item_confirmation_is_atomic_when_one_material_lacks_stock(self):
        missing = Material.objects.create(code="Z", name="Sem saldo", project=self.project, unit=self.unit)
        issue = self.draft(lines=[(self.stock_material, Decimal("2")), (missing, Decimal("2"))])
        with self.assertRaisesMessage(ValidationError, "saldo de estoque negativo"):
            confirm_issue(issue.pk, {item.pk: Decimal("2") for item in issue.items.all()}, self.user)
        self.assertEqual(self.balance(), 20)
        self.assertEqual(StockMovement.objects.count(), 1)
        self.assertFalse(issue.items.filter(movement__isnull=False).exists())

    def test_return_preserves_allocated_quantity_and_can_be_retried(self):
        issue = self.draft()
        item = self.confirm(issue)
        allocate_issue_item(item.pk, self.first_history.pk, Decimal("6"), None, "", self.user)
        key = uuid4()
        for _ in range(2):
            return_issue_item(item.pk, key, Decimal("2"), "Material não utilizado", self.user)
        with self.assertRaisesMessage(ValidationError, "Revise os vínculos"):
            return_issue_item(item.pk, uuid4(), Decimal("3"), "Outra devolução", self.user)
        self.assertEqual(self.balance(), 12)
        self.assertEqual(issue_item_totals(item), (Decimal("2"), Decimal("6"), Decimal("2")))
        self.assertEqual(StockMovement.objects.count(), 3)

    def test_reopen_preserves_stock_and_cancel_releases_only_the_allocation(self):
        item = self.confirm(self.draft())
        allocate_issue_item(item.pk, self.first_history.pk, Decimal("6"), None, "", self.user)
        transition_measurement_status(self.period, WorkflowStatus.FINALIZED, self.user)
        transition_measurement_status(self.period, WorkflowStatus.DRAFT, self.user)
        self.assertEqual(issue_item_totals(item)[2], 4)
        with self.assertRaisesMessage(ValidationError, "abaixo das saídas vinculadas"):
            update_history_entry(history=self.first_history, quantity_added=Decimal("5"), application_date=self.day)
        transition_measurement_status(self.period, WorkflowStatus.CANCELLED, self.user, "Cancelamento administrativo")
        self.assertFalse(StockIssueAllocation.objects.exists())
        self.assertEqual(issue_item_totals(item)[2], 10)
        self.assertEqual(self.balance(), 10)

    def test_existing_single_legacy_debit_is_reused_and_not_reversed_on_reopen(self):
        self.warehouse.application_issues_enabled = False
        self.warehouse.save()
        legacy = MeasurementMaterial(
            measurement=self.period, material=self.stock_material, unit=self.unit,
            quantity=Decimal("6"), stock_location=self.warehouse,
        )
        legacy.save(sync_stock=True)
        movement = StockMovement.objects.get(movement_type=StockMovementType.MEASUREMENT_OUT)
        self.warehouse.application_issues_enabled = True
        self.warehouse.save()
        with self.assertRaisesMessage(ValidationError, "Já existe uma baixa legada"):
            self.draft(history=self.first_history)
        url = reverse("stock:measurement_issues", args=[self.period.pk])
        self.assertRedirects(self.client.post(url, {
            "action": "legacy", "history": self.first_history.pk, "item": movement.pk, "quantity": "6",
        }), url)
        transition_measurement_status(self.period, WorkflowStatus.FINALIZED, self.user)
        transition_measurement_status(self.period, WorkflowStatus.DRAFT, self.user)
        self.assertEqual(StockIssueAllocation.objects.get().item.movement, movement)
        self.assertEqual(self.balance(), 14)
        self.assertEqual(StockMovement.objects.count(), 2)

    def test_pilot_blocks_legacy_autodebit_and_limits_materials_and_permissions(self):
        MeasurementMaterial(
            measurement=self.period, material=self.stock_material, unit=self.unit, quantity=Decimal("2"),
            stock_location=self.warehouse,
        ).save(sync_stock=True)
        self.assertEqual(self.balance(), 20)
        other = Material.objects.create(code="CENTRAL", name="Material central", unit=self.unit)
        with self.assertRaisesMessage(ValidationError, "catálogo da obra"):
            self.draft(lines=[(other, Decimal("2"))])
        staff = get_user_model().objects.create_user(username="estoque", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(content_type__app_label="stock", codename="add_stockmovement"))
        self.client.force_login(staff)
        self.assertEqual(self.client.get(reverse("stock:measurement_issues", args=[self.period.pk])).status_code, 403)

    def test_different_measurement_units_require_quantity_and_a_justification(self):
        item = self.confirm(self.draft())
        measured_unit = Unit.objects.create(code="M", name="Metro")
        self.budget_item.unit = measured_unit
        self.budget_item.save(update_fields=["unit"])
        with self.assertRaisesMessage(ValidationError, "unidades diferentes"):
            allocate_issue_item(item.pk, self.first_history.pk, Decimal("2"), Decimal("6"), "", self.user)
        link = allocate_issue_item(item.pk, self.first_history.pk, Decimal("2"), Decimal("6"), "Três metros por unidade", self.user)
        self.assertEqual(link.quantity, 2)
        self.assertEqual(link.measured_quantity, 6)


class ConcurrentStockIssueTests(TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_two_requests_confirm_the_same_issue_with_one_debit(self):
        user = get_user_model().objects.create_superuser(username="concorrencia")
        project = Project.objects.create(name="Obra de teste", client=Client.objects.create(name="Cliente"))
        site = ProjectLocation.objects.create(project=project, code="101", name="Apartamento 101")
        discipline = Discipline.objects.create(name="Instalações")
        warehouse = StockLocation.objects.create(
            code="QA", name="Almoxarifado", project=project, location_type="PROJECT", application_issues_enabled=True,
        )
        unit = Unit.objects.create(code="UN", name="Unidade")
        material = Material.objects.create(code="TESTE", name="Joelho", project=project, unit=unit)
        register_stock_movement(material=material, location=warehouse, movement_type=StockMovementType.IN, quantity=20)
        issue = create_issue(
            request_id=uuid4(), location=warehouse, user=user,
            header=dict(project_location=site, discipline=discipline, application_date=date(2026, 12, 17), responsible="Ana"),
            lines=[(material, Decimal("10"))],
        )
        quantities = {issue.items.get().pk: Decimal("10")}
        gate = Barrier(2, timeout=10)

        def confirm():
            close_old_connections()
            try:
                gate.wait()
                return confirm_issue(issue.pk, quantities, user).pk
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(confirm) for _ in range(2)]
            self.assertEqual([future.result(timeout=15) for future in results], [issue.pk, issue.pk])
        self.assertEqual(StockMovement.objects.filter(movement_type=StockMovementType.OUT).count(), 1)
        self.assertEqual(StockBalance.objects.get(material=material, location=warehouse).quantity, 10)
