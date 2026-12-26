"""Regression cases for the main PowerPoint export. No application or LLM required."""
from io import BytesIO
from types import SimpleNamespace

import pandas as pd
from pptx import Presentation
from pptx.util import Pt
import pytest

from scripts.check_portfolio_decks import _check_chart
from services import portfolio_ppt_export as render
from services.portfolio_ppt_content import ChartBlock, ChartSeries, SlideSpec, TableBlock, _share_chart, _terms_blocks
from services.portfolio_ppt_style import DEFAULT_STYLE
from tabs.documentary_facts_view import _ppt_references


MONTHS = ("nov/25", "dez/25", "jan/26", "fev/26", "mar/26", "abr/26", "mai/26",
          "jun/26", "jul/26", "ago/26", "set/26", "out/26", "nov/26")


def test_explain_visible_class_difference_without_masking_or_bridging_missing_months():
    from services.portfolio_ppt_content import _class_difference, _Row

    def compare(nav, sub):
        chart = ChartBlock("PL por classe", ("out/26", "nov/26"), (
            ChartSeries("sr", "Sênior", (800., 16_229. if sub is not None else None), "R$ mm"),
            ChartSeries("sub", "Subordinada", (180., sub), "R$ mm")), "R$ mm", kind="stacked")
        return _class_difference(chart, _Row("PL", {"out/26": 985_000_000., "nov/26": nav}))

    assert compare(17_103_038_500, 748.2885) == (
        "Em nov/26, a soma das classes ficou R$ 125,75 MM abaixo do PL (0,74%).")
    assert "acima do PL (1,00%)" in compare(17_000_000_000, 941.)
    assert compare(17_000_000_000, 771.001) == ""
    assert compare(17_500_000_000, 748.) == ""
    assert compare(17_000_000_000, None) == ""
    assert compare(None, 748.) == ""


def test_sparse_classes_report_the_gap_in_the_table_and_keep_the_percent_in_notes():
    from services.portfolio_ppt_content import _Row, _sparse_capital

    chart = ChartBlock("PL por classe", ("nov/25", "out/26", "nov/26"), (
        ChartSeries("sr", "Sênior", (820., None, 16_229.), "R$ mm"),
        ChartSeries("sub", "Subordinada", (181., None, 748.2885), "R$ mm")), "R$ mm", kind="stacked")
    total = _Row("PL", {"nov/25": 1_000_000_000., "out/26": 17_000_000_000., "nov/26": 17_103_038_500.})
    table = _sparse_capital(chart, _share_chart("%", chart), None, total)
    assert table.frame.iloc[2].tolist() == ["Soma das classes menos PL", "+R$ 1,00 MM", "−R$ 125,75 MM"]
    assert "0,74%" in table.notes[-1]


@pytest.mark.parametrize("columns,expected", [(("Valor", "Var. mensal"), 1), (("nov/25", "nov/26"), 2)])
def test_snapshot_bold_tracks_the_current_value(columns, expected):
    block = TableBlock("PL", pd.DataFrame([["PL", "100", "101"]], columns=["Indicador", *columns]),
                       numeric_columns=columns, snapshot=True)
    ppt = Presentation()
    slide = ppt.slides.add_slide(ppt.slide_layouts[6])
    render._table(slide, block, 32, 105, 420, style=DEFAULT_STYLE)
    table = next(shape.table for shape in slide.shapes if shape.has_table)
    assert [i for i in (1, 2) if table.cell(1, i).text_frame.paragraphs[0].runs[0].font.bold] == [expected]


def test_aging_and_rolls_keep_different_observations_below_the_display_precision():
    from services.portfolio_ppt_content import _theme_tables

    months = pd.date_range("2026-01-01", periods=3, freq="MS")
    monthly = pd.DataFrame({"competencia": months, "atraso_61_90": [141.43, 0., 0.],
                            "atraso_91_120": [0., 141.43, 0.], "atraso_121_150": [0., 871.92, 0.]})
    monitor = pd.DataFrame({"competencia": months, "roll_61_90_m3_pct": [.00029, 0., 0.],
                            "roll_91_120_m4_pct": [0., .00029, 0.]})
    tables, _, _ = _theme_tables(monthly, monitor)
    aging = tables["atraso"][0].frame
    assert list(aging["Indicador"]) == ["61–90 dias", "91–120 dias", "121–150 dias"]
    assert list(aging["fev/26"]) == [0., 141.43, 871.92]
    assert len(tables["migracao"][0].frame) == 2


@pytest.mark.parametrize(("amounts", "unit", "first"), [
    ((141.43, 0., 0.09), "R$", "141,43"),
    ((4_176.16, 0., 0.09), "R$ mil", "4,18"),
    ((141.43, 141.43, 5_400_000.), "R$ mil", "0,14"),
    ((141.43, 0., 5_400_000.), "R$ milhões", "<0,01"),
    ((141.43, 141.43, 500_000_000.), "R$ milhões", "<0,01"),
])
def test_small_monthly_amounts_use_one_scale_and_keep_the_source(amounts, unit, first):
    from services.portfolio_ppt_content import _Row, _rows_block

    row = _Row("Saldo", dict(zip(MONTHS[:3], amounts)))
    block = _rows_block("Aging", "R$", [row], [])
    assert block.title == "Aging · " + unit
    assert list(block.frame.iloc[0, 1:]) == list(amounts)
    assert len(set(block.formats.values())) == 1
    assert render.format_cell(amounts[0], block.formats["nov/25"]) == first


def test_table_deduplication_requires_every_month_and_preserves_residual_signs():
    from services.portfolio_ppt_content import _Row, _repeated_row

    a = _Row("a", {"jan/26": 1., "fev/26": None})
    b = _Row("b", {"jan/26": 1., "fev/26": 0.})
    assert not _repeated_row(a, b, "R$")
    assert _repeated_row(b, a, "R$")
    assert not _repeated_row(b, _Row("c", {"fev/26": 1e-12}), "%")
    assert not _repeated_row(_Row("a", {"jan/26": -1e-12}), _Row("b", {"jan/26": 1e-12}), "%")
    assert not _repeated_row(a, _Row("b", {"jan/26": 1.01}), "R$")
    assert _repeated_row(a, _Row("b", {"jan/26": 1.000000001}), "R$")


def test_pdf_table_words_must_match_each_cell_even_with_the_same_page_count():
    from scripts.check_portfolio_decks import _check_table_text

    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    table = slide.shapes.add_table(2, 2, Pt(32), Pt(100), Pt(240), Pt(64)).table
    table.cell(0, 0).text, table.cell(0, 1).text = "Fundo", "PL (R$ mil)"
    table.cell(1, 0).text, table.cell(1, 1).text = "Brasil Microcrédito", "−119,0"

    def word(x, y, text):
        return dict(x0=x, x1=x + 40, top=y, bottom=y + 10, text=text)

    words = [word(40, 110, "Fundo"), word(170, 110, "PL (R$\xa0mil)"),
             word(40, 149, "Microcrédito"), word(40, 134, "Brasil"), word(200, 144, "−119,0")]
    _check_table_text(slide, words, Pt(1), Pt(1))
    for wrong in (words[:-1], words[:-1] + [word(200, 144, "119,0")], words[:-1] + [word(50, 144, "−119,0")]):
        with pytest.raises(ValueError, match="linha 2"):
            _check_table_text(slide, wrong, Pt(1), Pt(1))


def test_wide_manager_name_and_expanded_table_in_a_powerpoint_pdf():
    from scripts.check_portfolio_decks import _check_table_borders

    assert render._cell_lines("BTG PACTUAL ASSET MANAGEMENT S/A DTVM", 220.61, 11, bold=False) == 2
    assert render._cell_lines("BANCO BTG PACTUAL S/A", 220.61, 11, bold=False) == 1
    frame = dict(stroke=True, fill=False, width=448, height=378, top=103, bottom=481, x0=487, x1=935)
    header = dict(fill=True, height=24, width=217, top=120, bottom=144, x0=492, x1=709)
    bottom = dict(header, top=462.7, bottom=485.59)
    with pytest.raises(ValueError, match="borda inferior"):
        _check_table_borders([header, bottom], [frame])
    _check_table_borders([header, dict(bottom, bottom=478)], [frame])
    _check_table_borders([bottom], [frame])


def test_two_line_header_breaks_between_sentences_without_losing_the_amount():
    text = ("Consolidado com 7 fundos em nov/25 e 5 de 7 em nov/26. "
            "SumUp Smart I · oferta secundária de R$ 438,75 MM. "
            "Ofertas públicas (CVM): 2 primárias encerradas com valor registrado de R$ 832,5 MM. "
            "A captação efetiva pode diferir.")
    room = DEFAULT_STYLE.content_width * .985
    line = render._balanced_reading(text, room, DEFAULT_STYLE.reading_size)
    assert line.replace("\n", " ") == text
    assert "438,75 MM.\nOfertas públicas" in line
    assert render._balanced_reading("Um período. Dois fundos.", room, 11) == "Um período. Dois fundos."
    names = ("* As ressalvas das séries estão na seção de rentabilidade. Sem acumulado no ano e em 12 meses "
             "para MT Consig. I, MT INSS RECEIVABLES II, MT INSS RECEIVABLES III, MT FGTS RECEIVABLES IV, MT Global CP.")
    assert "MT Consig. I," in render._balanced_reading(names, room, 11)


