"""Plan the portfolio PowerPoint from existing analytical results.

This module selects presentation forms and retains the selected source tables.
It does not recalculate portfolio metrics, consolidate funds, or adjudicate
documentary discrepancies. Renderers own pagination, geometry and typography.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
import json
import math
import re
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

import pandas as pd

from services.fund_name_display import short_fund_name
from services.fund_return_disclosures import CVM_RETURN_REINVESTMENT_NOTE
from services.fund_return_matrix import (
    RETURN_SERIES_COLUMN,
    RETURN_TRAILING_12M_CDI_COLUMN,
    RETURN_TRAILING_12M_COLUMN,
    RETURN_TRAILING_12M_IMPLIED_SPREAD_COLUMN,
    RETURN_TRAILING_12M_SPREAD_GAP_COLUMN,
    RETURN_YTD_CDI_COLUMN,
    RETURN_YTD_COLUMN,
    RETURN_YTD_IMPLIED_SPREAD_COLUMN,
    RETURN_YTD_SPREAD_GAP_COLUMN,
    build_fund_return_matrix,
)
from services.portfolio_data_quality import (
    FALL, LOST_RETURNS, SERIES_BREAK, UNRECONCILED, DataIssue, ageing_sentence, fall_sentence, funds_ageing_sentence, issue_notes, month_ranges, portfolio_gap_sentence, return_sentence,
)
from services.portfolio_ppt_materiality import (
    COVERAGE_NOTE, COVERAGES, GROWTH_NOTE, NOT_YET, PROVISION_NOTE, RESIDUAL_PCT, ROLL_FLOOR_PCT, class_gap, coverage_status,
    MIGRATION_NOTE, PL_TOLERANCE, ROLL_COLUMNS as _ROLL_COLUMNS, presentation_frame, provision_below_write_off, residual_base, residual_growth,
    residual_rolls, separate_scales, single_class,
)
from services.presentation_text import document_comparison_value, public_document_text
from services.fundonet_ppt_export import _format_brl_compact


@dataclass(frozen=True)
class TableBlock:
    title: str
    frame: pd.DataFrame
    formats: dict[str, str] = field(default_factory=dict)
    notes: tuple[str, ...] = ()
    numeric_columns: tuple[str, ...] = ()
    cell_colors: dict[tuple[int, str], str] = field(default_factory=dict)
    # Background of a cell (hex), for a matrix read by intensity.
    cell_fills: dict[tuple[Any, str], str] = field(default_factory=dict)
    compact: bool = False
    # Position summary: preformatted values, never split across columns.
    snapshot: bool = False
    # Index labels of rows that name a group (theme) of the rows below them.
    section_rows: tuple[Any, ...] = ()
    # Leading columns that identify a row, repeated when columns are split.
    key_columns: int = 1
    # Index labels of rows that stay even without any value: the slide says
    # why a class has no return, so the class has to be there.
    keep_rows: tuple[Any, ...] = ()


@dataclass(frozen=True)
class ChartSeries:
    key: str
    label: str
    values: tuple[float | None, ...]
    unit: str = "%"
    decimals: int = 1
    # A reference (e.g. 100% parity) is drawn but never makes a chart worth
    # showing on its own, and carries no end label.
    reference: bool = False

    @property
    def varies(self) -> bool:
        """Titles and the legend must agree about which lines survive rounding."""
        values = (_number(v) for v in self.values)
        return len({round(v, self.decimals) for v in values if v is not None}) > 1


@dataclass(frozen=True)
class ChartBlock:
    title: str
    categories: tuple[str, ...]
    series: tuple[ChartSeries, ...]
    unit: str = "%"
    notes: tuple[str, ...] = ()
    # "line"; "column" (one series: history in grey, latest in orange;
    # several: side by side); "stacked" (parts of a whole, with the total);
    # "composition" (monthly shares as a matrix where it fits);
    # "bar" (horizontal, one category per series).
    kind: str = "line"
    # Values the axis must also span: small multiples share one scale.
    axis_range: tuple[float, ...] = ()
    # Columns above this value are cut and named in a sentence.
    limit: float | None = None
    # Sentences printed under the title (what the plot leaves out).
    caption: tuple[str, ...] = ()


@dataclass(frozen=True)
class TextBlock:
    title: str
    text: str
    # Only indicators whose observed values are all exactly zero can share
    # a sentence. Missing, residual and near-zero series keep their own text.
    zero_indicator: str = ""


@dataclass(frozen=True)
class SlideSpec:
    title: str
    context: str
    blocks: tuple[TableBlock | ChartBlock | TextBlock, ...]
    source: str = ""
    notes: tuple[str, ...] = ()
    kind: str = "content"
    # ``panels`` puts up to two blocks side by side with a shared plot height;
    # ``flow`` stacks tables and texts and paginates them.
    layout: str = "flow"
    # Divider label of the deck section this slide belongs to.
    section: str = ""
    # Sentences under the context line, as many as fit. ``caveat`` says what
    # the data leave out and follows the page to every slide it takes;
    # ``reading`` has the main figures, once.
    caveat: tuple[str, ...] = ()
    reading: tuple[str, ...] = ()
    inline_tables: bool = False


@dataclass(frozen=True)
class DeckSpec:
    title: str
    context: str
    metadata: tuple[str, ...]
    slides: tuple[SlideSpec, ...]


_MONTHS = ("", "jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
_SOURCE = "CVM / Fundos.NET · Informe mensal"
_ALIASES = {
    "pl_total": "PL total", "pl_senior": "PL sênior",
    "pl_subordinada_strict": "PL subordinado", "pl_mezzanino": "PL mezanino",
    "pl_subordinada_mezz_ex360": "PL subordinado + mezanino ex-360",
    "carteira_bruta": "Carteira bruta", "carteira_ex360": "Carteira bruta ex-360",
    "carteira_a_vencer": "Carteira a vencer", "pdd_total": "PDD total", "pdd_ex360": "PDD ex-360",
    "subordinacao_total_pct": "Subordinação total", "subordinacao_total_ex360_pct": "Subordinação ex-360",
    "npl_over1_ex360_pct": "Vencidos de 1 a 360 dias / carteira ex-360", "npl_over30_ex360_pct": "NPL > 30d ex-360",
    "npl_over60_ex360_pct": "NPL > 60d ex-360", "npl_over90_ex360_pct": "NPL > 90d ex-360",
    "pdd_npl_over90_ex360_pct": "Cobertura PDD / NPL > 90d ex-360",
    "pdd_npl90_ex360_pct": "Cobertura PDD / NPL > 90d ex-360",
    "npl_1_90_pct": "NPL 1–90d / carteira ex-360", "npl_91_360_pct": "NPL 91–360d / carteira ex-360",
    "npl_1_360_pct": "NPL 1–360d / carteira ex-360", "npl_1_90": "NPL 1–90d",
    "npl_91_360": "NPL 91–360d", "npl_1_360": "NPL 1–360d", "npl_over360": "NPL > 360d",
    "carteira_ex360_mom_pct": "Carteira ex-360 · variação mensal",
    "carteira_ex360_yoy_pct": "Carteira ex-360 · variação anual",
    "roll_61_90_m3_pct": "Roll 61–90 / a vencer M-3", "roll_91_120_m4_pct": "Roll 91–120 / a vencer M-4",
    "roll_121_150_m5_pct": "Roll 121–150 / a vencer M-5", "roll_151_180_m6_pct": "Roll 151–180 / a vencer M-6",
    "duration_months": "Duration estimada (meses)", "duration_days": "Duration estimada (dias)",
    "ativos_totais": "Ativo total", "direitos_creditorios": "Direitos creditórios",
    "inadimplencia_total": "Vencidos", "inadimplencia_pct": "Inadimplência / direitos creditórios",
    "provisao": "Provisão", "provisao_pct_direitos": "Provisão / direitos creditórios",
    "cobertura_pct": "Cobertura provisão / vencidos", "subordinacao_pct": "Subordinação reportada",
    "atraso_ate30": "Até 30 dias", "atraso_31_60": "31–60 dias", "atraso_61_90": "61–90 dias",
    "atraso_91_120": "91–120 dias", "atraso_121_150": "121–150 dias", "atraso_151_180": "151–180 dias",
    "atraso_181_360": "181–360 dias", "atraso_361_720": "361–720 dias", "atraso_721_1080": "721–1080 dias",
    "atraso_1080": "Acima de 1080 dias", "valor": "Saldo", "percentual": "Percentual",
    "percentual_inadimplencia": "Composição dos vencidos", "provisao_total": "Provisão total",
    "pl": "PL por cota", "pl_share_pct": "Participação da cota no PL",
    "npl_over90_ex360": "NPL > 90d ex-360 (saldo)", "npl_over90": "NPL > 90d (saldo)",
    "npl_over90_pl_pct": "NPL > 90d / PL",
    }


def _frame(value: Any) -> pd.DataFrame:
    return value.copy() if isinstance(value, pd.DataFrame) else pd.DataFrame()


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (ValueError, TypeError):
        return None
    return number if math.isfinite(number) else None


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    try:
        if pd.isna(value):
            return True
    except (TypeError, ValueError):
        pass
    if not isinstance(value, str):
        return False
    text = value.strip().casefold()
    # Curated absence often carries its reason ("N/D — texto extraído sem
    # associação confiável", "Não localizado nas cláusulas revisadas"); it is
    # still absence, and the reason stays in the notes.
    return text in {"", "-", "—", "n/d", "nan", "none"} or text.startswith(("não localizado", "não informado", "não confirmado", "n/d —", "n/d -"))


def _text(value: Any) -> str:
    return "N/D" if _is_missing(value) else str(value)


def _br(value: Any, decimals: int = 1) -> str:
    number = _number(value)
    if number is None:
        return "N/D"
    if round(number, decimals) == 0:
        number = 0.0  # never "-0,0"
    return f"{number:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def _date(value: Any) -> pd.Timestamp | None:
    if _is_missing(value):
        return None
    text = str(value)
    parsed = pd.to_datetime("01/" + text, dayfirst=True, errors="coerce") if len(text) == 7 and text[2:3] == "/" else pd.to_datetime(value, errors="coerce")
    return None if pd.isna(parsed) else parsed


def _month(value: Any) -> str:
    parsed = _date(value)
    return f"{_MONTHS[parsed.month]}/{parsed.year % 100:02d}" if parsed is not None else _text(value)


def _ordered(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame.copy()
    column = "competencia_dt" if "competencia_dt" in frame else "competencia" if "competencia" in frame else None
    if column is None:
        return frame.copy()
    out = frame.copy()
    out["__sort"] = out[column].map(_date)
    return out.sort_values("__sort", kind="stable", na_position="last").drop(columns="__sort").reset_index(drop=True)


def _period(frame: pd.DataFrame) -> str:
    ordered = _ordered(frame)
    column = "competencia" if "competencia" in ordered else "competencia_dt" if "competencia_dt" in ordered else None
    if column is None or ordered.empty:
        return "período N/D"
    first, last = _month(ordered.iloc[0][column]), _month(ordered.iloc[-1][column])
    return first if first == last else f"{first}–{last}"


def _unit(column: str) -> str:
    if column.endswith("_pct") or "_pct_" in column or column.startswith("percentual") or column in {"retorno_mensal_pct", "retorno_ano_pct", "retorno_12m_pct", "valor_pct", "value_pct"}:
        return "%"
    if "duration" in column:
        return "dias" if "days" in column or "dias" in column else "meses"
    if column.endswith("_pp") or "folga" in column:
        return "p.p."
    return "R$"


def _formats(frame: pd.DataFrame) -> dict[str, str]:
    formats = {}
    for column in frame:
        if pd.api.types.is_numeric_dtype(frame[column]) and not pd.api.types.is_bool_dtype(frame[column]):
            unit = _unit(str(column))
            is_money = (str(column) == "pl" or str(column).startswith(("pl_", "atraso_", "carteira", "pdd_", "npl_", "prazo_", "vl_"))) and unit == "R$"
            formats[str(column)] = "percent:2" if unit == "%" else "money:2" if is_money else "number:2"
    return formats


def _native_table(title: str, frame: pd.DataFrame, *, notes: Iterable[str] = ()) -> TableBlock:
    source = _frame(frame)
    if "competencia" in source:
        source["competencia"] = source["competencia"].map(_month)
    # Date columns duplicate a human-readable competence; their exact originals
    # stay in the block notes for inspection without adding redundant ink.
    if "competencia_dt" in source and "competencia" in source:
        source = source.drop(columns="competencia_dt")
    return TableBlock(title, source, _formats(source), (*tuple(notes), _raw_note(frame)), tuple(c for c in source if c in _formats(source)))


def _raw_note(frame: pd.DataFrame) -> str:
    """Keep source precision and state independently of the visible formatter."""
    records = []
    for _, row in frame.iterrows():
        record = {}
        for column, value in row.items():
            if _is_missing(value) and not isinstance(value, str):
                value = None
            elif hasattr(value, "item"):
                value = value.item()
            if isinstance(value, float) and not math.isfinite(value):
                value = None
            record[str(column)] = value
        records.append(record)
    return "Valores originais, precisão e estados: " + json.dumps(records, ensure_ascii=False, default=str, allow_nan=False)


def _history_tables(title: str, frame: pd.DataFrame) -> list[TableBlock]:
    """Represent long monthly source records as dense identity × month tables.

    Only a reshape occurs. Exact source identities, column names, and textual
    qualifications stay in notes; changing qualifications have their own matrix.
    """
    source = _ordered(frame)
    if source.empty or "competencia" not in source:
        return [_native_table(title, source)] if not source.empty else []
    identity_columns = [column for column in ("scope", "cnpj", "metric_id", "class_key", "faixa", "serie") if column in source]
    # The strongest cota identity is used; labels remain in its row caption and
    # notes, so two cotas with equal names never share a row implicitly.
    if "class_key" not in identity_columns:
        identity_columns.extend(column for column in ("class_label", "classe", "class_name") if column in source)
    numeric = [column for column in source if pd.api.types.is_numeric_dtype(source[column]) and not pd.api.types.is_bool_dtype(source[column]) and column not in {"year", "month", "schema_version", "classe_ordem", "class_order", "ordem", "line_rank"}]
    metadata = [column for column in source if column not in {*identity_columns, *numeric, "competencia", "competencia_dt"}]
    groups = source.groupby(identity_columns, sort=False, dropna=False) if identity_columns else [((), source)]
    grouped_rows: dict[str, list[dict[str, Any]]] = {}
    note_lines = [f"Origem: {title}; nomes canônicos e qualificações preservados.", _raw_note(frame)]
    all_months: list[str] = []
    for identity, segment in groups:
        if not isinstance(identity, tuple):
            identity = (identity,)
        label_parts = [_text(value) for value in identity if not _is_missing(value)]
        if "class_label" in segment:
            labels = segment["class_label"].dropna().astype(str).drop_duplicates().tolist()
            label_parts = [*labels, *label_parts]
        label = " · ".join(dict.fromkeys(label_parts))
        labels = segment["competencia"].map(_month).tolist()
        if len(labels) != len(set(labels)):
            # Unknown source multiplicity: keep the original records verbatim.
            return [_native_table(title, source)]
        for month in labels:
            if month not in all_months:
                all_months.append(month)
        for column in numeric:
            unit = _unit(str(column))
            indicator = " · ".join(part for part in (label, _ALIASES.get(str(column), str(column))) if part)
            grouped_rows.setdefault(unit, []).append({"Indicador": indicator, **dict(zip(labels, segment[column].tolist(), strict=True))})
        for column in metadata:
            values = segment[column].map(_text)
            unique = values.drop_duplicates().tolist()
            if len(unique) <= 1:
                note_lines.append(f"{label + ' · ' if label else ''}{column}: {unique[0] if unique else 'N/D'}")
            else:
                grouped_rows.setdefault("texto", []).append({"Indicador": " · ".join(part for part in (label, str(column)) if part), **dict(zip(labels, values.tolist(), strict=True))})
    output = []
    # Chronological order comes from the original already sorted source records.
    for unit, rows in grouped_rows.items():
        view = pd.DataFrame(rows).reindex(columns=["Indicador", *all_months])
        token = "percent:2" if unit == "%" else "money_value:2" if unit == "R$" else "text" if unit == "texto" else "number:2"
        unit_title = "R$ milhões" if unit == "R$" else unit
        output.append(TableBlock(f"{title} · {unit_title}", view, {month: token for month in all_months}, tuple(dict.fromkeys(note_lines)), tuple(all_months)))
    return output or [_native_table(title, source)]


def _quality_block(frame: pd.DataFrame, origin: str) -> TableBlock | None:
    source = _ordered(frame)
    state_columns = [column for column in source if not str(column).startswith("_") and any(token in str(column).lower() for token in ("status", "quality", "coverage", "missing", "fonte", "source")) and not pd.api.types.is_numeric_dtype(source[column])]
    if source.empty or not state_columns:
        return None
    time_column = "competencia" if "competencia" in source else "competencia_dt" if "competencia_dt" in source else None
    labels = [_month(value) for value in source[time_column]] if time_column else [str(index + 1) for index in range(len(source))]
    meanings = {"reported_zero": "Zero informado", "not_reported": "Não reportado", "missing_field": "Campo ausente", "reported": "Informado", "reported_value": "Valor informado", "ok": "Válido", "calculated": "Calculado", "calculado": "Calculado", "missing": "Ausente", "partial": "Cobertura parcial", "incomplete": "Incompleto",
                "sem_dados": "Sem dados", "base_nao_conciliada": "Base não conciliada", "nao_calculavel_bucket_aberto_dominante": "Sem cálculo, com o saldo concentrado acima de 1.080 dias",
                "saldo_em_faixa_unica": "Sem cálculo, com todo o saldo informado numa só faixa",
                "soma_classes_cotas": "Soma das classes de cotas", "PATRLIQ/VL_PATRIM_LIQ": "PL do informe"}
    state_labels = {"pl_total_usado": "PL total · fonte usada", "pl_total_oficial": "PL total oficial", "duration": "Duration"}

    def readable_state(value: str) -> str:
        # Unknown codes still read as words, never as snake_case.
        return meanings.get(value) or (value.replace("_", " ").capitalize() if re.fullmatch(r"[a-z0-9_]+", value) else value)
    rows, notes = [], []
    for column in state_columns:
        label = str(column)
        for suffix in ("_source_status", "_status", "_data_quality", "_quality", "_source", "_fonte"):
            if label.endswith(suffix):
                label = label[: -len(suffix)]
        label = state_labels.get(label) or _ALIASES.get(label, label.replace("_", " ").capitalize())
        values = source[column].map(_text).tolist()
        readable = [readable_state(value) for value in values]
        # Repeating the same status in every month adds no information. Its
        # exact per-month association stays in notes and in the source record.
        if len(set(values)) > 1:
            rows.append({"Indicador": label, "Estado por competência": _state_runs(labels, readable)})
        notes.append(f"{origin} · {column}: " + "; ".join(f"{month}={value}" for month, value in zip(labels, values, strict=True)))
    if not rows:
        return None
    return TableBlock(f"Qualidade e cobertura · {origin}", pd.DataFrame(rows), notes=tuple(notes))


def _state_runs(labels: list[str], states: list[str]) -> str:
    """'Válido: nov/25–set/26; Sem dados: set/25–out/25' instead of one
    text column per month, which a slide can only show in fragments."""
    runs: list[list[Any]] = []
    for label, state in zip(labels, states, strict=True):
        if runs and runs[-1][0] == state:
            runs[-1][2] = label
        else:
            runs.append([state, label, label])
    by_state: dict[str, list[str]] = {}
    for state, first, last in runs:
        by_state.setdefault(state, []).append(first if first == last else f"{first}–{last}")
    return "; ".join(f"{state}: {', '.join(spans)}" for state, spans in by_state.items())


def _migration_cells(source: pd.DataFrame, monitor: pd.DataFrame | None, *, cohort: bool) -> pd.DataFrame:
    """Keep missing cells unchanged and mark only reported rates with a residual base."""
    amount, value = ("denominador", "valor_pct") if cohort else ("denominator", "value_pct")
    if source.empty or not {amount, value} <= set(source):
        return source
    bases = {}
    if monitor is not None and "carteira_bruta" in monitor:
        for row in monitor.to_dict("records"):
            month = row.get("competencia_dt", row.get("competencia"))
            if (date := _date(month)) is not None:
                bases[date.strftime("%m/%Y")] = row["carteira_bruta"]
    keys = ("cohort_dt", "cohort") if cohort else ("competencia_dt", "competencia")
    def mask(row):
        if _number(row[value]) is None:
            return False
        date = _date(row.get(keys[0], row.get(keys[1])))
        base = bases.get(date.strftime("%m/%Y")) if date is not None else None
        return residual_base(row[amount], base)
    marked = [mask(row) for row in source.to_dict("records")]
    if any(marked):
        source = source.copy()
        source[value] = source[value].astype(object).mask(marked, "N/R")
    return source


def _fund_identity(fund: Any) -> tuple[str, str]:
    if isinstance(fund, Mapping):
        return str(fund.get("cnpj") or ""), str(fund.get("display_name") or fund.get("name") or fund.get("short_name") or fund.get("cnpj") or "FIDC")
    return str(getattr(fund, "cnpj", "")), str(getattr(fund, "display_name", None) or getattr(fund, "name", None) or getattr(fund, "cnpj", "FIDC"))


def _digits(value: Any) -> str:
    return "".join(char for char in str(value) if char.isdigit())


def _document_blocks(title: str, frame: pd.DataFrame, *, notes: Iterable[str] = (),
                     entity: str = "", formats: dict[str, str] | None = None,
                     numeric_columns: tuple[str, ...] = ()) -> tuple[TableBlock | TextBlock, ...]:
    """Keep documentary absence as an identified sentence, including in annexes."""
    original = _frame(frame)
    if original.empty or not len(original.columns):
        return ()
    visible = original.copy()
    for column in visible.columns[1:]:
        visible[column] = visible[column].map(lambda value: "Não localizado" if _is_missing(value) else value)
        # Position and margin rows are calculated: a dash, not a failed search.
        visible.loc[visible.iloc[:, 0].astype(str).str.startswith("↳") & visible[column].eq("Não localizado"), column] = "—"
    missing_columns = [column for column in visible.columns[1:] if visible[column].map(_is_missing).all()]
    all_missing_rows = visible.iloc[:, 1:].apply(lambda column: column.map(_is_missing)).all(axis=1)
    absent_criteria = original.loc[all_missing_rows].iloc[:, 0].map(str).tolist()
    kept = visible.loc[~all_missing_rows].drop(columns=missing_columns)
    qualified_notes = (*tuple(notes), _raw_note(original))
    blocks: list[TableBlock | TextBlock] = []
    if not kept.empty and len(kept.columns) > 1:
        blocks.append(TableBlock(title, kept, formats or {}, qualified_notes,
                                 tuple(column for column in numeric_columns if column in kept)))
    missing_sentences = []
    if absent_criteria:
        names = entity or "; ".join(map(str, original.columns[1:])) or "entidade indicada"
        missing_sentences.append(f"Não localizados para {names}: " + "; ".join(absent_criteria) + ".")
    if missing_columns and not kept.empty:
        names = entity or "; ".join(map(str, missing_columns))
        remaining_criteria = original.loc[~all_missing_rows].iloc[:, 0].map(str).tolist()
        missing_sentences.append(f"Não localizados para {names}: " + "; ".join(remaining_criteria) + ".")
    if missing_sentences:
        blocks.append(TextBlock("Campos documentais", " ".join(missing_sentences)))
    return tuple(blocks)


def _fold_peers(frame: pd.DataFrame) -> pd.DataFrame:
    """The peers are a reference for a few numeric limits. They follow the
    value they compare with, not a column that is empty in the other rows."""
    column = next((c for c in frame.columns[1:] if str(c).startswith("Pares")), None)
    if column is None or len(frame.columns) != 3:
        return frame
    own = next(c for c in frame.columns[1:] if c != column)
    out = frame.drop(columns=column)
    out[own] = [f"{value} · pares: {peer}" if isinstance(peer, str) and peer.startswith("mediana") else value
                for value, peer in zip(frame[own], frame[column], strict=True)]
    return out


#: What a credit reading of the regulation needs on the slide, in this order.
#: Providers, fees, target investors and the other clauses stay in the notes
#: and in the documents page of the app.
_ESSENTIAL_TERMS = ("Recebível", "Classe investida", "Alocação na investida", "Cedente / endossante", "Devedor final", "Coobrigação e recompra",
                    "Garantia real e LTV", "Limite por devedor", "Limite por sacado", "Alocação mínima em DC",
                    "Subordinação mínima da sênior", "Subordinação mínima da mezanino", "Reserva de caixa", "Gatilhos de avaliação",
                    "Revolvência", "Amortização das cotas", "Remuneração-alvo sênior", "Remuneração-alvo mezanino")
#: Side by side, the funds of a basket are compared by their limits.
_BASKET_TERMS = tuple(term for term in _ESSENTIAL_TERMS if term not in {
    "Cedente / endossante", "Devedor final", "Coobrigação e recompra", "Reserva de caixa", "Gatilhos de avaliação", "Amortização das cotas"})
#: One line per fund.
_TRANSPOSED_TERMS = ("Fundo", "Subordinação mínima da sênior", "Folga subord.", "Alocação mínima em DC", "Limite por devedor", "Remuneração-alvo sênior")
TERMS_TITLE = "Condições do regulamento"
ABSENT_TERM = "O traço indica informação indisponível ou sem aplicação."
_ISSUANCE_ROWS = 8


def _essential_terms(frame: pd.DataFrame, terms: tuple[str, ...], *, detail=False) -> pd.DataFrame:
    """The minimum, the observed value and the margin are one reading, so
    they share a cell; the other rows of the matrix stay in the notes."""
    rows: dict[str, list[str]] = {}
    details = {}
    current = ""
    for record in frame.itertuples(index=False):
        label, values = str(record[0]), ["—" if _is_missing(value) or value in {"Não localizado", "Não nomeado"} else re.sub(r" · pares: .*$", "", str(value))
                                         for value in record[1:]]
        if not label.startswith("↳"):
            current = label if label in terms else ""
            if current:
                rows[current] = values
            continue
        if not current:
            continue
        if detail:
            cells = ["—" if rule == "—" else value for rule, value in zip(rows[current], values, strict=True)]
            if any(v != "—" for v in cells):
                date = re.search(r"informe de (\d{2}/\d{4})", label)
                caption = f"↳ Informe de {_month(date[1])}" if date else label
                details.setdefault(current, []).append([caption, *cells])
            continue
        for index, value in enumerate(values):
            if value == "—" or rows[current][index] == "—":
                continue
            if label.startswith("↳ Diferença"):
                rows[current][index] += f" ({value})"
            elif not label.startswith("↳ Observado"):
                rows[current][index] += f" (folga {value})"
            elif any(char.isdigit() for char in value):
                senior_cap = current == "Subordinação mínima da sênior" and re.match(
                    r"^Sênior\s*(?:≤|<=)", rows[current][index], re.IGNORECASE)
                caption = "subordinação observada" if senior_cap else "observado"
                rows[current][index] += f" · {caption} {value}"
            else:
                rows[current][index] += f" · {value.removesuffix(' no informe')} no informe"
    if rows.get("Limite por sacado") == rows.get("Limite por devedor"):
        rows.pop("Limite por sacado", None)
    # A term found for a minority of the funds compares nothing.
    kept = []
    for term in terms:
        if term in rows and sum(v != "—" for v in rows[term]) >= (1 if term.startswith("Subordinação") else len(rows[term]) / 2):
            kept.append([term, *rows[term]])
            kept.extend(details.get(term, ()))
    return pd.DataFrame(kept, columns=frame.columns).astype(object)


def _terms_blocks(blocks: list[Any], *, single_fund: bool) -> list[Any]:
    """One short table per group of funds. A matrix written by hand, with
    other field names, is kept as it is."""
    groups: dict[tuple[str, ...], list[Any]] = {}
    out: list[Any] = []
    for block in blocks:
        if isinstance(block, TableBlock) and str(block.frame.columns[0]) == "Critério":
            groups.setdefault(tuple(map(str, block.frame.columns)), []).append(block)
        elif isinstance(block, TableBlock) and str(block.frame.columns[0]) == "Fundo":
            columns = [c for c in _TRANSPOSED_TERMS if c in block.frame and not block.frame[c].map(lambda v: _is_missing(v) or v == "Não localizado").all()]
            frame = block.frame[columns].map(lambda value: "—" if value == "Não localizado" else value) if len(columns) > 1 else block.frame
            if "Limite por devedor" in frame:
                # The column already identifies the obligor. Keep the full
                # wording in the source notes, including age-tiered limits.
                frame = frame.assign(**{"Limite por devedor": frame["Limite por devedor"].map(
                    lambda v: v.removeprefix("Saldo por devedor: ") if isinstance(v, str) else v)})
            if "Folga subord." in frame and frame["Folga subord."].astype(str).str.contains("p.p. vs.", regex=False).any():
                frame = frame.rename(columns={"Folga subord.": "Dif. subord."})
            previous = out[-1] if out else None
            if isinstance(previous, TableBlock) and list(previous.frame.columns) == list(frame.columns):
                out[-1] = replace(previous, frame=pd.concat([previous.frame, frame], ignore_index=True), notes=(*previous.notes, *block.notes))
            else:
                out.append(replace(block, title=TERMS_TITLE, frame=frame, compact=True))
        else:
            out.append(block)
    short = {}
    for columns, members in groups.items():
        source = pd.concat([block.frame for block in members], ignore_index=True)
        fields = _ESSENTIAL_TERMS if single_fund else _BASKET_TERMS
        compact = _essential_terms(source, fields)
        # For short comparisons separate the observed month from the rule
        # and the difference. Retain the compact form in long documents.
        if not single_fund and len(groups) == 1 and len(columns) <= 6 and 0 < len(compact) <= 4:
            expanded = _essential_terms(source, (*fields, "Gatilhos de avaliação"), detail=True)
            if len(expanded) <= 8:
                compact = expanded
        short[columns] = compact
    if groups and all(frame.empty for frame in short.values()):
        return [*out, *(block for members in groups.values() for block in _with_sections(members))]
    return [*out, *(replace(groups[columns][0], title=TERMS_TITLE, frame=frame, compact=True,
                            notes=tuple(dict.fromkeys(note for block in groups[columns] for note in block.notes)))
                    for columns, frame in short.items() if not frame.empty)]


def _short_issuances(frame: pd.DataFrame) -> pd.DataFrame:
    """The citation is in the notes, and the type of quota only adds to a
    series that does not say it."""
    frame = frame.drop(columns=["Fonte"], errors="ignore")
    if {"Tipo de cota", "Série / classe"} <= set(frame):
        frame = frame.copy()
        frame["Série / classe"] = [series if _is_missing(kind) or _is_missing(series) or str(kind)[:5].casefold() in str(series).casefold()
                                   else f"{series} · {kind}" for kind, series in zip(frame["Tipo de cota"], frame["Série / classe"], strict=True)]
        frame = frame.drop(columns="Tipo de cota")
    return frame


def _volume_basis(text: str) -> str:
    """Label the documented amount. Never assume it was raised.

    _money_mm prioritizes distribution over a separate approval and
    excludes unit prices, minimums, maximums and previous values.
    """
    text = str(text or "").casefold()
    if "distribuíd" in text:
        return "Distribuído"
    if "encerramento" in text:
        return "No encerramento"
    if re.search(r"\baté\s*r\$", text):
        return "Teto da oferta" if "oferta" in text else "Teto aprovado" if "aprovad" in text else "Limite"
    if "oferta" in text:
        return "Ofertado"
    if "aprovad" in text:
        return "Aprovado"
    if "inicial" in text and "máximo" in text:
        return "Inicial"
    return "Documentado"


def _volume_summary(pairs):
    """Separate amounts with distinct bases, including in multi-fund notes."""
    totals = {}
    for basis, value in pairs:
        if _number(value) is not None:
            totals[basis] = totals.get(basis, Decimal(0)) + Decimal(str(value))
    return " · ".join(f"{basis} {_format_brl_compact(value * 1_000_000)}" for basis, value in totals.items())


def _documented_volumes(item):
    from services.fidc_analytical_slide import economic_issuance

    issues = getattr(item, "issuances", ())
    if not issues:
        amount = _number(getattr(item, "identified_issuance_volume_mm", None))
        return _format_brl_compact(amount * 1_000_000) if amount is not None else None
    return _volume_summary((_volume_basis(getattr(i, "volume_text", "")), getattr(i, "volume_mm", None))
                           for i in issues if economic_issuance(i)) or None


def _position_in_name(block: TableBlock) -> TableBlock:
    """A column that says the same month in almost every line becomes a mark
    on the funds that stopped before."""
    frame = block.frame
    if "Posição" not in frame:
        return block
    month = frame["Posição"].mode().iat[0]
    names = [name if position == month else f"{name} ({position})" for name, position in zip(frame["Fundo"], frame["Posição"], strict=True)]
    return replace(block, title=f"Comparação entre fundos · {month}", frame=frame.assign(Fundo=names).drop(columns="Posição"))


def _minimum_share(text: str | None) -> str:
    """The senior minimum as one number for a line per fund. A minimum with
    conditions is not cut: the line sends to the notes."""
    if not text:
        return "N/D"
    if text.startswith("sem percentual"):
        return "Sem percentual"
    first = text.split("; Mezanino:")[0]
    if not first.startswith("Sênior: "):
        return "—"
    short = first.removeprefix("Sênior: ").split(" · ")[0].split(" (")[0].strip()
    return short if len(short) <= 24 else "Ver notas"


def _with_sections(blocks: list[Any]) -> list[Any]:
    """Documentary matrices with the same columns become one table: each
    theme is a sub-header row instead of a title, a header and a gap."""
    out: list[Any] = []
    for block in blocks:
        previous = out[-1] if out else None
        if not isinstance(block, TableBlock):
            out.append(block)
            continue
        heading = pd.DataFrame([{column: (block.title if index == 0 else "") for index, column in enumerate(block.frame.columns)}])
        if isinstance(previous, TableBlock) and previous.section_rows and list(previous.frame.columns) == list(block.frame.columns):
            if previous.frame.iat[previous.section_rows[-1], 0] == block.title:
                # Another page of the same theme: the rows go on under it.
                out[-1] = replace(previous, frame=pd.concat([previous.frame, block.frame], ignore_index=True).astype(object),
                                  notes=tuple(dict.fromkeys((*previous.notes, *block.notes))))
                continue
            frame = pd.concat([previous.frame, heading, block.frame], ignore_index=True)
            sections = (*previous.section_rows, len(previous.frame))
            out[-1] = replace(previous, frame=frame.astype(object), section_rows=sections,
                              notes=tuple(dict.fromkeys((*previous.notes, *block.notes))))
        else:
            frame = pd.concat([heading, block.frame], ignore_index=True)
            peers = any(str(column).startswith("Pares") for column in block.frame.columns)
            out.append(replace(block, title="Documentos e pares" if peers else "Documentos", frame=frame.astype(object), section_rows=(0,)))
    # A table with a single theme takes its name; no heading row repeats it.
    return [replace(block, title=str(block.frame.iat[0, 0]), frame=block.frame.iloc[1:].reset_index(drop=True), section_rows=())
            if isinstance(block, TableBlock) and block.section_rows == (0,) and len(block.frame) > 1 else block for block in out]


def _lookup(mapping: Any, cnpj: str) -> Any:
    if not isinstance(mapping, Mapping):
        return None
    if cnpj in mapping:
        return mapping[cnpj]
    return next((value for key, value in mapping.items() if _digits(key) == _digits(cnpj)), None)


def _scope_frames(funds: tuple[Any, ...], outputs: Any, monitor_outputs: Any) -> list[tuple[str, str, pd.DataFrame, pd.DataFrame, pd.DataFrame]]:
    fund_monthly = getattr(outputs, "fund_monthly", {}) or {}
    identities = [_fund_identity(fund) for fund in funds]
    known = {_digits(cnpj) for cnpj, _ in identities}
    identities.extend((str(cnpj), str(frame.iloc[0].get("fund_name") or cnpj) if isinstance(frame, pd.DataFrame) and not frame.empty else str(cnpj)) for cnpj, frame in fund_monthly.items() if _digits(cnpj) not in known)
    scopes = []
    if len(identities) > 1:
        scopes.append(("consolidado", "Consolidado", _frame(getattr(outputs, "consolidated_monthly", None)), _frame(getattr(monitor_outputs, "consolidated_monitor", None)), _frame(getattr(monitor_outputs, "consolidated_cohorts", None))))
    for cnpj, name in identities:
        monthly = _frame(_lookup(fund_monthly, cnpj))
        monitor = _frame(_lookup(getattr(monitor_outputs, "fund_monitor", {}), cnpj))
        cohorts = _frame(_lookup(getattr(monitor_outputs, "fund_cohorts", {}), cnpj))
        if len(identities) == 1:
            # Older fixtures may carry only the consolidated representation.
            if monthly.empty:
                monthly = _frame(getattr(outputs, "consolidated_monthly", None))
            if monitor.empty:
                monitor = _frame(getattr(monitor_outputs, "consolidated_monitor", None))
            if cohorts.empty:
                cohorts = _frame(getattr(monitor_outputs, "consolidated_cohorts", None))
        # Removing the legal suffix "RESP. LIMITADA" can leave a stray
        # separator and period. The full name remains in the source notes.
        display_name = re.sub(r"\s+[-–]\s*\.$", "", short_fund_name(name)) or name
        if any(existing[1] == display_name for existing in scopes):
            display_name += f" · {cnpj}"
        scopes.append((cnpj, display_name, monthly, monitor, cohorts))
    if not scopes:
        scopes.append(("consolidado", "Consolidado", _frame(getattr(outputs, "consolidated_monthly", None)), _frame(getattr(monitor_outputs, "consolidated_monitor", None)), _frame(getattr(monitor_outputs, "consolidated_cohorts", None))))
    return scopes


def _variation(source: pd.DataFrame, column: str, months: int, *, relative: bool = False) -> float | None:
    """Latest value against exactly ``months`` before, in points or in %.

    None without both months, or when a basket did not have every fund in one
    of them: that difference would mix growth with funds coming in."""
    if source.empty or column not in source:
        return None
    dates = source["competencia_dt"] if "competencia_dt" in source else source.get("competencia")
    if dates is None:
        return None
    periods = [_month_key(_month(date)) for date in dates]
    year, month = periods[-1]
    index = year * 12 + month - 1 - months
    earlier = next((position for position, period in enumerate(periods) if period == (index // 12, index % 12 + 1)), None)
    if earlier is None:
        return None
    if {"funds_present_count", "funds_expected_count"} <= set(source):
        for position in (earlier, -1):
            present, expected = (_number(source.iloc[position][name]) for name in ("funds_present_count", "funds_expected_count"))
            if present is not None and expected is not None and present < expected:
                return None
    now, before = _number(source.iloc[-1][column]), _number(source.iloc[earlier][column])
    if now is None or before is None or (relative and before <= 0):
        return None
    return (now / before - 1) * 100 if relative else now - before


#: How far back (months) a position may come from when the last one is N/D.
_LAST_VALUE_MONTHS = 6


def _last_value(source: pd.DataFrame, column: str) -> tuple[float | None, int]:
    """Latest value of a column and its row. The last month may have none
    (see ``portfolio_data_quality``): the one before is shown with its date."""
    last = len(source) - 1
    for position in range(last, max(-1, last - _LAST_VALUE_MONTHS), -1):
        value = _number(source.iloc[position].get(column))
        if value is not None:
            return value, position
    return None, last


def _row_month(row: pd.Series) -> str:
    return _month(row.get("competencia", row.get("competencia_dt")))


def _has_older_position(*blocks: Any) -> bool:
    """A value that is not from the month of the slide carries its date."""
    dated = re.compile(r" \([a-z]{3}/\d{2}\)$")
    return any(isinstance(value, str) and dated.search(value) for block in blocks if block is not None
               for value in block.frame.to_numpy().ravel())


def _shown_pct(value: float, places: int = 1) -> str:
    """Avoid equating a small but nonzero balance to zero."""
    if value and not round(value, places):
        sign = "<" if value > 0 else ">−"
        return sign + _br(10 ** -places, places) + "%"
    if value < 100 and round(value, places) == 100 and not math.isclose(value, 100):
        return ">" + _br(100 - 10 ** -places, places) + "%"
    return _br(value, places) + "%"


def _empty_book(row: Mapping) -> bool:
    """A zero balance cannot establish a zero delinquency rate."""
    return _number(row.get("carteira_ex360")) == 0


def _negative_book(row: Mapping) -> str:
    """A negative balance, including a residual cent, is not an NPL base."""
    value = _number(row.get("carteira_ex360"))
    if value is None or value >= 0:
        return ""
    return f"Carteira ex-360 de R$ {_br(value, 2)} em {_row_month(row)}. Taxa de atraso indisponível."


def _no_coverage(row: Mapping) -> str:
    return "N/A · sem carteira" if _empty_book(row) else "N/A · NPL zero"


def _securities_instead(monthly: pd.DataFrame, dashboard: Any) -> dict[str, float]:
    """Securities by month when the report has no receivables in most months
    and the assets are filed as securities (commercial notes, for example)."""
    assets, base = _frame(getattr(dashboard, "asset_history_df", None)), _ordered(monthly)
    if base.empty or not {"competencia", "valores_mobiliarios"} <= set(assets) or not {"carteira_bruta", "pl_total"} <= set(base):
        return {}
    books = [_number(value) for value in base["carteira_bruta"]]
    if any(value is None for value in books) or books[-1] or sum(not value for value in books) <= len(books) / 2:
        return {}
    filed = {_month(row["competencia"]): _number(row["valores_mobiliarios"]) for _, row in assets.iterrows()}
    months = {_row_month(row): filed.get(_row_month(row)) for _, row in base.iterrows()}
    last, worth = months.get(_row_month(base.iloc[-1])), _number(base.iloc[-1]["pl_total"])
    return months if last and worth and last > worth / 2 else {}


def _with_securities(block: TableBlock, months: dict[str, float]) -> TableBlock:
    """The balance of securities follows the empty receivables line."""
    place = next((i + 1 for i, label in enumerate(block.frame["Indicador"]) if str(label).startswith("Carteira bruta")), None)
    if not months or place is None:
        return block
    values = list(months.values())
    row = {"Indicador": "Valores mobiliários", "Valor": _format_brl_compact(values[-1])}
    for heading, step in (("Var. mensal", 1), ("Var. anual", 12)):
        before = values[-1 - step] if len(values) > step else None
        row[heading] = _br((values[-1] / before - 1) * 100, 1) + "%" if before else "N/D"
    frame = pd.concat([block.frame.iloc[:place], pd.DataFrame([{c: row[c] for c in block.frame}]), block.frame.iloc[place:]], ignore_index=True)
    colors = {(index + (index >= place), column): color for (index, column), color in block.cell_colors.items()}
    return replace(block, frame=frame, cell_colors=colors)


def _total_arrears(monthly: pd.DataFrame, issues: Iterable[DataIssue]) -> list[ChartBlock]:
    """When the report puts all the arrears in one age bucket, their total
    is still reported: it replaces two isolated months by age."""
    base = _ordered(monthly)
    hidden = [issue for issue in issues if issue.kind == "faixas"]
    if (base.empty or not {"carteira_bruta", "prazo_vencidos", "pdd_total"} <= set(base) or not all(issue.subject for issue in hidden)
            or len({issue.month for issue in hidden}) <= len(base) / 2):
        return []
    charts = []
    for column, ident, title in (("prazo_vencidos", "over_1_pct", "Vencidos / carteira bruta"), ("pdd_total", "pdd_carteira_bruta_pct", "PDD / carteira bruta")):
        values = []
        for _, row in base.iterrows():
            part, book = _number(row[column]), _number(row["carteira_bruta"])
            values.append(part / book * 100 if part is not None and book else None)
        if any(values):
            charts.append(ChartBlock(f"{title} · %", tuple(_row_month(row) for _, row in base.iterrows()),
                                     (ChartSeries(ident, title.split(" / ")[0], tuple(values), "%", 1),), "%",
                                     ("Total de créditos vencidos, inclusive há mais de 360 dias.",), kind="column"))
    return charts


_POSITION_INDICATORS = (
    ("pl_total", "PL total", "R$", "neutral"),
    ("carteira_ex360", "Carteira bruta ex-360", "R$", "neutral"),
    ("subordinacao_total_ex360_pct", "Subordinação ex-360", "%", "higher"),
    ("npl_over1_ex360_pct", "Vencidos de 1 a 360 dias / carteira ex-360", "%", "lower"),
    ("npl_over90_ex360_pct", "NPL > 90d ex-360", "%", "lower"),
    ("pdd_npl_over90_ex360_pct", "Cobertura PDD / NPL > 90d ex-360", "%", "higher"),
    ("duration_months", "Duration estimada", "meses", "neutral"),
)


def _snapshot(scopes: list[tuple[str, str, pd.DataFrame, pd.DataFrame, pd.DataFrame]], dashboard: Any,
              summary_competencia: str | None = None) -> TableBlock:
    _, name, monthly, monitor, _ = scopes[0]
    base, credit = _ordered(monthly), _ordered(monitor)
    rows, colors, notes = [], {}, []
    for column, label, unit, polarity in _POSITION_INDICATORS:
        source = credit if column in credit else base
        if source.empty or column not in source:
            continue
        value, position = _last_value(source, column)
        no_book = column in {"npl_over1_ex360_pct", "npl_over90_ex360_pct"} and _empty_book(source.iloc[-1])
        invalid = _negative_book(source.iloc[-1]) if column in {"npl_over1_ex360_pct", "npl_over90_ex360_pct"} else ""
        if no_book or invalid:
            value, position = None, len(source) - 1
        status = source.iloc[-1].get("_coverage", "") if column in COVERAGES else ""
        if status or column == "subordinacao_total_ex360_pct" and source.iloc[-1].get("_class_gap", False):
            value, position = None, len(source) - 1
        not_applicable = status == "N/A"
        if column == "pdd_npl_over90_ex360_pct" and _number(source.iloc[-1][column]) is None:
            denominator_source = credit if "npl_over90_ex360" in credit else base
            denominator = _number(denominator_source.iloc[-1].get("npl_over90_ex360")) if not denominator_source.empty else None
            # The same zero-denominator presentation condition used by the
            # existing portfolio producer. No ratio is recomputed here.
            if denominator == 0:
                not_applicable = True
                value, position = None, len(source) - 1
        # Up to the month of the value: usually the last one.
        view, month = source.iloc[:position + 1], _row_month(source.iloc[position])
        one_class = column == "subordinacao_total_ex360_pct" and bool(source.iloc[-1].get("_single_class", False)) \
            and not source.iloc[-1].get("_class_gap", False)
        if one_class:
            value, position = None, len(source) - 1
            view, month = source, _row_month(source.iloc[-1])
        display = "Classe única" if one_class else _no_coverage(source.iloc[-1]) if not_applicable else _format_brl_compact(value) if unit == "R$" else \
            _shown_pct(value) if unit == "%" and value is not None else _br(value, 1) + (f" {unit}" if value is not None else "")
        if unit == "meses" and value is not None and abs(round(value, 1)) < 2:
            display = f"{_br(value, 1)} mês"
        if no_book:
            display = "N/A · sem carteira"
        elif invalid:
            display = "N/D · base negativa"
            if invalid not in notes:
                notes.append(invalid)
        elif status == "N/R":
            display = "N/R · base residual"
            notes.append(COVERAGE_NOTE)
        elif status == "N/D" and provision_below_write_off(source.iloc[-1]):
            display = "N/D*"
            notes.append(PROVISION_NOTE)
        if column == "carteira_ex360" and source is credit:
            delta = _number(credit.iloc[position].get("carteira_ex360_mom_pct"))
            annual = _number(credit.iloc[position].get("carteira_ex360_yoy_pct"))
        else:
            delta, annual = (_variation(view, column, months, relative=unit == "R$") for months in (1, 12))
        suffix = "%" if unit == "R$" else " p.p." if unit == "%" else ""
        row = {"Indicador": label + (f" ({month})" if position < len(source) - 1 else ""), "Valor": display}
        for heading, change in (("Var. mensal", delta), ("Var. anual", annual)):
            if change is None or no_book or invalid or not_applicable:
                row[heading] = "—" if one_class else "N/D"
                continue
            if unit == "R$" and residual_growth(value, change):
                notes.extend((GROWTH_NOTE, f"{label} · {month} · {heading.lower()} de {_br(change, 2)}%."))
                row[heading] = "N/R"
                continue
            row[heading] = _br(change, 1) + (suffix or (" mês" if abs(round(change, 1)) < 2 else " meses"))
            if round(change, 1) != 0 and polarity != "neutral":
                favorable = change > 0 if polarity == "higher" else change < 0
                colors[(len(rows), heading)] = "good" if favorable else "bad"
        rows.append(row)
        notes.append(f"{label}: posição {month}; fonte {column}.")
        if not_applicable:
            notes.append("Cobertura não aplicável. O saldo vencido de 91 a 360 dias é zero. "
                         "Sem carteira ex-360, a taxa de atraso fica indefinida.")
    notes.append("Variações comparam a última posição com o mês anterior e com o mesmo mês do ano anterior; N/D quando um dos dois não tem valor "
                 "ou quando nem todos os fundos da cesta tinham informe. Percentuais variam em p.p.; saldos, em %.")
    frame = pd.DataFrame(rows, columns=["Indicador", "Valor", "Var. mensal", "Var. anual"])
    # A comparison column that is N/D in every row carries no information.
    empty = [column for column in ("Var. mensal", "Var. anual") if not frame.empty and frame[column].isin(["N/D", "—"]).all()]
    if empty:
        notes.append("Colunas sem comparação disponível em nenhuma linha omitidas: " + ", ".join(empty) + ".")
        frame = frame.drop(columns=empty)
    return TableBlock(name, frame, notes=tuple(notes), numeric_columns=tuple(c for c in ("Valor", "Var. mensal", "Var. anual") if c in frame), cell_colors=colors, snapshot=True)


def _synthesis(scopes) -> tuple[list[TableBlock], str]:
    """Summarise the same filtered series as the snapshot, without stale rankings."""
    def positions(scope):
        result = []
        for frame in scope[2:4]:
            labels = _time_labels(frame)
            result.append({m: row for m, row in zip(labels or [], frame.to_dict("records"))
                           if _month_key(m) != (9999, 99)})
        return result

    def observed(pair, column):
        monthly, monitor = pair
        source = monitor if monitor and column in next(iter(monitor.values())) else monthly
        values = {m: v for m, row in source.items() if (v := _number(row.get(column))) is not None}
        if column.startswith("npl_"):
            # A reported zero needs a positive book for that same month.
            book = monitor if monitor and "carteira_ex360" in next(iter(monitor.values())) else monthly
            values = {m: v for m, v in values.items() if (_number(book.get(m, {}).get("carteira_ex360")) or 0) > 0}
        return values

    def display(value, unit):
        if unit == "R$":
            return _format_brl_compact(value)
        if unit == "%":
            return _shown_pct(value, 2)
        return _br(value, 2) + (" mês" if abs(round(value, 2)) < 2 else " meses")

    def bounds(data, unit, plural):
        # Never single out a fund or a month among ties at display precision.
        labels = {key: display(value, unit) for key, value in data.items()}

        def describe(value):
            shown = display(value, unit)
            keys = [key for key, label in labels.items() if label == shown]
            return shown + " · " + (keys[0] if len(keys) == 1 else f"{len(keys)} {plural}")

        return describe(min(data.values())), describe(max(data.values()))

    main = positions(scopes[0])
    months = set(main[0]) | set(main[1])
    if not months:
        return [], ""
    last = max(months, key=_month_key)
    funds = [(scope[1], positions(scope)) for scope in scopes[1:]]
    history, spread, blocks, readings = [], [], [], []
    zero_npl = observed(main, "npl_over90_ex360_pct")
    if len(zero_npl) < 2 or any(zero_npl.values()):
        zero_npl = {}
    elif observed(main, "npl_over1_ex360_pct") == zero_npl:
        readings.append(f"As taxas de atraso de 1 a 360 e de 91 a 360 dias foram zero nos {len(zero_npl)} meses "
                        f"com base até {max(zero_npl, key=_month_key)}.")
    else:
        readings.append(f"O NPL > 90d ex-360 foi zero nos {len(zero_npl)} meses com base até {max(zero_npl, key=_month_key)}.")
    for column, label, unit, _ in _POSITION_INDICATORS:
        values = observed(main, column)
        stated = column.startswith("npl_") and values == zero_npl
        if len(values) >= 2 and not stated:
            latest = max(values, key=_month_key)
            history.append((label, str(len(values)), *bounds(values, unit, "meses"),
                            f"{display(values[latest], unit)} · {latest}"))
        if not funds or unit == "R$":
            continue
        current = {name: value for name, pair in funds if (value := observed(pair, column).get(last)) is not None}
        if len(current) < 2:
            continue
        if column == "npl_over90_ex360_pct" and all(v == 0 for v in current.values()):
            readings.append(f"Em {last}, o NPL > 90d ex-360 foi zero nos {len(current)} fundos com base válida.")
        if len({display(v, unit) for v in current.values()}) > 1:
            spread.append((label, str(len(current)), *bounds(current, unit, "fundos")))
    compact = len(history) + len(spread) > 10
    if history:
        data = pd.DataFrame(history, columns=["Indicador", "Meses", "Mínimo", "Máximo", "Último valor válido"])
        # A value and its date may wrap. Keep the extrema and latest position
        # together, with the last column emphasised as in the snapshot.
        blocks.append(TableBlock("Posições mensais · " + scopes[0][1], data, numeric_columns=tuple(data.columns[1:]),
                                 compact=compact, snapshot=True))
    if spread:
        data = pd.DataFrame(spread, columns=["Indicador", "Fundos", "Menor valor", "Maior valor"])
        blocks.append(TableBlock(f"Diferenças entre fundos com base válida em {last}", data,
                                 numeric_columns=("Fundos",), compact=compact))
    return blocks, " ".join(readings)


def _largest_balances(scopes) -> TableBlock | None:
    """Largest contributors to NAV in one month. Never mix earlier fund positions."""
    consolidated = _ordered(scopes[0][2])
    if consolidated.empty:
        return None
    latest = consolidated.iloc[-1]
    month = _row_month(latest)
    total = _number(latest.get("pl_total"))
    count = _number(latest.get("funds_present_count"))
    if not total or total <= 0 or not count:
        return None
    balances = []
    for _, name, monthly, *_ in scopes[1:]:
        if monthly.empty:
            continue
        end = _ordered(monthly).iloc[-1]
        if _row_month(end) != month:
            continue
        amount = _number(end.get("pl_total"))
        if amount is None or amount < 0:
            return None
        balances.append((name, amount))
    if len(balances) != count or abs(math.fsum(value for _, value in balances) - total) > .01:
        return None
    balances.sort(key=lambda pair: -pair[1])
    if len(balances) > 6:
        others = math.fsum(value for _, value in balances[5:])
        balances[5:] = [(f"Demais fundos ({len(balances) - 5})", others)]
    rows = [{"Fundo": name, "PL (R$ MM)": value, "% do total": 100 * value / total} for name, value in balances]
    return TableBlock(f"Composição do PL consolidado · {month}", pd.DataFrame(rows),
                      {"PL (R$ MM)": "money_value:1", "% do total": "percent:1"},
                      ("A participação considera o PL dos fundos com informe no mês. "
                       "Os pesos não representam a alocação de um investidor.",),
                      ("PL (R$ MM)", "% do total"))


def _fund_comparison(scopes: list[tuple[str, str, pd.DataFrame, pd.DataFrame, pd.DataFrame]]) -> TableBlock | None:
    """One row per fund, so the table grows downwards for any basket size
    and every fund shows its own position cut."""
    funds = [scope for scope in scopes if scope[0] != "consolidado"]
    if len(funds) < 2:
        return None
    specs = (("pl_total", "PL (R$ mm)"), ("carteira_ex360", "Carteira ex-360 (R$ mm)"),
             ("subordinacao_total_ex360_pct", "Subordinação ex-360 (%)"), ("npl_over90_ex360_pct", "NPL > 90d ex-360 (%)"),
             ("pdd_npl_over90_ex360_pct", "PDD / NPL > 90d ex-360 (%)"), ("duration_months", "Duration (meses)"))
    rows = []
    notes = []
    for cnpj, name, monthly, monitor, _ in funds:
        row = {"Fundo": name}
        positions = set()
        for column, label in specs:
            source = _ordered(monitor if column in monitor else monthly)
            value, position = _last_value(source, column) if not source.empty else (None, -1)
            if not source.empty and column in COVERAGES and source.iloc[-1].get("_coverage", ""):
                value, position = None, len(source) - 1
            if not source.empty and column == "subordinacao_total_ex360_pct" and source.iloc[-1].get("_class_gap", False):
                value, position = None, len(source) - 1
            one_class = (column == "subordinacao_total_ex360_pct" and not source.empty and bool(source.iloc[-1].get("_single_class", False))
                         and not source.iloc[-1].get("_class_gap", False))
            if one_class:
                value = None
            row[label] = "Classe única" if one_class else \
                _br(value / 1_000_000, 1) if value is not None and _unit(column) == "R$" else _br(value, 1)
            if value is not None and _unit(column) == "R$" and 0 < abs(value) < 1_000_000:
                amount = value / 1_000_000
                row[label] = _br(amount, 3) if round(amount, 3) else ("<0,001" if amount > 0 else ">−0,001")
            if value is not None and _unit(column) == "%" and 0 < abs(value) < .1:
                row[label] = _shown_pct(value, 2).removesuffix("%")
            if value is not None and position < len(source) - 1:
                row[label] += f" ({_row_month(source.iloc[position])})"
            if column == "npl_over90_ex360_pct" and not source.empty and _empty_book(source.iloc[-1]):
                row[label] = "N/A · sem carteira"
            if column == "npl_over90_ex360_pct" and not source.empty and (why := _negative_book(source.iloc[-1])):
                row[label] = "N/D · base negativa"
                notes.append(f"{name} · CNPJ {cnpj} · {why}")
            if column == "pdd_npl_over90_ex360_pct" and (source.empty or _number(source.iloc[-1].get(column)) is None):
                denominator_source = _ordered(monitor if "npl_over90_ex360" in monitor else monthly)
                denominator = _number(denominator_source.iloc[-1].get("npl_over90_ex360")) if not denominator_source.empty else None
                if not source.empty and source.iloc[-1].get("_coverage") == "N/R":
                    row[label] = "N/R"
                    notes.append(COVERAGE_NOTE)
                elif not source.empty and provision_below_write_off(source.iloc[-1]):
                    row[label] = "N/D*"
                    notes.append(PROVISION_NOTE)
                elif denominator == 0:
                    row[label] = _no_coverage(denominator_source.iloc[-1])
                    notes.append(f"{name} · CNPJ {cnpj} · Cobertura não aplicável. O saldo vencido de 91 a 360 dias é zero.")
            if not source.empty:
                positions.add(_month(source.iloc[-1].get("competencia", source.iloc[-1].get("competencia_dt"))))
        row["Posição"] = " / ".join(sorted(positions, key=_month_key)) or "N/D"
        notes.append(f"{name} · CNPJ {cnpj}: posição {row['Posição']}.")
        rows.append(row)
    frame = pd.DataFrame(rows)
    frame = frame[["Fundo", "Posição", *[label for _, label in specs]]]
    empty = [label for _, label in specs if frame[label].eq("N/D").all()]
    frame = frame.drop(columns=empty)
    return TableBlock("Comparação entre fundos", frame, numeric_columns=tuple(label for _, label in specs if label in frame),
                      notes=tuple(dict.fromkeys(notes)))


def _cohort_matrix(frame: pd.DataFrame, *, recent: bool, monitor: pd.DataFrame | None = None) -> pd.DataFrame:
    source = _migration_cells(_frame(frame), monitor, cohort=True)
    if source.empty:
        return pd.DataFrame()
    cohort = "cohort" if "cohort" in source else "series_name" if "series_name" in source else None
    cycle = "mes_ciclo" if "mes_ciclo" in source else "ordem" if "ordem" in source else None
    value = "valor_pct" if "valor_pct" in source else "value_pct" if "value_pct" in source else None
    if not all((cohort, cycle, value)):
        return source
    available = source[[cohort, "cohort_dt"]].drop_duplicates().sort_values("cohort_dt") if "cohort_dt" in source else source[[cohort]].drop_duplicates()
    if recent:
        source = source[source[cohort].isin(available[cohort].tail(6))]
    if source.duplicated([cohort, cycle]).any():
        return source
    pivot = source.pivot(index=cohort, columns=cycle, values=value)
    pivot = pivot.reindex([label for label in available[cohort] if label in pivot.index])
    # A missing cycle in the middle of a vintage matrix must not move
    # later observations a column to the left. Preserve future blanks.
    if all(re.fullmatch(r"M[1-6]", str(c)) for c in pivot.columns) and len(pivot.columns) > 1:
        cycles = [int(c[1:]) for c in pivot.columns]
        pivot = pivot.reindex(columns=[f"M{i}" for i in range(min(cycles), max(cycles) + 1)])
    if "cohort_dt" in available:
        origins = {row[cohort]: _date(row["cohort_dt"]) for _, row in available.iterrows()}
        last = max((date for date in _ordered(monitor)["competencia"].map(_date) if date is not None), default=None) \
            if monitor is not None and "competencia" in monitor else None
        if last is not None:
            pivot = pivot.astype(object)
            for column in pivot.columns:
                ahead = re.search(r"\d+", str(column))
                for label in pivot.index if ahead else ():
                    origin = origins.get(label)
                    if origin is not None and _is_missing(pivot.at[label, column]) and origin + pd.DateOffset(months=int(ahead[0])) > last:
                        pivot.at[label, column] = NOT_YET
        names = {row[cohort]: _month(row["cohort_dt"]) for _, row in available.iterrows()}
        pivot.index = pivot.index.map(lambda label: names.get(label, str(label)))
    return pivot.rename_axis("Safra").rename(columns=lambda value: str(value) if str(value).startswith("M") else f"M{value}").reset_index()


# --------------------------------------------------------------------------
# Thematic plan. A metric lives in one place: the table of its theme, right
# after the charts it supports (or in the appendix, in the same theme order).
# --------------------------------------------------------------------------

THEMES = (
    ("estrutura", "Estrutura"),
    ("atraso", "Atraso e provisão"),
    ("migracao", "Migração e safras"),
    ("rentabilidade", "Rentabilidade"),
    ("outros", "Outros indicadores"),
)
THEME_TITLES = dict(THEMES)
TABLE_PLACEMENTS = ("inline", "appendix")
SECTION_DOCUMENTS = "Documental"
SECTION_FUNDS = "Anexo por fundo"
SECTION_APPENDIX = "Apêndice · tabelas"
SECTION_COVERAGE = "Referências e cobertura"
# Reference lines the cover already shows (or, for the source, every footer).
_ON_COVER = {"Carteira", "Consulta solicitada", "Histórico selecionado", "Posição comum",
             "Última competência observada", "Fonte mensal", "Consulta"}

# (theme, table title, unit, columns). The monthly base and the monitor feed
# the same tables; a monitor column is shown only when it adds information.
_THEME_TABLES = (
    ("estrutura", "PL e carteira", "R$", ("pl_total", "pl_senior", "pl_mezzanino", "pl_subordinada_strict",
                                          "pl_subordinada_mezz_ex360", "carteira_ex360", "carteira_bruta", "carteira_a_vencer")),
    ("estrutura", "Subordinação e crescimento da carteira", "%", ("subordinacao_total_ex360_pct", "subordinacao_total_pct",
                                                                 "carteira_ex360_mom_pct", "carteira_ex360_yoy_pct")),
    ("estrutura", "Duration estimada", "meses", ("duration_months",)),
    ("atraso", "Atraso e provisão", "R$", ("pdd_total", "pdd_ex360", "npl_1_90", "npl_over90_ex360", "npl_over360")),
    ("atraso", "Atraso e provisão", "%", ("npl_over1_ex360_pct", "npl_over30_ex360_pct", "npl_over60_ex360_pct",
                                          "npl_over90_ex360_pct", "pdd_npl_over90_ex360_pct",
                                          # The one ratio over PL: regulations often set default triggers on it.
                                          "npl_over90_pl_pct")),
    ("atraso", "Aging · saldos por faixa", "R$", ("atraso_ate30", "atraso_31_60", "atraso_61_90", "atraso_91_120",
                                                  "atraso_121_150", "atraso_151_180", "atraso_181_360", "atraso_361_720",
                                                  "atraso_721_1080", "atraso_1080")),
    ("migracao", "Roll rates", "%", _ROLL_COLUMNS),
)
# Same metric in another unit: values stay in the notes, not in a second row.
_UNIT_DUPLICATES = {"duration_days": "Duration estimada em dias (mesma métrica de Duration estimada em meses)"}
_LABEL_FIXES = (("Mezzanino", "Mezanino"), ("Subordinada Júnior", "Subordinada"))
_LONG_CELL = 320
#: Buckets drawn in the arrears chart; the appendix shows them as accumulated ratios.
_BUCKET_COLUMNS = ("npl_1_90_pct", "npl_91_360_pct", "npl_1_360_pct")
_ROW_COLUMNS = (*(column for _, _, _, columns in _THEME_TABLES for column in columns), *_BUCKET_COLUMNS)
COHORT_TITLE = "Safras · atraso em M1–M6 / a vencer em 30 dias na origem · %"
COHORT_NOTE = ("As safras são estimativas. M1 a M6 comparam o saldo de cada faixa de atraso nos meses seguintes "
               "com o saldo a vencer em até 30 dias no mês da safra. Células vazias são meses que ainda não ocorreram. "
               "O tom mais escuro marca as maiores taxas de cada coluna.")
PROVISION_READING = "* Provisão menor que o saldo vencido há mais de 360 dias."
EX360_READING = "Ex-360: exclui os créditos vencidos há mais de 360 dias."


@dataclass(frozen=True)
class _Row:
    label: str
    values: dict[str, Any]
    origin: str = "derivada"


def _month_key(label: str) -> tuple[int, int]:
    month, _, year = str(label).partition("/")
    try:
        return (int(year), _MONTHS.index(month))
    except ValueError:
        return (9999, 99)


def _clean_label(value: Any) -> str:
    text = str(value)
    for old, new in _LABEL_FIXES:
        text = text.replace(old, new)
    text = re.sub(r"\b(\d+) a (\d+) dias\b", r"\1–\2 dias", text)
    return text


def _time_labels(frame: pd.DataFrame) -> list[str] | None:
    column = "competencia" if "competencia" in frame else "competencia_dt" if "competencia_dt" in frame else None
    if column is None:
        return None
    labels = [_month(value) for value in frame[column]]
    return labels if len(labels) == len(set(labels)) else None


def _frame_rows(frame: pd.DataFrame, columns: Iterable[str], origin: str) -> dict[str, _Row]:
    ordered = _ordered(frame)
    labels = _time_labels(ordered) if not ordered.empty else None
    if labels is None:
        return {}
    return {column: _Row(_ALIASES.get(column, column), dict(zip(labels, ordered[column].tolist(), strict=True)), origin)
            for column in columns if column in ordered}


def _identity_rows(frame: pd.DataFrame, identity: str, value: str, origin: str, *, labels: Mapping[str, str] | None = None) -> list[_Row] | None:
    source = _ordered(frame)
    if source.empty or identity not in source or value not in source or "competencia" not in source:
        return []
    if source.duplicated(["competencia", identity]).any():
        return None
    rows = []
    for key, segment in source.groupby(identity, sort=False):
        label = _clean_label(key)
        label = (labels or {}).get(str(key).strip().casefold(), label)
        rows.append(_Row(label, dict(zip(segment["competencia"].map(_month), segment[value].tolist(), strict=True)), origin))
    # "Subordinada 1 · item 1" is a source list position, not a class name;
    # it goes only when the remaining names stay distinct.
    stripped = [re.sub(r"\s*·\s*item\s+\d+$", "", row.label) for row in rows]
    if len(set(stripped)) == len(stripped):
        rows = [replace(row, label=label) for row, label in zip(rows, stripped)]
    return rows


def _display(value: Any, unit: str) -> str | None:
    number = _number(value)
    if number is None:
        return None
    scaled = number / 1_000_000 if unit == "R$" else number
    if scaled and round(scaled, 2) == 0:
        return "<0,01" if scaled > 0 else ">−0,01"
    return _br(scaled, 2)


def _repeated_row(shown: _Row, candidate: _Row, unit: str) -> bool:
    """Suppress a table row only if its observations are already present.

    Different aging buckets can both print '<0,01' in millions. Compare in
    reais before scaling, allowing only float noise at cent precision. A
    shorter source must never displace an observation in a longer one.
    """
    tolerance = .005 if unit == "R$" else 1e-10
    matched = False
    for month, value in candidate.values.items():
        amount = _number(value)
        if amount is None:
            continue
        prior = _number(shown.values.get(month))
        if prior is None or (prior == 0) != (amount == 0) or (prior < 0) != (amount < 0):
            return False
        if not math.isclose(prior, amount, rel_tol=0, abs_tol=tolerance):
            return False
        matched = True
    return matched


def _same_values(left: _Row, right: _Row, unit: str) -> bool:
    """Equal at the displayed precision in every month both report, with one
    window inside the other (IME and the monthly base may differ by a month)."""
    shown_left = {month: _display(value, unit) for month, value in left.values.items() if _display(value, unit) is not None}
    shown_right = {month: _display(value, unit) for month, value in right.values.items() if _display(value, unit) is not None}
    common = shown_left.keys() & shown_right.keys()
    if not common or not (shown_left.keys() <= shown_right.keys() or shown_right.keys() <= shown_left.keys()):
        return False
    return all(shown_left[month] == shown_right[month] for month in common)


def _same_where_both(left: _Row, right: _Row, unit: str) -> bool:
    """Equal in every month both report, at least three."""
    shown = [(_display(value, unit), _display(right.values.get(month), unit)) for month, value in left.values.items()]
    both = [(first, second) for first, second in shown if first is not None and second is not None]
    return len(both) >= 3 and all(first == second for first, second in both)


def _rows_block(title: str, unit: str, rows: list[_Row], notes: Iterable[str] = ()) -> TableBlock:
    months = sorted({month for row in rows for month in row.values}, key=_month_key)
    frame = pd.DataFrame([{"Indicador": row.label, **{month: row.values.get(month) for month in months}} for row in rows],
                         columns=["Indicador", *months])
    token = {"%": "percent:2", "R$": "money_value:2"}.get(unit, "number:2")
    unit_title = {"R$": "R$ milhões"}.get(unit, unit)
    if unit == "R$":
        # Pick one unit per table before pagination. The data and source
        # notes stay in reais, even when the table has to split.
        amounts = [abs(n) for row in rows for value in row.values.values() if (n := _number(value))]
        peak = max(amounts, default=0)
        if 0 < peak < 1_000:
            unit_title, token = "R$", "money_reais:2"
        elif 0 < peak < 1_000_000 or (
            0 < peak < 10_000_000 and sum(a < 5_000 for a in amounts) > len(amounts) / 2
        ):
            unit_title, token = "R$ mil", "money_thousands:2"
    return TableBlock(f"{title} · {unit_title}", frame, {month: token for month in months}, tuple(dict.fromkeys(notes)), tuple(months),
                      compact=len(frame) > 11)


def _inline_capital(tables: list[TableBlock]) -> list[TableBlock]:
    """Share the month header for two short PL tables in the same currency unit."""
    base = next((t for t in tables if t.title.startswith("PL e carteira · R$")), None)
    quotas = next((t for t in tables if t.title.startswith("PL por classe no informe de cotas · R$")), None)
    if (base is None or quotas is None or len(base.frame) + len(quotas.frame) > 8
            or "Indicador" not in quotas.frame or not set(quotas.frame) <= set(base.frame)
            or not quotas.formats or any(base.formats.get(c) != f for c, f in quotas.formats.items())
            or quotas.cell_colors or quotas.cell_fills or quotas.section_rows):
        return tables
    rows = quotas.frame.copy()
    rows["Indicador"] = rows["Indicador"] + " · informe de cotas"
    combined = replace(base, frame=pd.concat([base.frame, rows], ignore_index=True),
                       notes=(*base.notes, *quotas.notes))
    return [combined if t is base else t for t in tables if t is not quotas]


def _annotate_ratios(block: TableBlock, monthly: pd.DataFrame, monitor: pd.DataFrame) -> TableBlock:
    """Flag original class values in the appendix. Never display a residual coverage ratio."""
    states, disputed, floored, single = {}, set(), set(), set()
    for source in (monitor, monthly):
        for row in source.to_dict("records"):
            month = _month(row.get("competencia"))
            if class_gap(row):
                disputed.add(month)
            elif single_class(row):
                single.add(month)
            if provision_below_write_off(row):
                floored.add(month)
            if state := coverage_status(row):
                states[month] = state
    growth = {}
    for row in monitor.to_dict("records"):
        for key in ("carteira_ex360_mom_pct", "carteira_ex360_yoy_pct"):
            if residual_growth(row.get("carteira_ex360"), row.get(key)):
                growth.setdefault(_ALIASES[key], {})[_month(row.get("competencia"))] = row[key]
    if not disputed and not states and not growth and not single:
        return block
    values, colors, notes = block.frame.astype(object), {}, list(block.notes)
    for index, label in enumerate(values["Indicador"]):
        for month, change in growth.get(label, {}).items():
            if month in values:
                notes.extend((GROWTH_NOTE, f"{label} · {month} · {_br(change, 2)}%."))
                values.at[index, month] = "N/R"
        if label.startswith(("Subordinação", "PL sênior", "PL subordinado", "PL mezanino")):
            colors.update({(index, m): "bad" for m in disputed if m in values})
        if label.startswith("Subordinação"):
            for month in sorted(single - disputed, key=_month_key):
                if month in values and (original := _number(values.at[index, month])) is not None:
                    notes.append(f"{label} · {month} · classe única. Razão original de {_br(original, 2)}%.")
                    values.at[index, month] = "N/A"
        if label == _ALIASES["pdd_ex360"] and floored.intersection(values.columns):
            values.at[index, "Indicador"] = f"{label} (piso zero)"
            notes.append(PROVISION_NOTE)
        if label.startswith("Cobertura PDD"):
            for month, status in states.items():
                if status and month in values:
                    if status == "N/R":
                        notes.append(COVERAGE_NOTE)
                        notes.append(f"{label} · {month} · razão calculada {_br(values.at[index, month], 2)}%.")
                    elif month in floored:
                        notes.append(PROVISION_NOTE)
                    values.at[index, month] = status
    if colors:
        notes.append("Em vermelho, meses sem conciliação das classes com o PL ou com subordinação fora de 0% a 100%.")
    return replace(block, frame=values, cell_colors=colors, notes=tuple(dict.fromkeys(notes)))


def _annotate_rolls(block: TableBlock, monitor: pd.DataFrame) -> TableBlock:
    disputed = [(row, key) for row in monitor.to_dict("records") for key in residual_rolls(row)]
    if not disputed:
        return block
    values = block.frame.astype(object)
    notes = [*block.notes, MIGRATION_NOTE]
    for row, key in disputed:
        month = _month(row["competencia"])
        if month not in values:
            continue
        label = _ALIASES[key]
        denominator = row[key.removesuffix("_pct") + "_den"]
        notes.append(f"{label} · {month} · base de R$ {_br(denominator, 2)} · taxa calculada de {_br(row[key], 2)}%.")
        values.loc[values["Indicador"].str.startswith(label), month] = "N/R"
    return replace(block, frame=values, notes=tuple(notes))


def _theme_tables(monthly: pd.DataFrame, monitor: pd.DataFrame, dashboard: Any = None) -> tuple[dict[str, list[TableBlock]], list[str], list[str]]:
    """All series of one scope, grouped by theme. Returns the tables and the
    sentences that explain each row left out for being a repetition, and the
    names of the rows that are zero in every month."""
    tables: dict[str, list[TableBlock]] = {theme: [] for theme, _ in THEMES}
    omitted: list[str] = []
    zeros: list[str] = []
    all_columns = [column for _, _, _, columns in _THEME_TABLES for column in columns]
    base_rows = _frame_rows(monthly, all_columns, "Base mensal")
    monitor_rows = _frame_rows(monitor, all_columns, "Monitoramento")
    ime: dict[tuple[str, str, str], list[_Row]] = {}
    ime_tables: list[tuple[str, str, str, list[_Row], tuple[str, ...]]] = []
    ime_fallback: list[tuple[str, TableBlock]] = []
    if dashboard is not None:
        subordination = _frame(getattr(dashboard, "subordination_history_df", None))
        ime[("estrutura", "Subordinação e crescimento da carteira", "%")] = list(_frame_rows(subordination, ("subordinacao_pct",), "informe mensal").values())
        quotas = _frame(getattr(dashboard, "quota_pl_history_df", None))
        quota_identity = "class_label" if "class_label" in quotas else "classe" if "classe" in quotas else "class_key"
        for theme, title, unit, frame, identity, value, labels in (
            ("estrutura", "PL por classe no informe de cotas", "R$", quotas, quota_identity, "pl", None),
            ("atraso", "Aging · saldos por faixa", "R$", _frame(getattr(dashboard, "default_buckets_history_df", None)), "faixa", "valor", None),
        ):
            rows = _identity_rows(frame, identity, value, "informe mensal", labels=labels)
            if rows is None:
                # Unknown multiplicity: the original records are kept verbatim.
                for table in _history_tables(title, frame[[c for c in frame if c in {"competencia", "competencia_dt", identity, value}]]):
                    ime_fallback.append((theme, replace(table, notes=(*table.notes, _raw_note(frame)))))
                continue
            if (theme, title, unit) in {(t, n, u) for t, n, u, _ in _THEME_TABLES}:
                ime.setdefault((theme, title, unit), []).extend(rows)
            elif rows:
                ime_tables.append((theme, title, unit, rows, (_raw_note(frame),)))
    shown: dict[str, list[tuple[str, _Row]]] = {theme: [] for theme, _ in THEMES}

    def keep(theme: str, unit: str, row: _Row) -> bool:
        # A repetition across sources (monthly report × base × monitor), or a
        # second metric equal in every month (total × ex-360 without write-offs).
        for other_unit, other in shown[theme]:
            if other_unit == unit and (other.origin != row.origin or len(other.values) >= 3) and _repeated_row(other, row, unit):
                omitted.append(f"{row.label} ({row.origin}) coincide com {other.label} ({other.origin}) em todas as competências; exibida uma vez.")
                return False
        shown[theme].append((unit, row))
        return True

    for theme, title, unit, columns in _THEME_TABLES:
        rows = []
        if {"pl_mezzanino", "pl_subordinada_strict"} <= set(base_rows):
            columns = tuple(column for column in columns if column != "pl_subordinada_mezz_ex360")  # the sum of two rows
        for column in columns:
            base, monitored = base_rows.get(column), monitor_rows.get(column)
            if base is not None and any(_display(v, unit) is not None for v in base.values.values()) \
                    and not any(_number(v) for v in base.values.values()):
                zeros.append(base.label)
                continue
            if base is not None and keep(theme, unit, base):
                rows.append(base)
            has_values = monitored is not None and any(_display(v, unit) is not None for v in monitored.values.values())
            if has_values and (base is None or not _repeated_row(base, monitored, unit)):
                if base is not None:
                    monitored = replace(monitored, label=f"{monitored.label} · monitoramento")
                if keep(theme, unit, monitored):
                    rows.append(monitored)
        rows.extend(row for row in ime.get((theme, title, unit), ()) if keep(theme, unit, row))
        empty = [row for row in rows if all(_display(value, unit) is None for value in row.values.values())]
        if empty:
            omitted.append("Sem dados no período: " + ", ".join(row.label for row in empty) + ".")
            rows = [row for row in rows if row not in empty]
        zero = [row for row in rows if not any(_number(value) for value in row.values.values())]
        if zero:
            # A row of zeros is one fact, not thirteen cells.
            zeros.extend(row.label for row in zero)
            rows = [row for row in rows if row not in zero]
        if rows:
            notes = [f"{row.label}: origem {row.origin}." for row in rows]
            if theme == "estrutura" and unit == "meses":
                for column, sentence in _UNIT_DUPLICATES.items():
                    extra = _frame_rows(monthly, (column,), "Base mensal").get(column)
                    if extra is not None:
                        notes.append(f"{sentence}: " + "; ".join(f"{m}={_br(v, 0)}" for m, v in extra.values.items()))
            for frame in (monthly, monitor):
                selected = [column for column in columns if column in frame]
                if selected and not frame.empty:
                    time_column = [c for c in ("competencia",) if c in frame]
                    notes.append(_raw_note(_ordered(frame)[[*time_column, *selected]]))
            block = _rows_block(title, unit, rows, notes)
            if theme in {"estrutura", "atraso"}:
                block = _annotate_ratios(block, monthly, monitor)
            elif theme == "migracao":
                block = _annotate_rolls(block, monitor)
            tables[theme].append(block)
    for theme, title, unit, rows, notes in ime_tables:
        rows = [row for row in rows if keep(theme, unit, row) and any(_number(value) for value in row.values.values())]
        if rows:
            tables[theme].append(_rows_block(title, unit, rows, (*notes, "Origem: informe mensal.")))
    for theme, table in ime_fallback:
        tables[theme].append(table)
    return tables, omitted, list(dict.fromkeys(zeros))


def _chart_from_rows(title: str, rows: Iterable[tuple[str, str, _Row]], unit: str, *, decimals: int = 1,
                     reference: tuple[str, float] | None = None, notes: Iterable[str] = (), kind: str = "line",
                     single_title: str = "") -> ChartBlock | None:
    rows = [(key, label, row) for key, label, row in rows if row is not None]
    if kind in {"stacked", "column"}:
        # A part that is zero in every month adds nothing to columns.
        rows = [(key, label, row) for key, label, row in rows if any(_number(value) for value in row.values.values())]
    if not rows:
        return None
    months = sorted({month for _, _, row in rows for month in row.values}, key=_month_key)
    series = []
    for key, label, row in rows:
        values = tuple(_number(row.values.get(month)) for month in months)
        if unit == "R$ mm":
            values = tuple(value / 1_000_000 if value is not None else None for value in values)
        series.append(ChartSeries(key, label, values, unit, decimals))
    drawn = [value for spec in series for value in spec.values if value is not None]
    if reference is not None and drawn and max(map(abs, drawn)) < .25 * abs(reference[1]):
        # A reference four times above every value only squeezes the series.
        notes = (*tuple(notes), f"{reference[0]} fora da escala: máximo do período {_br(max(drawn), decimals)}{'%' if unit == '%' else ''}.")
        reference = None
    if reference is not None:
        series.append(ChartSeries("reference", reference[0], tuple(reference[1] for _ in months), unit, decimals, reference=True))
    if single_title:
        # A single native line has no legend. Name the line that actually
        # survives, even if another series has an economically material level.
        visible = [spec for spec in series if spec.reference or spec.varies]
        if len(visible) == 1 and not visible[0].reference:
            title = single_title.format(label=visible[0].label)
    return ChartBlock(title, tuple(months), tuple(series), unit, tuple(notes), kind=kind)


def _classes_against_total(chart: ChartBlock | None, total: _Row | None) -> tuple[str, str]:
    """(line under the chart, note) when the classes do not add up to the PL
    of the monthly report by more than 1%: a series without class, or a
    balance reported twice. The values stay as reported."""
    if chart is None or total is None:
        return "", ""
    apart = []
    for index, month in enumerate(chart.categories):
        parts = [spec.values[index] for spec in chart.series if spec.values[index] is not None]
        whole = _number(total.values.get(month))
        whole = whole / 1_000_000 if whole is not None else None
        if parts and whole and whole > 0 and abs(sum(parts) - whole) > max(.01 / 1_000_000, PL_TOLERANCE * whole):
            apart.append((abs(sum(parts) - whole) / whole, month, sum(parts), whole))
    if not apart:
        return "", ""
    _, month, parts, whole = max(apart)
    money = lambda value: "R$ " + _br(value, 0 if value >= 100 else 1) + " mm"  # noqa: E731
    line = (f"Em {month}, as classes somam {money(parts)} e o PL é de {money(whole)}." if len(apart) == 1 else
            f"As classes não somam o PL em {len(apart)} meses; em {month}, {money(parts)} e PL de {money(whole)}.")
    note = "Soma das classes e PL do informe: " + "; ".join(f"{m} {money(p)} e {money(w)}" for _, m, p, w in apart) + "."
    return line, note


def _class_delta(chart, total, month):
    """Stack in R$ MM, reported NAV in reais. Never use a prior month for a missing column."""
    if not chart or chart.kind != "stacked" or not total or month not in chart.categories:
        return None
    index = chart.categories.index(month)
    nav = _number(total.values.get(month))
    parts = [line.values[index] for line in chart.series if not line.reference and line.values[index] is not None]
    if nav is None or nav <= 0 or not parts:
        return None
    delta = sum(parts) * 1_000_000 - nav
    return delta, abs(delta) / nav


def _class_amount(delta):
    return (f"R$ {_br(abs(delta) / 1_000_000, 2)} MM" if abs(delta) >= 1_000_000
            else _format_brl_compact(abs(delta)))


def _class_difference(chart: ChartBlock | None, total: _Row | None) -> str:
    """Explain a visible difference in the last column, within the display tolerance."""
    if not chart or not chart.categories:
        return ""
    month = chart.categories[-1]
    difference = _class_delta(chart, total, month)
    if difference is None:
        return ""
    delta, ratio = difference
    if abs(delta) < .01 or ratio > PL_TOLERANCE or not round(100 * ratio, 2):
        return ""
    direction = "acima" if delta > 0 else "abaixo"
    return f"Em {month}, a soma das classes ficou {_class_amount(delta)} {direction} do PL ({_br(100 * ratio, 2)}%)."


def _share_chart(title: str, chart: ChartBlock | None, notes: Iterable[str] = ()) -> ChartBlock | None:
    """The same parts as a percentage of their monthly total."""
    if chart is None:
        return None
    totals = [sum(value for spec in chart.series if (value := spec.values[index]) is not None) for index in range(len(chart.categories))]
    series = tuple(replace(spec, unit="%", decimals=0, values=tuple(
        value / total * 100 if value is not None and total > 0 else None for value, total in zip(spec.values, totals)))
        for spec in chart.series)
    # The native monthly matrix can show a small change even when the
    # labels of a stacked chart would all round to the same integer.
    if (2 <= len(series) <= 3 and 3 <= len(chart.categories) <= 14
            and not any(line.varies for line in series)):
        precise = tuple(replace(line, decimals=2) for line in series)
        if any(line.varies for line in precise):
            series = precise
    return ChartBlock(title, chart.categories, series, "%", tuple(notes), kind="composition")


#: Aging buckets of the overdue composition, grouped so a stacked column
#: reads at slide size: (label, first day, last day).
_AGING_GROUPS = (("Até 30d", 0, 30), ("31–90d", 31, 90), ("91–180d", 91, 180), ("181–360d", 181, 360), ("> 360d", 361, 10**6))


#: Visual limit for coverage columns only. A high multiple can still be valid.
COVERAGE_LIMIT = 1000.0


def _sparse_capital(amounts, shares, subordination, total=None) -> TableBlock | None:
    """Keep the few reconciled observations together when a history has gaps."""
    if amounts is None or shares is None:
        return None
    charts = [chart for chart in (amounts, shares, subordination) if chart is not None]
    months = sorted({m for c in charts for line in c.series if not line.reference
                     for m, v in zip(c.categories, line.values) if v is not None}, key=_month_key)
    if not 1 <= len(months) <= 2:
        return None
    rows = []
    difference = _class_difference(amounts, total)
    for chart in charts:
        for line in chart.series:
            if line.reference or all(v is None for v in line.values):
                continue
            label = line.label + (" / soma das classes" if chart is shares else "")
            by_month = dict(zip(chart.categories, line.values))
            row = {"Indicador": label}
            for month in months:
                value = by_month.get(month)
                row[month] = ("N/D" if value is None else _format_brl_compact(value * 1_000_000)
                              if chart is amounts else _shown_pct(value, 2))
            rows.append(row)
        if chart is amounts and difference:
            # Keep warnings about missing NPL months in the two-line heading
            # when the credit charts share this page with the class table.
            row = {"Indicador": "Soma das classes menos PL"}
            for month in months:
                pair = _class_delta(amounts, total, month)
                if pair is None:
                    row[month] = "N/D"
                else:
                    delta = round(pair[0], 2)
                    row[month] = ("−" if delta < 0 else "+" if delta else "") + _class_amount(delta)
            rows.append(row)
    return TableBlock(f"PL por classe e subordinação · tolerância de {PL_TOLERANCE:.0%} do PL", pd.DataFrame(rows),
                      notes=tuple(note for chart in charts for note in chart.notes) + ((difference,) if difference else ()),
                      numeric_columns=tuple(months), compact=True, snapshot=True)


def _limited_coverage(chart: ChartBlock | None) -> ChartBlock | TextBlock | None:
    """Describe sustained high multiples. Flag isolated peaks for axis selection."""
    if chart is None:
        return None
    values = [(month, value) for month, value in zip(chart.categories, chart.series[0].values) if value is not None]
    if values and all(value > COVERAGE_LIMIT for _, value in values):
        if len(values) == 1:
            month, value = values[0]
            return TextBlock(chart.title, f"{_shown_pct(value, 1)} em {month} (1 observação).")
        return TextBlock(chart.title, f"acima de dez vezes nos {len(values)} meses com cobertura calculável.")
    return replace(chart, limit=COVERAGE_LIMIT)


def _aging_chart(dashboard: Any, *, through=None) -> ChartBlock | None:
    rows = _identity_rows(_frame(getattr(dashboard, "default_aging_history_df", None)), "faixa", "percentual_inadimplencia", "informe mensal")
    if not rows:
        return None
    grouped: dict[str, dict[str, float]] = {}
    reported = {month for row in rows for month in row.values}
    for row in rows:
        days = [int(number) for number in re.findall(r"\d+", row.label)]
        if not days:
            return None
        first = days[0] if not row.label.lower().startswith("até") else 0
        label = next(name for name, low, high in _AGING_GROUPS if low <= first <= high)
        for month, value in row.values.items():
            number = _number(value)
            if number is not None:
                grouped.setdefault(label, {}).setdefault(month, 0.0)
                grouped[label][month] += number
    if not grouped:
        return None
    # A month without a value keeps its place on the time axis.
    months = sorted(reported, key=_month_key)
    series = tuple(ChartSeries(f"aging:{name}", name, tuple(grouped[name].get(month) for month in months), "%", 0)
                   for name, _, _ in _AGING_GROUPS
                   if name in grouped and max(grouped[name].values()) >= RESIDUAL_PCT)
    if not series:
        return None
    title = "Aging · % dos vencidos"
    # An empty denominator can leave months on the calendar after the
    # last reported breakdown. Date the breakdown, not the calendar.
    last = max(i for spec in series for i, value in enumerate(spec.values) if value is not None)
    if last < len(months) - 1 or (through and _month_key(months[last]) < _month_key(through)):
        title += f" · até {months[last]}"
    return ChartBlock(title, tuple(months), series, "%",
                      ("Composição dos vencidos por faixa de atraso no informe mensal, incluídos os vencidos há mais de 360 dias. Faixas sempre abaixo de 0,005% "
                       "dos vencidos permanecem no apêndice, sem reescalar as demais.",), kind="stacked")


#: A line needs at least this many observations; fewer read better as values.
_MIN_LINE_POINTS = 3


def _is_trivial(chart: ChartBlock) -> bool:
    """Constant, empty, or too short to be a line (every series with fewer
    than three observations)."""
    drawn = [spec for spec in chart.series if not spec.reference]
    if chart.kind == "line" and all(sum(value is not None for value in spec.values) < _MIN_LINE_POINTS for spec in drawn):
        return True
    if chart.kind in {"column", "stacked", "composition"} and len(chart.categories) > 2 * _MIN_LINE_POINTS:
        # One or two columns in a year of empty slots.
        informed = {index for spec in drawn for index, value in enumerate(spec.values) if value is not None}
        if len(informed) < _MIN_LINE_POINTS:
            return True
    return not any(spec.varies for spec in drawn)


def _trivial_sentence(chart: ChartBlock) -> TextBlock:
    """A constant, empty or very short series becomes a sentence, never a
    flat line or a two-point segment."""
    parts = []
    dated = True
    for spec in chart.series:
        if spec.reference:
            continue
        valid = [(month, value) for month, value in zip(chart.categories, spec.values) if value is not None]
        if len(valid) > 2:
            dated = False
            if len(chart.series) == 1 and spec.key.startswith("aging:") and all(v == 100 for _, v in valid):
                band = spec.label.removesuffix("d").lower().replace("> ", "mais de ")
                return TextBlock("Vencidos por faixa", f"100% com {band} dias de atraso nos {len(valid)} meses "
                                 f"com dados, o último em {valid[-1][0]}.")
        def shown_value(value):
            if spec.unit == "R$ mm":
                return _format_brl_compact(value * 1_000_000)
            return _shown_pct(value, spec.decimals) if spec.unit == "%" else f"{_br(value, spec.decimals)} {spec.unit}"
        shown = {_br(value, spec.decimals) for _, value in valid}
        if not valid:
            parts.append(f"{spec.label}: sem dados no período.")
        elif len(valid) == 1:
            parts.append(f"{spec.label}: {shown_value(valid[0][1])} em {valid[0][0]} (1 observação).")
        elif len(shown) > 1:
            parts.append(f"{spec.label}: " + " → ".join(f"{shown_value(value)} ({month})" for month, value in valid) + ".")
        elif spec.unit == "%" and len({v for _, v in valid}) > 1:
            low, high = min(value for _, value in valid), max(value for _, value in valid)
            if low >= 0:
                places = max(2, spec.decimals)
                first = _shown_pct(low, places)
                last = _shown_pct(high, places)
                if first == last or first.startswith(">"):
                    text = first
                elif last.startswith("<"):
                    text = last
                else:
                    text = f"{first} a {last}"
                when = f"em {valid[0][0]} e {valid[1][0]}" if len(valid) == 2 else "nos meses informados"
                parts.append(f"{spec.label}: {text} {when}.")
            else:
                peak = max(abs(low), abs(high))
                dated = False
                parts.append(f"{spec.label} · {_shown_pct(peak, max(2, spec.decimals))} em valor absoluto no pico.")
        else:
            qualifier = "nas competências disponíveis" if len(valid) < len(spec.values) else "em todo o período"
            if len(valid) == 2:
                qualifier = f"em {valid[0][0]} e {valid[1][0]}"
            parts.append(f"{spec.label}: {shown_value(valid[0][1])} {qualifier}.")
    title = re.sub(r" · até [a-z]{3}/\d{2}$", "", chart.title) if dated else chart.title
    return TextBlock(title, "\n".join(parts))


def _pairs(blocks: Iterable[Any]) -> list[tuple[Any, Any]]:
    selected = [block for block in blocks if block is not None]
    return [(selected[i], selected[i + 1] if i + 1 < len(selected) else None) for i in range(0, len(selected), 2)]


def _peak(row: _Row | None) -> float:
    return max((abs(v) for x in row.values.values() if (v := _number(x)) is not None), default=0) if row else 0


def _coverage_breakdown(credit: pd.DataFrame) -> TableBlock:
    """Explain residual cents next to the aging. Never count a gap as zero."""
    status = credit["_coverage"].copy()
    ratio = next((credit[col] for col in COVERAGES if col in credit), pd.Series(index=credit.index, dtype=float))
    status = status.mask(status.eq("") & ratio.isna(), "N/D")
    lines = []
    if "carteira_ex360" in credit:
        status = status.mask(status.eq("N/A") & credit["carteira_ex360"].eq(0).fillna(False), "empty")
    for code, band, label in (("N/R", "Residual", "N/R · base residual"), ("N/A", "Zero", "N/A · base zero"),
                              ("empty", "Sem carteira", "N/A"), ("", "Material", ""), ("N/D", "Indisponível", "N/D")):
        selected = status.eq(code)
        if not selected.any():
            continue
        if not code:
            observed = pd.to_numeric(ratio[selected], errors="coerce").dropna()
            label = _shown_pct(observed.min())
            if observed.max() != observed.min():
                label += " a " + _shown_pct(observed.max())
        largest = "N/D"
        if code != "N/D" and "npl_over90_ex360" in credit:
            balances = pd.to_numeric(credit.loc[selected, "npl_over90_ex360"], errors="coerce").dropna()
            if not balances.empty:
                value = balances.max()
                largest = f"R$ {_br(value, 2)}" if value < 1_000 else _format_brl_compact(value)
                if value and "competencia" in credit:
                    largest += " · " + _month(credit.at[balances.idxmax(), "competencia"])
        lines.append({"NPL > 90d": band, "Meses": int(selected.sum()), "Maior saldo": largest, "PDD / NPL": label})
    return TableBlock("Cobertura PDD / NPL > 90d ex-360", pd.DataFrame(lines), compact=True,
                      notes=(COVERAGE_NOTE,), numeric_columns=("Meses",))


def _coverage_peak_base(credit: pd.DataFrame) -> str:
    """For a real coverage above 100x, identify the underlying overdue balance."""
    ratios = next((credit[c] for c in COVERAGES if c in credit), None)
    if ratios is None:
        return ""
    ratios = pd.to_numeric(ratios, errors="coerce").reset_index(drop=True).dropna()
    if ratios.empty or ratios.max() <= 10_000:
        return ""
    row = credit.iloc[ratios.idxmax()]
    balance = _number(row.get("npl_over90_ex360"))
    if not balance or balance < 0 or coverage_status(row):
        return ""
    pct = _number(row.get("npl_over90_ex360_pct"))
    size = f" ({_shown_pct(pct, 3)} da carteira ex-360)" if pct is not None else ""
    return f"Em {_row_month(row)}, o NPL acima de 90 dias somava R$ {_br(balance, 2)}{size}."


def _sporadic_arrears(chart):
    """Name one or two nonzero months in a long otherwise zero series.

    Gaps stay explicit in the appendix. A missing value is never evidence of
    a zero, and a second bucket must not be merged into the first.
    """
    if chart is None or len(chart.series) != 1 or not chart.title.startswith("Vencidos de 1 a "):
        return chart
    values = [(month, v) for month, v in zip(chart.categories, chart.series[0].values, strict=True) if v is not None]
    exceptions = [(month, v) for month, v in values if v != 0]
    if len(values) < 7 or not 1 <= len(exceptions) <= 2 or any(v < 0 for _, v in exceptions):
        return chart
    detail = " e ".join(f"{_shown_pct(v, 2)} em {m}" for m, v in exceptions)
    return TextBlock(chart.title, f"{detail}. Nos demais meses com dados, a taxa foi zero.")


def _credit_panels(rows, credit, dashboard, key):
    """Arrears by bucket, their ageing and the coverage, on the ex-360 book."""
    pieces = []
    first, old, total = (rows.get(k) for k in ("npl_1_90_pct", "npl_91_360_pct", "npl_1_360_pct"))
    buckets = [_number(v) for row in (first, old) if row for v in row.values.values()]
    if buckets and not any(buckets) and any(v is not None for v in buckets):
        pieces.append(TextBlock("Vencidos de 1 a 360 dias", "zero nos meses informados.",
                                zero_indicator="os vencidos de 1 a 360 dias"))
    elif first or old:
        series = [(f"{key}:npl_1_90_pct", "1–90 dias", first), (f"{key}:npl_91_360_pct", "91–360 dias", old)]
        title = "NPL por faixa / carteira ex-360 · %"
        if _peak(old) < RESIDUAL_PCT and first:
            # Preserve the total when the second bucket is too small to draw.
            series = [(f"{key}:npl_1_90_pct", "Vencidos", total or first)]
            title = ("Vencidos de 1 a 360 dias" if total else "Vencidos de 1 a 90 dias") + " / carteira ex-360 · %"
        delayed = _chart_from_rows(title, series, "%", kind="stacked",
                                   notes=("A carteira ex-360 exclui créditos vencidos há mais de 360 dias.",))
        pieces.append(_sporadic_arrears(delayed))
    else:
        pieces.append(_chart_from_rows("NPL / carteira ex-360 · %", [
            (f"{key}:npl_over{d}_ex360_pct", f"NPL > {d}d", rows.get(f"npl_over{d}_ex360_pct")) for d in (30, 90)], "%",
            single_title="{label} / carteira ex-360 · %"))
    coverage = _limited_coverage(_chart_from_rows("Cobertura PDD / NPL > 90d ex-360 · %",
        [(f"{key}:pdd_npl_over90_ex360_pct", "PDD / NPL > 90d", rows.get("pdd_npl_over90_ex360_pct"))], "%", kind="column"))
    status = credit.get("_coverage", pd.Series(dtype="object"))
    residual = int(status.eq("N/R").sum())
    if residual and coverage is None:
        coverage = _coverage_breakdown(credit.reset_index(drop=True))
    elif residual and isinstance(coverage, ChartBlock):
        coverage = replace(coverage, caption=(*coverage.caption, f"Base residual em {residual} {'mês' if residual == 1 else 'meses'}. Ver apêndice."))
    floored = [_row_month(row) for _, row in credit.iterrows() if provision_below_write_off(row)]
    if floored and isinstance(coverage, ChartBlock):
        coverage = replace(coverage, caption=(*coverage.caption, f"N/D em {month_ranges(floored)}: provisão menor que o saldo vencido há mais de 360 dias."))
    if isinstance(coverage, ChartBlock) and (explanation := _coverage_peak_base(credit)):
        coverage = replace(coverage, caption=(*coverage.caption, explanation))
    through = _row_month(credit.iloc[-1]) if not credit.empty else None
    pieces.extend((_aging_chart(dashboard, through=through) if dashboard is not None else None, coverage))
    return _pairs(pieces)


def _high_cohorts(source: pd.DataFrame) -> str:
    """Why a vintage passes 100%: the arrears are compared with the balance
    due within 30 days, which can be small in one month."""
    if source.empty or not {"cohort_dt", "mes_ciclo", "valor_pct", "numerador", "denominador"} <= set(source):
        return ""
    rows = [(row, float(rate)) for row in source.to_dict("records") if (rate := _number(row["valor_pct"])) is not None]
    bases = {_month(row["cohort_dt"]): float(row["denominador"]) for row, _ in rows}
    high: dict[str, list[tuple[Any, float]]] = {}
    for row, rate in rows:
        if rate > 100:
            high.setdefault(_month(row["cohort_dt"]), []).append((row, rate))
    if not high:
        return ""
    if len(high) > 3:
        return (f"Taxas acima de 100% em {len(high)} de {len(bases)} safras: o saldo em atraso no mês seguinte supera o saldo a vencer "
                "em até 30 dias na origem, que é a base da taxa.")
    def money(value: float) -> str:
        return f"R$ {_br(value / 1_000, 0 if value >= 10_000 else 1)} mil" if 1_000 <= value < 1_000_000 else _format_brl_compact(value)

    said = []
    for month, cells in high.items():
        others = [value for label, value in bases.items() if label != month]
        base, usual = bases[month], float(pd.Series(others).median()) if others else 0.0
        if usual and base < usual / 2:
            said.append(f"{month}, com base de {money(base)} ante mediana de {money(usual)} nas demais")
        else:
            row = cells[0][0]
            said.append(f"{month}, com atraso de {money(float(row['numerador']))} em {row['mes_ciclo']} sobre base de {money(base)}")
    return ("Taxas acima de 100% na safra " if len(said) == 1 else "Taxas acima de 100% nas safras ") + "; ".join(said) + \
        ". A base é o saldo a vencer em até 30 dias na origem."


def _short_cohorts(block: TableBlock) -> TableBlock | ChartBlock | TextBlock:
    """Arrears that end in M1 do not need five columns of zeros, and one or
    two rates do not need a table."""
    frame = block.frame
    cells = [(str(row.iloc[0]), str(column), row[column]) for _, row in frame.iterrows() for column in frame.columns[1:]
             if not (isinstance(row[column], str) and row[column] == NOT_YET)]
    if any(_number(value) is None for *_, value in cells):
        return block
    rates = [(cohort, column, value) for cohort, column, value in cells if _number(value)]
    if 0 < len(rates) <= 2 and len(frame) >= 3 and all(float(v) > 0 for _, _, v in rates):
        said = " e ".join(f"em {column} da safra de {cohort} ({_shown_pct(float(value))})"
                           for cohort, column, value in rates)
        return TextBlock("Safras", f"Nas {len(frame)} safras, houve atraso apenas {said}.")
    zero = [column for column in frame.columns[1:] if not any(c == str(column) for _, c, _ in rates)]
    last = list(frame.columns[-len(zero):]) if zero else []
    if len(zero) < 2 or zero != last:
        return block
    kept = frame.drop(columns=zero)
    first = kept.columns[1:]
    span = f"{first[0]}–{first[-1]}" if len(first) > 1 else str(first[0])
    zeros = f"{zero[0]} {'e' if len(zero) == 2 else 'a'} {zero[-1]}"
    title = f"Safras · atraso em {span} / a vencer em 30 dias na origem · % ({zeros}: zero)"
    if len(first) == 1:
        # One rate per vintage is a monthly series.
        rates = tuple(float(_number(value)) for value in kept[first[0]])
        return ChartBlock(title, tuple(map(str, kept.iloc[:, 0])), (ChartSeries("cohort_m1", str(first[0]), rates, "%", 1),), "%",
                          block.notes, kind="column")
    return replace(block, title=title, frame=kept,
                   numeric_columns=tuple(c for c in block.numeric_columns if c in kept),
                   formats={c: f for c, f in block.formats.items() if c in kept})


def _short_migration(rows, cohort, roll):
    """Two observations fit a dated comparison better than a string of percentages."""
    if isinstance(roll, ChartBlock) and _is_trivial(roll):
        row = rows["roll_61_90_m3_pct"]
        if 2 <= len(row.values) <= 6 and not isinstance(cohort, ChartBlock):
            roll = _rows_block("Migração", "%", [replace(row, label=_ALIASES["roll_61_90_m3_pct"])], roll.notes)
    return [cohort, roll]


#: Orange tints by position between the lowest and the highest rate of a column.
_HEAT = ((.75, "F6B98A"), (.50, "FAD3B5"), (.25, "FDE9DA"))


def _heat(frame: pd.DataFrame) -> dict[tuple[Any, str], str]:
    """Background of the cohort cells. Each month is compared with itself:
    M1 is higher than M6 in every vintage."""
    fills = {}
    for column in frame.columns[1:]:
        values = {index: number for index, value in frame[column].items() if (number := _number(value)) is not None}
        low, high = min(values.values(), default=0), max(values.values(), default=0)
        second = sorted(values.values())[-2] if len(values) > 2 else high
        if 0 < second < high / 5:
            high = second  # one vintage far above the others would leave them all blank
        if len(values) < 3 or high - low < .5:
            continue
        for index, value in values.items():
            tint = next((color for share, color in _HEAT if value - low >= share * (high - low)), None)
            if tint:
                fills[(index, str(column))] = tint
    return fills


def _roll_panel(rows, key):
    """The first migration out of 60 days; the later buckets go to the appendix."""
    column = "roll_61_90_m3_pct"
    row = rows.get(column)
    points = [(abs(number), month) for month, value in (row.values if row else {}).items() if (number := _number(value)) is not None]
    if not points:
        return None
    title = "Roll 61–90 dias / carteira a vencer 3 meses antes · %"
    peak, month = max(points)
    if peak < ROLL_FLOOR_PCT:
        if peak == 0:
            return TextBlock(title, "zero nos meses com base de cálculo.",
                             zero_indicator="a migração de 61 a 90 dias (M−3)")
        number = _br(peak, 3) + "%" if peak >= .0005 else "menos de 0,001%"
        return TextBlock(title, f"abaixo de 0,05% em todos os meses, com máximo de {number} em {month}.")
    return _chart_from_rows(title, [(f"{key}:{column}", "Roll 61–90", row)], "%", decimals=2,
                           notes=("Saldo vencido de 61 a 90 dias dividido pela carteira a vencer três meses antes.",))


def _reading_date(value: Any) -> str:
    """dd/mm/aaaa of an ISO date or timestamp; "" when there is none."""
    date = pd.to_datetime(str(value or ""), errors="coerce")
    return "" if pd.isna(date) else date.strftime("%d/%m/%Y")


def _consolidated_ageing_sentence(issues: Iterable[DataIssue]) -> str:
    """Never infer the contribution of a fund from a masked basket total."""
    months = {issue.month for issue in issues if issue.kind in {"faixas", "saldo"}}
    if not months:
        return ""
    return f"Faixas de atraso N/D em {month_ranges(months)}: informes inconsistentes. Valores declarados nas notas."


def _ex360_gap_note(monthly, issues):
    """Explain a masked ex-360 balance on the slide where the line breaks.

    A basket can retain the consolidated series despite an individual issue.
    Do not claim a gap without checking the displayed month's actual balance.
    """
    if "carteira_ex360" not in monthly:
        return ""
    gaps = {_row_month(row) for _, row in monthly.iterrows() if _number(row["carteira_ex360"]) is None}
    affected = {issue.month for issue in issues if issue.kind in {"faixas", "saldo", "carteira"} and issue.month in gaps}
    if not affected:
        return ""
    return f"Carteira ex-360 N/D em {month_ranges(affected)} por inconsistência no informe. Ver Atraso e provisão."


def _panel_pairs(pairs: Iterable[tuple[Any, Any]]) -> tuple[list[tuple[Any, ...]], list[TextBlock]]:
    """Charts and tables two by two; constant, empty and very short series
    are sentences for the line under the title and take no panel."""
    panels, sentences = [], []
    for block in (block for pair in pairs for block in pair if block is not None):
        if isinstance(block, ChartBlock) and _is_trivial(block):
            block = _trivial_sentence(block)
        (sentences if isinstance(block, TextBlock) else panels).append(block)
    return [tuple(panels[i:i + 2]) for i in range(0, len(panels), 2)], sentences


def _clean_series_labels(frame: pd.DataFrame) -> pd.DataFrame:
    """'Subordinada 1 · item 3' is a source list position, not a series name."""
    if frame.empty or RETURN_SERIES_COLUMN not in frame:
        return frame
    out = frame.copy()
    stripped = out[RETURN_SERIES_COLUMN].astype(str).map(lambda value: re.sub(r"\s*·\s*item\s+\d+$", "", _clean_label(value)))
    counts = stripped.value_counts()
    out[RETURN_SERIES_COLUMN] = [
        new if counts[new] == 1 else re.sub(r"\s*·\s*item\s+(\d+)$", r" (posição \1)", _clean_label(old))
        for old, new in zip(out[RETURN_SERIES_COLUMN].astype(str), stripped)
    ]
    return out


#: Months behind each "last 12 months" return, when a class has fewer.
_WINDOW_COLUMN = "Meses"


def _months_counted(summary: pd.DataFrame) -> dict[str, int]:
    """Legacy exports without series identifiers can use unique labels only."""
    counts = {}
    for row in summary.to_dict("records"):
        label = str(row.get("class_label") or row.get("label") or "").strip()
        months = str(row.get("trailing_12m_competencias_utilizadas") or "").split(",")
        counts[label] = 0 if label in counts else sum("/" in m for m in months)
    return {label: count for label, count in counts.items() if count}


def _return_windows(matrix: pd.DataFrame, summary: pd.DataFrame, *, through=None, observations=None) -> tuple[list[tuple[str, ...]], list[str]]:
    """Mark stale/discontinuous windows and keep very short extrapolations in notes."""
    by_key = {}
    for row in summary.to_dict("records"):
        identity = str(row.get("class_key") or "").strip()
        if not identity:
            identity = "label:" + str(row.get("class_kind") or "") + ":" + str(row.get("class_label") or row.get("label") or "")
        by_key[identity] = row
    windows, notes = [], []
    keys = matrix.attrs.get("series_keys", ("",) * len(matrix))
    for index, key in zip(matrix.index, keys, strict=True):
        row = by_key.get(key, {})
        label = matrix.at[index, RETURN_SERIES_COLUMN]
        for period, spread, gap in (
            ("trailing_12m", RETURN_TRAILING_12M_IMPLIED_SPREAD_COLUMN, RETURN_TRAILING_12M_SPREAD_GAP_COLUMN),
            ("ytd", RETURN_YTD_IMPLIED_SPREAD_COLUMN, RETURN_YTD_SPREAD_GAP_COLUMN),
        ):
            used = tuple(part.strip() for part in str(row.get(period + "_competencias_utilizadas") or "").split(",") if "/" in part)
            if period == "trailing_12m":
                windows.append(used)
            if not used:
                continue
            dates = [_date(part) for part in used]
            if any(date is None for date in dates):
                continue
            if observations is not None:
                observations[(label, period)] = frozenset(_month(date) for date in dates)
            contiguous = all(a + pd.offsets.MonthBegin() == b for a, b in zip(dates, dates[1:]))
            if period == "trailing_12m":
                extra = []
                latest = _date(through) or _date(row.get("latest_competencia"))
                if latest is not None and dates[-1] < latest:
                    extra.append(f"até {_month(dates[-1])}")
                if not contiguous:
                    extra.append("com intervalos")
                if extra:
                    matrix.at[index, RETURN_SERIES_COLUMN] = f"{label} ({', '.join(extra)})"
                notes.append(f"{label} · janela e CDI: " + ", ".join(used) + ".")
            # A few weeks annualized can produce a four-digit apparent
            # spread. The actual compound return and its CDI stay visible.
            if len(used) < 3 or not contiguous:
                for column in (spread, gap):
                    if column in matrix and (value := _number(matrix.at[index, column])) is not None:
                        notes.append(f"{label} · {column} = {_br(value, 2)}. Extrapolação em janela curta ou descontínua.")
                        matrix.at[index, column] = float("nan")
    return windows, notes


def _with_partial_windows(block: Any) -> Any:
    """The number of months is a column only while some class has less than
    twelve; otherwise the heading already says it."""
    if not isinstance(block, TableBlock) or _WINDOW_COLUMN not in block.frame:
        return block
    partial = any(0 < (_number(value) or 12) < 12 for value in block.frame[_WINDOW_COLUMN])
    headings = {
        RETURN_TRAILING_12M_COLUMN: "Acum. até 12m (%)" if partial else "Acum. 12m (%)",
        RETURN_TRAILING_12M_CDI_COLUMN: "CDI no período (%)" if partial else "CDI 12m (%)",
        RETURN_TRAILING_12M_IMPLIED_SPREAD_COLUMN: "Spread sobre CDI (% a.a.)",
        RETURN_YTD_COLUMN: "No ano (%)",
    }
    notes = block.notes
    if partial:
        notes = (*notes, "Meses indica o número de competências usadas no acumulado e na comparação com o CDI.")
    frame = block.frame if partial else block.frame.drop(columns=_WINDOW_COLUMN)
    return replace(block, frame=frame.rename(columns=headings), notes=notes,
                   formats={headings.get(k, k): v for k, v in block.formats.items() if k in frame},
                   numeric_columns=tuple(headings.get(c, c) for c in block.numeric_columns if c in frame))


def _flag_returns(block: Any, flagged: Mapping[tuple[str, ...], set[str]], *, observations=None, through=None) -> tuple[Any, bool]:
    """Qualify affected returns and date prior-year YTD cells in a mixed portfolio.

    Use the actual calculation window for each series, including when its
    fund stopped reporting before the end of the selected period.
    """
    if (not isinstance(block, TableBlock) or RETURN_SERIES_COLUMN not in block.frame
            or not (flagged or (observations and through))):
        return block, False
    frame, marked = block.frame, False
    names = [column for column in ("Fundo", RETURN_SERIES_COLUMN) if column in frame]
    last = through or max((_month_key(m) for months in flagged.values() for m in months), default=(0, 0))
    for column in frame.columns:
        annual = str(column).startswith(("Acum.", RETURN_TRAILING_12M_COLUMN))
        year = str(column) in {"No ano (%)", RETURN_YTD_COLUMN}
        if not annual and not year:
            continue
        for index, row in frame.iterrows():
            key = tuple(str(row[name]) for name in names)
            months = flagged.get(key, ())
            if "*" in str(row[column]):
                continue
            number = _number(row[column])
            used = (observations or {}).get((*key, "trailing_12m" if annual else "ytd"))
            stamp = ""
            if year and number is not None and through and used:
                years = {_month_key(m)[0] for m in used}
                if len(years) == 1 and 0 <= min(years) < through[0] < 100:
                    stamp = f" (20{min(years):02d})"
            if not months and not stamp:
                continue
            if number is not None and used is not None:
                affected = not used.isdisjoint(months)
            else:
                # An excluded return has no usable window. Tie its warning
                # to the reporting date, never to the year of the last issue.
                affected = any(0 <= (last[0] - y) * 12 + last[1] - m < (12 if annual else last[1])
                               for y, m in map(_month_key, months))
            if affected or stamp:
                if frame is block.frame:
                    frame = block.frame.astype(object)
                as_pct = block.formats.get(str(column), "").startswith("percent")
                value = "N/D" if number is None else _shown_pct(number, 2) if as_pct else _br(number, 2)
                frame.at[index, column] = value + stamp + ("*" if affected else "")
                marked |= affected
    return replace(block, frame=frame), marked


def _without_unavailable(block: Any) -> tuple[Any, str]:
    """Several series whose filed return is excluded leave the table: their
    number is said once and the notes name them. Closed series, with nothing
    filed in the window, were never drawn and are not counted."""
    if not isinstance(block, TableBlock) or not block.title.startswith("Retorno acumulado por série") or RETURN_SERIES_COLUMN not in block.frame:
        return block, ""
    frame = block.frame
    values = [c for c in frame.columns if str(c).startswith(("Acum.", RETURN_TRAILING_12M_COLUMN)) or str(c) in {"No ano (%)", RETURN_YTD_COLUMN}]
    if not values:
        return block, ""
    empty = frame[values].apply(lambda column: column.map(lambda v: _is_missing(v) or str(v).strip("* ") == "N/D")).all(axis=1)
    excluded = frame[values].apply(lambda column: column.map(lambda v: str(v).strip() == "N/D*")).any(axis=1)
    absent = empty & excluded
    if absent.sum() < 3 or empty.all():
        return block, ""
    names = ", ".join(frame.loc[absent, RETURN_SERIES_COLUMN].astype(str))
    return (replace(block, frame=frame.loc[~absent], notes=(*block.notes, f"Séries sem retorno acumulado disponível: {names}.")),
            f"{absent.sum()} de {(~empty | excluded).sum()} séries sem retorno acumulado disponível (N/D), listadas nas notas.")


def _group_unavailable_series(block):
    """Use a range for consecutive series with identical unavailable returns.

    Preserve the individual names in notes. Never group distinct classes,
    different cutoff dates, partial records, or any observed value.
    """
    if (not isinstance(block, TableBlock) or not block.title.startswith("Retorno acumulado por série")
            or list(block.frame.columns[:2]) != ["Fundo", RETURN_SERIES_COLUMN]
            or not block.frame.index.is_unique):
        return block
    groups = {}
    for index, fund, name, *data in block.frame.itertuples(name=None):
        label = re.fullmatch(r"(.+) · Série ([1-9]\d*)( \(até [a-z]{3}/\d{2}\))?", str(name))
        if not label or not any(str(v) == "N/D*" for v in data):
            continue
        if all(_is_missing(v) or str(v) == "N/D*" for v in data):
            key = (fund, label[1], label[3] or "", tuple(_text(v) for v in data))
            groups.setdefault(key, []).append((index, int(label[2])))
    labels, removed, notes = {}, [], []
    for (fund, kind, cutoff, _), members in groups.items():
        numbers = sorted(n for _, n in members)
        if len(numbers) < 3 or any(b != a + 1 for a, b in zip(numbers, numbers[1:])):
            continue
        first, *rest = [i for i, _ in members]
        labels[first] = f"{kind} · Séries {numbers[0]} a {numbers[-1]}{cutoff}"
        removed.extend(rest)
        names = ", ".join(f"{kind} · Série {n}{cutoff}" for n in numbers)
        notes.append(f"{fund} · sem retorno acumulado disponível (N/D*): {names}.")
    if not removed:
        return block
    frame = block.frame.drop(index=removed)
    for index, label in labels.items():
        frame.at[index, RETURN_SERIES_COLUMN] = label
    return replace(block, frame=frame, notes=(*block.notes, *notes),
                   keep_rows=tuple(i for i in block.keep_rows if i in frame.index))


def _return_line(issues: Iterable[DataIssue], *, mark: str = "") -> str:
    """Why some returns are qualified, in one line; the detail is in the notes."""
    kinds = {issue.kind for issue in issues}
    parts = [text for found, text in (
        (UNRECONCILED in kinds, "retorno do informe sem conciliação com a cota"),
        (bool(kinds & set(LOST_RETURNS)), "meses sem retorno válido (N/D)"),
        (SERIES_BREAK in kinds, "possível troca na identificação da série"),
        (FALL in kinds, "queda de cota no período")) if found]
    if not parts:
        return ""
    text = ". ".join(part[:1].upper() + part[1:] for part in parts)
    return f"{mark}{text[:1].upper()}{text[1:]}. Detalhes nas notas."


def _monthly_return_charts(matrix: pd.DataFrame, months: list[str], *, room_for_third=False) -> list[ChartBlock]:
    """Separate junior volatility from the senior series when space permits."""
    groups = {"Sênior": [], "Subordinada e mezanino": []}
    for index, row in matrix.iterrows():
        label = str(row[RETURN_SERIES_COLUMN]).split(" (até ")[0].split(" (com intervalos)")[0]
        values = tuple(_number(row[m]) for m in months)
        if len([v for v in values if v is not None]) < 3 or len({round(v, 2) for v in values if v is not None}) < 2:
            continue
        group = "Sênior" if re.search(r"s[êe]nior", label, flags=re.I) else "Subordinada e mezanino"
        groups[group].append(ChartSeries(f"returns:{len(groups[group])}", label, values, "%", 2))
    if room_for_third or not groups["Sênior"]:
        # When the accumulated comparison is unavailable, the extra
        # quadrant can keep a volatile junior class off the mezzanine axis.
        mixed = groups["Subordinada e mezanino"]
        mez = [s for s in mixed if re.search(r"\bmez+anino\b", s.label, re.I)]
        sub = [s for s in mixed if s not in mez and re.search(r"\b(subordinada|j[uú]nior)\b", s.label, re.I)]
        if mez and sub and len(mez) + len(sub) == len(mixed) and separate_scales(
                [v for s in mez for v in s.values], [v for s in sub for v in s.values]):
            groups.pop("Subordinada e mezanino")
            groups["Mezanino"] = mez
            groups["Subordinada"] = sub
    if sum(map(len, groups.values())) > 6 or any(len(series) > 4 for series in groups.values()):
        return []
    charts = []
    for group, series in groups.items():
        if not series:
            continue
        name = group
        if group == "Subordinada e mezanino":
            name = "Cotas subordinadas" if all(s.label.startswith("Subordinada") for s in series) else "Outras séries"
        title = "Retorno mensal · " + (series[0].label if len(series) == 1 else name) + " · %"
        caption = ()
        if len(series) == 2:
            from services.portfolio_ppt_charts import coincident_pair
            same, common = coincident_pair([s.values for s in series])
            if len(same) >= 3 and 2 * len(same) >= common:
                caption = (f"As séries coincidem em {len(same)} dos {common} meses com retorno de ambas.",)
        charts.append(ChartBlock(title, tuple(months), tuple(series), "%", (CVM_RETURN_REINVESTMENT_NOTE,), caption=caption))
    return charts


#: Columns of the year that may follow thirteen months in one table.
YEAR_COLUMNS = ("CDI ano", "Spread ano")


def _monthly_with_year(result: Mapping[str, Any]) -> list[Any]:
    """The CDI and the spread of the year close the row of each series, when
    the months leave room for two columns, instead of a table of their own."""
    monthly, rest = result.get("monthly_block"), result.get("rest_block")
    short = dict(zip(("CDI no ano (%)", "Spread sobre CDI no ano (% a.a.)"), YEAR_COLUMNS))
    extra = rest.frame.iloc[:, 1:].dropna(axis=1, how="all") if rest is not None else pd.DataFrame()
    if (monthly is None or rest is None or extra.empty or not set(extra) <= set(short) or len(monthly.numeric_columns) > 13
            or not monthly.frame.index.equals(rest.frame.index) or monthly.frame.iloc[:, 0].astype(str).str.len().max() > 38):
        return [block for block in (monthly, rest) if block is not None]
    extra = extra.rename(columns=short)
    caption = "Retorno mensal, CDI e spread" if len(extra.columns) == 2 else (
        "Retorno mensal e CDI" if "CDI ano" in extra else "Retorno mensal e spread")
    return [replace(monthly, title=f"{caption} no ano · %", frame=pd.concat([monthly.frame, extra], axis=1),
                    formats={**monthly.formats, **{column: "percent:2" for column in extra}},
                    notes=tuple(dict.fromkeys((*monthly.notes, *rest.notes))), numeric_columns=(*monthly.numeric_columns, *extra.columns))]


def _visible_return_rows(block: Any) -> int:
    """Size an accumulation or history table after dropping unavailable series."""
    if not isinstance(block, TableBlock):
        return 0
    if not block.numeric_columns:
        return len(block.frame)
    return len(block.frame.dropna(how="all", subset=list(block.numeric_columns)))


def _short_returns(results, names) -> TableBlock | None:
    """Use the same recent columns for every fund, even if one closed early."""
    months = sorted({m for result in results.values() if "monthly_block" in result
                     for m in result["monthly_block"].numeric_columns}, key=_month_key)
    if not months or (len(months) > 6 and len(results) == 1):
        return None
    columns = tuple(months[-6:])
    frames, notes = [], []
    for key, result in results.items():
        block = result.get("monthly_block")
        if block is None:
            continue
        frame = block.frame.reindex(columns=[block.frame.columns[0], *columns]).dropna(how="all", subset=list(columns))
        if frame.empty:
            continue
        if len(results) > 1:
            frame.insert(0, "Fundo", names[key])
        frames.append(frame)
        notes.extend(block.notes)
    if not frames or sum(map(len, frames)) > 14:
        return None
    joined = pd.concat(frames, ignore_index=True)
    keys = 2 if len(results) > 1 else 1
    return TableBlock("Retorno mensal por série · %", joined,
                      {m: "percent:2" for m in columns}, tuple(dict.fromkeys(notes)), columns, key_columns=keys)


def _recent_return_medians(results: Mapping[str, dict]) -> TableBlock | None:
    """A basket may have many monthly observations and just two usable totals."""
    from services.portfolio_return_distribution import by_class

    months = tuple(sorted({m for result in results.values() if "monthly_block" in result
                           for m in result["monthly_block"].numeric_columns}, key=_month_key)[-6:])
    if not months:
        return None
    year, month = _month_key(months[-1])
    groups = by_class(results, months, f"{month:02d}/{2000 + year}")
    if not groups:
        return None
    rows, notes = [], ["Mediana simples das séries com retorno disponível em cada mês."]
    for group in groups:
        lo, hi = min(group.counts), max(group.counts)
        rows.append({"Classe": group.name, "Séries por mês": str(lo) if lo == hi else f"{lo} a {hi}",
                     **dict(zip(months, group.medians))})
        notes.append(f"{group.name} · nº de séries por mês: " + ", ".join(
            f"{m} ({n})" for m, n in zip(months, group.counts)))
    return TableBlock("Mediana dos retornos mensais por classe · %", pd.DataFrame(rows),
                      {m: "percent:2" for m in months}, tuple(notes), months, key_columns=2)


def _return_distribution(results: Mapping[str, dict]) -> list[TableBlock | ChartBlock]:
    """Give a large basket a readable body without selecting winners or losers."""
    from statistics import median
    from services.portfolio_return_distribution import by_class

    months = tuple(sorted({m for result in results.values() if "monthly_block" in result
                           for m in result["monthly_block"].numeric_columns}, key=_month_key))
    if not months:
        return []
    year, month = _month_key(months[-1])
    buckets = by_class(results, months, f"{month:02d}/{2000 + year}")
    if not buckets:
        return []
    count_note = tuple(f"{g.name} · séries com retorno em cada mês: " +
                       ", ".join(f"{m} ({n})" for m, n in zip(months, g.counts)) for g in buckets)
    charts, table = [], []
    for group in buckets:
        chart = ChartBlock(f"Mediana mensal · {group.name} · %", months, (
            ChartSeries("returns:0", group.name, group.medians, "%", 2),), "%",
            (CVM_RETURN_REINVESTMENT_NOTE, *count_note))
        if not _is_trivial(chart) and len(charts) < 3:
            charts.append(chart)
        if group.latest or group.annual:
            table.append({
                "Classe": group.name, "Nº no mês": len(group.latest),
                "Mês": median(group.latest) if group.latest else None,
                "Nº em 12m": len(group.annual), "12m": median(group.annual) if group.annual else None,
                "CDI 12m": group.annual_cdi,
            })
    if not table:
        return charts
    frame = pd.DataFrame(table)
    if not any(g.annual for g in buckets):
        frame = frame.drop(columns=["Nº em 12m", "12m", "CDI 12m"])
    columns = tuple(frame.columns[1:])
    summary = TableBlock(
        f"Medianas e nº de séries · {months[-1]} · %", frame,
        {col: "number:0" if col.startswith("Nº") else "percent:2" for col in columns},
        (CVM_RETURN_REINVESTMENT_NOTE, *count_note), columns, compact=True,
    )
    return [summary, *charts]


def _return_blocks(outputs: Any, cnpj: str, monthly: pd.DataFrame, monthly_cdi_rates_by_fund, benchmark_spreads_by_fund,
                   lost: Iterable[str] = ()) -> dict[str, Any]:
    """``lost``: classes whose return is N/D for a reason said on the slide."""
    history = _frame(_lookup(getattr(outputs, "fund_return_history", {}), cnpj))
    summary_frame = _frame(_lookup(getattr(outputs, "fund_return_summary", {}), cnpj))
    history_dates = [value for value in history.get("competencia", pd.Series(dtype="object")).map(_date) if value is not None]
    visual_frame = monthly if not monthly.empty else _frame(getattr(outputs, "consolidated_monthly", None))
    visual_dates = [value for value in visual_frame.get("competencia", pd.Series(dtype="object")).map(_date) if value is not None]
    summary_dates = [value for value in summary_frame.get("latest_competencia", pd.Series(dtype="object")).map(_date) if value is not None]
    end_dates = [*history_dates, *summary_dates]
    # Producer summaries keep their calculation buffer. The monthly
    # presentation cells obey the independently selected visual window.
    start = min(visual_dates) if visual_dates else min(history_dates) if history_dates else None
    end = max(end_dates) if end_dates else max(visual_dates) if visual_dates else None
    months = max(1, (end.year - start.year) * 12 + end.month - start.month + 1) if start is not None and end is not None else max(1, len(monthly))
    interruptions = {}
    if "series_interruption" in history:
        for row in history.loc[history["series_interruption"]].to_dict("records"):
            interruptions.setdefault(str(row["class_key"]), set()).add(_month(row["competencia"]))
    benchmark = _lookup(benchmark_spreads_by_fund, cnpj) if benchmark_spreads_by_fund is not None else None
    if interruptions and benchmark:
        benchmark = {key: value for key, value in benchmark.items() if key not in interruptions}
    matrix = build_fund_return_matrix(
        outputs, cnpj, months=months,
        monthly_cdi_rates=_lookup(monthly_cdi_rates_by_fund, cnpj) if monthly_cdi_rates_by_fund is not None else None,
        benchmark_spreads=benchmark,
    )
    result: dict[str, Any] = {"history": history, "summary": summary_frame, "matrix": matrix}
    if matrix.empty:
        return result
    if visual_dates:
        visible_months = {_month(value) for value in visual_dates}
        matrix = matrix.loc[:, [column for column in matrix if not (len(str(column)) == 6 and str(column)[3:4] == "/") or str(column) in visible_months]].copy()
    raw_series = matrix[RETURN_SERIES_COLUMN].astype(str).tolist() if RETURN_SERIES_COLUMN in matrix else []
    matrix = _clean_series_labels(matrix)
    # "Até jul/26" qualifies the cumulative window only. A later filed
    # monthly value can be valid while the corresponding total is unavailable.
    monthly_labels = matrix[RETURN_SERIES_COLUMN].copy()
    observations = {}
    periods, window_notes = _return_windows(
        matrix, summary_frame, observations=observations,
        through=(getattr(outputs, "metadata", None) or {}).get("display_period_end"))
    if raw_series:
        # Cumulative labels can now include a cut-off date or a gap.
        result["labels"] = dict(zip(raw_series, matrix[RETURN_SERIES_COLUMN].astype(str)))
        result["observations"] = {
            (shown, period): observations[plain, period]
            for plain, shown in zip(monthly_labels, matrix[RETURN_SERIES_COLUMN])
            for period in ("trailing_12m", "ytd") if (plain, period) in observations
        }
    result.update(matrix=matrix, windows=periods)
    month_columns = [column for column in matrix if len(str(column)) == 6 and str(column)[3:4] == "/"]
    # A later isolated monthly return can coexist with an older accumulation.
    # State the distinction without extending the window across missing months.
    months = {m: _month_key(m) for m in month_columns}
    for (_, row), used in zip(matrix.iterrows(), periods, strict=True):
        if used:
            end = _month_key(_month(used[-1]))
            if any(key > end and _number(row[m]) is not None for m, key in months.items()):
                result["monthly_after_window"] = True
                break
    summary_columns = [column for column in (RETURN_SERIES_COLUMN, RETURN_TRAILING_12M_COLUMN, RETURN_TRAILING_12M_CDI_COLUMN,
                                             RETURN_TRAILING_12M_IMPLIED_SPREAD_COLUMN, RETURN_YTD_COLUMN) if column in matrix]
    rest_columns = [column for column in matrix if column not in summary_columns and column not in month_columns]
    formats = {str(column): "number:0" if "bps" in str(column) else "percent:2" for column in matrix.columns[1:]}
    label_note = "Séries originais: " + "; ".join(raw_series) + "\n" + "\n".join(window_notes)
    if lost:
        label_note += "\nRetornos sem conciliação: " + ", ".join(sorted(lost)) + "."
    # A series with no usable return does not merit an empty row. Its
    # identity, window and filing problem remain in the coverage notes.
    keep_rows = ()
    informed = [number for column in [*month_columns, RETURN_TRAILING_12M_COLUMN, RETURN_YTD_COLUMN] if column in matrix
                for value in matrix[column] if (number := _number(value)) is not None]
    if informed and all(value == 0 for value in informed):
        result["summary_block"] = TextBlock("Retorno por cota", "Rentabilidade de 0,00% nas observações informadas.")
    elif not any(_number(value) is not None for column in summary_columns[1:] for value in matrix[column]):
        result["summary_block"] = TextBlock("Acumulados", "Sem acumulado disponível no ano ou em 12 meses.")
    else:
        table = matrix[summary_columns].copy()
        if RETURN_TRAILING_12M_COLUMN in table:
            legacy = _months_counted(summary_frame) if not matrix.attrs.get("series_keys") else {}
            table.insert(table.columns.get_loc(RETURN_TRAILING_12M_COLUMN) + 1, _WINDOW_COLUMN, pd.Series(
                [(len(used) or legacy.get(label)) if _number(value) is not None else None
                 for label, used, value in zip(raw_series, periods, table[RETURN_TRAILING_12M_COLUMN], strict=True)], index=table.index, dtype=object))
        result["summary_block"] = TableBlock("Retorno acumulado por série · %", table,
            {**{str(c): formats[str(c)] for c in summary_columns[1:]}, _WINDOW_COLUMN: "number:0"},
            (CVM_RETURN_REINVESTMENT_NOTE, label_note), tuple(map(str, table.columns[1:])), keep_rows=keep_rows)
    twelve = [_number(value) for value in matrix.get(RETURN_TRAILING_12M_COLUMN, pd.Series(dtype=float))]
    cdi = [_number(value) for value in matrix.get(RETURN_TRAILING_12M_CDI_COLUMN, pd.Series(dtype=float))] or [None] * len(twelve)
    # A series without a 12-month return is not an empty bar slot.
    shown = [index for index, value in enumerate(twelve) if value is not None]
    windows = [_number(value) for value in result["summary_block"].frame.get(_WINDOW_COLUMN, pd.Series([None] * len(twelve)))] \
        if isinstance(result["summary_block"], TableBlock) else []
    if windows and len(shown) == 1 and (windows[shown[0]] or 12) < 3:
        shown = []  # one or two months of one series: the table already says it
    if 0 < len(shown) <= 8 and windows:
        # A shorter window is named by its months, for the series and the CDI.
        whole_year = all((windows[index] or 12) >= 12 for index in shown)
        same_window = {windows[index] for index in shown}
        cdi_name = "CDI 12m" if whole_year else "CDI no mesmo período" if len(same_window) > 1 else \
            f"CDI ({_br(next(iter(same_window)), 0)}\u00a0{'mês' if same_window == {1} else 'meses'})"
        return_name = "Retorno 12m" if whole_year else "Retorno até 12m"
        categories = [str(matrix[RETURN_SERIES_COLUMN].iloc[index]) + ("" if not windows[index] or windows[index] >= 12 else
                      f" ({_br(windows[index], 0)}\u00a0{'mês' if windows[index] == 1 else 'meses'})") for index in shown]
        twelve = [twelve[index] for index in shown]
        cdi = [cdi[index] for index in shown]
        series = [ChartSeries("return_12m", return_name, tuple(twelve), "%", 2)]
        known_cdi = {round(value, 4) for value in cdi if value is not None}
        if len(known_cdi) == 1 and None not in cdi and len({periods[index] for index in shown}) == 1:
            # Same window for every series: the CDI is one reference bar.
            categories.append(cdi_name)
            series = [ChartSeries("return_12m", return_name, (*twelve, cdi[0]), "%", 2)]
        elif known_cdi:
            series.append(ChartSeries("cdi_12m", cdi_name, tuple(cdi), "%", 2))
        result["chart"] = ChartBlock(("Retorno 12m" if whole_year else "Retorno em até 12 meses") + " por série" + (" vs. CDI" if known_cdi else "") + " · %",
                                     tuple(categories), tuple(series), "%", (CVM_RETURN_REINVESTMENT_NOTE,), kind="bar")
    cdi_notes = (CVM_RETURN_REINVESTMENT_NOTE, f"CDI: {matrix.attrs.get('cdi_source', 'benchmark não solicitado')}",
                 f"CDI sem competência: {matrix.attrs.get('cdi_missing_competencias', ())}", label_note)
    if month_columns:
        monthly_frame = matrix[[RETURN_SERIES_COLUMN, *month_columns]].copy()
        monthly_frame[RETURN_SERIES_COLUMN] = monthly_labels
        chart_frame = monthly_frame.copy()
        for index, key in zip(chart_frame.index, matrix.attrs.get("series_keys", ())):
            for month in interruptions.get(key, ()):
                if month in month_columns:
                    chart_frame.at[index, month] = float("nan")
        result["history_charts"] = _monthly_return_charts(chart_frame, month_columns, room_for_third="chart" not in result)
        result["monthly_block"] = TableBlock("Retorno mensal por série · %", monthly_frame,
            {str(c): "percent:2" for c in month_columns}, cdi_notes, tuple(map(str, month_columns)), keep_rows=keep_rows)
    if rest_columns:
        with_data = [column for column in rest_columns if matrix[column].notna().any()]
        title = ("CDI e remuneração de emissão" if any("Emissão" in c for c in with_data) else
                 "CDI e spread no ano" if any("Spread" in c for c in with_data) else "CDI no ano")
        headings = {
            RETURN_YTD_CDI_COLUMN: "CDI no ano (%)",
            RETURN_YTD_IMPLIED_SPREAD_COLUMN: "Spread sobre CDI no ano (% a.a.)",
            RETURN_YTD_SPREAD_GAP_COLUMN: "Diferença no ano vs. emissão (bps)",
        }
        rest_frame = matrix[[RETURN_SERIES_COLUMN, *rest_columns]].rename(columns=headings)
        result["rest_block"] = TableBlock(
            title, rest_frame, {headings.get(c, c): formats[c] for c in rest_columns},
            cdi_notes, tuple(rest_frame.columns[1:]),
        )
    return result


def _short_citation(value: str) -> str:
    """Number, date and pages of the first document cited; the complete
    citations stay in the notes. Paths of the working copy are never shown."""
    numbers = list(dict.fromkeys(re.findall(r"\bID\s*(?:Fundos\.NET\s*)?(\d{4,})", value)))
    if not numbers:
        # A search without documents: what was consulted and when.
        pieces = [re.sub(r"\s*(?:registrada |registrado )?(?:em |no |na )?(?:data|reports)/\S+", "", piece).strip(" ,")
                  for piece in re.split(r"\s*[;|·]\s*", value) if not re.match(r"https?://", piece)]
        return next((piece for piece in pieces if piece), "Nas notas")
    # Date and pages are read after the number they belong to: a citation may
    # open with the day the reading was made.
    first = value[value.index(numbers[0]) + len(numbers[0]):]
    if len(numbers) > 1:
        first = first[:first.index(numbers[1])] if numbers[1] in first else first
    found = [re.search(r"\b\d{2}/\d{2}/\d{4}\b", first), re.search(r"\bpp?\.\s*\d[\d\s,e–-]*\d|\bpp?\.\s*\d+", first)]
    others = len(numbers) - 1
    return " · ".join([f"Fundos.NET ID {numbers[0]}", *(match[0].strip(" ,") for match in found if match)]) + (
        f" (+{others} documento{'s' if others > 1 else ''} nas notas)" if others else "")


#: Parts of a curated text that only say what the reading did not find.
_ABSENCE = re.compile(
    r"não (?:foi |foram )?(?:localizad|identificad|informad|obtid|encontrad|transcrit|preenchid|confirmad|definid|validad)"
    r"|\ba confirmar\b|^(?:conferir|confirmar|reconciliar)\b|inacessíve|em branco|sem parâmetro|sem spread final"
    r"|^requer documento|\bausente\b", re.IGNORECASE)


def _documented_part(value: Any) -> Any:
    """What a curated field documents. "Vencimento 09/2027; cronograma não
    localizado" keeps the maturity; a text that is only absence is missing."""
    if _is_missing(value) or not isinstance(value, str):
        return None if _is_missing(value) else value
    value = re.sub(r"\s*Não ativar calendário[^.;]*", "", value)  # an instruction to who prepared the base
    parts = [re.sub(r"(?<!a\.a)\.$", "", part.strip()) for part in re.split(r";(?![^()]*\))", value)]
    kept = [part for part in parts if part and not _ABSENCE.search(part)]
    text = re.sub(r"^Remetid[ao]s? a(?:o|os)? (item .+)$", lambda match: match[1][:1].upper() + match[1][1:], "; ".join(kept))
    return text[:1].upper() + text[1:] if text else None


