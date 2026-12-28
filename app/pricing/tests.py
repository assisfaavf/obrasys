from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from billing.models import MeasurementLine, MeasurementLineKind, MeasurementPeriod
from billing.services.measurement_calc import compute_incc_factor, finalize_period
from catalog.models import BudgetItem, Unit
from core.models import Client, Project
from pricing.models import AdjustmentApplyTo, PriceIndex, PriceIndexValue, ProjectPriceAdjustment


class PricingConstraintsAndInccTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(
            username="pricing-qa",
            email="pricing@example.com",
            password="secret",
        )
        self.client_obj = Client.objects.create(name="Cliente Pricing")
        self.project = Project.objects.create(name="Obra Pricing", client=self.client_obj)
        self.other_project = Project.objects.create(name="Outra Obra Pricing", client=self.client_obj)
        self.unit = Unit.objects.create(code="m2", name="Metro quadrado")
        self.item = BudgetItem.objects.create(
            project=self.project,
            eap_code="1.1",
            description="Servico com INCC",
            unit=self.unit,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("20.0000"),
            pu_labor=Decimal("10.0000"),
        )
        self.index = PriceIndex.objects.create(code="INCC-DI", name="INCC-DI FGV")

    def _create_period_with_line(self, number: int, ref_month: date, project=None, item=None):
        project = project or self.project
        item = item or self.item
        period = MeasurementPeriod.objects.create(
            project=project,
            number=number,
            ref_month=ref_month,
            start_date=ref_month,
            end_date=date(ref_month.year, ref_month.month, 28),
        )
        MeasurementLine.objects.create(
            period=period,
            line_kind=MeasurementLineKind.CONTRACTED,
            item=item,
            qty_period=Decimal("2.000"),
        )
        return period

    def test_price_index_clean_trims_and_rejects_blank(self):
        blank_index = PriceIndex(code="   ", name="   ")
        with self.assertRaises(ValidationError) as ctx:
            blank_index.full_clean()
        self.assertIn("code", ctx.exception.message_dict)
        self.assertIn("name", ctx.exception.message_dict)

        clean_index = PriceIndex(code="  INCC-M  ", name="  INCC Mercado  ", source="  FGV  ")
        clean_index.full_clean()
        self.assertEqual(clean_index.code, "INCC-M")
        self.assertEqual(clean_index.name, "INCC Mercado")
        self.assertEqual(clean_index.source, "FGV")

    def test_price_index_value_enforces_positive_value_in_model_and_db(self):
        for invalid_value in (Decimal("0"), Decimal("-12.500000")):
            with self.subTest(value=invalid_value):
                entry = PriceIndexValue(
                    price_index=self.index,
                    ref_month=date(2026, 1, 1),
                    value=invalid_value,
                )
                with self.assertRaises(ValidationError) as ctx:
                    entry.full_clean()
                self.assertIn("value", ctx.exception.message_dict)

                with self.assertRaises(IntegrityError):
                    with transaction.atomic():
                        PriceIndexValue.objects.create(
                            price_index=self.index,
                            ref_month=date(2026, 1, 1),
                            value=invalid_value,
                        )

    def test_price_index_value_requires_first_day_of_month(self):
        bad_date = PriceIndexValue(
            price_index=self.index,
            ref_month=date(2026, 2, 15),
            value=Decimal("100.000000"),
        )
        with self.assertRaises(ValidationError) as ctx:
            bad_date.full_clean()
        self.assertIn("ref_month", ctx.exception.message_dict)

        valid_date = PriceIndexValue(
            price_index=self.index,
            ref_month=date(2026, 2, 1),
            value=Decimal("100.000000"),
        )
        valid_date.full_clean()
        valid_date.save()
        self.assertEqual(PriceIndexValue.objects.count(), 1)

    def test_project_price_adjustment_enforces_single_active_per_project_and_first_day(self):
        bad_base = ProjectPriceAdjustment(
            project=self.project,
            price_index=self.index,
            base_month=date(2026, 1, 10),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=True,
        )
        with self.assertRaises(ValidationError) as ctx:
            bad_base.full_clean()
        self.assertIn("base_month", ctx.exception.message_dict)

        # Multiple inactive historical adjustments are allowed for the same project
        ProjectPriceAdjustment.objects.create(
            project=self.project,
            price_index=self.index,
            base_month=date(2025, 1, 1),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=False,
        )
        ProjectPriceAdjustment.objects.create(
            project=self.project,
            price_index=self.index,
            base_month=date(2025, 6, 1),
            apply_to=AdjustmentApplyTo.MATERIAL,
            is_active=False,
        )

        # One active adjustment on self.project and one on self.other_project are allowed
        ProjectPriceAdjustment.objects.create(
            project=self.project,
            price_index=self.index,
            base_month=date(2026, 1, 1),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=True,
        )
        ProjectPriceAdjustment.objects.create(
            project=self.other_project,
            price_index=self.index,
            base_month=date(2026, 1, 1),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=True,
        )

        # A second active adjustment on the same project is blocked by both clean() and DB constraint
        duplicate_active = ProjectPriceAdjustment(
            project=self.project,
            price_index=self.index,
            base_month=date(2026, 2, 1),
            apply_to=AdjustmentApplyTo.LABOR,
            is_active=True,
        )
        with self.assertRaises(ValidationError) as ctx:
            duplicate_active.full_clean()
        self.assertIn("is_active", ctx.exception.message_dict)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProjectPriceAdjustment.objects.create(
                    project=self.project,
                    price_index=self.index,
                    base_month=date(2026, 2, 1),
                    apply_to=AdjustmentApplyTo.LABOR,
                    is_active=True,
                )

    def test_compute_incc_factor_handles_inflation_equal_deflation_and_missing_months(self):
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 1, 1), value=Decimal("120.000000"))
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 2, 1), value=Decimal("100.000000"))
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 3, 1), value=Decimal("120.000000"))
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 4, 1), value=Decimal("138.000000"))

        ProjectPriceAdjustment.objects.create(
            project=self.project,
            price_index=self.index,
            base_month=date(2026, 1, 1),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=True,
        )

        # Deflation: 100 / 120 = 0.833333 -> clamped to 1.000000 (not inverted to 1.200000)
        deflation = compute_incc_factor(self.project, date(2026, 2, 1))
        self.assertEqual(deflation["factor"], Decimal("1.000000"))

        # Equal index: 120 / 120 -> 1.000000
        equal = compute_incc_factor(self.project, date(2026, 3, 1))
        self.assertEqual(equal["factor"], Decimal("1.000000"))

        # Inflation: 138 / 120 -> 1.150000 (also works when ref_month has non-01 day)
        inflation = compute_incc_factor(self.project, date(2026, 4, 15))
        self.assertEqual(inflation["factor"], Decimal("1.150000"))
        self.assertEqual(inflation["ref_month"], date(2026, 4, 1))

        # Missing month raises ValidationError
        with self.assertRaises(ValidationError):
            compute_incc_factor(self.project, date(2026, 5, 1))

    def test_incc_apply_to_modes_total_material_and_labor(self):
        # Line totals: qty=2, pu_material=20 -> mat=40.00, pu_labor=10 -> labor=20.00, total=60.00
        # Factor = 120 / 100 = 1.200000
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 1, 1), value=Decimal("100.000000"))
        PriceIndexValue.objects.create(price_index=self.index, ref_month=date(2026, 2, 1), value=Decimal("120.000000"))

        cases = [
            (AdjustmentApplyTo.TOTAL, Decimal("72.00")),     # 60 * 1.20
            (AdjustmentApplyTo.MATERIAL, Decimal("68.00")),  # (40 * 1.20) + 20 = 48 + 20
            (AdjustmentApplyTo.LABOR, Decimal("64.00")),     # 40 + (20 * 1.20) = 40 + 24
        ]
        for idx, (apply_to, expected_indexed) in enumerate(cases, start=1):
            with self.subTest(apply_to=apply_to):
                proj = Project.objects.create(name=f"Obra Modo {apply_to}", client=self.client_obj)
                item = BudgetItem.objects.create(
                    project=proj,
                    eap_code="1.1",
                    description="Servico modo",
                    unit=self.unit,
                    qty_contracted=Decimal("100.000"),
                    pu_material=Decimal("20.0000"),
                    pu_labor=Decimal("10.0000"),
                )
                ProjectPriceAdjustment.objects.create(
                    project=proj,
                    price_index=self.index,
                    base_month=date(2026, 1, 1),
                    apply_to=apply_to,
                    is_active=True,
                )
                period = self._create_period_with_line(idx, date(2026, 2, 1), project=proj, item=item)
                finalized = finalize_period(period.id)
                self.assertEqual(finalized.total_material_snapshot, Decimal("40.00"))
                self.assertEqual(finalized.total_labor_snapshot, Decimal("20.00"))
                self.assertEqual(finalized.total_total_snapshot, Decimal("60.00"))
                self.assertEqual(finalized.index_factor_snapshot, Decimal("1.200000"))
                self.assertEqual(finalized.total_indexed_snapshot, expected_indexed)

    def test_pricing_admin_rejects_invalid_entries_with_form_errors_not_500(self):
        self.client.force_login(self.user)

        resp_val = self.client.post(
            reverse("admin:pricing_priceindexvalue_add"),
            {
                "price_index": str(self.index.pk),
                "ref_month": "2026-02-15",
                "value": "-10.000000",
            },
        )
        self.assertEqual(resp_val.status_code, 200)
        self.assertContains(resp_val, "dia 01")
        self.assertContains(resp_val, "maior que zero")

        ProjectPriceAdjustment.objects.create(
            project=self.project,
            price_index=self.index,
            base_month=date(2026, 1, 1),
            apply_to=AdjustmentApplyTo.TOTAL,
            is_active=True,
        )
        resp_adj = self.client.post(
            reverse("admin:pricing_projectpriceadjustment_add"),
            {
                "project": str(self.project.pk),
                "price_index": str(self.index.pk),
                "base_month": "2026-02-01",
                "apply_to": AdjustmentApplyTo.TOTAL,
                "is_active": "on",
            },
        )
        self.assertEqual(resp_adj.status_code, 200)
        self.assertContains(resp_adj, "Ja existe um reajuste de preco ativo para esta obra.")