@pytest.mark.parametrize("text,unit", [
    ("Carteira ex-360 (R$ MM)", "R$\xa0MM"),
    ("Spread sobre CDI (% a.a.)", "%\xa0a.a."),
    ("Prefixada, 18,70% a.a.", "18,70%\xa0a.a."),
    ("PF até R$ 400 mil e PJ até R$ 1 MM", "R$\xa01\xa0MM"),
    ("Observado 8,1% (+0,1 p.p. vs. 8%)", "0,1\xa0p.p."),
    ("Observado 8,1% (+0,1 p.p. vs. 8%)", "vs.\xa08%"),
    ("Júnior e mezanino B", "mezanino\xa0B"),
])
def test_narrow_table_keeps_the_number_and_its_unit_together(text, unit):
    narrow = render._keep_units(text, 80, 10, bold=False)
    assert unit in narrow and narrow.replace("\xa0", " ") == text
    assert render._keep_units(text, 400, 10, bold=False) == text


def test_two_issuance_bases_wrap_at_the_separator():
    text = "Aprovado R$ 100,0 MM · Ofertado R$ 210,0 MM"
    assert render._keep_units(text, 220.6, 11, bold=False) == "Aprovado R$ 100,0 MM\nOfertado R$ 210,0 MM"
    assert render._cell_lines(text, 220.6, 11, bold=False) == 2


def test_only_a_masked_balance_with_a_matching_issue_gets_a_gap_explanation():
    from services.portfolio_data_quality import DataIssue
    from services.portfolio_ppt_content import _ex360_gap_note

    data = pd.DataFrame({"competencia": ["2026-06-01", "2026-07-01", "2026-08-01"],
                         "carteira_ex360": [1., None, None]})
    issues = [DataIssue("faixas", "x", "jun/26"), DataIssue("prazos", "x", "ago/26")]
    assert not _ex360_gap_note(data, issues)
    line = _ex360_gap_note(data, [*issues, DataIssue("carteira", "x", "jul/26")])
    assert "jul/26" in line and "jun/26" not in line and "ago/26" not in line
    assert "Atraso e provisão" in line


def test_cover_keeps_a_short_trailing_qualifier_together():
    ppt = Presentation()
    title = "Pravaler (Cred. Universitário I, II, III e IV)"
    render._cover(ppt, SimpleNamespace(title=title, context="nov/26", metadata=()), DEFAULT_STYLE)
    assert ppt.slides[0].shapes[0].text.splitlines() == ["Pravaler", "(Cred. Universitário I, II, III e IV)"]


def test_few_funds_in_a_standalone_table_keep_every_percentage_and_status():
    frame = pd.DataFrame({"Fundo": ["A", "B", "C", "D", "E"],
                          **{m: [1200 + i, 0, "N/A", "N/D", "N/R"] for i, m in enumerate(MONTHS)}})
    block = TableBlock("Cobertura · %", frame, dict.fromkeys(MONTHS, "percent:2"),
                       numeric_columns=MONTHS, compact=True)
    across = render._funds_across(block, 900, 380, DEFAULT_STYLE)
    assert list(across.frame["Mês"]) == list(MONTHS)
    assert tuple(across.frame.columns[1:]) == across.numeric_columns == tuple(frame["Fundo"])
    assert across.frame.iloc[-1].tolist() == ["nov/26", 1212, 0, "N/A", "N/D", "N/R"]
    assert across.formats["B"] == "percent:2" and frame.columns[0] == "Fundo"
    assert render._funds_across(block, 900, 100, DEFAULT_STYLE) is block
    frame.at[1, "Fundo"] = "A"
    assert render._funds_across(block, 900, 380, DEFAULT_STYLE) is block


@pytest.mark.parametrize(("text", "basis"), [
    ("Até R$ 112,2 milhões ofertados; distribuição final não localizada", "Teto da oferta"),
    ("Até R$ 85 mi aprovados por série", "Teto aprovado"),
    ("R$ 20.000.000 aprovado", "Aprovado"),
    ("R$ 10 milhões ofertados; distribuição final não localizada", "Ofertado"),
    ("R$ 158.500.000 aprovado; R$ 158.477.000 distribuído", "Distribuído"),
    ("R$ 120.000.000,00 inicial; máximo R$ 156.000.000,00", "Inicial"),
    ("R$ 100 milhões no anúncio de encerramento", "No encerramento"),
    ("R$ 250.000.000,00", "Documentado"),
])
def test_volume_uses_the_basis_stated_in_the_source(text, basis):
    from services.portfolio_ppt_content import _volume_basis

    assert _volume_basis(text) == basis


def test_no_primary_issuance_inferred_from_secondary_trades_and_no_mixed_volume_sum():
    from services.fidc_analytical_slide import Issuance, economic_issuance
    from services.portfolio_ppt_content import _documented_volumes

    trade = Issuance("10/2025", "Sênior 1ª/ofertasecundária", "Sênior", 438.75, "", "", "1020152")
    fund = SimpleNamespace(issuances=[trade], identified_issuance_volume_mm=438.75)
    assert not economic_issuance(trade) and _documented_volumes(fund) is None
    fund.issuances += [Issuance("", "Série 2", "Sênior", 80, "", "", "A", "R$ 80 mi aprovados"),
                       Issuance("", "Série 3", "Sênior", 20, "", "", "B", "R$ 20 mi distribuídos")]
    shown = _documented_volumes(fund)
    assert "Aprovado R$ 80,0" in shown and "Distribuído R$ 20,0" in shown
    assert "438" not in shown and "100,0" not in shown


def _slide(block, *, compact=False, width=438):
    ppt = Presentation()
    ppt.slide_width, ppt.slide_height = Pt(960), Pt(540)
    slide = ppt.slides.add_slide(ppt.slide_layouts[6])
    render._chart(slide, block, 30, 98, width, 184, DEFAULT_STYLE, compact=compact)
    stream = BytesIO()
    ppt.save(stream)
    return Presentation(stream).slides[0]


def test_aging_ends_when_there_are_still_arrears_and_dates_both_equal_shares():
    from services.portfolio_ppt_content import _aging_chart, _trivial_sentence

    frame = pd.DataFrame({"competencia": ["11/2025", "12/2025", "01/2026", "09/2026"],
                          "faixa": "181 a 360 dias", "percentual_inadimplencia": [100., 100., None, None]})
    chart = _aging_chart(SimpleNamespace(default_aging_history_df=frame), through="nov/26")
    assert chart.title.endswith("até dez/25") and chart.categories[-1] == "set/26"
    block = _trivial_sentence(chart)
    assert block.title == "Aging · % dos vencidos"
    assert block.text == "181–360d: 100% em nov/25 e dez/25."


def test_single_aging_band_counts_actual_months_and_gives_the_last_one():
    from services.portfolio_ppt_content import _trivial_sentence

    series = ChartSeries("aging:Até 30d", "Até 30d", (100., None, 100., 100., None))
    block = ChartBlock("Aging · % dos vencidos · até jun/26", ("mar/26", "abr/26", "mai/26", "jun/26", "jul/26"),
                       (series,), "%", kind="stacked")
    result = _trivial_sentence(block)
    assert result.title == "Vencidos por faixa"
    assert result.text == "100% com até 30 dias de atraso nos 3 meses com dados, o último em jun/26."


def test_two_nonzero_cohort_rates_identify_the_origin_and_step_separately():
    from services.portfolio_ppt_content import _short_cohorts

    frame = pd.DataFrame({"Safra": ["jan/26", "fev/26", "mar/26"], "M1": [0., 8., 0.], "M2": [0., 5.7, 0.]})
    block = TableBlock("Safras", frame)
    assert _short_cohorts(block).text == ("Nas 3 safras, houve atraso apenas em M1 da safra de fev/26 (8,0%) "
                                          "e em M2 da safra de fev/26 (5,7%).")
    frame.loc[0, "M1"] = -1.
    frame.loc[1, "M1"] = 0.
    assert _short_cohorts(block) is block


def test_stacked_labels_need_vertical_room_in_points_even_after_the_share_filter():
    def rendered(height):
        from services.portfolio_ppt_charts import column_chart

        first = ChartSeries("smaller", "Subordinada", (10.1, 25., 9.9))
        other = ChartSeries("larger", "Sênior", (89.9, 75., 90.1))
        block = ChartBlock("PL por classe", MONTHS[:3], (first, other), "%", kind="stacked")
        ppt = Presentation()
        slide = ppt.slides.add_slide(ppt.slide_layouts[6])
        chart = column_chart(slide, block, [(s, s.values) for s in block.series], 0, 0, 420, height,
                             colors=lambda _: "000512", font="Calibri", top=24)
        assert _check_chart(chart) == 6
        assert chart.series[0].values == first.values
        return chart.series[0]._ser.xpath("./c:dLbls/c:dLbl/c:idx/@val")

    assert rendered(146) == ["1"]
    assert rendered(260) == ["0", "1", "2"]


