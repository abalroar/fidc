"""Contratos do setorial exibido em Dados da Indústria."""
from __future__ import annotations

from dataclasses import replace
from io import BytesIO
import json
from types import SimpleNamespace
from zipfile import ZipFile

from openpyxl import load_workbook
import pandas as pd
from pptx import Presentation
import pytest
from streamlit.testing.v1 import AppTest

from scripts import build_fidc_industry_anbima_classification as importer
from scripts import build_fidc_setorial as builder
from services import industry_setorial_data as data
from services import industry_setorial_office as office
from services import industry_setorial_report as reports
from services import industry_setorial_sources as sources
from tabs import tab_industry_setorial as ui


@pytest.fixture
def snapshot():
    return json.loads(ui.DATA.read_bytes())


def test_page_sequence_is_the_same_in_app_powerpoint_and_excel(snapshot):
    pages = reports.build_pages(snapshot)
    assert [p.number for p in pages] == list(range(1, 11))
    assert [p.title for p in pages] == list(ui.INDUSTRY_VIEW_TABS)
    assert [sum(bool(t.chart) for t in page.tables) for page in pages] == [1, 1, 2, 2, 0, 0, 0, 4, 0, 0]
    office.validate_exports(pages)
    with pytest.raises(ValueError, match="ordem"):
        office.build_presentation(list(reversed(pages)))


@pytest.mark.parametrize("place", ["top", "row", "product", "measure", "label", "url", "amount", "code", "note"])
def test_public_schema_rejects_unexpected_fields_and_text(snapshot, place):
    marker = "teste de campo livre"
    offer = next(iter(snapshot["offers"].values()))["rows"][0]
    if place == "top":
        snapshot["extra"] = {"value": marker}
    elif place == "row":
        offer["extra"] = marker
    elif place == "product":
        snapshot["ranking"]["products"][0]["product"] = marker
    elif place == "measure":
        snapshot["ranking"]["peers"][0]["participant"] = marker
    elif place == "label":
        snapshot["stocks"][0]["label"] = marker
    elif place == "url":
        snapshot["lineage"]["ranking"] = "https://example.invalid/teste"
    elif place == "amount":
        offer["amount"] = marker
    elif place == "code":
        offer["id"] = marker
    elif place == "note":
        offer["asset"] = marker
    with pytest.raises(ValueError):
        reports.build_pages(snapshot)


def test_no_other_data_source_can_be_supplied(snapshot):
    with pytest.raises(TypeError):
        reports.build_pages(snapshot, {"extra": []})


def test_all_public_windows_are_exportable(snapshot):
    for offer in snapshot["offers"]:
        for reg in snapshot["ranking"]["registrations"]:
            pages = reports.build_pages(snapshot, offer_window=offer, reg_window=reg)
            assert pages[5].source.endswith(offer) and pages[6].source.endswith(reg)
            office.validate_exports(pages)


@pytest.fixture(scope="module")
def slides():
    pages = reports.build_pages(json.loads(ui.DATA.read_bytes()))
    return Presentation(BytesIO(office.build_presentation(pages)))


def test_presentation_layout_and_sources(slides, snapshot):
    from pptx.util import Inches, Pt

    assert (slides.slide_width, slides.slide_height) == (Inches(40/3), Inches(7.5))
    pages = reports.build_pages(snapshot)
    for slide, page in zip(slides.slides, pages, strict=True):
        elements = {s.name: s for s in slide.shapes}
        assert "Moldura" not in elements
        assert str(elements["Página"].text_frame.paragraphs[0].font.color.rgb) == office.HIGHLIGHT
        title = elements["Title"]
        assert title.text == page.slide.title and not title.text.endswith(".")
        assert title.text_frame.paragraphs[0].font.size == Pt(18)
        assert elements["Subtitle"].text == page.slide.subtitle
        source = elements["Fontes"]
        assert source.text.startswith(("Fonte: ", "Fontes: ")) and page.consulted in source.text
        assert source.top >= Inches(6.5) and source.top + source.height <= Inches(7.4)
        assert all(link in slide.notes_slide.notes_text_frame.text for _, link in page.links)
        assert len([s for s in slide.shapes if s.name.startswith("Quadro · ")]) == len(page.tables)
        for s in slide.shapes:
            assert s.left >= 0 and s.top >= 0
            assert s.left + s.width <= slides.slide_width and s.top + s.height <= slides.slide_height
            if s.name.startswith("Quadro · "):
                assert s.line.width == Pt(.75) and str(s.line.color.rgb) == "BFBFBF"
                assert min(s.width, s.height) * s.adjustments[0] == pytest.approx(Inches(.1), abs=100)
                assert not s._element.xpath("./p:style/a:effectRef")
            if s.name.startswith("Nota "):
                assert Inches(6.5) <= s.top < s.top + s.height < source.top
            elif s.name != "Fontes":
                assert s.top + s.height <= Inches(6.5)
            if s.has_text_frame and s.text:
                font = s.text_frame.paragraphs[0].font
                assert font.name == "Arial"
                assert font.size >= Pt(9 if s.name.startswith(("Nota ", "Fontes")) else 10)
                assert office._width(s.text, font.size.pt, bool(font.bold)) <= s.width.pt
            if s.has_table:
                for c in s.table.iter_cells():
                    font = c.text_frame.paragraphs[0].font
                    assert font.name == "Arial" and Pt(10) <= font.size <= Pt(10.5)


