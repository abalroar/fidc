"""What the portfolio deck writes: documentary texts, dated values and partial windows."""
from types import SimpleNamespace

import pandas as pd
import pytest

from services.portfolio_ppt_content import (
    ChartBlock, ChartSeries, TableBlock, _classes_against_total, _deck_units, _documented_part, _months_counted, _prune_empty,
    _fold_peers, _Row, _short_citation, _short_cohorts, _snapshot, _undocumented_series, _with_partial_windows, _without_unavailable,
)

FNET = "https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id="


@pytest.mark.parametrize(("citation", "shown"), [
    (f"Fundos.NET ID 1237281; comunicado S&P 30/06/2026; data/raw/42154687000160/1237281_rating.txt; pp.1–2; {FNET}1237281",
     "Fundos.NET ID 1237281 · 30/06/2026 · pp.1–2"),
    ("data/raw/35689601000138/1073041_regulamento.pdf | Fundos.NET ID 1073041 | 24/11/2025", "Fundos.NET ID 1073041 · 24/11/2025"),
    # The day of the search is not the date of the document.
    ("Consulta Fundos.NET em 07/10/2026; Fundos.NET ID 1045232 | 21/11/2025 | p. 43–44; Fundos.NET ID 999999 | 01/01/2020",
     "Fundos.NET ID 1045232 · 21/11/2025 · p. 43–44 (+1 documento nas notas)"),
    ("CNPJ 47640584000123 · falha Fundos.NET registrada em data/raw/x/access_status.txt", "CNPJ 47640584000123"),
])
def test_citation_shows_number_date_and_pages_never_a_local_path(citation, shown):
    assert _short_citation(citation) == shown


@pytest.mark.parametrize(("curated", "shown"), [
    ("Vencimento indicado 09/2027; cronograma de parcelas não localizado", "Vencimento indicado 09/2027"),
    ("Cronograma fechado não identificado nesta revisão; conferir série/suplemento.", None),
    ("Remetida ao item 15.2 do regulamento", "Item 15.2 do regulamento"),
    ("CDI + 1, 42% a.a.", "CDI + 1,42% a.a."),
    ("DI +0,85%a.a.", "DI + 0,85% a.a."),
    ("31/08/2027: 16, 6667%; 30/09: 20%", "31/08/2027: 16,6667%; 30/09: 20%"),
    ("15/04, 15/05 e 15/09/2029; percentuais não localizados", "15/04, 15/05 e 15/09/2029"),
    ("Taxa DI + 6,65% (texto histórico; conferir vigência)", "Taxa DI + 6,65% (texto histórico; conferir vigência)"),
])
def test_curated_text_keeps_what_the_document_says(curated, shown):
    assert _deck_units(_documented_part(curated)) == shown


def test_units_of_the_deck_do_not_change_numbers():
    assert _deck_units("0,04% a.a. até R$ 200 mi; mín. R$ 1 mil/mês") == "0,04% a.a. até R$ 200 mm; mín. R$ 1 mil/mês"
    assert _deck_units("mediana R$ 500 mil (R$ 400 mil–R$ 850 mil), n=5") == "mediana R$ 500 mil (R$ 400 mil–850 mil), n=5"


def _by_class(*columns):
    months = ("set/26", "out/26")
    return ChartBlock("PL por classe · R$ milhões", months, tuple(ChartSeries(name, name, values, "R$ mm") for name, values in columns), "R$ mm", kind="stacked")


def test_classes_that_do_not_add_up_to_the_pl_are_said_under_the_chart():
    chart = _by_class(("Sênior", (5583.0, 8286.0)), ("Subordinada", (2346.0, 2648.0)))
    line, note = _classes_against_total(chart, _Row("PL total", {"set/26": 8_823_000_000.0, "out/26": 10_934_000_000.0}))
    assert line == "Em set/26, as classes somam R$ 7.929 mm e o PL é de R$ 8.823 mm."
    assert "out/26" not in note
    assert _classes_against_total(chart, _Row("PL total", {"set/26": 7_929_000_000.0, "out/26": 10_934_000_000.0})) == ("", "")


def test_window_shorter_than_a_year_says_its_months():
    summary = pd.DataFrame([{"class_label": "Sênior · Série 1", "trailing_12m_competencias_utilizadas": "10/2026, 11/2026"},
                            {"class_label": "Sênior · Série 2", "trailing_12m_competencias_utilizadas": ", ".join(f"{m:02d}/2026" for m in range(1, 13))}])
    assert _months_counted(summary) == {"Sênior · Série 1": 2, "Sênior · Série 2": 12}
    table = TableBlock("Retorno", pd.DataFrame({"Série": ["A", "B"], "Meses": [2, 12]}), numeric_columns=("Meses",))
    assert "Meses" in _with_partial_windows(table).frame
    whole = TableBlock("Retorno", pd.DataFrame({"Série": ["A", "B"], "Meses": [12, 12]}), numeric_columns=("Meses",))
    assert "Meses" not in _with_partial_windows(whole).frame


