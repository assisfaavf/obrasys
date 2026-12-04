from collections import deque
from datetime import date
from decimal import Decimal
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse
from docx import Document

from .simulation import SOBRAL_IRRADIATION, Unit, bill, projected_generation, simulate


D = Decimal


class SimulationTests(SimpleTestCase):
    def test_sobral_profile_changes_by_month_and_preserves_annual_total(self):
        annual = D(8640)
        series = projected_generation(annual, SOBRAL_IRRADIATION, 2027)
        self.assertEqual(round(sum(series), 2), annual)
        self.assertEqual((round(series[3]), round(series[8])), (640, 830))

    def test_local_consumption_reduces_credits_available_for_rateio(self):
        generator = Unit("Geradora", (D(400),) * 12, D(1), 50, D(30), D(30), D("0.30"), D("0.27"), False)
        other = Unit("Beneficiária A", (D(300),) * 12, D(1), 50, D(20), D(20), D("0.30"), D("0.27"), False, D(60))
        second = Unit("Beneficiária B", (D(100),) * 12, D(1), 50, D(20), D(20), D("0.30"), D("0.27"), False, D(40))
        result = simulate(
            power=D(6), investment=D(20000), generator=generator, recipients=(other, second),
            settings={"start_month": date(2027, 1, 1), "yield_factor": D(120), "self_consumption": D(30),
                      "operating_cost": D(0), "irradiation": SOBRAL_IRRADIATION},
        )
        month = result["months"][0]
        self.assertEqual(month["direct"], month["generation"] * D("0.30"))
        available = month["generation"] - D(400)
        self.assertEqual(round(month["units"][1]["allocated"], 4), round(available * D("0.60"), 4))
        self.assertEqual(round(month["units"][2]["allocated"], 4), round(available * D("0.40"), 4))
        self.assertGreater(result["units"][2]["credits"], 0)

    def test_bill_respects_minimum_fio_b_lighting_and_credit_expiry(self):
        unit = Unit("Casa", (D(200),) * 12, D(1), 50, D(30), D(35), D("0.30"), D("0.27"), False)
        credits = deque([(60, D(20)), (61, D(100))])
        result = bill(unit, date(2027, 3, 1), D(100), D(100), credits, 60)
        self.assertEqual(result["before"], D(230))
        self.assertEqual(result["after"], D(85))
        self.assertEqual(round(result["compensated"], 2), D("64.52"))
        self.assertEqual(credits[0][0], 61)
        self.assertEqual(result["credits"], D(200) - result["compensated"])


class SimulationFormTests(SimpleTestCase):
    def submit(self, count, shares, **extra):
        data = {
            "customer": "Cliente teste", "site": "Sobral, Ceará", "panel_count": "12", "panel_power": "500",
            "panel_brand": "SUNOVA", "inverter_power": "2,25", "inverter_brand": "DEYE", "total": "20.000,00",
            "discount": "0", "include_simulation": "on", "rateio": "on", "recipient_count": str(count),
            "generator_consumes": "on", "self_consumption": "30", "yield_factor": "120",
            "start_month": "2027-01", "profile": "sobral", "recipients-TOTAL_FORMS": str(count),
            "recipients-INITIAL_FORMS": "0", "format": "calculate",
        }
        for index, prefix in enumerate(["generator", *(f"recipients-{i}" for i in range(count))]):
            data.update({
                f"{prefix}-name": "Geradora" if index == 0 else f"Beneficiária {index}",
                f"{prefix}-average": "400" if index == 0 else "300", f"{prefix}-tariff": "1,00",
                f"{prefix}-connection": "50", f"{prefix}-lighting": "30,00", f"{prefix}-fio_b": "0,30",
                f"{prefix}-future_charge": "0,27",
            })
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

    def test_docx_includes_simulation_and_preserves_signature(self):
        result = self.submit(2, ("60", "40"), format="docx")
        self.assertEqual(result.status_code, 200)
        document = Document(BytesIO(b"".join(result.streaming_content)))
        self.assertTrue(document._element.xpath(".//w:pict"))
        self.assertTrue(any(p.text == "Estimativas de geração e payback" for p in document.paragraphs))
        rows = [[cell.text for cell in row.cells] for row in document.tables[-1].rows]
        self.assertEqual([row[:2] for row in rows[2:]], [["Beneficiária 1", "60,00%"], ["Beneficiária 2", "40,00%"]])

    def test_simulation_without_rateio_or_local_consumption_ignores_hidden_fields(self):
        response = self.submit(0, (), **{"rateio": "", "generator_consumes": "", "generator-average": "inválido"})
        self.assertContains(response, "Resultado estimado")
        self.assertContains(response, "investimento não recuperado em 25 anos")
