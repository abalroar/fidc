from types import SimpleNamespace

import pandas as pd
import pytest

from services.portfolio_data_quality import (
    AGEING_BUCKETS, FALL, DataIssue, ageing_sentence, clean_dashboard, clean_for_presentation, fall_sentence, month_ranges, portfolio_gap_sentence,
    portfolio_gaps, return_problem, return_sentence,
)


@pytest.mark.parametrize(("value", "macro", "context", "expected"), [
    (1.25, "senior", {"change": 0.0, "amortized": 1.25}, ""),              # quota change plus amortization
    (-0.07, "senior", {"change": 0.0, "amortized": 1.25}, "amortizacao"),  # the payment was left out
    (0.0, "senior", {"change": 1.2}, "cota"),
    (118.0, "senior", {"change": -2.0}, "cota"),
    (-23.69, "mezzanino", {"change": -23.691}, ""),                        # a real loss stays
    (851.0, "subordinada", {"change": 851.0}, ""),
    (0.0, "senior", {"listed": False}, "sem_pl"),
    (None, "senior", {}, ""),
    (0.014, "senior", {"change": 1.42}, "cota"),                           # 1.4% filed as a fraction
    (0.0, "senior", {"change": 0.06}, ""),                                  # too small to matter
    (-0.20, "subordinada", {"change": 0.0}, ""),
    (-0.23, "senior", {"change": 0.17, "amortized": 1.15}, "cota"),
])
def test_return_is_checked_against_the_quota_value(value, macro, context, expected):
    assert return_problem(value, macro, **context) == expected


def _ageing(*months):
    return pd.DataFrame([{"competencia": f"{index:02d}/2026", "carteira_bruta": 1000.0, **dict(zip(AGEING_BUCKETS, values, strict=True))}
                         for index, values in enumerate(months, start=1)])


SPREAD = (20.0, 15.0, 12.0, 10.0, 8.0, 8.0, 10.0, 0.0, 0.0, 0.0)


def test_month_with_all_overdue_in_one_bucket_has_no_value_by_age():
    filed = _ageing(SPREAD, (83.0, *[0.0] * 9), SPREAD)
    outputs = SimpleNamespace(fund_monthly={"1": filed})
    cleaned, _, issues = clean_for_presentation(outputs, SimpleNamespace())
    assert cleaned.fund_monthly["1"]["atraso_ate30"].isna().tolist() == [False, True, False]
    assert filed["atraso_ate30"].tolist() == [20.0, 83.0, 20.0]
    assert [(issue.kind, issue.month) for issue in issues] == [("faixas", "fev/26")]
    assert "fev/26" in ageing_sentence(issues) and "até 30 dias" in ageing_sentence(issues)


def test_analysis_without_contradictions_is_not_rebuilt():
    outputs = SimpleNamespace(fund_monthly={"1": _ageing(SPREAD, SPREAD), "2": SimpleNamespace()})
    cleaned, _, issues = clean_for_presentation(outputs, SimpleNamespace())
    assert cleaned is outputs and issues == ()


def test_month_ranges_group_three_or_more_months():
    assert month_ranges(["mar/26", "jan/26", "abr/26", "mai/26"]) == "jan/26 e mar/26 a mai/26"


def _one_class(returns, quotas, *, macro="senior", junior=50_000_000.0, payments=()):
    """One class with its monthly returns (%), quota values and net worth."""
    months = [f"{month:02d}/2026" for month in range(1, len(returns) + 1)]
    key = f"{macro}:1"
    history = pd.DataFrame({"competencia": months, "class_key": key, "class_label": "Sênior 1", "class_macro": macro, "retorno_mensal_pct": returns})
    summary = pd.DataFrame([{"class_key": key, "class_label": "Sênior 1", "retorno_12m_pct": 5.0, "trailing_12m_status": "completo",
                             "trailing_12m_competencias_utilizadas": ", ".join(months)}])
    balances = [{"competencia": month, "class_key": key, "vl_cota": quota, "pl": worth} for month, (quota, worth) in zip(months, quotas, strict=True)]
    balances += [{"competencia": month, "class_key": "subordinada:1", "vl_cota": 1.0, "pl": junior} for month in months]
    dashboard = SimpleNamespace(quota_pl_history_df=pd.DataFrame(balances), event_history_df=pd.DataFrame(
        [{"competencia": month, "class_key": key, "event_type": "amortizacao", "valor_total": amount} for month, amount in payments]))
    outputs = SimpleNamespace(fund_monthly={}, fund_return_history={"1": history}, fund_return_summary={"1": summary})
    cleaned, _, issues = clean_for_presentation(outputs, SimpleNamespace(), {"1": dashboard})
    return cleaned.fund_return_history["1"]["retorno_mensal_pct"].tolist(), cleaned.fund_return_summary["1"].iloc[0], issues


