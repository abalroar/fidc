"""Portfolio-level decisions without a local cache, model, network or real borrower data."""

import pandas as pd
import pytest

from services.portfolio_ppt_charts import _hidden_labels
from services.portfolio_ppt_content import (
    _Row, ChartBlock, TableBlock, TextBlock, _roll_panel, _theme_tables,
)
from services.portfolio_ppt_export import _table_chunks, format_cell
from services.portfolio_ppt_materiality import (
    NOT_YET, coverage_status, presentation_frame, provision_below_write_off, separate_scales, single_class,
)
from services.portfolio_ppt_style import DEFAULT_STYLE


def test_coverage_summary_prints_actual_range_and_distinguishes_empty_books():
    from services.portfolio_ppt_content import _coverage_breakdown

    frame = pd.DataFrame({"_coverage": ["", "", "N/A", "N/A"], "carteira_ex360": [10, 20, 0, 100],
                          "pdd_npl_over90_ex360_pct": [20., 45., None, None]})
    result = _coverage_breakdown(frame).frame.set_index("NPL > 90d")
    assert result.at["Material", "PDD / NPL"] == "20,0% a 45,0%"
    assert result.at["Sem carteira", "Meses"] == result.at["Zero", "Meses"] == 1


@pytest.mark.parametrize(("den", "pct", "status"), [
    (None, None, ""), (0, 0, "N/A"), (.09, .01, "N/R"), (3., .004, "N/R"),
    (500., .005, ""), (None, .0049, "N/R"), (-2., -.01, "N/D"),
])
def test_denominator_not_ratio_decides_coverage(den, pct, status):
    assert coverage_status({"npl_over90_ex360": den, "npl_over90_ex360_pct": pct}) == status
    assert coverage_status({"inadimplencia_total": den, "inadimplencia_pct": pct}, ime=True) == status


def test_raw_amount_takes_priority_over_rounded_share_and_percentages_do_not_round_down_to_zero():
    assert coverage_status({"npl_over90_ex360": 500., "carteira_ex360": 10_000_000., "npl_over90_ex360_pct": 0.}) == ""
    assert format_cell(0.000001, "percent:2") == "<0,01%"
    assert format_cell(0., "percent:2") == "0,00%"
    assert format_cell(.06, "money_value:2") == "<0,01"
    assert format_cell(-.0004, "percent:2") == ">−0,01%"


def test_class_reconciliation_uses_components_and_keeps_the_raw_tables():
    # The precomputed class total can equal NAV even when its terms do not.
    base = pd.DataFrame({
        "competencia": ["11/2024", "12/2024", "01/2025", "02/2025"],
        "pl_total": [30e6, 59.5e6, 60e6, 62e6], "pl_total_classes": [30e6, 59.5e6, 60e6, 62e6],
        "pl_senior": [0., 0., 40e6, 40e6], "pl_mezzanino": [0.] * 4,
        "pl_subordinada_strict": [61e6, 121e6, 20e6, 22e6],
        "subordinacao_total_ex360_pct": [202.87, 203.35, 33.3, 35.5],
        "npl_over90_ex360": [.06, .09, 0., 2_000.], "carteira_ex360": [50e6, 50e6, 50e6, 20e6],
        "pdd_npl_over90_ex360_pct": [478115333., 385842422., None, 1500.],
    })
    original = base.copy()
    filtered = presentation_frame(base)
    assert filtered["subordinacao_total_ex360_pct"].dropna().tolist() == [33.3, 35.5]
    assert filtered["pdd_npl_over90_ex360_pct"].dropna().tolist() == [1500.]
    assert filtered["pl_total"].equals(base["pl_total"])
    tables, _, _ = _theme_tables(base, base)
    pl = next(t for t in tables["estrutura"] if t.title.startswith("Subordinação"))
    assert pl.frame.at[0, "dez/24"] == 203.35 and pl.cell_colors[(0, "dez/24")] == "bad"
    npl = next(t for t in tables["atraso"] if "Cobertura" in " ".join(t.frame.Indicador))
    assert npl.frame.iloc[0, 1:].tolist() == ["N/R", "N/R", "N/A", 1500.]
    assert "385842422" in " ".join(npl.notes)
    pd.testing.assert_frame_equal(base, original)


