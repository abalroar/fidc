"""Portfolio-level decisions without a local cache, model, network or real borrower data."""

import pandas as pd
import pytest

from services.portfolio_ppt_charts import _hidden_labels
from services.portfolio_ppt_content import (
    _Row, ChartBlock, TableBlock, TextBlock, _credit_panels, _overdue_panels, _roll_panel, _theme_tables,
)
from services.portfolio_ppt_export import _table_chunks, format_cell
from services.portfolio_ppt_materiality import coverage_status, near_profiles, presentation_frame, separate_scales
from services.portfolio_ppt_style import DEFAULT_STYLE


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
    tables, _ = _theme_tables(base, base)
    pl = next(t for t in tables["estrutura"] if t.title.startswith("Subordinação"))
    assert pl.frame.at[0, "dez/24"] == 203.35 and pl.cell_colors[(0, "dez/24")] == "bad"
    npl = next(t for t in tables["atraso"] if "Cobertura" in " ".join(t.frame.Indicador))
    assert npl.frame.iloc[0, 1:].tolist() == ["N/R", "N/R", "N/A", 1500.]
    assert "385842422" in " ".join(npl.notes)
    pd.testing.assert_frame_equal(base, original)


def test_different_orders_of_magnitude_separate_and_redundant_bases_share_a_plot():
    months = ["mai/26", "jun/26", "jul/26"]
    def row(*v):
        return _Row("nome", dict(zip(months, v, strict=True)))

    first, second = row(14., 13., 14.2), row(.28, .19, .26)
    assert separate_scales(first.values.values(), second.values.values())
    credit = _credit_panels({}, {"inadimplencia_pct": first, "provisao_pct_direitos": second}, pd.DataFrame(), None, "X")
    assert [len(block.series) for pair in credit for block in pair if isinstance(block, ChartBlock)] == [1, 1]
    a, b = row(.1, 2.24, .1), row(.1, 2.26, .1)
    assert near_profiles(a.values, b.values)
    assert not near_profiles(a.values, row(.1, 2.26, None).values)
    charts = _overdue_panels({"npl_over30_pct": a, "npl_over30_pl_pct": b,
                              "npl_over90_pct": row(0., 0., 0.), "npl_over90_pl_pct": row(0., 0., 0.)}, "X")
    assert len(charts) == 1 and charts[0].title == "NPL > 30d / carteira bruta · %"
    note = _roll_panel({"roll_61_90_m3_pct": row(0., .016, .002)}, "X")
    assert isinstance(note, TextBlock) and "0,016%" in note.text and "jun/26" in note.text
    assert isinstance(_roll_panel({"roll_61_90_m3_pct": row(0., .05, .002)}, "X"), ChartBlock)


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