def test_series_left_without_return_keeps_its_row():
    frame = pd.DataFrame({"Série": ["A", "B", "C"], "12m": [1.0, None, None]}, index=[0, 1, 2])
    kept, said = _prune_empty(TableBlock("Retorno", frame, numeric_columns=("12m",), keep_rows=(1,)))
    assert kept.frame["Série"].tolist() == ["A", "B"] and "C" in said[0]


def test_empty_key_does_not_break_the_table():
    frame = pd.DataFrame({"Fundo": ["A", "A"], "Série / classe": [None, "Sênior"], "Volume": [None, 10.0]}, dtype=object)
    kept, _ = _prune_empty(TableBlock("Emissões", frame, numeric_columns=("Volume",), key_columns=2))
    assert len(kept.frame) == 1


def _snapshot_of(npl, coverage, overdue):
    months = ["09/2026", "10/2026", "11/2026"]
    base = pd.DataFrame({"competencia": months, "pl_total": [80e6, 90e6, 87e6], "npl_over90_ex360_pct": npl,
                         "npl_over90_ex360": [None if v is None else v * 1e6 for v in npl], "pdd_npl_over90_ex360_pct": coverage})
    history = pd.DataFrame({"competencia": months, "cobertura_pct": coverage, "inadimplencia_pct": overdue})
    dashboard = SimpleNamespace(summary={"cobertura_pct": coverage[-1]}, default_history_df=history, latest_competencia="11/2026")
    table = _snapshot([("1", "Fundo", base, base, pd.DataFrame())], dashboard).frame
    return dict(zip(table["Indicador"], table["Valor"]))


def test_snapshot_shows_the_last_month_informed_with_its_date():
    shown = _snapshot_of([3.6, 3.3, None], [40.0, 38.1, None], [13.0, 13.5, None])
    assert shown["NPL > 90d ex-360 (out/26)"] == "3,3%"
    assert shown["Cobertura PDD / NPL > 90d ex-360 (out/26)"] == "38,1%"
    assert shown["PL total"] == "R$ 87,0 mm"


def test_coverage_without_overdue_balance_is_not_applicable():
    assert _snapshot_of([0.0, 0.0, 0.0], [None, None, None], [0.0, 0.0, 0.0])["Cobertura PDD / NPL > 90d ex-360"] == "N/A · NPL zero"


def test_zero_receivables_do_not_imply_a_zero_default_rate_or_a_stale_ratio():
    base = pd.DataFrame({"competencia": ["10/2026", "11/2026"], "carteira_ex360": [100, 0], "pl_total": [150, 120],
                         "npl_over90_ex360": [5., 0.], "npl_over90_ex360_pct": [5., None],
                         "pdd_npl_over90_ex360_pct": [12., None]})
    table = _snapshot([("1", "Fundo", base, base, pd.DataFrame())], None).frame.set_index("Indicador")
    for field in ("NPL > 90d ex-360", "Cobertura PDD / NPL > 90d ex-360"):
        assert table.at[field, "Valor"] == "N/A · sem carteira"
        assert table.at[field, "Var. mensal"] == "N/D"


def test_qualified_compound_returns_follow_the_actual_series_window():
    from services.portfolio_ppt_content import RETURN_SERIES_COLUMN, _flag_returns

    name = "Sênior (até out/26)"
    frame = pd.DataFrame({RETURN_SERIES_COLUMN: [name], "Acum. 12m (%)": [.0002], "No ano (%)": [3.]})
    block = TableBlock("Acumulado", frame, {"Acum. 12m (%)": "percent:2"})
    used = {(name, "trailing_12m"): {"dez/25", "out/26"}, (name, "ytd"): {"out/26"}}
    marked, any_mark = _flag_returns(block, {(name,): {"dez/25"}}, observations=used, through=(26, 11))
    assert any_mark and marked.frame.iloc[0].tolist() == [name, "<0,01%*", 3.]
    assert not _flag_returns(block, {(name,): {"nov/26"}}, observations=used, through=(26, 11))[1]
    assert not _flag_returns(block, {(name,): {"nov/25"}}, through=(26, 11))[1]