def test_different_orders_of_magnitude_separate_and_a_residual_roll_is_a_sentence():
    months = ["mai/26", "jun/26", "jul/26"]
    def row(*v):
        return _Row("nome", dict(zip(months, v, strict=True)))

    assert separate_scales(row(14., 13., 14.2).values.values(), row(.28, .19, .26).values.values())
    note = _roll_panel({"roll_61_90_m3_pct": row(0., .016, .002)}, "X")
    assert isinstance(note, TextBlock) and "0,016%" in note.text and "jun/26" in note.text
    assert isinstance(_roll_panel({"roll_61_90_m3_pct": row(0., .05, .002)}, "X"), ChartBlock)


def test_provision_smaller_than_the_written_off_balance_is_not_a_zero_coverage():
    row = {"pdd_total": 15.62e6, "pdd_ex360": 0., "npl_over360": 22.16e6, "npl_over90_ex360": 39.56e6, "npl_over90_ex360_pct": 2.35}
    assert provision_below_write_off(row) and coverage_status(row) == "N/D"
    # A real zero, a residue left after the write-off and an empty ratio keep their state.
    assert not provision_below_write_off({**row, "pdd_total": 0.})
    assert not provision_below_write_off({**row, "pdd_total": 30e6, "pdd_ex360": 7.84e6})
    assert not provision_below_write_off({**row, "npl_over90_ex360": 0.})


def test_unavailable_provision_precedes_residual_balance_in_chart_and_appendix():
    from services.portfolio_ppt_content import TableBlock, _annotate_ratios

    row = dict(competencia="11/2025", pdd_total=645193.21, pdd_ex360=0., npl_over360=3145454.25,
               npl_over90_ex360=73045.69, carteira_ex360=3274120818.24, pdd_npl_over90_ex360_pct=0.)
    data = pd.DataFrame([row])
    assert coverage_status(row) == "N/D"
    assert coverage_status(dict(row, npl_over90_ex360=0.)) == "N/A"
    assert coverage_status(dict(row, pdd_total=4e6, pdd_ex360=854545.75)) == "N/R"
    assert presentation_frame(data).at[0, "_coverage"] == "N/D"
    block = TableBlock("Atraso", pd.DataFrame({"Indicador": ["Cobertura PDD / NPL > 90d ex-360"], "nov/25": [0.]}))
    shown = _annotate_ratios(block, data, data)
    assert shown.frame.at[0, "nov/25"] == "N/D"
    assert not any("razão calculada" in n for n in shown.notes)


@pytest.mark.parametrize(("senior", "mezzanine", "junior", "expected"), [
    (100., 0., 0., True), (0., 0., 100., True), (0., 100., 0., True), (70., 0., 30., False), (0., 40., 60., False)])
def test_one_class_has_no_subordination_to_show(senior, mezzanine, junior, expected):
    row = {"pl_total": 100., "pl_senior": senior, "pl_mezzanino": mezzanine, "pl_subordinada_strict": junior}
    assert single_class(row) is expected
    view = presentation_frame(pd.DataFrame([{**row, "competencia": "11/2026", "subordinacao_total_pct": 100. - senior}]))
    assert ("_single_class" in view and bool(view["_single_class"].iloc[0])) is expected
    assert pd.isna(view["subordinacao_total_pct"].iloc[0]) is expected


def test_label_thinning_keeps_first_last_and_material_peaks():
    values = [0.] * 25
    values[5], values[19] = 2.25, .64
    hidden = _hidden_labels(values, slot=16., decimals=2)
    assert set(range(25)) - hidden == {0, 5, 19, 24}
    assert len(_hidden_labels([100.] * 25, slot=16., decimals=0)) == 23


def test_horizontal_monthly_table_slices_drop_series_without_a_single_value():
    labels = [f"{m:02d}/2025" for m in range(1, 13)] + [f"{m:02d}/2026" for m in range(1, 13)]
    frame = pd.DataFrame({"Série": ["A", "B"], **{m: [1., None if i >= 12 else 2.] for i, m in enumerate(labels)}})
    table = TableBlock("Retorno", frame, {m: "percent:2" for m in labels}, numeric_columns=tuple(labels))
    chunks = _table_chunks(table, DEFAULT_STYLE)
    assert len(chunks) >= 2 and chunks[0].frame["Série"].tolist() == ["A", "B"]
    assert chunks[-1].frame["Série"].tolist() == ["A"]