def test_last_label_before_a_gap_identifies_its_month_and_preserves_the_empty_tick():
    series = ChartSeries("coverage", "Cobertura", (*range(1, 13), None))
    block = ChartBlock("Cobertura · %", MONTHS, (series,), kind="column")
    slide = _slide(block)
    label = next(s for s in slide.shapes if s.name.startswith("Seção · "))
    assert label.text == "Cobertura · % · até out/26"
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert _check_chart(chart) == 12 and chart.series[0].values[-1] is None
    assert chart.plots[0].categories[-1].label == "nov/26"
    reference = ChartSeries("reference", "Paridade", (100,) * 13, reference=True)
    assert render._dated_heading(block, [(s, s.values) for s in (series, reference)]) == label.text
    # An observed zero at the reporting date is not a missing month.
    assert render._dated_heading(block, [(series, (*range(1, 13), 0))]) == block.title


def test_chart_title_is_outside_legend_and_values_survive_in_portuguese():
    lines = (ChartSeries("subordinacao_total_ex360_pct", "Subordinação ex-360", tuple(3.6 + .2*i for i in range(13))),
             ChartSeries("subordinacao_pct", "Subordinação reportada", tuple(3.3 + .2*i for i in range(11)) + (None, None)))
    slide = _slide(ChartBlock("Subordinação · %", MONTHS, lines))
    title = next(s for s in slide.shapes if s.name.startswith("Seção · "))
    shape = next(s for s in slide.shapes if s.has_chart)
    chart = shape.chart
    assert title.top + title.height < shape.top
    assert chart.has_legend and not chart.has_title and "set/26" in chart.series[1].name
    assert _check_chart(chart) == 24
    xml = chart._chartSpace
    assert xml.xpath(".//c:catAx/c:tickLblSkip/@val") == ["2"]
    assert not xml.xpath(".//c:multiLvlStrRef")
    assert xml.xpath(".//c:ser[1]/c:cat/c:strRef/c:strCache/c:pt/c:v/text()") == list(MONTHS)
    for s in chart.series:
        assert len(s._ser.xpath("./c:dLbls/c:dLbl")) <= 3
        assert not s._ser.xpath("./c:dLbls/c:showVal[@val='1']")
    assert "6,0%" in xml.xpath(".//c:dLbl/c:tx//a:t/text()")
    assert "[$-" not in xml.xml
    xml.xpath(".//c:dLbl/c:tx//a:t")[0].text = "77,0%"
    with pytest.raises(ValueError, match="rótulo"):
        _check_chart(chart)


@pytest.mark.parametrize("invalid", ["<99,0%", "1,0", "1.0%", "$1,0%"])
def test_chart_checker_rejects_misleading_thresholds_units_and_decimal_separators(invalid):
    block = ChartBlock("Sênior · %", MONTHS, (ChartSeries("a", "Retornos", (1.,) * 12 + (1.2,)),))
    chart = next(s.chart for s in _slide(block).shapes if s.has_chart)
    assert _check_chart(chart) == 13
    chart._chartSpace.xpath(".//c:dLbl/c:tx//a:t")[0].text = invalid
    with pytest.raises(ValueError, match="rótulo"):
        _check_chart(chart)


def test_fund_grid_is_dated_in_own_units_without_reviving_missing_months():
    original = (-.338, -.416, -.475, -.530, -.315, -.364, -.419, -.379, -.431, -.461, -.119, None, None)
    series = ChartSeries("BR:pl_total", "Brasil", original, "R$ mm")
    block = ChartBlock("Brasil", MONTHS, (series,), "R$ mm")
    page = SlideSpec("Por fundo · PL total · R$ milhões · escala própria", "Carteira", (block,), layout="grid")
    deck = Presentation()
    render._draw_grid(deck, page, DEFAULT_STYLE)
    slide = deck.slides[0]
    texts = [s.text for s in slide.shapes if s.has_text_frame]
    assert "−R$ 119,0 mil" in texts and "set/26" in texts
    assert "R$ MM" not in texts[0]
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert not chart._chartSpace.xpath(".//c:dLbls")
    assert chart.series[0].values[-3:] == (-119., None, None)
    assert chart.value_axis.minimum_scale <= -530 < -119 <= chart.value_axis.maximum_scale
    assert _check_chart(chart) == 11
    assert series.values == original


def test_fund_grid_preserves_the_initial_drop_and_identifies_the_new_level():
    values = (351.6, 201.9, *[202 + n * .4 for n in range(11)])
    line = ChartSeries("F:pl_total", "Fundo", values, "R$ mm")
    slide = _slide(ChartBlock("Fundo", MONTHS, (line,), "R$ mm"), compact=True, width=284)
    texts = [s.text for s in slide.shapes if s.has_text_frame]
    assert "R$ 201,9 MM em dez/25" in texts and "R$ 206,0 MM" in texts
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert chart.value_axis.minimum_scale < 200 and chart.value_axis.maximum_scale >= 351.6
    assert list(chart.series[0].values) == pytest.approx(values)
    assert not chart._chartSpace.xpath(".//c:dLbls")


def test_full_class_composition_is_an_editable_matrix_with_all_months_and_gaps():
    amounts = ChartBlock("PL", MONTHS, (ChartSeries("a", "Sênior", (96, 95, None) + (94,) * 10, "R$ mm"),
                                         ChartSeries("b", "Subordinada", (4, 5, None) + (6,) * 10, "R$ mm")), "R$ mm")
    panel = _share_chart("Participação na soma das classes · %", amounts)
    slide = _slide(panel)
    tables = [s.table for s in slide.shapes if s.has_table]
    assert len(tables) == 2
    assert [c.text for t in tables for c in list(t.rows[0].cells)[1:]] == list(MONTHS)
    assert tables[0].cell(2, 3).text == "N/D"
    assert tables[1].cell(1, 6).text == "94,0%"


def test_small_class_movements_remain_visible_in_the_monthly_matrix():
    from services.portfolio_ppt_content import _is_trivial

    senior = (84.67, 84.87, None) + (84.73,) * 10
    amounts = ChartBlock("PL", MONTHS, (ChartSeries("a", "Sênior", senior, "R$ mm"),
                                       ChartSeries("b", "Subordinada", tuple(100 - v if v else None for v in senior),
                                                   "R$ mm")), "R$ mm")
    panel = _share_chart("Participação na soma das classes · %", amounts)
    assert not _is_trivial(panel)
    tables = [s.table for s in _slide(panel).shapes if s.has_table]
    assert len(tables) == 2
    assert [c.text for c in tables[0].rows[1].cells][:4] == ["Sênior", "84,67%", "84,87%", "N/D"]


def test_tiered_contract_names_the_reference_instead_of_assuming_a_later_threshold():
    source = pd.DataFrame([["Alocação mínima em DC", "≥ 50% do PL, 65% após 180 dias", "67% após 180 dias"],
                           ["↳ Observado no informe de 11/2026", "98,1%", "N/D"],
                           ["↳ Folga sobre o mínimo", "+48,1 p.p.", "—"]], columns=["Critério", "A", "B"])
    columns = [SimpleNamespace(facts={"allocation": {"value": v, "status": "confirmed"}}) for v in (50., 67.)]
    frame = _ppt_references(source, SimpleNamespace(columns=columns))
    table, = _terms_blocks([TableBlock("Condições", frame)], single_fund=False)
    assert "65% após 180 dias" in table.frame.iat[0, 1]
    assert table.frame.iloc[1].tolist() == ["↳ Informe de nov/26", "98,1%", "—"]
    assert table.frame.iloc[2].tolist() == ["↳ Diferença para a referência", "+48,1 p.p. vs. 50%", "—"]


def test_large_basket_references_follow_fund_not_registration_order():
    frame = pd.DataFrame({"Fundo": ["B", "C", "A"], "Folga subord.": ["+6,5 p.p.", "—", "-1,3 p.p."]})
    columns = [SimpleNamespace(short=name, facts={"sub_senior": {"value": v, "status": "confirmed"}})
               for name, v in [("A", 10), ("B", 15), ("C", 5)]]
    table, = _terms_blocks([TableBlock("Cesta", _ppt_references(frame, SimpleNamespace(columns=columns)))],
                          single_fund=False)
    assert list(table.frame["Dif. subord."]) == ["+6,5 p.p. vs. 15%", "—", "-1,3 p.p. vs. 10%"]


def test_only_consecutive_unavailable_returns_of_the_same_class_and_fund_share_one_row():
    from services.portfolio_ppt_content import _group_unavailable_series

    cells = [["A", f"Sênior · Série {n}", "N/D*", None] for n in (11, 10, 9, 12, 15)]
    cells[3][-1] = 0.0
    cells[4][0] = "B"
    cells.append(["A", "Sênior · Série 13 (até set/26)", "N/D*", None])
    frame = pd.DataFrame(cells, columns=["Fundo", "Série", "Acum. 12m (%)", "No ano (%)"])
    block = TableBlock("Retorno acumulado por série · %", frame, key_columns=2, keep_rows=tuple(frame.index))
    out = _group_unavailable_series(block)
    assert out.frame["Série"].tolist() == ["Sênior · Séries 9 a 11", *frame["Série"][3:]]
    assert len(frame) == 6 and out.keep_rows == (0, 3, 4, 5) and out.frame.at[3, "No ano (%)"] == 0.0
    assert all(label in out.notes[0] for label in frame["Série"][:3])
    frame.at[1, "Série"] = "Sênior · Série 7"
    assert _group_unavailable_series(block) is block