def test_presentation_charts_and_breakdowns(slides):
    from pptx.util import Pt

    for n, slide in enumerate(slides.slides, 1):
        charts = [s.chart for s in slide.shapes if s.has_chart]
        for k, chart in enumerate(charts):
            ids = [int(ref.get("val")) for ref in chart._chartSpace.xpath(".//c:axId")]
            crossed = [int(ref.get("val")) for ref in chart._chartSpace.xpath(".//c:crossAx")]
            assert set(ids) == set(crossed) and len(set(ids)) == 2 and min(ids) >= 0
            labels = chart.plots[0].data_labels
            assert labels.font.name == "Arial" and labels.font.size >= Pt(10)
            assert chart.category_axis.tick_labels.font.size >= Pt(10)
            assert labels.number_format.startswith("[$-416]")
            expected = {1: "#,##0.0", 2: "#,##0", 3: "#,##0.0", 4: "0.0%",
                        8: "0.0%" if k % 2 else "#,##0.0"}[n]
            assert labels.number_format == "[$-416]" + expected
            book = load_workbook(BytesIO(chart.part.chart_workbook.xlsx_part.blob))
            assert len(book.worksheets) == 1
            assert book.active.cell(book.active.max_row, 1).value.startswith(("Fonte: ", "Fontes: "))
            for j, series in enumerate(chart.series, 2):
                assert book.active.cell(1, j).value == series.name
                assert book.active.cell(2, j).number_format == expected
                assert list(series.values) == [book.active.cell(i, j).value for i in range(2, 2+len(series.values))]
            book.close()
            if n == 4:  # As faixas de tíquete somam 100% em cada série anual.
                assert labels.number_format.endswith("0.0%")
                assert all(sum(s.values) == pytest.approx(1) for s in chart.series)
            if n == 8 and k in (1, 3):  # Cada coluna empilhada reúne os tipos de um único período.
                assert labels.number_format.endswith("0.0%")
                for values in zip(*(s.values for s in chart.series), strict=True):
                    assert all(0 <= v <= 1 for v in values)
                    assert sum(values) == pytest.approx(1)
    totals, products, _ = [s.table for s in slides.slides[4].shapes if s.has_table]
    row = next(r for r in products.rows if r.cells[0].text == "FIDC")
    assert [totals.cell(1, j).text for j in (2, 3)] == [row.cells[j].text for j in (2, 3)]


def test_presentation_wording_tracks_the_selection_and_sign(snapshot):
    for window, rec in snapshot["offers"].items():
        page = reports.build_pages(snapshot, offer_window=window)[5]
        assert window in page.slide.title
        assert reports.fmt(rec["total"]/1e9) in page.slide.title
        assert reports.fmt(rec["count"], "n0") in page.slide.subtitle
        assert reports.fmt(rec["total"]/rec["universe"], "pct") in page.slide.subtitle
    for window, rows in snapshot["ranking"]["registrations"].items():
        page = reports.build_pages(snapshot, reg_window=window)[6]
        assert window in page.slide.subtitle
        amount = sum(r["amount"] for r in rows if r["instrument"] == "FIDC")
        if amount:
            assert reports.fmt(amount/1e9) in page.slide.title
    assert reports._movement(-.13) == "caiu 13,0%"
    assert reports._movement(0) == "ficou estável"
    assert reports._movement(None) != reports._movement(0)


def test_slide_edits_preserve_shared_tables_and_speaker_sources(snapshot, slides):
    pages = reports.build_pages(snapshot)
    for page, slide in zip(pages, slides.slides, strict=True):
        tables = {shape.name: shape.table for shape in slide.shapes if shape.has_table}
        originals = [list(t.rows) for t in page.tables]
        office._slide_tables(page)
        assert [t.rows for t in page.tables] == originals
        for t in page.tables:
            for (label, header), text in t.slide_cells.items():
                i = next(i for i, row in enumerate(t.rows) if row[0] == label)
                j = t.headers.index(header)
                assert t.rows[i][j] != text
                assert tables[t.title].cell(i+1, j).text == text
        paragraphs = list(page.detail)
        for i, text in page.slide.detail.items():
            assert paragraphs[i] != text
            paragraphs[i] = text
        assert slide.notes_slide.notes_text_frame.text.split("\n\n") == [
            office._source(page), *page.slide.notes, *paragraphs, *(f"{label} · {url}" for label, url in page.links),
        ]
        projected = " ".join([page.slide.title, page.slide.subtitle, *page.slide.notes, *paragraphs,
                              *(cell.text for table in tables.values() for cell in table.iter_cells())])
        assert "o estudo " not in projected.lower()
        assert "Consulte os slides" not in projected
    risk = pages[8].tables[0]
    question = risk.slide_cells["Fluxo de caixa", "O que verificar"]
    assert "recebimentos previstos até cada vencimento" in question
    sheet = load_workbook(BytesIO(office.build_workbook(pages)))[pages[8].sheet]
    row = next(row for row in sheet.values if row[0] == "Fluxo de caixa")
    assert row[1] == next(r[1] for r in risk.rows if r[0] == row[0])


def test_issuer_columns_only_add_names_and_keep_each_numeric_value(snapshot):
    for window, selected in snapshot["offers"].items():
        p = reports.build_pages(snapshot, offer_window=window)[5]
        source, shown = p.tables[0], office._slide_tables(p)[0]
        assert shown.headers == ("#", "Emissor / FIDC", *source.headers[1:])
        assert shown.formats[6:8] == ("n2", "pct")
        assert [r[:1] + r[2:] for r in shown.rows] == source.rows
        assert [r[1] for r in shown.rows] == [snapshot["issuers"][r["id"]] for r in selected["rows"]]
        assert sum(r[6] for r in shown.rows) == pytest.approx(selected["total"] / 1e9)
        assert sum(r[7] for r in shown.rows) == pytest.approx(selected["total"] / selected["universe"])
    for window, selected in snapshot["ranking"]["registrations"].items():
        p = reports.build_pages(snapshot, reg_window=window)[6]
        source, shown = p.tables[0], office._slide_tables(p)[0]
        assert shown.headers == ("Emissor", *source.headers)
        assert shown.formats[4:] == ("n0", "n0", "pct", "pct")
        assert [r[1:] for r in shown.rows] == source.rows
        assert [r[0] for r in shown.rows] == [snapshot["issuers"].get(r["offer_id"], data.ND) for r in selected]
        assert shown.highlights == source.highlights
        if snapshot["as_of"] == "2026-12-23":
            assert all(r[0] != data.ND for r in shown.rows)
    if snapshot["as_of"] == "2026-12-23":
        assert data.ND not in snapshot["issuers"].values()


