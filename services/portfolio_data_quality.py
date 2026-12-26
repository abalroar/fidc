"""Checks on the CVM figures that go into the portfolio PowerPoint.

The page and the Excel keep every value as filed. A slide is read without
that context, so a figure the same report contradicts does not become a chart
point or an accumulated return: it is shown as N/D, the reader is told why in
one sentence and the filed value stays in the notes.

Three cases are treated:

* ageing: all overdue balance filed in one bucket, in a month whose
  neighbours have it spread and cannot be reconciled with it;
* portfolio: the receivables fall in one month and come back in the next by
  more than was bought, while net worth holds: part of them was filed under
  another asset line;
* returns: a monthly return that the quota value of the same report does not
  confirm, one that leaves out the amortization paid in the month (the quota
  falls, or stands still, by what was paid) and a zero filed for a class
  without net assets or in its first month.

A senior or mezzanine loss that the quota confirms stays as filed: the slide
only says that the junior class was still positive and that the report has no
amortization in the month.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from copy import copy
from dataclasses import dataclass, is_dataclass, replace
from functools import lru_cache
from math import isfinite
from typing import Any

import pandas as pd

AGEING_BUCKETS = (
    "atraso_ate30", "atraso_31_60", "atraso_61_90", "atraso_91_120", "atraso_121_150",
    "atraso_151_180", "atraso_181_360", "atraso_361_720", "atraso_721_1080", "atraso_1080",
)
MATURITY_BUCKETS = (
    "prazo_venc_30", "prazo_venc_31_60", "prazo_venc_61_90", "prazo_venc_91_120", "prazo_venc_121_150",
    "prazo_venc_151_180", "prazo_venc_181_360", "prazo_venc_361_720", "prazo_venc_721_1080", "prazo_venc_1080",
)
_BUCKET_NAMES = (
    "até 30 dias", "de 31 a 60 dias", "de 61 a 90 dias", "de 91 a 120 dias", "de 121 a 150 dias",
    "de 151 a 180 dias", "de 181 a 360 dias", "de 361 a 720 dias", "de 721 a 1.080 dias", "acima de 1.080 dias",
)
#: Balances under this share of the portfolio never decide a check.
_MATERIAL = 0.005
#: A class below this net worth (R$) has no return to speak of.
MIN_CLASS_PL = 1_000.0
#: Monthly return (%) that needs the quota value to confirm it.
_RETURN_LIMIT = {"senior": 3.0, "mezzanino": 3.0}
_JUNIOR_RETURN_LIMIT = 50.0
_MONTHS = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")

RETURN_REASONS = {
    "cota": "a variação da cota não confirma o retorno informado",
    "amortizacao": "o retorno informado não inclui a amortização paga no mês",
    "sem_pl": "classe sem PL no mês",
    "estreia": "primeiro mês da classe, sem cota anterior para comparar",
}
#: Shown as filed, with a sentence about it.
FALL = "queda"
# Quota variation alone cannot explain the reported yield. Cash flows during
# the month may account for the gap. Keep these returns labelled as filed.
UNRECONCILED = "diferenca"
SERIES_BREAK = "identidade"
#: Kinds that leave a class without return on the slide although it had one.
LOST_RETURNS = ("cota", "amortizacao")


@dataclass(frozen=True)
class DataIssue:
    """One filed observation omitted or shown with a qualification."""
    kind: str  # "faixas", "prazos", "carteira", FALL or a key of RETURN_REASONS
    cnpj: str
    month: str
    subject: str = ""
    original: str = ""
    # Overdue balance (R$); the return (%) with the amortization for
    # "amortizacao"; the return itself for FALL.
    amount: float = 0.0
    payment_pct: float = 0.0
    per_unit: bool = False


def month_label(value: Any) -> str:
    date = _date(value)
    return f"{_MONTHS[date.month - 1]}/{date.year % 100:02d}" if date is not None else str(value)


def _date(value: Any) -> pd.Timestamp | None:
    return _parse_date(str(value))


@lru_cache(maxsize=4096)
def _parse_date(text: str) -> pd.Timestamp | None:
    if len(text) == 7 and text[2] == "/":
        text = f"{text[3:]}-{text[:2]}-01"
    date = pd.to_datetime(text, errors="coerce")
    return None if pd.isna(date) else pd.Timestamp(date.year, date.month, 1)


def _number(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value) if isfinite(value) else None
    number = pd.to_numeric(value, errors="coerce")
    return None if pd.isna(number) or not isfinite(number) else float(number)


def _br(value: float, places: int) -> str:
    return f"{value:,.{places}f}".translate(str.maketrans(",.", ".,"))


# ---- Ageing ---------------------------------------------------------------

@dataclass(frozen=True)
class _Month:
    date: pd.Timestamp
    overdue: tuple[float, ...]
    maturing: tuple[float, ...]
    portfolio: float
    partial: bool

    @property
    def total(self) -> float:
        return sum(self.overdue)

    @property
    def open_buckets(self) -> int:
        return sum(value > 0 for value in self.overdue)

    @property
    def open_maturities(self) -> int:
        return sum(value > 0 for value in self.maturing)

    @property
    def bucket(self) -> int | None:
        return max(range(len(self.overdue)), key=self.overdue.__getitem__) if self.total else None

    def since(self, bucket: int) -> float:
        return sum(self.overdue[bucket:])


def _months(frame: pd.DataFrame) -> list[_Month]:
    if frame.empty or "competencia" not in frame or not set(AGEING_BUCKETS) <= set(frame.columns):
        return []
    rows = []
    for row in frame.to_dict("records"):
        date = _date(row["competencia"])
        if date is not None:
            filed = tuple(_number(row[c]) for c in AGEING_BUCKETS)
            if all(value is None for value in filed):
                continue
            rows.append(_Month(date, tuple(value or 0.0 for value in filed),
                               tuple(_number(row.get(c)) or 0.0 for c in MATURITY_BUCKETS),
                               _number(row.get("carteira_bruta")) or 0.0, None in filed))
    return sorted(rows, key=lambda month: month.date)


def ageing_inconsistencies(frame: pd.DataFrame) -> dict[pd.Timestamp, int | None]:
    """Months whose overdue balance cannot be split by age, with the bucket
    that received everything (``None``: no overdue balance was filed).

    One bucket alone is normal for a young or small balance. It is an
    inconsistency when a neighbouring month has three or more buckets open and
    the two months contradict each other: credits over 90 days late next month
    were at least 30 days late in this one, and an old balance did not appear
    from nothing.
    """
    months = _months(frame)
    found: dict[int, int | None] = {}

    for index, month in enumerate(months):
        previous = months[index - 1] if index else None
        following = months[index + 1] if index + 1 < len(months) else None
        if previous and previous.date + pd.offsets.MonthBegin() != month.date:
            previous = None
        if following and month.date + pd.offsets.MonthBegin() != following.date:
            following = None
        if not month.portfolio or month.open_buckets > 1 or month.partial:
            continue
        if not any(other is not None and other.open_buckets >= 3 for other in (previous, following)):
            continue
        tolerance, bucket = _MATERIAL * month.portfolio, month.bucket
        next_is_older = (following is not None and month.total > 0 and
                         following.since(3) - month.since(1) > max(tolerance, _MATERIAL * following.portfolio))
        old_from_nothing = (previous is not None and bucket is not None and bucket >= 3 and
                            month.since(bucket) - previous.since(max(bucket - 2, 0)) > tolerance)
        aged_before = previous is not None and previous.since(1) > max(tolerance, _MATERIAL * previous.portfolio)
        moved_to_first = aged_before and bucket == 0 and month.total >= .9 * previous.total
        nothing_filed = (aged_before and month.open_maturities == 1 and month.maturing[-1] > 0
                         and previous.open_maturities >= 3)
        if next_is_older or old_from_nothing or moved_to_first or nothing_filed:
            found[index] = bucket
    # The same single bucket in the months next to a confirmed one is the same
    # filing habit, not a clean month.
    for order, step in ((range(len(months)), 1), (range(len(months) - 1, -1, -1), -1)):
        for index in order:
            month, before = months[index], index - step
            if index in found or before not in found or month.open_buckets != 1 or month.total < .01 * month.portfolio:
                continue
            if month.date != months[before].date + pd.offsets.MonthBegin(step) or month.partial:
                continue
            if month.bucket == found[before] or index + step in found:
                found[index] = month.bucket
    return {months[index].date: found[index] for index in sorted(found)}


def _collapsed_maturities(frame: pd.DataFrame) -> set[pd.Timestamp]:
    """Months with the whole falling-due balance in the last bucket, between
    months that have it spread: the term of the portfolio is not measured."""
    months = _months(frame)
    spread = sum(month.open_maturities >= 3 for month in months)
    return {month.date for month in months
            if spread >= 2 and month.open_maturities == 1 and month.maturing[-1] > 0}


#: A month under this share of both neighbours is checked as a filing gap.
_GAP_SHARE = .7


def portfolio_gaps(frame: pd.DataFrame, assets: pd.DataFrame | None) -> dict[pd.Timestamp, tuple[float, float | None, float | None]]:
    """Months whose receivables left the report without leaving the fund:
    ``{month: (receivables, securities, securities a month before)}``.

    A fund that really sold or collected its portfolio has to buy it again.
    Here the balance returns by more than the purchases of the next month, and
    net worth did not follow the fall. Without the purchases nothing is said."""
    if not isinstance(assets, pd.DataFrame) or not {"competencia", "aquisicoes"} <= set(assets.columns):
        return {}
    if frame.empty or not {"competencia", "carteira_bruta", "pl_total"} <= set(frame.columns):
        return {}
    filed = {_date(row["competencia"]): row for row in assets.to_dict("records")}
    rows = {_date(row["competencia"]): (_number(row["carteira_bruta"]), _number(row["pl_total"])) for row in frame.to_dict("records")}
    found = {}
    for date, (balance, worth) in rows.items():
        if date is None or balance is None or worth is None:
            continue
        before, after = date - pd.offsets.MonthBegin(), date + pd.offsets.MonthBegin()
        around = [rows.get(before), rows.get(after)]
        if any(other is None or None in other for other in around):
            continue
        bought = _number(filed.get(after, {}).get("aquisicoes"))
        if (bought is None or balance >= _GAP_SHARE * min(other[0] for other in around)
                or worth < .9 * min(other[1] for other in around)
                or around[1][0] - balance <= 1.5 * bought):
            continue
        found[date] = (balance, _number(filed.get(date, {}).get("valores_mobiliarios")),
                       _number(filed.get(before, {}).get("valores_mobiliarios")))
    return found


_TOTAL_COLUMNS = {"npl_over1", "npl_over1_pct", "npl_over1_pl_pct", "pdd_npl_over1_pct", "prazo_vencidos"}
#: Lost together with the total: what falls due and its term.
_FALLING_DUE_COLUMNS = ("carteira_a_vencer", "carteira_em_dia", "carteira_em_dia_mais_ate30", "duration_days", "duration_months")
_EX360_COLUMNS = {
    "carteira_ex360", "pdd_ex360", "pl_total_ex360", "pl_subordinada_mezz_ex360", "subordinacao_total_ex360_pct",
    "pdd_ex360_carteira_ex360_pct", "carteira_liquida_ex360", "carteira_ex360_mom_pct", "carteira_ex360_yoy_pct",
}
#: Lost when the receivables themselves are not all in the report.
_PORTFOLIO_COLUMNS = ("carteira_bruta", "carteira_liquida", "pdd_carteira_bruta_pct")
_ROLL_LAGS = {"roll_61_90_m3": 3, "roll_91_120_m4": 4, "roll_121_150_m5": 5, "roll_151_180_m6": 6}


def _bucket_column(column: str) -> bool:
    return column.startswith(("atraso_", "npl_", "pdd_npl", "roll_")) or column == "vencidos_360"


def _blank(frame: pd.DataFrame, rows: pd.Series, columns: Iterable[str]) -> None:
    for column in columns:
        if column in frame and rows.any():
            frame[column] = frame[column].astype(object).where(~rows, None) if frame[column].dtype == object \
                else pd.to_numeric(frame[column], errors="coerce").where(~rows)


@dataclass(frozen=True)
class _AgeingMask:
    """The same inputs must be usable at fund, basket and IME level."""
    split: frozenset[pd.Timestamp]
    total: frozenset[pd.Timestamp]
    over360: frozenset[pd.Timestamp]
    maturities: frozenset[pd.Timestamp]
    portfolio: frozenset[pd.Timestamp] = frozenset()

    @classmethod
    def union(cls, masks: list[_AgeingMask]) -> _AgeingMask:
        return cls(*(frozenset().union(*(getattr(mask, name) for mask in masks))
                     for name in ("split", "total", "over360", "maturities", "portfolio")))


def _ageing_mask(cnpj: str, frame: pd.DataFrame, issues: list[DataIssue]) -> _AgeingMask | None:
    months = _months(frame)
    if not months:
        return None
    by_date = {m.date: m for m in months}
    flagged, maturities = ageing_inconsistencies(frame), _collapsed_maturities(frame)
    invalid = {m.date for m in months if m.partial or min(m.overdue) < 0 or
               (m.portfolio > 0 and m.total > m.portfolio + .01)}
    if not (flagged or maturities or invalid):
        return None
    split = set(flagged) | invalid
    total = invalid | {date for date in flagged if (m := by_date[date]).portfolio and
                       (m.total >= .9 * m.portfolio or not m.total)}
    old = set(invalid)
    for date in sorted(split):
        m = by_date[date]
        if date in invalid:
            why = ("faixas incompletas" if m.partial else "saldo negativo em faixa de atraso" if min(m.overdue) < 0
                   else "saldo vencido acima da carteira bruta")
            issues.append(DataIssue("saldo", cnpj, month_label(date), why,
                                    "R$ " + _br(m.total, 2) + " vencidos", m.total))
            continue
        bucket = flagged[date]
        issues.append(DataIssue("faixas", cnpj, month_label(date), _BUCKET_NAMES[bucket] if bucket is not None else "",
                                "R$ " + _br(m.total, 2) + " vencidos", m.total))
        # Keep ex-360 balances when a neighbouring month confirms the >360 bucket.
        around = [by_date[t].since(7) for t in (date - pd.offsets.MonthBegin(), date + pd.offsets.MonthBegin())
                  if t in by_date and t not in invalid]
        if not around or min(abs(m.since(7) - value) for value in around) > _MATERIAL * m.portfolio:
            old.add(date)
    issues.extend(DataIssue("prazos", cnpj, month_label(date)) for date in sorted(maturities - split))
    return _AgeingMask(frozenset(split), frozenset(total), frozenset(old), frozenset(maturities))


def _gap_mask(cnpj: str, gaps: Mapping[pd.Timestamp, tuple], issues: list[DataIssue]) -> _AgeingMask | None:
    """Every ratio over the receivables goes with them, and so do the later
    ones that use the month as their base."""
    if not gaps:
        return None
    for date, (balance, securities, before) in sorted(gaps.items()):
        moved = (f"R$ {_br(securities / 1e6, 1)} MM em valores mobiliários, contra R$ {_br(before / 1e6, 1)} MM no mês anterior"
                 if securities is not None and before is not None and securities > before else "")
        issues.append(DataIssue("carteira", cnpj, month_label(date), moved, f"R$ {_br(balance / 1e6, 1)} MM em direitos creditórios", balance))
    dates = frozenset(gaps)
    return _AgeingMask(dates, dates, dates, dates, dates)


def _clean_ageing(frame: pd.DataFrame, mask: _AgeingMask) -> pd.DataFrame:
    if frame.empty or "competencia" not in frame:
        return frame
    out = frame.copy()
    dates = out["competencia"].map(_date)
    _blank(out, dates.isin(mask.split), [c for c in map(str, out.columns) if _bucket_column(c) and c not in _TOTAL_COLUMNS])
    _blank(out, dates.isin(mask.total), (*_TOTAL_COLUMNS, *_FALLING_DUE_COLUMNS))
    _blank(out, dates.isin(mask.over360), _EX360_COLUMNS)
    _blank(out, dates.isin(mask.portfolio), _PORTFOLIO_COLUMNS)
    for lag, suffix in ((1, "mom"), (12, "yoy")):
        _blank(out, dates.isin([date + pd.DateOffset(months=lag) for date in mask.over360]),
               (f"carteira_ex360_{suffix}_pct",))
    # The numerator and the lagged denominator must both be usable.
    for prefix, lag in _ROLL_LAGS.items():
        _blank(out, dates.isin([date + pd.DateOffset(months=lag) for date in mask.total]),
               [c for c in map(str, out.columns) if c.startswith(prefix)])
    _blank(out, dates.isin([date + pd.DateOffset(months=1) for date in mask.split]),
           ("roll_rate_base_t_minus_1", "roll_rate_31_60_pct"))
    _blank(out, dates.isin(mask.maturities), ("duration_days", "duration_months"))
    if "duration_source_status" in out:
        out["duration_source_status"] = out["duration_source_status"].astype(object).mask(
            dates.isin(mask.maturities | mask.total), "base_nao_conciliada")
    return out


# ---- Returns ----------------------------------------------------------------

def quota_change(quota: float | None, previous_quota: float | None, previous_net_worth: float | None) -> float | None:
    """Change of the quota value in the month (%), for a class with net assets."""
    if not quota or not previous_quota or quota < 0 or previous_quota < 0 or (previous_net_worth or 0) <= MIN_CLASS_PL:
        return None
    return (quota / previous_quota - 1) * 100


def return_problem(value: float | None, macro: str, *, change: float | None = None, amortized: float = 0.0,
                   net_worth: float | None = None, listed: bool = True) -> str:
    """Why a monthly return (%) is not read as performance; "" when it is.

    ``change`` is the change of the quota value (see ``quota_change``) and
    ``amortized`` what the class paid in the month, both in %. ``listed`` is
    False when the report of the month has balances, but none of this class.
    """
    if value is None:
        return ""
    limit = _RETURN_LIMIT.get(macro, _JUNIOR_RETURN_LIMIT)
    if value == 0 and not listed:
        return "sem_pl"
    if net_worth is not None and net_worth <= MIN_CLASS_PL and (value == 0 or abs(value) > limit):
        return "sem_pl"
    if change is not None:
        # Most administrators file quota change plus amortization. Some file
        # the change alone: the class looks flat or losing in every payment.
        if amortized > 0 and abs(change + amortized - value) <= .1:
            return ""
        if amortized > .2 and abs(change - value) <= max(.1, .01 * abs(value)):
            return "amortizacao"
        moved = change + amortized
        # Zero, or next to zero (a rate filed as a fraction, 0.01 for 1.4%),
        # in a month in which the class did earn or lose.
        if value == 0 and abs(change) > .1 or abs(value) < .1 and abs(moved) > .5:
            return "cota"
        # A loss that the quota does not have.
        if value < -.1 and change >= -.02 and (amortized > .2 or change - value > .5):
            return "cota"
        # A cash payment cannot make the monthly yield *lower* than
        # the change in quota. Do not substitute a calculated performance.
        if change - value > max(1.0, .01 * abs(value)):
            return "cota"
        if min(abs(change - value), abs(moved - value)) <= max(1.0, .01 * abs(value)):
            return ""
    return "" if abs(value) <= limit else "cota"


def _class_key(row: Mapping[str, Any]) -> str:
    return str(row.get("class_key") or row.get("label") or "")


def _quota_values(dashboard: Any) -> dict[tuple[str, pd.Timestamp], tuple[float | None, float | None]]:
    frame = getattr(dashboard, "quota_pl_history_df", None)
    if not isinstance(frame, pd.DataFrame) or frame.empty or "competencia" not in frame:
        return {}
    values = {(_class_key(row), date): (_number(row.get("vl_cota")), _number(row.get("pl")))
              for row in frame.to_dict("records") if (date := _date(row["competencia"])) is not None}
    return {key: value for key, value in values.items() if value != (None, None)}


def _payments(dashboard: Any, labels: Mapping[str, str], *, field: str = "valor_total") -> dict[tuple[str, pd.Timestamp], float]:
    """Sum an identified class's amortizations, never redemptions. A partial
    series of payments per unit cannot stand in for the month's full amount."""
    frame = getattr(dashboard, "event_history_df", None)
    if not isinstance(frame, pd.DataFrame) or frame.empty or not {"competencia", "event_type", field} <= set(frame.columns):
        return {}
    paid: dict[tuple[str, pd.Timestamp], float] = {}
    incomplete = set()
    for row in frame.to_dict("records"):
        date = _date(row["competencia"])
        if date is None or not str(row["event_type"]).startswith("amortiza"):
            continue
        key = (str(row.get("class_key") or labels.get(str(row.get("label")), row.get("label"))), date)
        amount = _number(row.get(field))
        if amount is not None and amount > 0:
            paid[key] = paid.get(key, 0.0) + amount
        elif field == "valor_cota" and (_number(row.get("valor_total")) or 0) > 0:
            incomplete.add(key)
    return {key: amount for key, amount in paid.items() if key not in incomplete}