#: Words joined by the text layer of the PDFs.
_GLUED = (("percentuaisdosaldoconformeato", "percentuais do saldo conforme ato"), ("Condicionadoaoregulação", "Condicionada ao regulamento"),
          ("júniorcondicionada", "júnior condicionada"), ("mezaninoO–S encerradas em25", "mezanino O–S encerradas em 25"),
          ("encerrada2025", "encerrada em 2025"), ("conformewaterfall", "conforme waterfall"),
          ("júnior sujeita asubordinação eeventos", "júnior sujeita à subordinação e a eventos"),
          ("Juros por12 meses; principal+juros em12 parcelas mensais seguintes; prazo24 meses",
           "Juros por 12 meses e, em seguida, 12 parcelas mensais de principal e juros. Prazo de 24 meses"),
          ("mezaninoXIV eXV", "mezanino XIV e XV"), ("mezz B eC", "mezz B e C"),
          ("PreferencialD e HYIV", "Preferencial D e HY IV"), ("ofertasecundária", "oferta secundária"))


def _deck_units(value: Any) -> Any:
    """Curated texts in the notation of the deck: "R$ 200 mm", "nov/26",
    "CDI + 1,42% a.a.". Only spacing and units change, never a number."""
    if not isinstance(value, str):
        return value
    text = re.sub(r"(?<=\d), (?=\d+\s?%)|(?<=R\$ \d), (?=\d{2,}\b)", ",", value)  # "16, 6667%", from the text of the PDF
    text = re.sub(r"\b(DI|CDI|IPCA)\s?\+\s?(?=\d)", r"\1 + ", text)
    text = re.sub(r"(?<=\d%)(?=a\.a)", " ", text)
    text = re.sub(r"\bconforme(?=(?:ato|quantidades|waterfall|suplemento|regulamento)\b)", "conforme ", text)
    # Joined tokens in supplements. Keep identifiers, ordinal suffixes
    # and original timing (e.g. exit and redemption) distinct.
    text = re.sub(r"(?<=[^\W_])(?=R\$\s*\d)", " ", text)
    for glued, words in _GLUED:
        text = text.replace(glued, words)
    text = re.sub(r"\b(Sênior|Júnior|Mezanino|mezz|mês|ao|no|resgate)(?=\d)", r"\1 ", text, flags=re.I)
    text = re.sub(r"\b((?i:sênior|júnior|mezanino))(?=[A-Z]+\b)", r"\1 ", text)
    text = re.sub(r"\b(Mezanino [AB])(?=\d+ª\b)", r"\1 ", text)
    text = re.sub(r"(?<=[A-Z])(?=\d+ª\s*(?:série|emissão)\b)", " ", text)
    text = re.sub(r"(?<=\d[ªº])(?=série\b|emissão\b|mês\b)", " ", text, flags=re.I)
    text = re.sub(r"(?<=[^\W\d_]):(?=\d+(?:\s+parcelas|[ªº])\b)", ": ", text)
    text = re.sub(r"; saída no (\d+º) mês; data de resgate (\d+º) mês no texto\b",
                  r". O período de saída começa no \1 mês. O documento prevê o resgate no \2 mês", text)
    text = re.sub(r"(R\$ [\d.,]+) mi\b", r"\1 mm", text)
    text = re.sub(r"(R\$ [\d.,]+(?: (?:mil|mm|bi))?)–R\$ ", r"\1–", text)
    return re.sub(r"\bIME (\d{2}/\d{4})\b", lambda match: f"informe de {_month(match[1])}", text)


