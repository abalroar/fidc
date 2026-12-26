"""Layout rules of the portfolio deck that depend on the real figures of a basket."""
import pandas as pd
import pytest
from pptx import Presentation

from services import portfolio_ppt_export as export
from services.portfolio_ppt_charts import _labels_below, legend_rows
from services.portfolio_ppt_content import ChartBlock, ChartSeries, SlideSpec, TableBlock
from services.portfolio_ppt_metrics import largest_size, text_width
from services.portfolio_ppt_style import DEFAULT_STYLE as STYLE

MONTHS = tuple(f"{month}/26" for month in ("jan", "fev", "mar", "abr", "mai", "jun"))


def _slide(*sentences):
    presentation = Presentation()
    presentation.slide_width, presentation.slide_height = export.Pt(STYLE.width), export.Pt(STYLE.height)
    page = SlideSpec("Atraso e provisão", "Fundo · nov/25–nov/26", (), "CVM", caveat=sentences[:1], reading=sentences[1:])
    slide = export._header(presentation, page, STYLE)
    return [shape for shape in (slide or presentation.slides[0]).shapes if shape.has_text_frame and shape.text_frame.text.strip()]


def test_caveat_and_reading_take_up_to_two_lines_above_the_content():
    caveat = ("Retorno N/D em 10 séries: a variação da cota não confirma o retorno informado; em 2 delas, além disso, "
              "o retorno informado não inclui a amortização paga no mês.")
    fall = ("Mezanino 1 · Série 1 e Mezanino 2 · Série 1 tiveram queda de cota (-23,69% em jun/26) com a subordinada ainda positiva; "
            "o informe não registra amortização no mês.")
    text = next(shape for shape in _slide(caveat, fall) if shape.text_frame.text.startswith("Retorno N/D"))
    assert fall in text.text_frame.text
    assert text.top.pt + text.height.pt <= STYLE.content_top
    # A third long sentence stays in the notes instead of running into the charts.
    assert "terceira" not in next(shape for shape in _slide(caveat, fall, "A terceira " + fall) if shape.text_frame.text.startswith("Retorno")).text_frame.text


def test_one_bar_far_beyond_the_others_is_cut_and_said():
    assert export._bar_cap([20.9, 20.5, 11.0, 14.1, 851.5]) == 30
    assert export._bar_cap([20.9, 20.5, 51.3]) is None
    assert export._bar_cap([1.2, 7.0]) is None
    chart = ChartBlock("Retorno 12m por série · %", ("Sênior 1", "Sênior 2", "Subordinada"),
                       (ChartSeries("return_12m", "Retorno 12m", (20.9, 20.5, 851.5), "%", 1),), "%", kind="bar")
    _, lines, cap = export._chart_notes(chart)
    assert cap == 30 and lines == ["Eixo limitado a 30%. Subordinada (851,5%) supera esse limite."]


def test_snapshot_is_never_cut_between_its_columns():
    frame = pd.DataFrame({"Indicador": ["PL total", "Cobertura provisão / vencidos · IME (out/26)"], "Valor": ["R$ 5,63 bi", "N/A · sem vencidos"],
                          "Var. mensal": ["8,7%", "N/D"], "Var. anual": ["-4,4%", "N/D"]})
    half = (STYLE.content_width - STYLE.gap) / 2
    pieces = list(export._table_chunks(TableBlock("Fundo", frame, numeric_columns=("Valor", "Var. mensal", "Var. anual"), snapshot=True), STYLE, half))
    assert [list(piece.frame.columns) for piece in pieces] == [list(frame.columns)]


def test_row_labels_stay_on_one_line_when_the_other_columns_have_room():
    label = "Cobertura provisão / vencidos · IME"
    frame = pd.DataFrame({"Indicador": [label, "PL total"], "Valor": ["73,5%", "R$ 264,4 mm"], "Var. mensal": ["-11,6 p.p.", "9,6%"], "Var. anual": ["N/D", "107,3%"]})
    half = (STYLE.content_width - STYLE.gap) / 2
    widths, _, heights, size = export._table_layout(TableBlock("Fundo", frame, numeric_columns=("Valor", "Var. mensal", "Var. anual"), snapshot=True), half, STYLE)
    assert widths[0] >= text_width(label, size, bold=True) and heights[0] == heights[1]
    assert sum(widths) <= half + .01