@pytest.mark.parametrize("value,kind,expected", [
    (290.74850965939, "n1", "290,7"), (0.25, "n1", "0,3"), (1.005, "n2", "1,01"),
    (14045.2, "n0", "14.045"), (0.113, "delta", "+11,3%"), (-0.113, "delta", "-11,3%"),
    (8, "rank", "8º"), (None, "n1", "N/D"), (float("nan"), "pct", "N/D"),
    (0, "pct", "0,0%"), (-0.0, "delta", "0,0%"), (0.0002, "pct", "< 0,1%"),
    (0.00001, "p2", "< 0,01%"), (0.012, "n1", "< 0,1"), (-0.001, "n1", "> -0,1"),
])
def test_rendering_uses_one_rounding_step(value, kind, expected):
    assert reports.fmt(value, kind) == expected


def test_small_values_share_precision_in_native_charts(snapshot):
    assert reports.precision("n1", [0.121, 0.132]) == "n2"
    assert reports.precision("pct", [0.176, 0.0004]) == "p2"
    pages = reports.build_pages(snapshot)
    chart_table = pages[3].tables[0]
    row = chart_table.rows[0]
    chart_table.rows[0] = (row[0], 0., 0.00001, 0.0002)
    slide = Presentation(BytesIO(office.build_presentation(pages))).slides[3]
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert [s.values[0] for s in chart.series] == [0., 0.00001, 0.0002]
    code = chart.plots[0].data_labels.number_format
    assert '"<0,01%"' in code
    sheet = load_workbook(BytesIO(chart.part.chart_workbook.xlsx_part.blob)).active
    assert code == "[$-416]" + sheet["C2"].number_format


def test_refresh_checks_each_window_and_rejects_oversize_names(snapshot, monkeypatch):
    from itertools import product

    checked = []
    monkeypatch.setattr(builder, "validate_exports", lambda pages: checked.append(
        tuple(p.source.split(" · ")[-1] for p in pages[5:7])))
    builder.validate_windows(snapshot)
    assert checked == list(product(snapshot["offers"], snapshot["ranking"]["registrations"]))
    pages = reports.build_pages(snapshot)
    first = next(iter(pages[5].slide.issuers))
    pages[5].slide.issuers[first] = "X" * 150
    with pytest.raises(ValueError, match="sem espaço"):
        office.validate_exports(pages)


def test_others_uses_the_unrounded_balance_across_the_deck(snapshot):
    page = reports.build_pages(snapshot)[7]
    value = snapshot["stocks"][-1]["amounts"]["Outros"] / 1e9
    stock, _, _, _, detail = office._slide_tables(page)
    assert stock.rows[-1][stock.headers.index("Outros")] == detail.rows[0][-2] == value
    assert reports.fmt(value, detail.formats[-2]) in page.slide.subtitle
    assert len(page.slide.notes) == 3
    assert str(len(reports.NATURES)) in page.slide.notes[-1]
    if snapshot["as_of"] == "2026-12-23":
        assert "R$ 290,7 bi" in page.slide.subtitle
        assert "do mesmo mês" in page.slide.notes[-1]


@pytest.mark.parametrize("change", [
    {"chart": "stack"}, {"formats": ("txt", "n2")}, {"rows": [("A", "x"), ("A", "y")]},
    {"headers": ("Item", "Outro")}, {"headers": ("Texto", "Texto")}, {"rows": [("B", "x")]},
    {"slide_cells": {("A", "Item"): "Novo rótulo"}},
])
def test_slide_edits_are_limited_to_unique_descriptive_cells(change):
    table = reports.Table("Quadro", ("Item", "Texto"), ("txt", "txt"), [("A", "x")],
                          slide_cells={("A", "Texto"): "Nova redação"})
    with pytest.raises(ValueError, match="Redação de célula"):
        replace(table, **change)


def test_text_is_literal_in_spreadsheet_and_pptx(snapshot):
    pages = reports.build_pages(snapshot)
    pages[0].tables[2].rows[0] = ("=1+1", "texto <&>")
    sheet = load_workbook(BytesIO(office.build_workbook(pages))).worksheets[0]
    cell = next(x for row in sheet for x in row if x.value == "=1+1")
    assert cell.data_type == "s"
    deck = Presentation(BytesIO(office.build_presentation(pages)))
    assert any(s.has_table and s.table.cell(1, 0).text == "=1+1" for s in deck.slides[0].shapes)


def test_only_unambiguous_fund_key_is_a_fallback():
    frame = pd.DataFrame([
        ("A", "F", "publicada", "Financeiro", "Crédito Pessoal"),
        ("B", "F", "publicada", "Outros", "Poder Público"),
        ("C", "G", "publicada", "Outros", ""),
        ("D", "H", "conflito_tipo", "", ""),
    ], columns=["cnpj_classe", "cnpj_fundo", "mapping_status", "tipo_anbima", "foco_anbima"])
    lookup = data.type_lookup(frame)
    assert set(lookup) == {"A", "B", "C", "G"}
    assert lookup["G"] == ("Outros", "Sem foco")
    rows = data.classify(pd.Series(["F", "A", "G", "B", "D"]), lookup)
    rows["pl"] = [2, 3, 4, 5, 6]
    result = data.mix(rows, value="pl", comp="2026-11", stock=True)
    assert result["amounts"]["N/D"] == 8
    assert result["others"]["Poder Público"] == 5
    assert sum(result["others"].values()) == result["amounts"]["Outros"] == 9
    assert result["coverage"] == pytest.approx(.60)
    with pytest.raises(ValueError, match="classe"):
        data.type_lookup(pd.concat([frame, frame.head(1)]))
    frame.loc[0, "tipo_anbima"] = "Nova natureza"
    with pytest.raises(ValueError, match="vocabulário"):
        data.type_lookup(frame)