WORTH = 100_000_000.0


def test_zero_of_the_first_month_is_not_a_return_and_leaves_the_window():
    monthly, summary, issues = _one_class([0.0, 1.0, 1.0], [(1000.0, WORTH), (1010.0, WORTH), (1020.1, WORTH)])
    assert monthly[0] == 0.0  # the first month of the window has no month before: nothing to say
    monthly, summary, issues = _one_class([0.0, 0.0, 1.0], [(None, 0.0), (1000.0, WORTH), (1010.0, WORTH)])
    assert pd.isna(monthly[1]) and monthly[2] == 1.0
    assert [issue.kind for issue in issues if issue.month == "fev/26"] == ["estreia"]
    # The accumulated return stands; the CDI is compared over the months counted.
    assert summary["retorno_12m_pct"] == 5.0
    assert "02/2026" not in summary["trailing_12m_competencias_utilizadas"] and "03/2026" in summary["trailing_12m_competencias_utilizadas"]


def test_unconfirmed_month_leaves_the_accumulated_return_without_value():
    monthly, summary, issues = _one_class([1.0, 118.0, 1.0], [(1000.0, WORTH), (980.0, WORTH), (989.8, WORTH)])
    assert monthly[0] == 1.0 and pd.isna(monthly[1]) and pd.isna(summary["retorno_12m_pct"])
    assert return_sentence(issues) == "Retorno N/D em Sênior 1 (fev/26). A variação da cota não confirma o retorno informado."


def test_senior_loss_confirmed_by_the_quota_is_kept_and_said():
    monthly, summary, issues = _one_class([1.0, -20.0], [(1000.0, WORTH), (800.0, WORTH)])
    assert monthly == [1.0, -20.0] and summary["retorno_12m_pct"] == 5.0
    assert [issue.kind for issue in issues] == [FALL]
    assert fall_sentence(issues) == ("Sênior 1 teve queda de cota (-20,00% em fev/26) com PL positivo na subordinada. "
                                     "O informe não registra amortização no mês.")
    assert return_sentence(issues) == ""


def test_return_sentence_counts_only_what_differs_between_series():
    def issue(kind, subject):
        return DataIssue(kind, "1", "jan/26", subject)

    same = [issue("cota", "A"), issue("cota", "B"), issue("amortizacao", "B")]
    assert return_sentence(same) == ("Retorno N/D em 2 séries. A cota não confirma o retorno em 2 séries "
                                     "e a amortização ficou fora do cálculo em 1 série. Os dois casos ocorrem em 1 série.")
    apart = [issue("cota", "A"), issue("amortizacao", "B")]
    assert return_sentence(apart) == ("Retorno N/D em 2 séries. A cota não confirma o retorno em 1 série "
                                      "e a amortização ficou fora do cálculo em 1 série.")


def test_total_overdue_stays_when_only_the_split_by_age_is_lost():
    months = ["10/2026", "11/2026"]
    filed = pd.DataFrame({"competencia": months, "npl_over1": [10.0, 11.0], "atraso_ate30": [2.0, 11.0]})
    cleaned = filed.assign(atraso_ate30=[2.0, None])
    over = pd.DataFrame({"competencia": months * 2, "ordem": [1, 1, 2, 2], "percentual": [50.0, 49.0, 40.0, 0.0], "valor": [10.0, 11.0, 8.0, 0.0]})
    shown = clean_dashboard(SimpleNamespace(default_over_history_df=over), filed, cleaned).default_over_history_df
    assert shown["percentual"].tolist()[:3] == [50.0, 49.0, 40.0] and pd.isna(shown["percentual"].iloc[3])
    lost = clean_dashboard(SimpleNamespace(default_over_history_df=over), filed, cleaned.assign(npl_over1=[10.0, None])).default_over_history_df
    assert pd.isna(lost["percentual"].iloc[1])