def _possible_renumbering(dashboard: Any) -> set[tuple[str, pd.Timestamp]]:
    """Identify suspect continuity, never reassign returns from one series to another.

    In some filings several numbered series move at once. Require at least two
    distinct quantities that occur only once on each side, within the same
    fund, seniority and consecutive pair of months, at comparable unit values.
    A reused number is a candidate only if both months have outstanding NAV.
    """
    frame = getattr(dashboard, "quota_pl_history_df", None)
    required = {"competencia", "class_key", "class_macro", "qt_cotas", "vl_cota", "pl"}
    if not isinstance(frame, pd.DataFrame) or not required <= set(frame):
        return set()
    groups = defaultdict(lambda: defaultdict(list))
    for row in frame.to_dict("records"):
        qtd, price = _number(row["qt_cotas"]), _number(row["vl_cota"])
        if (qtd or 0) <= 0 or (price or 0) <= 0 or (_number(row["pl"]) or 0) <= MIN_CLASS_PL:
            continue
        date, macro = _date(row["competencia"]), row["class_macro"]
        if date is not None and macro in {"senior", "mezzanino", "subordinada"}:
            groups[date, macro][qtd].append((_class_key(row), price))
    suspects = set()
    for (date, macro), current in groups.items():
        prior = groups.get((date - pd.DateOffset(months=1), macro))
        if not prior:
            continue
        pairs = []
        for qty in prior.keys() & current.keys():
            if len(prior[qty]) != 1 or len(current[qty]) != 1:
                continue
            (old, first), (new, last) = prior[qty][0], current[qty][0]
            if old != new and .8 <= last / first <= 1.2:
                pairs.append((old, new))
        if len(pairs) >= 2:
            active = {key for rows in current.values() for key, _ in rows}
            existing = {key for rows in prior.values() for key, _ in rows}
            suspects.update((key, date) for key in active & existing & set().union(*pairs))
    return suspects