def test_series_without_returns_share_a_row_across_cutoffs_and_keep_the_dates_in_notes():
    from services.portfolio_ppt_content import _group_unavailable_series

    names = ["Série 1", "Série 2 (até out/26)", "Série 3 (até jun/26)", "Série 5 (até fev/26)", "Série 7 (até fev/26)", "Série 8 (até fev/26)"]
    frame = pd.DataFrame([["A", f"Sênior · {name}", "N/D*", "N/D*"] for name in names], columns=["Fundo", "Série", "Acum. 12m (%)", "No ano (%)"])
    out = _group_unavailable_series(TableBlock("Retorno acumulado por série · %", frame))
    assert out.frame["Série"].tolist() == ["Sênior · Séries 1 a 3", "Sênior · Série 5 (até fev/26)", "Sênior · Séries 7 e 8 (até fev/26)"]
    assert all(f"Sênior · {name}" in " ".join(out.notes) for name in names if "Série 5" not in name)


def test_return_qualifications_are_one_sentence():
    from services.portfolio_data_quality import FALL, SERIES_BREAK, UNRECONCILED
    from services.portfolio_ppt_content import _return_line

    def line(*kinds, mark=""):
        return _return_line([SimpleNamespace(kind=kind) for kind in kinds], mark=mark)

    assert line() == ""
    assert line(UNRECONCILED, mark="* ") == "* Retorno sem conciliação com a cota. Detalhes nas notas."
    assert line(FALL, SERIES_BREAK, UNRECONCILED) == (
        "Retorno sem conciliação com a cota, possível troca de série ou queda de cota. Detalhes nas notas.")


def test_provision_floor_is_visible_in_the_amounts_table():
    from services.portfolio_ppt_content import _annotate_ratios

    data = pd.DataFrame([dict(competencia="2026-11-01", pdd_total=15.62e6, pdd_ex360=0.,
                              npl_over360=22.16e6, npl_over90_ex360=39.56e6)])
    source = TableBlock("Atraso", pd.DataFrame({"Indicador": ["PDD ex-360"], "nov/26": [0.0]}))
    drawn = _annotate_ratios(source, data, pd.DataFrame())
    assert drawn.frame.iat[0, 0] == "PDD ex-360 (piso zero)"
    assert source.frame.iat[0, 0] == "PDD ex-360" and drawn.frame.iat[0, 1] == 0


def test_date_axis_compares_actual_months_with_the_embedded_workbook():
    from services.portfolio_ppt_content import _month

    dates = tuple(map(_month, pd.date_range("2024-11-01", "2026-11-01", freq="MS")))
    series = ChartSeries("F:pl_total", "Fundo", tuple(range(25)), "R$ mm")
    slide = _slide(ChartBlock("Fundo", dates, (series,), "R$ mm"), compact=True, width=210)
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert _check_chart(chart) == 25
    middle = chart._chartSpace.xpath(".//c:cat/c:numRef/c:numCache/c:pt[@idx='12']/c:v")[0]
    middle.text = str(float(middle.text) + 31)
    with pytest.raises(ValueError, match="categorias"):
        _check_chart(chart)


def test_ticks_thin_in_the_smallest_plot_without_changing_the_common_scale():
    from services.portfolio_ppt_charts import _legible_step

    assert _legible_step(0, 12.5, 2.5, 100) == 2.5
    assert _legible_step(0, 12.5, 2.5, 31) >= 6.25
    assert render._grid_shape(7) == (4, 2)
    assert render._grid_shape(12) == (4, 3)


def test_short_per_fund_table_stays_with_its_chart_only_on_the_same_perimeter():
    from dataclasses import replace
    from services.portfolio_ppt_content import DeckSpec, SECTION_FUNDS

    chart = ChartBlock("A", MONTHS, (ChartSeries("A:subordinacao_total_ex360_pct", "A", tuple(range(13))),))
    table = TableBlock("NPL > 30d ex-360 · %", pd.DataFrame({"Fundo": ["A", "B"], "out/26": [0., None],
                                                            "nov/26": [.001, None]}), notes=("Fonte da tabela",))
    grid = SlideSpec("Por fundo · Subordinação ex-360 · % · escala comum", "Carteira", (chart,),
                     layout="grid", section=SECTION_FUNDS)
    metrics = replace(grid, title="Por fundo · Indicadores mensais", blocks=(table,), layout="metrics",
                      caveat=("Sem posição de B em nov/26.",))
    spec = DeckSpec("Carteira", "Dois fundos", (), (grid, metrics))
    deck = Presentation(BytesIO(render.render_portfolio_deck(spec)))
    assert len(deck.slides) == 2
    slide = deck.slides[1]
    shape = next(s for s in slide.shapes if s.has_table)
    plot = next(s for s in slide.shapes if s.has_chart)
    assert plot.top + plot.height < shape.top and shape.top + shape.height <= Pt(DEFAULT_STYLE.content_bottom + .1)
    assert "Fonte da tabela" in slide.notes_slide.notes_text_frame.text
    assert any(s.has_text_frame and "Sem posição" in s.text for s in slide.shapes)
    different = replace(spec, slides=(grid, replace(metrics, context="Outra carteira")))
    other = Presentation(BytesIO(render.render_portfolio_deck(different)))
    assert len(other.slides) == 3


def test_cover_links_target_actual_section_starts_after_pagination():
    from services.portfolio_ppt_content import DeckSpec, TextBlock

    pages = tuple(SlideSpec(name, "Carteira", (TextBlock("Fundo", "Texto"),), section=name)
                  for name in ("Perfil", "Séries", "Cadastro"))
    deck = Presentation(BytesIO(render.render_portfolio_deck(DeckSpec("Carteira", "Um fundo", (), pages))))
    links = {s.text: s.click_action.target_slide for s in deck.slides[0].shapes if s.name.startswith("Ir para ")}
    assert links["02"] == links["Perfil"] == deck.slides[1]
    assert links["04"] == links["Cadastro"] == deck.slides[3]


def test_nearly_level_series_keeps_visible_precision_and_no_deceptive_zoom():
    series = ChartSeries("subordinacao_total_ex360_pct", "Subordinação ex-360", (99.943, None) + (100.,) * 11)
    slide = _slide(ChartBlock("Subordinação · %", MONTHS, (series,)))
    tables = [s.table for s in slide.shapes if s.has_table]
    assert len(tables) == 2
    assert [c.text for c in list(tables[0].rows[1].cells)[1:4]] == ["99,94%", "N/D", "100,00%"]


def test_portfolio_ytd_uses_the_year_of_the_return_window_even_without_an_anomaly():
    from services.portfolio_ppt_content import _flag_returns

    frame = pd.DataFrame({"Fundo": ["I", "II", "III"], "Série": ["Sênior"] * 3,
                          "Acum. até 12m (%)": [3.71, 14.99, 1.46], "No ano (%)": [3.71, 13.23, None]})
    block = TableBlock("Retorno acumulado por série · %", frame, {"No ano (%)": "percent:2"})
    dates = {(fund, "Sênior", "ytd"): {month} for fund, month in zip(frame.Fundo, ("nov/25", "nov/26", "dez/25"))}
    view, flagged = _flag_returns(block, {}, observations=dates, through=(26, 11))
    assert not flagged and view.frame.loc[0, "No ano (%)"] == "3,71% (2025)"
    assert view.frame.loc[1, "No ano (%)"] == 13.23 and pd.isna(view.frame.loc[2, "No ano (%)"])
    assert frame.loc[0, "No ano (%)"] == view.frame.loc[0, "Acum. até 12m (%)"] == 3.71
    warned, flagged = _flag_returns(block, {("I", "Sênior"): {"nov/25"}}, observations=dates, through=(26, 11))
    assert flagged and warned.frame.loc[0, "No ano (%)"] == "3,71% (2025)*"


def test_return_headline_requires_the_same_unqualified_cdi_and_full_windows():
    frame = pd.DataFrame({"Série": ["Sênior", "Subordinada"], "Acum. 12m (%)": [14.13, 29.11], "CDI 12m (%)": [14.15, 14.15]})
    assert render._return_headline(frame) == "1 de 2 séries superou o CDI em 12 meses"
    assert not render._return_headline(frame.assign(Série=["Sênior (com intervalos)", "Subordinada"]))
    assert not render._return_headline(frame.assign(**{"CDI 12m (%)": [13, 14]}))
    assert not render._return_headline(frame.assign(**{"Acum. 12m (%)": ["N/D*", 29.11]}))
    assert "menos de 12 meses em 1 série" in render._return_headline(frame.assign(Meses=[4, 12]))


def test_pdf_check_flags_overlapping_ticks_and_viewer_currency_signs():
    from scripts.check_portfolio_decks import _check_words

    def tick(y, text):
        return dict(top=y, bottom=y + 9, x0=652, x1=683, text=text)

    _check_words([tick(286, "12,5%"), tick(300, "10,0%"), tick(314, "R$ 1.792")], 960, 540)
    with pytest.raises(ValueError, match="sobreposição"):
        _check_words([tick(286, "12,5%"), tick(292, "10,0%")], 960, 540)
    with pytest.raises(ValueError, match="rótulo inválido"):
        _check_words([tick(286, "$5.6%")], 960, 540)
    with pytest.raises(ValueError, match="fora da página"):
        _check_words([tick(537, "R$ 1.792")], 960, 540)