def test_unreliable_component_stops_at_affected_columns_and_dates_in_the_basket():
    from services.meli_credit_monitor import COHORT_STEPS

    bad = _ageing(SPREAD, (1000., *[0.] * 9), SPREAD, SPREAD, SPREAD)
    good = _ageing(*[SPREAD] * 5)
    basket = good.assign(npl_over1=[166., 1083., 166., 166., 166.], npl_over90_ex360_pct=4.,
                         roll_61_90_m3_pct=1., pl_total=2300., carteira_bruta=2000.)
    outputs = SimpleNamespace(fund_monthly={"bad": bad, "good": good}, consolidated_monthly=basket)
    first_step, _, lag = COHORT_STEPS[0]
    cohorts = pd.DataFrame({"cohort_dt": [pd.Timestamp("2026-02-01") - pd.DateOffset(months=lag),
                                            pd.Timestamp("2026-02-01"), pd.Timestamp("2026-03-01")],
                            "mes_ciclo": first_step, "valor_pct": 20., "numerador": 2., "denominador": 10.})
    monitor = SimpleNamespace(consolidated_monitor=basket, consolidated_cohorts=cohorts)
    cleaned, checked, issues = clean_for_presentation(outputs, monitor)
    assert [(issue.cnpj, issue.month) for issue in issues] == [("bad", "fev/26")]
    assert checked.consolidated_monitor.equals(cleaned.consolidated_monthly)
    assert checked.consolidated_monitor["npl_over1"].isna().tolist() == [False, True, False, False, False]
    assert checked.consolidated_monitor["roll_61_90_m3_pct"].isna().tolist() == [False, True, False, False, True]
    assert checked.consolidated_monitor["pl_total"].eq(2300.).all()
    assert checked.consolidated_cohorts["valor_pct"].isna().tolist() == [True, True, False]
    assert cohorts["valor_pct"].notna().all() and basket.loc[1, "npl_over1"] == 1083.
    assert cleaned.fund_monthly["good"] is good


def test_negative_or_incomplete_ageing_is_not_a_zero_and_the_ime_summary_cannot_restore_it():
    bad = _ageing(SPREAD, (-20., *SPREAD[1:]), (None, *SPREAD[1:])).assign(npl_over1=83.)
    cleaned, _, issues = clean_for_presentation(SimpleNamespace(fund_monthly={"x": bad}), None)
    assert [(issue.kind, issue.month) for issue in issues] == [("saldo", "fev/26"), ("saldo", "mar/26")]
    assert cleaned.fund_monthly["x"].npl_over1.isna().tolist() == [False, True, True]
    dashboard = SimpleNamespace(summary={"cobertura_pct": 150., "pl": 420.}, latest_competencia="03/2026")
    assert clean_dashboard(dashboard, bad, cleaned.fund_monthly["x"]).summary == {"cobertura_pct": None, "pl": 420.}
    assert dashboard.summary["cobertura_pct"] == 150.


def test_ageing_does_not_compare_non_consecutive_months():
    filed = _ageing(SPREAD, (83., *[0.] * 9)).assign(competencia=["01/2026", "04/2026"])
    assert clean_for_presentation(SimpleNamespace(fund_monthly={"x": filed}), None)[-1] == ()


def test_payment_can_reconcile_a_flat_return_and_reported_performance_is_never_invented():
    assert return_problem(0., "senior", change=-4., amortized=4.) == ""
    monthly, summary, issues = _one_class([1.0, 1.2], [(1000.0, WORTH), (1030.0, WORTH)])
    assert pd.isna(monthly[-1]) and pd.isna(summary["retorno_12m_pct"])
    assert [i.kind for i in issues] == ["cota"]
    monthly, _, issues = _one_class([1.0, 1.2], [(1000.0, WORTH), (980.0, WORTH)])
    assert monthly[-1] == 1.2 and [i.kind for i in issues] == ["diferenca"]


