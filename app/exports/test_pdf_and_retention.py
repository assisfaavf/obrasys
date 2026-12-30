import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from billing.models import (
    MeasurementLine,
    MeasurementLineKind,
    MeasurementPeriod,
    MeasurementSettlement,
    SettlementMethod,
    WorkflowStatus,
)
from billing.services.measurement_calc import finalize_period
from billing.services.measurement_lines import add_or_merge_contracted_line
from billing.services.workflow import transition_measurement_status
from catalog.models import BudgetItem, Discipline, Unit
from core.models import Client, Project, ProjectLocation
from core.rbac import ROLE_WAREHOUSE, seed_rbac_groups
from exports.models import ExportStatus, ExportType, MeasurementExport
from exports.services.pdf_boletim import _build_period_data, generate_pdf_boletim
from exports.services.retention import cleanup_old_exports, get_sienge_master_status

User = get_user_model()


class BoletimPdfSiengeDecouplingAndRetentionTests(TestCase):
    def setUp(self):
        seed_rbac_groups()
        self.admin = User.objects.create_superuser(
            username="exp_admin",
            email="exp_admin@example.com",
            password="secret",
        )
        self.client_obj = Client.objects.create(name="Cliente Exports", document="44333222000111")
        self.project = Project.objects.create(client=self.client_obj, name="Obra PDF Sienge")
        self.unit_m = Unit.objects.create(code="m", name="Metro")
        self.discipline = Discipline.objects.create(name="Eletrica")
        self.loc_a = ProjectLocation.objects.create(project=self.project, code="T-A", name="Torre A", order_index=1)
        self.loc_b = ProjectLocation.objects.create(project=self.project, code="T-B", name="Torre B", order_index=2)

        self.item = BudgetItem.objects.create(
            project=self.project,
            discipline=self.discipline,
            eap_code="01.01",
            description="Cabo flexivel 4mm",
            unit=self.unit_m,
            qty_contracted=Decimal("100.000"),
            pu_material=Decimal("10.0000"),
            pu_labor=Decimal("5.0000"),
        )

    def _create_period_with_lines(self, number: int, qty_a: Decimal, qty_b: Decimal | None = None, excess_just: str = ""):
        period = MeasurementPeriod.objects.create(
            project=self.project,
            number=number,
            ref_month=date(2026, 4 + number - 1, 1),
            start_date=date(2026, 4 + number - 1, 1),
            end_date=date(2026, 4 + number - 1, 28),
            due_date=date(2026, 5 + number - 1, 10),
        )
        add_or_merge_contracted_line(
            period=period,
            item=self.item,
            location=self.loc_a,
            qty_period=qty_a,
            application_date=date(2026, 4 + number - 1, 10),
            application_reference="Apt 101",
            excess_justification=excess_just,
            created_by=self.admin,
        )
        if qty_b is not None:
            add_or_merge_contracted_line(
                period=period,
                item=self.item,
                location=self.loc_b,
                qty_period=qty_b,
                application_date=date(2026, 4 + number - 1, 12),
                application_reference="Apt 202",
                excess_justification=excess_just,
                created_by=self.admin,
            )
        return period

    def test_pdf_boletim_data_handles_multi_location_excess_and_generation(self):
        period = self._create_period_with_lines(
            1,
            qty_a=Decimal("70.000"),
            qty_b=Decimal("50.000"),  # 70 + 50 = 120 > 100 contracted (30 effective + 20 excess on loc_b)
            excess_just="Circuito adicional aprovado",
        )
        # Blocked in DRAFT
        with tempfile.TemporaryDirectory() as tmp_exports:
            with patch("exports.services.pdf_boletim.get_exports_dir", return_value=Path(tmp_exports)):
                rec_draft, path_draft = generate_pdf_boletim(period.id, created_by=self.admin)
                self.assertEqual(rec_draft.status, ExportStatus.ERROR)
                self.assertIsNone(path_draft)
                self.assertEqual(rec_draft.created_by, self.admin)

        period = finalize_period(period.id, self.admin)
        MeasurementSettlement.objects.create(
            period=period,
            event_date=date(2026, 4, 25),
            amount=Decimal("500.00"),
            method=SettlementMethod.PIX,
        )

        data = _build_period_data(period)
        # Itens contratados consolidados por item da EAP (sem colunas Local e Observacao/Justif.)
        self.assertEqual(len(data["contracted_rows"]), 1)
        self.assertEqual(len(data["contracted_rows"][0]), 9)
        self.assertEqual(data["contracted_rows"][0][0], "01.01")
        self.assertEqual(data["contracted_rows"][0][2], "100,000")
        self.assertEqual(data["contracted_rows"][0][4], "100,000")
        self.assertEqual(data["contracted_rows"][0][8], "R$ 1.500,00")
        # Excedentes mantem Justificativa e nao exibe Local (20 excess * R$ 15,00 = R$ 300,00)
        self.assertEqual(len(data["excedentes_rows"]), 1)
        self.assertEqual(len(data["excedentes_rows"][0]), 6)
        self.assertEqual(data["excedentes_rows"][0][3], "20,000")
        self.assertEqual(data["excedentes_rows"][0][4], "R$ 300,00")
        self.assertEqual(data["excedentes_rows"][0][5], "Circuito adicional aprovado")
        self.assertEqual(data["paid"], Decimal("500.00"))
        self.assertEqual(data["total_due"], Decimal("1800.00"))
        self.assertEqual(data["balance_due"], Decimal("1300.00"))

        def fake_convert_docx_to_pdf(docx_path: Path, outdir: Path, *, timeout=None) -> Path:
            from docx import Document
            from docx.enum.text import WD_ALIGN_PARAGRAPH
            from docx.oxml.ns import qn

            self.assertTrue(docx_path.is_file())
            self.assertIsNotNone(timeout)
            doc = Document(str(docx_path))
            self.assertEqual(doc.styles["Normal"].font.name, "Liberation Sans")
            header_paras = doc.sections[0].header.paragraphs
            header_text = "\n".join(p.text for p in header_paras)
            self.assertIn("RUA CONSELHEIRO RODRIGUES JUNIOR, 359, CENTRO - SOBRAL - CE.", header_text)
            self.assertIn("FONE: (88) 988021038 - EMAIL: spateeng@gmail.com", header_text)
            self.assertIn("C.G.C.: 23.471.824/0001 - 45", header_text)
            self.assertIn("C.G.F. : 06.853.399 - 3", header_text)
            self.assertIn("F A ALVES VASCONCELOS LTDA.", header_text)
            self.assertEqual(header_paras[1].alignment, WD_ALIGN_PARAGRAPH.CENTER)
            for table in doc.tables:
                headers = [c.text for c in table.rows[0].cells]
                self.assertNotIn("Local", headers)
            contracted_headers = [c.text for c in doc.tables[0].rows[0].cells]
            self.assertNotIn("Observação / Justif.", contracted_headers)
            excedentes_headers = [c.text for c in doc.tables[1].rows[0].cells]
            self.assertIn("Justificativa", excedentes_headers)
            sig_table = doc.tables[-1]
            self.assertEqual(sig_table.rows[0].cells[0].text, f"Responsável — {self.client_obj.name}")
            self.assertEqual(sig_table.rows[0].cells[1].text, "Responsável — F A ALVES VASCONCELOS LTDA.")
            self.assertIn("Assinatura", sig_table.rows[1].cells[0].text)
            self.assertNotIn("Carimbo", sig_table.rows[1].cells[0].text)
            sig_tr_height = sig_table.rows[1]._tr.find(".//" + qn("w:trHeight"))
            self.assertIsNotNone(sig_tr_height)
            self.assertGreaterEqual(int(sig_tr_height.get(qn("w:val"))), 2400)
            body_text = "\n".join(p.text for p in doc.paragraphs)
            self.assertIn("__________________, _____ de ___________________ de _____", body_text)
            self.assertEqual(doc.paragraphs[-1].alignment, WD_ALIGN_PARAGRAPH.RIGHT)

            pdf_file = outdir / f"{docx_path.stem}.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\n%Obrasys test boletim\n%%EOF\n")
            return pdf_file

        with tempfile.TemporaryDirectory() as tmp_exports:
            with (
                patch("exports.services.pdf_boletim.get_exports_dir", return_value=Path(tmp_exports)),
                patch("exports.services.pdf_boletim.convert_docx_to_pdf", side_effect=fake_convert_docx_to_pdf),
            ):
                rec_ok, pdf_path = generate_pdf_boletim(period.id, layout="landscape", created_by=self.admin)
                self.assertEqual(rec_ok.status, ExportStatus.OK)
                self.assertEqual(rec_ok.export_type, ExportType.PDF_TIMBRADO)
                self.assertEqual(rec_ok.created_by, self.admin)
                self.assertIsNotNone(pdf_path)
                self.assertTrue(pdf_path.is_file())
                self.assertTrue(pdf_path.read_bytes().startswith(b"%PDF-"))

                # HTTP download view (POST only + RBAC)
                self.client.force_login(self.admin)
                pdf_url = reverse("billing:measurement_export_pdf", args=[period.id])
                self.assertEqual(self.client.get(pdf_url).status_code, 405)

                resp = self.client.post(pdf_url, {"layout": "portrait"})
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp["Content-Type"], "application/pdf")
                self.assertIn("attachment;", resp["Content-Disposition"])
                self.assertTrue(b"".join(resp.streaming_content).startswith(b"%PDF-"))
                for closer in getattr(resp, "_resource_closers", []):
                    closer()

        # Almoxarife blocked (403)
        warehouse_user = User.objects.create_user(
            username="alm_pdf",
            email="alm_pdf@example.com",
            password="secret",
            is_staff=True,
        )
        warehouse_user.groups.add(Group.objects.get(name=ROLE_WAREHOUSE))
        self.client.force_login(warehouse_user)
        self.assertEqual(self.client.post(reverse("billing:measurement_export_pdf", args=[period.id])).status_code, 403)

    def test_finalize_is_decoupled_from_sienge_master_and_status_indicator_tracks_staleness(self):
        self.client.force_login(self.admin)
        proj_url = reverse("billing:project_detail", args=[self.project.id])

        # Before any finalized period -> NO_DATA
        self.assertEqual(get_sienge_master_status(self.project.id)["status"], "NO_DATA")

        # Create DRAFT period 1 and finalize via view -> generate_sienge_master MUST NOT be called!
        p1 = self._create_period_with_lines(1, qty_a=Decimal("10.000"))
        meas_url = reverse("billing:measurement_detail", args=[p1.id])
        self.assertNotContains(self.client.get(meas_url), reverse("billing:measurement_export_pdf", args=[p1.id]))

        fake_snapshot = MeasurementExport(status=ExportStatus.OK, export_type=ExportType.SIENGE_SNAPSHOT)
        with (
            patch("billing.views.generate_sienge_snapshot", return_value=(fake_snapshot, None)) as mock_snap,
            patch("billing.views.generate_sienge_master") as mock_master,
        ):
            resp = self.client.post(meas_url, {"action": "finalize"}, follow=True)
        self.assertEqual(resp.status_code, 200)
        mock_snap.assert_called_once()
        mock_master.assert_not_called()
        p1.refresh_from_db()
        self.assertEqual(p1.workflow_status, WorkflowStatus.FINALIZED)

        # Now finalized measurement shows Gerar Boletim PDF button
        self.assertContains(self.client.get(meas_url), reverse("billing:measurement_export_pdf", args=[p1.id]))

        # Project detail shows NOT_GENERATED (stale)
        status_not_gen = get_sienge_master_status(self.project.id)
        self.assertEqual(status_not_gen["status"], "NOT_GENERATED")
        self.assertTrue(status_not_gen["is_stale"])
        self.assertContains(self.client.get(proj_url), "Sienge Mestre ainda nao gerado")

        # Record an OK Sienge Master export -> UP_TO_DATE
        master_export = MeasurementExport.objects.create(
            project=self.project,
            export_type=ExportType.SIENGE_MASTER,
            file_path=f"{self.project.id}/Mestre_obra.xlsx",
            status=ExportStatus.OK,
            created_by=self.admin,
        )
        # Ensure master_export.created_at is strictly after p1.finalized_at
        later = timezone.now() + timedelta(seconds=5)
        MeasurementExport.objects.filter(pk=master_export.pk).update(created_at=later)

        status_up = get_sienge_master_status(self.project.id)
        self.assertEqual(status_up["status"], "UP_TO_DATE")
        self.assertFalse(status_up["is_stale"])
        self.assertContains(self.client.get(proj_url), "Sienge Mestre atualizado")

        # Another workflow transition after master_export -> STALE
        MeasurementExport.objects.filter(pk=master_export.pk).update(
            created_at=timezone.now() - timedelta(minutes=10)
        )
        transition_measurement_status(p1, WorkflowStatus.SENT, user=self.admin, note="Enviado")
        status_stale = get_sienge_master_status(self.project.id)
        self.assertEqual(status_stale["status"], "STALE")
        self.assertTrue(status_stale["is_stale"])
        self.assertContains(self.client.get(proj_url), "Sienge Mestre desatualizado")

    def test_cleanup_old_exports_retention_policy_and_management_command(self):
        now = timezone.now()
        old_ts = (now - timedelta(days=45)).timestamp()
        recent_ts = (now - timedelta(days=5)).timestamp()

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            proj_dir = root / str(self.project.id)
            proj_dir.mkdir(parents=True, exist_ok=True)
            empty_dir = root / "999"
            empty_dir.mkdir(parents=True, exist_ok=True)

            # 1) Oldest superseded export (should be deleted when keep=1)
            f_old_superseded = proj_dir / "old_boletim.xlsx"
            f_old_superseded.write_bytes(b"old-data")
            os.utime(f_old_superseded, (old_ts, old_ts))
            e_old = MeasurementExport.objects.create(
                project=self.project,
                export_type=ExportType.XLSX_BOLETIM,
                file_path=f"{self.project.id}/old_boletim.xlsx",
                status=ExportStatus.OK,
            )
            MeasurementExport.objects.filter(pk=e_old.pk).update(created_at=now - timedelta(days=45))

            # 2) Latest OK export (old on disk, MUST be preserved by keep_latest_per_scope=1)
            f_latest = proj_dir / "latest_boletim.xlsx"
            f_latest.write_bytes(b"latest-data")
            os.utime(f_latest, (old_ts, old_ts))
            e_latest = MeasurementExport.objects.create(
                project=self.project,
                export_type=ExportType.XLSX_BOLETIM,
                file_path=f"{self.project.id}/latest_boletim.xlsx",
                status=ExportStatus.OK,
            )
            MeasurementExport.objects.filter(pk=e_latest.pk).update(created_at=now - timedelta(days=40))

            # 3) Recent orphan file (MUST be preserved because newer than 30 days)
            f_recent = proj_dir / "recent_orphan.pdf"
            f_recent.write_bytes(b"recent-data")
            os.utime(f_recent, (recent_ts, recent_ts))

            # 4) Old orphan file in subdir (should be deleted + subdir pruned)
            f_old_orphan = empty_dir / "stale_orphan.pdf"
            f_old_orphan.write_bytes(b"orphan-data")
            os.utime(f_old_orphan, (old_ts, old_ts))

            # Dry run reports 2 files without deleting anything
            dry_result = cleanup_old_exports(
                max_age_days=30,
                keep_latest_per_scope=1,
                dry_run=True,
                exports_dir=root,
                reference_time=now,
            )
            self.assertEqual(dry_result["deleted_count"], 2)
            self.assertTrue(f_old_superseded.exists())
            self.assertTrue(f_old_orphan.exists())

            # Real run deletes only the 2 old non-preserved files and prunes empty_dir
            real_result = cleanup_old_exports(
                max_age_days=30,
                keep_latest_per_scope=1,
                dry_run=False,
                exports_dir=root,
                reference_time=now,
            )
            self.assertEqual(real_result["deleted_count"], 2)
            self.assertEqual(real_result["preserved_count"], 2)
            self.assertFalse(f_old_superseded.exists())
            self.assertFalse(f_old_orphan.exists())
            self.assertFalse(empty_dir.exists())
            self.assertTrue(f_latest.exists())
            self.assertTrue(f_recent.exists())
            self.assertTrue(root.exists())

            # Management command smoke test
            out = StringIO()
            with patch("exports.services.retention.get_exports_dir", return_value=root):
                call_command("cleanup_exports", "--days", "30", "--keep", "1", "--dry-run", stdout=out)
            self.assertIn("Limpeza de exports concluida", out.getvalue())