def _clean_returns(cnpj: str, history: pd.DataFrame, summary: pd.DataFrame, dashboard: Any) -> tuple[pd.DataFrame, pd.DataFrame, list[DataIssue]]:
    if history.empty or not {"competencia", "retorno_mensal_pct"} <= set(history.columns):
        return history, summary, []
    quotas = _quota_values(dashboard)
    reported = {date for _, date in quotas}
    window_start = min(reported, default=None)
    junior = {date for (key, date), (_, net_worth) in quotas.items() if key.startswith("subordinada") and (net_worth or 0) > MIN_CLASS_PL}
    labels = {str(row.get("label")): _class_key(row) for row in history.to_dict("records")}
    renumbered = _possible_renumbering(dashboard)
    breaks: dict[str, set[pd.Timestamp]] = {}
    paid = _payments(dashboard, labels)
    per_unit = _payments(dashboard, labels, field="valor_cota")
    issues, blank = [], []
    unverified: dict[str, set[pd.Timestamp]] = {}
    flagged: dict[str, set[pd.Timestamp]] = {}
    empty: dict[str, set[pd.Timestamp]] = {}
    for index, row in zip(history.index, history.to_dict("records")):
        key, date, value = _class_key(row), _date(row["competencia"]), _number(row["retorno_mensal_pct"])
        if date is None or value is None:
            continue
        macro, month_before = str(row.get("class_macro") or row.get("class_kind") or ""), date - pd.DateOffset(months=1)
        quota, net_worth = quotas.get((key, date), (None, None))
        previous_quota, previous_net_worth = quotas.get((key, month_before), (None, None))
        change = quota_change(quota, previous_quota, previous_net_worth)
        # A subscription or redemption changes the number of quotas. Prefer
        # the actual payment per quota, using the prior balance only as fallback.
        unit = per_unit.get((key, date))
        amortized = 0.
        if change is not None:
            amortized = (unit / previous_quota if unit else paid.get((key, date), 0.) / previous_net_worth) * 100
        listed = (key, date) in quotas or date not in reported
        if value == 0 and window_start is not None and date < window_start:
            # Balances start later than returns: a class without net assets
            # when they start had nothing to earn before.
            listed = (quotas.get((key, window_start), (None, None))[1] or 0) > MIN_CLASS_PL
        # Do not attribute a change in the value of an apparently different
        # instrument to a return, even if the current label has a good match.
        if ((key, date) in renumbered and change is not None
                and abs(value - change - amortized) > max(1., .01 * abs(value))):
            breaks.setdefault(key, set()).add(date)
            issues.append(DataIssue(SERIES_BREAK, cnpj, month_label(date), str(row.get("class_label") or key),
                                    _br(value, 2) + "%", change))
            change, amortized = None, 0.
        reason = return_problem(value, macro, change=change, amortized=amortized, net_worth=net_worth, listed=listed)
        # A payment or redemption may leave zero closing balances. Require
        # both closes to be explicitly zero, without an identified payment.
        if (not reason and value != 0 and previous_net_worth == net_worth == 0
                and previous_quota == quota == 0 and not unit and not paid.get((key, date))):
            reason = "sem_pl"
        if not reason and value == 0 and month_before in reported and (net_worth or 0) > MIN_CLASS_PL >= (previous_net_worth or 0):
            reason = "estreia"
        # Neither a simple difference nor arithmetic addition proves the
        # return (flows and reinvestment dates may differ). Retain the filing.
        uncertain = (not reason and change is not None
                     and abs(value - change - amortized) > max(1., .01 * abs(value)))
        fell = (not reason and not uncertain and not amortized and value < -_RETURN_LIMIT.get(macro, float("inf"))
                and date in junior and change is not None)
        if reason:
            blank.append(index)
            nothing_earned = reason == "estreia" or reason == "sem_pl" and value == 0
            (empty if nothing_earned else flagged).setdefault(key, set()).add(date)
        if uncertain:
            unverified.setdefault(key, set()).add(date)
        if reason or fell or uncertain:
            issues.append(DataIssue(reason or (FALL if fell else UNRECONCILED), cnpj, month_label(date), str(row.get("class_label") or row.get("label") or key),
                                    _br(value, 2) + "%", value if fell else (change if uncertain else (change or 0.0) + amortized),
                                    amortized if uncertain else 0., bool(unit) if uncertain else False))
    if blank:
        history = history.copy()
        history["retorno_mensal_pct"] = pd.to_numeric(history["retorno_mensal_pct"], errors="coerce")
        history.loc[blank, "retorno_mensal_pct"] = float("nan")
    if breaks:
        history = history.copy()
        history["series_interruption"] = [
            _date(row["competencia"]) in breaks.get(_class_key(row), ()) for row in history.to_dict("records")
        ]
    if not summary.empty:
        summary = summary.copy()
        for value_column, status_column, used_column in (("retorno_12m_pct", "trailing_12m_status", "trailing_12m_competencias_utilizadas"),
                                                         ("retorno_ano_pct", "ytd_status", "ytd_competencias_utilizadas")):
            if not {value_column, status_column} <= set(summary.columns):
                continue
            values, windows, unconfirmed_totals = [], [], []
            for row in summary.to_dict("records"):
                key = _class_key(row)
                used = [part.strip() for part in str(row.get(used_column) or "").split(",") if "/" in part]
                # A zero filed before the class had quotas, or in its first
                # month, adds nothing to the return and would add months to
                # the CDI it is compared with.
                counted = [part for part in used if _date(part) not in empty.get(key, set())]
                # An accumulated return is as good as its worst month; without
                # net assets in the period there is nothing to accumulate.
                invalid = (str(row.get(status_column)) in {"sem_base_pl", "incompleto"} or bool(used) and not counted
                           or any(_date(part) in flagged.get(key, set()) for part in counted))
                if key in breaks:
                    dates = [stamp for part in counted if (stamp := _date(part)) is not None]
                    if dates and any(min(dates) < changed <= max(dates) for changed in breaks[key]):
                        invalid = True
                # Keep the monthly return and the arithmetic result (in the
                # calculation notes). Neither supports a comparable cumulative
                # performance or spread until the quota flows reconcile.
                uncertain_period = any(_date(part) in unverified.get(key, ()) for part in counted)
                original = _number(row.get(value_column))
                unconfirmed_totals.append(original if uncertain_period and not invalid else None)
                values.append(None if invalid or uncertain_period else original)
                windows.append(", ".join(counted))
            summary[value_column] = pd.to_numeric(pd.Series(values, index=summary.index), errors="coerce")
            if any(v is not None for v in unconfirmed_totals):
                summary[value_column.removesuffix("_pct") + "_sem_conciliacao_pct"] = pd.Series(
                    unconfirmed_totals, index=summary.index, dtype=float)
            if used_column in summary:
                summary[used_column] = pd.Series(windows, index=summary.index, dtype=object)
    return history, summary, issues