def test_amortization_per_unit_handles_flows_and_keeps_unexplained_differences_visible():
    from services.portfolio_data_quality import _clean_returns, issue_notes
    hist = pd.DataFrame([{"competencia": "02/2026", "class_key": "sr", "class_macro": "senior",
                          "class_label": "Cota 1", "retorno_mensal_pct": 1.0}])
    balances = pd.DataFrame([{"competencia": period, "class_key": "sr", "vl_cota": quota, "pl": WORTH}
                             for period, quota in [("01/2026", 1000.), ("02/2026", 960.)]])
    event = {"competencia": "02/2026", "class_key": "sr", "event_type": "amortizacao",
             "valor_total": WORTH * .07, "valor_cota": 50.}
    dashboard = SimpleNamespace(quota_pl_history_df=balances, event_history_df=pd.DataFrame([event]))
    shown, _, issues = _clean_returns("1", hist, pd.DataFrame(), dashboard)
    assert shown["retorno_mensal_pct"].iloc[0] == 1.0 and not issues
    dashboard.event_history_df = pd.DataFrame([dict(event, valor_cota=20.)])
    shown, _, issues = _clean_returns("1", hist, pd.DataFrame(), dashboard)
    assert shown["retorno_mensal_pct"].iloc[0] == 1.0
    assert len(issues) == 1 and issues[0].kind == "diferenca"
    assert "2,00% da cota anterior" in issue_notes(issues, {})[0]
    dashboard.event_history_df = pd.DataFrame([event, dict(event, valor_cota=None, valor_total=WORTH*.01)])
    _, _, issues = _clean_returns("1", hist, pd.DataFrame(), dashboard)
    assert "8,00% do PL anterior" in issue_notes(issues, {})[0]


def test_reused_series_numbers_never_splice_two_different_quota_histories():
    from services.portfolio_data_quality import SERIES_BREAK, _clean_returns, issue_notes, _possible_renumbering

    # Two distinct, unique balances exchange labels. The individual quota
    # prices remain within 2% across the two labels.
    balances = pd.DataFrame([
        {"competencia": month, "class_key": code, "class_macro": "senior", "qt_cotas": qty, "vl_cota": value,
         "pl": qty * value}
        for month, entries in [("12/2025", [("A", 2000., 10.), ("B", 5000., 100.)]),
                               ("01/2026", [("A", 5000., 101.), ("B", 2000., 10.1)])]
        for code, qty, value in entries])
    history = balances[["competencia", "class_key", "class_macro"]].copy()
    history["retorno_mensal_pct"] = 1.
    summary = pd.DataFrame({"class_key": ["A", "B"], "retorno_ano_pct": 1., "retorno_12m_pct": 2.01,
        "trailing_12m_status": "completo", "ytd_status": "completo",
        "trailing_12m_competencias_utilizadas": "12/2025, 01/2026", "ytd_competencias_utilizadas": "01/2026"})
    dashboard = SimpleNamespace(quota_pl_history_df=balances)
    monthly, totals, issues = _clean_returns("F", history, summary, dashboard)
    assert {issue.kind for issue in issues} == {SERIES_BREAK} and len(issues) == 2
    assert all("outras séries" in note for note in issue_notes(issues, {}))
    assert monthly["retorno_mensal_pct"].tolist() == [1.] * 4
    assert monthly["series_interruption"].tolist() == [False, False, True, True]
    assert totals["retorno_12m_pct"].isna().all() and totals["retorno_ano_pct"].tolist() == [1., 1.]
    assert "series_interruption" not in history and summary["retorno_12m_pct"].notna().all()
    # A single coincidence or a missing intermediate month is insufficient.
    dashboard.quota_pl_history_df = balances.iloc[:3]
    assert not _possible_renumbering(dashboard)
    dashboard.quota_pl_history_df = balances.replace({"01/2026": "02/2026"})
    assert not _possible_renumbering(dashboard)


def test_historical_cutoff_removes_future_cohort_observations_but_keeps_calendar_gaps():
    cohort = pd.DataFrame({"cohort_dt": [pd.Timestamp("2026-01-01")] * 3, "mes_ciclo": ["M1", "M2", "M3"],
                           "valor_pct": [0., None, 10.]})
    outputs = SimpleNamespace(fund_monthly={"a": pd.DataFrame()}, metadata={"display_period_end": "2026-03-01"})
    monitor = SimpleNamespace(fund_cohorts={"a": cohort}, consolidated_cohorts=cohort)
    _, clean, _ = clean_for_presentation(outputs, monitor)
    for table in (clean.fund_cohorts["a"], clean.consolidated_cohorts):
        assert table["mes_ciclo"].tolist() == ["M1", "M2"]
        assert table.at[0, "valor_pct"] == 0. and pd.isna(table.at[1, "valor_pct"])
    assert len(cohort) == 3


