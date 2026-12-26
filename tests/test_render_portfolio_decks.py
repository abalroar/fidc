"""The standalone batch must be deterministic, safe to repeat and honest about failures."""
from datetime import date
import hashlib
import json
from types import SimpleNamespace

import pandas as pd
import pytest

from scripts import render_portfolio_decks as batch
from services.ime_period import display_month_count_for_period
from services.portfolio_store import PortfolioRecord


def _fund(ident, name="Fundo A", key="11111111000100"):
    return {"name": name, "id": ident, "funds": [{"cnpj": key}]}


@pytest.fixture
def cli(tmp_path, monkeypatch):
    for name in ("CACHE", "FETCH_ONLY", "MONTHS", "PLACEMENT", "PORTFOLIOS"):
        monkeypatch.delenv(name, raising=False)
    catalog, out = tmp_path / "portfolios.json", tmp_path / "ppt"
    catalog.write_text(json.dumps({"portfolios": [_fund("1"), _fund("2"), _fund("b", "Fundo B")]}))
    return out, ["render", str(out), "--portfolios", str(catalog), "--through", "2026-11"]


def _stub(record, *_):
    frame = pd.DataFrame({"competencia": ["10/2026"]})
    return SimpleNamespace(outputs=SimpleNamespace(fund_monthly={record.funds[0].cnpj: frame},
                                                  metadata={"display_period_months": ["2026-10-01"]}))


def test_duplicate_names_and_punctuation_have_stable_portable_tokens():
    records = [_fund("1"), _fund("../id"), _fund("3", "Fundo/A"), _fund("4", "..." + "/" * 5),
               _fund("5", "Fundo A"), _fund("6", "Fúndo"), _fund("7", "Fu\u0301ndo")]
    result = batch._tokens(records)
    assert result == batch._tokens(list(reversed(records)))
    assert len(set(result.values())) == len(records)
    assert all("/" not in token and "." not in token and token for token in result.values())
    with pytest.raises(ValueError):
        batch._tokens([records[0], records[0]])
    with pytest.raises(ValueError):
        batch._tokens([_fund("")])


def test_batch_failures_are_isolated_and_index_only_successful_files(cli, monkeypatch):
    out, argv = cli
    monkeypatch.setattr(batch, "_analysis", _stub)

    def generate(*, selected_portfolio, **kwargs):
        if selected_portfolio.id == "2":
            raise ValueError("falha de exemplo")
        return SimpleNamespace(data=selected_portfolio.id.encode(), warnings=["alerta"])

    monkeypatch.setattr(batch.pp, "_prepare_complete_portfolio_pptx", generate)
    assert batch.main([*argv, "--all"]) == 1
    manifest = json.loads((out / "manifest.json").read_bytes())
    assert manifest["display_months"] == 13
    rows = manifest["portfolios"]
    assert [x["id"] for x in rows] == ["1", "2", "b"]
    assert [x["status"] for x in rows] == ["ok", "error", "ok"]
    assert "file" not in rows[1] and "falha de exemplo" in rows[1]["error"]
    assert not list(out.glob("*.pkl"))
    for x in (rows[0], rows[2]):
        data = (out / x["file"]).read_bytes()
        assert data.decode() == x["id"] and hashlib.sha256(data).hexdigest() == x["sha256"]
        assert x["warnings"] == ["Última competência de FIDC em 2026-10.", "alerta"]
    assert batch.main([*argv, "Fundo A"]) == 1
    assert len(json.loads((out / "manifest.json").read_bytes())["portfolios"]) == 2
    assert batch.main([*argv, "1"]) == 0
    assert json.loads((out / "manifest.json").read_bytes())["portfolios"][0]["file"] == rows[0]["file"]


def test_loader_requires_trusted_cache_and_keeps_analysis_outside_export(cli, tmp_path, monkeypatch):
    out, argv = cli
    monkeypatch.setattr(batch, "_analysis", _stub)
    for flags in (["--fetch-only", "1"], ["--cache", str(out / "cache"), "1"], ["--all", "1"],
                  ["--jobs", "0", "--all"], ["missing"]):
        with pytest.raises(SystemExit):
            batch.main([*argv, *flags])
    cache = tmp_path / "cache"
    assert batch.main([*argv, "--cache", str(cache), "--fetch-only", "1"]) == 0
    assert len(list(cache.glob("*.analysis.pkl"))) == 1
    assert not list(out.glob("*.pkl")) and not list(out.glob("*.pptx"))
    assert json.loads((out / "fetch.json").read_bytes())["portfolios"][0]["status"] == "loaded"


def test_cache_distinguishes_selection_period_and_date():
    end = date(2026, 11, 1)

    def key(ident="1", name="Fundo A", cnpj="11111111000100", size=12, day="2026-12-25", display=13):
        return batch._cache_key(PortfolioRecord.from_dict(_fund(ident, name, cnpj)),
                                batch._period(end, size), display, day)
    assert len({key(), key(ident="2"), key(cnpj="22222222000101"), key(name="A"), key(size=24),
                key(day="2026-12-26"), key(display=12)}) == 7


def test_explicit_period_takes_precedence_over_legacy_months(monkeypatch):
    end = date(2026, 11, 1)
    monkeypatch.setenv("MONTHS", "25")
    assert batch._period(end, None).preset_months == 24
    assert display_month_count_for_period(batch._period(end, 12)) == 13
    monkeypatch.setenv("MONTHS", "7")
    assert batch._period(end, None).month_count == 7
    monkeypatch.setenv("MONTHS", "-1")
    with pytest.raises(ValueError):
        batch._period(end, None)


def test_offline_check_matches_categories_and_rejects_all_zero_charts():
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
    from scripts.check_portfolio_decks import _check_chart

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])

    def make_chart(last):
        data = CategoryChartData()
        data.categories = ["set/26", "out/26", "nov/26"]
        data.add_series("Vencidos", [0, None, last])
        return slide.shapes.add_chart(XL_CHART_TYPE.LINE, 0, 0, Pt(300), Pt(180), data).chart

    chart = make_chart(.0001)
    assert _check_chart(chart) == 2
    chart.series[0]._ser.xpath("./c:cat/c:strRef/c:strCache/c:pt/c:v")[0].text = "jan/26"
    with pytest.raises(ValueError, match="categorias"):
        _check_chart(chart)
    with pytest.raises(ValueError, match="zerado"):
        _check_chart(make_chart(0))


def test_validator_checks_all_ids_and_reports_missing_or_changed_files(cli, tmp_path):
    from scripts.check_portfolio_decks import check_batch

    out, _ = cli
    out.mkdir()
    catalog = tmp_path / "portfolios.json"
    manifest = out / "manifest.json"
    items = [{"id": key, "status": "ok", "file": f"{key}.pptx", "sha256": "old"} for key in ("1", "2", "b")]
    (out / "1.pptx").write_bytes(b"changed")
    items[-1]["file"] = "../outside.pptx"
    manifest.write_text(json.dumps({"portfolios": items}))
    totals, errors = check_batch(out, catalog)
    assert not totals and len(errors) == 3
    assert "SHA-256" in errors[0] and "2.pptx" in errors[1] and "inválido" in errors[2]
    manifest.write_text(json.dumps({"portfolios": items[:-1]}))
    with pytest.raises(ValueError, match="IDs"):
        check_batch(out, catalog)
