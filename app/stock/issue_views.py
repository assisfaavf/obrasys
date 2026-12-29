from uuid import uuid4

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.db.models import Exists, OuterRef
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from billing.models import MeasurementLineHistory, MeasurementPeriod, WorkflowStatus
from core.models import Project
from core.permissions import ensure_project_access, filter_projects_for_user
from stock.issue_forms import (
    IssueAllocationForm, IssueConfirmationForm, IssueFromMeasurementForm, IssueHeaderForm, IssueItemFormSet,
    IssueReturnForm, WithdrawalApplicationForm, available_issue_items, compatible_issue_items, legacy_issue_movements,
)
from stock.issues import (
    adopt_legacy_issue, allocate_issue_item, confirm_issue, create_issue, issue_item_totals, issue_locations, measure_withdrawal_item,
    return_issue_item, unlink_issue_allocation,
)
from stock.models import MeasurementStockPosting, ProjectStockSettings, StockIssue, StockIssueAllocation
from stock.project_routes import stock_url


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
def issues_view(request, project_id=None):
    project = get_object_or_404(Project, pk=project_id) if project_id is not None else None
    if project is not None:
        ensure_project_access(request.user, project)
    withdrawal = project is not None and request.GET.get("retirada") == "1"
    pending_only = withdrawal and request.GET.get("status") == "pendente"
    locations = filter_projects_for_user(
        issue_locations(withdrawal=withdrawal).select_related("project"),
        request.user,
        "project_id",
    )
    issues = filter_projects_for_user(
        StockIssue.objects.filter(is_withdrawal=withdrawal).select_related("location__project", "project_location", "discipline"),
        request.user,
        "location__project_id",
    )
    if project:
        locations = locations.filter(project=project)
        issues = issues.filter(location__project=project)
    if withdrawal:
        issues = issues.annotate(awaiting_application=Exists(available_issue_items(project).filter(issue_id=OuterRef("pk"))))
        if pending_only:
            issues = issues.filter(awaiting_application=True)
    return render(request, "stock/issues/index.html", {
        "locations": locations, "issues": issues[:100], "project_id": project_id,
        "withdrawal": withdrawal, "pending_only": pending_only,
    })


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_http_methods(["GET", "POST"])
def issue_create_view(request, location_id, project_id=None):
    withdrawal = project_id is not None and request.GET.get("retirada") == "1"
    locations = issue_locations(withdrawal=withdrawal).select_related("project")
    if project_id is not None:
        locations = locations.filter(project_id=project_id)
    location = get_object_or_404(locations, pk=location_id)
    ensure_project_access(request.user, location.project_id)
    history = None
    if "history" in request.GET and not withdrawal:
        if not request.user.has_perm("billing.change_measurementperiod"):
            raise PermissionDenied()
        history_id = request.GET["history"]
        if not history_id.isdecimal():
            raise PermissionDenied()
        history = get_object_or_404(
            MeasurementLineHistory.objects.select_related("line__period", "line__location", "line__item"),
            pk=history_id, line__period__project=location.project, line__period__workflow_status=WorkflowStatus.DRAFT,
            is_generated_additional_entry=False,
        )
    data = request.POST if request.method == "POST" else None
    header = IssueHeaderForm(data, location=location, user=request.user, history=history, request_id=uuid4(), withdrawal=withdrawal)
    formset = IssueItemFormSet(data, form_kwargs={"location": location})
    if header.is_valid() and formset.is_valid():
        details = header.cleaned_data.copy()
        request_id = details.pop("request_id")
        lines = [(row["material"], row["requested_quantity"]) for row in formset.cleaned_data if row]
        try:
            issue = create_issue(request_id=request_id, location=location, header=details, lines=lines,
                                 user=request.user, history_id=history.pk if history else None, withdrawal=withdrawal)
        except ValidationError as exc:
            header.add_error(None, exc)
        else:
            return redirect(stock_url(project_id, "issue_detail", issue.pk))
    return render(request, "stock/issues/create.html", {
        "header": header, "formset": formset, "location": location, "history": history,
        "existing_items": compatible_issue_items(history)[:20] if history else (),
        "issues_url": stock_url(project_id, "issues") + ("?retirada=1" if withdrawal else ""),
        "withdrawal": withdrawal,
        "measurement_url": stock_url(project_id, "measurement_issues", history.line.period_id) if history else "",
    })