# ---- Entry point ------------------------------------------------------------

def _clean_cohorts(frame: pd.DataFrame, mask: _AgeingMask, cutoff=None) -> pd.DataFrame:
    """A vintage is read in a later month: no value when that month has no
    reliable split by age."""
    from services.meli_credit_monitor import COHORT_STEPS

    if frame.empty or not {"cohort_dt", "mes_ciclo", "valor_pct"} <= set(frame):
        return frame
    lags = {label: lag for label, _, lag in COHORT_STEPS}
    observed = pd.Series([None if (date := _date(month)) is None or step not in lags else date + pd.DateOffset(months=lags[step])
                          for month, step in zip(frame["cohort_dt"], frame["mes_ciclo"], strict=True)], index=frame.index, dtype=object)
    if cutoff is not None:
        keep = observed.notna() & (observed <= cutoff)
        if not keep.all():
            frame, observed = frame.loc[keep].copy(), observed.loc[keep]
    rows = observed.isin(mask.split)
    base = frame["cohort_dt"].map(_date).isin(mask.total | mask.maturities)
    if not rows.any() and not base.any():
        return frame
    out = frame.copy()
    _blank(out, rows, ("valor_pct", "numerador"))
    _blank(out, base, ("valor_pct", "denominador"))
    return out


def _with(container: Any, **changes: Any) -> Any:
    if container is None or not changes:
        return container
    if is_dataclass(container) and not isinstance(container, type):
        return replace(container, **changes)
    out = copy(container)
    for name, value in changes.items():
        setattr(out, name, value)
    return out