def test_growth_on_economically_residual_cash_balance_does_not_distort_the_appendix():
    from services.portfolio_ppt_materiality import residual_growth
    from services.portfolio_ppt_content import _theme_tables

    assert residual_growth(580451797.66, 41759119500.0)
    assert residual_growth(15., 2900.)  # initial positive amount of 50 cents
    assert not residual_growth(647619631.93, 1881.298)
    assert not residual_growth(0., -100.)
    rows = pd.DataFrame({
        "competencia": ["08/2026", "11/2026"],
        "carteira_ex360": [580451797.66, 647619631.93],
        "carteira_ex360_yoy_pct": [41759119500.0, 1881.298],
    })
    blocks, _, _ = _theme_tables(pd.DataFrame(), rows)
    growth = next(b for b in blocks["estrutura"] if "crescimento" in b.title)
    assert growth.frame["ago/26"].iloc[0] == "N/R"
    assert growth.frame["nov/26"].iloc[0] == pytest.approx(1881.298)
    assert rows["carteira_ex360_yoy_pct"].iat[0] == 41759119500.
    assert any("0,005%" in n for n in growth.notes)


def test_pruning_omits_an_empty_internal_column_and_retains_zero_and_non_applicability():
    from services.portfolio_ppt_content import TableBlock, _prune_empty

    frame = pd.DataFrame({"Classe": ["Júnior", "Sênior"], "jan/26": [0., None],
                          "fev/26": [None, None], "mar/26": ["N/A", None]})
    result, omitted = _prune_empty(TableBlock("Retorno", frame, numeric_columns=tuple(frame.columns[1:])))
    assert list(result.frame.columns) == ["Classe", "jan/26", "mar/26"]
    assert result.frame.iloc[0].to_list() == ["Júnior", 0., "N/A"]
    assert any("fev/26" in message for message in omitted)


def test_monthly_class_distribution_uses_each_series_once_and_no_disjoint_windows():
    from services.portfolio_ppt_content import TableBlock
    from services.portfolio_return_distribution import by_class
    from services.fund_return_matrix import RETURN_TRAILING_12M_COLUMN, RETURN_TRAILING_12M_CDI_COLUMN

    months = ("out/26", "nov/26")
    complete = ("12/2025", *(f"{m:02d}/2026" for m in range(1, 12)))
    series = pd.DataFrame({"Série": ["Sênior", "Sênior", "Júnior"], "out/26": [0., 3., -4.], "nov/26": [2., 6., None]})
    series.attrs["series_keys"] = ("a", "b", "c")
    raw = pd.DataFrame({"class_key": ["a", "b", "c"], "class_macro": ["senior", "senior", "mezzanino"]})
    data = {"monthly_block": TableBlock("Mensal", series, numeric_columns=months), "history": raw,
            "matrix": pd.DataFrame({RETURN_TRAILING_12M_COLUMN: [15., 92., 8.],
                                    RETURN_TRAILING_12M_CDI_COLUMN: [14., 23., 13.]}),
            "windows": (complete, ("01/2025", *complete[1:]), complete[:-1])}
    sr, mez = by_class({"f": data}, months, "11/2026")
    assert sr.medians == (1.5, 4.) and sr.counts == (2, 2)
    assert sr.annual == (15.,) and sr.annual_cdi == 14.
    assert mez.name == "Mezanino" and mez.latest == () and mez.medians == (-4., None)
    assert not mez.annual and mez.annual_cdi is None
    from services.portfolio_ppt_content import _recent_return_medians
    compact = _recent_return_medians({"f": data})
    assert compact.frame["Séries por mês"].tolist() == ["2", "0 a 1"]
    assert compact.frame.at[0, "out/26"] == 1.5
    assert pd.isna(compact.frame.at[1, "nov/26"])


def test_documentary_slice_keeps_sections_with_facts_only_and_notes_omissions():
    from services.portfolio_ppt_content import TableBlock
    from services.portfolio_ppt_export import _visible_slice

    frame = pd.DataFrame({"Tema": ["Limites", "Grupo", "Atraso", "NPL"],
                          "Fundo": ["", "Não localizado", "", "0%"]})
    source = TableBlock("Regulamento", frame, section_rows=(0, 2))
    piece = _visible_slice(source, remove_rows=True)
    assert piece.frame.index.tolist() == [2, 3] and piece.frame.iat[-1, 1] == "0%"
    assert "Grupo" in piece.notes[-1] and len(frame) == 4


