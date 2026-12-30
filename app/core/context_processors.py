from django.urls import reverse

from billing.models import (
    MeasurementLine,
    MeasurementLineHistory,
    MeasurementPeriod,
    PredefinedEnvironment,
)
from core.models import Project
from core.permissions import user_can_access_project
from rdo.models import DailyWorkLog
from stock.models import StockIssue, StockReceipt


def _resolve_active_project(match):
    kwargs = match.kwargs or {}
    if "project_id" in kwargs:
        return Project.objects.only("id", "name", "status").filter(pk=kwargs["project_id"]).first()

    if "measurement_id" in kwargs:
        period = (
            MeasurementPeriod.objects.select_related("project")
            .only("id", "project__id", "project__name", "project__status")
            .filter(pk=kwargs["measurement_id"])
            .first()
        )
        return period.project if period else None

    if "line_id" in kwargs:
        line = (
            MeasurementLine.objects.select_related("period__project")
            .only("id", "period__project__id", "period__project__name", "period__project__status")
            .filter(pk=kwargs["line_id"])
            .first()
        )
        return line.period.project if line else None

    if "history_id" in kwargs:
        history = (
            MeasurementLineHistory.objects.select_related("line__period__project")
            .only(
                "id",
                "line__period__project__id",
                "line__period__project__name",
                "line__period__project__status",
            )
            .filter(pk=kwargs["history_id"])
            .first()
        )
        return history.line.period.project if history else None

    if "environment_id" in kwargs:
        env = (
            PredefinedEnvironment.objects.select_related("project")
            .only("id", "project__id", "project__name", "project__status")
            .filter(pk=kwargs["environment_id"])
            .first()
        )
        return env.project if env else None

    if "daily_log_id" in kwargs:
        log = (
            DailyWorkLog.objects.select_related("project")
            .only("id", "project__id", "project__name", "project__status")
            .filter(pk=kwargs["daily_log_id"])
            .first()
        )
        return log.project if log else None

    if "receipt_id" in kwargs:
        receipt = (
            StockReceipt.objects.select_related("destination__project")
            .only(
                "id",
                "destination__project__id",
                "destination__project__name",
                "destination__project__status",
            )
            .filter(pk=kwargs["receipt_id"])
            .first()
        )
        return receipt.destination.project if receipt and receipt.destination else None

    if "issue_id" in kwargs:
        issue = (
            StockIssue.objects.select_related("location__project")
            .only(
                "id",
                "location__project__id",
                "location__project__name",
                "location__project__status",
            )
            .filter(pk=kwargs["issue_id"])
            .first()
        )
        return issue.location.project if issue and issue.location else None

    return None


def _resolve_project_section(namespace: str, url_name: str) -> str:
    if namespace == "rdo":
        if url_name == "work_order":
            return "work_order"
        return "rdo"

    if namespace == "stock":
        if url_name in ("project_receipts", "project_receipt_review", "receipts", "receipt_review"):
            return "receipts"
        if url_name in (
            "project_issues",
            "project_issue_create",
            "project_issue_detail",
            "project_measurement_issues",
            "issues",
            "issue_create",
            "issue_detail",
            "measurement_issues",
        ):
            return "issues"
        if url_name in ("project_price_history", "project_material_price_history"):
            return "price_history"
        return "stock"

    if namespace == "billing":
        if url_name == "project_detail":
            return "overview"
        if url_name.startswith("predefined_environment"):
            return "environments"
        if url_name.startswith("measurement") or url_name.startswith("line_"):
            return "measurements"

    return "overview"


