from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from core.models import Client, Project
from rdo.models import DailyWorkLog


class UiRdoAndSolarTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser(username="admin_ui4", password="x")
        cls.client_obj = Client.objects.create(name="Cliente UI-4")
        cls.project = Project.objects.create(name="Obra UI-4", client=cls.client_obj)
        cls.log = DailyWorkLog.objects.create(
            project=cls.project,
            log_date=date(2026, 12, 22),
            responsible_name="Eng. Campo",
        )

    def setUp(self):
        self.client.force_login(self.admin)

    def test_rdo_list_detail_new_and_work_order_render_field_friendly_ui(self):
        list_resp = self.client.get(reverse("rdo:project_rdo_list", args=[self.project.pk]))
        self.assertEqual(list_resp.status_code, 200)
        self.assertContains(list_resp, "page-header")
        self.assertContains(list_resp, "stock-data-table")
        self.assertContains(list_resp, "0 equipe(s)")

        new_resp = self.client.get(reverse("rdo:daily_log_new", args=[self.project.pk]))
        self.assertEqual(new_resp.status_code, 200)
        self.assertContains(new_resp, "rdo-general-grid")

        detail_resp = self.client.get(reverse("rdo:daily_log_detail", args=[self.log.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, "rdo-general-grid")
        self.assertContains(detail_resp, "rdo-formset-table", count=4)
        self.assertContains(detail_resp, "table-scroll", count=4)
        self.assertContains(detail_resp, "icon-btn danger")
        self.assertContains(detail_resp, "sticky-actions")

        wo_resp = self.client.get(reverse("rdo:work_order", args=[self.project.pk]))
        self.assertEqual(wo_resp.status_code, 200)
        self.assertContains(wo_resp, "rdo-general-grid")
        self.assertContains(wo_resp, "sticky-actions")

    def test_solar_proposal_renders_clean_header_and_sticky_actions_without_duplicate_back(self):
        resp = self.client.get(reverse("solar:proposal"))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, "page-header")
        self.assertContains(resp, "sticky-actions")
        self.assertNotContains(resp, "Voltar ao Painel de Operações")