def _table(container: Any, name: str) -> dict[str, pd.DataFrame]:
    return {str(key): frame for key, frame in (getattr(container, name, None) or {}).items() if isinstance(frame, pd.DataFrame)}


def _changed(container: Any, tables: Mapping[str, Any]) -> dict[str, Any]:
    """Only the tables with a frame that was replaced, so that an analysis
    without contradictions goes on as the same object."""
    out = {}
    for name, value in tables.items():
        filed = getattr(container, name, None)
        if isinstance(value, dict) and isinstance(filed, Mapping):
            if any(frame is not filed.get(key) for key, frame in value.items()):
                out[name] = {**filed, **value}
        elif hasattr(container, name) and not isinstance(value, dict):
            out[name] = value
    return out


def _material_gaps(gaps: Mapping[pd.Timestamp, tuple], frame: pd.DataFrame, basket: Any) -> frozenset[pd.Timestamp]:
    """Months in which what one fund left out would show in the basket."""
    if not isinstance(basket, pd.DataFrame) or not {"competencia", "carteira_bruta"} <= set(basket.columns):
        return frozenset()
    total = {_date(month): _number(value) for month, value in zip(basket["competencia"], basket["carteira_bruta"], strict=True)}
    own = {_date(month): _number(value) for month, value in zip(frame["competencia"], frame["carteira_bruta"], strict=True)}
    return frozenset(date for date, (balance, *_) in gaps.items()
                     if (own.get(date - pd.offsets.MonthBegin()) or 0) - balance > _MATERIAL * (total.get(date) or 0))