def test_last_vertical_piece_omits_unavailable_maturities():
    frame = pd.DataFrame({"Safra": ["jul/26", "ago/26", "set/26"], "M1": [0., .1, .2], "M4": [None] * 3})
    fragment = TableBlock("Safras (cont.)", frame, numeric_columns=("M1", "M4"))
    result, = _table_chunks(fragment, DEFAULT_STYLE)
    assert list(result.frame) == ["Safra", "M1"] and result.frame.iat[0, 1] == 0
    assert "M4" in result.notes[-1] and "M4" in frame


def test_credit_text_moves_to_free_space_without_replacing_absence_by_zero():
    from services.portfolio_ppt_content import DeckSpec, SlideSpec, TextBlock, THEME_TITLES
    from services.portfolio_ppt_export import _render

    position = TableBlock("Fundo", pd.DataFrame({"Indicador": ["PL"], "Valor": ["R$ 1 MM"]}), snapshot=True)
    credit = THEME_TITLES["atraso"]
    pages = (SlideSpec("Snapshot", "Fundo", (position,)), SlideSpec(credit, "Fundo", (
        TextBlock("Provisão", "Sem dados no período."), TextBlock("NPL", "Zero em dez/26.")), section=credit))
    prs, _ = _render(DeckSpec("Fundo", "dez/26", (), pages), DEFAULT_STYLE)
    assert len(prs.slides) == 2
    tables = [shape.table for shape in prs.slides[1].shapes if shape.has_table]
    assert len(tables) == 2
    assert [row.cells[1].text for row in list(tables[1].rows)[1:]] == ["Sem dados no período.", "Zero em dez/26."]


def test_material_coverage_over_ten_times_is_real_and_only_the_axis_is_limited():
    from pptx import Presentation
    from services.portfolio_ppt_content import ChartSeries
    from services.portfolio_ppt_export import _chart

    assert coverage_status({"npl_over90_ex360": 5000, "carteira_ex360": 1e6}) == ""
    block = ChartBlock("Cobertura", ("set/26", "out/26", "nov/26"),
                       (ChartSeries("pdd", "Cobertura", (200., 250., 1120.)),), kind="column", limit=1000.)
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    _chart(slide, block, 30, 100, 438, 180, DEFAULT_STYLE)
    chart = next(s.chart for s in slide.shapes if s.has_chart)
    assert chart.value_axis.maximum_scale == 1000
    assert chart.series[0].values[-1] == 1120.


def test_history_coverage_refers_to_the_selected_funds_not_the_cache():
    from services.portfolio_ppt_content import _perimeter

    monthly = pd.DataFrame({"competencia": ["11/2026", "10/2026"], "funds_present_count": [76, 77],
                            "funds_expected_count": [100, 100]})
    caption, counts = _perimeter(monthly, requested=101)
    assert caption == "Consolidado com 77 fundos em out/26 e 76 de 101 em nov/26."
    assert "77 de 101" in counts[0]
    assert not _perimeter(monthly, requested=1)[0]


def test_shared_scale_that_would_hide_positive_balances_uses_monthly_table():
    from services.portfolio_ppt_content import ChartSeries, _metric_table

    charts = tuple(ChartBlock(f"Fundo {i}", ("out/26", "nov/26"),
                              (ChartSeries("npl_over90_ex360_pct", "NPL", amounts),),
                              axis_range=(0., 20.)) for i, amounts in enumerate(((0., .013), (.002, .02), (0., 20.))))
    block = _metric_table(charts)
    assert block.frame.at[0, "nov/26"] == .013
    assert format_cell(block.frame.at[0, "nov/26"], block.formats["nov/26"]) == "0,013%"
    assert format_cell(block.frame.at[0, "out/26"], block.formats["out/26"]) == "0,000%"


def test_senior_share_uses_actual_monthly_balance_not_the_documents_complement():
    from services.portfolio_ppt_content import _position_at_deck_month
    original = {"Posição documental": "dez/26", "PL documental": "2.000", "Cotas sênior / PL": "90%"}
    monthly = pd.DataFrame([{"competencia": "01/2026", "pl_total": 1000., "pl_senior": 810.,
                             "carteira_liquida": 920., "subordinacao_total_pct": 18.5}])
    shown = _position_at_deck_month(original, "dez/26", monthly, single_fund=False)
    assert shown["Posição"] == "jan/26" and shown["Cotas sênior / PL"] == "81,0%"
    assert shown["Mezanino e subordinadas / PL"] == "18,5%"
    missing = _position_at_deck_month(original, "dez/26", monthly.drop(columns="pl_senior"), single_fund=True)
    assert "Cotas sênior / PL" not in missing


