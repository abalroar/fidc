"""Coverage beyond FIDC, using synthetic reports and a local catalogue."""
from datetime import date
from decimal import Decimal
from io import BytesIO
import csv
import json
from zipfile import ZipFile

from pptx import Presentation
import pytest

from scripts import update_portfolio_supplements as update
from services import portfolio_supplements as extra
from services.ime_period import build_preset_period
from services.portfolio_store import PortfolioRecord
from services.portfolio_supplement_ppt import build_standalone_pptx, supplement_pages

KEY = "99999999000100"
SECOND = "88888888000100"
PERIOD = build_preset_period(end_month=date(2026, 11, 1), months=12)


def _portfolio(*keys):
    return PortfolioRecord.from_dict({"id": "demo", "name": "Fundo", "funds": [{"cnpj": k} for k in keys]})


def _item(**changes):
    values = dict.fromkeys(extra.FIELDS, "0.00")
    values.update(Valor_Ativo="1010.00", Patrimonio_Liquido="1000.00", Total_Passivo="10.00",
                  Total_Ativos_Prazo_Vencimento="800.00", A_Vencer="740.00", Vencidos="60.00",
                  Vencidos_Ate30Dias="50.00", Vencidos_Acima1080Dias="10.00")
    values.update(changes)
    return {"values": list(values.values()), "version": 3, "delivered": "2026-12-07",
            "admin": "Admin", "manager": "Gestor", "public": "Investidor", "investors": 3}


@pytest.fixture
def source(monkeypatch):
    current = {"name": "Classe", "status": "Em Funcionamento Normal", "since": "2025-10-12", "kind": "FIAGRO"}
    inactive = {"name": "Fundo", "status": "Cancelado", "since": "2023-12-18", "kind": "FIDC"}
    sample = {"checked": "2026-12-22", "register": {"records": {KEY: current, SECOND: inactive}}, "months": {}}
    closure = {"funds": {SECOND: {"cancelled": "2023-12-18", "id": 1, "source": "Instrumento",
                                  "date": "2023-12-18", "page": 1, "reason": "Sem cotistas.", "decision": "Liquidação."}}}
    for i, month in enumerate(("2025-10", "2025-11", "2026-01", "2026-11", "2026-12")):
        item = _item(Valor_Ativo=str(1010 + 1000000 * i), Patrimonio_Liquido=str(1000 + 1000000 * i))
        sample["months"][month] = {"url": "https://dados.cvm.gov.br/", "sha256": "a" * 64,
                                   "checked": "2026-12-22", "classes": {KEY: item}}
    monkeypatch.setattr(extra, "_data", lambda path=extra.PATH: closure if path == extra.CLOSURES else sample)
    return sample


def test_monthly_basis_and_anchor_exclude_future_and_older_reports(source):
    rows = extra.fiagro_history(KEY, PERIOD)
    assert [r["month"] for r in rows] == [date(2025, 11, 1), date(2026, 1, 1), date(2026, 11, 1)]
    assert rows[-1]["late_pct"] == 7.5
    assert rows[-1]["over90"] == Decimal("10.00") and rows[-1]["over90_pct"] == 1.25
    assert extra.standalone_kind(_portfolio(KEY), PERIOD) == "fiagro"
    assert extra.standalone_kind(_portfolio(KEY, SECOND), PERIOD) == ""
    assert not extra.standalone_kind(_portfolio(KEY), build_preset_period(end_month=date(2025, 5, 1), months=6))


def test_zero_negative_missing_and_invalid_totals_have_distinct_treatments(source):
    month = source["months"]["2026-11"]["classes"]
    month[KEY] = _item(Vencidos_Ate30Dias="60.08", Vencidos_Acima1080Dias="-0.08")
    last = extra.fiagro_history(KEY, PERIOD)[-1]
    assert last["over90_pct"] is None and not last["valid_aging"] and last["late_pct"] == 7.5
    month[KEY] = _item(Vencidos_Ate30Dias="60.00", Vencidos_Acima1080Dias=None)
    assert extra.fiagro_history(KEY, PERIOD)[-1]["over90"] is None
    month[KEY] = _item(Vencidos_Ate30Dias="60.00", Vencidos_Acima1080Dias="0.00")
    assert extra.fiagro_history(KEY, PERIOD)[-1]["over90_pct"] == 0
    with pytest.raises(ValueError, match="Vencidos"):
        extra.check_amounts(_item(Vencidos_Acima1080Dias="9.00"))
    with pytest.raises(ValueError, match="Valor_Ativo"):
        extra.check_amounts(_item(Total_Passivo="0.00"))


