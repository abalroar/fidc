from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Iterable

import pandas as pd

from services.fundonet_dashboard import (
    OFFICIAL_PL_PATH,
    _build_event_history,
    _competencia_sort_key,
    _extract_competencias,
    _get_wide_series,
)
from services.ime_loader import DEFAULT_PORTABLE_CACHE_ROOT, DEFAULT_RUNTIME_CACHE_ROOT, materialize_latest_portable_cache_for_cnpj
from services.ime_manifest_index import ImeManifestIndex, load_ime_manifest_index
from services.waterfall_schedule import only_digits

_EVENT_BASE_PATH = "DOC_ARQ/LISTA_INFORM/OUTRAS_INFORM/CAPTA_RESGA_AMORTI/"
_EVENT_VALUE_FIELDS = ("QT_COTAS", "VL_TOTAL", "VL_COTA")
_EVENT_LIST_COLUMNS = ("competencia", "list_group_path", "list_index", "tag", "valor_excel")


@dataclass(frozen=True)
class CloudwalkPlWaterfall:
    summary_df: pd.DataFrame
    by_fund_df: pd.DataFrame
    steps_df: pd.DataFrame


def build_cloudwalk_pl_waterfall(
    cnpjs: Iterable[str],
    *,
    fund_names: dict[str, str] | None = None,
    year: int | None = None,
    end_date: date | None = None,
    cache_root: str | Path = DEFAULT_RUNTIME_CACHE_ROOT,
    portable_cache_root: str | Path | None = DEFAULT_PORTABLE_CACHE_ROOT,
) -> CloudwalkPlWaterfall:
    runtime_cache_root = Path(cache_root)
    portable_root = Path(portable_cache_root) if portable_cache_root is not None else None
    cnpj_list = sorted({only_digits(cnpj) for cnpj in cnpjs if only_digits(cnpj)})
    names = {only_digits(key): value for key, value in (fund_names or {}).items()}
    target_year = int(year or (end_date.year if end_date else date.today().year))
    start_comp = f"12/{target_year - 1}"
    max_end_comp = f"{(end_date.month if end_date else 12):02d}/{target_year}" if end_date else f"12/{target_year}"

    rows: list[dict[str, object]] = []
    manifest_index = load_ime_manifest_index(runtime_cache_root)
    for cnpj in cnpj_list:
        fund_name = names.get(cnpj, cnpj)
        cached = _find_latest_cached_ime(cnpj, runtime_cache_root, manifest_index=manifest_index)
        if cached is None and portable_root is not None:
            materialized = materialize_latest_portable_cache_for_cnpj(
                cnpj,
                runtime_cache_root=runtime_cache_root,
                portable_cache_root=portable_root,
            )
            if materialized is not None:
                manifest_index = load_ime_manifest_index(runtime_cache_root)
                cached = _find_latest_cached_ime(cnpj, runtime_cache_root, manifest_index=manifest_index)
        if cached is None:
            rows.append(_empty_row(fund_name, cnpj, start_comp, max_end_comp, "Sem IME em cache."))
            continue
        rows.append(_fund_waterfall_row(fund_name, cnpj, cached, start_comp=start_comp, max_end_comp=max_end_comp))

    by_fund_df = pd.DataFrame(rows)
    if by_fund_df.empty:
        by_fund_df = pd.DataFrame(columns=_by_fund_columns())
    summary = {
        "pl_inicial": _sum(by_fund_df, "pl_inicial"),
        "captacoes": _sum(by_fund_df, "captacoes"),
        "resgates": _sum(by_fund_df, "resgates"),
        "amortizacoes": _sum(by_fund_df, "amortizacoes"),
        "accrual_rentabilidade_residual": _sum(by_fund_df, "accrual_rentabilidade_residual"),
        "pl_final": _sum(by_fund_df, "pl_final"),
        "fundos": int(len(by_fund_df.index)),
        "fundos_com_ime": int(pd.to_numeric(by_fund_df.get("pl_final"), errors="coerce").fillna(0.0).gt(0).sum()),
        "start_comp": start_comp,
        "max_end_comp": max_end_comp,
    }
    summary_df = pd.DataFrame([summary])
    steps_df = _steps_frame(summary)
    return CloudwalkPlWaterfall(summary_df=summary_df, by_fund_df=by_fund_df, steps_df=steps_df)


