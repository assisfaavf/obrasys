from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory, SimpleTestCase
from django.urls import resolve, reverse
from docx import Document
from lxml import etree

from .proposals import TEMPLATE


class ProposalTests(SimpleTestCase):
    def setUp(self):
        self.url = reverse("solar:proposal")
        self.staff = get_user_model()(username="equipe", is_staff=True)
        self.data = {
            "customer": "Cliente Teste",
            "site": "Sobral, Ceará",
            "panel_count": "9",
            "panel_power": "610",
            "panel_brand": "SUNOVA",
            "inverter_power": "2,25",
            "inverter_brand": "DEYE",
            "total": "12.345,67",
            "discount": "7,50",
        }

    def submit(self, **overrides):
        request = RequestFactory().post(self.url, self.data | overrides)
        request.user = self.staff
        return resolve(self.url).func(request)

    def read_proposal(self, response):
        self.assertEqual(response.status_code, 200)
        self.assertIn("proposta-solar-cliente-teste-", response["Content-Disposition"])
        return Document(BytesIO(b"".join(response.streaming_content)))

    def test_home_links_to_staff_only_form(self):
        self.assertContains(self.client.get(reverse("billing:home")), f'href="{self.url}"')
        request = RequestFactory().get(self.url)
        request.user = AnonymousUser()
        self.assertEqual(resolve(self.url).func(request).status_code, 302)
        request.user = self.staff
        response = resolve(self.url).func(request)
        self.assertContains(response, "Incluir financiamento")
        self.assertContains(response, 'name="include_60"')
        self.assertContains(response, "Gerar PDF")

    def test_proposal_without_financing_ignores_installment_inputs(self):
        document = self.read_proposal(self.submit(include_24="on", amount_24="inválido"))
        paragraphs = "\n".join(paragraph.text for paragraph in document.paragraphs)
        self.assertIn("Cliente Teste", paragraphs)
        self.assertIn("5,49 kWp", paragraphs)
        self.assertIn("3 microinversores", paragraphs)
        self.assertIn("R$ 11.419,74 à vista (7,5% de desconto)", paragraphs)
        self.assertIn("10x de R$ 1.234,57 sem juros", paragraphs)
        self.assertNotIn("FINANCIAMENTO", paragraphs)
        self.assertFalse(document.tables)

    def test_financing_includes_only_selected_terms_and_respects_override(self):
        document = self.read_proposal(self.submit(
            financing="on", include_24="on", include_36="on", amount_36="530,25", amount_60="inválido",
        ))
        rows = [[cell.text for cell in row.cells] for row in document.tables[0].rows]
        self.assertEqual(rows[1:], [["24", "R$ 726,00"], ["36", "R$ 530,25"]])

    def test_proposal_preserves_header_and_signature_with_or_without_financing(self):
        template = Document(TEMPLATE)
        header = template.sections[0].header
        signature, = template._element.xpath(".//w:pict")
        self.assertTrue(header._element.xpath(".//w:object"))

        for options in ({}, {"financing": "on", "include_36": "on"}):
            with self.subTest(financing=bool(options)):
                generated = self.read_proposal(self.submit(**options))
                self.assertEqual(generated.sections[0].header.part.blob, header.part.blob)
                generated_signature, = generated._element.xpath(".//w:pict")
                self.assertEqual(etree.tostring(generated_signature), etree.tostring(signature))

    def test_pdf_download_uses_selected_financing_and_inline_artwork(self):
        def convert(source, directory, *, timeout):
            document = Document(source)
            self.assertTrue(document.sections[0].header._element.xpath(".//w:drawing"))
            self.assertEqual(len(document.inline_shapes), 1)
            rows = [[cell.text for cell in row.cells] for row in document.tables[0].rows]
            self.assertEqual(rows[1:], [["36", "R$ 530,25"]])
            result = directory / "proposta.pdf"
            result.write_bytes(b"%PDF-mock")
            return result

        with patch("solar.proposals.convert_docx_to_pdf", side_effect=convert):
            response = self.submit(format="pdf", financing="on", include_36="on", amount_36="530,25")
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn('attachment; filename="proposta-solar-cliente-teste-', response["Content-Disposition"])
        self.assertTrue(response["Content-Disposition"].endswith('.pdf"'))
        self.assertEqual(b"".join(response.streaming_content), b"%PDF-mock")

    def test_pdf_conversion_failure_leaves_form_available(self):
        with patch("solar.proposals.convert_docx_to_pdf", side_effect=FileNotFoundError), self.assertLogs("solar.views"):
            response = self.submit(format="pdf")
        self.assertContains(response, "Tente novamente ou baixe a proposta em Word", status_code=503)
        self.assertContains(response, 'value="Cliente Teste"', status_code=503)

    def test_financing_requires_a_term_and_validates_selected_override(self):
        response = self.submit(financing="on")
        self.assertContains(response, "Selecione pelo menos um prazo")
        response = self.submit(financing="on", include_48="on", amount_48="-25,00")
        self.assertFalse(response.streaming)
        self.assertContains(response, 'id="id_amount_48_error"')
