from datetime import date
from decimal import Decimal
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from core.models import Client, Project, ProjectLocation
from exports.models import ExportStatus
from rdo.models import (
    DailyWorkActivityEntry,
    DailyWorkLog,
    DailyWorkMaterialEntry,
    DailyWorkTeamEntry,
)
from rdo.services.rdo_export import DAILY_LOG_SHEET, WORK_ORDER_SHEET, generate_rdo_xlsx


class RdoIntegrityRegressionTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.user = user_model.objects.create_superuser(
            username="rdo-int-super",
            password="secret123",
            email="rdo-int@example.com",
        )
        self.client.force_login(self.user)

        self.client_obj = Client.objects.create(name="Cliente RDO Int")
        self.project = Project.objects.create(name="Obra RDO Int", client=self.client_obj)
        self.other_project = Project.objects.create(name="Obra Outra RDO", client=self.client_obj)
        self.location = ProjectLocation.objects.create(project=self.project, code="101", name="Apto 101")
        self.other_location = ProjectLocation.objects.create(project=self.other_project, code="999", name="Outro 999")
        self.daily_log = DailyWorkLog.objects.create(
            project=self.project,
            log_date=date(2026, 5, 15),
            responsible_name="Engenheiro",
        )

    def test_activity_entry_validates_project_location_and_unattached_clean_is_safe(self):
        with self.assertRaises(ValidationError):
            DailyWorkActivityEntry.objects.create(
                daily_log=self.daily_log,
                description="Atividade outro projeto",
                location=self.other_location,
            )

        # Calling clean() before daily_log is attached must not raise RelatedObjectDoesNotExist.
        DailyWorkTeamEntry(team_name="Equipe A", worker_count=2, activity_description="Teste").clean()
        DailyWorkActivityEntry(description="Atividade").clean()
        DailyWorkMaterialEntry(quantity=Decimal("1.000"), description_snapshot="Cabo").clean()

    def test_rdo_export_stores_relative_file_path_and_escapes_formulas(self):
        DailyWorkActivityEntry.objects.create(
            daily_log=self.daily_log,
            description="=1+1 formula",
            location=self.location,
        )
        DailyWorkTeamEntry.objects.create(
            daily_log=self.daily_log,
            team_name="+Equipe Perigosa",
            worker_count=3,
            location=self.location,
            activity_description="@exec",
        )

        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_path = Path(tmp_dir)
            tpl_path = tmp_path / "modelo-rdo.xlsx"
            wb = Workbook()
            ws1 = wb.active
            ws1.title = WORK_ORDER_SHEET
            wb.create_sheet(DAILY_LOG_SHEET)
            wb.save(tpl_path)
            wb.close()

            exports_dir = tmp_path / "exports"
            with (
                patch("rdo.services.rdo_export.get_template_path", return_value=tpl_path),
                patch("rdo.services.rdo_export.get_exports_dir", return_value=exports_dir),
            ):
                export_record, output_path = generate_rdo_xlsx(self.daily_log.id)

            self.assertEqual(export_record.status, ExportStatus.OK)
            self.assertFalse(Path(export_record.file_path).is_absolute())
            self.assertEqual(exports_dir / export_record.file_path, Path(output_path))

            out_wb = load_workbook(output_path)
            try:
                ws = out_wb[DAILY_LOG_SHEET]
                all_values = [cell.value for row in ws.iter_rows() for cell in row]
                self.assertIn("'=1+1 formula", all_values)
                self.assertIn("'+Equipe Perigosa", all_values)
                self.assertIn("'@exec", all_values)
            finally:
                out_wb.close()

    def test_rdo_detail_template_preserves_custom_unit_snapshot_on_load(self):
        response = self.client.get(reverse("rdo:daily_log_detail", args=[self.daily_log.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "refreshMaterialUnit(select, true);")
        self.assertContains(response, "if (preserveExisting && unitInput.value && !mappedUnit)")
