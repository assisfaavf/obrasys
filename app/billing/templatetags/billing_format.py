from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django import template

register = template.Library()

WORKFLOW_LABELS = {
    "DRAFT": "Rascunho",
    "FINALIZED": "Finalizada",
    "SENT": "Enviada",
    "IN_REVIEW": "Em avaliação",
    "AUTHORIZED": "Autorizada",
    "REJECTED": "Rejeitada",
    "CANCELLED": "Cancelada",
}

WORKFLOW_PILLS = {
    "DRAFT": "status-pill-neutral",
    "FINALIZED": "status-pill-info",
    "SENT": "status-pill-info",
    "IN_REVIEW": "status-pill-warning",
    "AUTHORIZED": "status-pill-ok",
    "REJECTED": "status-pill-danger",
    "CANCELLED": "status-pill-danger",
}

FINANCIAL_LABELS = {
    "OPEN": "Em aberto",
    "PARTIALLY_PAID": "Parcialmente pago",
    "PAID": "Quitado",
    "OVERDUE": "Vencido",
}

FINANCIAL_PILLS = {
    "OPEN": "status-pill-neutral",
    "PARTIALLY_PAID": "status-pill-warning",
    "PAID": "status-pill-ok",
    "OVERDUE": "status-pill-danger",
}

PROJECT_STATUS_LABELS = {
    "PLANNED": "Planejada",
    "IN_PROGRESS": "Em andamento",
    "PAUSED": "Pausada",
    "DONE": "Concluída",
}

PROJECT_STATUS_PILLS = {
    "PLANNED": "status-pill-neutral",
    "IN_PROGRESS": "status-pill-info",
    "PAUSED": "status-pill-warning",
    "DONE": "status-pill-ok",
}


def _to_decimal(value):
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def _format_br_number(value: Decimal, places: int = 2) -> str:
    quant = Decimal("1").scaleb(-places)
    normalized = value.quantize(quant, rounding=ROUND_HALF_UP)
    formatted = f"{normalized:,.{places}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


@register.filter(name="br_decimal")
def br_decimal(value, places=2):
    decimal_value = _to_decimal(value)
    if decimal_value is None:
        return "-"

    try:
        places_int = int(places)
    except (TypeError, ValueError):
        places_int = 2

    return _format_br_number(decimal_value, places=max(0, places_int))


@register.filter(name="br_money")
def br_money(value):
    decimal_value = _to_decimal(value)
    if decimal_value is None:
        return "R$ -"
    return f"R$ {_format_br_number(decimal_value, places=2)}"


@register.filter(name="workflow_label")
def workflow_label(value):
    return WORKFLOW_LABELS.get(str(value or "").upper(), str(value or "-"))


@register.filter(name="workflow_pill")
def workflow_pill(value):
    return WORKFLOW_PILLS.get(str(value or "").upper(), "status-pill-neutral")


@register.filter(name="financial_label")
def financial_label(value):
    return FINANCIAL_LABELS.get(str(value or "").upper(), str(value or "-"))


@register.filter(name="financial_pill")
def financial_pill(value):
    return FINANCIAL_PILLS.get(str(value or "").upper(), "status-pill-neutral")


@register.filter(name="project_status_label")
def project_status_label(value):
    return PROJECT_STATUS_LABELS.get(str(value or "").upper(), str(value or "-"))


@register.filter(name="project_status_pill")
def project_status_pill(value):
    return PROJECT_STATUS_PILLS.get(str(value or "").upper(), "status-pill-neutral")