def clean_for_presentation(outputs: Any, monitor_outputs: Any, dashboards: Mapping[str, Any] | None = None,
                           ) -> tuple[Any, Any, tuple[DataIssue, ...]]:
    """Copies of the analytical outputs with contradictory figures as N/D.

    Source values are immutable. A basket has a gap in the same metric
    and month as its component, without silently changing the perimeter.
    """
    dashboards = dashboards or {}
    monthly, monitor = _table(outputs, "fund_monthly"), _table(monitor_outputs, "fund_monitor")
    cohorts = _table(monitor_outputs, "fund_cohorts")
    cutoff = _date((getattr(outputs, "metadata", None) or {}).get("display_period_end"))
    issues: list[DataIssue] = []
    masks = []
    basket = getattr(outputs, "consolidated_monthly", None)
    for cnpj, frame in monthly.items():
        gaps = portfolio_gaps(frame, getattr(dashboards.get(cnpj), "asset_history_df", None))
        ageing = _ageing_mask(cnpj, frame, issues)
        gap = _gap_mask(cnpj, gaps, issues)
        mask = _AgeingMask.union([ageing or _AgeingMask.union([]), gap]) if gap else ageing
        if mask is None:
            if cutoff is not None and cnpj in cohorts:
                cohorts[cnpj] = _clean_cohorts(cohorts[cnpj], _AgeingMask.union([]), cutoff)
            continue
        if ageing is not None:
            masks.append(ageing)
        if gap is not None and (dates := _material_gaps(gaps, frame, basket)):
            masks.append(_AgeingMask(dates, dates, dates, dates, dates))
        monthly[cnpj] = _clean_ageing(frame, mask)
        if cnpj in monitor:
            monitor[cnpj] = _clean_ageing(monitor[cnpj], mask)
        if cnpj in cohorts:
            cohorts[cnpj] = _clean_cohorts(cohorts[cnpj], mask, cutoff)
    history, summary = _table(outputs, "fund_return_history"), _table(outputs, "fund_return_summary")
    for cnpj, frame in history.items():
        if cnpj in monthly and monthly[cnpj].empty:
            continue  # this fund is outside the displayed perimeter
        history[cnpj], cleaned, found = _clean_returns(cnpj, frame, summary.get(cnpj, pd.DataFrame()), dashboards.get(cnpj))
        if cnpj in summary:
            summary[cnpj] = cleaned
        issues.extend(found)
    changes = {"fund_monthly": monthly, "fund_return_history": history, "fund_return_summary": summary}
    monitor_changes: dict[str, Any] = {"fund_monitor": monitor, "fund_cohorts": cohorts}
    if masks:
        consolidated = _AgeingMask.union(masks)
        for container, name, target in ((outputs, "consolidated_monthly", changes), (monitor_outputs, "consolidated_monitor", monitor_changes)):
            frame = getattr(container, name, None)
            if isinstance(frame, pd.DataFrame):
                target[name] = _clean_ageing(frame, consolidated)
    if (masks or cutoff is not None) and isinstance(getattr(monitor_outputs, "consolidated_cohorts", None), pd.DataFrame):
        monitor_changes["consolidated_cohorts"] = _clean_cohorts(
            monitor_outputs.consolidated_cohorts, _AgeingMask.union(masks), cutoff)
    return (_with(outputs, **_changed(outputs, changes)), _with(monitor_outputs, **_changed(monitor_outputs, monitor_changes)), tuple(issues))


