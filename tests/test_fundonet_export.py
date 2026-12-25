from __future__ import annotations

import csv
from pathlib import Path

import pandas as pd

from services.fundonet_export import WIDE_META_COLUMNS, append_dataframe_to_csv, build_wide_csv_from_period_csvs


def _periodo(path: Path, linhas: list[tuple[str, str, object, int]]) -> Path:
    frame = pd.DataFrame(
        [
            {
                "bloco": "PATRLIQ",
                "sub_bloco": "",
                "tag": tag,
                "tag_path": f"DOC_ARQ/{tag}",
                "descricao": descricao,
                "valor_excel": valor,
                "ordem_xml": ordem,
            }
            for tag, descricao, valor, ordem in linhas
        ]
    )
    append_dataframe_to_csv(frame, path)
    return path


def test_tabela_completa_ordena_preenche_e_preserva_textos(tmp_path: Path) -> None:
    caminhos = {
        "01/2026": _periodo(
            tmp_path / "jan.csv",
            [("B", 'Com "aspas", vírgula\ne quebra', "007", 2), ("C", "Só em janeiro", 1234.5, 3)],
        ),
        "02/2026": _periodo(
            tmp_path / "fev.csv",
            [("A", "Só em fevereiro", 0.0, 1), ("B", 'Com "aspas", vírgula\ne quebra', "NA", 2), ("B", 'Com "aspas", vírgula\ne quebra', "repetido", 5)],
        ),
        "03/2026": tmp_path / "ausente.csv",
    }
    destino = tmp_path / "wide.csv"

    total = build_wide_csv_from_period_csvs(caminhos, ["03/2026", "02/2026", "01/2026"], destino)

    with destino.open(encoding="utf-8", newline="") as fp:
        linhas = list(csv.reader(fp))
    assert total == 3
    assert linhas[0] == [*WIDE_META_COLUMNS, "03/2026", "02/2026", "01/2026"]
    assert [linha[2] for linha in linhas[1:]] == ["A", "B", "C"]
    assert linhas[2][4] == 'Com "aspas", vírgula\ne quebra'
    assert [linha[5:] for linha in linhas[1:]] == [["", "0.0", ""], ["", "NA", "007"], ["", "", "1234.5"]]


def test_tabela_completa_usa_a_menor_ordem_entre_competencias(tmp_path: Path) -> None:
    caminhos = {
        "01/2026": _periodo(tmp_path / "jan.csv", [("A", "a", 1.0, 1), ("B", "b", 2.0, 9)]),
        "02/2026": _periodo(tmp_path / "fev.csv", [("B", "b", 3.0, 0)]),
    }
    destino = tmp_path / "wide.csv"

    build_wide_csv_from_period_csvs(caminhos, ["02/2026", "01/2026"], destino)

    assert pd.read_csv(destino)["tag"].tolist() == ["B", "A"]