def test_ticket_edges_and_unreported_public():
    frame = pd.DataFrame(dict(
        registered_volume_brl=[n * 1e6 for n in (1, 10, 25, 50, 100, 200, 500)],
        registered_quantity=[10] * 7, placed_quantity=[10] * 7,
        natural_person_quantity=[None] * 7, target_public=[""] * 7,
    ))
    out = data.ticket(frame, "2026-09")
    assert list(out["counts"].values()) == [1] * 7
    assert out["pf"] is None and out["professional"] is None
    assert out["pf_coverage"] == out["target_coverage"] == 0
    frame["natural_person_quantity"] = 0
    frame["target_public"] = "Qualificado"
    out = data.ticket(frame, "2026-09")
    assert out["pf"] == out["professional"] == 0
    assert out["pf_coverage"] == out["target_coverage"] == 1
    assert reports.fmt(0, "pct") == "0,0%" and reports.fmt(None, "pct") == "N/D"


def test_year_end_has_one_full_year_and_the_correct_second_semester():
    assert data.comparisons("2026-12") == ["2023-12", "2024-12", "2025-12", "2026-12"]
    assert data.comparisons("2027-02")[-2:] == ["2026-02", "2027-02"]
    assert list(data.windows("2027-01")) == ["jan/27"]
    assert list(data.windows("2027-06")) == ["1º sem/27"]
    assert list(data.windows("2026-12")) == ["2º sem/26", "2026"]
    frame = pd.DataFrame({"closing_date": pd.to_datetime(["2026-06-30", "2026-07-01", "2026-12-31", "2027-01-01"])})
    assert data.matched_month(frame, "2026-12", semester=True).index.tolist() == [1, 2]


def test_receivable_mention_only_uses_the_official_text():
    assert data.asset_mention("Créditos consignados representados por CCBs") == "Consignado"
    assert data.asset_mention("transações de pagamento") == "Pagamentos"
    assert data.asset_mention("CCBs") == "CCB"
    assert data.asset_mention("Conforme a política do regulamento") == data.ND
    assert data.asset_mention(None) == data.ND


@pytest.mark.parametrize("duplicated,amount,expected", [(False, 500, "10"), (True, 500, None), (False, 99, None)])
def test_matching_rejects_ambiguous_and_insufficient_offers(tmp_path, duplicated, amount, expected):
    file = tmp_path / "offers.zip"
    row = dict(Numero_Requerimento="10", Data_Registro="2026-01-04", Data_Encerramento="2026-01-14",
               CNPJ_Emissor="00.000.000/0001-00", Valor_Total_Registrado=amount,
               Valor_Mobiliario="Cotas de FIDC", Tipo_Oferta="PRIMARIA", Status_Requerimento="Oferta Encerrada")
    frame = pd.DataFrame([row, {**row, "Numero_Requerimento": "11"}] if duplicated else [row])
    with ZipFile(file, "w") as archive:
        archive.writestr("oferta_resolucao_160.csv", frame.to_csv(index=False, sep=";").encode("latin1"))
    item = dict(cnpj="00000000000100", date=row["Data_Encerramento"], registered=row["Data_Registro"],
                instrument="FIDC", amount=100, offer_id=None, offer_amount=None)
    sources.link_offers({"registrations": {"jan/26": [item]}}, file)
    assert item["offer_id"] == expected and "cnpj" not in item


def test_issuer_comes_from_cvm_and_one_offer_can_have_multiple_registrations(tmp_path):
    row = dict(Numero_Requerimento="80", Data_Registro="2026-02-01", Data_Encerramento="2026-03-01",
               CNPJ_Emissor="00.000.000/0001-00", Valor_Total_Registrado=900, Valor_Mobiliario="Cotas de FIDC",
               Tipo_Oferta="PRIMARIA", Status_Requerimento="Oferta Encerrada", Nome_Lider="COORDENADOR S.A.",
               Nome_Emissor="Classe Única Fundo de Investimento em Direitos Creditórios Principal II - RL")
    # Mesmo valor e datas não vinculam o outro CNPJ. Nenhum papel de prestador entra no índice.
    frame = pd.DataFrame([row, {**row, "Numero_Requerimento": "82", "CNPJ_Emissor": "00.000.000/0002-00",
                                "Nome_Emissor": "OUTRO FIDC"}])
    file = tmp_path / "ofertas.zip"
    with ZipFile(file, "w") as archive:
        archive.writestr("oferta_resolucao_160.csv", frame.to_csv(index=False, sep=";").encode("latin1"))
    regs = [dict(id=f"FDC/2026/{i}", cnpj="00000000000100", date=row["Data_Encerramento"],
                 registered=row["Data_Registro"], instrument="FIDC", amount=v, largest=.6, linked=.25)
            for i, v in enumerate([125.123456, 325.987654], 1)]
    before = [(r["id"], r["amount"], r["largest"], r["linked"]) for r in regs]
    selection = {"mar/26": {"rows": [{"id": "80"}]}}
    names = sources.link_offers({"registrations": {"mar/26": regs}}, file, selections=selection)
    assert names == {"80": "CLASSE ÚNICA FIDC PRINCIPAL II"}
    assert [r["offer_id"] for r in regs] == ["80", "80"]
    assert [(r["id"], r["amount"], r["largest"], r["linked"]) for r in regs] == before