def test_documentary_only_qualifies_on_matching_cancelled_date(source):
    p = _portfolio(SECOND)
    assert extra.standalone_kind(p, PERIOD) == "documentary"
    deck = Presentation(BytesIO(build_standalone_pptx(p, PERIOD)))
    assert len(deck.slides) == 2
    assert not any(shape.has_chart for slide in deck.slides for shape in slide.shapes)
    assert "18/12/2023" in deck.slides[0].shapes[1].text
    source["register"]["records"][SECOND]["since"] = "2024-01-01"
    assert not extra.standalone_kind(p, PERIOD)


def test_real_calendar_in_editable_fiagro_charts_and_separate_fidc_annex(source):
    deck = Presentation(BytesIO(build_standalone_pptx(_portfolio(KEY), PERIOD)))
    charts = [s.chart for page in deck.slides for s in page.shapes if s.has_chart]
    assert len(charts) == 1  # constant balances and ratios remain in tables
    assert len(charts[0].series[0].values) == 13
    assert charts[0].series[0].values[1] is None
    pages = supplement_pages(_portfolio(KEY, SECOND), PERIOD)
    assert len(pages) == 2 and "FIAGRO" in pages[0].title
    assert pages[0].blocks[0].frame["PL"].tolist() == [Decimal("3001000")]
    assert pages[1].blocks[0].frame["Situação na CVM"].iloc[0].startswith("Cancelado")


def test_long_window_does_not_hide_a_prior_fidc_regime(source):
    p = _portfolio(KEY)
    period = build_preset_period(end_month=PERIOD.end_month, months=24)
    assert not extra.standalone_kind(p, period)
    assert extra.standalone_kind(p, period, include_partial=True) == "fiagro"
    pages = supplement_pages(p, period)
    assert pages and "FIAGRO" in pages[0].title
    assert period.label in pages[0].reading[0] and "fora do consolidado" in pages[0].reading[0]
    assert "out/25–nov/26" in pages[0].context


def _archive(tables):
    from io import StringIO
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, rows in tables.items():
            body = StringIO()
            writer = csv.DictWriter(body, fieldnames=list(rows[0]), delimiter=";")
            writer.writeheader()
            writer.writerows(rows)
            archive.writestr(name, body.getvalue().encode("latin1"))
    return buffer.getvalue()


def test_revision_order_is_independent_of_csv_order_and_conflicts_stop_the_refresh():
    row = {"CNPJ_Classe": KEY, "Data_Referencia": "2026-11-30", "Versao": "2", "Data_Entrega": "2026-12-07",
           "Nome_Gestor": "Gestor", "Nome_Administrador": "Adm.", "Publico_Alvo": "Investidor",
           "Numero_Cotistas": "2", **dict(zip(extra.FIELDS, _item()["values"], strict=True))}
    older = dict(row, Versao="1", Numero_Cotistas="70")

    def parse(rows):
        return update.fiagro_month(_archive({"inf_mensal_fiagro_202611.csv": rows}), "2026-11", {KEY})

    assert parse([row, older])[KEY]["investors"] == 2
    assert parse([older, row]) == parse([row, row])
    with pytest.raises(ValueError, match="conflitantes"):
        parse([row, dict(row, Numero_Cotistas="4")])
    with pytest.raises(ValueError, match="competência"):
        parse([dict(row, Data_Referencia="2026-10-31")])


