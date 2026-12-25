from io import BytesIO

from openpyxl import load_workbook
from pptx import Presentation

from scripts.build_deep_dive_package import get_portfolio_by_id
from services.fidc_analytical_slide import (
    _minimum_subordination_criterion,
    build_fidc_analytical_pptx_bytes,
    build_fidc_analytical_xlsx_bytes,
    build_slide_data,
)


def _portfolio():
    portfolio = get_portfolio_by_id("meutudo_ago26_202608")
    assert portfolio is not None
    return portfolio


def test_meutudo_portfolio_has_expected_scope_and_class_substitution():
    portfolio = _portfolio()
    cnpjs = [fund.cnpj for fund in portfolio.funds]
    assert len(cnpjs) == 10
    assert "63953620000165" in cnpjs
    assert "63953619000130" not in cnpjs


def test_slide_data_reconciles_latest_snapshot_and_rdb_evidence():
    data = build_slide_data(_portfolio().funds)
    assert len(data) == 10
    # The public monthly snapshot advances independently of the June dossier.
    from services.fidc_analytical_slide import _vehicle_monthly_rows
    source = _vehicle_monthly_rows({item.cnpj for item in data})
    latest = source.groupby("_cnpj")["_date"].max()
    assert set(latest.index) == {item.cnpj for item in data}
    for item in data:
        observed = latest.loc[item.cnpj]
        assert observed.strftime("%Y-%m") >= "2026-06"
        assert item.competence == observed.strftime("%m/%Y")
        row = source[source["_cnpj"].eq(item.cnpj) & source["_date"].eq(observed)].iloc[-1]
        assert abs(item.pl_mm * 1e6 - float(row.pl)) < .01
    explicit = next(item for item in data if item.cnpj == "54464892000100")
    assert explicit.rdb_status == "Explícito"
    assert "RDB Parati" in explicit.rdb_finding
    for item in data:
        if item.senior_pct_pl is not None and item.subordinated_pct_pl is not None:
            assert abs(item.senior_pct_pl + item.subordinated_pct_pl - 1) < 0.01


def test_outputs_are_native_and_auditable():
    portfolio = _portfolio()
    pptx = build_fidc_analytical_pptx_bytes(portfolio.funds, portfolio_name=portfolio.name)
    prs = Presentation(BytesIO(pptx))
    assert len(prs.slides) >= 11
    assert sum(shape.has_table for slide in prs.slides for shape in slide.shapes) >= 11
    assert all(not (shape.left < 0 or shape.top < 0 or shape.left + shape.width > prs.slide_width or shape.top + shape.height > prs.slide_height) for slide in prs.slides for shape in slide.shapes)

    xlsx = build_fidc_analytical_xlsx_bytes(portfolio.funds, portfolio_name=portfolio.name)
    wb = load_workbook(BytesIO(xlsx), data_only=False)
    assert wb.sheetnames == ["Snapshot", "Emissões", "RDB", "Validações", "Metodologia"]
    assert len(wb["Snapshot"].tables) == 1
    assert len(wb["RDB"].tables) == 1


def test_minimum_subordination_comes_from_the_criterion_named_for_it():
    # IOX Real: "Prazo dos créditos e carência" mentions subordinated quotas
    # in its rule and comes first; it is not the minimum subordination.
    import pandas as pd

    criteria = pd.DataFrame([
        {"Critério": "Prazo dos créditos e carência", "Chave": "prazo", "Limite/regra": "Verificação por amostragem; cotas subordinadas absorvem perdas."},
        {"Critério": "Subordinação mínima", "Chave": "subordinacao_minima", "Limite/regra": "Sênior: 30% (mez.+jr.)/PL"},
    ])
    assert _minimum_subordination_criterion(criteria)["Limite/regra"] == "Sênior: 30% (mez.+jr.)/PL"
    assert _minimum_subordination_criterion(criteria.iloc[:1]) is None


def test_vehicle_rows_reads_only_requested_cnpjs_and_keeps_latest(tmp_path, monkeypatch):
    import pandas as pd
    from types import SimpleNamespace
    from services import fidc_analytical_slide as analytical

    path = tmp_path / "vehicle_monthly.csv.gz"
    pd.DataFrame({
        "competencia": ["2026-05", "2026-06", "2026-06", "2026-04"],
        "cnpj": [1234567000189, 1234567000189, 99999999000199, 1234567000189],
        "denominacao": ["FIDC A", "FIDC A", "FIDC B", "FIDC A"],
        "pl": [100.0, 200.0, 300.0, 50.0],
        "carteira_dc": [80.0, 150.0, 1.0, 40.0],
        "vl_cotas_subordinadas": [20.0, 50.0, 1.0, 10.0],
        "coluna_nao_usada": ["x", "y", "z", "w"],
    }).to_csv(path, index=False, compression="gzip")
    monkeypatch.setattr(analytical, "VEHICLE_MONTHLY", path)
    monkeypatch.setattr(analytical, "_VEHICLE_CHUNK_ROWS", 2)

    rows = analytical._vehicle_monthly_rows({"01234567000189"})
    assert set(rows["_cnpj"]) == {"01234567000189"}
    assert "coluna_nao_usada" not in rows.columns
    assert rows["pl"].tolist() == [100.0, 200.0, 50.0]

    [data] = analytical.build_slide_data([SimpleNamespace(cnpj="01.234.567/0001-89", display_name="")])
    assert data.competence == "06/2026"
    assert data.pl_mm == 200.0 / 1_000_000
    assert data.subordinated_pct_pl == 0.25


def test_latest_position_cache_respects_file_replacement_and_historical_cuts(tmp_path, monkeypatch):
    from datetime import date
    import pandas as pd
    from types import SimpleNamespace
    from services import fidc_analytical_slide as analytical

    path = tmp_path / "vehicle_monthly.csv.gz"
    rows = pd.DataFrame({"competencia": ["2026-06", "2026-05", "2026-07", "2026-06", "invalid"],
                         "cnpj": ["01123456000189"] * 5, "pl": [100, 80, 150, 120, 250]})
    rows.to_csv(path, index=False)
    monkeypatch.setattr(analytical, "VEHICLE_MONTHLY", path)
    monkeypatch.setattr(analytical, "_VEHICLE_CHUNK_ROWS", 2)
    funds = [SimpleNamespace(cnpj="01.123.456/0001-89", display_name="Teste")]
    latest, = analytical.build_slide_data(funds)
    assert latest.pl_mm == 150 / 1e6
    previous, = analytical.build_slide_data(funds, through=date(2026, 6, 1))
    assert previous.pl_mm == 120 / 1e6
    assert analytical.build_slide_data(funds, through=date(2026, 4, 1))[0].pl_mm is None
    replacement = tmp_path / "new.csv.gz"
    rows.iloc[[1]].to_csv(replacement, index=False)
    replacement.replace(path)
    assert analytical.build_slide_data(funds)[0].pl_mm == 80 / 1e6