@pytest.mark.parametrize("case", ["other_cnpj", "ambiguous", "instrument", "no_name", "no_match", "date"])
def test_unconfirmed_issuer_is_logged_without_guessing_or_exposing_other_roles(tmp_path, caplog, case):
    row = dict(Numero_Requerimento="45", Data_Registro="2026-01-04", Data_Encerramento="2026-01-14",
               CNPJ_Emissor="00.000.000/0001-00", Valor_Total_Registrado=100, Nome_Emissor="EMISSOR EXEMPLO SA",
               Nome_Lider="COORDENADOR S.A.", Valor_Mobiliario="Debêntures", Tipo_Oferta="PRIMARIA",
               Status_Requerimento="Oferta Encerrada")
    if case == "no_name":
        row["Nome_Emissor"] = ""
    if case == "instrument":
        row["Valor_Mobiliario"] = "Cotas de FIDC"
    if case == "date":
        row["Data_Registro"] = "2026-01-03"
    if case == "other_cnpj":
        row["CNPJ_Emissor"] = "00.000.000/0002-00"
    rows = [row, {**row, "Numero_Requerimento": "46"}] if case == "ambiguous" else [row]
    file = tmp_path / "ofertas.zip"
    with ZipFile(file, "w") as archive:
        archive.writestr("oferta_resolucao_160.csv", pd.DataFrame(rows).to_csv(index=False, sep=";").encode("latin1"))
    item = dict(id="DEB/2026/101", cnpj="" if case == "no_match" else "00000000000100",
                date="2026-01-14", registered="2026-01-04", instrument="Debênture", amount=100)
    names = sources.link_offers({"registrations": {"jan/26": [item]}}, file)
    assert names.get(item["offer_id"], data.ND) == data.ND
    assert "Emissor N/D" in caplog.text and "DEB/2026/101" in caplog.text and "jan/26" in caplog.text
    assert "COORDENADOR" not in caplog.text and "EMISSOR EXEMPLO" not in caplog.text


@pytest.mark.parametrize("name", ["", "FIDC", "A" * 200, "=SOMA(1)", "NOME\nS.A.", "EMPRESA@EXEMPLO.COM",
                                  "01.123.456/0001-90", "EMPRESA | INFORMAÇÃO", "HTTPS://EXEMPLO.BR"])
def test_issuer_only_admits_public_denomination(name):
    assert sources.issuer_label(name) == data.ND


@pytest.mark.parametrize("case", ["extra", "altered", "link", "removed", "source"])
def test_issuer_index_is_bound_to_public_sources_and_linked_identifiers(snapshot, case):
    names = snapshot["issuers"]
    key = next(iter(names))
    if case == "extra":
        names["999999999999"] = "OUTRA S.A."
    elif case == "altered":
        names[key] = "OUTRA S.A."
    elif case == "removed":
        del names[key]
    elif case == "link":
        r = next(iter(snapshot["ranking"]["registrations"].values()))[0]
        r["offer_id"] = next(k for k in names if k != r["offer_id"])
    else:
        snapshot["lineage"]["offers"] = "0" * 64
    with pytest.raises(ValueError):
        reports.build_pages(snapshot)


def test_published_ranking_retains_its_order_and_uses_its_own_window(snapshot):
    page = reports.build_pages(snapshot)[4]
    rank = snapshot["ranking"]
    assert page.tables[0].rows[0][-2:] == (rank["origination"] / 1e9, rank["distribution"] / 1e9)
    assert [r[0] for r in page.tables[2].rows] == [r["rank"] for r in rank["peers"] if r["rank"] <= 8]
    if rank["comp"] == "2026-09" and snapshot["as_of"] == "2026-12-23":
        assert rank["operations"] == 93
        assert page.tables[2].rows[0][2] == pytest.approx(.43326, abs=.0001)
        assert page.tables[2].rows[0][-1] == 36
        assert [int(x) for x in page.tables[2].rows[-1][:1]] == [8]
        assert page.tables[2].rows[5][1] < page.tables[2].rows[6][1]
        assert rank["comparison"]["cvm"] / 1e9 == pytest.approx(107.566, abs=.001)
        assert rank["comparison"]["bulletin"] / 1e9 == pytest.approx(87.815, abs=.001)
        assert rank["distribution"] / 1e9 == pytest.approx(37.016, abs=.001)
        sample = next(r for r in rank["registrations"]["1º sem/26"] if r["offer_id"] == "24947")
        assert 0 < sample["amount"] <= sample["offer_amount"]
        assert 0 < sample["largest"] <= 1 and sample["coordinators"] > 1


@pytest.mark.parametrize("fault", ["bucket", "mix", "stock", "coverage", "comparison", "duplicates", "period"])
def test_missing_or_inconsistent_data_is_not_rendered(snapshot, fault):
    if fault == "bucket":
        snapshot["tickets"][-1]["counts"][data.BUCKETS[-1]] += 1
    elif fault == "mix":
        snapshot["stocks"][-1]["others"]["Recuperação"] += 5000
    elif fault == "stock":
        snapshot["pl"].pop(-2)
    elif fault == "coverage":
        snapshot["meta"]["tab2"] -= 1
    elif fault == "comparison":
        snapshot["comparison"]["comp"] = "2001-02"
    elif fault == "duplicates":
        rows = next(iter(snapshot["offers"].values()))["rows"]
        rows[1]["id"] = rows[0]["id"]
    elif fault == "period":
        next(iter(snapshot["ranking"]["registrations"].values()))[0]["date"] = "2000-01-01"
    with pytest.raises(ValueError):
        reports.build_pages(snapshot)


def test_update_rejects_month_missing_from_manifest(tmp_path):
    named = {"registro.zip": builder.REGISTRATION_URL, "ofertas.zip": builder.OFFERS_URL,
             "Ranking_de_Renda_Fixa.xlsx": "ranking", "Anexo_ao_Ranking.xlsx": "anexo",
             "Boletim_MK_Anexo.xlsx": "boletim", "inf_mensal_fidc_202609.zip": "set",
             "inf_mensal_fidc_202611.zip": "nov"}
    sources_ = [{"url": url, "path": str(tmp_path / name)} for name, url in named.items()]
    with pytest.raises(ValueError, match="mensais ausentes"):
        builder.source_files(sources_, "2026-09", "2026-12-23")