def test_a_compact_long_history_keeps_each_date_with_a_coarser_native_axis():
    from datetime import date
    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Pt
    from services.portfolio_ppt_charts import month_categories, category_axis
    from services.portfolio_ppt_content import _month

    labels = [_month(x) for x in pd.date_range("2024-11-01", "2026-11-01", freq="MS")]
    data = CategoryChartData()
    month_categories(data, labels, width=210.)
    data.add_series("Série", list(range(25)))
    assert data.categories[0].label == date(2024, 11, 1)
    assert data.categories[-1].label == date(2026, 11, 1)
    deck = Presentation()
    slide = deck.slides.add_slide(deck.slide_layouts[6])
    chart = slide.shapes.add_chart(XL_CHART_TYPE.LINE, Pt(0), Pt(0), Pt(210), Pt(180), data).chart
    category_axis(chart, labels, font="Calibri", width=210.)
    assert chart._chartSpace.xpath(".//c:dateAx/c:majorTimeUnit")[0].get("val") == "months"
    assert int(chart._chartSpace.xpath(".//c:dateAx/c:majorUnit")[0].get("val")) >= 6
    assert len(chart.series[0].values) == 25


def test_residual_table_distinguishes_actual_zero_missing_and_zero_provision():
    from services.portfolio_ppt_content import _coverage_breakdown

    data = presentation_frame(pd.DataFrame({
        "competencia": ["05/2026", "06/2026", "07/2026", "08/2026", "09/2026"],
        "npl_over90_ex360": [.06, .09, 0., None, 5_000.],
        "carteira_ex360": [10_000_000.] * 5,
        "pdd_npl_over90_ex360_pct": [478115333., 385842422., None, None, 0.],
    }))
    panel = _coverage_breakdown(data).frame.set_index("NPL > 90d")
    assert panel.Meses.to_dict() == {"Residual": 2, "Zero": 1, "Indisponível": 1, "Material": 1}
    assert panel.at["Residual", "Maior saldo"] == "R$ 0,09 · jun/26"
    assert panel.at["Material", "PDD / NPL"] == "0,0%"
    assert panel.at["Indisponível", "PDD / NPL"] == "N/D"
    assert panel.at["Zero", "PDD / NPL"].startswith("N/A")


def test_aging_legend_omits_negligible_buckets_without_rescaling_the_visible_ones():
    from types import SimpleNamespace
    from services.portfolio_ppt_content import _aging_chart

    source = pd.DataFrame({
        "competencia": ["05/2026", "05/2026", "06/2026", "06/2026"],
        "faixa": ["Até 30 dias", "91 a 120 dias"] * 2,
        "percentual_inadimplencia": [99.999, .001, 100., 0.],
    })
    chart = _aging_chart(SimpleNamespace(default_aging_history_df=source))
    assert [s.label for s in chart.series] == ["Até 30d"]
    assert chart.series[0].values == (99.999, 100.)


def test_stack_legend_does_not_turn_a_small_overdue_balance_into_zero():
    from services.portfolio_ppt_charts import series_names
    from services.portfolio_ppt_content import ChartSeries

    series = (ChartSeries("a", "Até 30d", (99.999,) * 24, "%", 1),
              ChartSeries("b", "31–90d", (.001,) * 24, "%", 1))
    block = ChartBlock("Aging", tuple(str(x) for x in range(24)), series, "%", kind="stacked")
    assert series_names(block, [(s, s.values) for s in series]) == ["Até 30d >99,9%", "31–90d <0,1%"]


def test_large_basket_composition_uses_exact_month_and_verified_total():
    from services.portfolio_ppt_content import _largest_balances

    def scope(name, balance, month="11/2026"):
        return name, name, pd.DataFrame([{"competencia": month, "pl_total": balance}])

    total = scope("Consolidado", 28)
    total[2]["funds_present_count"] = 7
    scopes = [total, scope("Antigo", 97, "10/2026"), *(scope(str(v), v) for v in range(1, 8))]
    panel = _largest_balances(scopes)
    assert panel.frame.Fundo.tolist() == ["7", "6", "5", "4", "3", "Demais fundos (2)"]
    assert panel.frame["% do total"].sum() == pytest.approx(100)
    assert _largest_balances(scopes[:-1]) is None
    total[2]["pl_total"] = 30
    assert _largest_balances(scopes) is None