def test_appendix_identifies_single_class_without_masking_missing_or_disputed_months():
    from services.portfolio_ppt_content import _annotate_ratios

    data = pd.DataFrame({"competencia": ["08/2026", "09/2026", "10/2026", "11/2026"],
                         "pl_total": [200., 200., 200., 200.], "pl_senior": [0., 150., 0., 0.],
                         "pl_mezzanino": [0.] * 4, "pl_subordinada_strict": [200., 50., 200., 210.]})
    table = TableBlock("Subordinação", pd.DataFrame([["Subordinação ex-360", 100., 25., None, 105.]],
                        columns=["Indicador", "ago/26", "set/26", "out/26", "nov/26"]))
    block = _annotate_ratios(table, data, pd.DataFrame())
    assert block.frame.iloc[0].tolist() == ["Subordinação ex-360", "N/A", 25., None, 105.]
    assert block.cell_colors[(0, "nov/26")] == "bad"
    assert "Razão original de 100,00%" in block.notes[0] and table.frame.iat[0, 1] == 100.


def test_regulation_id_and_version_are_printed_once_when_repeated_in_notes():
    spec = SlideSpec("Documental", "Fundo", (), source="Fundos.NET/B3 · Regulamento ID 123 · 12/05/2026",
                     notes=("Regulamento 12/05/2026 · p. 15",))
    slide = render._header(Presentation(), spec, DEFAULT_STYLE)
    footer = next(s.text for s in slide.shapes if s.has_text_frame and s.text.startswith("Fonte:"))
    assert "ID 123" in footer and footer.count("12/05/2026") == 1


def test_only_exact_zeros_move_together_to_the_snapshot_and_keep_the_source():
    from dataclasses import replace
    from services.portfolio_ppt_content import DeckSpec, TextBlock, _Row, _roll_panel

    head = SlideSpec("Snapshot", "A", (TextBlock("PL", "R$ 10 MM"),))
    late = SlideSpec("Atraso e provisão", "A", (TextBlock("Vencidos", "zero", "os vencidos"),))

    def folded(value, **kwargs):
        row = _Row("Migração", {"nov/26": value})
        roll = _roll_panel({"roll_61_90_m3_pct": row}, "A")
        migration = SlideSpec("Migração e safras", "A", (roll,), source="Referência da migração")
        deck = DeckSpec("Carteira", "A", (), (head, late, replace(migration, **kwargs)))
        return render._fold_zero_credit(render._groups(deck), DEFAULT_STYLE)

    summary, = folded(0)
    page, = summary["pages"]
    assert "os vencidos e a migração de 61 a 90 dias" in page.reading[0]
    assert "Referência da migração" in page.notes and "M−3" in page.reading[0]
    assert len(folded(.001)) == len(folded(0, caveat=("N/R em nov/26",))) == 3


def test_fund_table_preserves_unavailable_residual_and_zero_balances_separately():
    from services.portfolio_ppt_content import _metric_table

    months = ("ago/26", "set/26", "out/26", "nov/26")
    source = pd.DataFrame({"competencia": ["08/2026", "09/2026", "10/2026", "11/2026"],
                           "carteira_ex360": [10_000, 10_000, None, 10_000],
                           "npl_over90_ex360": [0., .1, None, 50.], "pdd_npl_over90_ex360_pct": [None, 10., None, 0.]})
    line = ChartSeries("1:pdd_npl_over90_ex360_pct", "Fundo", (None, None, None, 0.))
    original = source.copy()
    result = _metric_table((ChartBlock("Fundo", months, (line,)),), [("1", "Fundo", source, source, None)])
    assert result.frame.iloc[0].tolist() == ["Fundo", "N/A", "N/R", "N/D", 0.]
    pd.testing.assert_frame_equal(original, source)


@pytest.mark.parametrize("title", ["Rentabilidade · Retorno mensal por série · %", "PL por classe no informe de cotas · R$ milhões"])
def test_long_monthly_table_balances_its_tail_without_reordering_series(title):
    frame = pd.DataFrame({"Série": [f"Sênior {i}" for i in range(23)], "nov/26": list(range(23))})
    block = TableBlock(title, frame, {"nov/26": "percent:2"}, numeric_columns=("nov/26",))
    limit = render._measure(TableBlock(block.title, frame.iloc[:20], block.formats), DEFAULT_STYLE.content_width, DEFAULT_STYLE)
    left, right = render._split_table(block, DEFAULT_STYLE, height=limit)
    assert [len(left.frame), len(right.frame)] == [12, 11]
    pd.testing.assert_frame_equal(pd.concat([left.frame, right.frame]), frame)


def test_balanced_monthly_history_does_not_repeat_a_heading_on_the_last_page():
    from services.portfolio_ppt_content import SECTION_APPENDIX

    frame = pd.DataFrame({"Série": [f"Mezanino {i}" for i in range(41)], **{m: [1.] * 41 for m in MONTHS}})
    frame.loc[36:, "nov/26"] = None
    block = TableBlock("Rentabilidade · Retorno mensal por série · %", frame, {m: "percent:2" for m in MONTHS},
                       numeric_columns=MONTHS, compact=True)
    page = SlideSpec("Rentabilidade", "Fundo", (block,), section=SECTION_APPENDIX)
    slides = render._pack(list(render._items(page, DEFAULT_STYLE)), DEFAULT_STYLE)
    assert len(slides) == 3 and all(len(s) == 1 for s in slides)
    parts = [s[0]["full"].block.frame for s in slides]
    assert abs(len(parts[-1]) - len(parts[-2])) <= 1
    pd.testing.assert_frame_equal(pd.concat(parts), frame)


def test_dual_regulatory_panels_keep_observations_and_differences_with_the_rule():
    from services.portfolio_ppt_content import TERMS_TITLE

    labels = [f"Regra {i}" for i in range(14)]
    labels[6:8] = ["↳ Informe de nov/26", "↳ Diferença para a referência"]
    frame = pd.DataFrame({"Critério": labels, "A": ["texto"] * len(labels)})
    block = TableBlock(TERMS_TITLE, frame)
    page = SlideSpec("Documental", "A", (block,))
    def piece(start, end):
        part = TableBlock(TERMS_TITLE + (" (cont.)" if start else ""), frame.iloc[start:end])
        return render._Item(part, page, False, render._measure(part, render._half(DEFAULT_STYLE), DEFAULT_STYLE),
                            follows=bool(start))
    left, right = piece(0, 11), piece(11, 14)
    limit = left.height
    render._balance_terms([[left], [right]], DEFAULT_STYLE)
    assert left.height == right.height == limit
    assert len(left.block.frame) in (5, 8) and not right.block.frame.iat[0, 0].startswith("↳")
    pd.testing.assert_frame_equal(pd.concat([left.block.frame, right.block.frame]), frame)


def test_isolated_peak_next_to_the_latest_value_survives_if_vertically_separated():
    from services.portfolio_ppt_charts import _hidden_labels

    values = (.012, .011, .013, .015, .068, .016)
    assert 4 in _hidden_labels(values, slot=23, decimals=3)
    hidden = _hidden_labels(values, slot=23, decimals=3, y_scale=1500)
    assert 4 not in hidden and 5 not in hidden and 1 in hidden


def test_line_labels_stay_clear_of_steep_slopes_and_neighbouring_series():
    from services.portfolio_ppt_charts import _crosses_label

    roll = (0.,) * 6 + (.29, .22) + (0.,) * 5
    assert _crosses_label([roll], 7, .22, "t", 12, 30, 820)
    assert _crosses_label([roll], 7, .22, "b", 12, 30, 820)
    assert not _crosses_label([roll], 6, .29, "t", 12, 30, 820)
    assert _crosses_label([(1., 1.), (3., .8)], 1, 1., "t", 12, 30, 40)
    assert not _crosses_label([(1., 1.), (3., None)], 1, 1., "t", 12, 30, 40)
    slide = _slide(ChartBlock("Roll · %", MONTHS, (ChartSeries("roll", "Roll", roll),)))
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    labels = chart._chartSpace.xpath(".//c:dLbl/c:idx/@val")
    assert "6" in labels and "7" not in labels and "12" in labels
    assert tuple(chart.series[0].values) == roll


def test_first_return_near_zero_keeps_its_sign_clear_of_the_axis():
    values = (2.13, 7.61, 2.93, -3.08, -2.62, 6.20, 4.61, 3.59, 3.94, 3.81, 2.39, .73, -3.42)
    series = ChartSeries("retorno", "Subordinada", values, decimals=2)
    slide = _slide(ChartBlock("Retorno mensal · %", MONTHS, (series,)))
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    white = chart._chartSpace.xpath('.//c:dLbl[c:spPr/a:solidFill/a:srgbClr[@val="FFFFFF"]]//a:t/text()')
    assert white == ["2,13%"]
    assert tuple(chart.series[0].values) == values