def test_reported_positive_month_with_unexplained_quota_gap_is_not_annualized_or_compounded():
    monthly, summary, issues = _one_class([1.0, 29.32], [(101.0, WORTH), (51.0, WORTH / 2)], macro="subordinada")
    assert monthly == [1., 29.32] and [i.kind for i in issues] == ["diferenca"]
    assert pd.isna(summary["retorno_12m_pct"])
    assert summary["retorno_12m_sem_conciliacao_pct"] == 5.0  # raw summary from the fixture


def test_zero_value_and_equity_on_both_closes_without_payment_do_not_support_a_positive_return():
    from services.portfolio_data_quality import issue_notes
    monthly, _, issues = _one_class([1.2, .5, 1.4], [(100., WORTH), (0., 0.), (0., 0.)])
    assert monthly[1] == .5  # positive opening balance, possibly the last payment
    assert pd.isna(monthly[2]) and [i.kind for i in issues] == ["sem_pl"]
    assert "1,40%" in issue_notes(issues, {})[0]
    monthly, _, _ = _one_class([1.2, .5], [(0., 0.), (0., 0.)], payments=[("02/2026", 10_000.)])
    assert monthly[1] == .5


def _portfolio_history(balances, worth, bought, securities):
    months = [f"{month:02d}/2026" for month in range(1, len(balances) + 1)]
    return (pd.DataFrame({"competencia": months, "carteira_bruta": balances, "carteira_ex360": balances, "pl_total": worth}),
            pd.DataFrame({"competencia": months, "aquisicoes": bought, "valores_mobiliarios": securities}))


GAP = ([270e6, 30e6, 295e6], [300e6, 300e6, 305e6], [40e6, 5e6, 41e6], [36.4e6, 294.2e6, 20e6])


def test_receivables_filed_under_another_asset_for_one_month_have_no_value():
    frame, assets = _portfolio_history(*GAP)
    dashboards = {"1": SimpleNamespace(asset_history_df=assets)}
    cleaned, _, issues = clean_for_presentation(SimpleNamespace(fund_monthly={"1": frame}), SimpleNamespace(), dashboards)
    shown = cleaned.fund_monthly["1"]
    assert shown["carteira_bruta"].isna().tolist() == shown["carteira_ex360"].isna().tolist() == [False, True, False]
    assert shown["pl_total"].tolist() == GAP[1]  # net worth was filed as usual
    assert portfolio_gap_sentence(issues) == ("Carteira N/D em fev/26: o informe traz R$ 30,0 MM em direitos creditórios e "
                                              "R$ 294,2 MM em valores mobiliários, contra R$ 36,4 MM no mês anterior.")
    assert portfolio_gap_sentence(issues, {"1": "Alfa"}).startswith("Carteira N/D em Alfa (fev/26)")


@pytest.mark.parametrize("position, values", [
    (2, [40e6, 5e6, 200e6]),        # the fund bought the portfolio again
    (1, [300e6, 60e6, 305e6]),      # net worth fell with it: a real reduction
    (2, [40e6, 5e6, None]),         # without the purchases nothing is said
    (0, [270e6, 200e6, 295e6]),     # an ordinary fall
])
def test_a_real_fall_of_the_receivables_stays_as_filed(position, values):
    history = list(GAP)
    history[position] = values
    assert portfolio_gaps(*_portfolio_history(*history)) == {}


@pytest.mark.parametrize("scale, hidden", [(2, True), (1000, False)])
def test_basket_loses_the_month_only_if_the_missing_balance_would_show(scale, hidden):
    frame, assets = _portfolio_history(*GAP)
    basket = frame.assign(carteira_bruta=[270e6 * scale] * 3, carteira_ex360=[270e6 * scale] * 3)
    cleaned, _, _ = clean_for_presentation(SimpleNamespace(fund_monthly={"1": frame}, consolidated_monthly=basket), SimpleNamespace(),
                                           {"1": SimpleNamespace(asset_history_df=assets)})
    assert bool(cleaned.consolidated_monthly["carteira_bruta"].isna()[1]) is hidden