def _build_breadcrumbs(namespace: str, url_name: str, nav_project, project_section: str) -> list[dict]:
    if url_name in ("home", "login", ""):
        return []

    crumbs = [{"label": "Início", "url": reverse("billing:home")}]

    if namespace == "solar":
        crumbs.append({"label": "Energia Solar", "url": None})
        return crumbs

    if url_name == "receivables":
        crumbs.append({"label": "Contas a Receber", "url": None})
        return crumbs

    if url_name == "project_list":
        crumbs.append({"label": "Obras", "url": None})
        return crumbs

    if nav_project is not None:
        crumbs.append({"label": "Obras", "url": reverse("billing:project_list")})
        project_url = reverse("billing:project_detail", args=[nav_project.pk])
        if url_name == "project_detail":
            crumbs.append({"label": nav_project.name, "url": None})
            return crumbs

        crumbs.append({"label": nav_project.name, "url": project_url})

        if project_section == "measurements":
            if url_name == "measurement_new":
                crumbs.append({"label": "Nova medição", "url": None})
            elif url_name == "measurement_detail":
                crumbs.append({"label": "Medição", "url": None})
            elif url_name in (
                "measurement_bulk_materials_add",
                "measurement_environment_materials_add",
                "measurement_rdo_import",
            ):
                labels = {
                    "measurement_bulk_materials_add": "Adicionar materiais em lote",
                    "measurement_environment_materials_add": "Aplicar ambiente predefinido",
                    "measurement_rdo_import": "Importar materiais do RDO",
                }
                crumbs.append({"label": "Medições", "url": f"{project_url}#medicoes"})
                crumbs.append({"label": labels[url_name], "url": None})
            elif url_name in ("line_edit", "line_delete", "line_history_edit"):
                labels = {
                    "line_edit": "Editar linha",
                    "line_delete": "Excluir linha",
                    "line_history_edit": "Editar histórico",
                }
                crumbs.append({"label": "Medições", "url": f"{project_url}#medicoes"})
                crumbs.append({"label": labels[url_name], "url": None})
            else:
                crumbs.append({"label": "Medições", "url": None})
            return crumbs

        if project_section == "environments":
            env_list_url = reverse("billing:predefined_environment_list", args=[nav_project.pk])
            if url_name == "predefined_environment_list":
                crumbs.append({"label": "Ambientes predefinidos", "url": None})
            else:
                crumbs.append({"label": "Ambientes predefinidos", "url": env_list_url})
                env_labels = {
                    "predefined_environment_create": "Novo ambiente",
                    "predefined_environment_detail": "Detalhes do ambiente",
                    "predefined_environment_edit": "Editar ambiente",
                }
                crumbs.append({"label": env_labels.get(url_name, "Ambiente"), "url": None})
            return crumbs

        if project_section == "rdo":
            rdo_list_url = reverse("rdo:project_rdo_list", args=[nav_project.pk])
            if url_name == "project_rdo_list":
                crumbs.append({"label": "Diário de Obras (RDO)", "url": None})
            else:
                crumbs.append({"label": "Diário de Obras (RDO)", "url": rdo_list_url})
                crumbs.append(
                    {
                        "label": "Novo diário" if url_name == "daily_log_new" else "Diário do dia",
                        "url": None,
                    }
                )
            return crumbs

        if project_section == "work_order":
            crumbs.append({"label": "Livro de Ordem", "url": None})
            return crumbs

        if namespace == "stock":
            stock_url = reverse("stock:project_stock", args=[nav_project.pk])
            if url_name == "project_stock":
                crumbs.append({"label": "Estoque da obra", "url": None})
                return crumbs
            crumbs.append({"label": "Estoque da obra", "url": stock_url})
            if url_name in ("project_receipts", "receipts"):
                crumbs.append({"label": "Recebimentos e NF-e", "url": None})
            elif url_name in ("project_receipt_review", "receipt_review"):
                crumbs.append(
                    {
                        "label": "Recebimentos e NF-e",
                        "url": reverse("stock:project_receipts", args=[nav_project.pk]),
                    }
                )
                crumbs.append({"label": "Conferência / Comprovante", "url": None})
            elif url_name in ("project_issues", "issues"):
                crumbs.append({"label": "Saídas por aplicação", "url": None})
            elif url_name in ("project_issue_create", "issue_create"):
                crumbs.append(
                    {
                        "label": "Saídas por aplicação",
                        "url": reverse("stock:project_issues", args=[nav_project.pk]),
                    }
                )
                crumbs.append({"label": "Nova saída", "url": None})
            elif url_name in ("project_issue_detail", "issue_detail"):
                crumbs.append(
                    {
                        "label": "Saídas por aplicação",
                        "url": reverse("stock:project_issues", args=[nav_project.pk]),
                    }
                )
                crumbs.append({"label": "Detalhes da saída", "url": None})
            elif url_name in ("project_measurement_issues", "measurement_issues"):
                crumbs.append({"label": "Vínculo de saídas na medição", "url": None})
            elif url_name == "project_price_history":
                crumbs.append({"label": "Histórico de preços", "url": None})
            elif url_name == "project_material_price_history":
                crumbs.append(
                    {
                        "label": "Histórico de preços",
                        "url": reverse("stock:project_price_history", args=[nav_project.pk]),
                    }
                )
                crumbs.append({"label": "Material", "url": None})
            elif url_name == "project_stock_balances":
                crumbs.append({"label": "Saldo por almoxarifado", "url": None})
            elif url_name == "project_stock_report":
                crumbs.append({"label": "Relatório de Estoque", "url": None})
            return crumbs

    if namespace == "stock":
        reports_url = reverse("stock:reports_home")
        if url_name == "reports_home":
            crumbs.append({"label": "Estoque", "url": None})
        else:
            crumbs.append({"label": "Estoque", "url": reports_url})
            stock_labels = {
                "report_by_project": "Estoque por obra",
                "report_by_location": "Saldos de estoque",
                "report_by_material": "Saldos de estoque",
                "report_matrix": "Matriz de saldos",
                "report_movements": "Extrato de movimentações",
                "report_price_history": "Histórico de preços",
                "report_material_price_history": "Histórico do material",
                "receipts": "Recebimentos e NF-e",
                "receipt_review": "Conferência de recebimento",
                "issues": "Saídas por aplicação",
                "issue_create": "Nova saída",
                "issue_detail": "Detalhes da saída",
            }
            if url_name == "report_material_price_history":
                crumbs.append(
                    {"label": "Histórico de preços", "url": reverse("stock:report_price_history")}
                )
                crumbs.append({"label": "Material", "url": None})
            else:
                crumbs.append({"label": stock_labels.get(url_name, "Detalhes"), "url": None})
        return crumbs

    return crumbs


