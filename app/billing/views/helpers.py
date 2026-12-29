from billing.models import WorkflowStatus
from catalog.models import BudgetItemAdditionalMaterial

WORKFLOW_ACTIONS = {
    "workflow_send": WorkflowStatus.SENT,
    "workflow_review": WorkflowStatus.IN_REVIEW,
    "workflow_authorize": WorkflowStatus.AUTHORIZED,
    "workflow_reject": WorkflowStatus.REJECTED,
    "workflow_cancel": WorkflowStatus.CANCELLED,
    "workflow_reopen_rejected": WorkflowStatus.DRAFT,
    "workflow_reopen_finalized": WorkflowStatus.DRAFT,
    "workflow_return_finalized": WorkflowStatus.FINALIZED,
}

WORKFLOW_NOTE_FIELDS = {
    "workflow_send": "sent_note",
    "workflow_review": "review_note",
    "workflow_authorize": "authorization_note",
    "workflow_reject": "rejection_reason",
    "workflow_cancel": "cancellation_reason",
    "workflow_reopen_rejected": "workflow_note",
    "workflow_reopen_finalized": "workflow_note",
    "workflow_return_finalized": "workflow_note",
}


def _parse_positive_int(raw_value) -> int | None:
    try:
        parsed = int(str(raw_value).strip())
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def _build_additional_materials_map(items) -> dict[str, list[dict[str, str]]]:
    item_ids = [item.id for item in items]
    if not item_ids:
        return {}

    relations = (
        BudgetItemAdditionalMaterial.objects.select_related("additional_item", "additional_item__unit")
        .filter(
            parent_item_id__in=item_ids,
            is_active=True,
            additional_item__is_active=True,
        )
        .order_by("parent_item_id", "additional_item__eap_code", "id")
    )

    summary_map: dict[str, list[dict[str, str]]] = {}
    for relation in relations:
        summary_map.setdefault(str(relation.parent_item_id), []).append(
            {
                "label": f"{relation.additional_item.eap_code} - {relation.additional_item.description}",
                "quantity_per_unit": str(relation.quantity_per_unit),
            }
        )
    return summary_map
