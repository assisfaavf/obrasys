from calendar import monthrange
from collections import deque
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP


ZERO = Decimal(0)
CENT = Decimal("0.01")
TRANSITION = {2026: Decimal("0.60"), 2027: Decimal("0.75"), 2028: Decimal("0.90")}
# SunData/CRESESB, Sobral, perfil de maior média anual, ângulo de 3° N.
SOBRAL_IRRADIATION = tuple(map(Decimal, "5.09 5.25 5.26 4.95 5.10 5.03 5.32 5.97 6.42 6.25 6.00 5.30".split()))
HORIZON_MONTHS = 25 * 12


def rounded(value):
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Unit:
    name: str
    consumption: tuple
    tariff: Decimal
    minimum_kwh: int
    lighting: Decimal
    lighting_after: Decimal
    fio_b: Decimal
    future_charge: Decimal
    protected: bool
    share: Decimal = ZERO

    def charge(self, year):
        if self.protected and year <= 2045:
            return ZERO
        if year in TRANSITION:
            return self.fio_b * TRANSITION[year]
        return self.future_charge


def projected_generation(annual, irradiation, year):
    weights = [value * monthrange(year, month)[1] for month, value in enumerate(irradiation, 1)]
    total_weight = sum(weights)
    return tuple(annual * weight / total_weight for weight in weights)


def bill(unit, month, demand, allocation, credits, index):
    while credits and credits[0][0] <= index:
        credits.popleft()
    if allocation > 0:
        credits.append((index + 60, allocation))

    minimum = unit.tariff * unit.minimum_kwh
    compensation_charge = unit.charge(month.year)
    discount_per_kwh = unit.tariff - compensation_charge
    limit = min(demand, max(ZERO, (demand * unit.tariff - minimum) / discount_per_kwh))
    compensated = ZERO
    while credits and compensated < limit:
        expiry, available = credits.popleft()
        used = min(available, limit - compensated)
        compensated += used
        if used < available:
            credits.appendleft((expiry, available - used))

    before = rounded(max(minimum, unit.consumption[month.month - 1] * unit.tariff) + unit.lighting)
    after = rounded(max(minimum, demand * unit.tariff - compensated * discount_per_kwh) + unit.lighting_after)
    return {
        "allocated": allocation, "compensated": compensated, "before": before, "after": after,
        "credits": sum((balance for _, balance in credits), ZERO), "savings": before - after,
    }


def simulate(*, power, investment, settings, generator, recipients):
    units = (generator, *recipients)
    credits = [deque() for _ in units]
    annual = power * settings["yield_factor"] * 12
    start = settings["start_month"]
    first_year = []
    cumulative = ZERO
    payback = 0 if investment == 0 else None
    year = None

    for index in range(HORIZON_MONTHS):
        next_year, month_index = divmod(start.month - 1 + index, 12)
        month = date(start.year + next_year, month_index + 1, 1)
        if month.year != year:
            year = month.year
            generation = projected_generation(annual, settings["irradiation"], year)
        generated = generation[month_index]
        local_load = generator.consumption[month_index]
        direct = min(local_load, generated * settings["self_consumption"] / 100)
        injected = generated - direct
        imported = local_load - direct
        own = min(injected, imported) if recipients else injected
        surplus = injected - own
        month_units = [bill(generator, month, imported, own, credits[0], index)]
        for pos, unit in enumerate(recipients, 1):
            month_units.append(bill(unit, month, unit.consumption[month_index], surplus * unit.share / 100, credits[pos], index))
        net = sum((unit["savings"] for unit in month_units), ZERO) - settings["operating_cost"]
        cumulative += net
        if payback is None and cumulative >= investment:
            payback = index + 1
        if index < 12:
            first_year.append({"month": month, "generation": generated, "direct": direct, "injected": injected, "units": month_units, "net": net})

    summaries = []
    for pos, unit in enumerate(units):
        rows = [month["units"][pos] for month in first_year]
        totals = {key: sum((row[key] for row in rows), ZERO) for key in ("allocated", "compensated", "before", "after", "savings")}
        summaries.append({"name": unit.name, "share": unit.share, "credits": rows[-1]["credits"], **totals})
    return {
        "annual": sum((month["generation"] for month in first_year), ZERO),
        "savings": sum((month["net"] for month in first_year), ZERO), "payback": payback,
        "units": summaries, "months": first_year, "investment": investment, "settings": settings,
    }