def test_failed_update_keeps_the_last_valid_edition(snapshot, monkeypatch, tmp_path):
    output = tmp_path / data.FILENAME
    old = json.dumps(snapshot)
    output.write_text(old)
    (tmp_path / "metadata.json").write_text(json.dumps({"competencia_snapshot": snapshot["meta"]["base"]}))
    monkeypatch.setattr(builder, "source_files", lambda *_: {})
    monkeypatch.setattr(builder, "_used_sources", lambda _: ())
    monkeypatch.setattr(builder, "make_dataset", lambda *a, **k: snapshot)
    monkeypatch.setattr(builder, "validate_exports", lambda _: None)
    snapshot["as_of"] = snapshot["as_of"][:7] + "-01"
    if snapshot["as_of"] == json.loads(old)["as_of"]:
        snapshot["as_of"] = "2000-01-01"
    with pytest.raises(ValueError):
        builder.build(tmp_path, [], tmp_path, as_of=snapshot["as_of"], online=False, output=output)
    assert output.read_text() == old


def _app():
    from tabs.tab_industry_setorial import render_tab_industry_study
    render_tab_industry_study()


def test_navigation_and_footnotes():
    app = AppTest.from_function(_app, default_timeout=20).run()
    assert not app.exception and not app.error
    assert len(app.get("download_button")) == 2
    nav = app.button_group(key="setorial_tema")
    assert nav.options == list(ui._TOPICS) and len(nav.options) == len(reports.INDEX)
    assert not app.selectbox and not app.button
    assert "Indicadores dos FIDCs" in " ".join(x.proto.body for x in app.get("html"))
    nav.set_value(2).run()
    assert app.button_group(key="setorial_tema").value == 2
    assert "FIDCs / securitizações" in " ".join(x.proto.body for x in app.get("html"))
    app.button_group(key="setorial_tema").set_value(5).run()
    view = " ".join(x.proto.body for x in app.get("html"))
    assert "critérios diferentes" in view and "Tipo 3" in view and "10%" in view
    app.button_group(key="setorial_tema").set_value(8).run()
    assert len(app.get("plotly_chart")) == 4
    view = " ".join(x.proto.body for x in app.get("html"))
    assert "15 naturezas" in view and "Com ≥ 2 cedentes" in view and "N/D à parte" in view
    app.button_group(key="setorial_tema").set_value(10).run()
    assert "Como interpretar os indicadores" in " ".join(x.proto.body for x in app.get("html"))
    assert not app.exception and not app.error


@pytest.mark.parametrize("column", ["Tipo ANBIMA", "foco_atuacao"])
def test_anbima_import_requires_review_of_new_vocabularies(column):
    frame = pd.DataFrame({"Tipo ANBIMA": ["Outros", "Financeiro", "N/D"],
                          "foco_atuacao": ["Multicarteiras Outros", "Crédito Pessoal", "Não se aplica"]})
    importer.check_vocabulary(frame)
    frame.loc[1, column] = "Multirrecebíveis"
    with pytest.raises(ValueError, match="vocabulário"):
        importer.check_vocabulary(frame)


def test_anbima_import_cannot_reuse_date_from_old_edition(monkeypatch, tmp_path):
    import sys
    source = tmp_path / "anbima.xlsx"
    source.write_bytes(b"another edition")
    arguments = ["import", "--source-xlsx", str(source)]
    monkeypatch.setattr(sys, "argv", arguments)
    with pytest.raises(SystemExit):
        importer.parse_args()
    arguments.extend(["--published-date", "2027-03-22", "--attachment-url", "https://example.com/source.xlsx"])
    assert importer.parse_args().published_date == "2027-03-22"
    monkeypatch.setattr(importer, "sha256", lambda _: importer.REFERENCE_HASH)
    with pytest.raises(SystemExit):
        importer.parse_args()


def test_missing_or_changed_columns_require_review(snapshot):
    snapshot["evidence"]["new_columns"] = ["NOVA_CLASSIFICACAO_ANBIMA"]
    with pytest.raises(ValueError, match="Novo campo ANBIMA"):
        reports.build_pages(snapshot)
    snapshot["evidence"]["new_columns"] = []
    snapshot["credit"].pop(-2)
    with pytest.raises(ValueError, match="crédito ampliado"):
        reports.build_pages(snapshot)


def test_other_funds_composition_does_not_count_subitems_twice(snapshot):
    group = snapshot["evidence"]["detail"][0]
    group["items"]["Consignado"]["value"] = 1_200_000
    reports.build_pages(snapshot)
    group["items"]["Total da Tabela II"]["value"] += 2_000
    with pytest.raises(ValueError, match="segmentos da Tabela II"):
        reports.build_pages(snapshot)


def test_only_months_from_the_consolidated_base_are_selected(tmp_path):
    named = {"registro_fundo_classe.zip": builder.REGISTRATION_URL, "oferta_distribuicao.zip": builder.OFFERS_URL,
             "Ranking_de_Renda_Fixa.xlsx": "ranking", "Anexo_ao_Ranking.xlsx": "anexo",
             "Boletim_MK_Anexo.xlsx": "boletim", "inf_mensal_fidc_202610.zip": "out",
             "inf_mensal_fidc_202611.zip": "nov"}
    records = [{"url": url, "path": str(tmp_path / name)} for name, url in named.items()]
    chosen = builder.source_files(records, "2026-10", "2026-12-23")
    assert chosen["latest"] == "2026-11" and chosen["monthly"]["url"] == "nov"
    records.append({"url": "jan", "path": str(tmp_path / "inf_mensal_fidc_202601.zip")})
    assert builder.source_files(records, "2026-10", "2026-12-23") == chosen
    assert {r["url"] for r in builder._used_sources(chosen)} == set(named.values())