def test_rest_of_a_table_is_never_to_the_left_of_its_beginning():
    long = TableBlock("Retorno", pd.DataFrame({"Série": [f"Sênior · Série {index}" for index in range(30)], "12m": ["1,0%"] * 30}), numeric_columns=("12m",))
    chart = ChartBlock("Roll rates · %", MONTHS, (ChartSeries("a", "A", (1.0, 2.0, 3.0, 2.0, 1.0, 2.0), "%", 1),), "%")
    slides = export._pack(list(export._items(SlideSpec("Rentabilidade", "Fundo", (chart, long), "CVM"), STYLE)), STYLE)
    order = []
    for number, shelves in enumerate(slides):
        for shelf in shelves:
            for side, column in enumerate(shelf["cols"] or ()):
                order += [(number, side, position, item.block.title) for position, item in enumerate(column) if item.block.title.startswith("Retorno")]
    assert len(order) >= 2
    assert not order[0][3].endswith("(cont.)") and all(place[3].endswith("(cont.)") for place in order[1:])


@pytest.mark.parametrize(("values", "below"), [
    ([10.0, 2.0, 10.0], [1]),          # the bottom of a "V"
    ([2.0, 10.0, 2.0], [0, 2]),        # both ends come from, or go to, a peak
    ([5.0, 5.0, 5.0], []),
    ([None, 4.0, None], []),
])
def test_label_goes_to_the_outer_side_of_the_bend(values, below):
    assert _labels_below(values, 10.0) == below


def test_share_of_the_whole_never_has_an_axis_above_one_hundred():
    block = ChartBlock("Fundo", MONTHS, (ChartSeries("a", "Fundo", (100.0, 12.0, 13.0, 14.0, 15.0, 16.0), "%", 1),), "%", axis_range=(0.0, 100.0))
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    export._chart(slide, block, 30, 100, 270, 170, STYLE, compact=True)
    chart = next(shape.chart for shape in slide.shapes if shape.has_chart)
    assert chart.value_axis.maximum_scale == 100


def test_legend_always_gets_its_own_row_and_wraps_on_narrow_panels():
    names = ["Até 30d", "31–90d", "91–180d", "181–360d", "> 360d"]
    assert legend_rows(names, 438) == 1
    assert legend_rows(names, 215) >= 2
    assert legend_rows(["Sênior", "Subordinada"], 438) == 1
    assert legend_rows(["Sênior"], 438) == 0


def test_text_width_grows_with_weight_and_size():
    assert text_width("Subordinação", 11, bold=True) > text_width("Subordinação", 11) > text_width("Subordinação", 9)
    assert largest_size(["100,0%"], 60, (8, 7.5, 7)) == 8 and largest_size(["1.000.000,0%"], 30, (8, 7.5, 7)) == 7


def test_wide_comparison_keeps_every_column_on_the_slide():
    names = [f"FUNDO DE NOME BASTANTE LONGO PARA A COLUNA {index}" for index in range(6)]
    frame = pd.DataFrame({"Fundo": names, "Posição": ["nov/26"] * 6, "PL (R$ mm)": [10_971.8] * 6, "Carteira ex-360 (R$ mm)": [9_408.2] * 6,
                          "Subordinação ex-360 (%)": [22.4] * 6, "NPL > 90d ex-360 (%)": [0.0] * 6,
                          "Cobertura PDD / NPL > 90d (%)": ["N/A · NPL zero"] * 6, "Duration (meses)": [3.1] * 6})
    numeric = tuple(frame.columns[2:])
    pieces = list(export._table_chunks(TableBlock("Comparação entre fundos", frame, {column: "number:1" for column in numeric}, numeric_columns=numeric), STYLE))
    assert [len(piece.frame.columns) for piece in pieces] == [8]


def test_last_summary_follows_its_history_and_uses_whole_width():
    def item(label, height, full=True):
        block = TableBlock(label, pd.DataFrame({"Série": ["A"], "12m": ["2,50%"]}))
        return export._Item(block, None, full, height, group="Apêndice")

    items = [item("Migração · safras", 161), item("Retorno · mensal", 112),
             item("Retorno · mensal (cont.)", 79), item("Retorno · 12m", 90, False)]
    pages = export._pack(items, STYLE)
    assert len(pages) == 2 and len(pages[-1]) == 1
    export._balance_last_tables(pages, STYLE)
    assert [len(page) for page in pages] == [2, 2]
    placed = [part for page in pages for part in export._place(page, STYLE)]
    assert [part.block.title for part in placed] == [part.block.title for part in items]
    assert all(part.width == STYLE.content_width for part in placed)
    assert all(part.y + part.height <= STYLE.content_bottom + .5 for part in placed)


def test_last_pair_of_funds_stays_together_if_it_fits():
    block = TableBlock("Comparativo", pd.DataFrame({"Fundo": list("ABCDE"), "Gestão": ["Gestor"] * 5}))
    height = export._measure(export.replace(block, frame=block.frame.iloc[:4]), STYLE.content_width, STYLE)
    pieces = list(export._split_table(block, STYLE, height=height))
    assert [len(p.frame) for p in pieces] == [3, 2]
    assert pd.concat(p.frame for p in pieces).equals(block.frame)


