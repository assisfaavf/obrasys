from calendar import monthrange
from collections import deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


ZERO = Decimal(0)
CENT = Decimal("0.01")
TRANSITION = {
    2023: Decimal("0.15"),
    2024: Decimal("0.30"),
    2025: Decimal("0.45"),
    2026: Decimal("0.60"),
    2027: Decimal("0.75"),
    2028: Decimal("0.90"),
}
FIRST_TRANSITION_YEAR = min(TRANSITION)
FUTURE_FACTOR = TRANSITION[2028]
# Referência Enel CE (Despacho ANEEL 3.324/2026, tabelas 2 e 4).
# B1: R$ 0,70175/kWh, arredondado com acréscimo indicativo de 30% para tributos.
ENERGY_TARIFF = Decimal("0.91")
# Fio B aproximado a partir da TUSD B1 e do desconto GD II de 65,15% em 2026.
FIO_B = Decimal("0.28")
PUBLIC_LIGHTING_TARIFF = Decimal("385.96")  # R$/MWh de B4a, TE + TUSD.
MINIMUM_KWH = 50
YIELD_FACTOR = Decimal(120)
DIRECT_CONSUMPTION_SHARE = Decimal("0.30")
# Lei Complementar de Sobral 80/2021, art. 122, classe residencial.
LIGHTING_BANDS = ((30, "0"), (100, "0.0121"), (250, "0.0288"), (500, "0.0705"),
                  (750, "0.15"), (1000, "0.30"), (1300, "0.40"), (Decimal("Infinity"), "0.60"))
# SunData/CRESESB, Sobral, perfil de maior média anual, ângulo de 3° N.
SOBRAL_IRRADIATION = tuple(map(Decimal, "5.09 5.25 5.26 4.95 5.10 5.03 5.32 5.97 6.42 6.25 6.00 5.30".split()))
HORIZON_MONTHS = 25 * 12


def rounded(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Unit:
    name: str
    consumption: Decimal
    share: Decimal | None = None


def estimated_lighting(consumption):
    rate = next(Decimal(rate) for maximum, rate in LIGHTING_BANDS if consumption <= maximum)
    return rounded(PUBLIC_LIGHTING_TARIFF * rate)


def proportional_shares(consumptions):
    total = sum(consumptions)
    quotas = [value * 10000 / total for value in consumptions] if total else [Decimal(10000) / len(consumptions)] * len(consumptions)
    points = [int(quota) for quota in quotas]
    for index in sorted(range(len(points)), key=lambda i: quotas[i] - points[i], reverse=True)[:10000 - sum(points)]:
        points[index] += 1
    return [Decimal(point) / 100 for point in points]


def projected_generation(annual, irradiation, year):
    weights = [value * monthrange(year, month)[1] for month, value in enumerate(irradiation, 1)]
    total_weight = sum(weights)
    return tuple(annual * weight / total_weight for weight in weights)


def transition_factor(year: int) -> Decimal:
    if year < FIRST_TRANSITION_YEAR:
        return ZERO
    return TRANSITION.get(year, FUTURE_FACTOR)


def bill(unit, month, demand, allocation, credits, index):
    while credits and credits[0][0] <= index:
        credits.popleft()
    if allocation > 0:
        credits.append((index + 60, allocation))

    minimum = ENERGY_TARIFF * MINIMUM_KWH
    compensation_charge = FIO_B * transition_factor(month.year)
    discount_per_kwh = ENERGY_TARIFF - compensation_charge
    limit = min(demand, max(ZERO, (demand * ENERGY_TARIFF - minimum) / discount_per_kwh))
    compensated = ZERO
    while credits and compensated < limit:
        expiry, available = credits.popleft()
        used = min(available, limit - compensated)
        compensated += used
        if used < available:
            credits.appendleft((expiry, available - used))

    lighting_before = estimated_lighting(unit.consumption)
    lighting_after = estimated_lighting(demand)
    before = rounded(max(minimum, unit.consumption * ENERGY_TARIFF) + lighting_before)
    after = rounded(max(minimum, demand * ENERGY_TARIFF - compensated * discount_per_kwh) + lighting_after)
    return {
        "allocated": allocation, "compensated": compensated, "before": before, "after": after,
        "credits": sum((balance for _, balance in credits), ZERO), "savings": before - after,
        "lighting_before": lighting_before, "lighting_after": lighting_after,
        "compensation_cost": rounded(compensated * compensation_charge),
    }


def simulate(*, power, investment, start, generator, recipients):
    units = (generator, *recipients)
    credits = [deque() for _ in units]
    annual = power * YIELD_FACTOR * 12
    first_year = []
    investment = rounded(investment)
    balance = -investment if investment else ZERO
    payback = 0 if investment == 0 else None
    cash_flow = [{"month": None, "savings": ZERO, "remaining": investment, "balance": balance, "payback": payback == 0}]
    year = None

    for index in range(HORIZON_MONTHS):
        next_year, month_index = divmod(start.month - 1 + index, 12)
        month = date(start.year + next_year, month_index + 1, 1)
        if month.year != year:
            year = month.year
            generation = projected_generation(annual, SOBRAL_IRRADIATION, year)
        generated = generation[month_index]
        local_load = generator.consumption
        direct = min(generated, local_load * DIRECT_CONSUMPTION_SHARE)
        injected = generated - direct
        imported = local_load - direct
        if recipients:
            # Quando o consumo importado da geradora fica no minimo faturavel (<= 50 kWh),
            # a fatura nao compensa creditos; toda a energia injetada segue para as beneficiarias.
            own = ZERO if imported <= MINIMUM_KWH else min(injected, imported)
        else:
            own = injected
        surplus = injected - own
        month_units = [bill(generator, month, imported, own, credits[0], index)]
        for pos, unit in enumerate(recipients, 1):
            month_units.append(bill(unit, month, unit.consumption, surplus * unit.share / 100, credits[pos], index))
        net = sum((unit["savings"] for unit in month_units), ZERO)
        balance += net
        if payback is None and balance >= 0:
            payback = index + 1
        cash_flow.append({
            "month": month, "savings": net, "remaining": max(ZERO, -balance),
            "balance": balance, "payback": payback == index + 1,
        })
        if index < 12:
            first_year.append({"month": month, "generation": generated, "direct": direct, "injected": injected, "units": month_units, "net": net})
        if payback is not None and index + 1 >= payback + 12:
            break

    summaries = []
    for pos, unit in enumerate(units):
        rows = [month["units"][pos] for month in first_year]
        totals = {key: sum((row[key] for row in rows), ZERO) for key in (
            "allocated", "compensated", "before", "after", "savings", "lighting_before", "lighting_after", "compensation_cost",
        )}
        summaries.append({"name": unit.name, "share": unit.share, "credits": rows[-1]["credits"], **totals})
    return {
        "annual": sum((month["generation"] for month in first_year), ZERO),
        "savings": sum((month["net"] for month in first_year), ZERO), "payback": payback,
        "units": summaries, "months": first_year, "cash_flow": cash_flow, "investment": investment, "start": start,
        "yield_factor": YIELD_FACTOR, "tariff": ENERGY_TARIFF, "fio_b": FIO_B,
        "minimum_kwh": MINIMUM_KWH, "direct_share": DIRECT_CONSUMPTION_SHARE * 100,
        "future_share": FUTURE_FACTOR * 100,
    }