def test_class_record_precedes_cancelled_predecessor_and_missing_registration_fails():
    active = {"CNPJ_Classe": KEY, "Situacao": "Em Funcionamento Normal", "Data_Inicio_Situacao": "2026-11-01",
              "Denominacao_Social": "Classe", "Tipo_Classe": "FIAGRO"}
    old = {"CNPJ_Fundo": KEY, "Situacao": "Cancelado", "Data_Cancelamento": "2026-11-30",
           "Denominacao_Social": "Fundo", "Tipo_Fundo": "FIDC"}
    payload = _archive({"registro_classe.csv": [active], "registro_fundo.csv": [old]})
    assert update.registry_snapshot(payload, {KEY})[KEY]["kind"] == "FIAGRO"
    with pytest.raises(ValueError, match="ausentes"):
        update.registry_snapshot(payload, {KEY, SECOND})


def test_packaged_fiagro_balances_reconcile():
    data = json.loads(extra.PATH.read_text(encoding="utf-8"))
    for month, block in data["months"].items():
        assert month.replace("-", "") in block["url"] and len(block["sha256"]) == 64
        for cnpj, item in block["classes"].items():
            assert cnpj in data["register"]["records"]
            extra.check_amounts(item)


def test_offers_require_exact_issuer_type_closing_and_no_double_count(source, monkeypatch):
    from services.portfolio_ppt_content import _market_summary
    row = {"CNPJ_Emissor": KEY, "Numero_Requerimento": "10", "Valor_Mobiliario": "Cotas de FIDC",
           "Status_Requerimento": "Oferta Encerrada", "Tipo_Oferta": "PRIMARIA", "Data_Registro": "2026-02-10",
           "Data_Encerramento": "2026-03-05", "Valor_Total_Registrado": "39900000.00"}
    raw = [row, dict(row, Numero_Requerimento="11", Valor_Total_Registrado="32000000.00"),
           dict(row, Numero_Requerimento="12", Data_Encerramento="2026-01-01"),
           dict(row, Numero_Requerimento="13", Data_Encerramento="2026-12-01"),
           dict(row, CNPJ_Emissor=SECOND), dict(row, Status_Requerimento="Em Distribuição"),
           dict(row, Valor_Mobiliario="Cotas de FIAGRO - FIDC"), dict(row, Tipo_Oferta="SECUNDARIA")]

    def read(rows):
        return update.registered_offers(_archive({"oferta_resolucao_160.csv": rows}), {KEY}, PERIOD.end_month)

    with pytest.raises(ValueError, match="duplicado"):
        read([*raw, row])
    source["offers"] = {"records": read(raw), "url": "https://dados.cvm.gov.br", "checked": "2026-12-24",
                        "through": "2026-11", "sha256": "b" * 64}
    monkeypatch.setattr(extra, "_anbima", lambda *a: {KEY: ("Crédito", "2025-12-29", "C1"), SECOND: None})
    result = extra.market_references(_portfolio(KEY, SECOND).funds, PERIOD)
    assert set(result) == {KEY}
    assert result[KEY]["focus"] == "Crédito" and result[KEY]["date"] == "29/12/2025"
    valid, shown, notes, label = _market_summary(result, {})
    assert [r["request"] for r in valid] == ["10", "11"]
    assert "71,9" in shown and "captação efetiva" in shown and "12" in shown
    assert "24/12/2026" in label and "01/01/2026" in " ".join(notes)
    earlier = build_preset_period(end_month=date(2025, 11, 1), months=12)
    assert extra.market_references(_portfolio(KEY).funds, earlier) == {}


def test_issuer_focus_requires_unambiguous_published_class(tmp_path):
    import gzip
    path = tmp_path / "focus.csv.gz"
    with gzip.open(path, "wt") as stream:
        stream.write("cnpj_classe,cnpj_fundo,mapping_status,foco_anbima,source_snapshot_date,codigo_anbima\n")
        stream.write(f"{KEY},{SECOND},publicada,Consignado,2025-12-29,S1\n")
        stream.write(f"{KEY},{SECOND},publicada,Crédito,2025-12-29,S2\n")
        stream.write(f"{SECOND},{KEY},em revisão,Consignado,2025-12-29,S3\n")
    found = extra._anbima(path, path.stat().st_mtime_ns)
    assert not found.get(KEY) and not found.get(SECOND)