@pytest.mark.parametrize("three_charts", [True, False])
def test_unpaired_plot_gets_the_row_above_a_table_or_below_a_pair(three_charts):
    chart = ChartBlock("Retorno mensal", MONTHS, (ChartSeries("returns:0", "Sênior", tuple(range(6))),))
    page = SlideSpec("Rentabilidade", "", (chart,), layout="panels")
    def plot():
        return next(export._items(page, STYLE))
    if three_charts:
        items = [plot(), plot(), plot()]
    else:
        table = TableBlock("Acumulado", pd.DataFrame({"Série": ["Sênior"], "Valor": ["1,3%"]}))
        items = [plot(), export._Item(table, page, True, 100)]
    shelves, = export._pack(items, STYLE)
    placed = export._place(shelves, STYLE)
    wide, = [item for item in placed if item.chart and item.full]
    assert wide.width == STYLE.content_width
    assert len(placed) == len(items)
    if three_charts:
        left, right = [item for item in placed if not item.full]
        assert left.y == right.y and wide.y >= left.y + left.height
    else:
        assert wide.height > export._chart_height(STYLE)
        assert placed[1].y >= wide.y + wide.height
    assert max(item.y + item.height for item in placed) <= STYLE.content_bottom + .1


def test_low_monthly_return_does_not_cut_the_cdi_reference():
    assert export._bar_cap([0.20, 0.23, 0.9694]) is None
    chart = ChartBlock("Retorno", ("I", "II", "CDI (1 mês)"),
                       (ChartSeries("return_12m", "Retorno", (0.02, 0.1, 0.97)),), kind="bar")
    assert export._chart_notes(chart)[2] is None
    pair = ChartBlock("Retorno", ("I", "II"),
                      (ChartSeries("return_12m", "Retorno", (0.02, 0.1)),
                       ChartSeries("cdi_12m", "CDI", (0.04, 0.97))), kind="bar")
    assert export._chart_notes(pair)[2] is None


def test_last_half_width_tables_share_the_two_pages_without_reordering():
    page = SlideSpec("Apêndice", "", (), section="Apêndice")
    items = [
        export._Item(TableBlock(f"Indicador {i}", pd.DataFrame({"Fundo": ["A"], "mar/26": [i]})),
                     page, False, 85, group="Apêndice · séries") for i in range(9)
    ]
    pages = export._pack(items, STYLE)
    assert len(pages) == 2 and export._shelf_height(pages[-1][0]) == 85
    export._balance_last_tables(pages, STYLE, items)
    assert all(len(shelves) == 1 and export._shelf_height(shelves[0]) > 85 for shelves in pages)
    ordered = [part for shelves in pages for part in sorted(export._place(shelves, STYLE), key=lambda it: (it.y, it.x))]
    assert [part.block.title for part in ordered] == [part.block.title for part in items]


@pytest.mark.parametrize("columns", [False, True])
def test_short_cdi_summary_stays_with_last_months_even_after_a_continuation(columns):
    def item(title, height, *, full=False):
        block = TableBlock(title, pd.DataFrame({"Série": ["Sênior"], "Valor": [1.2]}))
        page = SlideSpec("Apêndice", "", (block,), section="Apêndice · tabelas")
        return export._Item(block, page, full, height, group="Apêndice · séries")

    monthly = "Rentabilidade · Retorno mensal por série · %"
    if columns:
        earlier = [item("Migração e safras · Aging (cont.)", 172), item("Migração e safras · Roll", 130),
                   item("Migração e safras · Sazonalidade", 130), item("Migração e safras · Safras", 88)]
        earlier[0].follows = True
        final = item(monthly, 88)
    else:
        earlier = [item(monthly, 95.5, full=True), item(monthly + " (cont.)", 95.5, full=True)]
        final = item(monthly + " (cont.)", 67, full=True)
    summary = item("Rentabilidade · CDI e spread no ano", 111 if columns else 90)
    items = [*earlier, final, summary]
    slides = export._pack(items, STYLE)
    assert len(slides) == 2 and len(slides[-1]) == 1
    export._balance_last_tables(slides, STYLE, items)
    placed = [export._place(page, STYLE) for page in slides]
    assert [i.block for i in placed[-1]] == [final.block, summary.block]
    assert all(i.width == STYLE.content_width for i in placed[-1])
    assert sorted(id(i.block) for page in placed for i in page) == sorted(id(i.block) for i in items)
    assert all(i.y + i.height <= STYLE.content_bottom + .5 for page in placed for i in page)