def test_short_history_shows_only_observed_rows_and_aligns_closed_fund_by_month():
    from services.portfolio_ppt_content import _short_returns
    a = pd.DataFrame({"Série": ["A", "B"], "out/26": [None, 0.], "nov/26": [None, 1.]})
    b = pd.DataFrame({"Série": ["C"], "set/26": [-2.], "out/26": [.8]})
    blocks = {key: {"monthly_block": TableBlock("Histórico", df, numeric_columns=tuple(df.columns[1:]))}
              for key, df in enumerate((a, b))}
    short = _short_returns(blocks, {0: "Fundo I", 1: "Fundo II"})
    assert list(short.frame) == ["Fundo", "Série", "set/26", "out/26", "nov/26"]
    assert short.frame["Série"].tolist() == ["B", "C"]
    assert short.frame["out/26"].tolist() == [0., .8]
    assert pd.isna(short.frame.at[1, "nov/26"]) and short.key_columns == 2


def test_small_basket_monthly_table_uses_six_recent_dates_even_with_older_closures():
    from services.portfolio_ppt_content import _short_returns
    months = ("mar/26", "abr/26", "mai/26", "jun/26", "jul/26", "ago/26", "set/26", "out/26")
    def monthly(labels):
        frame = pd.DataFrame({"Série": ["A"], **{m: [1.] for m in labels}})
        return {"monthly_block": TableBlock("Histórico", frame, numeric_columns=labels)}
    funds = {"1": monthly(months), "2": monthly(months[:3]), "3": monthly(months[:2])}
    short = _short_returns(funds, {"1": "I", "2": "II", "3": "III"})
    assert short.numeric_columns == months[-6:]
    assert short.frame["Fundo"].tolist() == ["I", "II"]
    assert pd.isna(short.frame.at[1, "out/26"]) and short.frame.at[1, "mai/26"] == 1.
    assert len(funds["1"]["monthly_block"].frame.columns) == len(months) + 1


def test_short_comparison_shares_a_table_and_keeps_brl_unit():
    from services.portfolio_ppt_content import ChartSeries, _metric_table
    charts = (ChartBlock("Fundo", ("out/26", "nov/26"),
                         (ChartSeries("X:pl_total", "PL", (1.5, .000002), "R$ mm"),), "R$ mm"),)
    block = _metric_table(charts)
    assert block.frame.at[0, "out/26"] == 1_500_000
    assert format_cell(block.frame.at[0, "out/26"], block.formats["out/26"]) == "1,500"
    assert format_cell(block.frame.at[0, "nov/26"], block.formats["nov/26"]) == "<0,001"


def test_two_observations_of_a_roll_use_a_table():
    from services.portfolio_ppt_content import _short_migration, _shown_pct
    rows = {"roll_61_90_m3_pct": _Row("A", {"set/26": 2., "out/26": 3.})}
    panel = _short_migration(rows, None, _roll_panel(rows, "F"))[1]
    assert isinstance(panel, TableBlock) and panel.frame["out/26"].tolist() == [3.]
    assert _shown_pct(99.9991) == ">99,9%" and _shown_pct(100.) == "100,0%"


def test_roll_base_applies_to_charts_and_roll_table_without_erasing_a_missing_month():
    from services.portfolio_ppt_materiality import MIGRATION_NOTE
    key = "roll_121_150_m5_pct"
    raw = pd.DataFrame({"competencia": ["11/2023", "12/2023", "01/2024"], "carteira_bruta": [188_982_542., 1.e7, 1.e7],
                        "roll_121_150_m5_den": [11.39, 500., 1.], key: [75_956_111.5, 13., None]})
    view = presentation_frame(raw)
    assert view[key].isna().tolist() == [True, False, True]
    table = _theme_tables(pd.DataFrame(), raw)[0]["migracao"][0]
    assert table.frame.at[0, "nov/23"] == "N/R" and table.frame.at[0, "dez/23"] == 13.
    assert pd.isna(table.frame.at[0, "jan/24"]) and MIGRATION_NOTE in table.notes
    assert any("11,39" in s and "75.956.111,50%" in s for s in table.notes)
    assert raw.at[0, key] == 75_956_111.5


