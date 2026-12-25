from __future__ import annotations

import csv
from io import BytesIO
from operator import itemgetter
from pathlib import Path
import re
from typing import Iterator, Sequence

from openpyxl import Workbook
import pandas as pd


WIDE_META_COLUMNS = [
    "bloco",
    "sub_bloco",
    "tag",
    "tag_path",
    "descricao",
]

_ILLEGAL_EXCEL_CHARS_RE = re.compile(r"[\x00-\x08\x0B-\x0C\x0E-\x1F]")
_NUMERIC_CELL_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def append_dataframe_to_csv(
    df: pd.DataFrame,
    path: Path,
    *,
    columns: Sequence[str] | None = None,
) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered_columns = list(columns or df.columns.tolist())
    if not ordered_columns:
        raise ValueError("columns must not be empty when appending a dataframe to CSV")

    if df.empty:
        if not path.exists():
            pd.DataFrame(columns=ordered_columns).to_csv(path, index=False)
        return 0

    normalized_df = df.reindex(columns=ordered_columns)
    normalized_df.to_csv(path, mode="a", index=False, header=not path.exists())
    return int(len(normalized_df))


def build_wide_csv_from_period_csvs(
    period_scalar_paths: dict[str, Path],
    competencias_ordenadas: list[str],
    output_path: Path,
) -> int:
    """Monta a Tabela Completa: uma linha por campo e uma coluna por competência.

    Os textos dos CSVs mensais são copiados sem conversão. Cada campo fica na menor
    ordem em que apareceu no XML; repetido na mesma competência, vale o primeiro valor.
    """
    menor_ordem: dict[tuple[str, ...], int] = {}
    valores_por_competencia: dict[str, dict[tuple[str, ...], str]] = {}
    for competencia, csv_path in period_scalar_paths.items():
        valores = valores_por_competencia.setdefault(competencia, {})
        if not csv_path.exists():
            continue
        for chave, ordem, valor in _iter_period_rows(csv_path):
            ordem_atual = menor_ordem.get(chave)
            if ordem_atual is None or ordem < ordem_atual:
                menor_ordem[chave] = ordem
            valores.setdefault(chave, valor)

    def _posicao(chave: tuple[str, ...]) -> tuple[int, str, str, str]:
        bloco, sub_bloco, _tag, tag_path, _descricao = chave
        return menor_ordem[chave], bloco, sub_bloco, tag_path

    colunas = [valores_por_competencia.get(competencia, {}) for competencia in competencias_ordenadas]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as fp:
        writer = csv.writer(fp)
        writer.writerow(WIDE_META_COLUMNS + competencias_ordenadas)
        for chave in sorted(menor_ordem, key=_posicao):
            writer.writerow([*chave, *(valores.get(chave, "") for valores in colunas)])
    return len(menor_ordem)


def build_excel_from_csvs(
    *,
    wide_csv_path: Path,
    listas_csv_path: Path,
    docs_csv_path: Path,
    audit_csv_path: Path,
    output_path: Path,
) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    workbook = Workbook(write_only=True)
    _append_csv_sheet(workbook, "informes_campos", wide_csv_path)
    _append_csv_sheet(workbook, "estruturas_lista", listas_csv_path)
    _append_csv_sheet(workbook, "documentos", docs_csv_path)
    _append_csv_sheet(workbook, "auditoria", audit_csv_path)
    workbook.save(output_path)


def build_wide_dataset(contas_df: pd.DataFrame, competencias_ordenadas: list[str]) -> pd.DataFrame:
    if contas_df.empty:
        return pd.DataFrame(columns=WIDE_META_COLUMNS)

    base = contas_df.copy()
    ordem_por_caminho = (
        base.groupby("tag_path", dropna=False)["ordem_xml"].min().rename("ordem_hierarquica").reset_index()
    )

    pivot = (
        base.pivot_table(
            index=WIDE_META_COLUMNS,
            columns="competencia",
            values="valor_excel",
            aggfunc="first",
            dropna=False,
        )
        .reset_index()
        .merge(ordem_por_caminho, on="tag_path", how="left")
        .sort_values(["ordem_hierarquica", "bloco", "sub_bloco", "tag_path"], kind="stable")
    )

    for competencia in competencias_ordenadas:
        if competencia not in pivot.columns:
            pivot[competencia] = pd.NA

    ordered_columns = WIDE_META_COLUMNS + competencias_ordenadas
    return pivot[ordered_columns]


def build_excel_bytes(
    wide_df: pd.DataFrame,
    listas_df: pd.DataFrame,
    docs_df: pd.DataFrame,
    audit_df: pd.DataFrame,
) -> bytes:
    def _sanitize_for_excel(df: pd.DataFrame) -> pd.DataFrame:
        if df.empty:
            return df
        safe_df = df.copy()
        object_columns = safe_df.select_dtypes(include=["object", "string"]).columns
        for column in object_columns:
            safe_df[column] = safe_df[column].map(
                lambda value: _ILLEGAL_EXCEL_CHARS_RE.sub("", value) if isinstance(value, str) else value
            )
        return safe_df

    safe_wide_df = _sanitize_for_excel(wide_df)
    safe_listas_df = _sanitize_for_excel(listas_df)
    safe_docs_df = _sanitize_for_excel(docs_df)
    safe_audit_df = _sanitize_for_excel(audit_df)

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        safe_wide_df.to_excel(writer, sheet_name="informes_campos", index=False)
        safe_listas_df.to_excel(writer, sheet_name="estruturas_lista", index=False)
        safe_docs_df.to_excel(writer, sheet_name="documentos", index=False)
        safe_audit_df.to_excel(writer, sheet_name="auditoria", index=False)
    return output.getvalue()


def _iter_period_rows(csv_path: Path) -> Iterator[tuple[tuple[str, ...], int, str]]:
    with csv_path.open("r", encoding="utf-8", newline="") as fp:
        reader = csv.reader(fp)
        header = next(reader)
        chave_de = itemgetter(*(header.index(column) for column in WIDE_META_COLUMNS))
        ordem_idx = header.index("ordem_xml")
        valor_idx = header.index("valor_excel")
        for row in reader:
            yield chave_de(row), int(row[ordem_idx]), row[valor_idx]


def _append_csv_sheet(workbook: Workbook, sheet_name: str, csv_path: Path) -> None:
    worksheet = workbook.create_sheet(title=sheet_name)
    with csv_path.open("r", encoding="utf-8", newline="") as fp:
        reader = csv.reader(fp)
        for row in reader:
            worksheet.append([_sanitize_excel_cell(value) for value in row])


def _sanitize_excel_cell(value: str) -> object:
    if value is None:
        return None
    cleaned = _ILLEGAL_EXCEL_CHARS_RE.sub("", value)
    if cleaned == "":
        return None
    if _NUMERIC_CELL_RE.fullmatch(cleaned):
        if "." in cleaned:
            try:
                return float(cleaned)
            except ValueError:
                return cleaned
        try:
            return int(cleaned)
        except ValueError:
            return cleaned
    return cleaned