def clean_dashboard(dashboard: Any, filed: pd.DataFrame, cleaned: pd.DataFrame) -> Any:
    """The IME series, blank in the same months as its base."""
    if dashboard is None or filed.empty or cleaned.empty or "competencia" not in filed:
        return dashboard

    def blanked(column: str) -> set[pd.Timestamp]:
        if column not in filed or column not in cleaned:
            return set()
        before, after = pd.to_numeric(filed[column], errors="coerce"), pd.to_numeric(cleaned[column], errors="coerce")
        return {_date(month) for month in filed.loc[(before.notna() & after.isna()).to_numpy(), "competencia"]}

    changes, lost = {}, blanked("npl_over1")
    for name, months, columns in (
        ("default_history_df", lost, ("inadimplencia_pct", "inadimplencia_total", "inadimplencia_pct_pl", "cobertura_pct")),
        ("default_aging_history_df", blanked("atraso_ate30"), ("percentual_inadimplencia", "valor")),
        ("default_buckets_history_df", blanked("atraso_ate30"), ("valor",)),
        ("default_over_history_df", blanked("atraso_ate30"), ("percentual", "valor")),
    ):
        frame = getattr(dashboard, name, None)
        if months and isinstance(frame, pd.DataFrame) and not frame.empty and "competencia" in frame:
            frame = frame.copy()
            dates = frame["competencia"].map(_date)
            rows = dates.isin(months)
            if name == "default_over_history_df" and "ordem" in frame:
                # The total overdue ("> 1 dia") does not depend on the split.
                rows &= frame["ordem"].ne(1) | dates.isin(lost)
            _blank(frame, rows, columns)
            changes[name] = frame
    summary = getattr(dashboard, "summary", None)
    if isinstance(summary, Mapping) and _date(getattr(dashboard, "latest_competencia", None)) in lost:
        changes["summary"] = {key: None if key in {"inadimplencia_pct", "inadimplencia_total", "inadimplencia_pct_pl",
                                                   "cobertura_pct"} else value for key, value in summary.items()}
    return _with(dashboard, **changes)


# ---- Sentences for the slide --------------------------------------------------

def month_ranges(months: Iterable[str]) -> str:
    """"jan/26, mar/26 a mai/26" from month labels in any order."""
    dates = sorted({pd.Timestamp(2000 + int(label[4:]), _MONTHS.index(label[:3]) + 1, 1) for label in months})
    runs: list[list[pd.Timestamp]] = []
    for date in dates:
        if runs and date == runs[-1][-1] + pd.DateOffset(months=1):
            runs[-1].append(date)
        else:
            runs.append([date])
    parts = []
    for run in runs:
        if len(run) < 3:
            parts.extend(map(month_label, run))
        else:
            parts.append(f"{month_label(run[0])} a {month_label(run[-1])}")
    return parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " e " + parts[-1] if parts else ""


def ageing_sentence(issues: Iterable[DataIssue]) -> str:
    """One fund: which months have no value by age, and why."""
    found = [issue for issue in issues if issue.kind in {"faixas", "saldo"}]
    if any(issue.kind == "saldo" for issue in found):
        return f"Vencidos por faixa N/D em {month_ranges(issue.month for issue in found)}. Os saldos têm inconsistências descritas nas notas."
    if not found:
        return ""
    buckets = {issue.subject for issue in found}
    if buckets == {""}:
        why = "não traz saldo vencido, que os meses vizinhos abrem por faixa"
    else:
        why = "traz todo o saldo vencido " + (f"na faixa {found[0].subject}" if len(buckets) == 1 else "numa só faixa")
    return f"Atraso por faixa N/D em {month_ranges(issue.month for issue in found)}: o informe {why}."


def portfolio_gap_sentence(issues: Iterable[DataIssue], names: Mapping[str, str] | None = None) -> str:
    """Months without the receivables, and where the report put the balance."""
    found = [issue for issue in issues if issue.kind == "carteira"]
    if not found:
        return ""
    if names is None:
        return " ".join(f"Carteira N/D em {issue.month}: o informe traz {issue.original}"
                        + (f" e {issue.subject}" if issue.subject else "") + "." for issue in found)
    who = "; ".join(f"{names.get(cnpj, cnpj)} ({month_ranges(i.month for i in found if i.cnpj == cnpj)})"
                    for cnpj in dict.fromkeys(issue.cnpj for issue in found))
    return f"Carteira N/D em {who}: saldo informado incompatível com os meses vizinhos. Valores nas notas."


def funds_ageing_sentence(issues: Iterable[DataIssue], names: Mapping[str, str]) -> str:
    """Several funds side by side: who has months without a value by age."""
    months: dict[str, list[str]] = {}
    for issue in issues:
        if issue.kind in {"faixas", "saldo"} and issue.cnpj in names:
            months.setdefault(issue.cnpj, []).append(issue.month)
    if not months:
        return ""
    if len(months) <= 3:
        who = "; ".join(f"{names[cnpj]} ({month_ranges(found)})" for cnpj, found in months.items())
        return f"Faixas de atraso sem conciliação em {who}. Valores originais nas notas."
    return f"{len(months)} fundos têm meses sem abertura confiável do atraso. Valores originais nas notas."


