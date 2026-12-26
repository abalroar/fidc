"""Presentation decisions only. Never write into filed or analytical values."""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

# Percentages in the analytical frames are percentage points, not fractions.
# Half of the last digit of a 2-place percentage is 0.005 pp (0.5 bp).
RESIDUAL_PCT = .005
ROLL_FLOOR_PCT = .05
PL_TOLERANCE = .01
COVERAGE_NOTE = (
    "N/R indica cobertura sem representatividade. O denominador é positivo e inferior a R$ 1 "
    "ou a 0,005% da carteira de referência. N/A indica denominador zero. N/D indica dado indisponível."
)
PROVISION_NOTE = (
    "Cobertura N/D: a provisão informada é menor que o saldo vencido há mais de 360 dias, "
    "excluído da base ex-360. Não há como separar a parcela dos demais vencidos."
)
#: Cells of months that have not happened yet: empty, unlike missing data (N/D).
NOT_YET = " "
GROWTH_NOTE = (
    "N/R na variação de saldos indica base inicial positiva inferior a R$ 1 "
    "ou a 0,005% do saldo final. Os valores calculados constam das notas."
)
ROLL_COLUMNS = ("roll_61_90_m3_pct", "roll_91_120_m4_pct", "roll_121_150_m5_pct", "roll_151_180_m6_pct")
MIGRATION_NOTE = (
    "N/R indica saldo a vencer positivo inferior a R$ 1 ou a 0,005% da carteira bruta "
    "do mês do atraso (migração) ou de origem (safras). Saldos e razões originais nas notas."
)
COVERAGES = ("pdd_npl_over90_ex360_pct", "pdd_npl90_ex360_pct")
SUBORDINATION = ("subordinacao_total_pct", "subordinacao_total_ex360_pct", "subordinacao_pct")


def _value(x: Any) -> float | None:
    try:
        v = float(x)
    except (ValueError, TypeError, OverflowError):
        return None
    return v if math.isfinite(v) else None


def residual_base(denominator: Any, portfolio: Any) -> bool:
    amount, base = _value(denominator), _value(portfolio)
    return amount is not None and 0 < amount < max(1., (base or 0.) * RESIDUAL_PCT / 100)


def residual_rolls(row: Mapping) -> tuple[str, ...]:
    """A very small lagged base cannot represent migration of today's stock."""
    return tuple(key for key in ROLL_COLUMNS if _value(row.get(key)) is not None and
                 residual_base(row.get(key.removesuffix("_pct") + "_den"), row.get("carteira_bruta")))


def residual_growth(amount: Any, growth_pct: Any) -> bool:
    """The comparison base may be outside the display window. Derive it only
    for this materiality test from the original, unrounded rate of change."""
    end, growth = _value(amount), _value(growth_pct)
    if end is None or end <= 0 or growth is None or growth <= -100:
        return False
    start = end / (1 + growth / 100)
    return residual_base(start, end)


def provision_below_write_off(row: Mapping) -> bool:
    """The ex-360 provision is the total less the balance overdue for more
    than 360 days, floored at zero. A floored zero is not a zero provision."""
    total, left, old = (_value(row.get(k)) for k in ("pdd_total", "pdd_ex360", "npl_over360"))
    if not _value(row.get("npl_over90_ex360")):
        return False  # nothing to cover: the ratio has no denominator either way
    return None not in (total, left, old) and total > 0 and left <= 0 and total <= old


def single_class(row: Mapping) -> bool:
    """All the net worth in one type of quota: subordination does not apply."""
    parts = [_value(row.get(col)) for col in ("pl_senior", "pl_mezzanino", "pl_subordinada_strict")]
    return None not in parts and sum(abs(v) >= 1 for v in parts) == 1


def coverage_status(row: Mapping, *, ime: bool = False) -> str:
    """Use the actual denominator, never the coverage multiple as a proxy."""
    amount = _value(row.get("inadimplencia_total" if ime else "npl_over90_ex360"))
    ratio = _value(row.get("inadimplencia_pct" if ime else "npl_over90_ex360_pct"))
    base = _value(row.get("direitos_creditorios" if ime else "carteira_ex360"))
    if amount == 0:
        return "N/A"
    # A coverage ratio with an indeterminate numerator cannot be
    # classified as a calculated ratio over a residual balance.
    if (amount is not None and amount < 0) or (not ime and provision_below_write_off(row)):
        return "N/D"
    if amount is not None:
        if amount < 1:
            return "N/R"
        if base is not None and base > 0:
            ratio = 100 * amount / base
    if ratio is not None and 0 < ratio < RESIDUAL_PCT:
        return "N/R"
    if amount is None and ratio == 0 and ime and _value(row.get("cobertura_pct")) is None:
        return "N/A"
    return ""


def class_totals_diverge(nav, *balances) -> bool:
    """Check the reported layers themselves, even when a plug total equals NAV."""
    official = _value(nav)
    parts = [_value(value) for value in balances]
    return (official is not None and official > 0 and bool(parts) and None not in parts
            and abs(sum(parts) - official) > max(.01, PL_TOLERANCE * official))


def class_gap(row: Mapping) -> bool:
    """Compare actual component balances to official NAV, not a plug total."""
    official = _value(row.get("pl_total_oficial"))
    if official is None:
        official = _value(row.get("pl_total"))
    if class_totals_diverge(official, row.get("pl_senior"), row.get("pl_mezzanino"), row.get("pl_subordinada_strict")):
        return True
    return any((v := _value(row.get(col))) is not None and (v < -.0001 or v > 100.0001)
               for col in SUBORDINATION)


def presentation_frame(frame: pd.DataFrame, *, ime: bool = False) -> pd.DataFrame:
    """Filter charts/summary only. Detailed tables use the separate filed frame."""
    if frame.empty:
        return frame
    fields = (("cobertura_pct",) if ime else COVERAGES + ROLL_COLUMNS) + SUBORDINATION
    if not any(col in frame for col in fields):
        return frame
    records = frame.to_dict("records")
    flags = [coverage_status(row, ime=ime) for row in records]
    gaps = [class_gap(row) for row in records]
    single = [single_class(row) for row in records]
    rolls = [residual_rolls(row) for row in records] if not ime else []
    if not any(gaps) and not any(flags) and not any(rolls) and not any(single):
        return frame
    view = frame.copy()
    if any(rolls):
        for key in {k for keys in rolls for k in keys}:
            view[key] = view[key].mask([key in keys for keys in rolls])
    if any(flags):
        view["_coverage"] = flags
        for key in ("cobertura_pct",) if ime else COVERAGES:
            if key in view:
                view[key] = view[key].where(view["_coverage"].eq(""))
    if any(single):
        view["_single_class"] = single
        for key in SUBORDINATION:
            if key in view:
                view[key] = view[key].mask(view["_single_class"])
    if any(gaps):
        view["_class_gap"] = gaps
        for key in (*SUBORDINATION, "pl_senior", "pl_subordinada_strict", "pl_subordinada_mezz_ex360", "pl_mezzanino"):
            if key in view:
                view[key] = view[key].mask(view["_class_gap"])
    return view


def separate_scales(first: Sequence, second: Sequence) -> bool:
    """Split when one line uses less than 1/8 of the other line's amplitude."""
    maxima = [max((abs(v) for x in series if (v := _value(x)) is not None), default=0) for series in (first, second)]
    return min(maxima) > 0 and max(maxima) >= 8 * min(maxima)