def test_missing_bulletin_still_allows_a_cvm_comparison(snapshot):
    rank = snapshot["ranking"]
    # O último boletim simulado é anterior ao ranking, que já tem ofertas CVM.
    if rank["comp"] > snapshot["offers_comp"]:
        pytest.skip("A janela do ranking está à frente da CVM.")
    end = str(pd.Period(rank["comp"], freq="M") - 1)
    snapshot["bulletin_available"] = snapshot["bulletin_comp"] = end
    snapshot["bulletin"] = {k: v for k, v in snapshot["bulletin"].items() if k < end}
    snapshot["bulletin"][end] = 80.e9
    snapshot["comparison"] = {"comp": end, "cvm": next((r["FIDCs"] for r in snapshot["market"] if r["comp"] == end), 95.e9),
                              "bulletin": 80.e9}
    rank["comparison"]["bulletin"] = None
    pages = reports.build_pages(snapshot)
    assert pages[4].tables[0].rows[0][0] is not None and pages[4].tables[0].rows[0][1] is None
    assert pages[2].tables[0].rows[-1][-1] is None
    office.validate_exports(pages)
    rank["comparison"]["bulletin"] = 80.e9
    with pytest.raises(ValueError, match="janela indisponível"):
        reports.build_pages(snapshot)


def test_missing_tables_in_month_do_not_generate_zeroes(monkeypatch):
    store = SimpleNamespace(read_table=lambda key, table: pd.DataFrame() if table == "tab_II" else pd.DataFrame([1]))
    monkeypatch.setattr(sources, "load_tab4", lambda *args: pd.DataFrame([1]))
    with pytest.raises(ValueError, match="tabelas I, II ou IV"):
        sources.stock_snapshot(store, "2026-11")


def test_preliminary_month_is_separated_from_previous_history(monkeypatch, tmp_path):
    from unittest.mock import Mock
    import numpy as np
    (tmp_path / "metadata.json").write_text(json.dumps({"competencia_snapshot": "2026-10"}))
    (tmp_path / "inf_mensal_fidc_202610.zip").write_bytes(b"historical")
    cnpjs = [str(i).zfill(14) for i in range(1, 11)]
    previous = pd.DataFrame(dict(cnpj=cnpjs, competencia="2026-10", pl=100, carteira_dc=70,
                                 is_fic_fidc=False, reports_carteira_dc=True, tp_registro="Classe"))
    previous.to_csv(tmp_path / "vehicle_monthly.csv.gz", index=False)
    store = Mock(_zip_cache={})
    store.ensure_month.return_value = tmp_path / "inf_mensal_fidc_202610.zip"
    monkeypatch.setattr(sources, "RawStore", lambda *a, **k: store)
    monkeypatch.setattr(sources, "load_fic_perimeter_overrides", lambda _: pd.DataFrame(columns=["cnpj_fundo"]))

    def fake_month(store, comp):
        frame = previous.assign(competencia=comp, invested=np.nan)
        if comp == "2026-11":
            frame = frame.iloc[:8]
        return frame, frame.set_index("cnpj"), frame.set_index("cnpj")

    monkeypatch.setattr(sources, "stock_snapshot", fake_month)
    panel, _, _, info = sources.stock_history(tmp_path, tmp_path, through="2026-11")
    assert info["comp"] == "2026-10" and info["preliminary"] == "2026-11"
    assert list(panel.competencia.unique()) == ["2026-10"]


def test_industry_header_distinguishes_complete_stock_partial_month_and_offers(
    monkeypatch: pytest.MonkeyPatch, tmp_path,
) -> None:
    import json
    from tabs import tab_industry_setorial as edition
    from services.industry_setorial_data import period

    data = json.loads(edition.DATA.read_text())
    current = data["meta"]["comp"]
    prelim = str(pd.Period(current, freq="M") + 1)
    data["meta"]["preliminary"] = prelim
    snapshot = tmp_path / "setorial.json"
    snapshot.write_text(json.dumps(data))
    monkeypatch.setattr(edition, "DATA", snapshot)

    app = AppTest.from_function(_app, default_timeout=15).run()

    assert not app.exception and not app.error and not app.warning
    assert not app.tabs
    assert len(app.button_group(key="setorial_tema").options) == 10
    shown = " ".join(element.proto.body for element in app.get("html"))
    assert f"PL {period(current, stock=True)}" in shown
    assert f"Ofertas CVM {period(data['offers_comp'], stock=True)}" in shown
    assert f"{period(prelim, stock=True)} está preliminar" in shown


def test_app_uses_only_the_setorial_entry_point():
    import ast
    tree = ast.parse((ui.ROOT / "app.py").read_text())
    routes = [node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
              and any(x.name == "render_tab_industry_study" for x in node.names)]
    assert routes == ["tabs.tab_industry_setorial"]
    assert ui.INDUSTRY_VIEW_TABS == (
        "Evolução da indústria", "Crédito ampliado e carteira dos FIDCs", "Emissões de renda fixa",
        "Emissões por tíquete", "Ranking ANBIMA", "As 15 maiores ofertas de FIDCs",
        "Maiores operações de renda fixa e híbridos", "Saldo e tipos de FIDCs",
        "Riscos e mitigantes", "Lições aprendidas",
    )


def test_new_selection_shows_the_page_before_building_the_files(monkeypatch):
    events, built = [], []
    render, waiting = ui._render, ui._waiting
    monkeypatch.setattr(ui, "public_exports", lambda pages: events.append("build") or built.append(pages) or (b"pptx", b"xlsx"))
    monkeypatch.setattr(ui, "_render", lambda page: events.append("page") or render(page))
    monkeypatch.setattr(ui, "_waiting", lambda slots: events.append("waiting") or waiting(slots))
    ui._public_downloads.clear()

    def run(app):
        events.clear()
        app.run()
        buttons = app.get("download_button")
        # Bytes registrados na página: o arquivo não é descartado por outra sessão.
        assert not app.exception and [b.proto.label for b in buttons] == ["PowerPoint", "Excel"]
        assert not any(b.proto.disabled or b.proto.deferred_file_id for b in buttons)
        return list(events)

    app = AppTest.from_function(_app, default_timeout=20)
    assert run(app) == ["waiting", "page", "build"]
    app.button_group(key="setorial_tema").set_value(6)
    assert run(app) == ["page"]
    windows = list(json.loads(ui.DATA.read_bytes())["offers"])
    if len(windows) > 1:
        app.session_state["setorial_ofertas"] = windows[-1]
        assert run(app) == ["waiting", "page", "build"]
        assert built[0][5] != built[1][5]
    ui._public_downloads.clear()