def return_sentence(issues: Iterable[DataIssue], *, funds: bool = False) -> str:
    """Which returns are N/D because of the filed value."""
    found = [issue for issue in issues if issue.kind in LOST_RETURNS]
    if not found:
        return ""
    by_reason = {reason: {(issue.cnpj, issue.subject) for issue in found if issue.kind == reason} for reason in LOST_RETURNS}
    reasons = {reason: names for reason, names in by_reason.items() if names}
    series = set().union(*reasons.values())
    if len(series) == 1 and not funds:
        months = month_ranges(issue.month for issue in found)
        head = f"Retorno N/D em {next(iter(series))[1]} ({months}). "
    else:
        head = f"Retorno N/D em {_series_count(series, funds=funds)}. "
    if len(reasons) == 1:
        return head + RETURN_REASONS[next(iter(reasons))].capitalize() + "."
    quota, paid = reasons["cota"], reasons["amortizacao"]
    both = len(quota & paid)
    text = (f"A cota não confirma o retorno em {_series_count(quota, funds=False)} "
            f"e a amortização ficou fora do cálculo em {_series_count(paid, funds=False)}.")
    if both and len(series) > 1:
        text += f" Os dois casos ocorrem em {both} {'série' if both == 1 else 'séries'}."
    return head + text


def _series_count(series: set[tuple[str, str]], *, funds: bool) -> str:
    count = len({cnpj for cnpj, _ in series})
    return f"{len(series)} {'série' if len(series) == 1 else 'séries'}" + (f" de {count} {'fundo' if count == 1 else 'fundos'}" if funds else "")


def fall_sentence(issues: Iterable[DataIssue], *, funds: bool = False) -> str:
    """Senior or mezzanine losses that the slide shows as filed."""
    found = [issue for issue in issues if issue.kind == FALL]
    if not found:
        return ""
    worst = min(found, key=lambda issue: issue.amount)
    series = {(issue.cnpj, issue.subject) for issue in found}
    if funds or len(series) > 2:
        who, where = _series_count(series, funds=funds), f", até {worst.original} em {worst.month}"
    else:
        who, where = " e ".join(sorted(subject for _, subject in series)), f" ({worst.original} em {worst.month})"
    verb = "teve" if len(series) == 1 else "tiveram"
    return f"{who} {verb} queda de cota{where} com PL positivo na subordinada. O informe não registra amortização no mês."


def issue_notes(issues: Iterable[DataIssue], names: Mapping[str, str]) -> list[str]:
    """The filed values, for the notes."""
    lines = []
    without_net_worth: dict[tuple[str, str], list[str]] = {}
    first_months: dict[tuple[str, str], list[str]] = {}
    for issue in issues:
        name = names.get(issue.cnpj, issue.cnpj)
        if issue.kind == "faixas":
            lines.append(f"{name} · {issue.month}: {issue.original}" + (f", todos na faixa {issue.subject}." if issue.subject else ", sem abertura por faixa."))
        elif issue.kind == "saldo":
            lines.append(f"{name} · {issue.month}: {issue.original}, {issue.subject}.")
        elif issue.kind == "carteira":
            lines.append(f"{name} · {issue.month}: {issue.original}" + (f"; {issue.subject}" if issue.subject else "")
                         + ". O saldo volta no mês seguinte acima das aquisições informadas. Carteira e indicadores do mês exibidos como N/D.")
        elif issue.kind == "prazos":
            lines.append(f"{name} · {issue.month}: todo o saldo a vencer informado acima de 1.080 dias; duration sem valor.")
        elif issue.kind == "sem_pl" and issue.original and issue.original != "0,00%":
            lines.append(f"{name} · {issue.subject} · {issue.month}. Retorno informado de {issue.original} "
                         "sem PL suficiente para a conferência. Exibido como N/D.")
        elif issue.kind == "sem_pl":
            without_net_worth.setdefault((name, issue.subject), []).append(issue.month)
        elif issue.kind == "estreia":
            first_months.setdefault((name, issue.subject), []).append(issue.month)
        elif issue.kind == SERIES_BREAK:
            lines.append(f"{name} · {issue.subject} · {issue.month}. Retorno informado de {issue.original}. "
                         "Duas ou mais quantidades de cotas aparecem sob outras séries em meses consecutivos. "
                         "A variação da cota sob o mesmo número diverge do retorno após considerar amortizações. "
                         "Os acumulados que atravessam essa mudança ficam indisponíveis.")
        elif issue.kind == UNRECONCILED:
            basis = "da cota anterior" if issue.per_unit else "do PL anterior da série"
            payment = (f"A amortização equivale a {_br(issue.payment_pct, 2)}% {basis}." if issue.payment_pct
                       else "Sem amortização identificada para a série.")
            lines.append(f"{name} · {issue.subject} · {issue.month}: retorno informado de {issue.original}, "
                         f"variação da cota de {_br(issue.amount, 2)}%. {payment} Mantido o retorno do informe.")
        elif issue.kind == FALL:
            lines.append(f"{name} · {issue.subject} · {issue.month}: retorno de {issue.original}, confirmado pela cota e mantido; "
                         "subordinada com PL positivo e sem amortização no informe.")
        else:
            total = f" Variação da cota mais amortização: {_br(issue.amount, 2)}%." if issue.kind == "amortizacao" else ""
            lines.append(f"{name} · {issue.subject} · {issue.month}: retorno informado de {issue.original}; {RETURN_REASONS[issue.kind]}.{total}")
    lines.extend(f"{name} · {subject}: sem PL suficiente em {month_ranges(months)}. Retorno sem base exibido como N/D."
                 for (name, subject), months in without_net_worth.items())
    lines.extend(f"{name} · {subject}: primeiro mês em {month_ranges(months)}; retorno informado de 0,00% exibido como N/D."
                 for (name, subject), months in first_months.items())
    return lines