def test_headline_uses_only_the_current_position_with_a_visible_change():
    from services.portfolio_ppt_content import SlideSpec
    from services.portfolio_ppt_export import _snapshot_headline

    frame = pd.DataFrame({"Indicador": ["NPL > 90d ex-360"], "Valor": ["3,7%"], "Var. mensal": ["-0,7 p.p."]})
    spec = SlideSpec("Snapshot", "A", (TableBlock("A", frame, snapshot=True),))
    assert _snapshot_headline(spec) == "NPL > 90d ex-360 caiu 0,7 p.p. no mês, para 3,7%"
    frame.at[0, "Var. mensal"] = "-0,0 p.p."
    assert not _snapshot_headline(spec)
    frame.at[0, "Var. mensal"] = "1,0 p.p."
    frame.at[0, "Indicador"] += " (out/26)"
    assert not _snapshot_headline(spec)


@pytest.mark.parametrize(("raw", "shown"), [
    ("S/M 11/06/2027–11/11/2027; júniorcondicionada", "S/M 11/06/2027–11/11/2027; júnior condicionada"),
    ("Sênior; oferta encerrada2025", "Sênior; oferta encerrada em 2025"),
])
def test_words_joined_by_the_pdf_layer_are_separated(raw, shown):
    from services.portfolio_ppt_content import _deck_units

    assert _deck_units(raw) == shown


def test_accumulated_return_affected_by_a_note_gets_an_asterisk():
    from services.portfolio_ppt_content import RETURN_SERIES_COLUMN, TableBlock, _flag_returns

    frame = pd.DataFrame({RETURN_SERIES_COLUMN: ["Sênior 1", "Júnior"], "Acum. 12m (%)": [15.2, None], "CDI 12m (%)": [14.1, 14.1]})
    block = TableBlock("Retorno acumulado por série · %", frame, {"Acum. 12m (%)": "percent:2", "CDI 12m (%)": "percent:2"})
    marked, found = _flag_returns(block, {("Júnior",): {"nov/26"}})
    assert found and marked.frame["Acum. 12m (%)"].tolist() == [15.2, "N/D*"]
    assert marked.frame["CDI 12m (%)"].tolist() == [14.1, 14.1]
    assert _flag_returns(block, {}) == (block, False)


@pytest.mark.parametrize(("volume", "expected"), [("R$ 800,00", None), ("R$ 100 milhões", 100.0), ("Até R$ 85 mi", 85.0), ("R$ 500.000,00", 0.5)])
def test_price_of_a_quota_is_not_an_issued_volume(volume, expected):
    from services.fidc_analytical_slide import _money_mm

    assert _money_mm(volume) == expected


def test_fixed_rate_is_kept_as_a_documented_remuneration():
    from services.fidc_analytical_slide import _clean_remuneration

    assert _clean_remuneration("Prefixada, 18,70% a.a.") == "Prefixada, 18,70% a.a."
    assert _clean_remuneration("prefixado 21,40% a.a.") == "prefixado 21,40% a.a."


def test_funds_of_the_same_family_keep_whole_and_distinct_names():
    from services.fund_name_display import short_fund_name

    legal = [f"{name} FIDC SEGMENTO MEIOS DE PAGAMENTO DE RESPONSABILIDADE LIMITADA" for name in (
        "SUMUP SMART I", "SUMUP SMART II", "SUMUP SMART III", "SUMUP SMART IV", "MT INSS RECEIVABLES V", "MT INSS RECEIVABLES VI",
        "SOL AGORA GREEN ESG", "IS SOL AGORA GREEN II ESG", "SOL AGORA GREEN III ESG")]
    shown = [short_fund_name(name) for name in legal]
    assert len(set(shown)) == len(shown) and not any(name.endswith("...") for name in shown)


def test_fund_sheets_share_the_columns_whatever_the_position():
    from services.portfolio_ppt_content import _fund_sheets_frame

    rows = [("A", {"Posição": "nov/26", "PL": "R$ 80,2 mm"}, ()), ("B", {"Posição documental": "out/26", "PL documental": "R$ 9,0 mm"}, ())]
    frame = _fund_sheets_frame(rows, lambda name: "")
    assert list(frame.columns) == ["Fundo", "Posição", "PL"]
    assert frame.values.tolist() == [["A", "nov/26", "R$ 80,2 mm"], ["B", "out/26", "R$ 9,0 mm"]]


