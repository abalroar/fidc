from streamlit.testing.v1 import AppTest


def _history_controls():
    from types import SimpleNamespace
    from unittest.mock import patch
    import pandas as pd
    import streamlit as st
    from tabs import tab_mercado_livre

    portfolio = st.selectbox("Carteira", ["A", "B"])
    show = st.checkbox("Mostrar controle", value=True)
    st.session_state.setdefault("somatorio_fidcs_display_window", "24M")
    outputs = SimpleNamespace(
        consolidated_monthly=pd.DataFrame({"competencia": [f"{month:02}/2026" for month in range(1, 9)]}),
        metadata={"requested_window_option": "12M"},
    )
    if show:
        with patch.object(tab_mercado_livre, "_filter_outputs_by_competencia_months", side_effect=lambda outputs, **kwargs: kwargs):
            result = tab_mercado_livre._render_loaded_period_window(outputs, state_namespace=portfolio)
        st.session_state["result"] = result


def test_visual_window_survives_basket_switch_and_widget_cleanup_without_affecting_other_pages():
    app = AppTest.from_function(_history_controls).run()
    assert not app.exception
    app.radio[0].set_value("6M").run()
    assert app.session_state["result"]["mode"] == "6M"
    app.selectbox[0].set_value("B").run()
    assert app.session_state["result"]["mode"] == "12M"
    app.selectbox[0].set_value("A").run()
    assert app.radio[0].value == "6M"
    app.checkbox[0].uncheck().run()
    app.checkbox[0].check().run()
    assert app.radio[0].value == "6M"
    assert app.session_state["somatorio_fidcs_display_window"] == "24M"
    assert not app.exception


def _shared_history():
    from dataclasses import dataclass
    from datetime import date
    import pandas as pd
    import streamlit as st
    from services.ime_period import build_custom_period, build_preset_period
    from tabs import tab_mercado_livre as tab

    @dataclass
    class Snapshot:
        consolidated_monthly: pd.DataFrame
        metadata: dict

    # O mesmo arquivo pode atender às seis consultas, com os mesmos limites.
    chosen = st.selectbox("Consulta", [24, 3, 6, 9, 12, 36, "Datas"])
    period = (build_custom_period(start_month=date(2025, 12, 1), end_month=date(2026, 11, 1))
              if chosen == "Datas" else build_preset_period(end_month=date(2026, 11, 1), months=chosen))
    frame = pd.DataFrame({"competencia": pd.date_range("2023-11-01", periods=37, freq="MS").strftime("%m/%Y")})
    if st.checkbox("Sem dezembro"):
        frame = frame[frame.competencia != "12/2025"]
    outputs = tab._tag_outputs_requested_period(
        Snapshot(frame, {}), requested_period=period, calculation_period=tab._period_with_yoy_lookback(period),
    )
    st.session_state["result"] = tab._render_loaded_period_window(
        outputs, state_namespace="mesma-carteira", filter_outputs=lambda _, **kwargs: kwargs,
    )


def test_preset_change_updates_display_even_if_the_cached_history_is_identical():
    from datetime import date

    app = AppTest.from_function(_shared_history).run()
    for size, count in [(24, 25), (3, 3), (6, 6), (9, 9), (12, 13), (36, 37), ("Datas", 12), (12, 13)]:
        app.selectbox[0].set_value(size).run()
        assert not app.exception
        selected = app.session_state["result"]["months"]
        assert len(selected) == count, size
        assert selected[-1] == date(2026, 11, 1)
    app.radio[0].set_value("6M").run()
    app.run()
    assert len(app.session_state["result"]["months"]) == 6


def test_preset_keeps_the_annual_anchor_at_year_end():
    from datetime import date
    from services.ime_period import build_preset_period
    from tabs.tab_mercado_livre import _window_option_for_period

    assert _window_option_for_period(build_preset_period(end_month=date(2026, 12, 1), months=12)) == "12M"


def test_custom_bounds_with_missing_first_month_do_not_expand_to_earlier_reports():
    from datetime import date

    app = AppTest.from_function(_shared_history).run()
    app.checkbox[0].check().run()
    app.selectbox[0].set_value("Datas").run()
    assert not app.exception
    selected = app.session_state["result"]["months"]
    assert selected[0] == date(2026, 1, 1)
    assert selected[-1] == date(2026, 11, 1)


def test_custom_period_does_not_export_a_position_from_the_comparison_year():
    from datetime import date
    from types import SimpleNamespace
    from unittest.mock import patch
    import pandas as pd
    import pytest
    from services.ime_period import build_custom_period
    from services.portfolio_store import PortfolioFund
    from tabs import portfolio_page as page

    fund = PortfolioFund(cnpj="12345678000199", display_name="FIDC A")
    portfolio = SimpleNamespace(id="past", name="Teste", funds=(fund,))
    period = build_custom_period(start_month=date(2026, 11, 1), end_month=date(2026, 11, 1))
    history = SimpleNamespace(consolidated_monthly=pd.DataFrame({"competencia": ["11/2025", "10/2026"]}))
    runtime = {"results": {fund.cnpj: {"result": object()}}}
    with (
        patch.object(page.carteira_tab, "ensure_portfolio_ime_data", return_value=runtime),
        patch.object(page, "fetch_fidc_reporting_statuses", return_value={}),
        patch.object(page, "_load_fund_dashboards", return_value=({fund.cnpj: ("FIDC A", object())}, {})),
        patch.object(page, "build_portfolio_dashboard_bundle", return_value=None),
        patch.object(page.somatorio_tab, "resolve_somatorio_outputs", return_value=history),
        pytest.raises(page.PortfolioAnalysisUnavailable, match="Sem informes mensais"),
    ):
        page._load_portfolio_analysis_data(selected_portfolio=portfolio, period=period)