def test_pdf_detects_a_line_crossing_an_unobstructed_text_box():
    from scripts.check_portfolio_decks import _check_line_labels

    words = [dict(text="0,22%", x0=718., x1=741., top=213., bottom=222.)]
    line = dict(stroke=True, fill=False, pts=[(699., 169.), (729., 228.), (760., 414.)])
    with pytest.raises(ValueError, match="linha sobre"):
        _check_line_labels(words, [line])
    _check_line_labels(words, [dict(line, pts=line["pts"][1:]), dict(line, fill=True),
                               dict(line, pts=[*line["pts"], line["pts"][0]])])
    axis = dict(line, pts=[(640., 218.), (855., 218.)])
    with pytest.raises(ValueError, match="eixo sobre"):
        _check_line_labels(words, [axis])
    backing = dict(fill=True, x0=714., x1=745., top=210., bottom=224., height=14.)
    _check_line_labels(words, [axis], [backing])


def test_coverage_discloses_the_only_known_value_and_both_off_scale_months():
    from services.portfolio_ppt_content import _limited_coverage

    def coverage(values):
        return _limited_coverage(ChartBlock("Cobertura · %", MONTHS, (ChartSeries("cov", "Cobertura", values),),
                                            kind="column"))

    single = coverage((None,) * 12 + (1234.5,))
    assert "1.234,5% em nov/26 (1 observação)" in single.text
    _, lines, _ = render._chart_notes(coverage((120.,) * 11 + (1234., 1567.)))
    assert "out/26 (1.234%) e nov/26 (1.567%)" in lines[0]


def test_repeated_high_coverage_keeps_its_trend_but_extreme_spikes_are_disclosed():
    from services.portfolio_ppt_content import _limited_coverage

    def coverage(values):
        return _limited_coverage(ChartBlock("Cobertura · %", MONTHS[-len(values):],
                                            (ChartSeries("cov", "Cobertura", values),), kind="column"))

    history = (118., 172., None, None, None, None, 1182., 1415., 1576., 1124., 1987., 2223., 985.)
    chart = next(s.chart for s in _slide(coverage(history)).shapes if s.has_chart)
    assert chart.value_axis.maximum_scale > 2223.
    assert tuple(chart.series[0].values) == history
    _, lines, cap = render._chart_notes(coverage((1175., 147193., 11693., 789., 492., 419.)))
    assert 1175. < cap < 11693. and "147.193%" in lines[0] and "11.693%" in lines[0]


def test_appendix_aligns_months_without_filling_missing_ratios_with_zero():
    from dataclasses import replace

    def history(months):
        data = pd.DataFrame({"Indicador": ["NPL > 90d ex-360"], **{month: [1.5] for month in months}})
        block = TableBlock("Atraso e provisão", data, {month: "percent:2" for month in months},
                           numeric_columns=tuple(months))
        return render._Item(block, None, True, 100, width=DEFAULT_STYLE.content_width)
    full = history(MONTHS)
    part = history(MONTHS[:7] + MONTHS[8:])
    aligned = render._align_months([full, part], DEFAULT_STYLE)
    b, layout = aligned[id(part)]
    assert layout[0] == aligned[id(full)][1][0]
    assert list(b.frame)[1:] == list(MONTHS) and "jun/26" not in part.block.frame
    assert render.format_cell(b.frame.at[0, "jun/26"], b.formats.get("jun/26", "text")) == "N/D"
    assert b.frame.at[0, "jul/26"] == 1.5
    assert not render._align_months([full, replace(part, height=20)], DEFAULT_STYLE)
    assert not render._align_months([full, history(MONTHS[-3:])], DEFAULT_STYLE)


def test_negative_ex360_does_not_borrow_the_previous_npl_or_imply_zero():
    from services.portfolio_ppt_content import _fund_comparison, _snapshot

    df = pd.DataFrame({"competencia": ["10/2026", "11/2026"], "carteira_ex360": [300., -.01],
                       "npl_over90_ex360": [300., 0.], "npl_over90_ex360_pct": [100., None],
                       "pdd_npl_over90_ex360_pct": [90., None]})
    funds = [(str(i), f"A{i}", df, df, pd.DataFrame()) for i in range(2)]
    comp = _fund_comparison(funds)
    assert comp.frame.at[0, "NPL > 90d ex-360 (%)"] == "N/D · base negativa"
    assert any("-0,01 em nov/26" in note for note in comp.notes)
    summary = _snapshot(funds[:1], SimpleNamespace())
    row = summary.frame.set_index("Indicador").loc["NPL > 90d ex-360"]
    assert row["Valor"] == "N/D · base negativa" and pd.isna(df.at[1, "npl_over90_ex360_pct"])


def test_short_return_summary_uses_the_row_under_its_bar_chart():
    chart = ChartBlock("Retorno em até 12 meses por série vs. CDI · %", ("A", "B"),
                       (ChartSeries("return_12m", "Retorno", (10., 13.)),), kind="bar")
    table = TableBlock("Retorno acumulado por série · %", pd.DataFrame({"Série": ["A", "B"], "12m": [10., 13.]}))
    page = SlideSpec("Rentabilidade", "Fundo", (chart, table), layout="panels")
    shelves, = render._pack(list(render._items(page, DEFAULT_STYLE)), DEFAULT_STYLE)
    plot, summary = render._place(shelves, DEFAULT_STYLE)
    assert plot.width == summary.width == DEFAULT_STYLE.content_width
    assert plot.y + plot.height < summary.y
    assert summary.y + summary.height <= DEFAULT_STYLE.content_bottom + .1
    assert render._display_text("FIDC ( SERVOPA)") == "FIDC (SERVOPA)"


def test_senior_cap_identifies_the_complementary_observed_share():
    from services.portfolio_ppt_content import _essential_terms

    field = "Subordinação mínima da sênior"
    data = pd.DataFrame([[field, "Sênior ≤ 81% do PL"], ["↳ Observado no informe de 11/2026", "26,8%"],
                         ["↳ Diferença para a referência", "+7,8 p.p. vs. 19%"]], columns=["Critério", "Fundo"])
    short = _essential_terms(data, (field,))
    assert short.iat[0, 1] == "Sênior ≤ 81% do PL · subordinação observada 26,8% (+7,8 p.p. vs. 19%)"


def test_issuance_copy_does_not_join_quota_amounts_or_ordinal_dates():
    from services.portfolio_ppt_content import _deck_units

    assert _deck_units("sêniorR$ 105 mi") == "sênior R$ 105 mm"
    assert _deck_units("Júnior2ªemissão") == "Júnior 2ª emissão"
    assert _deck_units("Sênior9ªsérie/9ªemissão") == "Sênior 9ª série/9ª emissão"
    assert _deck_units("mês1 ao95, saída no96ºmês, resgate328ºmês") == "mês 1 ao 95, saída no 96º mês, resgate 328º mês"
    assert _deck_units("CNPJ 37.294.759/0001-34, M96") == "CNPJ 37.294.759/0001-34, M96"
    assert _deck_units("mensais:18 parcelas") == "mensais: 18 parcelas"
    assert _deck_units("ato recente:3ª emissão júnior") == "ato recente: 3ª emissão júnior"
    assert _deck_units("mezz A/B/C3ª série") == "mezz A/B/C 3ª série"
    assert _deck_units("mezaninoA/B e júniorA/B") == "mezanino A/B e júnior A/B"
    assert _deck_units("júnior sujeita asubordinação eeventos") == "júnior sujeita à subordinação e a eventos"
    assert _deck_units("Juros por12 meses; principal+juros em12 parcelas mensais seguintes; prazo24 meses") == (
        "Juros por 12 meses e, em seguida, 12 parcelas mensais de principal e juros. Prazo de 24 meses")
    assert _deck_units("Mezanino A1ª") == "Mezanino A 1ª"
    assert _deck_units("Percentuais do mês1 ao95; saída no96ºmês; data de resgate328ºmês no texto") == (
        "Percentuais do mês 1 ao 95. O período de saída começa no 96º mês. O documento prevê o resgate no 328º mês")


def test_history_with_only_cdi_does_not_promise_a_spread_column():
    from services.portfolio_ppt_content import _monthly_with_year

    monthly = TableBlock("Mensal", pd.DataFrame({"Série": ["A"], "nov/26": [2.]}))
    rest = TableBlock("Ano", pd.DataFrame({"Série": ["A"], "CDI no ano (%)": [1.],
                                          "Spread sobre CDI no ano (% a.a.)": [None]}))
    combined, = _monthly_with_year({"monthly_block": monthly, "rest_block": rest})
    assert combined.title == "Retorno mensal e CDI no ano · %"
    assert list(combined.frame.columns) == ["Série", "nov/26", "CDI ano"]


@pytest.mark.parametrize("separate", [False, True])
def test_one_series_two_charts_share_the_row_above_the_summary(separate):
    bar = ChartBlock("Retorno", ("A", "CDI"), (ChartSeries("ret", "Retorno", (22., 14.)),), kind="bar")
    table = TableBlock("Retorno acumulado por série · %", pd.DataFrame({"Série": ["A"], "12m": [22.]}))
    line = ChartBlock("Retorno mensal", MONTHS, (ChartSeries("r", "A", tuple(range(13))),))
    groups = ((bar, table), (line,)) if separate else ((bar, table, line),)
    pages = [SlideSpec("Rentabilidade", "Fundo", blocks, layout="panels") for blocks in groups]
    items = [item for page in pages for item in render._items(page, DEFAULT_STYLE)]
    shelves, = render._pack(items, DEFAULT_STYLE)
    left, right, summary = render._place(shelves, DEFAULT_STYLE)
    assert left.chart and right.chart and left.y == right.y and left.height == right.height
    assert left.x < right.x and summary.width == DEFAULT_STYLE.content_width
    assert left.y + left.height < summary.y
    assert summary.y + summary.height == pytest.approx(DEFAULT_STYLE.content_bottom)


