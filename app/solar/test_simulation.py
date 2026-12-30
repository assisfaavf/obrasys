from collections import deque
from datetime import date
from decimal import Decimal
from io import BytesIO

from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse
from docx import Document

from .simulation import (
    HORIZON_MONTHS,
    SOBRAL_IRRADIATION,
    Unit,
    bill,
    estimated_lighting,
    projected_generation,
    simulate,
    transition_factor,
)


D = Decimal


class SimulationTests(SimpleTestCase):
    def test_sobral_profile_changes_by_month_and_preserves_annual_total(self):
        annual = D(8640)
        series = projected_generation(annual, SOBRAL_IRRADIATION, 2027)
        self.assertEqual(round(sum(series), 2), annual)
        self.assertEqual((round(series[3]), round(series[8])), (640, 830))

    def test_local_consumption_reduces_credits_available_for_rateio(self):
        generator = Unit("Geradora", D(400))
        other = Unit("Beneficiária A", D(300), D(60))
        second = Unit("Beneficiária B", D(100), D(40))
        result = simulate(
            power=D(6), investment=D(20000), generator=generator, recipients=(other, second),
            start=date(2027, 1, 1),
        )
        month = result["months"][0]
        self.assertEqual(month["direct"], D(120))
        available = month["generation"] - D(400)
        self.assertEqual(round(month["units"][1]["allocated"], 4), round(available * D("0.60"), 4))
        self.assertEqual(round(month["units"][2]["allocated"], 4), round(available * D("0.40"), 4))
        self.assertGreater(result["units"][2]["credits"], 0)

    def test_bill_respects_minimum_fio_b_lighting_and_credit_expiry(self):
        unit = Unit("Casa", D(200))
        credits = deque([(60, D(20)), (61, D(100))])
        result = bill(unit, date(2027, 3, 1), D(100), D(100), credits, 60)
        self.assertEqual(result["before"], D("193.12"))
        self.assertEqual(result["after"], D("50.17"))
        self.assertEqual(result["compensated"], D(65))
        self.assertEqual(result["compensation_cost"], D("13.65"))
        self.assertEqual(credits[0][0], 61)
        self.assertEqual(result["credits"], D(200) - result["compensated"])

    def test_lighting_uses_sobral_bands_and_direct_use_never_exceeds_generation(self):
        self.assertEqual((estimated_lighting(D(500)), estimated_lighting(D(501))), (D("27.21"), D("57.89")))
        result = simulate(power=D(1), investment=D(20000), generator=Unit("Geradora", D(1000)),
                          recipients=(), start=date(2027, 4, 1))
        first = result["months"][0]
        self.assertEqual(first["direct"], first["generation"])
        self.assertEqual(first["injected"], 0)

    def test_cash_flow_crosses_zero_and_continues_for_twelve_months(self):
        scenario = dict(power=D(6), generator=Unit("Geradora", D(600)), recipients=(), start=date(2027, 12, 1))
        sample = simulate(investment=D(0), **scenario)
        investment = sample["cash_flow"][1]["savings"] + sample["cash_flow"][2]["savings"]
        result = simulate(investment=investment, **scenario)
        initial, first, recovered, profitable, *_ = result["cash_flow"]
        self.assertEqual(initial["balance"], -investment)
        self.assertEqual(first["balance"], first["savings"] - investment)
        self.assertEqual(first["remaining"], -first["balance"])
        self.assertEqual(result["payback"], 2)
        self.assertEqual(recovered["month"], date(2028, 1, 1))
        self.assertTrue(recovered["payback"])
        self.assertEqual(recovered["balance"], 0)
        self.assertGreater(profitable["balance"], 0)
        self.assertEqual(profitable["remaining"], 0)
        self.assertEqual(len(result["cash_flow"]), 1 + result["payback"] + 12)

    def test_unrecovered_investment_keeps_the_full_projection(self):
        result = simulate(power=D(6), investment=D(20000), generator=Unit("Geradora", D(0)),
                          recipients=(), start=date(2027, 1, 1))
        self.assertIsNone(result["payback"])
        self.assertEqual(len(result["cash_flow"]), 1 + HORIZON_MONTHS)
        self.assertEqual(result["cash_flow"][-1]["remaining"], D(20000))

    def test_transition_factor_handles_years_before_2026_and_after_2028(self):
        self.assertEqual(transition_factor(2022), D("0"))
        self.assertEqual(transition_factor(2023), D("0.15"))
        self.assertEqual(transition_factor(2024), D("0.30"))
        self.assertEqual(transition_factor(2025), D("0.45"))
        self.assertEqual(transition_factor(2026), D("0.60"))
        self.assertEqual(transition_factor(2027), D("0.75"))
        self.assertEqual(transition_factor(2028), D("0.90"))
        self.assertEqual(transition_factor(2030), D("0.90"))

        # Em 2025 (45% do Fio B) o custo de compensacao deve ser menor que em 2028 (90%)
        unit = Unit("Casa", D(200))
        res_2025 = bill(unit, date(2025, 6, 1), D(150), D(150), deque(), 0)
        res_2028 = bill(unit, date(2028, 6, 1), D(150), D(150), deque(), 0)
        self.assertLess(res_2025["compensation_cost"], res_2028["compensation_cost"])

    def test_generator_at_or_below_minimum_kwh_routes_injected_credits_to_recipients(self):
        # Consumo da geradora 50 kWh -> direto 15 kWh, importado 35 kWh (<= 50 kWh minimo):
        # geradora nao consegue compensar na propria fatura, entao 100% da injecao vai para beneficiarias.
        generator = Unit("Geradora", D(50))
        recipient = Unit("Beneficiária A", D(400), D(100))
        result = simulate(
            power=D(4), investment=D(15000), generator=generator, recipients=(recipient,),
            start=date(2027, 1, 1),
        )
        month = result["months"][0]
        self.assertEqual(month["units"][0]["allocated"], D("0"))
        self.assertEqual(month["units"][0]["credits"], D("0"))
        self.assertEqual(month["units"][1]["allocated"], month["injected"])
        self.assertGreater(month["units"][1]["compensated"], D("0"))

    def test_proposal_js_computes_financing_divisor_dynamically(self):
        js_path = Path(__file__).resolve().parent / "static" / "solar" / "proposal.js"
        source = js_path.read_text(encoding="utf-8")
        self.assertNotIn("1000000000n", source)
        self.assertIn("10n ** BigInt(fracPart.length + 2)", source)


