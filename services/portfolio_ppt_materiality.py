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


def coverage_status(row: Mapping, *, ime: bool = False) -> str:
    """Use the actual denominator, never the coverage multiple as a proxy."""
    amount = _value(row.get("inadimplencia_total" if ime else "npl_over90_ex360"))
    ratio = _value(row.get("inadimplencia_pct" if ime else "npl_over90_ex360_pct"))
    base = _value(row.get("direitos_creditorios" if ime else "carteira_ex360"))
    if amount is not None:
        if amount == 0:
            return "N/A"
        if amount < 0:
            return "N/D"
        if amount < 1:
            return "N/R"
        if base is not None and base > 0:
            ratio = 100 * amount / base
    if ratio is not None and 0 < ratio < RESIDUAL_PCT:
        return "N/R"
    if amount is None and ratio == 0 and ime and _value(row.get("cobertura_pct")) is None:
        return "N/A"
    return ""


def class_gap(row: Mapping) -> bool:
    """Compare actual component balances to official NAV, not a plug total."""
    official = _value(row.get("pl_total_oficial"))
    if official is None:
        official = _value(row.get("pl_total"))
    parts = [_value(row.get(col)) for col in ("pl_senior", "pl_mezzanino", "pl_subordinada_strict")]
    if official is not None and official > 0 and None not in parts:
        if abs(sum(parts) - official) > max(.01, PL_TOLERANCE * official):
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
    rolls = [residual_rolls(row) for row in records] if not ime else []
    if not any(gaps) and not any(flags) and not any(rolls):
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


def near_profiles(a: Mapping, b: Mapping) -> bool:
    """Two denominators have the same visual profile only on matching months.

    Every difference must be <= 0.10 pp AND <= 10% of the peak. A missing
    observation is never compared with a zero, even on a near-flat graph.
    """
    pairs = [(_value(a.get(m)), _value(b.get(m))) for m in set(a) | set(b)]
    if any((x is None) != (y is None) for x, y in pairs):
        return False
    observed = [(x, y) for x, y in pairs if x is not None and y is not None]
    if len(observed) < 3:
        return False
    peak = max(max(abs(x), abs(y)) for x, y in observed)
    return max(abs(x - y) for x, y in observed) <= min(.10, .10 * peak)