def test_failed_files_keep_the_page_and_recover(monkeypatch):
    def fail(_):
        raise RuntimeError("falha")

    monkeypatch.setattr(ui, "public_exports", fail)
    ui._public_downloads.clear()
    app = AppTest.from_function(_app, default_timeout=20).run()
    assert not app.exception and len(app.error) == 1 and "indisponíveis" in app.error[0].value
    assert not app.get("download_button") and app.get("plotly_chart")
    monkeypatch.setattr(ui, "public_exports", lambda _: (b"pptx", b"xlsx"))
    app.run()
    assert not app.error and len(app.get("download_button")) == 2
    ui._public_downloads.clear()


def test_invalid_snapshot_disables_both_downloads(snapshot, tmp_path, monkeypatch):
    marker = "conteúdo adicional não previsto"
    snapshot["ranking"]["peers"][0]["extra"] = marker
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(snapshot))
    monkeypatch.setattr(ui, "DATA", path)
    app = AppTest.from_function(_app, default_timeout=20).run()
    assert not app.exception and app.error and not app.get("download_button")
    assert marker not in str(app)


@pytest.mark.parametrize("case", ["binary", "hyperlink", "attachment", "formula", "hidden", "nested"])
def test_unexpected_package_parts_are_rejected(case):
    def zipped(parts):
        buf = BytesIO()
        with ZipFile(buf, "w") as archive:
            for path, body in parts.items():
                archive.writestr(path, body)
        return buf.getvalue()

    samples = {
        "binary": {"xl/data.bin": b"unexpected"},
        "hyperlink": {"_rels/.rels": '<Relationships><Relationship TargetMode="External" '
                      'Type="test/hyperlink" Target="https://example.invalid"/></Relationships>'},
        "attachment": {"customXml/item1.xml": "<xml/>"},
        "formula": {"xl/worksheets/sheet1.xml": "<worksheet><f>1+1</f></worksheet>"},
        "hidden": {"xl/workbook.xml": '<workbook><sheets><sheet state="hidden"/></sheets></workbook>'},
        "nested": {"ppt/embeddings/chart.xlsx": zipped({"xl/metadata.bin": b"unexpected"})},
    }
    with pytest.raises(ValueError):
        office._check_package(zipped(samples[case]), links=set(), charts=int(case == "nested"))


def test_dashboard_metrics_follow_their_own_reference_period(snapshot):
    summary = ui._overview(snapshot)
    for record, field, month, stock in (
        (snapshot["pl"][-1], "pl", "comp", True),
        (snapshot["credit"][-1], "fidc_receivables_brl", "competencia", True),
        (snapshot["comparison"], "cvm", "comp", False),
        (snapshot["comparison"], "bulletin", "comp", False),
    ):
        assert f"R$ {reports.fmt(record[field] / 1e9)} bi" in summary
        assert data.period(record[month], stock=stock) in summary
    snapshot["comparison"].update(cvm=0, bulletin=None)
    assert "<dd>R$ 0,0 bi</dd>" in ui._overview(snapshot)
    assert "<dd>N/D</dd>" in ui._overview(snapshot)


def test_credit_metrics_never_mix_months_or_invent_a_zero_share(snapshot):
    row = snapshot["credit"][-1]
    row.update(fidc_receivables_brl=0, securitization_brl=1e9, other_securitization_brl=1e9)
    metrics = ui._credit_overview(snapshot)
    assert metrics.count(data.period(row["competencia"], stock=True)) == 4
    assert "<dd>0,0%</dd>" in metrics
    row.update(securitization_brl=0)
    assert "<dd>N/D</dd>" in ui._credit_overview(snapshot)
    row.update(fidc_receivables_brl=None, securitization_brl=1e9)
    assert ui._credit_overview(snapshot).count("<dd>N/D</dd>") == 2


def test_dashboard_keeps_both_windows_between_topics(snapshot):
    app = AppTest.from_function(_app, default_timeout=20).run()
    for topic, key, options in [(6, "setorial_ofertas", snapshot["offers"]),
                                (7, "setorial_registros", snapshot["ranking"]["registrations"])]:
        app.button_group(key="setorial_tema").set_value(topic).run()
        if len(options) > 1:
            app.button_group(key="_" + key).set_value(list(options)[-1]).run()
    app.button_group(key="setorial_tema").set_value(1).run()
    assert not app.exception and not app.error
    assert app.session_state["setorial_ofertas"] == list(snapshot["offers"])[-1]
    assert app.session_state["setorial_registros"] == list(snapshot["ranking"]["registrations"])[-1]


def test_neutral_series_and_orange_are_shared_by_page_and_slides(snapshot, slides):
    for page, slide in zip(reports.build_pages(snapshot), slides.slides, strict=True):
        charts = [s.chart for s in slide.shapes if s.has_chart]
        for i, chart in enumerate(charts):
            expected = office.palette(page.number, i)
            assert all(code == "FF5500" or code == code[:2] * 3 for code in expected)
            assert tuple(str(s.format.fill.fore_color.rgb) for s in chart.series) == expected
            fig = ui._figure(page, i)
            assert tuple(s.marker.color.lstrip("#") if isinstance(s.marker.color, str)
                         else s.marker.color[-1].lstrip("#") for s in fig.data) == expected


def test_active_topic_uses_current_and_legacy_streamlit_button_markup():
    assert '.st-key-setorial_tema button[aria-checked="true"]' in ui._CSS
    assert '.st-key-setorial_tema [data-testid="stBaseButton-segmented_controlActive"]' in ui._CSS
    assert '.st-key-setorial_tema [role="radiogroup"] button' in ui._CSS
