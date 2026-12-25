from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Iterable

import numpy as np
import pandas as pd

from services.fundonet_dashboard import (
    OFFICIAL_PL_PATH,
    _build_class_identity,
    _competencia_sort_key,
    _extract_competencias,
    _get_wide_series,
    _resolve_class_label,
    class_display_sort_key,
)
from services.ime_loader import DEFAULT_PORTABLE_CACHE_ROOT, DEFAULT_RUNTIME_CACHE_ROOT, materialize_latest_portable_cache_for_cnpj
from services.ime_manifest_index import ImeManifestIndex, load_ime_manifest_index
from services.waterfall_schedule import only_digits

_EVENT_BASE_PATH = "DOC_ARQ/LISTA_INFORM/OUTRAS_INFORM/CAPTA_RESGA_AMORTI/"
# Blocos do informe -> (tipo do evento, classe), na ordem de `_build_event_history`.
_EVENT_BLOCKS = {
    "CAPT_MES/CLASSE_SENIOR": ("emissao", "senior"),
    "CAPT_MES/CLASSE_SUBORD": ("emissao", "subordinada"),
    "RESG_MES/CLASSE_SENIOR": ("resgate", "senior"),
    "RESG_MES/CLASSE_SUBORD": ("resgate", "subordinada"),
    "AMORT/CLASSE_SENIOR": ("amortizacao", "senior"),
    "AMORT/CLASSE_SUBORD": ("amortizacao", "subordinada"),
}
_EVENT_LABELS = {"senior": ("Senior", ("SERIE",)), "subordinada": ("Subordinada", ("TIPO", "SERIE"))}
_EVENT_VALUES = {
    "emissao": ("QT_COTAS", "VL_TOTAL"),
    "resgate": ("QT_COTAS", "VL_TOTAL"),
    "amortizacao": ("VL_COTA", "VL_TOTAL"),
}
_EVENT_NUMERIC_FIELDS = ("VL_TOTAL", "QT_COTAS", "VL_COTA")
_EVENT_LIST_COLUMNS = ["competencia", "list_group_path", "list_index", "tag", "valor_excel"]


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
    period_events = _period_events(
        wide_df=wide_df,
        listas_df=listas_df,
        competencias=[comp for comp in competencias if start_ord < _competencia_ordinal(comp) <= end_ord],
    )
    captacoes, resgates, amortizacoes = (
        float(np.array([value for event_type, value in period_events if event_type == wanted], dtype=float).sum())
        for wanted in ("emissao", "resgate", "amortizacao")
    )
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


def _period_events(
    *,
    wide_df: pd.DataFrame,
    listas_df: pd.DataFrame,
    competencias: list[str],
) -> list[tuple[str, float]]:
    """Tipo e valor dos eventos de cota nas competências pedidas.

    São as linhas de `fundonet_dashboard._build_event_history`, com as mesmas
    regras de rótulo, ordem e duplicidade, sem montar um DataFrame por grupo.
    """

    # Chave: competência, origem (0 = campo único, 1 = lista), bloco, caminho e item.
    items: dict[tuple[str, int, str, str, str], dict[str, object]] = {}
    wide_events = wide_df[wide_df["tag_path"].str.startswith(_EVENT_BASE_PATH, na=False)].drop_duplicates("tag_path")
    for path, *values in wide_events[["tag_path", *competencias]].itertuples(index=False, name=None):
        block, _, field = path.removeprefix(_EVENT_BASE_PATH).rpartition("/")
        if block not in _EVENT_BLOCKS:
            continue
        event_type, class_kind = _EVENT_BLOCKS[block]
        if field in (*_EVENT_LABELS[class_kind][1], *_EVENT_VALUES[event_type]):
            for competencia, value in zip(competencias, values):
                items.setdefault((competencia, 0, block, "", ""), {})[field] = value
    if not listas_df.empty:
        listas = listas_df[listas_df["competencia"].isin(competencias)].dropna(subset=_EVENT_LIST_COLUMNS)
        blocks = {path: block for path in listas["list_group_path"].unique() for block in _EVENT_BLOCKS if block in path}
        listas = listas.loc[listas["list_group_path"].isin(blocks), _EVENT_LIST_COLUMNS]
        for competencia, path, list_index, tag, value in listas.itertuples(index=False, name=None):
            items.setdefault((competencia, 1, blocks[path], path, list_index), {}).setdefault(tag, value)
    if not items:
        return []

    raw = pd.Series([item.get(field) for item in items.values() for field in _EVENT_NUMERIC_FIELDS], dtype="object")
    numeric = pd.to_numeric(raw, errors="coerce").to_numpy(dtype=float).reshape(-1, len(_EVENT_NUMERIC_FIELDS))
    reported = ~np.isnan(numeric).all(axis=1)
    numeric = np.where(np.isnan(numeric), 0.0, numeric)
    nonzero = np.abs(numeric).sum(axis=1) > 0

    # Um grupo todo zerado não deixa linha no resultado. Nos demais, a linha
    # zerada continua valendo: ela pode substituir uma duplicada com valor.
    with_value = {(key[0], key[2]) for key, has_value in zip(items, nonzero) if has_value}
    order = {block: position for position, block in enumerate(_EVENT_BLOCKS)}
    ordered = []
    for index, (key, item) in enumerate(items.items()):
        competencia, origin, block, path, list_index = key
        if not reported[index] or (competencia, block) not in with_value:
            continue
        labels = (None if pd.isna(item.get(field)) else str(item[field]) for field in ("TIPO", "SERIE"))
        identity, sort_key = _event_class_identity(_EVENT_BLOCKS[block][1], *labels, list_index or None)
        ordered.append(
            ((_competencia_ordinal(competencia), sort_key, origin, order[block], path, list_index), (competencia, block, identity), index)
        )
    latest: dict[tuple[object, ...], int] = {}
    for _, group, index in sorted(ordered):
        latest.pop(group, None)
        latest[group] = index
    blocks_by_index = [key[2] for key in items]
    return [(_EVENT_BLOCKS[blocks_by_index[index]][0], float(numeric[index, 0])) for index in latest.values() if nonzero[index]]


@lru_cache(maxsize=4096)
def _event_class_identity(
    class_kind: str,
    tipo: str | None,
    serie: str | None,
    list_index: str | None,
) -> tuple[tuple[str, str], tuple[object, ...]]:
    """Identidade (chave e rótulo) e ordem da classe, pelas regras do dashboard."""

    default_label, label_fields = _EVENT_LABELS[class_kind]
    row: dict[str, object] = {"class_kind": class_kind, "TIPO": tipo, "SERIE": serie, "list_index": list_index}
    row["label"] = _resolve_class_label(
        row=row,  # type: ignore[arg-type]
        class_kind=class_kind,
        default_label=default_label,
        label_fields=label_fields,
    )
    row.update(_build_class_identity(row=row, class_kind=class_kind, default_label=default_label))  # type: ignore[arg-type]
    row["label"] = row["class_label"]
    return (str(row["class_key"]), str(row["class_label"])), class_display_sort_key(row["class_label"], row)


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