def test_dated_values_do_not_split_the_comparison_by_columns():
    from services.portfolio_ppt_export import DEFAULT_STYLE, _table_chunks

    numeric = ("PL (R$ mm)", "Carteira ex-360 (R$ mm)", "Subordinação ex-360 (%)", "NPL > 90d ex-360 (%)", "Cobertura PDD / NPL > 90d (%)", "Duration (meses)")
    frame = pd.DataFrame([["LEO MADEIRAS MEIOS PAGAMENTO", "nov/26", "1.576,4", "1.120,4", "0,0 (out/26)", "0,0 (jan/26)", "> 1.000 (out/26)", "12,0 (jul/26)"]] * 6,
                         columns=["Fundo", "Posição", *numeric])
    chunks = _table_chunks(TableBlock("Comparação entre fundos", frame, {}, (), numeric), DEFAULT_STYLE)
    assert [list(chunk.frame.columns) for chunk in chunks] == [list(frame.columns)]


def test_peers_follow_the_value_they_compare_with():
    frame = pd.DataFrame({"Critério": ["Limite por devedor", "Prazo"], "Alfa": ["≤ 10% do PL", "360 dias"],
                          "Pares: Consignado": ["mediana 5% (1%–20%), n=9", "—"]})
    assert _fold_peers(frame)["Alfa"].tolist() == ["≤ 10% do PL · pares: mediana 5% (1%–20%), n=9", "360 dias"]
    assert list(_fold_peers(frame)) == ["Critério", "Alfa"]


def test_series_known_only_by_name_and_maturity_make_one_sentence():
    frame = pd.DataFrame({"Série / classe": ["1ª sênior", "2ª sênior", "10ª sênior", "11ª sênior"], "Data": [None, None, None, "01/2026"],
                          "Volume (R$ mm)": [None, None, None, "50"], "Remuneração": [None] * 3 + ["CDI + 3% a.a."],
                          "Amortização": ["Vencimento indicado 09/2027", None, None, "Mensal"]})
    rest, text = _undocumented_series(frame)
    assert text == "Sênior: 1ª (set/27), 2ª, 10ª. Vencimento entre parênteses."
    assert rest["Série / classe"].tolist() == ["11ª sênior"]
    assert _undocumented_series(frame.iloc[1:])[1] == ""  # two series stay in the table


def _cohorts(rows):
    frame = pd.DataFrame(rows, columns=["Safra", *(f"M{i}" for i in range(1, len(rows[0])))])
    return TableBlock("Safras", frame, {c: "percent:1" for c in frame.columns[1:]}, numeric_columns=tuple(frame.columns[1:]))


def test_cohort_months_without_arrears_leave_the_matrix_and_are_named():
    block = _short_cohorts(_cohorts([["jan/26", .3, 0., 0.], ["fev/26", 1.9, 0., 0.], ["mar/26", .4, 0., 0.]]))
    assert "(M2 e M3: zero)" in block.title
    assert isinstance(block, ChartBlock) and block.categories == ("jan/26", "fev/26", "mar/26") and block.series[0].values == (.3, 1.9, .4)
    wider = _short_cohorts(_cohorts([["jan/26", .3, .1, 0., 0.], ["fev/26", 1.9, .2, 0., 0.], ["mar/26", .4, 0., 0., 0.]]))
    assert list(wider.frame) == ["Safra", "M1", "M2"] and wider.numeric_columns == ("M1", "M2")


def test_one_rate_among_zeros_is_a_sentence_and_an_absent_one_is_not_a_zero():
    rows = [["jan/26", 0., 0.], ["fev/26", 2.4, 0.], ["mar/26", 0., 0.]]
    assert _short_cohorts(_cohorts(rows)).text == "Taxa zero em 3 safras, exceto 2,4% em M1 na safra fev/26."
    rows[2][2] = None
    unread = _cohorts(rows)
    assert _short_cohorts(unread) is unread


def test_excluded_returns_are_counted_once_and_closed_series_are_not():
    from services.fund_return_matrix import RETURN_SERIES_COLUMN
    def block(values):
        return TableBlock("Retorno acumulado por série · %", pd.DataFrame(
            {RETURN_SERIES_COLUMN: [f"Sênior · Série {i}" for i in range(1, len(values) + 1)], "Acum. até 12m (%)": values, "No ano (%)": values}))
    shown, said = _without_unavailable(block(["N/D*", "N/D*", "N/D*", None, 14.2]))
    assert said == "3 de 4 séries sem retorno acumulado disponível (N/D), listadas nas notas."
    assert 14.2 in shown.frame["No ano (%)"].tolist() and "N/D*" not in shown.frame["No ano (%)"].tolist()
    assert "Sênior · Série 2" in shown.notes[-1]
    assert _without_unavailable(block(["N/D*", "N/D*", 14.2]))[1] == ""
