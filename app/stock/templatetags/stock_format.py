from decimal import Decimal

from django import template

from billing.templatetags.billing_format import br_decimal
from stock.material_matching import identification_unit

register = template.Library()


@register.filter
def quantity_for_unit(quantity, unit):
    if not isinstance(quantity, Decimal) or not quantity.is_finite():
        return quantity

    unit = identification_unit(unit or "")
    if unit in {"m", "metro", "metros"}:
        return br_decimal(quantity, 2)
    if (
        unit in {"un", "unidade", "unidades", "peca", "pecas"}
        and quantity == quantity.to_integral_value()
    ):
        return br_decimal(quantity, 0)
    return br_decimal(quantity, -quantity.as_tuple().exponent)
