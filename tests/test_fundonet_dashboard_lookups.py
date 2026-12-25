from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from services.fundonet_dashboard import _get_wide_series, _latest_path_value, _to_numeric
from services.fundonet_portfolio_dashboard import _aggregate_scalar_history, _aggregate_status_long_history


@pytest.mark.parametrize(
    "value",
    [
        "0", "0.0", "-0", "-1.5", "+2", " 3 ", "007", "1e3", "1,5", ".5", "5.", "", "nan", "<NA>", "abc", "inf", "True",
        "123456789012.34", "999999999999999", "0.1234567890123456789", "12345678901234567890", "١٢",
        None, pd.NA, float("nan"), float("inf"), 1.25, np.float64(2.5), 3, np.int64(4), True,
    ],
)
def test_to_numeric_equivale_ao_pandas(value: object) -> None:
    parsed = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    expected = None if pd.isna(parsed) else float(parsed)

    result = _to_numeric(value)

    assert repr(result) == repr(expected)
    assert result is None or type(result) is float


@pytest.mark.parametrize("ordem", [["A", "A", "B"], ["A", "B", "A"]])
def test_campo_repetido_na_tabela_usa_a_primeira_linha(ordem: list[str]) -> None:
    wide = pd.DataFrame({"tag_path": ordem, "01/2026": ["1.5", "0", "x"]}).set_index("tag_path", drop=False)

    assert _latest_path_value(wide, "01/2026", "A") == (1.5, "reported_value")
    assert _get_wide_series(wide, ["01/2026", "02/2026"], "A").tolist() == ["1.5", pd.NA]


def test_estado_do_campo_distingue_ausente_vazio_zero_e_texto() -> None:
    wide = pd.DataFrame({"tag_path": list("ABCD"), "01/2026": ["", "0.0", "texto", "2"]}).set_index("tag_path", drop=False)

    assert _latest_path_value(wide, "01/2026", "Z") == (None, "missing_field")
    assert _latest_path_value(wide, "02/2026", "D") == (None, "not_reported")
    assert _latest_path_value(wide, "01/2026", "A") == (None, "not_reported")
    assert _latest_path_value(wide, "01/2026", "B") == (0.0, "reported_zero")
    assert _latest_path_value(wide, "01/2026", "C") == (None, "not_numeric")


def test_agregados_exigem_todos_os_fundos_e_usam_a_ultima_linha_repetida() -> None:
    def fundo(valor_fev: float, status_fev: str) -> SimpleNamespace:
        return SimpleNamespace(
            pl=pd.DataFrame({"competencia": ["01/2026", "01/2026", "02/2026"], "pl": [9.0, 1.0, valor_fev]}),
            aging=pd.DataFrame(
                {
                    "competencia": ["01/2026", "01/2026", "02/2026"],
                    "faixa": ["Até 30"] * 3,
                    "valor": [9.0, 1.0, valor_fev],
                    "source_status": ["reported_value", "reported_value", status_fev],
                }
            ),
        )

    dashboards = {"1": ("Fundo 1", fundo(2.0, "reported_value")), "2": ("Fundo 2", fundo(float("nan"), "not_reported"))}
    comum = {"dashboards_by_cnpj": dashboards, "competencias": ["01/2026", "02/2026"], "block_id": "b", "block_label": "B"}
    cobertura: list[dict[str, object]] = []

    escalar = _aggregate_scalar_history(**comum, attr_name="pl", value_columns=["pl", "ausente"], coverage_rows=[])
    longo = _aggregate_status_long_history(
        **comum, attr_name="aging", key_columns=["faixa"], coverage_rows=cobertura, order_lookup={"Até 30": 1}
    )

    assert escalar["pl"].tolist() == [2.0, pd.NA]
    assert escalar["ausente"].isna().all()
    assert longo["valor"].tolist() == [2.0, pd.NA]
    assert longo["source_status"].tolist() == ["reported_value", "not_available"]
    assert [linha["missing_funds"] for linha in cobertura] == ["", "Fundo 2"]
