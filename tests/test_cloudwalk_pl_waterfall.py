from __future__ import annotations

from datetime import date
from io import BytesIO
import json
from pathlib import Path
from zipfile import ZipFile

import pandas as pd
import pytest

from services.cloudwalk_pl_waterfall import _EVENT_BASE_PATH, _event_sum, _period_event_history, build_cloudwalk_pl_waterfall
from services.fundonet_dashboard import _build_event_history, _extract_competencias


ROOT = Path(__file__).resolve().parents[1]
IME_PACKAGES = sorted((ROOT / "data/ime_cache/fundonet-ime").glob("*.zip"))


def _rows(history: pd.DataFrame) -> list[tuple[str, str, str, float]]:
    if history.empty:
        return []
    values = pd.to_numeric(history["valor_total"]).fillna(0.0).astype(float)
    return list(zip(history["competencia"], history["event_type"], history["class_label"], values))


def _period(wide_df: pd.DataFrame, listas_df: pd.DataFrame, competencias: list[str]) -> list[tuple[str, str, str, float]]:
    return _rows(_period_event_history(wide_df=wide_df, listas_df=listas_df, competencias=competencias))


def _reference(wide_df: pd.DataFrame, listas_df: pd.DataFrame, competencias: list[str]) -> list[tuple[str, str, str, float]]:
    """Histórico inteiro do dashboard, cortado depois."""

    history = _build_event_history(
        wide_lookup=wide_df.set_index("tag_path"),
        listas_df=listas_df,
        competencias=_extract_competencias(wide_df),
    )
    return [row for row in _rows(history) if row[0] in competencias]


def _wide(rows: dict[str, list[object]], competencias: list[str]) -> pd.DataFrame:
    return pd.DataFrame(
        [[f"{_EVENT_BASE_PATH}{path}", *values] for path, values in rows.items()],
        columns=["tag_path", *competencias],
        dtype="object",
    )


def _listas(rows: list[tuple[str, str, str, str, object]]) -> pd.DataFrame:
    return pd.DataFrame(
        [(comp, f"{_EVENT_BASE_PATH}{block}", index, tag, value) for comp, block, index, tag, value in rows],
        columns=["competencia", "list_group_path", "list_index", "tag", "valor_excel"],
        dtype="object",
    )


def test_events_match_dashboard_history_on_every_shipped_package() -> None:
    assert IME_PACKAGES
    events = 0
    for package in IME_PACKAGES:
        with ZipFile(package) as archive:
            files = json.loads(archive.read("manifest.json"))["files"]
            wide_df = pd.read_csv(BytesIO(archive.read(files["wide_csv_path"])), dtype="object")
            listas_df = pd.read_csv(BytesIO(archive.read(files["listas_csv_path"])), dtype="object")
        competencias = _extract_competencias(wide_df)
        expected = _reference(wide_df, listas_df, competencias)
        assert _period(wide_df, listas_df, competencias) == expected, package.name
        # Um recorte de meses devolve o mesmo que recortar o histórico inteiro.
        recent = competencias[len(competencias) // 2 :]
        assert _period(wide_df, listas_df, recent) == [row for row in expected if row[0] in recent], package.name
        events += len(expected)
    assert events > 100


@pytest.mark.parametrize("last_value", ["0", "7"])
def test_repeated_series_keeps_the_last_record_like_the_dashboard(last_value: str) -> None:
    competencias = ["01/2026", "02/2026"]
    wide_df = _wide(
        {
            "CAPT_MES/CLASSE_SUBORD/TIPO": ["Subordinada 1", "Subordinada 1"],
            "CAPT_MES/CLASSE_SUBORD/SERIE": ["Série 1", "Série 1"],
            "CAPT_MES/CLASSE_SUBORD/VL_TOTAL": ["10", "20"],
            "CAPT_MES/CLASSE_SUBORD/QT_COTAS": ["1", "x"],
            "AMORT/CLASSE_SENIOR/SERIE": ["Série 2", None],
            "AMORT/CLASSE_SENIOR/VL_COTA": ["3", None],
        },
        competencias,
    )
    listas_df = _listas(
        [
            ("01/2026", "CAPT_MES/CLASSE_SUBORD", "1", "TIPO", "Subordinada 1"),
            ("01/2026", "CAPT_MES/CLASSE_SUBORD", "1", "SERIE", "Série 1"),
            ("01/2026", "CAPT_MES/CLASSE_SUBORD", "1", "VL_TOTAL", last_value),
            ("01/2026", "CAPT_MES/CLASSE_SUBORD", "2", "TIPO", "Mezanino 1"),
            ("01/2026", "CAPT_MES/CLASSE_SUBORD", "2", "VL_TOTAL", "5"),
            ("02/2026", "RESG_MES/CLASSE_SENIOR", "1", "VL_TOTAL", None),
            ("02/2026", "RESG_MES/CLASSE_SENIOR", "1", "QT_COTAS", "4"),
            ("02/2026", "RESG_SOLIC/CLASSE_SENIOR", "1", "QT_COTAS", "9"),
        ]
    )

    events = _period(wide_df, listas_df, competencias)

    assert events == _reference(wide_df, listas_df, competencias)
    january = {(event_type, value) for competencia, event_type, _, value in events if competencia == "01/2026"}
    assert ("emissao", 10.0) not in january
    assert (("emissao", 7.0) in january) is (last_value == "7")
    assert ("02/2026", "resgate", "Sênior · item 1", 0.0) in events


def test_event_without_reported_total_counts_as_zero() -> None:
    wide_df = _wide({"CAPT_MES/CLASSE_SENIOR/SERIE": [None]}, ["01/2026"])
    listas_df = _listas([("01/2026", "RESG_MES/CLASSE_SENIOR", "1", "QT_COTAS", "4")])
    events = _period_event_history(wide_df=wide_df, listas_df=listas_df, competencias=["01/2026"])
    assert len(events) == 1
    assert _event_sum(events, "resgate") == 0.0


def test_no_events_or_competencias_returns_nothing() -> None:
    wide_df = _wide({"CAPT_MES/CLASSE_SENIOR/VL_TOTAL": ["0"]}, ["01/2026"])
    assert _period(wide_df, pd.DataFrame(), ["01/2026"]) == []
    assert _period(wide_df, pd.DataFrame(), []) == []


def test_waterfall_materializes_portable_package_and_ignores_other_funds(tmp_path: Path) -> None:
    portable = ROOT / "data/ime_cache/fundonet-ime"
    row = json.loads((portable / "index.json").read_text(encoding="utf-8"))[0]
    waterfall = build_cloudwalk_pl_waterfall(
        [row["cnpj_fundo"], "00000000000191"],
        end_date=date(2026, 12, 31),
        cache_root=tmp_path,
        portable_cache_root=portable,
    )
    status = dict(zip(waterfall.by_fund_df["cnpj"], waterfall.by_fund_df["status"]))
    assert status[row["cnpj_fundo"]] == "ok"
    assert status["00000000000191"] == "Sem IME em cache."