def test_cohort_materiality_uses_month_of_origin_only_and_preserves_unobserved_cycles():
    from services.portfolio_ppt_content import _cohort_matrix
    monitor = pd.DataFrame({"competencia": ["01/2026", "02/2026"], "carteira_bruta": [10e6, 1e6]})
    cohorts = pd.DataFrame({"cohort": ["Jan-26", "Jan-26", "Fev-26"],
        "cohort_dt": pd.to_datetime(["2026-01-01", "2026-01-01", "2026-02-01"]),
        "mes_ciclo": ["M1", "M2", "M1"], "denominador": [100., 100., 100.], "valor_pct": [4., None, 0.]})
    report = _cohort_matrix(cohorts, recent=False, monitor=monitor)
    assert report.at[0, "M1"] == "N/R" and report.at[0, "M2"] == NOT_YET
    assert report.at[1, "M1"] == 0. and cohorts.at[0, "valor_pct"] == 4.


def test_months_that_have_not_happened_are_blank_and_a_gap_is_not():
    from services.portfolio_ppt_content import _cohort_matrix
    monitor = pd.DataFrame({"competencia": ["01/2026", "02/2026", "03/2026"], "carteira_bruta": [10e6] * 3})
    dates = {"Jan-26": "2026-01-01", "Fev-26": "2026-02-01"}
    cohorts = pd.DataFrame([{"cohort": name, "cohort_dt": pd.Timestamp(date), "mes_ciclo": cycle, "denominador": 5e6, "valor_pct": value}
                            for name, date, cycle, value in (
                                ("Jan-26", dates["Jan-26"], "M1", 4.), ("Jan-26", dates["Jan-26"], "M2", None), ("Jan-26", dates["Jan-26"], "M3", None),
                                ("Fev-26", dates["Fev-26"], "M1", 2.), ("Fev-26", dates["Fev-26"], "M2", None))])
    table = _cohort_matrix(cohorts, recent=False, monitor=monitor)
    assert pd.isna(table.at[0, "M2"])  # March is in the base: a real gap
    assert table.at[0, "M3"] == NOT_YET and table.at[1, "M2"] == NOT_YET
    assert format_cell(table.at[0, "M3"], "percent:1") == "" and format_cell(table.at[0, "M2"], "percent:1") == "N/D"


def test_cohort_tint_compares_each_month_with_itself():
    from services.portfolio_ppt_content import _heat
    frame = pd.DataFrame({"Safra": list("abcd"), "M1": [10., 20., 30., 40.], "M2": [1., 1.1, 1.2, 1.3], "M3": [1., NOT_YET, NOT_YET, NOT_YET]})
    fills = _heat(frame)
    assert {index for index, column in fills if column == "M1"} == {1, 2, 3}
    assert len({fills[(index, "M1")] for index in (1, 2, 3)}) == 3
    assert not any(column in {"M2", "M3"} for _, column in fills)  # flat column and too few vintages
    outlier = _heat(pd.DataFrame({"Safra": list("abcd"), "M1": [880., 10., 20., 36.]}))
    assert outlier[(0, "M1")] == outlier[(3, "M1")] and (2, "M1") in outlier and (1, "M1") not in outlier


def test_partial_comparison_names_the_horizon_and_keeps_cell_formats():
    from services.portfolio_ppt_content import _with_partial_windows
    from services.fund_return_matrix import RETURN_TRAILING_12M_COLUMN as total
    frame = pd.DataFrame({"Série": ["A", "B"], total: [1., 2.], "Meses": [3, 12]})
    table = TableBlock("Retorno", frame, {total: "percent:2", "Meses": "number:0"}, numeric_columns=(total, "Meses"))
    partial = _with_partial_windows(table)
    assert list(partial.frame) == ["Série", "Acum. até 12m (%)", "Meses"]
    assert partial.formats["Acum. até 12m (%)"] == "percent:2"
    frame.loc[0, "Meses"] = 12
    full = _with_partial_windows(table)
    assert full.numeric_columns == ("Acum. 12m (%)",)
    assert list(full.frame) == ["Série", "Acum. 12m (%)"]


def test_document_continuation_names_the_visible_criteria_and_not_the_sections_on_prior_pages():
    from types import SimpleNamespace
    from services.portfolio_ppt_export import _document_subject
    rows = pd.DataFrame({"Critério": ["Custos e remuneração", "Taxa", "Eventos e fluxo"],
                         "Fundo": ["", "1%", ""]}, index=[8, 9, 10])
    block = TableBlock("Documentos (cont.)", rows, section_rows=(0, 4, 8, 10))
    assert _document_subject([SimpleNamespace(group="Documental", block=block)]) == "Custos e remuneração · Eventos e fluxo"