def _fund_waterfall_row(
    fund_name: str,
    cnpj: str,
    cached: dict[str, object],
    *,
    start_comp: str,
    max_end_comp: str,
) -> dict[str, object]:
    cache_dir = Path(str(cached["cache_dir"]))
    wide_path = cache_dir / str(cached["wide_csv_path"])
    listas_path = cache_dir / str(cached["listas_csv_path"])
    wide_df = pd.read_csv(wide_path, dtype="object")
    listas_df = (
        pd.read_csv(listas_path, dtype="object", usecols=lambda column: column in _EVENT_LIST_COLUMNS)
        if listas_path.exists()
        else pd.DataFrame()
    )
    competencias = [
        competencia
        for competencia in _extract_competencias(wide_df)
        if _competencia_sort_key(competencia) <= _competencia_sort_key(max_end_comp)
    ]
    if not competencias:
        return _empty_row(fund_name, cnpj, start_comp, max_end_comp, "Sem competências no intervalo.")

    wide_lookup = wide_df.set_index("tag_path")
    pl_series = pd.to_numeric(_get_wide_series(wide_lookup, competencias, OFFICIAL_PL_PATH), errors="coerce")
    available = pl_series.dropna()
    if available.empty:
        return _empty_row(fund_name, cnpj, start_comp, max_end_comp, "Sem PL oficial no IME.")

    start_candidates = [comp for comp in available.index if _competencia_sort_key(comp) <= _competencia_sort_key(start_comp)]
    effective_start = start_candidates[-1] if start_candidates else available.index[0]
    end_candidates = [comp for comp in available.index if _competencia_sort_key(comp) <= _competencia_sort_key(max_end_comp)]
    effective_end = end_candidates[-1] if end_candidates else available.index[-1]
    if _competencia_sort_key(effective_end) < _competencia_sort_key(effective_start):
        effective_start = available.index[0]

    pl_inicial = float(pl_series.loc[effective_start])
    pl_final = float(pl_series.loc[effective_end])
    start_ord, end_ord = _competencia_ordinal(effective_start), _competencia_ordinal(effective_end)
    period_events = _period_event_history(
        wide_df=wide_df,
        listas_df=listas_df,
        competencias=[comp for comp in competencias if start_ord < _competencia_ordinal(comp) <= end_ord],
    )
    captacoes = _event_sum(period_events, "emissao")
    resgates = _event_sum(period_events, "resgate")
    amortizacoes = _event_sum(period_events, "amortizacao")
    residual = pl_final - pl_inicial - captacoes + resgates + amortizacoes
    return {
        "fund_name": fund_name,
        "short_name": _short_name(fund_name),
        "cnpj": cnpj,
        "start_comp": effective_start,
        "end_comp": effective_end,
        "pl_inicial": round(pl_inicial, 2),
        "captacoes": round(captacoes, 2),
        "resgates": round(resgates, 2),
        "amortizacoes": round(amortizacoes, 2),
        "accrual_rentabilidade_residual": round(residual, 2),
        "pl_final": round(pl_final, 2),
        "event_rows": len(period_events),
        "source": str(cache_dir),
        "status": "ok",
    }


def _period_event_history(
    *,
    wide_df: pd.DataFrame,
    listas_df: pd.DataFrame,
    competencias: list[str],
) -> pd.DataFrame:
    """Histórico de eventos do dashboard nas competências pedidas.

    Rótulo, ordem e duplicidade ficam todos em `_build_event_history`. Aqui só
    saem da entrada os meses e os blocos (captação sênior, por exemplo) em que
    todo valor é zero ou vazio: a função trata cada mês e bloco em separado e
    descarta essas linhas no fim.
    """

    if not competencias:
        return pd.DataFrame()
    wide_events = wide_df[wide_df["tag_path"].str.startswith(_EVENT_BASE_PATH, na=False)]
    parts = wide_events["tag_path"].str.rsplit("/", n=1)
    blocks, fields = parts.str[0], parts.str[1]
    has_value = wide_events.loc[fields.isin(_EVENT_VALUE_FIELDS), competencias].apply(_is_nonzero)
    active_blocks = set(blocks[has_value.index[has_value.any(axis=1)]])
    active_months = {competencia for competencia in competencias if has_value[competencia].any()}
    if not listas_df.empty:
        listas_df = listas_df[
            listas_df["competencia"].isin(competencias)
            & listas_df["list_group_path"].str.startswith(_EVENT_BASE_PATH, na=False)
        ]
        with_value = listas_df[listas_df["tag"].isin(_EVENT_VALUE_FIELDS) & _is_nonzero(listas_df["valor_excel"])]
        active_blocks.update(with_value["list_group_path"])
        active_months.update(with_value["competencia"])
        listas_df = listas_df[
            listas_df["list_group_path"].isin(active_blocks) & listas_df["competencia"].isin(active_months)
        ]
    if not active_blocks:
        return pd.DataFrame()
    return _build_event_history(
        wide_lookup=wide_events[blocks.isin(active_blocks)].set_index("tag_path"),
        listas_df=listas_df,
        competencias=[competencia for competencia in competencias if competencia in active_months],
    )