def _shorten_long_cells(frame: pd.DataFrame, entity: str, clauses: list[dict[str, str]], *, target: str = "anexo") -> pd.DataFrame:
    """Long legal text leaves the cell; the full clause goes to the appendix
    (or to the notes, e.g. ``target="notas da Ficha documental"``, in a summarized large basket)."""
    out = frame.copy()
    for row_index in range(len(out)):
        for column in out.columns[1:]:
            value = out.iat[row_index, out.columns.get_loc(column)]
            if isinstance(value, str) and str(column).casefold().startswith("fonte") and len(value) > 120:
                out.iat[row_index, out.columns.get_loc(column)] = _short_citation(value)
                continue
            if isinstance(value, str) and len(value) > _LONG_CELL:
                code = f"C{len(clauses) + 1}"
                clauses.append({"Ref.": code, "Campo": f"{column} · {out.iat[row_index, 0]}" if entity == "" else f"{entity} · {out.iat[row_index, 0]}",
                                "Cláusula integral": value})
                out.iat[row_index, out.columns.get_loc(column)] = f"{_opening(value)} · texto integral em {code} ({target})"
    return out


#: The report has the receivables before and after the provision; this one is after.
NET_RECEIVABLES = "Direitos creditórios líquidos de provisão / PL"


def _position_at_deck_month(found: dict[str, str], competence: str, monthly: pd.DataFrame | None, *, single_fund: bool) -> dict[str, str]:
    """The fund sheet at the month of the deck. The documentary base is
    usually one month behind the monthly report; with the same definitions,
    the report replaces it and the sheet stops showing two values for PL."""
    base = _ordered(monthly) if monthly is not None else pd.DataFrame()
    if base.empty or not {"pl_total", "carteira_liquida", "subordinacao_total_pct"} <= set(base):
        return found
    last = base.iloc[-1]
    month = _month(last.get("competencia", last.get("competencia_dt")))
    worth, net, subordinated = (_number(last[column]) for column in ("pl_total", "carteira_liquida", "subordinacao_total_pct"))
    if not worth or worth <= 0:
        return found
    # Never take a complement as evidence for the senior tranche. A filed
    # position, even for an older requested month, has priority over a later
    # analytical profile. Missing components cannot inherit the other date.
    found = {label: value for label, value in found.items()
             if label not in {"Direitos creditórios / PL", "Cotas sênior / PL", "Cotas subordinadas / PL"}}
    current = {"Posição": month, "PL": _format_brl_compact(worth)}
    if net is not None:
        current[NET_RECEIVABLES] = _br(net / worth * 100, 1) + "%"
    if last.get("_single_class", False) and not last.get("_class_gap", False):
        kind = next(label for column, label in (("pl_senior", "sênior"), ("pl_mezzanino", "mezanino"), ("pl_subordinada_strict", "subordinada"))
                    if abs(_number(last.get(column)) or 0) >= 1)
        if single_fund:
            current["Cotas no informe"] = f"Classe única ({kind})"
        else:  # the comparison has one column for the senior and one for the others
            current["Cotas sênior / PL"], current["Mezanino e subordinadas / PL"] = ("Classe única", "—") if kind == "sênior" else ("—", "Classe única")
    elif not last.get("_class_gap", False):
        senior = _number(last.get("pl_senior"))
        if senior is not None and 0 <= senior <= worth + .01:
            current["Cotas sênior / PL"] = _br(senior / worth * 100, 1) + "%"
        if subordinated is not None:
            current["Mezanino e subordinadas / PL"] = _br(subordinated, 1) + "%"
    if single_fund:
        current = {label: value for label, value in current.items() if label not in {"Posição", "PL"}}  # beside the snapshot
    out: dict[str, str] = {}
    for label, value in found.items():
        if label == "Posição documental":
            out.update(current)
        elif label not in current and label != "PL documental":
            out[label] = value
    return out if "Posição documental" in found else {**current, **found}