@pytest.mark.parametrize("boundary", [False, True])
def test_short_cohort_matrix_is_full_width_under_the_two_arrears_charts(boundary):
    series = ChartSeries("npl", "Até 30d", (.01, .02, .03, .04, .05))
    plots = (ChartBlock("Vencidos", MONTHS[-5:], (series,), kind="bar"),
             ChartBlock("Aging", MONTHS[-5:], (series,), kind="stacked"))
    table = TableBlock("Safras · atraso em M1–M3 / a vencer em 30 dias na origem · %", pd.DataFrame({
        "Safra": ["ago/26", "set/26"], "M1": [25.3, 32.1], "M2": [25.3, 27.7], "M3": [25.3, None]}))
    pages = (SlideSpec("Atraso e provisão", "Fundo", plots, layout="panels"),
             SlideSpec("Migração e safras", "Fundo", (table,), layout="panels"))
    items = [item for page in pages for item in render._items(page, DEFAULT_STYLE)]
    if boundary:
        items.insert(2, render._Item(None, None, False, 0.))
    shelves, = render._pack(items, DEFAULT_STYLE)
    assert len(shelves) == (2 if boundary else 1)
    left, right, matrix = render._place(shelves, DEFAULT_STYLE)
    assert left.chart and right.chart and left.y == right.y and left.height == right.height
    assert left.y + left.height < matrix.y
    assert matrix.width == DEFAULT_STYLE.content_width
    assert matrix.y + matrix.height == pytest.approx(DEFAULT_STYLE.content_bottom)


def test_isolated_arrears_peak_keeps_the_remaining_months_and_unrounded_bucket_total():
    short = ChartSeries("X:npl_1_90_pct", "1–90 dias", (.004, None, .01) + (.024,) * 10)
    long = ChartSeries("X:npl_91_360_pct", "91–360 dias", (.004, .1, 20.14) + (.045,) * 10)
    block = ChartBlock("NPL por faixa / carteira ex-360 · %", MONTHS, (short, long), kind="stacked")
    tables = [s.table for s in _slide(block).shapes if s.has_table]
    assert len(tables) == 2
    assert [c.text for c in tables[0].rows[3].cells][:4] == ["1–360 dias", "0,01%", "N/D", "20,15%"]
    assert tables[0].cell(1, 1).text == "<0,01%"
    assert tables[1].cell(3, 6).text == "0,07%"
    normal = ChartSeries("X:npl_91_360_pct", "91–360 dias", tuple(range(13)))
    ordinary = ChartBlock(block.title, MONTHS, (short, normal), kind="stacked")
    assert any(s.has_chart for s in _slide(ordinary).shapes)


def test_cohort_does_not_jump_over_an_unreported_cycle():
    from services.portfolio_ppt_content import _cohort_matrix, _prune_empty, NOT_YET

    monitor = pd.DataFrame({"competencia": ["01/2026", "03/2026", "04/2026"], "carteira_bruta": [10e6] * 3})
    source = pd.DataFrame([{"cohort": m, "cohort_dt": pd.Timestamp(f"2026-0{m}-01"),
                            "mes_ciclo": c, "denominador": 5e6, "valor_pct": rate}
                           for m, c, rate in [(1, "M1", 4.), (1, "M3", 2.), (3, "M1", 1.)]])
    data = _cohort_matrix(source, recent=False, monitor=monitor)
    item, _ = _prune_empty(TableBlock("Safras", data, numeric_columns=("M1", "M2", "M3")))
    assert list(item.frame) == ["Safra", "M1", "M2", "M3"]
    assert pd.isna(item.frame.at[0, "M2"]) and item.frame.at[1, "M2"] == NOT_YET
    assert item.frame.at[0, "M3"] == 2.
    rendered, = render._table_chunks(item, DEFAULT_STYLE)
    assert list(rendered.frame) == ["Safra", "M1", "M2", "M3"]


def test_short_issuance_list_shares_width_with_longer_terms_only_when_both_fit():
    issues = TableBlock("Emissões documentadas", pd.DataFrame({"Série": ["Sr.", "Mez", "Sub"], "R$ MM": [8, 1, 1]}))
    terms = TableBlock("Condições do regulamento", pd.DataFrame({"Critério": list("ABCDEFGHIJK"), "Fundo": ["Dado"] * 11}))
    page = SlideSpec("Documental", "Fundo", (issues, terms), layout="panels")
    shelves, = render._pack(list(render._items(page, DEFAULT_STYLE)), DEFAULT_STYLE)
    first, second = render._place(shelves, DEFAULT_STYLE)
    assert first.width == second.width == DEFAULT_STYLE.content_width
    assert first.y + first.height < second.y
    assert second.y + second.height <= DEFAULT_STYLE.content_bottom + .1


def test_residual_legend_belongs_to_the_slide_that_uses_it():
    from services.portfolio_ppt_content import NOT_REPRESENTATIVE, _with_legend

    blocks = tuple(TableBlock(label, pd.DataFrame({"Indicador": ["Var."], "nov/26": [v]}))
                   for label, v in (("A", "N/R"), ("B", "N/D")))
    page = _with_legend(SlideSpec("Apêndice", "Fundo", blocks))
    first, second = render._items(page, DEFAULT_STYLE)
    assert NOT_REPRESENTATIVE in render._slide_spec(page.title, [first], page).caveat
    assert NOT_REPRESENTATIVE not in render._slide_spec(page.title, [second], page).caveat


def test_series_history_keeps_gaps_but_cdi_does_not_extend_it():
    from services.portfolio_ppt_content import _prune_empty

    data = pd.DataFrame({"Série": ["A"], "abr/26": [1.], "mai/26": [None], "jun/26": [0.],
                         "jul/26": [None], "CDI ano": [5.]})
    item, _ = _prune_empty(TableBlock("Retorno mensal e CDI no ano · %", data, numeric_columns=tuple(data.columns[1:])))
    assert list(item.frame) == ["Série", "abr/26", "mai/26", "jun/26", "CDI ano"]
    rendered, = render._table_chunks(item, DEFAULT_STYLE)
    assert list(rendered.frame) == list(item.frame)


def test_continued_monthly_rows_align_benchmarks_and_do_not_promise_a_missing_spread():
    def history(columns, suffix):
        data = pd.DataFrame({"Série": ["Sênior"], **{m: [1.3] for m in columns}})
        block = TableBlock("Rentabilidade · Retorno mensal e CDI no ano · %" + suffix, data,
                           numeric_columns=tuple(columns))
        return render._Item(block, None, True, 95, width=DEFAULT_STYLE.content_width)
    top = history(MONTHS[:-1], "")
    bottom = history((*MONTHS, "CDI ano"), " (cont.)")
    aligned = render._align_months([top, bottom], DEFAULT_STYLE)
    a, b = aligned[id(top)], aligned[id(bottom)]
    assert list(a[0].frame) == list(b[0].frame) and a[1][0] == b[1][0]
    assert pd.isna(a[0].frame.at[0, "nov/26"]) and pd.isna(a[0].frame.at[0, "CDI ano"])
    assert render._monthly_section(top.block).title == "Rentabilidade · Retorno mensal por série · %"
    assert render._monthly_section(b[0]).title == bottom.block.title


def test_only_outsized_peaks_are_capped_and_hatched_in_the_powerpoint_chart():
    def plot(values):
        return _slide(ChartBlock("Cobertura · %", MONTHS[-len(values):],
                                 (ChartSeries("cov", "Cobertura", values),), kind="column", limit=1000.))

    regular = plot((112., 105., 118., 111., 120., 115., 240.))
    assert next(s.chart for s in regular.shapes if s.has_chart).value_axis.maximum_scale > 240.
    assert not any("limitado" in s.text for s in regular.shapes if s.has_text_frame)
    values = (120.,) * 11 + (1234., 1567.)
    slide = plot(values)
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert tuple(chart.series[0].values) == values
    assert chart._chartSpace.xpath(".//c:dPt[c:spPr/a:pattFill]/c:idx/@val") == ["11", "12"] or (
        set(chart._chartSpace.xpath(".//c:dPt[c:spPr/a:pattFill]/c:idx/@val")) == {"11", "12"})
    assert any("hachuradas em out/26 (1.234%) e nov/26 (1.567%)" in s.text for s in slide.shapes if s.has_text_frame)


def test_duration_uses_the_singular_for_one_month():
    from services.portfolio_ppt_content import _snapshot

    df = pd.DataFrame([dict(competencia="2026-11-01", duration_months=1.)])
    snapshot = _snapshot([("x", "F", df, df, pd.DataFrame())], None)
    assert snapshot.frame.set_index("Indicador").at["Duration estimada", "Valor"] == "1,0 mês"