class SimulationFormTests(SimpleTestCase):
    def submit(self, count, shares, **extra):
        data = {
            "customer": "Cliente teste", "site": "Sobral, Ceará", "panel_count": "12", "panel_power": "500",
            "panel_brand": "SUNOVA", "inverter_power": "2,25", "inverter_brand": "DEYE", "total": "20.000,00",
            "discount": "0", "include_simulation": "on", "rateio": "on", "recipient_count": str(count),
            "generator_consumption": "400", "recipients-TOTAL_FORMS": str(count),
            "recipients-INITIAL_FORMS": "0", "format": "calculate",
        }
        for index in range(count):
            data[f"recipients-{index}-consumption"] = "300"
        for index, share in enumerate(shares):
            data[f"recipients-{index}-share"] = share
        data.update(extra)
        url = reverse("solar:proposal")
        request = RequestFactory().post(url, data)
        request.user = get_user_model()(username="equipe", is_staff=True)
        return resolve(url).func(request)

    def test_percentages_validation_and_automatic_single_share(self):
        invalid = self.submit(2, ("65", "30"))
        self.assertContains(invalid, "a soma é 100%")
        self.assertNotContains(invalid, "Resultado estimado")
        valid = self.submit(1, ("valor ignorado",))
        self.assertContains(valid, "Resultado estimado")
        self.assertContains(valid, "100%")

    def test_rateio_defaults_to_percentages_proportional_to_consumption(self):
        response = self.submit(2, (), **{"recipients-0-consumption": "300", "recipients-1-consumption": "100"})
        self.assertContains(response, "Resultado estimado")
        self.assertContains(response, "75%")
        self.assertContains(response, "25%")

    def test_docx_includes_simulation_and_preserves_signature(self):
        result = self.submit(2, ("60", "40"), format="docx")
        self.assertEqual(result.status_code, 200)
        document = Document(BytesIO(b"".join(result.streaming_content)))
        self.assertTrue(document._element.xpath(".//w:pict"))
        self.assertTrue(any(p.text == "Estimativas de geração e payback" for p in document.paragraphs))
        units, cash_flow = document.tables[-2:]
        rows = [[cell.text for cell in row.cells] for row in units.rows]
        self.assertEqual([row[:2] for row in rows[2:]], [["Beneficiária 1", "60,00%"], ["Beneficiária 2", "40,00%"]])
        self.assertEqual([cell.text for cell in cash_flow.rows[1].cells], [
            "Investimento inicial", "R$ 0,00", "R$ 20.000,00", "R$ -20.000,00",
        ])
        self.assertTrue(any("Investimento recuperado" in row.cells[0].text for row in cash_flow.rows))

    def test_cash_flow_is_rendered_with_the_payback_month_highlighted(self):
        response = self.submit(2, ("60", "40"))
        self.assertContains(response, "Retorno do investimento mês a mês")
        self.assertContains(response, "-20.000,00", count=1)
        self.assertContains(response, 'class="solar-payback-row"', count=1)

    def test_simulation_without_rateio_or_local_consumption_ignores_hidden_fields(self):
        response = self.submit(0, (), rateio="", generator_consumption="0", recipient_count="inválido")
        self.assertContains(response, "Resultado estimado")
        self.assertContains(response, "investimento não recuperado em 25 anos")