def _is_nonzero(values: pd.Series) -> pd.Series:
    return pd.to_numeric(values, errors="coerce").fillna(0.0).ne(0)


def _event_sum(event_history: pd.DataFrame, event_type: str) -> float:
    if event_history.empty:
        return 0.0
    subset = event_history[event_history["event_type"].eq(event_type)]
    if subset.empty or "valor_total" not in subset.columns:
        return 0.0
    return float(pd.to_numeric(subset["valor_total"], errors="coerce").fillna(0.0).sum())


def _steps_frame(summary: dict[str, object]) -> pd.DataFrame:
    rows = [
        ("PL inicial", float(summary["pl_inicial"]), "total"),
        ("Captações", float(summary["captacoes"]), "relative"),
        ("Resgates", -float(summary["resgates"]), "relative"),
        ("Amortizações", -float(summary["amortizacoes"]), "relative"),
        ("Accrual / rentab.", float(summary["accrual_rentabilidade_residual"]), "relative"),
        ("PL final", float(summary["pl_final"]), "total"),
    ]
    return pd.DataFrame(rows, columns=["etapa", "valor", "measure"])


def _find_latest_cached_ime(
    cnpj: str,
    cache_root: Path,
    *,
    manifest_index: ImeManifestIndex | None = None,
) -> dict[str, object] | None:
    if manifest_index is None:
        manifest_index = load_ime_manifest_index(cache_root)
    candidates: list[dict[str, object]] = []
    for entry in manifest_index.get(cnpj, ()):
        files = entry.content.files
        wide = files.get("wide_csv_path")
        if not wide or not (entry.cache_dir / str(wide)).exists():
            continue
        competencias = entry.content.competencias
        latest_comp = max(competencias, key=_competencia_sort_key) if competencias else ""
        candidates.append(
            {
                "cache_dir": entry.cache_dir,
                "wide_csv_path": wide,
                "listas_csv_path": files.get("listas_csv_path") or "estruturas_lista.csv",
                "latest_competencia": latest_comp,
            }
        )
    if not candidates:
        return None
    return max(candidates, key=lambda item: _competencia_sort_key(str(item.get("latest_competencia") or "01/1900")))


def _competencia_ordinal(label: str) -> int:
    year, month = _competencia_sort_key(label)
    return year * 12 + month


def _empty_row(fund_name: str, cnpj: str, start_comp: str, end_comp: str, status: str) -> dict[str, object]:
    return {
        "fund_name": fund_name,
        "short_name": _short_name(fund_name),
        "cnpj": cnpj,
        "start_comp": start_comp,
        "end_comp": end_comp,
        "pl_inicial": 0.0,
        "captacoes": 0.0,
        "resgates": 0.0,
        "amortizacoes": 0.0,
        "accrual_rentabilidade_residual": 0.0,
        "pl_final": 0.0,
        "event_rows": 0,
        "source": "",
        "status": status,
    }


def _by_fund_columns() -> list[str]:
    return list(_empty_row("", "", "", "", "").keys())


def _sum(frame: pd.DataFrame, column: str) -> float:
    if frame.empty or column not in frame.columns:
        return 0.0
    return float(pd.to_numeric(frame[column], errors="coerce").fillna(0.0).sum())


def _short_name(name: str) -> str:
    text = str(name or "").upper()
    for token in [
        "CLOUDWALK",
        "FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS",
        "FUNDO DE INVESTIMENTO EM DIREITOS CREDITÓRIOS RESPONSABILIDADE LIMITADA",
        "FIDC",
        "SEGMENTO MEIOS DE PAGAMENTO",
        "RESPONSABILIDADE LIMITADA",
    ]:
        text = text.replace(token, " ")
    return " ".join(text.title().split()) or str(name or "")