def test_monthly_return_pair_marks_only_identical_months_and_keeps_both_series():
    from services.portfolio_ppt_charts import coincident_pair
    from services.portfolio_ppt_content import _monthly_return_charts
    left = [1., 1.2, 1.33, 1.10, None, 1.15]
    right = [None, 1.2, 1.331, 1.10, None, 1.15]
    assert coincident_pair([left, right]) == ({1, 3, 5}, 4)
    months = ["jun/26", "jul/26", "ago/26", "set/26", "out/26", "nov/26"]
    frame = pd.DataFrame([["Sênior 1", *left], ["Sênior 2", *right]], columns=["Série", *months])
    chart, = _monthly_return_charts(frame, months)
    assert "3 dos 4 meses" in chart.caption[0]
    assert chart.series[0].values == tuple(left) and chart.series[1].values == tuple(right)


def test_early_endpoint_goes_in_legend_and_volatile_junior_does_not_flatten_mezzanine():
    from services.portfolio_ppt_content import _monthly_return_charts
    from services.portfolio_ppt_charts import series_names
    months = ["ago/26", "set/26", "out/26", "nov/26"]
    df = pd.DataFrame([
        ["Sênior 1", 1., 1.2, 1.3, 1.12], ["Sênior 2", 1., 1.3, 1.24, None],
        ["Mezanino 1", 1.7, 1.9, 1.8, 1.6], ["Subordinada 1", 2., -40., 87., 21.],
    ], columns=["Série", *months])
    senior, mez, sub = _monthly_return_charts(df, months, room_for_third=True)
    assert [s.label for s in mez.series] == ["Mezanino 1"]
    assert [s.label for s in sub.series] == ["Subordinada 1"]
    assert sub.series[0].values[2] == 87.
    names = series_names(senior, [(s, s.values) for s in senior.series])
    assert names[0] == "Sênior 1" and "out/26" in names[1] and "1,24%" in names[1]
    together = _monthly_return_charts(df, months)
    assert len(together) == 2 and len(together[1].series) == 2


def test_sparse_composition_preserves_values_by_reconciled_month_only():
    from services.portfolio_ppt_content import ChartSeries, _share_chart, _sparse_capital
    from dataclasses import replace

    months = ("jan/26", "fev/26", "mar/26")
    pl = ChartBlock("PL", months, (
        ChartSeries("sr", "Sênior", (45., None, 60.), "R$ mm"),
        ChartSeries("sub", "Subordinada", (5., None, 20.), "R$ mm"),
    ), "R$ mm", notes=("Referência do PL",), kind="stacked")
    shares = _share_chart("%", pl)
    sub = ChartBlock("Subordinação", months, (ChartSeries("sub", "Subordinação", (10., None, 25.)),))
    table = _sparse_capital(pl, shares, sub)
    assert table.snapshot and table.numeric_columns == ("jan/26", "mar/26")
    assert table.notes == pl.notes
    assert table.frame.iloc[0, 1].startswith("R$ 45")
    assert table.frame.iloc[2].tolist() == ["Sênior / soma das classes", "90,00%", "75,00%"]
    assert table.frame.iloc[-1].tolist() == ["Subordinação", "10,00%", "25,00%"]
    full = replace(sub, series=(replace(sub.series[0], values=(10., 20., 25.)),))
    assert _sparse_capital(pl, shares, full) is None


def test_peak_coverage_identifies_a_small_but_valid_denominator():
    from services.portfolio_ppt_content import _coverage_peak_base

    credit = pd.DataFrame({"competencia": ["jun/26", "07/2026"], "npl_over90_ex360": [0., 920.0],
                           "carteira_ex360": [0., 18_300_000.], "npl_over90_ex360_pct": [None, .005027],
                           "pdd_npl_over90_ex360_pct": [None, 147_193.0]}, index=[1, 7])
    assert _coverage_peak_base(credit) == "Em jul/26, o NPL acima de 90 dias somava R$ 920,00 (0,005% da carteira ex-360)."
    credit.loc[7, "npl_over90_ex360"] = .09
    assert not _coverage_peak_base(credit)


def test_short_return_summary_reserves_space_for_observed_series_only():
    from services.portfolio_ppt_content import _visible_return_rows

    frame = pd.DataFrame({"Série": list("ABCDEFGHIJK"), "No ano": [None] * 10 + [0.0],
                          "Até 12 meses": [None] * 11})
    block = TableBlock("Acumulados", frame, numeric_columns=("No ano", "Até 12 meses"))
    assert _visible_return_rows(block) == 1
    assert len(block.frame) == 11
    assert not _visible_return_rows(None)