def test_synthesis_uses_only_the_same_month_and_never_ranks_a_zero_tie():
    from services.portfolio_ppt_content import _synthesis

    def scope(name, values, book=100.):
        months = ["10/2026", "11/2026"][:len(values)]
        df = pd.DataFrame({"competencia": months, "npl_over90_ex360_pct": values, "carteira_ex360": book})
        return name, name, df, df, pd.DataFrame()

    main = scope("Consolidado", [.001, 0.])
    funds = [scope("A", [9., 0.]), scope("B", [1., 0.]), scope("Antigo", [99.]),
             scope("Ausente", [2., None]), scope("Sem carteira", [1., 0.], 0.),
             scope("Negativo", [1., 1.], -1.)]
    blocks, reading = _synthesis([main, *funds])
    assert reading == "Em nov/26, o NPL > 90d ex-360 foi zero nos 2 fundos com base válida."
    assert len(blocks) == 1
    npl = blocks[0].frame.set_index("Indicador").loc["NPL > 90d ex-360"]
    assert npl["Mínimo"] == "0,00% · nov/26" and npl["Máximo"] == "<0,01% · out/26"
    blocks, reading = _synthesis([main, *funds, scope("C", [0., .001])])
    assert not reading
    assert blocks[1].frame.iloc[0].tolist() == ["NPL > 90d ex-360", "3", "0,00% · 2 fundos", "<0,01% · C"]


def test_synthesis_keeps_the_month_of_valid_ratios_and_the_monitor_cut():
    from services.portfolio_ppt_content import _synthesis
    from services.portfolio_ppt_materiality import presentation_frame

    data = pd.DataFrame(dict(competencia=["07/2026", "08/2026", "09/2026", "10/2026", "11/2026"],
                             carteira_ex360=10_000_000., npl_over90_ex360=[1e6, 1e6, 15., 0., None],
                             pdd_npl_over90_ex360_pct=[110., 107., 67000., None, None]))
    credit = pd.DataFrame(dict(competencia=["10/2026", "11/2026"], carteira_ex360=[120., 134.]))
    blocks, reading = _synthesis([("X", "X", presentation_frame(data), credit, pd.DataFrame())])
    assert not reading and len(blocks) == 1
    summary = blocks[0].frame.set_index("Indicador")
    assert summary.at["Carteira bruta ex-360", "Último valor válido"] == "R$ 134,00 · nov/26"
    assert summary.loc["Cobertura PDD / NPL > 90d ex-360"].tolist() == [
        "2", "107,00% · ago/26", "110,00% · jul/26", "107,00% · ago/26"]


def test_synthesis_reports_constant_zero_rates_once_and_excludes_missing_denominators():
    from services.portfolio_ppt_content import _synthesis

    data = pd.DataFrame(dict(competencia=["10/2026", "11/2026", "12/2026"],
                             carteira_ex360=[120., 134., None], pl_total=120.))
    credit = data[["competencia"]].assign(npl_over90_ex360_pct=0., npl_over1_ex360_pct=0.)
    blocks, reading = _synthesis([("X", "X", data, credit, pd.DataFrame())])
    assert "1 a 360 e de 91 a 360 dias foram zero nos 2 meses com base até nov/26" in reading
    assert list(blocks[0].frame["Indicador"]) == ["PL total", "Carteira bruta ex-360"]
    credit.at[1, "npl_over1_ex360_pct"] = .001
    blocks, reading = _synthesis([("X", "X", data, credit, pd.DataFrame())])
    assert reading.startswith("O NPL > 90d ex-360 foi zero") and len(blocks[0].frame) == 3


def test_synthesis_does_not_split_extrema_and_their_dates_into_separate_tables():
    from services.portfolio_ppt_content import _synthesis

    def scope(name, months):
        frame = pd.DataFrame(dict(competencia=["10/2026", "11/2026"], duration_months=months,
                                  pl_total=[326_000_000., 618_000_000.], carteira_ex360=[180_000_000., 200_000_000.],
                                  npl_over90_ex360_pct=months, npl_over1_ex360_pct=months,
                                  pdd_npl_over90_ex360_pct=[100., months[-1] * 100],
                                  subordinacao_total_ex360_pct=months))
        return name, name, frame, frame, pd.DataFrame()

    blocks, _ = _synthesis([scope("Consolidado", [15., 13.]), scope("A", [10., 11.]), scope("B", [20., 15.])])
    page = SlideSpec("Síntese", "", tuple(blocks))
    items = list(render._items(page, DEFAULT_STYLE))
    assert [list(i.block.frame) for i in items] == [list(b.frame) for b in blocks]
    assert len(render._pack(items, DEFAULT_STYLE)) == 1


def test_inline_nav_only_combines_compatible_histories_and_keeps_notes_and_gaps():
    from services.portfolio_ppt_content import _Row, _inline_capital, _rows_block

    base = _rows_block("PL e carteira", "R$", [_Row("PL", {"out/26": 3e6, "nov/26": 2e6})], ["Base"])
    quotas = _rows_block("PL por classe no informe de cotas", "R$", [_Row("Sênior", {"out/26": 2e6})], ["Cotas"])
    merged, = _inline_capital([base, quotas])
    assert merged.notes == ("Base", "Cotas")
    assert merged.frame.at[1, "Indicador"] == "Sênior · informe de cotas"
    assert merged.frame.at[1, "out/26"] == 2e6 and pd.isna(merged.frame.at[1, "nov/26"])
    assert not quotas.frame.columns.isin(["nov/26"]).any() and len(base.frame) == 1
    for month, value in (("out/26", 2e3), ("set/26", 2e6)):
        incompatible = _rows_block("PL por classe no informe de cotas", "R$", [_Row("Sênior", {month: value})])
        assert len(_inline_capital([base, incompatible])) == 2


def test_inline_series_moves_the_complete_pair_of_charts_with_the_monthly_table():
    chart = ChartBlock("Retorno mensal", MONTHS, (ChartSeries("s", "Sênior", tuple(range(13))),))
    summary = TableBlock("Retorno acumulado por série", pd.DataFrame({"Série": ["A", "B"], "12m": [1., 2.]}))
    details = TableBlock("Retorno mensal por série", pd.DataFrame({"Série": ["A", "B"], **{m: [1., 2.] for m in MONTHS}}))
    top = SlideSpec("Rentabilidade", "", (chart, summary), layout="panels")
    bottom = SlideSpec("Rentabilidade", "", (chart, chart), layout="panels")
    table = SlideSpec("Rentabilidade", "", (details,), inline_tables=True)
    items = [i for page in (top, bottom, table) for i in render._items(page, DEFAULT_STYLE)]
    pages = render._pack(items, DEFAULT_STYLE)
    assert len(pages) == 2 and pages[-1][0]["full"] is items[-1]
    render._balance_last_tables(pages, DEFAULT_STYLE, items)
    assert len(pages[-1]) == 2 and pages[-1][-1]["full"] is items[-1]
    assert all(len(col) == 1 and col[0].page is bottom for col in pages[-1][0]["cols"])
    assert all(len(col) == 1 and col[0].page is top for col in pages[0][0]["cols"])


@pytest.mark.parametrize("count", [2, 3])
def test_inline_migration_uses_a_header_only_if_both_notes_fit_on_the_arrears_slide(count):
    from services.portfolio_ppt_content import DeckSpec, TextBlock

    balances = TableBlock("NPL", pd.DataFrame({"Indicador": ["1–30", "31–60", "61–90"],
                                               **{m: [1., 2., 3.] for m in MONTHS}}))
    arrears = SlideSpec("Atraso e provisão", "Fundo", (balances,) * count, inline_tables=True)
    notes = (TextBlock("Safras", "Taxa zero nas observações disponíveis de 1 safra."),
             TextBlock("Roll 61–90 dias / carteira a vencer 3 meses antes · %", "zero nos meses com base de cálculo."))
    migration = SlideSpec("Migração e safras", "Fundo", notes, notes=("Origem da safra",))
    groups = render._groups(DeckSpec("", "", (), (arrears, migration)))
    merged, = render._merge_small_themes(groups, DEFAULT_STYLE)
    assert len(render._pack(merged["items"], DEFAULT_STYLE)) == 1
    assert merged["items"][-1].page.notes == migration.notes
    if count == 2:
        table = merged["items"][-1].block
        assert list(table.frame["Histórico no período"]) == [n.text for n in notes]
    else:
        assert tuple(i.block for i in merged["items"][-2:]) == notes


def test_sporadic_arrears_report_actual_months_and_require_known_zeros():
    from services.portfolio_ppt_content import _sporadic_arrears

    def history(values):
        return ChartBlock("Vencidos de 1 a 360 dias / carteira ex-360 · %", MONTHS,
                          (ChartSeries("all", "1–360 dias", values),), kind="column")
    sparse = history((0., 1.25, None) + (0.,) * 9 + (.003,))
    text = _sporadic_arrears(sparse).text
    assert "1,25% em dez/25" in text and "<0,01% em nov/26" in text
    assert "demais meses com dados" in text
    for values in ((0., 1.25) + (None,) * 11, (1., 2., 3.) + (0.,) * 10,
                   (0.,) * 13, (-1.,) + (0.,) * 12):
        block = history(values)
        assert _sporadic_arrears(block) is block
