from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse

from core.models import Client, Project, ProjectMembership
from stock.models import StockLocation, StockLocationType, StockReceipt, StockReceiptItem
from stock.nfe_pdf import build_nfe_docx, extract_nfe_pdf_data


KEY_PDF = "23261212345678000199550010000090011000090011"

FULL_NFE_XML = f"""<?xml version="1.0" encoding="UTF-8"?>
<nfeProc xmlns="http://www.portalfiscal.inf.br/nfe" versao="4.00">
  <NFe>
    <infNFe Id="NFe{KEY_PDF}" versao="4.00">
      <ide>
        <natOp>VENDA DE MERCADORIA</natOp>
        <mod>55</mod>
        <serie>1</serie>
        <nNF>9001</nNF>
        <dhEmi>2026-12-20T14:30:00-03:00</dhEmi>
        <tpNF>1</tpNF>
        <tpAmb>1</tpAmb>
      </ide>
      <emit>
        <CNPJ>12345678000199</CNPJ>
        <xNome>DISTRIBUIDORA ELETRICA SOBRAL LTDA</xNome>
        <xFant>SOBRAL ELETRICA</xFant>
        <enderEmit>
          <xLgr>Av. Dom Jose</xLgr>
          <nro>1200</nro>
          <xBairro>Centro</xBairro>
          <xMun>Sobral</xMun>
          <UF>CE</UF>
          <CEP>62010000</CEP>
          <fone>8836110000</fone>
        </enderEmit>
        <IE>061234567</IE>
      </emit>
      <dest>
        <CNPJ>23471824000145</CNPJ>
        <xNome>F A ALVES VASCONCELOS LTDA</xNome>
        <enderDest>
          <xLgr>Rua Conselheiro Rodrigues Junior</xLgr>
          <nro>359</nro>
          <xBairro>Centro</xBairro>
          <xMun>Sobral</xMun>
          <UF>CE</UF>
          <CEP>62010140</CEP>
        </enderDest>
        <IE>068533993</IE>
      </dest>
      <det nItem="1">
        <prod>
          <cProd>CAB-25</cProd>
          <xProd>CABO FLEXIVEL 2,5MM PRETO</xProd>
          <NCM>85444900</NCM>
          <CFOP>5102</CFOP>
          <uCom>M</uCom>
          <qCom>100.0000</qCom>
          <vUnCom>2.5000</vUnCom>
          <vProd>250.00</vProd>
        </prod>
      </det>
      <total>
        <ICMSTot>
          <vICMS>45.00</vICMS>
          <vProd>250.00</vProd>
          <vFrete>15.00</vFrete>
          <vDesc>5.00</vDesc>
          <vIPI>0.00</vIPI>
          <vOutro>0.00</vOutro>
          <vNF>260.00</vNF>
        </ICMSTot>
      </total>
      <transp>
        <modFrete>0</modFrete>
        <transporta><xNome>TRANSPORTE RAPIDO CE</xNome></transporta>
      </transp>
      <infAdic>
        <infCpl>Entrega direto na obra em horario comercial.</infCpl>
      </infAdic>
    </infNFe>
  </NFe>
  <protNFe versao="4.00">
    <infProt>
      <tpAmb>1</tpAmb>
      <chNFe>{KEY_PDF}</chNFe>
      <dhRecbto>2026-12-20T14:31:00-03:00</dhRecbto>
      <nProt>123260000123456</nProt>
      <cStat>100</cStat>
      <xMotivo>Autorizado o uso da NF-e</xMotivo>
    </infProt>
  </protNFe>
</nfeProc>
""".encode("utf-8")


class NfePdfDownloadTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_nfe_pdf")
        cls.client_obj = Client.objects.create(name="Cliente PDF")
        cls.project_a = Project.objects.create(name="Obra A PDF", client=cls.client_obj)
        cls.project_b = Project.objects.create(name="Obra B PDF", client=cls.client_obj)
        cls.loc_a = StockLocation.objects.create(
            code="ALM-PDF-A", name="Almoxarifado A", location_type=StockLocationType.PROJECT, project=cls.project_a,
        )
        cls.loc_b = StockLocation.objects.create(
            code="ALM-PDF-B", name="Almoxarifado B", location_type=StockLocationType.PROJECT, project=cls.project_b,
        )
        cls.receipt_xml = StockReceipt.objects.create(
            access_key=KEY_PDF,
            invoice_number="9001",
            supplier_document="12345678000199",
            source="DISTRIBUIDORA ELETRICA SOBRAL LTDA",
            issued_on=date(2026, 12, 20),
            received_on=date(2026, 12, 21),
            original_xml=FULL_NFE_XML,
            destination=cls.loc_a,
            created_by=cls.admin,
        )
        StockReceiptItem.objects.create(
            receipt=cls.receipt_xml,
            number=1,
            supplier_code="CAB-25",
            description="CABO FLEXIVEL 2,5MM PRETO",
            original_unit="M",
            original_quantity=Decimal("100.0000"),
            original_unit_price=Decimal("2.5000"),
        )
        cls.receipt_no_xml = StockReceipt.objects.create(
            access_key="9" * 44,
            invoice_number="9002",
            supplier_document="12345678000199",
            source="FORNECEDOR PLANILHA",
            issued_on=date(2026, 12, 22),
            received_on=date(2026, 12, 22),
            original_xml=None,
            destination=cls.loc_a,
            created_by=cls.admin,
        )
        StockReceiptItem.objects.create(
            receipt=cls.receipt_no_xml,
            number=1,
            supplier_code="TOM-10",
            description="TOMADA 10A",
            original_unit="UN",
            original_quantity=Decimal("10.0000"),
            original_unit_price=Decimal("12.0000"),
        )
        cls.receipt_manual = StockReceipt.objects.create(
            request_id=uuid4(),
            source="Sobras de obra",
            reason="Devolucao",
            received_on=date(2026, 12, 22),
            destination=cls.loc_a,
            created_by=cls.admin,
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_extract_nfe_pdf_data_from_full_xml_and_build_docx(self):
        data = extract_nfe_pdf_data(self.receipt_xml)
        self.assertTrue(data["has_xml"])
        self.assertEqual(data["number"], "9001")
        self.assertEqual(data["series"], "1")
        self.assertEqual(data["nature"], "VENDA DE MERCADORIA")
        self.assertEqual(data["emitter_doc"], "12.345.678/0001-99")
        self.assertEqual(data["dest_name"], "F A ALVES VASCONCELOS LTDA")
        self.assertEqual(data["dest_doc"], "23.471.824/0001-45")
        self.assertEqual(data["totals"]["vNF"], Decimal("260.00"))
        self.assertEqual(len(data["items"]), 1)
        self.assertEqual(data["items"][0]["ncm"], "85444900")
        self.assertEqual(data["items"][0]["cfop"], "5102")
        self.assertIn("123260000123456", data["protocol"])

        doc = build_nfe_docx(data)
        all_text = "\n".join(
            cell.text
            for table in doc.tables
            for row in table.rows
            for cell in row.cells
        )
        self.assertIn("DANFE", all_text)
        self.assertIn("DISTRIBUIDORA ELETRICA SOBRAL LTDA", all_text)
        self.assertIn("CABO FLEXIVEL 2,5MM PRETO", all_text)
        self.assertIn("R$ 260,00", all_text)

    def test_extract_nfe_pdf_data_falls_back_when_original_xml_is_absent(self):
        data = extract_nfe_pdf_data(self.receipt_no_xml)
        self.assertFalse(data["has_xml"])
        self.assertEqual(data["number"], "9002")
        self.assertEqual(data["totals"]["vNF"], Decimal("120.00"))
        self.assertEqual(len(data["items"]), 1)
        self.assertIn("XML original não anexado", data["additional_info"])

    def test_receipt_pdf_download_view_returns_pdf_attachment_and_links_render(self):
        review_url = reverse("stock:project_receipt_review", args=[self.project_a.pk, self.receipt_xml.pk])
        index_url = reverse("stock:project_receipts", args=[self.project_a.pk])
        pdf_url = reverse("stock:project_receipt_pdf", args=[self.project_a.pk, self.receipt_xml.pk])

        self.assertContains(self.client.get(review_url), "Baixar NF-e (PDF)")
        self.assertContains(self.client.get(review_url), pdf_url)
        self.assertContains(self.client.get(index_url), pdf_url)

        def fake_convert(docx_path: Path, outdir: Path, *, timeout=None) -> Path:
            pdf_path = outdir / f"{docx_path.stem}.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%fake-danfe\n%%EOF")
            return pdf_path

        with patch("stock.nfe_pdf.convert_docx_to_pdf", side_effect=fake_convert):
            resp = self.client.get(pdf_url)

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp["Content-Type"], "application/pdf")
        self.assertIn("attachment", resp["Content-Disposition"])
        self.assertIn("NFe_9001_", resp["Content-Disposition"])
        self.assertEqual(resp["Cache-Control"], "private, no-store")
        self.assertTrue(resp.content.startswith(b"%PDF-"))

    def test_receipt_pdf_download_handles_manual_receipt_error_and_rbac(self):
        # Entrada sem nota (sem access_key) retorna 404
        manual_pdf_url = reverse("stock:project_receipt_pdf", args=[self.project_a.pk, self.receipt_manual.pk])
        self.assertEqual(self.client.get(manual_pdf_url).status_code, 404)

        # Falha na conversao redireciona com mensagem amigavel (sem 500)
        pdf_url = reverse("stock:project_receipt_pdf", args=[self.project_a.pk, self.receipt_xml.pk])
        review_url = reverse("stock:project_receipt_review", args=[self.project_a.pk, self.receipt_xml.pk])
        with patch("stock.nfe_pdf.convert_docx_to_pdf", side_effect=RuntimeError("soffice indisponivel")):
            resp = self.client.get(pdf_url)
        self.assertRedirects(resp, review_url)

        # Isolamento por obra e permissao
        User = get_user_model()
        other_user = User.objects.create_user(username="almox_obra_b_pdf", is_staff=True)
        other_user.user_permissions.add(
            Permission.objects.get(content_type__app_label="stock", codename="add_stockmovement"),
        )
        ProjectMembership.objects.create(user=other_user, project=self.project_b)
        self.client.force_login(other_user)
        self.assertEqual(self.client.get(pdf_url).status_code, 403)
        self.assertEqual(
            self.client.get(reverse("stock:receipt_pdf", args=[self.receipt_xml.pk])).status_code,
            403,
        )