_STANDING_REFERENCES = {"Leitura documental", "Janela solicitada e consulta", "Posição comum", "Posição comum · última observada",
                        "Ativos no informe mensal", "Metodologia"}
#: In the sheet beside the snapshot of a single fund.
_SINGLE_FUND_REFERENCES = {"Fundos", "Regulamento"}
#: Said nowhere else in the deck.
_VISIBLE_REFERENCES = {"Alcance da comparação", "Parte indisponível", "Sem informe mensal"}
NOT_REPRESENTATIVE = "N/R: sem representatividade (base residual)."


def _with_legend(page: SlideSpec) -> SlideSpec:
    """The code is explained on the page that uses it."""
    coded = any(isinstance(block, TableBlock) and block.frame.isin(["N/R"]).any().any() for block in page.blocks)
    return replace(page, caveat=(*page.caveat, NOT_REPRESENTATIVE)) if coded else page


def _undocumented_series(frame: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    """Series known by name, and at most by maturity, make one sentence. A
    table with a line of N/D for each of them says the same in three pages."""
    fields = [c for c in ("Data", "Volume (R$ mm)", "Remuneração") if c in frame]
    if frame.empty or "Série / classe" not in frame:
        return frame, ""
    maturity = (frame["Amortização"].map(lambda v: re.fullmatch(r"Vencimento indicado (\d{2}/\d{4})\.?", str(v).strip()) if not _is_missing(v) else "")
                if "Amortização" in frame else pd.Series("", index=frame.index))
    bare = maturity.map(lambda found: found is not None)
    if fields:
        bare &= frame[fields].apply(lambda column: column.map(_is_missing)).all(axis=1)
    if bare.sum() < 3:
        return frame, ""
    classes: dict[str, dict[int, str]] = {}
    other: list[str] = []
    for index in frame.index[bare]:
        label = re.sub(r"\s+[—–-]\s+posição histórica.*$", "", str(frame.at[index, "Série / classe"]))
        found = maturity[index]
        due = f" ({_month(found[1])})" if found else ""
        numbered = re.fullmatch(r"(\d+)ª\s+(\S+)", label)
        if numbered:
            classes.setdefault(numbered[2], {}).setdefault(int(numbered[1]), f"{numbered[1]}ª{due}")
        elif label + due not in other:
            other.append(label + due)
    parts = [f"{kind.capitalize()}: " + ", ".join(series[n] for n in sorted(series)) for kind, series in sorted(classes.items(), reverse=True)]
    text = "; ".join([*parts, *other]) + "." + (" Vencimento entre parênteses." if maturity[bare].map(bool).any() else "")
    rest = frame.loc[~bare]
    return rest.drop(columns=[c for c in rest if rest[c].map(_is_missing).all()]), text


def _fund_sheets_frame(position_rows, subordination_summary) -> pd.DataFrame:
    """One line per fund. A fund without the monthly report of the deck keeps
    its documentary position in the same columns, told apart by the month."""
    columns = ("Posição", "PL", NET_RECEIVABLES, "Direitos creditórios / PL", "Cotas sênior / PL", "Mezanino e subordinadas / PL",
               "Cotas subordinadas / PL", "Cotas no informe", "Subordinação mínima")
    rows = []
    for name, found, _ in position_rows:
        values = {"Posição": found.get("Posição documental"), "PL": found.get("PL documental"), **found}
        values["Subordinação mínima"] = subordination_summary(name) or found.get("Subordinação mínima")
        rows.append({"Fundo": name, **{column: values.get(column) or "N/D" for column in columns}})
    frame = pd.DataFrame(rows)
    frame = frame.drop(columns=[column for column in columns if frame[column].eq("N/D").all()])
    if "Posição" in frame and frame["Posição"].nunique() == 1 and not any("Posição documental" in found for _, found, _ in position_rows):
        frame = frame.drop(columns="Posição")  # the month of the deck, already in the context line
    return frame


def _opening(value: str, limit: int = 160) -> str:
    """The beginning of a long clause, stopped where a sentence or a clause
    ends: the cell says what it is about instead of only pointing away."""
    text = " ".join(value.split())
    head = text[:limit]
    for mark in (". ", "; ", ", ", " "):
        # "cl. 7.1" is not the end of a sentence: the cut keeps some text.
        position = head.rfind(mark)
        if position >= limit // 3:
            return head[:position].rstrip(" ,;:.(")
    return head


def _omittable_columns(block: TableBlock, empty: list) -> list:
    """Preserve internal gaps in cycle and monthly history tables, even
    when the layout splits a table a second time. Annual benchmarks are
    not observations on the monthly timeline.
    """
    if not empty:
        return empty
    label, *values = block.frame.columns
    if label == "Safra" and all(re.fullmatch(r"M[1-6]", str(c)) for c in values):
        timeline = values
    elif label == "Indicador" or (label == "Série" and "Retorno mensal" in block.title):
        timeline = [c for c in values if _month_key(c) != (9999, 99)]
    else:
        return empty
    observed = [i for i, c in enumerate(timeline) if c not in empty]
    if len(observed) < 2:
        return empty
    gaps = set(timeline[observed[0] + 1:observed[-1]])
    return [c for c in empty if c not in gaps]


def _prune_empty(block: Any) -> tuple[Any, list[str]]:
    """Series tables without any value in a row or column lose that row or
    column; what was left out is said once in the coverage slide."""
    if not isinstance(block, TableBlock) or not block.numeric_columns or block.frame.empty:
        return block, []
    frame = block.frame
    numeric = [column for column in frame.columns[1:] if column in block.numeric_columns]
    missing = frame[numeric].apply(lambda column: column.map(_is_missing)) if numeric else pd.DataFrame()
    if missing.empty:
        return block, []
    empty_columns = _omittable_columns(block, [column for column in numeric if missing[column].all()])
    # An omitted month is named in the notes. Charts retain the calendar
    # and their gaps, including when no series reports the month.
    others = [column for column in frame.columns[1:] if column not in numeric]
    names = frame.iloc[:, :max(1, block.key_columns)].map(_text).agg(" · ".join, axis=1)
    others = [column for column in others if column not in frame.columns[:block.key_columns]]
    empty_rows = missing.all(axis=1) & (frame[others].apply(lambda column: column.map(_is_missing)).all(axis=1) if others else True)
    all_empty = bool(empty_rows.all())
    empty_rows &= ~frame.index.isin(block.keep_rows)
    if not empty_columns and not empty_rows.any():
        return block, []
    if all_empty or len(empty_columns) == len(frame.columns) - 1:
        return None, [f"{block.title}: sem valores no período."]
    said = []
    if empty_rows.any():
        said.append(f"{block.title}: sem valores no período para " + ", ".join(names.loc[empty_rows]) + ".")
    if empty_columns:
        said.append(f"{block.title}: colunas sem valores omitidas ({', '.join(map(str, empty_columns))}).")
    kept = frame.loc[~empty_rows].drop(columns=empty_columns)
    return replace(block, frame=kept, numeric_columns=tuple(c for c in block.numeric_columns if c in kept)), said


#: A theme's reading table in the body: longer tables go to the appendix.
BODY_TABLE_ROWS = 20

#: Above this many funds the per-fund annex becomes one comparison table.
FUND_ANNEX_MAX_FUNDS = 12
FUND_ANNEX_MODES = ("auto", "metrics", "full", "summary")

# Small multiples of the per-fund annex: (column, title, unit, shared scale).
# Ratios share one scale so funds compare at a glance; volumes and coverage
# (which spikes when NPL is near zero) keep each fund's own scale.
_FUND_METRICS = (
    ("pl_total", "PL total · R$ milhões", "R$ mm", False),
    ("subordinacao_total_ex360_pct", "Subordinação ex-360 · %", "%", True),
    ("npl_over30_ex360_pct", "NPL > 30d ex-360 · %", "%", True),
    ("npl_over90_ex360_pct", "NPL > 90d ex-360 · %", "%", True),
    ("pdd_npl_over90_ex360_pct", "Cobertura PDD / NPL > 90d ex-360 · %", "%", False),
    ("roll_61_90_m3_pct", "Roll 61–90 / a vencer M-3 · %", "%", True),
)


#: Total assets up to this multiple of net worth need no explanation.
_ASSETS_LIMIT = 1.4


def _assets_over_worth(monthly: pd.DataFrame, dashboard: Any) -> str:
    """Ratios over net worth far above 100% come from assets the quotas do not
    fund: the slide gives the total they are part of."""
    assets, base = _frame(getattr(dashboard, "asset_history_df", None)), _ordered(monthly)
    if base.empty or not {"competencia", "ativos_totais"} <= set(assets.columns):
        return ""
    month, worth = _row_month(base.iloc[-1]), _number(base.iloc[-1].get("pl_total"))
    total = next((_number(row["ativos_totais"]) for row in assets.to_dict("records") if _month(row["competencia"]) == month), None)
    if not worth or not total or worth <= 0 or total < _ASSETS_LIMIT * worth:
        return ""
    return f"Ativo total de {_format_brl_compact(total)} em {month}, {_br(total / worth, 1)}x o PL."


def _perimeter(monthly: pd.DataFrame, requested: int) -> tuple[str, tuple[str, ...]]:
    """Count against the user's basket, not the subset that could be loaded."""
    if requested <= 1 or "funds_present_count" not in monthly:
        return "", ()
    observations = [(_row_month(row), int(n)) for _, row in _ordered(monthly).iterrows()
                    if (n := _number(row["funds_present_count"])) is not None]
    if not observations or all(n == requested for _, n in observations):
        return "", ()
    last, count = observations[-1]
    first, initial = observations[0]
    counts = {n for _, n in observations}
    of = f"{count} de {requested}" if count != requested else str(count)
    if len(counts) > 1 and initial != count:
        caption = f"Consolidado com {initial} fundo{'s' if initial != 1 else ''} em {first} e {of} em {last}"
    elif len(counts) > 1:
        caption = f"Consolidado com {of} fundos em {last} e no mínimo {min(counts)} no período"
    else:
        caption = f"Consolidado com {of} fundos em {last}"
    return caption + ".", tuple(f"{m} · {n} de {requested} fundos com informe." for m, n in observations)


def _fund_metric_charts(fund_scopes: list[tuple[str, str, pd.DataFrame, pd.DataFrame, pd.DataFrame]]) -> tuple[list[tuple[str, tuple[ChartBlock, ...]]], list[str]]:
    """One page per metric with one small chart per fund, on common months.
    A metric that is constant in every fund is a sentence, not a page."""
    pages, constant = [], []
    for column, title, unit, shared in _FUND_METRICS:
        rows = {}
        for cnpj, name, monthly, monitor, _ in fund_scopes:
            source = _ordered(monitor if column in monitor else monthly)
            if source.empty or column not in source or "competencia" not in source:
                continue
            values = {_month(month): _number(value) for month, value in zip(source["competencia"], source[column])}
            if unit == "R$ mm":
                values = {month: value / 1_000_000 if value is not None else None for month, value in values.items()}
            if any(value is not None for value in values.values()):
                rows[cnpj] = (name, values)
        if not rows:
            continue
        if all(len({value for value in values.values() if value is not None}) <= 1 for _, values in rows.values()):
            for name, values in rows.values():
                value = next(v for v in values.values() if v is not None)
                constant.append(f"{name} · {title} · {_br(value, 3)} em todas as observações disponíveis.")
            continue
        months = tuple(sorted({month for _, values in rows.values() for month in values}, key=_month_key))
        pooled = [value for _, values in rows.values() for value in values.values() if value is not None]
        axis = (min(pooled), max(pooled)) if shared else ()
        charts = []
        for cnpj, (name, values) in rows.items():
            notes = (f"{name} · {title}: escala {'comum a todos os fundos' if shared else 'própria do fundo'}.",)
            series = ChartSeries(f"{cnpj}:{column}", name, tuple(values.get(month) for month in months), unit, 1)
            charts.append(ChartBlock(name, months, (series,), unit, notes, axis_range=axis))
        pages.append((title + (" · escala comum" if shared else " · escala própria"), tuple(charts)))
    return pages, constant


def _metric_table(charts: tuple[ChartBlock, ...], fund_scopes=(), *, alongside_pl=False) -> TableBlock | None:
    """Comparable values stay legible even when one fund dominates a shared axis."""
    if not charts or any(len(b.series) != 1 or b.categories != charts[0].categories or b.unit != charts[0].unit for b in charts):
        return None
    short = len(charts) <= 3 and len(charts[0].categories) <= 3
    balance = charts[0].unit == "R$ mm"
    if charts[0].unit != "%" and not (balance and short):
        return None
    series = [b.series[0] for b in charts]
    amounts = [[v for v in line.values if v is not None] for line in series]
    peaks = [max(map(abs, values), default=0) for values in amounts]
    metric = series[0].key.rsplit(":", 1)[-1]
    peak = max(peaks, default=0)
    small = sum(v < peak / 8 for v in peaks)
    flat = sum(len({round(v, 1) for v in values}) < 2 for values in amounts)
    if not (short or alongside_pl or flat * 2 >= len(series) or charts[0].axis_range and small * 2 >= len(series)
            or metric in COVERAGES and peak > COVERAGE_LIMIT
            or metric in _ROLL_COLUMNS and peak < ROLL_FLOOR_PCT):
        return None
    months = charts[0].categories
    frame = pd.DataFrame([{"Fundo": b.title, **dict(zip(months, b.series[0].values, strict=True))} for b in charts])
    decimals = 3 if any(0 < abs(v) < .05 for values in amounts for v in values) else 2
    notes = tuple(note for b in charts for note in b.notes if "escala" not in note)
    if balance:
        # The graph already uses millions. The table formatter expects BRL.
        frame.loc[:, list(months)] = frame.loc[:, list(months)] * 1_000_000
    elif fund_scopes:
        # A chart can leave a gap. A table can also tell the reader why.
        positions = {cnpj: monitor if metric in monitor else monthly
                     for cnpj, _, monthly, monitor, _ in fund_scopes}
        frame = frame.astype(object)
        for i, line in enumerate(series):
            source = positions.get(line.key.rsplit(":", 1)[0])
            if source is None:
                continue
            for row in source.to_dict("records"):
                month = _month(row.get("competencia"))
                if month not in months or not _is_missing(frame.at[i, month]):
                    continue
                if metric in COVERAGES:
                    frame.at[i, month] = coverage_status(row) or "N/D"
                elif metric.startswith("npl_") and _empty_book(row):
                    frame.at[i, month] = "N/A"
                elif metric in _ROLL_COLUMNS and metric in residual_rolls(row):
                    frame.at[i, month] = "N/R"
                elif metric == "subordinacao_total_ex360_pct" and single_class(row) and not class_gap(row):
                    frame.at[i, month] = "N/A"
    unit, token = ("R$ MM", "money_value") if balance else ("%", "percent")
    return TableBlock(f"Histórico mensal por fundo · {unit}", frame, {m: f"{token}:{decimals}" for m in months},
                      notes, months, compact=True)


def _market_summary(market, names):
    """Keep public registration and issuance cash flows in separate tables."""
    notes, valid, excluded = [], [], []
    cutoff = source = ""
    for key, item in market.items():
        name = names.get(key, key)
        if item.get("focus"):
            notes.append(f"{name} · CNPJ {key} · ANBIMA Data · Fundos 175 · {item['date']} · "
                         f"{item['code']} · {item['focus']}.")
        if not item.get("checked"):
            continue
        cutoff = _month(item["through"] + "-01")
        source = f"CVM · RCVM 160 · consulta em {_reading_date(item['checked'])}"
        notes.append(f"{source} · {item['url']} · SHA-256 {item['sha256']}")
        for group, target in (("offers", valid), ("conflicts", excluded)):
            for row in item[group]:
                target.append(row)
                status = " Excluída por datas incompatíveis." if group == "conflicts" else ""
                notes.append(f"{name} · CNPJ {key} · requerimento {row['request']} · "
                             f"registro {_reading_date(row['registered'])} · encerramento {_reading_date(row['closed'])} · "
                             f"valor registrado R$ {_br(row['amount'], 2)}.{status}")
    parts = []
    if valid:
        value = sum(Decimal(r["amount"]) for r in valid)
        parts.append(f"{len(valid)} {'oferta primária encerrada' if len(valid) == 1 else 'ofertas primárias encerradas'} "
                     f"até {cutoff}. Valor registrado de {_format_brl_compact(value)}. "
                     "O registro não mede a captação efetiva.")
    if excluded:
        ids = ", ".join(r["request"] for r in excluded)
        parts.append(f"Encerramento anterior ao registro nos dados da CVM. Exclusões do cálculo por requerimento ({ids}).")
    return valid, " ".join(parts), tuple(dict.fromkeys(notes)), source


def build_portfolio_deck_spec(
    *, portfolio_name: str, funds: Iterable[Any], outputs: Any, monitor_outputs: Any,
    research_outputs: Any = None, dashboard: Any = None,
    dashboard_summary_competencia: str | None = None,
    documentary_pages: Iterable[Any] = (), documentary_manifest: Any = None,
    analytical_data: Iterable[Any] = (), requested_period_label: str | None = None,
    monthly_cdi_rates_by_fund: Mapping[str, Iterable[Any]] | None = None,
    benchmark_spreads_by_fund: Mapping[str, Mapping[str, float]] | None = None,
    include_conclusions: bool = False, generated_at: datetime | None = None,
    table_placement: str = "appendix", reference_lines: Iterable[str] = (),
    export_warnings: Iterable[str] = (), fund_annex: str = "auto",
    data_issues: Iterable[DataIssue] = (), subordination_minimums: Mapping[str, str] | None = None,
    regulation_status: Iterable[Any] = (), registration_notice: str = "",
    supplementary: Iterable[SlideSpec] = (), market: Mapping[str, dict] | None = None,
) -> DeckSpec:
    """Return one ordered content plan, preserving all selected source values.

    Order: Snapshot (beside the fund sheet for one fund) → themes (charts
    and one reading table) → fund by fund (small multiples per metric) →
    series appendix → documents → references and coverage. With
    ``table_placement="inline"`` each theme keeps its series tables instead.
    """
    if table_placement not in TABLE_PLACEMENTS:
        raise ValueError(f"table_placement deve ser um de {TABLE_PLACEMENTS}.")
    if fund_annex not in FUND_ANNEX_MODES:
        raise ValueError(f"fund_annex deve ser um de {FUND_ANNEX_MODES}.")
    funds = tuple(funds)
    documentary_pages = tuple(documentary_pages)
    analytical_data = tuple(analytical_data)
    data_issues = tuple(data_issues)
    subordination_minimums = {_digits(cnpj): text for cnpj, text in (subordination_minimums or {}).items()}
    regulation_status = tuple(regulation_status)
    status_by_fund = {status.cnpj: status for status in regulation_status}
    single_fund = len(funds) <= 1
    scopes = _scope_frames(funds, outputs, monitor_outputs)
    # Funds without any monthly record (failed load, no informe) leave the
    # quantitative sections and are named once in the coverage slide.
    without_data: list[str] = []
    empty_funds = [index for index, scope in enumerate(scopes) if scope[0] != "consolidado" and scope[2].empty and scope[3].empty]
    if not single_fund and len(empty_funds) < sum(scope[0] != "consolidado" for scope in scopes):
        without_data = [f"{scopes[index][1]} · CNPJ {scopes[index][0]}" for index in empty_funds]
        scopes = [scope for index, scope in enumerate(scopes) if index not in empty_funds]
    # One canonical name per fund. A single-fund deck uses the name chosen
    # for the portfolio; legal CVM names stay in the notes.
    canonical = {_digits(cnpj): name for cnpj, name, *_ in scopes if cnpj != "consolidado"}
    if single_fund and scopes:
        scopes[0] = (scopes[0][0], portfolio_name, *scopes[0][2:])
        canonical = {key: portfolio_name for key in canonical} or canonical
    main_cnpj, main_name, main_monthly, main_monitor, main_cohorts = scopes[0]
    deck_entity = main_name if single_fund else portfolio_name
    legal_names = {_digits(cnpj): name for cnpj, name in map(_fund_identity, funds)}

    def name_for(cnpj: Any, fallback: str) -> str:
        return canonical.get(_digits(cnpj), fallback)

    fund_scopes = [scope for scope in scopes if scope[0] != "consolidado"]
    fund_names = {cnpj: name for cnpj, name, *_ in fund_scopes}
    issues = tuple(replace(issue, cnpj=next((key for key in fund_names if _digits(key) == _digits(issue.cnpj)), issue.cnpj)) for issue in data_issues)
    # Accumulated returns reach 12 months back even when fewer are shown.
    shown_months = {month for _, _, monthly, *_ in fund_scopes for month in (_time_labels(_ordered(monthly)) or ()) if not monthly.empty}
    if shown_months:
        last_month = max(_month_key(month) for month in shown_months)
        recent = [issue for issue in issues if issue.month in shown_months or last_month[0] * 12 + last_month[1] - 12 < _month_key(issue.month)[0] * 12 + _month_key(issue.month)[1]]
    else:
        recent = list(issues)

    now = generated_at or datetime.now(ZoneInfo("America/Sao_Paulo"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=ZoneInfo("America/Sao_Paulo"))
    period = _period(_frame(getattr(outputs, "consolidated_monthly", None)))
    if period == "período N/D":
        period = _period(main_monthly)
    identity_notes = tuple(f"{name} · CNPJ {cnpj}" for cnpj, name in map(_fund_identity, funds))
    references: list[dict[str, str]] = []
    coverage_notes: list[str] = []
    missing_fields: dict[str, list[str]] = {}
    all_document_sources: list[str] = []
    documentary_references: dict[str, list[str]] = {}
    clauses: list[dict[str, str]] = []
    documentary_themes_without_id: list[str] = []

    def slide(title: str, entity: str, blocks: Iterable[Any], *, source: str = _SOURCE, notes: Iterable[str] = (),
              appendix: bool = False, unit: str = "", layout: str = "flow", section: str = "",
              caveat: Iterable[str] = (), reading: Iterable[str] = (), inline_tables: bool = False) -> SlideSpec | None:
        blocks = tuple(block for block in blocks if block is not None)
        if section != SECTION_COVERAGE:
            pruned = []
            for block in blocks:
                block, said = _prune_empty(block)
                coverage_notes.extend(f"{entity}: {sentence}" for sentence in said)
                if block is not None:
                    pruned.append(block)
            blocks = tuple(pruned)
        if not blocks:
            return None
        context = " · ".join(part for part in (entity, unit, period) if part)
        return SlideSpec(title, context, blocks, source, (*tuple(notes), *identity_notes),
                         "appendix" if appendix else "content", layout, section,
                         tuple(text for text in caveat if text), tuple(text for text in reading if text), inline_tables=inline_tables)

    # Views used by charts and comparisons leave unreconciled months blank.
    # Keep the original frames for the appendix, including the two NPL bases.
    visual_scopes = [(cnpj, name, presentation_frame(monthly), presentation_frame(monitor), cohorts)
                     for cnpj, name, monthly, monitor, cohorts in scopes]
    snapshot = _snapshot(visual_scopes, dashboard, dashboard_summary_competencia)
    securities = _securities_instead(main_monthly, dashboard) if single_fund else {}
    snapshot = _with_securities(snapshot, securities)
    empty_months = sum(not _number(v) for v in _ordered(main_monthly)["carteira_bruta"]) if securities else 0
    securities_note = (f"O informe não traz direitos creditórios em {empty_months} de {len(securities)} meses. "
                       "O ativo está em valores mobiliários.") if securities else ""
    comparison = _fund_comparison(visual_scopes)
    if comparison is not None and not comparison.numeric_columns:
        comparison = None  # no fund has any value: the coverage slide says why
    annex_mode = fund_annex if fund_annex != "auto" else ("metrics" if len(funds) <= FUND_ANNEX_MAX_FUNDS else "summary")
    annex_comparison = None
    comparison_shown = comparison is not None
    if comparison is not None and annex_mode == "summary":
        # A long fund list is the annex itself, not part of the snapshot.
        annex_comparison, comparison = comparison, None
        minimums = {name: _minimum_share(subordination_minimums.get(_digits(cnpj))) for cnpj, name, *_ in visual_scopes if cnpj != "consolidado"}
        if any(value != "N/D" for value in minimums.values()):
            frame = annex_comparison.frame.copy()
            place = next((i + 1 for i, c in enumerate(frame.columns) if str(c).startswith("Subordinação")), len(frame.columns))
            frame.insert(place, "Mínimo da sênior", [minimums.get(name, "N/D") for name in frame["Fundo"]])
            annex_comparison = replace(annex_comparison, frame=frame, numeric_columns=(*annex_comparison.numeric_columns, "Mínimo da sênior"))
        annex_comparison = _position_in_name(replace(annex_comparison, compact=True))
    if comparison is not None:
        # Consolidated position and one row per fund read together: the small
        # type lets both share the first slide.
        snapshot, comparison = replace(snapshot, compact=True), replace(comparison, compact=True)
    floored = any(block is not None and block.frame.isin(["N/D*"]).any().any() for block in (snapshot, comparison))
    older = (ageing_sentence(recent) if single_fund else funds_ageing_sentence(recent, fund_names)) if _has_older_position(snapshot, comparison) else ""
    perimeter, perimeter_counts = _perimeter(main_monthly, len(funds))
    supplementary = tuple(supplementary)
    if supplementary and any("FIAGRO" in page.title for page in supplementary):
        registration_notice = " ".join(filter(None, (registration_notice,
            "As posições de FIAGRO aparecem separadamente no apêndice e ficam fora dos totais de FIDC.")))
    if registration_notice and not registration_notice.rstrip().endswith((".", "!", "?")):
        registration_notice = registration_notice.rstrip() + "."
    leverage = _assets_over_worth(main_monthly, dashboard) if single_fund else ""
    book = _ordered(main_monitor if "carteira_ex360" in main_monitor else main_monthly)
    no_book = (f"Em {_row_month(book.iloc[-1])}, o saldo da carteira ex-360 é zero. "
               "Não há base para calcular a taxa de atraso." if not book.empty and _empty_book(book.iloc[-1]) else "")
    newer_terms = ""
    if single_fund and regulation_status and not book.empty:
        status = regulation_status[0]
        position = _date(book.iloc[-1].get("competencia"))
        latest = _date(status.latest) if status.matched else None
        if position is not None and latest is not None and latest.to_period("M") > position.to_period("M"):
            newer_terms = f"O regulamento de {_reading_date(status.latest)} é posterior à posição de {_month(position)}."
    head: list[SlideSpec | None] = [slide(
        "Snapshot", deck_entity, tuple(b for b in (snapshot, comparison) if b is not None and not b.frame.empty),
        caveat=(perimeter, registration_notice, older, leverage, securities_note or no_book, newer_terms),
        reading=(EX360_READING, PROVISION_READING if floored else ""), notes=perimeter_counts)]

    if (head[0] is not None and snapshot is not None
            and (annex_comparison is not None or (comparison is not None and len(comparison.frame) >= 10))):
        contribution = _largest_balances(visual_scopes)
        if contribution is not None:
            if comparison is not None:
                head.append(replace(head[0], blocks=(comparison,), reading=()))
            head[0] = replace(head[0], blocks=(snapshot, contribution), layout="panels")

    # ---- Main scope (single fund or consolidated): charts and series by theme.
    main_dashboard = dashboard
    theme_tables, omitted, zero_rows = _theme_tables(main_monthly, main_monitor, main_dashboard)
    coverage_notes.extend(omitted)
    original_monthly = main_monthly
    main_monthly, main_monitor = visual_scopes[0][2:4]
    credit = main_monitor if not main_monitor.empty else main_monthly
    rows_main = {**_frame_rows(main_monthly, _ROW_COLUMNS, "Base mensal"),
                 **{k: v for k, v in _frame_rows(main_monitor, _ROW_COLUMNS, "Monitoramento").items()
                    if k not in main_monthly}}
    ime_rows: dict[str, _Row] = {}
    if main_dashboard is not None:
        ime_rows.update(_frame_rows(presentation_frame(_frame(getattr(main_dashboard, "subordination_history_df", None)), ime=True), ("subordinacao_pct",), "informe mensal"))
    key = main_cnpj

    def series(column: str, label: str | None = None, source: dict[str, _Row] = rows_main):
        row = source.get(column)
        return (f"{key}:{column}", label or _ALIASES.get(column, column), row) if row is not None else None

    subordination_series = [series("subordinacao_total_ex360_pct")]
    reported = ime_rows.get("subordinacao_pct")
    derived_sub = rows_main.get("subordinacao_total_ex360_pct")
    if reported is not None and derived_sub is not None and not _same_values(derived_sub, reported, "%") and _same_where_both(derived_sub, reported, "%"):
        # Two lines on top of each other, each with its own gaps: one is
        # enough, the one with more months.
        if sum(_number(value) is not None for value in reported.values.values()) > sum(_number(value) is not None for value in derived_sub.values.values()):
            subordination_series = [("ime:subordinacao_pct", "Subordinação reportada", reported)]
        coverage_notes.append("Subordinação reportada e ex-360 coincidem nos meses em que as duas existem; o gráfico mostra a que tem mais meses.")
    elif reported is not None and not (derived_sub is not None and _same_values(derived_sub, reported, "%")):
        subordination_series.append(("ime:subordinacao_pct", "Subordinação reportada", reported))
    elif reported is not None:
        coverage_notes.append("Subordinação reportada coincide com a subordinação ex-360 em todas as competências; exibida uma vez.")
    theme_pairs: dict[str, list[tuple[Any, Any]]] = {theme: [] for theme, _ in THEMES}
    # Parts of the PL by class: the junior classes collapse into one when the
    # base does not tell mezzanine from subordinated.
    classes = [s for s in (series("pl_senior", "Sênior"), series("pl_mezzanino", "Mezanino"), series("pl_subordinada_strict", "Subordinada")) if s]
    if len(classes) < 2:
        classes = [s for s in (series("pl_senior", "Sênior"), series("pl_subordinada_mezz_ex360", "Subordinada + mezanino")) if s]
    pl_by_class = _chart_from_rows("PL por classe · R$ milhões", classes, "R$ mm", kind="stacked",
                                   notes=("Classes de cota da base mensal; total no topo da coluna.",)) if len(classes) >= 2 else None
    pl_share = _share_chart("Participação na soma das classes · %", pl_by_class)
    single = {_row_month(row) for _, row in main_monthly.iterrows() if row.get("_single_class", False)}
    if single and len(single) == len(main_monthly):
        # One type of quota: shares and subordination say nothing.
        pl_by_class, pl_share = _chart_from_rows("PL · R$ milhões", [s for s in (series("pl_total"),) if s], "R$ mm", kind="column"), None
    gaps = [_row_month(row) for _, row in main_monthly.iterrows() if row.get("_class_gap", False)]
    apart, apart_note = "", ""
    if single:
        # The second source must not draw the 0% or 100% left out of the first.
        subordination_series = [(code, label, replace(row, values={m: v for m, v in row.values.items() if m not in single}))
                                for code, label, row in filter(None, subordination_series)]
        subordination_series = [item for item in subordination_series if any(_number(v) is not None for v in item[2].values.values())]
    if gaps:
        raw = _frame_rows(original_monthly, ("pl_senior", "pl_mezzanino", "pl_subordinada_strict"), "Base mensal")
        original = _chart_from_rows("", [(k, k, v) for k, v in raw.items()], "R$ mm", kind="stacked")
        apart, apart_note = _classes_against_total(original, rows_main.get("pl_total"))
        if apart_note:
            all_document_sources.append(apart_note)
        if pl_by_class is not None:
            pl_by_class = replace(pl_by_class, caption=(apart or "Classes sem conciliação com o PL. Ver apêndice.",),
                                  notes=(*pl_by_class.notes, apart_note))
        # A second source cannot silently bridge the gap left in the first.
        subordination_series = [(code, label, replace(row, values={m: None if m in gaps else v for m, v in row.values.items()}))
                                for code, label, row in filter(None, subordination_series)]
    sub_chart = _chart_from_rows("Subordinação · %", [s for s in subordination_series if s], "%",
                                 notes=("Ex-360: derivada da base mensal. Reportada: informe mensal.",))
    book_chart = _chart_from_rows("Carteira bruta ex-360 · R$ milhões",
                                  [s for s in (series("carteira_ex360", "Carteira ex-360"),) if s],
                                  "R$ mm", kind="column", notes=("Último mês em laranja.",))
    if securities:
        book_chart = ChartBlock("Valores mobiliários · R$ milhões", tuple(securities), (ChartSeries(
            f"{key}:valores_mobiliarios", "Valores mobiliários", tuple(v / 1_000_000 if v is not None else None for v in securities.values()), "R$ mm", 1),),
            "R$ mm", ("Saldo informado à CVM.",), kind="column")
    reconciled = _sparse_capital(pl_by_class, pl_share, sub_chart, rows_main.get("pl_total")) if gaps else None
    if reconciled is not None:
        theme_pairs["estrutura"].append((reconciled, book_chart))
    else:
        theme_pairs["estrutura"].extend(((pl_by_class, pl_share), (sub_chart, book_chart)))
    # Distinct bases, even when two measures happen to have the same value.
    theme_pairs["atraso"] = _credit_panels(rows_main, credit, main_dashboard, key)
    if single_fund and (totals := _total_arrears(main_monthly, recent)):
        theme_pairs["atraso"] = _pairs(totals)
    roll_chart = _roll_panel(rows_main, key)
    complete_cohorts = _cohort_matrix(main_cohorts, recent=False, monitor=main_monitor) if not main_cohorts.empty else pd.DataFrame()
    cohort_panel = None
    cohorts_in_panel = False
    if not complete_cohorts.empty and "Safra" in complete_cohorts:
        # Every vintage fits beside the roll rates; a longer history keeps
        # the recent ones in the body and the full matrix in the appendix.
        cohorts_in_panel = len(complete_cohorts) <= 13 and len(complete_cohorts.columns) <= 8
        view = complete_cohorts if cohorts_in_panel else complete_cohorts.tail(6)
        cycles = [c for c in view.columns if re.fullmatch(r"M\d+", str(c))]
        span = (f"{cycles[0]}–{cycles[-1]}" if len(cycles) > 1 else cycles[0]) if cycles else "M1–M6"
        cohort_panel = TableBlock(COHORT_TITLE.replace("M1–M6", span), view,
                                  {str(c): "percent:1" for c in view.columns[1:]}, (_raw_note(main_cohorts), COHORT_NOTE),
                                  tuple(map(str, view.columns[1:])), cell_fills=_heat(view), compact=True)
        observed = [_number(v) for v in complete_cohorts.iloc[:, 1:].to_numpy().flat]
        if complete_cohorts.isin(["N/R"]).any().any():
            # A text-only zero summary would conflate residual and zero cells.
            cohort_panel = replace(cohort_panel, notes=(*cohort_panel.notes, MIGRATION_NOTE))
        elif any(v is not None for v in observed) and not any(observed):
            cohorts_in_panel = True  # one sentence says it: no matrix of zeros
            count = len(complete_cohorts)
            count_text = f"{count} {'safra' if count == 1 else 'safras'}"
            cohort_panel = TextBlock("Safras", f"Taxa zero nas observações disponíveis de {count_text}.",
                                     zero_indicator=f"o atraso em {count_text}")
        elif len(view) < 2:
            # One cohort is a sentence, not a matrix.
            cells = [f"{column} {_shown_pct(value)}" for column, value in zip(view.columns[1:], view.iloc[0, 1:]) if _number(value) is not None]
            cohort_panel = TextBlock("Safras · %", f"Safra {view.iloc[0, 0]}: " + ("; ".join(cells) or "sem valores") + ".") if len(view) else None
        elif cohorts_in_panel:
            cohort_panel = _short_cohorts(cohort_panel)
    theme_pairs["migracao"] = _pairs(_short_migration(rows_main, cohort_panel, roll_chart))
    high_cohorts = _high_cohorts(_migration_cells(main_cohorts, main_monitor, cohort=True)) if not complete_cohorts.empty else ""
    if not complete_cohorts.empty and not cohorts_in_panel:
        theme_tables["migracao"].append(TableBlock("Safras · %", complete_cohorts, {str(c): "percent:1" for c in complete_cohorts.columns[1:]},
                                                   (_raw_note(main_cohorts), "Safra proxy, numerador, denominador e estados originais preservados."),
                                                   tuple(map(str, complete_cohorts.columns[1:]))))
    if research_outputs is not None:
        methodology = _frame(getattr(research_outputs, "methodology", None))
        if not methodology.empty:
            references.append({"Referência": "Migração e safras", "Conteúdo": "Fórmulas de migração e safras nas notas deste slide."})
            all_document_sources.append("Metodologia: " + _raw_note(methodology))

    # Rentabilidade: per fund, since returns belong to share classes.
    returns_by_fund: dict[str, dict[str, Any]] = {}
    for cnpj, name, monthly, *_ in fund_scopes:
        result = _return_blocks(outputs, cnpj, monthly, monthly_cdi_rates_by_fund, benchmark_spreads_by_fund,
                                lost={issue.subject for issue in recent if issue.cnpj == cnpj and issue.kind in LOST_RETURNS})
        if single_fund and "summary_block" in result:
            result["summary_block"] = _with_partial_windows(result["summary_block"])
        returns_by_fund[cnpj] = result
        for field, period_name in (("retorno_12m_sem_conciliacao_pct", "até 12 meses"),
                                   ("retorno_ano_sem_conciliacao_pct", "ano")):
            if field in result["summary"]:
                for record in result["summary"].dropna(subset=[field]).to_dict("records"):
                    all_document_sources.append(
                        f"{name} · {record['class_label']} · {period_name}. Composição aritmética dos retornos "
                        f"informados de {_br(record[field], 2)}%, sem conciliação com a cota. Excluída da comparação.")
        for label, frame in (("Retorno mensal", result["history"]), ("Retorno acumulado", result["summary"])):
            if not frame.empty:
                references.append({"Referência": f"{name} · {label}", "Conteúdo": "Identidades de cota, competências e estados completos nas notas da rentabilidade."})
                all_document_sources.append(f"{name} · {label}: Base de cálculo após conciliações. " + _raw_note(frame))
    return_texts: list[TextBlock | TableBlock] = []
    distribution = False
    if single_fund and fund_scopes:
        result = returns_by_fund[fund_scopes[0][0]]
        if "chart" in result:
            theme_pairs["rentabilidade"].append((result["chart"], replace(result["summary_block"], compact=True)))
            if len(result["summary_block"].frame) <= 6:
                theme_pairs["rentabilidade"].extend(_pairs(result.get("history_charts", [])))
        elif "summary_block" in result:
            block = result["summary_block"]
            if isinstance(block, TextBlock):
                # Missing 12m or YTD does not invalidate the valid monthly cells.
                history = result.get("history_charts", [])
                if history:
                    # A missing total is a qualification of the monthly
                    # charts. It does not need a separate chart quadrant.
                    history = list(history)
                    i = min(range(len(history)), key=lambda i: len(history[i].caption))
                    history[i] = replace(history[i], caption=(*history[i].caption, block.text))
                    theme_pairs["rentabilidade"].extend(_pairs(history))
                elif result.get("monthly_block") is not None:
                    distribution = True
                    return_texts.append(block)
                else:
                    coverage_notes.append(block.text)
            elif table_placement == "appendix" and _visible_return_rows(block) <= 8:
                return_texts.append(block)
                history = result.get("history_charts", [])
                if history:
                    theme_pairs["rentabilidade"].extend(_pairs(history))
                # Short, incomplete return windows often leave one or two
                # usable rows. Present them with the comparison base and
                # list the exclusions, without manufacturing a time series.
                elif (result.get("monthly_block") is not None and len(result["monthly_block"].numeric_columns) <= 6
                      and _visible_return_rows(block) <= 6 and sum(
                          _visible_return_rows(result.get(k)) for k in ("summary_block", "monthly_block", "rest_block")) <= 16):
                    for slot in ("monthly_block", "rest_block"):
                        if slot in result:
                            return_texts.append(result.pop(slot))
            else:
                rest = result.get("rest_block")
                if rest is not None and list(rest.frame.index) == list(block.frame.index):
                    # One row per series: the 12-month and the YTD, CDI and
                    # issuance accumulations side by side, not two tables
                    # repeating every series name.
                    frame = pd.concat([block.frame, rest.frame.drop(columns=[RETURN_SERIES_COLUMN])], axis=1)
                    block = TableBlock("Acumulados por série · %", frame, {**block.formats, **rest.formats},
                                       tuple(dict.fromkeys((*block.notes, *rest.notes))),
                                       tuple(dict.fromkeys((*block.numeric_columns, *rest.numeric_columns))), keep_rows=block.keep_rows)
                    result = {key: value for key, value in result.items() if key != "rest_block"}
                theme_tables["rentabilidade"].append(block)
                if table_placement == "appendix":
                    distribution = True
        theme_tables["rentabilidade"].extend(_monthly_with_year(result))
    else:
        # One table across funds (a "Fundo" column) instead of one header
        # per fund; funds without accumulated returns share one sentence.
        frames, notes, sentences, kept, missing_totals = [], [], [], [], []
        for cnpj, name, *_ in fund_scopes:
            block = returns_by_fund[cnpj].get("summary_block")
            if isinstance(block, TableBlock):
                kept.extend(sum(map(len, frames)) + position for position, label in enumerate(block.frame.index) if label in block.keep_rows)
                frame = block.frame.copy()
                frame.insert(0, "Fundo", name)
                frames.append(frame)
                notes.extend(block.notes)
                template = block
            elif isinstance(block, TextBlock):
                if block.title == "Acumulados":
                    missing_totals.append(name)
                sentences.append(f"{name} · {block.text[:1].lower()}{block.text[1:]}")
        if frames:
            combined = pd.concat(frames, ignore_index=True, sort=False).astype(object)
            combined_block = replace(template, frame=combined, notes=tuple(dict.fromkeys(notes)),
                numeric_columns=tuple(c for c in combined.columns[2:]), formats={str(c): template.formats.get(str(c), "percent:2") for c in combined.columns[2:]},
                key_columns=2, keep_rows=tuple(kept))
            combined_block = _with_partial_windows(combined_block)
            if len(funds) <= FUND_ANNEX_MAX_FUNDS or fund_annex == "full":
                theme_tables["rentabilidade"].append(combined_block)
                if table_placement == "appendix" and fund_annex != "full" and len(combined) <= BODY_TABLE_ROWS:
                    size = _visible_return_rows(combined_block)
                    short = _short_returns(returns_by_fund, fund_names)
                    if short is not None and len(short.frame) + size <= 15:
                        theme_tables["rentabilidade"].append(short)
                    elif size <= 5 and (medians := _recent_return_medians(returns_by_fund)) is not None:
                        theme_tables["rentabilidade"].append(medians)
            else:
                # Hundreds of share classes are not read on slides: the
                # values stay in the notes and the page keeps the detail.
                distribution = True
                all_document_sources.append("Retorno acumulado por série: " + _raw_note(combined))
        if sentences:
            if not frames and not distribution:
                distribution = True
            if distribution or len(sentences) > 4:
                coverage_notes.extend(sentences)
            else:
                if len(missing_totals) == len(sentences):
                    return_texts.append(TextBlock("Sem acumulado no ano e em 12 meses", ", ".join(missing_totals)))
                else:
                    return_texts.append(TextBlock("Retorno por fundo", "\n".join(sentences)))
    if main_dashboard is not None and hasattr(main_dashboard, "return_history_df") and hasattr(main_dashboard, "return_summary_df") \
            and not any("summary_block" in result for result in returns_by_fund.values()):
        from services.fundonet_ppt_export import _build_return_inline_table_for_ppt
        return_table = _build_return_inline_table_for_ppt(main_dashboard, selected_labels=None, months=max(1, len(getattr(main_dashboard, "competencias", ())) or 12))
        if not return_table.empty:
            theme_tables["rentabilidade"].append(TableBlock("Retornos por cota · %", return_table,
                notes=(_raw_note(_frame(getattr(main_dashboard, "return_history_df", None))), CVM_RETURN_REINVESTMENT_NOTE),
                numeric_columns=tuple(map(str, return_table.columns[1:]))))

    # IME position: only what no series already shows (assets, receivables).
    summary = getattr(main_dashboard, "summary", {}) or {} if main_dashboard is not None else {}
    ime_position_text = ""
    if summary:
        summary_cut = _month(dashboard_summary_competencia or getattr(main_dashboard, "latest_competencia", None))
        position_rows = []
        for item in ("ativos_totais", "direitos_creditorios"):
            if item in summary:
                number = _number(summary[item])
                position_rows.append({"Indicador": _ALIASES.get(item, item), f"Posição {summary_cut}": _br(number / 1_000_000, 1) if number is not None else "N/D"})
        all_document_sources.append(f"Posição original do informe mensal ({summary_cut}): " + _raw_note(pd.DataFrame([summary])))
        if position_rows:
            ime_position_text = f"{summary_cut}: " + "; ".join(f"{row['Indicador']} R$ {row[f'Posição {summary_cut}']} mm" for row in position_rows) + "."
    if main_dashboard is not None:
        for note in getattr(main_dashboard, "methodology_notes", ()) or ():
            all_document_sources.append(f"Metodologia do informe mensal: {note}")
        if getattr(main_dashboard, "methodology_notes", None):
            references.append({"Referência": "Metodologia do informe mensal", "Conteúdo": "Fórmulas e denominadores do informe mensal nas notas deste slide."})

    analysis: list[SlideSpec | None] = []
    appendix_tables: list[SlideSpec | None] = []
    ageing_note = (ageing_sentence(recent) if single_fund else
                   _consolidated_ageing_sentence(recent))
    portfolio_note = portfolio_gap_sentence(recent, None if single_fund else fund_names)
    readings: dict[str, tuple[str, ...]] = {theme: () for theme, _ in THEMES}
    if perimeter:
        # Do not compare the end points as if they described the same funds.
        # Balances carry the warning; the ratios point to the monthly count.
        readings["estrutura"] = (perimeter,)
    if high_cohorts:
        readings["migracao"] = (high_cohorts,)
    shifts = [i for i in recent if i.kind == SERIES_BREAK]
    break_note = ""
    if shifts:
        dates = month_ranges(i.month for i in shifts)
        when = " em " + dates if len(dates) <= 40 else ""
        break_note = (f"Possível mudança na identificação das séries{when}. "
                      "Acumulados que atravessam a mudança ficam N/D. Detalhes nas notas.")
    mismatches = [i for i in recent if i.kind == UNRECONCILED]
    mismatch = ""
    if mismatches:
        if single_fund and len(mismatches) == 1:
            item = mismatches[0]
            payment = "Detalhe da amortização nas notas." if item.payment_pct else "Sem amortização identificada para a série."
            mismatch = (f"Em {item.month}, a série {item.subject} teve retorno informado de {item.original} "
                        f"e variação da cota de {_br(item.amount, 2)}%. {payment}")
        elif single_fund and len({i.subject for i in mismatches}) == 1 and len(month_ranges(i.month for i in mismatches)) <= 40:
            dates = month_ranges(i.month for i in mismatches)
            mismatch = (f"A cota e os pagamentos identificados não explicam os retornos de {mismatches[0].subject} "
                        f"({dates}). Detalhes nas notas.")
        else:
            mismatch = (f"Em {len(mismatches)} observações, a cota e os pagamentos identificados "
                        "não explicam o retorno informado. Detalhes nas notas.")
    if any(field in r["summary"] for r in returns_by_fund.values()
           for field in ("retorno_12m_sem_conciliacao_pct", "retorno_ano_sem_conciliacao_pct")):
        mismatch = (mismatch + " Os acumulados e spreads sem conciliação ficam N/D.").strip()
    detail = "Ver tabelas do tema." if table_placement == "inline" else "Ver apêndice."
    gap_note = (f"Composição do PL e subordinação sem conciliação em {month_ranges(gaps)}. {detail}"
                if gaps else "")
    credit_gap = _ex360_gap_note(main_monthly, recent) if any(theme_pairs["atraso"]) else ""
    class_difference = "" if reconciled is not None else _class_difference(pl_by_class, rows_main.get("pl_total"))
    caveats = {"estrutura": (class_difference, gap_note, credit_gap), "atraso": (portfolio_note, ageing_note),
               "migracao": (portfolio_note, ageing_note), "rentabilidade": ()}
    return_issues = [i for i in recent if i.kind in {UNRECONCILED, SERIES_BREAK, FALL, *LOST_RETURNS}]
    return_details = tuple(text for text in (break_note, return_sentence(recent, funds=not single_fund),
                                             fall_sentence(recent, funds=not single_fund), mismatch) if text)
    flagged: dict[tuple[str, ...], set[str]] = {}
    observations = {}
    for cnpj, result in returns_by_fund.items():
        prefix = () if single_fund else (fund_names[cnpj],)
        observations.update({(*prefix, *key): months for key, months in result.get("observations", {}).items()})
    for issue in return_issues:
        label = returns_by_fund.get(issue.cnpj, {}).get("labels", {}).get(issue.subject)
        if label is not None:
            flagged.setdefault((label,) if single_fund else (fund_names[issue.cnpj], label), set()).add(issue.month)
    if not single_fund and table_placement == "appendix" and any(
        isinstance(t, TableBlock) and len(t.frame) > BODY_TABLE_ROWS for t in theme_tables["rentabilidade"]
    ):
        distribution = True
    if distribution:
        pool = _return_distribution(returns_by_fund)
        if (single_fund and not any(isinstance(block, ChartBlock) for block in pool)
                and (short := _short_returns(returns_by_fund, fund_names)) is not None):
            # The individual observations are more informative than the
            # median of a single series. Move the table, do not duplicate it.
            theme_tables["rentabilidade"] = [b for b in theme_tables["rentabilidade"] if b.title != short.title]
            return_texts.append(short)
        elif pool:
            counts = sum(len(r["summary_block"].frame) for r in returns_by_fund.values()
                         if isinstance(r.get("summary_block"), TableBlock))
            location = "nas notas de cobertura" if not single_fund and not theme_tables["rentabilidade"] else "no apêndice"
            annual = any(isinstance(block, TableBlock) and "12m" in block.frame for block in pool)
            reading = ("A mediana de 12 meses considera apenas séries com a janela completa." if annual
                       else "A mediana mensal considera as séries com retorno disponível em cada mês.")
            if counts:
                coverage_notes.append(f"Detalhe das {counts} séries {location}." if counts > 1 else f"Detalhe da série {location}.")
            caveats["rentabilidade"] = (reading, *caveats["rentabilidade"])
            theme_pairs["rentabilidade"].extend(_pairs(pool))
            coverage_notes.extend(f"{block.title} · {block.text}" for block in return_texts if isinstance(block, TextBlock))
            return_texts = []
        elif not theme_tables["rentabilidade"]:
            coverage_notes.extend(f"{block.title} · {block.text}" for block in return_texts if isinstance(block, TextBlock))
            return_texts = []
    if single_fund and return_texts and not theme_pairs["rentabilidade"]:
        # Count the visible rows, including when a short table replaced
        # a distribution. The calculation can require earlier observations.
        causes = {}
        for issue in recent:
            if issue.kind in LOST_RETURNS:
                causes.setdefault((issue.subject, issue.kind), []).append(issue.month)
        if 0 < len(causes) <= 8 and (not distribution or sum(map(_visible_return_rows, return_texts)) + len(causes) <= 14):
            from services.portfolio_data_quality import RETURN_REASONS
            records = [{"Série": label, "Competências": month_ranges(dates),
                        "Motivo da exclusão": RETURN_REASONS[kind].capitalize()}
                       for (label, kind), dates in causes.items()]
            return_texts.append(TableBlock("Retornos excluídos da base de cálculo", pd.DataFrame(records), compact=True))
    # The qualification goes next to the number: an asterisk and one line.
    marked = False

    def flag(block):
        nonlocal marked
        block, found = _flag_returns(block, flagged, observations=observations,
                                     through=last_month if shown_months else None)
        marked = marked or found
        return block

    theme_pairs["rentabilidade"] = [tuple(flag(block) for block in pair) for pair in theme_pairs["rentabilidade"]]
    return_texts = [flag(block) for block in return_texts]
    if not single_fund:
        theme_tables["rentabilidade"] = [_group_unavailable_series(flag(block)) for block in theme_tables["rentabilidade"]]
    if single_fund:
        shorter = [tuple(_without_unavailable(block) for block in pair) for pair in theme_pairs["rentabilidade"]]
        theme_pairs["rentabilidade"] = [tuple(block for block, _ in pair) for pair in shorter]
        others = [_without_unavailable(block) for block in return_texts]
        return_texts = [block for block, _ in others]
        said = tuple(text for _, text in (*(item for pair in shorter for item in pair), *others) if text)
        caveats["rentabilidade"] = (*caveats["rentabilidade"], *said)
        marked = any(str(value).endswith("*") for block in (*(b for pair in theme_pairs["rentabilidade"] for b in pair), *return_texts)
                     if isinstance(block, TableBlock) for value in block.frame.to_numpy().flat)
    qualification = _return_line(return_issues, mark="* " if marked else "")
    if any("listadas nas notas" in text for text in caveats["rentabilidade"]):
        qualification = qualification.removesuffix(" Detalhes nas notas.")
    caveats["rentabilidade"] = (*caveats["rentabilidade"], qualification)
    if any(result.get("monthly_after_window") for result in returns_by_fund.values()):
        caveats["rentabilidade"] += ("O acumulado termina na data indicada na série. Retornos mensais posteriores ficam fora dessa janela.",)
    # Rows of zeros left out of the appendix are named once, on its first page.
    zero_reading = ""
    if zero_rows:
        listed = ", ".join(zero_rows)
        zero_reading = f"Zero nos meses informados: {listed}." if len(listed) <= 130 else \
            f"As notas listam {len(zero_rows)} indicadores com valor zero nos meses informados."
        coverage_notes.append(f"Zero nos meses informados: {listed}.")
    if single:
        zero_reading = " ".join(filter(None, ("A subordinação não se aplica nos meses com classe única.", zero_reading)))
    growth_note = ""
    if (not single_fund and "universe_complete" in main_monitor and main_monitor["universe_complete"].eq(False).any()
            and any("Indicador" in t.frame and t.frame["Indicador"].str.startswith("Carteira ex-360 · variação").any()
                    for t in theme_tables["estrutura"])):
        growth_note = "A variação da carteira exige dados de todos os fundos nos dois meses comparados."
    for theme, title in THEMES:
        pairs, kpis = _panel_pairs(theme_pairs[theme])
        for panels in pairs:
            if table_placement == "inline":
                panels = [replace(b, caption=tuple(s.replace("Ver apêndice.", detail) for s in b.caption))
                          if isinstance(b, ChartBlock) and b.caption else b for b in panels]
            analysis.append(slide(title, main_name, panels, layout="panels", section=title, caveat=caveats[theme], reading=readings[theme],
                                  source=_SOURCE if theme != "rentabilidade" else "CVM / Fundos.NET · rentabilidade por cota",
                                  notes=(*return_details, *issue_notes([*shifts, *mismatches], fund_names)) if theme == "rentabilidade" else ()))
        texts = [*kpis, *(return_texts if theme == "rentabilidade" else ())]
        tables = theme_tables[theme]
        if theme == "rentabilidade" and not single_fund:
            # Summaries across funds are the theme's body; a table longer than
            # a reading table goes to the appendix and the body says so.
            long = [table for table in tables if table_placement == "appendix" and isinstance(table, TableBlock) and len(table.frame) > BODY_TABLE_ROWS]
            if not pairs and long:
                # No monthly data for a distribution: keep actual accumulation rows.
                long = []
            if pairs and long:
                coverage_notes.extend(f"{t.title} · {t.text}" for t in texts if isinstance(t, TextBlock))
                texts = [t for t in texts if not isinstance(t, TextBlock)]
            body = [t for t in tables if all(t is not other for other in long)]
            side_by_side = (len(body) == 2 and body[-1].title == "Retorno mensal por série · %"
                            and len(body[-1].numeric_columns) <= 3 and len(body[-1].frame) >= 9)
            if side_by_side:
                body = [replace(t, compact=True) for t in reversed(body)]
            analysis.append(slide(title, deck_entity, (*body, *texts) if side_by_side else (*texts, *body), section=title,
                                  layout="panels" if side_by_side else "flow",
                                  source="CVM / Fundos.NET · rentabilidade por cota", notes=(CVM_RETURN_REINVESTMENT_NOTE, *return_details),
                                  caveat=caveats[theme], reading=readings[theme]))
            if long:
                absent = ""
                if missing_totals:
                    names = ", ".join(missing_totals)
                    absent = (f"Sem acumulado no ano e em 12 meses para {names}." if len(names) <= 130 else
                              f"{len(missing_totals)} fundos sem acumulado no ano e em 12 meses. Nomes nas notas.")
                appendix_tables.append(slide("Apêndice · séries", main_name, [replace(table, title=f"{title} · {table.title}") for table in long],
                                             appendix=True, section=SECTION_APPENDIX, reading=(absent,), notes=tuple(sentences)))
            continue
        if texts:
            analysis.append(slide(title, main_name, texts, section=title, caveat=caveats[theme], reading=readings[theme],
                                  notes=return_details if theme == "rentabilidade" else ()))
        if table_placement == "inline":
            if theme == "estrutura":
                tables = _inline_capital(tables)
            analysis.append(slide(title, main_name, tables, section=title, inline_tables=True,
                                  reading=(growth_note if theme == "estrutura" else "", zero_reading)))
            if tables:
                zero_reading = ""
        else:
            # One appendix: themes share slides and each table says its theme.
            appendix_tables.append(slide("Apêndice · séries", main_name, [replace(table, title=table.title if table.title.startswith(title) else f"{title} · {table.title}") for table in tables],
                                         appendix=True, section=SECTION_APPENDIX,
                                         reading=(growth_note if theme == "estrutura" else "", zero_reading)))
            if tables:
                zero_reading = ""

    # ---- Per-fund annex (multi-fund only): same themes, fund by fund.
    fund_annex: list[SlideSpec | None] = []
    if not single_fund and annex_mode == "full":
        for cnpj, name, monthly, monitor, cohorts in fund_scopes:
            tables, omitted, zeros = _theme_tables(monthly, monitor)
            coverage_notes.extend(f"{name}: {sentence}" for sentence in omitted)
            if zeros:
                coverage_notes.append(f"{name} · zero nos meses informados: {', '.join(zeros)}.")
            if not cohorts.empty:
                matrix = _cohort_matrix(cohorts, recent=False, monitor=monitor)
                tables["migracao"].append(TableBlock("Safras · %", matrix, {str(c): "percent:1" for c in matrix.columns[1:]},
                                                     (_raw_note(cohorts),), tuple(map(str, matrix.columns[1:]))))
            result = returns_by_fund.get(cnpj, {})
            tables["rentabilidade"].extend(result[k] for k in ("monthly_block", "rest_block") if k in result)
            # All themes of a fund in one flow: a small theme shares the page
            # with the next one instead of taking a slide of its own.
            fund_annex.append(slide(name, SECTION_FUNDS, [table for theme, _ in THEMES for table in tables[theme]],
                                    appendix=True, section=SECTION_FUNDS))
    elif not single_fund and annex_mode == "metrics":
        # By metric, not by fund: each page puts every fund side by side.
        metric_pages, constant = _fund_metric_charts([scope for scope in visual_scopes if scope[0] != "consolidado"])
        coverage_notes.extend(constant)
        for title, charts in metric_pages:
            by_age = title.startswith(("NPL", "Cobertura", "Roll"))
            alongside_pl = (len(metric_pages) == 2 and len(charts) == 1 and title.startswith("Subordinação")
                            and metric_pages[0][0].startswith("PL total") and len(metric_pages[0][1]) <= 3
                            and len(charts[0].categories) <= 14)
            table = _metric_table(charts, fund_scopes, alongside_pl=alongside_pl)
            statuses = ""
            if table is not None:
                table = replace(table, title=title.rsplit(" · escala ", 1)[0])
                title = "Indicadores mensais"
                if table.frame.isin(["N/A"]).any().any():
                    statuses = "N/A indica que o cálculo não se aplica."
            fund_annex.append(slide(f"Por fundo · {title}", deck_entity, (table,) if table is not None else charts,
                                    appendix=True, layout="metrics" if table is not None else "grid", section=SECTION_FUNDS,
                                    caveat=(funds_ageing_sentence(recent, fund_names) if by_age else "", statuses),
                                    notes=("Séries mensais completas de cada fundo na página da carteira e no Excel.",)))
    elif annex_comparison is not None:
        fund_annex.append(slide(SECTION_FUNDS, deck_entity, (annex_comparison,), appendix=True, section=SECTION_FUNDS,
                                caveat=(funds_ageing_sentence(recent, fund_names) if _has_older_position(annex_comparison) else "",),
                                notes=(f"Com mais de {FUND_ANNEX_MAX_FUNDS} fundos o anexo traz uma linha por fundo; "
                                       "as séries mensais de cada fundo ficam na página da carteira.",)))

    # A very short comparison belongs next to the consolidated appendix.
    # Keep the different perimeter explicit on each table and in the title.
    if table_placement == "appendix" and any(appendix_tables) and fund_annex:
        brief = []
        for page in reversed(fund_annex):
            if page is None or page.layout != "metrics" or any(
                    len(b.frame) > 3 or len(b.numeric_columns) > 9 for b in page.blocks):
                break
            brief.append(page)
        if 1 <= len(brief) <= 3:
            for page in brief:
                fund_annex.pop()
                blocks = tuple(replace(b, title=f"Por fundo · {b.title}") for b in page.blocks)
                appendix_tables.insert(0, replace(page, title="Apêndice · séries", blocks=blocks,
                                                  layout="flow", section=SECTION_APPENDIX))

    # ---- Documents: one sheet, then emissions and the complete matrices.
    from services.fidc_analytical_slide import secondary_offer

    # A summarized large basket keeps fund-level detail (emissions, full
    # clauses) in the notes: hundreds of rows are not read on slides.
    summarized = annex_mode == "summary" and not single_fund
    # Full clauses are read on demand, not presented: they go to the notes.
    clause_target = "notas do slide"
    documentary_slides: list[SlideSpec | None] = []
    position_rows = []
    issuance_tables = []
    undocumented_series: list[TextBlock] = []
    issuance_notes: list[str] = []
    transfers: list[str] = []
    market = {key: info for key, info in (market or {}).items() if key in status_by_fund or key in legal_names}
    offers, offer_summary, market_notes, offer_source = _market_summary(market, canonical)
    all_document_sources.extend(market_notes)
    # RDB evidence exists for one basket only: elsewhere it is not a gap.
    def rdb_found(item):
        finding = getattr(item, "rdb_finding", None)
        return not _is_missing(finding) and not str(finding).startswith("Nenhum")

    with_rdb = any(rdb_found(item) for item in analytical_data)
    monthly_by_fund = {_digits(cnpj): monthly for cnpj, _, monthly, *_ in visual_scopes}
    cnpj_by_name = {name: key for key, name in canonical.items()}
    for item in analytical_data:
        status = status_by_fund.get(_digits(getattr(item, "cnpj", "")))
        name = name_for(getattr(item, "cnpj", ""), short_fund_name(str(getattr(item, "name", "FIDC"))) or str(getattr(item, "name", "FIDC")))
        cnpj_by_name.setdefault(name, _digits(getattr(item, "cnpj", "")))  # a FIAGRO is not in the monthly report of FIDCs
        competence = _month(getattr(item, "competence", None))
        fields = (("Posição documental", competence), ("CNPJ", getattr(item, "cnpj", None)),
                  ("Classificação", getattr(item, "classification", None)),
                  ("PL documental", _format_brl_compact(float(item.pl_mm) * 1_000_000) if _number(getattr(item, "pl_mm", None)) is not None else None),
                  ("Direitos creditórios / PL", _br(float(item.receivables_pct_pl) * 100, 1) + "%" if _number(getattr(item, "receivables_pct_pl", None)) is not None else None),
                  ("Cotas sênior / PL", _br(float(item.senior_pct_pl) * 100, 1) + "%" if _number(getattr(item, "senior_pct_pl", None)) is not None else None),
                  ("Cotas subordinadas / PL", _br(float(item.subordinated_pct_pl) * 100, 1) + "%" if _number(getattr(item, "subordinated_pct_pl", None)) is not None else None),
                  ("Volume documentado", (_documented_volumes(item) or "").removeprefix("Documentado ") or None),
                  ("Primeira emissão", getattr(item, "first_issuance", None)), ("Última emissão", getattr(item, "last_issuance", None)),
                  ("Subordinação mínima", getattr(item, "minimum_subordination", None)), ("RDB · status", getattr(item, "rdb_status", None)),
                  ("RDB · leitura", getattr(item, "rdb_finding", None)), ("RDB · fonte", getattr(item, "rdb_source", None)))
        searched = not _is_missing(getattr(item, "rdb_finding", None)) and not rdb_found(item)
        if searched:  # a search with no result belongs to the list of what was not found
            fields = tuple((label, value) for label, value in fields if not label.startswith("RDB"))
        found = {label: str(value) for label, value in fields if not _is_missing(value)}
        absent = (["Cláusula de RDB"] if searched else []) + [label for label, value in fields if _is_missing(value) and not (label.startswith("RDB") and not with_rdb)]
        if status and not status.matched:
            found.pop("Subordinação mínima", None)
            if any(f.field == "Subordinação mínima" for f in status.highlights):
                absent = [field for field in absent if field != "Subordinação mínima"]
        profile = market.get(_digits(getattr(item, "cnpj", "")), {})
        if "Classificação" in absent and profile.get("focus"):
            absent.remove("Classificação")
            found["Foco ANBIMA"] = f"{profile['focus']} · cadastro de {profile['date']}"
        undated = {"Volume documentado", "Primeira emissão", "Última emissão"}
        if undated <= set(absent):
            absent = [label for label in absent if label not in undated] + ["Emissões por série (volume e datas)" if profile.get("offers") else "Emissões (volume e datas)"]
        if absent:
            missing_fields.setdefault(name, []).extend(absent)
        found = _position_at_deck_month(found, competence, monthly_by_fund.get(_digits(getattr(item, "cnpj", ""))), single_fund=single_fund)
        if "Posição documental" in found:
            # In this fallback the older profile computed senior as 1 – sub.
            # Preserve that proxy in the notes, not as an observed percentage.
            found.pop("Cotas sênior / PL", None)
        position_rows.append((name, found, tuple(getattr(item, "validations", ()) or ())))
        all_document_sources.append(f"{name} · posição documental original: " + _raw_note(pd.DataFrame([{"Campo": label, "Valor original": value} for label, value in fields])))
        primary_records = []
        for issue in getattr(item, "issuances", ()):
            if secondary_offer(issue):
                amount = _number(getattr(issue, "volume_mm", None))
                value = f" de R$ {_br(amount, 2)} MM" if amount is not None else ""
                transfers.append(f"{name} · oferta secundária{value}")
                issuance_notes.append(f"{transfers[-1]}. Transferência de cotas. {getattr(issue, 'volume_text', '')} · "
                                      f"{getattr(issue, 'series', '')} · {getattr(issue, 'source', '')}")
            else:
                primary_records.append(issue)
        issuances = [{"Data": getattr(i, "date", None), "Série / classe": getattr(i, "series", None), "Tipo de cota": getattr(i, "quota_class", None),
                      "Volume (R$ mm)": getattr(i, "volume_mm", None),
                      "Base do volume": _volume_basis(getattr(i, "volume_text", "")) if _number(getattr(i, "volume_mm", None)) is not None else None,
                      "Remuneração": getattr(i, "remuneration", None),
                      "Amortização": getattr(i, "amortization", None), "Fonte": getattr(i, "source", None)} for i in primary_records]
        frame = pd.DataFrame(issuances)
        if not frame.empty:
            frame["Fonte"] = frame["Fonte"].map(lambda value: _short_citation(value) if isinstance(value, str) else value)
            for column in ("Remuneração", "Amortização"):
                if column in frame:
                    frame[column] = frame[column].map(_documented_part).map(_deck_units)
            frame["Série / classe"] = frame["Série / classe"].map(_deck_units)
        if not single_fund and not frame.empty:
            # Fund and series name the row; both repeat when columns split.
            frame.insert(0, "Série / classe", frame.pop("Série / classe"))
            frame.insert(0, "Fundo", name)
        if not frame.empty:
            frame = frame.astype(object)
            # A row with no documented content (only its date and citation)
            # is an absence; the citation stays in the notes.
            # Nor does a class nobody identified ("Séries sênior não
            # individualizadas"), when only its type and source are known.
            content = [c for c in frame if c not in {"Fundo", "Data", "Fonte"}]
            anonymous = frame["Série / classe"].astype(str).str.contains("não individualizad", case=False) if "Série / classe" in frame else False
            known = [c for c in ("Data", "Volume (R$ mm)", "Remuneração", "Amortização") if c in frame]
            frame = frame.loc[~(anonymous & frame[known].apply(lambda column: column.map(_is_missing)).all(axis=1))] if known else frame
            documented = ~frame[content].apply(lambda column: column.map(_is_missing)).all(axis=1) if content else pd.Series(False, index=frame.index)
            frame = frame.loc[documented]
            frame = frame.drop(columns=[c for c in frame if frame[c].map(_is_missing).all()])
            frame, listed = _undocumented_series(frame)
            if listed:
                undocumented_series.append(TextBlock("Emissões sem data, volume e remuneração localizados",
                                                     listed if single_fund else f"{name}: {listed}"))
                issuance_notes.append(f"{name} · emissões, como na curadoria: " + _raw_note(pd.DataFrame(issuances)))
            if not frame.empty:
                frame = frame.map(lambda value: None if _is_missing(value) else value)
                frame = _shorten_long_cells(_short_issuances(frame), name, clauses, target=clause_target)
                issuance_tables.append(TableBlock("Emissões documentadas", frame,
                                                  {"Volume (R$ mm)": "number:1"},
                                                  notes=(*(str(v) for v in pd.DataFrame(issuances).get("Fonte", ())),
                                                         *(f"{column} de {row['Série / classe']}, texto da curadoria: {row[column]}" for row in issuances
                                                           for column in ("Remuneração", "Amortização")
                                                           if isinstance(row[column], str) and row[column] != _deck_units(_documented_part(row[column]))),
                                                         *(f"Volume de {i.series}, como no documento: {i.volume_text}" for i in primary_records
                                                           if getattr(i, "volume_text", ""))),
                                                  numeric_columns=tuple(c for c in ("Volume (R$ mm)",) if c in frame), compact=True,
                                                  key_columns=2 if {"Fundo", "Série / classe"} <= set(frame) else 1))
            elif not listed:
                missing_fields.setdefault(name, []).append("Emissões documentadas")
    # Documentary matrices first: the sheet reuses their short, curated fields.
    matrix_names = {legal: canonical.get(key, legal) for key, legal in legal_names.items()}
    matrix_short = {short_fund_name(legal, max_length=36): canonical[key] for key, legal in legal_names.items() if key in canonical}
    contractual: dict[str, dict[str, str]] = {}
    matrix_blocks: list[Any] = []
    matrix_notes: list[str] = []
    curated_short: dict[str, dict[str, str]] = {}
    for page in documentary_pages:
        frame = _frame(getattr(page, "frame", None))
        for column in frame.columns[1:]:
            observed = frame.iloc[:, 0].astype(str).str.startswith("↳")
            frame[column] = frame[column].map(lambda value: "Não localizado" if _is_missing(document_comparison_value(value)) else _deck_units(document_comparison_value(value)))
            # Position and margin rows are calculated: a dash, not a failed search.
            frame.loc[observed & frame[column].eq("Não localizado"), column] = "—"
        if len(frame.columns):
            frame[frame.columns[0]] = frame[frame.columns[0]].map(_deck_units)
        if not single_fund and len(frame.columns) and frame.columns[0] == "Fundo":
            # One line per fund. Its minimum and margin are read in the fund
            # sheet, next to the observed subordination.
            frame["Fundo"] = frame["Fundo"].map(lambda name: matrix_short.get(name, name))
            if "Folga subord." in frame:
                frame["Folga subord."] = frame["Folga subord."].replace("Não localizado", "—")
            limits = [c for c in ("Subordinação mínima da sênior", "Folga subord.") if c in frame]
            if limits and set(frame["Fundo"]) <= {name for name, *_ in position_rows}:
                for _, row in frame.iterrows():
                    contractual[row["Fundo"]] = {column: row[column] for column in limits}
        if single_fund:
            # The matrix header names the fund as curated; the deck uses one name.
            short_legal = {short_fund_name(legal) for legal in legal_names.values()}
            own = [c for c in frame.columns[1:] if not str(c).startswith("Pares")]
            frame = frame.rename(columns={c: deck_entity for c in frame.columns[1:]
                                          if c in short_legal or c in matrix_names or own == [c]})
        page_notes = tuple(public_document_text(note) for note in getattr(page, "notes", ()) if public_document_text(note))
        page_sources = tuple(public_document_text(source) for source in getattr(page, "sources", ()) if public_document_text(source))
        theme = str(getattr(page, "title", "Documentos"))
        if not frame.empty:
            for _, row in frame.iterrows():
                for column in frame.columns[1:]:
                    value = row[column]
                    if isinstance(value, str) and not _is_missing(value) and value != "Não localizado" and len(value) <= 120:
                        curated_short.setdefault(str(column), {})[str(row.iloc[0])] = value
            for block in _document_blocks(theme, frame):
                if isinstance(block, TextBlock):
                    # "Não localizados" moves to the single coverage slide.
                    for sentence in re.split(r"(?<=\.)\s+(?=Não localizados)", block.text):
                        match = re.match(r"Não localizados para (.+): (.+)\.$", sentence.strip())
                        if match:
                            missing_fields.setdefault(match.group(1), []).extend(f"{theme}: {item}" for item in match.group(2).split("; "))
                        else:
                            coverage_notes.append(sentence)
                else:
                    frame = _shorten_long_cells(block.frame, "", clauses, target=clause_target)
                    if single_fund:
                        # Peer columns are a reference: where a peer has
                        # nothing, the cell stays quiet instead of repeating
                        # "Não localizado".
                        for column in frame.columns[1:]:
                            if column != deck_entity:
                                frame[column] = frame[column].map(lambda value: "—" if value == "Não localizado" else value)
                        frame = _fold_peers(frame)
                    matrix_blocks.append(replace(block, frame=frame, compact=True))
            matrix_notes.extend((*page_notes, *page_sources, _raw_note(_frame(getattr(page, "frame", None)))))
            coverage_notes.extend(note for note in page_notes if "cobertura" in note.casefold() or "inválid" in note.casefold())
        for source in page_sources:
            all_document_sources.append(source)
            urls = tuple(dict.fromkeys(value.rstrip(".,)") for value in re.findall(r"https?://[^\s;|]+", source)))
            ids = tuple(dict.fromkeys(re.findall(r"(?i)\b(?:ID|documento|CVM)\s*[:#]?\s*(?:n[º°.]?\s*)?\d[\w./-]*", source)))
            for reference in (*ids, *urls):
                themes = documentary_references.setdefault(reference, [])
                if theme not in themes:
                    themes.append(theme)
            if not (urls or ids):
                documentary_themes_without_id.append(theme)

    def subordination_summary(name: str) -> str | None:
        """Known structure only: the curated 'Subordinação mínima da <classe>'
        fields. Free legal text is never paraphrased."""
        cnpj = cnpj_by_name.get(name, "")
        status = status_by_fund.get(cnpj)
        if status and not status.matched:
            return next((f.text for f in status.highlights if f.field == "Subordinação mínima"), None)
        fields = curated_short.get(name, {})
        parts = []
        for label, value in fields.items():
            if label.casefold().startswith("subordinação mínima da "):
                quota = label.split(" da ", 1)[1].capitalize()
                parts.append(value if value.startswith(quota + " ") else f"{quota}: {value}")
        if parts:
            return "; ".join(parts)
        return subordination_minimums.get(cnpj)

    from services.regulation_versions import comparable_terms
    comparison = (comparable_terms(regulation_status, canonical)
                  if not documentary_pages and len(funds) == len(regulation_status) else [])
    highlights = [s for s in regulation_status if s.highlights]
    outdated = [status for status in regulation_status if status.historical]
    # A brief reading is scoped to named provisions. Do not carry the
    # contractual minimum of a superseded regulation into the snapshot.
    if single_fund and not position_rows and regulation_status:
        position_rows.append((deck_entity, {}, ()))
    sheet_included: set[str] = set()
    sheet_blocks = []
    if single_fund and position_rows:
        name, found, validations = position_rows[0]
        summary_text = subordination_summary(name)
        if summary_text and "Subordinação mínima" in found:
            absent = "sem percentual no regulamento" in summary_text or "sem mínimo no regulamento" in summary_text
            long = len(found["Subordinação mínima"]) > _LONG_CELL and not absent  # that clause is from an earlier document
            found = {**found, "Subordinação mínima": summary_text[:1].upper() + summary_text[1:] + (" · cláusula integral nas notas" if long else "")}
            if long:
                clauses.append({"Ref.": f"C{len(clauses) + 1}", "Campo": f"{name} · Subordinação mínima", "Cláusula integral": position_rows[0][1]["Subordinação mínima"]})
        info = getattr(dashboard, "fund_info", {}) or {}
        status = next(iter(regulation_status), None)
        cadastro = {}
        if status or info:
            cnpj = _digits(main_cnpj)
            if len(cnpj) == 14:
                cadastro["CNPJ"] = f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}"
            for field, names in (("Administração", ("nm_admin", "nome_administrador")),
                                 ("Gestão", ("nm_gestor", "nome_gestor")),
                                 ("Custódia", ("nm_custodiante", "nome_custodiante"))):
                value = next((str(info[k]) for k in names if not _is_missing(info.get(k))), "")
                if value:
                    if field == "Custódia" and cadastro.get("Administração") == value:
                        cadastro["Adm. e custódia"] = cadastro.pop("Administração")
                    else:
                        cadastro[field] = value
        entries = {**cadastro, **{k: v for k, v in found.items() if k != "CNPJ"}}
        if entries.get("Primeira emissão") and entries["Primeira emissão"] == entries.get("Última emissão"):
            del entries["Última emissão"]
            entries = {("Primeira e última emissão" if k == "Primeira emissão" else k): v for k, v in entries.items()}
        if status and status.latest_id:
            entries["Regulamento"] = status.document if status.current else status.sentence()
            validations = (*validations, status.url, status.sentence())
        elif status and status.sentence():
            entries["Regulamento"] = status.sentence()
        if status and status.highlights:
            # Keep the current clauses together. An isolated condition does
            # not justify a new page next to a full historical matrix.
            for fact in status.highlights[:2]:
                entries[fact.field] = f"{fact.text.rstrip('.')} · {fact.citation}"
                sheet_included.add(fact.field)
        elif summary_text and "Subordinação mínima" not in entries:
            entries["Subordinação mínima"] = summary_text[:1].upper() + summary_text[1:]
        if "Subordinação mínima" in entries:
            missing_fields[name] = [f for f in missing_fields.get(name, ()) if f != "Subordinação mínima"]
            if not missing_fields[name]:
                missing_fields.pop(name)
        rows = [{"Campo": field, "Informação": value} for field, value in entries.items()]
        if rows:
            frame = _shorten_long_cells(pd.DataFrame(rows), name, clauses, target=clause_target)
            sheet_blocks.append(TableBlock("Ficha do fundo", frame, notes=validations, compact=True))
    elif position_rows:
        frame = _fund_sheets_frame(position_rows, subordination_summary)
        if any(row["Parâmetro"] == "Subordinação mínima" for row in comparison):
            frame = frame.drop(columns=["Subordinação mínima"], errors="ignore")
        if contractual:
            if "Subordinação mínima" not in frame:
                frame["Subordinação mínima"] = "N/D"
            for index, name in frame["Fundo"].items():
                limits = contractual.get(name, {})
                senior = limits.get("Subordinação mínima da sênior")
                if frame.at[index, "Subordinação mínima"] == "N/D" and senior not in {None, "Não localizado", "—", "n/d"}:
                    status = status_by_fund.get(cnpj_by_name.get(name, ""))
                    frame.at[index, "Subordinação mínima"] = f"Sênior: {senior}" + (" (versão anterior do regulamento)" if status and status.historical else "")
            margins = [contractual.get(name, {}).get("Folga subord.", "—") for name in frame["Fundo"]]
            if any(margin != "—" for margin in margins):
                frame["Folga subord."] = margins
        if not summarized:
            frame = _shorten_long_cells(frame, "", clauses, target=clause_target)
        sheet_blocks.append(TableBlock("Ficha dos fundos", frame, notes=tuple(v for _, _, vs in position_rows for v in vs)))
    if len(issuance_tables) > 1:
        combined = pd.concat([block.frame for block in issuance_tables], ignore_index=True, sort=False)
        combined = combined.drop(columns=[c for c in combined.columns[1:] if combined[c].map(_is_missing).all()])
        issuance_tables = [replace(issuance_tables[0], frame=combined.astype(object),
                                   notes=tuple(note for block in issuance_tables for note in block.notes),
                                   numeric_columns=tuple(c for c in ("Volume (R$ mm)",) if c in combined))]
    sheet_notes: list[str] = [*market_notes, *issuance_notes, "Cada posição documental conserva seu corte próprio.",
        "A participação sênior usa o saldo da classe no informe. O complemento de subordinadas do perfil documental é uma aproximação."]
    if undocumented_series:
        sheet_notes.extend(f"{block.title}: {block.text}" for block in undocumented_series)
    remarks: list[tuple[str, str]] = []
    if transfers:
        remarks.append(("Mercado secundário", ". ".join(transfers)))
    if issuance_tables and single_fund and len(issuance_tables[0].frame) <= _ISSUANCE_ROWS:
        frame = issuance_tables[0].frame
        if len(frame.columns) == 1 or len(frame) == 1:
            # Names alone, or one issue, do not need a table.
            sheet_notes.append("Emissões documentadas: " + _raw_note(frame))
            sheet_notes.extend(issuance_tables[0].notes)
            if len(frame.columns) > 1:
                basis = str(frame.iloc[0].get("Base do volume", "Documentado"))
                prefix = "" if basis == "Documentado" else basis + " "
                remarks.append(("Emissão documentada", " · ".join(
                    f"{prefix}R$ {_br(value, 1)} MM" if column == "Volume (R$ mm)" else re.sub(r"(?<=[a-záéíóúãõç]{5})\.$", "", str(value).strip())
                    for column, value in frame.iloc[0].items() if column != "Base do volume" and not _is_missing(value))))
            issuance_tables = []
    elif issuance_tables:
        frame = issuance_tables[0].frame
        sheet_notes.extend(issuance_tables[0].notes)
        funds_with = frame["Fundo"].nunique() if "Fundo" in frame else 1
        sheet_notes.append("Emissões documentadas: " + _raw_note(frame))
        # One issuance can cover several series and generate several rows.
        said = f"{len(frame)} " + ("registro de emissão" if len(frame) == 1 else "registros de emissão")
        if funds_with > 1:
            said += f" de {funds_with} fundos"
        if "Volume (R$ mm)" in frame:
            amounts = _volume_summary(zip(frame["Base do volume"], frame["Volume (R$ mm)"], strict=True))
            sheet_notes.append(f"Volumes por base documental · {amounts}.")
            if amounts and len(amounts) <= 70:
                said += f". {amounts}"
            elif amounts:
                said += ". Valores por documento nas notas"
        remarks.append(("Emissões documentadas", said if said.endswith("nas notas") else said + " (detalhes nas notas)"))
        issuance_tables = []
    if summarized:
        # The line per fund of the annex already has the minimum; the other
        # terms of dozens of funds are looked up, not read on slides.
        sheet_notes.extend(note for block in sheet_blocks for note in (*block.notes, _raw_note(block.frame)))
        sheet_notes.extend(matrix_notes)
        sheet_blocks, matrix_blocks = [], []
    terms = _terms_blocks(matrix_blocks, single_fund=single_fund)
    above_worth = [(row["Fundo"], ratio) for _, row in sheet_blocks[0].frame.iterrows()
                   if (ratio := _number(str(row[NET_RECEIVABLES]).rstrip("%").replace(".", "").replace(",", "."))) and ratio > 100 * _ASSETS_LIMIT] \
        if not single_fund and sheet_blocks and NET_RECEIVABLES in sheet_blocks[0].frame else []
    described = sum(len(b.frame) if str(b.frame.columns[0]) == "Fundo" else len(b.frame.columns) - 1 for b in terms if isinstance(b, TableBlock))
    if not single_fund and described >= len(position_rows) and terms and comparison_shown and not highlights and not outdated:
        # The snapshot has one line per fund and the terms have the minimum:
        # the sheet would print both again.
        sheet_notes.extend(note for block in sheet_blocks for note in (*block.notes, "Ficha dos fundos: " + _raw_note(block.frame)))
        sheet_blocks = []
    if clauses:
        if single_fund:
            # One fund: the field name alone; the fund is in the slide context.
            clauses = [{**clause, "Campo": clause["Campo"].removeprefix(f"{deck_entity} · ")} for clause in clauses]
        clause_notes = [f"{clause['Ref.']} · {clause['Campo']}: {clause['Cláusula integral']}" for clause in clauses]
        clauses = []
    else:
        clause_notes = []
    # One fund: the documentary sheet sits beside the snapshot, so the
    # position and the contractual minimum are read together.
    sheet_beside_snapshot = single_fund and bool(sheet_blocks) and head[0] is not None
    regulation_source = "Fundos.NET/B3"
    if single_fund and regulation_status and regulation_status[0].matched and regulation_status[0].latest_id:
        regulation_source += f" · Regulamento {regulation_status[0].document}"
    if sheet_beside_snapshot:
        head[0] = replace(head[0], blocks=(*head[0].blocks, *(replace(block, compact=False) for block in sheet_blocks)), layout="panels",
                          source=f"{head[0].source} · Cadastro CVM · {regulation_source}" +
                                 (" · ANBIMA Data" if any(e.get("focus") for e in market.values()) else ""),
                          notes=(*head[0].notes, *sheet_notes, *clause_notes))
    # Sheet, emissions and matrices form one documentary flow.
    regulation_reading = ""
    if outdated:
        if single_fund:
            regulation_reading = f"Matriz histórica. Documento de {_reading_date(outdated[0].read)}. "
            regulation_reading += ("Os parâmetros atualizados constam da ficha e da leitura do regulamento."
                                   if highlights else "A versão da matriz não foi confirmada na última consulta.")
        else:
            names = [name_for(status.cnpj, short_fund_name(legal_names.get(status.cnpj, "")) or status.cnpj) for status in outdated]
            who = names[0] if len(names) == 1 else f"{len(names)} fundos"
            regulation_reading = f"A matriz usa versão anterior do regulamento de {who}. Versões nas notas."
    brief_rows, brief_sources = [], []
    for status in highlights:
        name = name_for(status.cnpj, short_fund_name(legal_names.get(status.cnpj, "")) or status.cnpj)
        brief_sources.append(f"{name} · CNPJ {status.cnpj} · {status.document} · {status.url}")
        for fact in status.highlights:
            if single_fund and fact.field in sheet_included:
                continue
            if single_fund:
                brief_rows.append({"Parâmetro": fact.field, "Condição contratual": fact.text, "Página": fact.citation})
            else:
                brief_rows.append({"Fundo": name, "Parâmetro": fact.field, "Condição contratual": fact.text,
                                   "Regulamento": f"{status.document} · {fact.citation}"})
    if comparison:
        brief_rows = comparison
        brief_sources = [f"CNPJ {s.cnpj} · {s.document} · {s.url}" for s in regulation_status]
    if brief_rows:
        label = "Parâmetros do regulamento" if single_fund else "Regulamentos por fundo"
        source = "Fundos.NET · " + (highlights[0].document if single_fund else "Regulamentos da carteira")
        heading = "Critérios da classe" if single_fund else "Regulamentos por fundo · parâmetros e referências"
        panels = [TableBlock("Condições dos regulamentos" if comparison else heading,
                             pd.DataFrame(brief_rows), compact=not single_fund, notes=tuple(brief_sources))]
        if single_fund and not issuance_tables and offers and len(offers) + len(brief_rows) <= 10:
            label = "Regulamento e ofertas públicas"
            source = f"{source} · {offer_source}"
            panels.append(TableBlock("Ofertas primárias encerradas · volume registrado na CVM", pd.DataFrame([{
                "Requerimento": r["request"], "Registro": _reading_date(r["registered"]),
                "Encerramento": _reading_date(r["closed"]), "Valor (R$ MM)": Decimal(r["amount"]),
            } for r in offers]), {"Valor (R$ MM)": "money_value:2"}, notes=market_notes,
                numeric_columns=("Valor (R$ MM)",)))
        documentary_slides.append(slide(label, deck_entity, panels,
            section=SECTION_DOCUMENTS if not single_fund and len(brief_rows) <= 4 else label, source=source,
            notes=("Os critérios são contratuais. A posição do informe mensal usa as bases indicadas em cada gráfico.",)))
    if above_worth:
        regulation_reading = " ".join(filter(None, (regulation_reading, "Direitos creditórios acima do PL em " + ", ".join(
            f"{name} ({_br(ratio / 100, 1)}x)" for name, ratio in above_worth) + ": o ativo inclui a parcela coberta por passivos do fundo.")))
    documentary_slides.append(slide("Ficha documental", deck_entity, (*(() if sheet_beside_snapshot else sheet_blocks), *issuance_tables),
                                    reading=(regulation_reading,),
                                    source="CVM / Fundos.NET · posição documental · Fundos.NET/B3 · emissões",
                                    section=SECTION_DOCUMENTS, notes=(*sheet_notes, *clause_notes)))
    absent = any(isinstance(b, TableBlock) and b.frame.eq("—").any().any() for b in terms)
    if any(isinstance(b, TableBlock) and "Dif. subord." in b.frame for b in terms):
        regulation_reading = " ".join(filter(None, (regulation_reading,
            "A diferença usa o informe mensal e pode divergir do teste contratual.")))
    elif any(isinstance(b, TableBlock) and any("p.p. vs." in str(v) for v in b.frame.to_numpy().flat) for b in terms):
        regulation_reading = " ".join(filter(None, (regulation_reading,
            "A diferença usa a posição do informe mensal e a referência indicada. O teste contratual pode ter outra base ou periodicidade.")))
    documentary_slides.append(slide("Documentos completos", deck_entity, terms, source=regulation_source,
                                    reading=(regulation_reading, ABSENT_TERM if absent else ""),
                                    section=SECTION_DOCUMENTS, notes=tuple(dict.fromkeys((*matrix_notes, *clause_notes)))))

    # ---- References and coverage: one table, compacted by subject. Detail
    # (fund list, citations, methodology, repetitions) stays in the notes.
    context_rows = []
    for line in reference_lines:
        label, _, content = str(line).partition(": ")
        if label in _ON_COVER or not content:
            # The cover carries periods, position and consultation time; the
            # footers carry the source. The full lines stay in the notes.
            all_document_sources.append(str(line))
            continue
        context_rows.append({"Referência": label if content else "Contexto", "Conteúdo": content or label})
    # Keep query metadata off the cover, combine it into one closing row.
    details = dict(str(line).split(": ", 1) for line in reference_lines if ": " in str(line))
    query = [details.get("Consulta solicitada") or requested_period_label, details.get("Consulta")]
    if any(query):
        context_rows.append({"Referência": "Janela solicitada e consulta", "Conteúdo": " · ".join(x for x in query if x)})
    for key in ("Posição comum", "Última competência observada"):
        if details.get(key):
            context_rows.append({"Referência": key, "Conteúdo": details[key]})
    by_label = {row["Referência"]: row for row in context_rows}
    if "Posição comum" in by_label and "Última competência observada" in by_label:
        last = by_label["Última competência observada"]
        by_label["Posição comum"]["Referência"] = "Posição comum · última observada"
        if last["Conteúdo"] != by_label["Posição comum"]["Conteúdo"]:
            by_label["Posição comum"]["Conteúdo"] += f" · {last['Conteúdo']}"
        context_rows.remove(last)
    known = {row["Referência"] for row in context_rows}
    equivalents = {"Período visual": "Histórico selecionado", "Período solicitado": "Consulta solicitada", "Fonte quantitativa": "Fonte mensal"}
    fund_list = [f"{name_for(cnpj, name)} · {name} · CNPJ {cnpj}" for cnpj, name in map(_fund_identity, funds)]
    base_rows = [{"Referência": "Fundos", "Conteúdo": "; ".join(f"{name_for(c, n)} · CNPJ {c}" for c, n in map(_fund_identity, funds))
                  if len(fund_list) <= 4 else f"{len(fund_list)} fundos; nomes legais e CNPJs nas notas."}]
    all_document_sources.extend((f"Período visual: {period}", "Fonte quantitativa: CVM / Fundos.NET · informes mensais, com as fórmulas e os denominadores do app.",
                                 f"Rentabilidade: {CVM_RETURN_REINVESTMENT_NOTE}"))
    for label, content in (("Leitura documental", _reading_date(getattr(documentary_manifest, "generated_at", None))),):
        if content and label not in known and equivalents.get(label) not in known:
            base_rows.append({"Referência": label, "Conteúdo": content})
    if offer_summary:
        base_rows.append({"Referência": "Ofertas públicas · RCVM 160", "Conteúdo": offer_summary})
    if regulation_status:
        checked = min((status.checked for status in regulation_status if status.checked), default="")
        when = f" Consulta ao Fundos.NET em {_reading_date(checked)}." if checked else ""
        if single_fund:
            content = "; ".join(status.sentence() for status in regulation_status if status.sentence())
        else:
            matched = sum(s.matched for s in regulation_status)
            unchecked = len(regulation_status) - matched - len(highlights)
            counts = ((matched, "com a versão da matriz confirmada"), (len(highlights), "com leitura dos principais parâmetros da versão listada"),
                      (unchecked, "sem confirmação da leitura mais recente"))
            content = "; ".join(f"{n} {'fundo' if n == 1 else 'fundos'} {text}" for n, text in counts if n)
        for status in regulation_status:
            all_document_sources.append(f"{name_for(status.cnpj, status.cnpj)} · {status.cnpj} · "
                                        f"{status.document} · {status.sentence()} · {status.url}")
        if content:
            base_rows.append({"Referência": "Regulamento" if single_fund else "Regulamentos", "Conteúdo": content[:1].upper() + content[1:] + "." + when})
    if any(issue.kind == FALL for issue in recent):
        base_rows.append({"Referência": "Quedas de cota confirmadas", "Conteúdo": fall_sentence(recent, funds=not single_fund) + " Valores nas notas."})
    if gaps:
        base_rows.append({"Referência": "PL por classe", "Conteúdo": gap_note})
    if "_coverage" in credit and credit["_coverage"].eq("N/R").any():
        base_rows.append({"Referência": "Cobertura da provisão", "Conteúdo": COVERAGE_NOTE})
    if any(provision_below_write_off(row) for row in credit.to_dict("records")):
        base_rows.append({"Referência": "Cobertura N/D", "Conteúdo": PROVISION_NOTE})
    if any(residual_growth(row.get("carteira_ex360"), row.get(key))
           for row in main_monitor.to_dict("records") for key in ("carteira_ex360_mom_pct", "carteira_ex360_yoy_pct")):
        base_rows.append({"Referência": "Variação da carteira", "Conteúdo": GROWTH_NOTE})
    if (any(block.frame.isin(["N/R"]).any().any() for block in theme_tables["migracao"] if isinstance(block, TableBlock))
            or complete_cohorts.isin(["N/R"]).any().any()
            or any(b.frame.isin(["N/R"]).any().any() for page in fund_annex if page for b in page.blocks
                   if isinstance(b, TableBlock) and b.title.startswith(("Roll", "Sazonalidade", "Safras")))):
        base_rows.append({"Referência": "Migração e safras", "Conteúdo": MIGRATION_NOTE})
    if mismatch:
        base_rows.append({"Referência": "Rentabilidade informada", "Conteúdo": mismatch})
    if break_note:
        base_rows.append({"Referência": "Identificação das séries", "Conteúdo": break_note})
    if any(issue.kind not in {FALL, UNRECONCILED, SERIES_BREAK} for issue in issues):
        parts = [portfolio_gap_sentence(issues, None if single_fund else fund_names),
                 ageing_sentence(issues) if single_fund else funds_ageing_sentence(issues, fund_names),
                 "Duration sem valor em meses com todo o saldo a vencer informado acima de 1.080 dias." if any(issue.kind == "prazos" for issue in issues) else "",
                 return_sentence(recent, funds=not single_fund),
                 "Séries sem base de PL têm retorno N/D." if any(issue.kind == "sem_pl" for issue in issues) else ""]
        base_rows.append({"Referência": "Dados do informe exibidos como N/D", "Conteúdo": " ".join(part for part in parts if part)
                          + " Valores informados nas notas."})
    if issues:
        all_document_sources.append("Valores informados à CVM, com o tratamento no slide:")
        all_document_sources.extend(issue_notes(issues, fund_names))
    sources_summary = []
    if documentary_references:
        numbers = [reference for reference in documentary_references if re.fullmatch(r"ID \d+", reference)]
        count = len(numbers) or len(documentary_references)
        cited = f"{count} documento{'s' if count > 1 else ''} do Fundos.NET" if numbers else f"{count} documento{'s' if count > 1 else ''}"
        sources_summary.append(cited + (f" (ID {', '.join(number[3:] for number in numbers)})" if 0 < len(numbers) <= 8 else ""))
        all_document_sources.extend(f"{reference}: {'; '.join(themes)}" for reference, themes in documentary_references.items())
    if documentary_themes_without_id:
        sources_summary.append("sem número do documento em " + ", ".join(dict.fromkeys(documentary_themes_without_id)))
    if sources_summary:
        base_rows.append({"Referência": "Fontes documentais", "Conteúdo": "; ".join(sources_summary)[:1].upper() + "; ".join(sources_summary)[1:] + ". Citações completas nas notas."})
    if ime_position_text:
        base_rows.append({"Referência": "Ativos no informe mensal", "Conteúdo": ime_position_text})
    methodology_parts = [row["Conteúdo"] for row in references if row["Referência"] in {"Metodologia do informe mensal", "Migração e safras"}]
    if methodology_parts:
        base_rows.append({"Referência": "Metodologia", "Conteúdo": methodology_parts[0] if len(methodology_parts) == 1 else
                          "Fórmulas e denominadores do informe mensal, da migração e das safras nas notas deste slide."})
    # Warnings name funds by legal name or CNPJ; the deck uses one name.
    aliases = sorted(((legal, canonical.get(key, legal)) for key, legal in legal_names.items()), key=lambda item: -len(item[0]))
    aliases += [(key, canonical.get(key) or short_fund_name(legal) or key) for key, legal in legal_names.items()]

    def public_names(text: str) -> str:
        for alias, name in aliases:
            if alias:
                text = re.sub(re.escape(alias), name, text, flags=re.IGNORECASE)
        return text

    def grouped_by_message(items: Iterable[str]) -> str:
        """'Fund: message' items become 'message: fund A, fund B'."""
        groups: dict[str, list[str]] = {}
        for item in items:
            entity, sep, message = item.partition(": ")
            key, who = (message.rstrip(". "), entity) if sep and len(entity) <= 80 else (item.rstrip(". "), "")
            groups.setdefault(key, [])
            if who and who not in groups[key]:
                groups[key].append(who)
        parts = []
        for message, who in groups.items():
            if not who:
                parts.append(message)
            elif len(who) <= 4:
                parts.append(f"{message}: {', '.join(who)}")
            else:
                parts.append(f"{message}: {len(who)} fundos (lista nas notas)")
        return "; ".join(parts) + "."

    for obj, label in ((monitor_outputs, "Monitoramento"), (research_outputs, "Migração e safras")):
        warnings_list = [public_names(str(w)).replace("cohorts", "safras").replace("base vazia para visão research", "sem base mensal") for w in getattr(obj, "warnings", ()) or ()]
        if warnings_list:
            all_document_sources.extend(f"Ressalva ({label}): {w}" for w in warnings_list)
            # The research table repeats what the monitor already says.
            shown = [w for w in warnings_list if "safras research" not in w]
        if warnings_list and shown:
            base_rows.append({"Referência": f"Ressalvas · {label}", "Conteúdo": grouped_by_message(shown)})
    # Base warnings (one record per fund and month) become one line per
    # warning, with the months compressed; the records stay in the notes.
    warnings_frame = _frame(getattr(outputs, "warnings_df", None))
    if not warnings_frame.empty and "warning" in warnings_frame:
        all_document_sources.append("Avisos da base: " + _raw_note(warnings_frame))
        by_warning: dict[str, dict[str, list[str]]] = {}
        for _, record in warnings_frame.iterrows():
            cnpj = _digits(record.get("cnpj", ""))
            if not cnpj or not cnpj.isdigit():
                if not single_fund and str(record.get("cnpj", "")).strip().casefold() == "consolidado":
                    who = "Consolidado"
                else:
                    continue  # a single fund's consolidated copy repeats the fund
            else:
                who = canonical.get(cnpj, public_names(str(record.get("scope_name") or cnpj)))
            for message in str(record.get("warning", "")).split(";"):
                message = message.strip().rstrip(".")
                if message:
                    by_warning.setdefault(message, {}).setdefault(who, []).append(_month(record.get("competencia")))
        for message, entities in by_warning.items():
            def months_text(months: list[str]) -> str:
                months = sorted(dict.fromkeys(months), key=_month_key)
                if len(months) <= 3:
                    return ", ".join(months)
                return f"{len(months)} competências, {months[0]}–{months[-1]}"
            if len(entities) <= 4:
                content = "; ".join(f"{who}: {months_text(months)}" for who, months in entities.items())
            else:
                content = f"{len(entities)} fundos; competências nas notas"
            base_rows.append({"Referência": f"Aviso da base · {message}", "Conteúdo": content + "."})
    repetitions = list(dict.fromkeys(coverage_notes))
    if repetitions:
        all_document_sources.append(f"Repetições e observações ({len(repetitions)}); séries iguais em fontes diferentes exibidas uma vez:")
        all_document_sources.extend(repetitions)
    portfolio_entities = {*canonical.values(), deck_entity}
    own = {entity: list(dict.fromkeys(items)) for entity, items in missing_fields.items() if entity in portfolio_entities}
    peers = {entity: list(dict.fromkeys(items)) for entity, items in missing_fields.items() if entity not in portfolio_entities}
    for entity, items in {**own, **peers}.items():
        all_document_sources.append(f"Não localizados · {entity}: " + "; ".join(items))
    if len(own) <= 6:
        for entity, items in own.items():
            # Grouped by theme: "Recebíveis: Tipo de fundo, Recebível; ..."
            grouped: dict[str, list[str]] = {}
            for item in items:
                theme, _, field = item.partition(": ")
                grouped.setdefault(theme if field else "", []).append(field or theme)
            content = "; ".join(f"{theme}: {', '.join(fields)}" if theme else ", ".join(fields) for theme, fields in grouped.items())
            base_rows.append({"Referência": f"Não localizados · {entity}", "Conteúdo": content + ("" if content.endswith(".") else ".")})
    else:
        # Many funds: one line by field, with the number of funds.
        counts: dict[str, int] = {}
        for items in own.values():
            for item in items:
                counts[item] = counts.get(item, 0) + 1
        content = "; ".join(f"{item} ({count})" for item, count in sorted(counts.items(), key=lambda pair: -pair[1]))
        base_rows.append({"Referência": f"Não localizados · {len(own)} fundos", "Conteúdo": f"{content}. Número de fundos entre parênteses; lista nas notas."})
    if without_data:
        names = [entry.split(" · CNPJ ")[0] for entry in without_data]
        all_document_sources.append("Fundos sem informe mensal no período: " + "; ".join(without_data))
        base_rows.append({"Referência": "Sem informe mensal",
                          "Conteúdo": (", ".join(names) if len(names) <= 6 else f"{len(names)} fundos; lista nas notas")
                          + f". Fora do consolidado e das comparações ({len(funds) - len(names)} de {len(funds)} fundos com dados)."})
    if annex_comparison is not None:
        base_rows.append({"Referência": SECTION_FUNDS, "Conteúdo": f"{len(fund_scopes)} fundos: uma linha por fundo (acima de {FUND_ANNEX_MAX_FUNDS} fundos); "
                          "séries mensais de cada fundo na página da carteira."})
    if perimeter:
        base_rows.append({"Referência": "Fundos com informe", "Conteúdo": perimeter + " Contagem mensal nas notas."})
        all_document_sources.extend(perimeter_counts)
    if registration_notice:
        base_rows.append({"Referência": "Perímetro e situação cadastral", "Conteúdo": registration_notice})
    for warning in export_warnings:
        if without_data and str(warning).startswith("Base mensal de FIDC com "):
            continue
        if "pacote comparativo não localizado" in str(warning):
            warning = "Sem matriz documental completa. As leituras disponíveis identificam o documento e a data."
        label = "Alcance da comparação" if str(warning).startswith("Comparação restrita a ") else "Parte indisponível"
        base_rows.append({"Referência": label, "Conteúdo": public_document_text(warning)})
    quality_rows, quality_notes = [], []
    for frame, origin in ((main_monthly, "Base mensal"), (main_monitor, "Monitoramento")):
        quality = _quality_block(frame, origin)
        if quality is None:
            continue
        quality_notes.extend(quality.notes)
        for _, row in quality.frame.iterrows():
            entry = {"Referência": f"Qualidade · {row['Indicador']}", "Conteúdo": f"{row['Estado por competência']} ({origin.lower()})."}
            if not any(existing["Referência"] == entry["Referência"] for existing in quality_rows):
                quality_rows.append(entry)
    reference_frame = pd.DataFrame([*context_rows, *base_rows, *quality_rows]).drop_duplicates(ignore_index=True)
    if "Referência" in reference_frame:
        # Rows that every deck repeats, or that the cover and the sheet
        # already show, stay in the notes of this slide.
        standing = reference_frame["Referência"].isin(_STANDING_REFERENCES | (_SINGLE_FUND_REFERENCES if single_fund and sheet_beside_snapshot else set()))
        if not standing.all():
            all_document_sources.extend(f"{row['Referência']}: {row['Conteúdo']}" for _, row in reference_frame[standing].iterrows())
            reference_frame = reference_frame[~standing].reset_index(drop=True)
    if "Conteúdo" in reference_frame:
        unavailable = reference_frame["Conteúdo"].map(lambda value: str(value).strip() == "N/D")
        all_document_sources.extend(f"{field} · N/D" for field in reference_frame.loc[unavailable, "Referência"])
        reference_frame = reference_frame[~unavailable]
    labels = set(reference_frame["Referência"]) if "Referência" in reference_frame else set()
    # What a reader must see is beside the number it qualifies. The query,
    # the sources and the record of the checks close the notes of the deck.
    if offers:
        value = _format_brl_compact(sum(Decimal(r["amount"]) for r in offers))
        remarks.append(("Ofertas públicas (CVM)", f"{len(offers)} {'primária encerrada' if len(offers) == 1 else 'primárias encerradas'}"
                        f" com valor registrado de {value}. A captação efetiva pode diferir"))
    remarks.extend((row["Referência"], row["Conteúdo"]) for _, row in reference_frame.iterrows() if row["Referência"] in _VISIBLE_REFERENCES
                   and not (row["Referência"] == "Parte indisponível" and "Sem informe mensal" in labels))
    if any(isinstance(b, TableBlock) and b.title.startswith("Ofertas") for page in documentary_slides if page for b in page.blocks):
        remarks = [item for item in remarks if item[0] != "Ofertas públicas (CVM)"]
    reference_notes = (SECTION_COVERAGE + ":", *(f"{row['Referência']}: {row['Conteúdo']}" for _, row in reference_frame.iterrows()),
                       *fund_list, *(f"{r['Referência']}: {r['Conteúdo']}" for r in references),
                       *dict.fromkeys(all_document_sources), *quality_notes)
    if remarks:
        home = next((i for i, page in enumerate(documentary_slides) if single_fund and page is not None and any(
            isinstance(b, TableBlock) and b.title == TERMS_TITLE and len(b.frame.columns) == 2 for b in page.blocks)), None)
        if home is not None:
            page = documentary_slides[home]
            documentary_slides[home] = replace(page, blocks=tuple(
                replace(b, frame=pd.concat([b.frame, pd.DataFrame(remarks, columns=b.frame.columns)], ignore_index=True).astype(object))
                if isinstance(b, TableBlock) and b.title == TERMS_TITLE else b for b in page.blocks))
        elif (home := next((i for i, page in enumerate(documentary_slides) if page is not None and any(
                isinstance(b, TableBlock) and b.title == TERMS_TITLE for b in page.blocks)), None)) is not None:
            page = documentary_slides[home]
            # Keep issuance volumes and registered offers together. On baskets
            # their combined text competes with the regulatory qualifications.
            # Put them with the capital structure and preserve both sources.
            structure = next((i for i, p in enumerate(analysis) if p and p.title == "Estrutura"), None)
            issuance_labels = {"Emissões documentadas", "Mercado secundário"}
            market = {*issuance_labels, "Ofertas públicas (CVM)"}
            if structure is not None and any(k in issuance_labels for k, _ in remarks):
                target = analysis[structure]
                said = " ".join(f"{text}." if k in issuance_labels else f"{k}: {text.rstrip('.')}."
                                for k, text in remarks if k in market)
                analysis[structure] = replace(target, reading=(*target.reading, said),
                    source=target.source + " · Fundos.NET/B3 · emissões e ofertas",
                    notes=(*target.notes, *sheet_notes))
                remarks = [(k, text) for k, text in remarks if k not in market]
            if remarks:
                said = " ".join(f"{label}: {text.rstrip('.')}." for label, text in remarks)
                documentary_slides[home] = replace(page, reading=(*page.reading, said))
        else:
            documentary_slides.append(slide("Observações", deck_entity, (TableBlock("Observações", pd.DataFrame(remarks, columns=["Tema", "Conteúdo"]), compact=True),),
                                            source="CVM / Fundos.NET", section=SECTION_DOCUMENTS))

    if include_conclusions:
        blocks, summary = _synthesis(visual_scopes)
        head.append(slide("Síntese", deck_entity, blocks, reading=(summary,), caveat=(perimeter,),
                          notes=(*perimeter_counts, "Os extremos consideram os meses com base válida para cada indicador. "
                                 "Os empates consideram a precisão exibida. As variações constam do Snapshot.")))

    # Analysis first (themes, then fund by fund); the material read on demand
    # (series, documents, references) closes the deck, in that order.
    ordered = [_with_legend(page) for page in (*head, *analysis, *fund_annex, *appendix_tables, *supplementary, *documentary_slides) if page is not None]
    if ordered:
        # A sheet or a matrix left out of the slides keeps its record here.
        carried = {note for page in ordered for note in page.notes}
        reference_notes = (*reference_notes, *(note for note in (*sheet_notes, *clause_notes, *matrix_notes) if note not in carried))
        ordered[-1] = replace(ordered[-1], notes=tuple(dict.fromkeys((*ordered[-1].notes, *reference_notes))))
    metadata = (f"{len(funds)} fundo{'s' if len(funds) != 1 else ''} · {period}",
                f"Período solicitado: {requested_period_label or period}",
                "Consulta: " + now.astimezone(ZoneInfo("America/Sao_Paulo")).strftime("%d/%m/%Y %H:%M"))
    subject = f"{len(funds)} fundos" if len(funds) > 1 else "Análise da carteira"
    return DeckSpec(portfolio_name, f"{subject} · {period}", metadata, tuple(ordered))


__all__ = ["TableBlock", "ChartSeries", "ChartBlock", "TextBlock", "SlideSpec", "DeckSpec", "THEMES",
           "TABLE_PLACEMENTS", "build_portfolio_deck_spec"]