def test_the_body_shows_only_the_first_roll():
    from services.portfolio_ppt_content import _Row, _roll_panel

    def row(values):
        return _Row("taxa", dict(zip(MONTHS, values, strict=True)))

    roll = _roll_panel({"roll_61_90_m3_pct": row((0, 0, .3, .4, .2, .5)),
                        "roll_91_120_m4_pct": row((0, 0, .1, .2, 0, 0))}, "F")
    assert roll.title == "Roll 61–90 dias / carteira a vencer 3 meses antes · %"
    assert len(roll.series) == 1


def test_sentences_go_to_the_reading_line_while_they_fit():
    from dataclasses import replace

    from services.portfolio_ppt_content import TextBlock

    chart = ChartBlock("NPL · %", MONTHS, (ChartSeries("a", "A", (1, 2, 3, 4, 5, 6)),))
    short = TextBlock("Roll 61–90 dias · %", "zero nos meses com base de cálculo.")
    page = SlideSpec("Migração e safras", "Fundo", (chart, short), layout="panels")
    items = export._fold_short_notes(list(export._items(page, STYLE)), STYLE)
    assert [i.block for i in items] == [chart]
    assert items[0].page.reading == ("Roll 61–90 dias: zero nos meses com base de cálculo.",)
    long = replace(page, blocks=(chart, TextBlock("Texto", "palavra " * 90)))
    assert len(export._fold_short_notes(list(export._items(long, STYLE)), STYLE)) == 2


def test_grid_reallocates_rounded_flats_without_saying_the_balance_was_zero():
    def panel(name, values):
        return ChartBlock(name, MONTHS, (ChartSeries(name, name, values),), notes=(f"Fonte {name}",),
                          axis_range=(0, 15))

    blocks = (panel("A", (0, .004, .018, .002, .003, None)), panel("B", (5, 6, 4, 8, 6, 7)),
              panel("C", (10, 11, 12, 11, 15, 13)), panel("D", (None, None, 9, None, None, None)))
    page = SlideSpec("Por fundo", "Cesta", blocks, layout="grid")
    prs = Presentation()
    assert export._draw_grid(prs, page, STYLE) == 1
    slide = prs.slides[0]
    text = " ".join(s.text for s in slide.shapes if s.has_text_frame)
    assert "A · 0,000% a 0,018% nos meses informados." in text
    assert "D · 9,0% em mar/26 (1 observação)." in text
    assert "constante" not in text
    charts = [s for s in slide.shapes if s.has_chart]
    assert len(charts) == 2 and all(s.height.pt > 300 for s in charts)
    assert all(f"Fonte {name}" in slide.notes_slide.notes_text_frame.text for name in "ABCD")


def test_grid_keeps_the_fund_visible_if_the_summary_band_is_full():
    blocks = tuple(ChartBlock(name, MONTHS, (ChartSeries(name, name, values),)) for name, values in (
        ("Saldo estável", (1,) * 6), ("Outro fundo", (5, 6, 4, 8, 6, 7))))
    page = SlideSpec("Por fundo", "Cesta", blocks, layout="grid", caveat=("Informes incompletos. " * 30,))
    prs = Presentation()
    export._draw_grid(prs, page, STYLE)
    text = " ".join(s.text for s in prs.slides[0].shapes if s.has_text_frame)
    assert "Saldo estável" in text and "1,0%, constante no período." in text


def test_flat_reading_distinguishes_a_positive_residue_and_a_single_dated_balance():
    values = (0, 0, 0, 0, .0000008, 0)
    spec = ChartSeries("pct", "Taxa", values)
    assert export._flat_reading(spec, values, MONTHS) == "máximo <0,0001%"
    values = (None, None, -.1, None, None, None)
    spec = ChartSeries("pl", "PL", values, "R$ mm")
    assert export._flat_reading(spec, values, MONTHS) == "R$ -0,10 MM em mar/26 (1 observação)"


def test_what_a_split_leaves_joins_the_next_part_of_the_same_table():
    def part(title, first, count):
        block = TableBlock(title, pd.DataFrame({"Fundo": [f"Fundo {i}" for i in range(first, first + count)], "Limite": ["5%"] * count}))
        return export._Item(block, None, True, export._measure(block, STYLE.content_width, STYLE))
    joined = export._rejoined([part("Comparativo (cont.)", 0, 3)], [part("Comparativo (cont.)", 3, 4), part("Outro", 7, 2)], STYLE)
    assert [item.block.title for item in joined] == ["Comparativo (cont.)", "Outro"]
    assert joined[0].block.frame["Fundo"].tolist() == [f"Fundo {i}" for i in range(7)]