def obrasys_navigation(request):
    default_ctx = {
        "nav_section": "",
        "nav_project": None,
        "nav_project_section": "",
        "nav_breadcrumbs": [],
    }
    match = getattr(request, "resolver_match", None)
    if match is None:
        return default_ctx

    namespace = match.namespace or ""
    url_name = match.url_name or ""

    if namespace == "admin" or url_name in ("login", "logout") or request.path.startswith("/api/"):
        return default_ctx

    nav_section = "home"
    if url_name == "home":
        nav_section = "home"
    elif url_name == "receivables":
        nav_section = "receivables"
    elif namespace == "solar":
        nav_section = "solar"
    elif namespace == "stock" and not url_name.startswith("project_") and url_name != "measurement_issues":
        nav_section = "stock"
    else:
        nav_section = "projects"

    nav_project = None
    user = getattr(request, "user", None)
    if user and user.is_authenticated and user.is_active:
        candidate = _resolve_active_project(match)
        if candidate is not None and user_can_access_project(user, candidate.pk):
            nav_project = candidate
            nav_section = "projects"

    nav_project_section = (
        _resolve_project_section(namespace, url_name) if nav_project is not None else ""
    )
    nav_breadcrumbs = _build_breadcrumbs(namespace, url_name, nav_project, nav_project_section)

    return {
        "nav_section": nav_section,
        "nav_project": nav_project,
        "nav_project_section": nav_project_section,
        "nav_breadcrumbs": nav_breadcrumbs,
    }
