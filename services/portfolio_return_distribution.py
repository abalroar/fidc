"""Cross-sections of comparable series for the portfolio presentation.

Each series counts once per month. No time series is spliced, weighted by
another fund's NAV or compounded from a sequence of cross-sectional medians.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math
from statistics import median
from typing import Any, Mapping

from services.fund_return_matrix import (
    RETURN_SERIES_COLUMN, RETURN_TRAILING_12M_CDI_COLUMN, RETURN_TRAILING_12M_COLUMN,
)


@dataclass(frozen=True)
class ClassReturns:
    name: str
    medians: tuple[float | None, ...]
    counts: tuple[int, ...]
    latest: tuple[float, ...]
    annual: tuple[float, ...]
    annual_cdi: float | None


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _group(value: object) -> str:
    label = str(value).strip().casefold()
    if label.startswith(("sênior", "senior")):
        return "Sênior"
    if label.startswith(("mez", "subordinada mez")):
        return "Mezanino"
    if label.startswith(("subordinada", "júnior", "junior")):
        return "Subordinada"
    return "Outras"


def by_class(results: Mapping[str, dict], months: tuple[str, ...], end: str) -> list[ClassReturns]:
    """Monthly series distribution. Annual statistics require the same 12 months.

    `months` uses the labels from the return matrix. `end` is MM/YYYY.
    """
    if not months:
        return []
    monthly = defaultdict(lambda: defaultdict(list))
    annual, cdi = defaultdict(list), defaultdict(list)
    for result in results.values():
        block = result.get("monthly_block")
        if block is None:
            continue
        frame = block.frame
        keys = frame.attrs.get("series_keys", ())
        history = result["history"]
        classes = {}
        if {"class_key", "class_macro"} <= set(history):
            classes = dict(zip(history["class_key"], history["class_macro"]))
        periods = result.get("windows", ())
        for pos, (_, row) in enumerate(frame.iterrows()):
            label = row[RETURN_SERIES_COLUMN]
            kind = classes.get(keys[pos]) if pos < len(keys) else None
            group = _group(label if _group(kind) == "Outras" else kind)
            for month in months:
                value = _finite(row.get(month))
                if value is not None:
                    monthly[group][month].append(value)
            used = periods[pos] if pos < len(periods) else ()
            if len(set(used)) != 12 or len(used) != 12 or used[-1] != end:
                continue
            # A reported 12-month figure is useful only when every month
            # before the cutoff is present, even in a shorter visual window.
            try:
                ordinals = [int(s[3:]) * 12 + int(s[:2]) for s in used]
            except ValueError:
                continue
            if ordinals != list(range(ordinals[-1] - 11, ordinals[-1] + 1)):
                continue
            source = result["matrix"].iloc[pos]
            value = _finite(source.get(RETURN_TRAILING_12M_COLUMN))
            if value is not None:
                annual[group].append(value)
                cdi[group].append(_finite(source.get(RETURN_TRAILING_12M_CDI_COLUMN)))
    output = []
    for group in ("Sênior", "Mezanino", "Subordinada", "Outras"):
        if group not in monthly:
            continue
        series = monthly[group]
        benchmarks = cdi[group]
        output.append(ClassReturns(
            name=group,
            medians=tuple(median(series[m]) if series[m] else None for m in months),
            counts=tuple(len(series[m]) for m in months),
            latest=tuple(series[months[-1]]),
            annual=tuple(annual[group]),
            annual_cdi=benchmarks[0] if benchmarks and len(set(benchmarks)) == 1 else None,
        ))
    return output