@staff_member_required(login_url="login")
@permission_required("stock.add_stockmovement", raise_exception=True)
@require_http_methods(["GET", "POST"])
def issue_detail_view(request, issue_id, project_id=None):
    issues = StockIssue.objects.select_related("location__project", "project_location", "environment", "discipline", "source_history__line")
    if project_id is not None:
        issues = issues.filter(location__project_id=project_id)
    issue = get_object_or_404(issues, pk=issue_id)
    ensure_project_access(request.user, issue.location.project_id)
    items = list(issue.items.select_related("material", "unit", "movement"))
    action = request.POST.get("action")
    can_measure = issue.is_withdrawal and issue.confirmed_at and request.user.has_perm("billing.change_measurementperiod")
    application_form = None
    applying_item = None
    form = IssueConfirmationForm(request.POST if action == "confirm" else None, issue=issue, items=items)
    if action == "confirm" and issue.confirmed_at:
        return redirect(stock_url(project_id, "issue_detail", issue.pk))
    if action == "confirm" and form.is_valid():
        if issue.source_history_id and not request.user.has_perm("billing.change_measurementperiod"):
            raise PermissionDenied()
        try:
            confirm_issue(issue.pk, form.quantities(), request.user, measured_quantity=form.cleaned_data.get("measured_quantity"),
                          reason=form.cleaned_data.get("reason", ""))
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Retirada confirmada no estoque." if issue.is_withdrawal else "Saída confirmada no estoque.")
            return redirect(stock_url(project_id, "issue_detail", issue.pk))
    if action == "measure":
        item_id = request.POST.get("item", "")
        if not can_measure or not item_id.isdecimal():
            raise PermissionDenied()
        applying_item = get_object_or_404(issue.items, pk=item_id)
        application_form = WithdrawalApplicationForm(request.POST, issue=issue, prefix=f"apply-{applying_item.pk}")
        if application_form.is_valid():
            try:
                measure_withdrawal_item(applying_item.pk, user=request.user, **application_form.cleaned_data)
            except ValidationError as exc:
                application_form.add_error(None, exc)
            else:
                messages.success(request, "Aplicação conferida e vinculada à medição.")
                return redirect(stock_url(project_id, "issue_detail", issue.pk))
    if action == "return" and issue.confirmed_at:
        item_id = request.POST.get("item", "")
        if not item_id.isdecimal():
            raise PermissionDenied()
        item = get_object_or_404(issue.items, pk=item_id)
        return_form = IssueReturnForm(request.POST, prefix=f"return-{item.pk}")
        if return_form.is_valid():
            try:
                return_issue_item(item.pk, user=request.user, **return_form.cleaned_data)
            except ValidationError as exc:
                messages.error(request, " ".join(exc.messages))
            else:
                messages.success(request, "Devolução registrada.")
        else:
            messages.error(request, "Informe uma quantidade e o motivo da devolução.")
        return redirect(stock_url(project_id, "issue_detail", issue.pk))

    rows = []
    if issue.confirmed_at:
        for item in items:
            returned, allocated, available = issue_item_totals(item)
            item_application_form = None
            if applying_item == item:
                item_application_form = application_form
            elif can_measure and available > 0:
                item_application_form = WithdrawalApplicationForm(
                    issue=issue, prefix=f"apply-{item.pk}", initial={"request_id": uuid4()},
                )
            rows.append({
                "item": item, "returned": returned, "allocated": allocated, "available": available,
                "application_form": item_application_form,
                "return_form": IssueReturnForm(prefix=f"return-{item.pk}", initial={"request_id": uuid4()}) if available > 0 else None,
            })
    applications = []
    if issue.is_withdrawal and request.user.has_perm("billing.change_measurementperiod"):
        allocations = StockIssueAllocation.objects.filter(item__issue=issue).select_related(
            "item__material", "item__unit", "history__line__location", "history__line__period",
        ).order_by("history__application_date", "pk")
        applications = [
            (allocation, stock_url(project_id, "measurement_issues", allocation.history.line.period_id))
            for allocation in allocations
        ]
    return render(request, "stock/issues/detail.html", {
        "issue": issue, "rows": rows, "form": form,
        "applications": applications,
        "issues_url": stock_url(project_id, "issues") + ("?retirada=1" if issue.is_withdrawal else ""),
        "measurement_url": stock_url(project_id, "measurement_issues", issue.source_history.line.period_id) if issue.source_history else "",
    })


@staff_member_required(login_url="login")
@permission_required(("stock.add_stockmovement", "billing.change_measurementperiod"), raise_exception=True)
@require_http_methods(["GET", "POST"])
def measurement_issues_view(request, measurement_id, project_id=None):
    periods = MeasurementPeriod.objects.select_related("project")
    if project_id is not None:
        periods = periods.filter(project_id=project_id)
    period = get_object_or_404(periods, pk=measurement_id)
    ensure_project_access(request.user, period.project_id)
    automatic = ProjectStockSettings.objects.filter(project=period.project).exists()
    is_draft = period.workflow_status == WorkflowStatus.DRAFT
    action = request.POST.get("action")
    if action and not is_draft:
        raise PermissionDenied()
    create_form = IssueFromMeasurementForm(
        request.GET if request.GET.get("action") == "create" and is_draft and not automatic else None, period=period,
    )
    if create_form.is_valid():
        url = stock_url(project_id, "issue_create", create_form.cleaned_data["location"].pk)
        return redirect(f"{url}?history={create_form.cleaned_data['history'].pk}")
    link_form = IssueAllocationForm(
        request.POST if action == "link" else None, period=period,
        initial={"history": request.GET.get("history"), "item": request.GET.get("item")},
    )
    legacy_form = IssueAllocationForm(request.POST if action == "legacy" else None, period=period, legacy=True)
    form, service = (legacy_form, adopt_legacy_issue) if action == "legacy" else (link_form, allocate_issue_item)
    if action in {"link", "legacy"} and form.is_valid():
        values = form.cleaned_data
        try:
            service(values["item"].pk, values["history"].pk, values["quantity"], values["measured_quantity"],
                    values["reason"], request.user)
        except ValidationError as exc:
            form.add_error(None, exc)
        else:
            messages.success(request, "Saída vinculada ao histórico da medição.")
            return redirect(stock_url(project_id, "measurement_issues", period.pk))
    if action == "unlink":
        allocation_id = request.POST.get("allocation", "")
        if not allocation_id.isdecimal():
            raise PermissionDenied()
        allocation = get_object_or_404(StockIssueAllocation, pk=allocation_id, history__line__period=period)
        try:
            unlink_issue_allocation(allocation, user=request.user)
        except ValidationError as exc:
            messages.error(request, " ".join(exc.messages))
        else:
            messages.success(request, "Vínculo removido.")
        return redirect(stock_url(project_id, "measurement_issues", period.pk))
    allocations = StockIssueAllocation.objects.filter(history__line__period=period).select_related(
        "item__issue__location", "item__material", "item__unit", "history__line__location",
    )
    automatic_postings = MeasurementStockPosting.objects.filter(
        line__period=period, quantity__gt=0,
    ).select_related("warehouse", "material", "unit").order_by("warehouse__name", "material__name", "pk")
    return render(request, "stock/issues/measurement.html", {
        "period": period, "is_draft": is_draft, "allocations": allocations,
        "automatic_postings": automatic_postings,
        "create_form": create_form, "link_form": link_form, "legacy_form": legacy_form,
        "show_legacy": legacy_form.is_bound or (is_draft and legacy_issue_movements(period).exists()),
        "project_id": project_id, "automatic": automatic,
    })
