from __future__ import annotations

from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from services.portfolio_store import PortfolioFund, PortfolioRecord
from tabs import portfolio_page


class PortfolioPageTests(unittest.TestCase):
    def test_portfolio_views_end_with_document_curation(self) -> None:
        self.assertEqual(
            (
                "Estrutura",
                "Crédito e prazo",
                "Inadimplência",
                "Rentabilidade",
                "Documentos",
            ),
            portfolio_page.PORTFOLIO_VIEW_TABS,
        )

    def test_inline_loading_state_preserves_context_without_marketing_stages(self) -> None:
        portfolio = PortfolioRecord(
            id="portfolio-1",
            name="Carteira Crédito & Consignado",
            funds=(
                PortfolioFund(cnpj="33254370000104", display_name="FIDC A"),
                PortfolioFund(cnpj="11222333000181", display_name="FIDC B"),
            ),
            created_at="2026-05-14T00:00:00Z",
            updated_at="2026-05-14T00:00:00Z",
        )
        period = SimpleNamespace(label="01/2025 a 06/2026")

        html = portfolio_page._portfolio_loading_state_html(
            selected_portfolio=portfolio,
            period=period,
        )

        self.assertIn("Carteira Crédito &amp; Consignado", html)
        self.assertIn("01/2025 a 06/2026", html)
        self.assertIn("2 fundos", html)
        self.assertIn('role="status"', html)
        self.assertIn('aria-live="polite"', html)
        self.assertIn("Buscando informes mensais", html)
        self.assertNotIn("portfolio-loading-stage", html)
        self.assertNotIn("portfolio-loading-progress", html)
        self.assertNotIn("PREPARANDO ANÁLISE", html)
        self.assertNotIn("position: fixed", portfolio_page._PORTFOLIO_PAGE_CSS)
        self.assertNotIn("z-index: 999999", portfolio_page._PORTFOLIO_PAGE_CSS)
        self.assertNotIn("visibility: hidden", portfolio_page._PORTFOLIO_PAGE_CSS)

    def test_resolve_workflow_sections_orders_blocks_and_deduplicates(self) -> None:
        selected = [
            portfolio_page.SECTION_RETURNS,
            "fora-do-menu",
            portfolio_page.SECTION_AGING,
            portfolio_page.SECTION_RETURNS,
        ]

        resolved = portfolio_page._resolve_workflow_sections(selected)

        self.assertEqual(
            (
                portfolio_page.SECTION_AGING,
                portfolio_page.SECTION_RETURNS,
            ),
            resolved,
        )

    def test_curadoria_selection_does_not_force_monitoring_context(self) -> None:
        resolved = portfolio_page._resolve_workflow_sections([portfolio_page.SECTION_DEEP_DIVE])

        self.assertEqual(
            (
                portfolio_page.SECTION_DEEP_DIVE,
            ),
            resolved,
        )

    def test_workflow_selector_uses_fixed_basic_package_without_extra_controls(self) -> None:
        with (
            patch("tabs.portfolio_page.st.radio") as radio,
            patch("tabs.portfolio_page.st.multiselect") as multiselect,
        ):
            selected = portfolio_page._render_workflow_selector()

        self.assertEqual(portfolio_page.DEFAULT_SECTIONS, selected)
        self.assertNotIn(portfolio_page.SECTION_MONITORING, selected)
        self.assertIn(portfolio_page.SECTION_DEEP_DIVE, selected)
        radio.assert_not_called()
        multiselect.assert_not_called()

    def test_sections_grouped_for_render_keeps_related_blocks_together(self) -> None:
        groups = portfolio_page._sections_grouped_for_render(
            (
                portfolio_page.SECTION_AGING,
                portfolio_page.SECTION_RETURNS,
                portfolio_page.SECTION_MONITORING,
                portfolio_page.SECTION_DEEP_DIVE,
            )
        )

        self.assertEqual(
            (
                (
                    "Contexto e risco",
                    (
                        portfolio_page.SECTION_AGING,
                        portfolio_page.SECTION_RETURNS,
                    ),
                ),
                (
                    "Monitoramento e governança",
                    (
                        portfolio_page.SECTION_MONITORING,
                        portfolio_page.SECTION_DEEP_DIVE,
                    ),
                ),
            ),
            groups,
        )

    def test_preload_uses_returns_lookback_before_current_period(self) -> None:
        portfolio = PortfolioRecord(
            id="portfolio-1",
            name="Carteira Teste",
            funds=(PortfolioFund(cnpj="12345678000199", display_name="FIDC A"),),
            created_at="2026-05-14T00:00:00Z",
            updated_at="2026-05-14T00:00:00Z",
        )
        period = SimpleNamespace(cache_key="current", label="05/2023 a 04/2026")
        calculation_period = SimpleNamespace(cache_key="lookback", label="05/2022 a 04/2026")

        with (
            patch("tabs.portfolio_page.somatorio_tab._period_with_yoy_lookback", return_value=calculation_period),
            patch("tabs.portfolio_page._returns_outputs_cached", return_value=False),
            patch("tabs.portfolio_page.carteira_tab.ensure_portfolio_ime_data") as ensure_data,
        ):
            portfolio_page._preload_portfolio_data(
                selected_portfolio=portfolio,
                period=period,
                selected_sections=(
                    portfolio_page.SECTION_AGING,
                    portfolio_page.SECTION_RETURNS,
                ),
            )

        self.assertEqual(2, ensure_data.call_count)
        self.assertEqual(calculation_period, ensure_data.call_args_list[0].kwargs["period"])
        self.assertEqual(period, ensure_data.call_args_list[1].kwargs["period"])

    def test_rolling_dashboard_uses_the_calculation_files_even_on_an_output_cache_hit(self) -> None:
        from datetime import date
        from services.ime_period import build_preset_period, shift_month

        record = SimpleNamespace(id="ime-window")
        for size in (3, 6, 9, 12, 24, 36):
            period = build_preset_period(end_month=date(2026, 11, 1), months=size)
            source = portfolio_page._dashboard_load_period(period)
            self.assertEqual(source.start_month, shift_month(period.start_month, -12))
            self.assertEqual(source.end_month, period.end_month)
            for hit in (False, True):
                with (
                    patch.object(portfolio_page, "_returns_outputs_cached", return_value=hit),
                    patch.object(portfolio_page.carteira_tab, "ensure_portfolio_ime_data") as ensure,
                ):
                    portfolio_page._preload_portfolio_data(
                        selected_portfolio=record, period=period,
                        selected_sections=(portfolio_page.SECTION_AGING, portfolio_page.SECTION_RETURNS),
                    )
                    ensure.assert_called_once_with(selected_portfolio=record, period=source, show_spinner=False)

    def test_first_dashboard_sees_service_providers_without_a_prior_session(self) -> None:
        from datetime import date
        from services.ime_period import build_preset_period

        fund = PortfolioFund(cnpj="12345678000199", display_name="FIDC A")
        portfolio = SimpleNamespace(id="cold", name="Teste", funds=(fund,))
        period = build_preset_period(end_month=date(2026, 11, 1), months=12)
        calls = []
        runtime = {"results": {fund.cnpj: {"result": object()}}}

        def registry(cnpjs):
            self.assertEqual(cnpjs, {fund.cnpj})
            calls.append("registry")
            return {}

        def load(*args, **kwargs):
            calls.append("dashboard")
            return {fund.cnpj: ("FIDC A", SimpleNamespace())}, {}

        with (
            patch.object(portfolio_page.carteira_tab, "ensure_portfolio_ime_data", return_value=runtime) as ensure,
            patch.object(portfolio_page, "fetch_fidc_reporting_statuses", side_effect=registry),
            patch.object(portfolio_page, "_load_fund_dashboards", side_effect=load),
            patch.object(portfolio_page, "build_portfolio_dashboard_bundle", return_value=None),
            patch.object(portfolio_page.somatorio_tab, "resolve_somatorio_outputs", return_value=SimpleNamespace(metadata={})),
        ):
            loaded = portfolio_page._load_portfolio_analysis_data(selected_portfolio=portfolio, period=period)
        self.assertEqual(calls, ["registry", "dashboard"])
        self.assertEqual(ensure.call_args.kwargs["period"].start_month, date(2024, 12, 1))
        self.assertEqual([s.cnpj for s in loaded.scopes], [fund.cnpj])

    def test_monthly_view_includes_comparison_month_and_drops_buffer_only_fund(self) -> None:
        from datetime import date
        import pandas as pd
        from services.ime_period import build_custom_period

        custom = build_custom_period(start_month=date(2025, 12, 1), end_month=date(2026, 11, 1))
        self.assertEqual(portfolio_page._dashboard_load_period(custom), custom)
        months = pd.date_range("2025-11-01", periods=13, freq="MS").strftime("%m/%Y").tolist()
        outputs = SimpleNamespace(consolidated_monthly=pd.DataFrame({"competencia": months}))
        scopes = tuple(portfolio_page.PortfolioAnalysisScope(cnpj, cnpj, "fund", cnpj,
            SimpleNamespace(competencias=dates)) for cnpj, dates in (
                ("current", ["10/2025", *months]), ("outside", ["10/2025"]),
            ))
        analysis = portfolio_page.PortfolioAnalysisData(scopes, None, None, None, None, None, {}, {})
        with patch.object(portfolio_page, "filter_dashboard_to_competencias") as trim:
            filtered = portfolio_page._filter_analysis_dashboards_to_outputs(analysis, outputs)
        self.assertEqual([scope.cnpj for scope in filtered.scopes], ["current"])
        trim.assert_called_once_with(scopes[0].dashboard, months)
        self.assertIsNone(filtered.aggregate_bundle)

    def test_preload_skips_returns_when_output_cache_exists(self) -> None:
        portfolio = PortfolioRecord(
            id="portfolio-1",
            name="Carteira Teste",
            funds=(PortfolioFund(cnpj="12345678000199", display_name="FIDC A"),),
            created_at="2026-05-14T00:00:00Z",
            updated_at="2026-05-14T00:00:00Z",
        )
        period = SimpleNamespace(cache_key="current", label="05/2023 a 04/2026")
        calculation_period = SimpleNamespace(cache_key="lookback", label="05/2022 a 04/2026")

        with (
            patch("tabs.portfolio_page.somatorio_tab._period_with_yoy_lookback", return_value=calculation_period),
            patch("tabs.portfolio_page._returns_outputs_cached", return_value=True),
            patch("tabs.portfolio_page.carteira_tab.ensure_portfolio_ime_data") as ensure_data,
        ):
            portfolio_page._preload_portfolio_data(
                selected_portfolio=portfolio,
                period=period,
                selected_sections=(portfolio_page.SECTION_RETURNS,),
            )

        ensure_data.assert_not_called()

    def test_complete_portfolio_ppt_forwards_cdi_and_benchmark_inputs(self) -> None:
        from pptx import Presentation
        from pptx.util import Inches

        fixture_deck = Presentation()
        fixture_deck.slide_width = Inches(13.333)
        fixture_deck.slide_height = Inches(7.5)
        fixture_deck.slides.add_slide(fixture_deck.slide_layouts[6])
        fixture_buffer = BytesIO()
        fixture_deck.save(fixture_buffer)
        fixture_pptx = fixture_buffer.getvalue()
        cnpj = "12345678000199"
        outputs = SimpleNamespace(fund_monthly={cnpj: SimpleNamespace()})
        analysis = portfolio_page.PortfolioAnalysisData(
            scopes=(
                portfolio_page.PortfolioAnalysisScope(
                    value=cnpj,
                    label="FIDC A",
                    kind="fund",
                    cnpj=cnpj,
                    dashboard=SimpleNamespace(),
                ),
            ),
            aggregate_bundle=None,
            outputs=outputs,
            monitor_outputs=SimpleNamespace(),
            research_outputs=SimpleNamespace(),
            verification_report=None,
            dashboard_errors={},
            load_errors={},
        )
        portfolio = PortfolioRecord(
            id="portfolio-1",
            name="Carteira Teste",
            funds=(PortfolioFund(cnpj=cnpj, display_name="FIDC A"),),
            created_at="2026-05-14T00:00:00Z",
            updated_at="2026-05-14T00:00:00Z",
        )
        period = SimpleNamespace(label="07/2025 a 06/2026")
        cdi_by_fund = {cnpj: ("cdi-rate",)}
        benchmark_by_fund = {cnpj: {"senior:1": 0.035}}

        with (
            patch("tabs.portfolio_page.st.session_state", {}),
            patch(
                "services.on_demand_download.st.button",
                side_effect=lambda *args, **kwargs: kwargs["key"].endswith("::complete_pptx"),
            ),
            patch("services.on_demand_download.st.spinner", return_value=nullcontext()),
            patch(
                "tabs.portfolio_page.credit_tab.resolve_fund_return_export_inputs",
                return_value=(cdi_by_fund, benchmark_by_fund),
            ) as resolve_inputs,
            patch(
                "services.portfolio_ppt_export.build_portfolio_pptx_bytes",
                return_value=fixture_pptx,
            ) as build_pptx,
            patch("services.fidc_analytical_slide.build_slide_data", return_value=()) as analytical,
            patch("services.fidc_analytical_slide.build_fidc_analytical_xlsx_bytes", return_value=b"xlsx"),
            patch("tabs.portfolio_page._documentary_portfolio_content", return_value=(None, ())),
            patch("tabs.portfolio_page.build_consolidated_snapshot_excel_bytes", return_value=b"xlsx"),
            patch("tabs.portfolio_page.build_full_variable_excel_export_bytes", return_value=b"xlsx"),
            patch("tabs.portfolio_page.build_full_variable_csv_zip_bytes", return_value=b"zip"),
            patch("tabs.portfolio_page.st.expander", return_value=nullcontext()),
            patch("tabs.portfolio_page.st.download_button") as download_button,
        ):
            portfolio_page._render_unified_portfolio_download(
                analysis=analysis,
                selected_portfolio=portfolio,
                period=period,
            )

        resolve_inputs.assert_called_once_with(outputs=outputs, cnpjs=[cnpj])
        analytical.assert_called_once_with(portfolio.funds)
        build_pptx.assert_called_once()
        forwarded = build_pptx.call_args.kwargs
        self.assertIs(outputs, forwarded['outputs'])
        self.assertIs(analysis.monitor_outputs, forwarded['monitor_outputs'])
        self.assertIs(analysis.research_outputs, forwarded['research_outputs'])
        self.assertEqual(cdi_by_fund, forwarded['monthly_cdi_rates_by_fund'])
        self.assertEqual(benchmark_by_fund, forwarded['benchmark_spreads_by_fund'])
        self.assertEqual(portfolio.funds, forwarded['funds'])
        self.assertEqual(portfolio.name, forwarded['portfolio_name'])
        self.assertEqual(period.label, forwarded['requested_period_label'])
        self.assertEqual(portfolio.name, forwarded['presentation_context'].name)
        self.assertFalse(forwarded['include_conclusions'])
        self.assertIn('Curadoria documental: pacote comparativo não localizado para esta cesta.', forwarded['export_warnings'])
        exported = next(call.kwargs["data"] for call in download_button.call_args_list
                        if call.kwargs.get("mime") == "application/vnd.openxmlformats-officedocument.presentationml.presentation")
        document = Presentation(BytesIO(exported))
        self.assertEqual(exported, fixture_pptx)
        self.assertEqual(len(document.slides), 1)

    def test_transient_provider_failure_keeps_the_recoverable_cause(self) -> None:
        fund = PortfolioFund(cnpj="12345678000199", display_name="FIDC A")
        portfolio = PortfolioRecord(
            id="portfolio-1",
            name="Carteira Teste",
            funds=(fund,),
            created_at="2026-05-14T00:00:00Z",
            updated_at="2026-05-14T00:00:00Z",
        )
        period = SimpleNamespace(cache_key="current", label="07/2025 a 06/2026")
        runtime_state = {
            "results": {
                fund.cnpj: {
                    "result": None,
                    "error": TimeoutError("provider timeout"),
                    "context": {"automatic_retry_attempted": True},
                }
            }
        }

        with (
            patch("tabs.portfolio_page.carteira_tab.ensure_portfolio_ime_data", return_value=runtime_state),
            patch("tabs.portfolio_page.carteira_tab._build_loaded_dashboards_by_cnpj", return_value=({}, {})),
        ):
            with self.assertRaises(portfolio_page.PortfolioAnalysisUnavailable) as raised:
                portfolio_page._load_portfolio_analysis_data(
                    selected_portfolio=portfolio,
                    period=period,
                )

        failure = raised.exception
        self.assertTrue(failure.retryable)
        self.assertIn("fonte regulatória demorou", failure.message)
        self.assertIn("provider timeout", failure.details[0])

    def test_render_section_dispatches_existing_chart_renderers_unchanged(self) -> None:
        portfolio = Mock()
        period = Mock()

        with (
            patch("tabs.portfolio_page.carteira_tab.render_portfolio_aging_analysis") as aging,
            patch("tabs.portfolio_page.somatorio_tab.render_tab_somatorio_fidcs") as returns,
            patch("tabs.portfolio_page.monitoring_tab.render_tab_fidc_monitoring") as monitoring,
            patch("tabs.portfolio_page.deep_dive_tab.render_tab_deep_dive") as deep_dive,
        ):
            portfolio_page._render_section(
                section=portfolio_page.SECTION_AGING,
                selected_portfolio=portfolio,
                period=period,
            )
            portfolio_page._render_section(
                section=portfolio_page.SECTION_RETURNS,
                selected_portfolio=portfolio,
                period=period,
            )
            portfolio_page._render_section(
                section=portfolio_page.SECTION_MONITORING,
                selected_portfolio=portfolio,
                period=period,
            )
            portfolio_page._render_section(
                section=portfolio_page.SECTION_DEEP_DIVE,
                selected_portfolio=portfolio,
                period=period,
            )

        aging.assert_called_once_with(
            selected_portfolio=portfolio,
            period=period,
            section_mode="stacked",
        )
        returns.assert_called_once_with(
            period=period,
            selected_portfolio=portfolio,
            show_portfolio_controls=False,
            use_tabs=False,
            show_guide=False,
        )
        monitoring.assert_called_once_with(
            period=period,
            selected_portfolio=portfolio,
            show_portfolio_selector=False,
            use_tabs=False,
        )
        deep_dive.assert_called_once_with(
            selected_portfolio=portfolio,
            show_portfolio_selector=False,
            show_curation_tools=False,
            compact=True,
        )

    def test_document_curation_remains_available_without_analytics(self) -> None:
        portfolio = Mock(id="portfolio-1")
        period = SimpleNamespace(cache_key="period-1")
        tabs = [nullcontext() for _ in portfolio_page.PORTFOLIO_VIEW_TABS]
        for tab in tabs:
            tab.open = True  # Native 1.56 tabs expose their active state.
        failure = portfolio_page.PortfolioAnalysisUnavailable(message="Dados indisponíveis.")

        with (
            patch("tabs.portfolio_page.st.tabs", return_value=tabs),
            patch("tabs.portfolio_page.st.button", return_value=False),
            patch("tabs.portfolio_page.st.markdown") as markdown,
            patch("tabs.portfolio_page.diagnostics_enabled", return_value=False),
            patch("tabs.portfolio_page.deep_dive_tab.render_tab_deep_dive") as deep_dive,
        ):
            portfolio_page._render_unavailable_portfolio_views(
                selected_portfolio=portfolio,
                period=period,
                failure=failure,
            )

        self.assertEqual(len(portfolio_page.PORTFOLIO_VIEW_TABS), markdown.call_count)
        deep_dive.assert_called_once_with(
            selected_portfolio=portfolio,
            show_portfolio_selector=False,
            show_curation_tools=False,
            compact=True,
            portfolio_mode=True,
        )

    def test_retry_action_forces_a_fresh_load_and_reruns(self) -> None:
        portfolio = Mock(id="portfolio-1")
        period = SimpleNamespace(cache_key="period-1")
        tabs = [nullcontext() for _ in portfolio_page.PORTFOLIO_VIEW_TABS]
        for tab in tabs:
            tab.open = True  # Native 1.56 tabs expose their active state.
        failure = portfolio_page.PortfolioAnalysisUnavailable(message="Falha transitória.")
        session_state = {"portfolio_page_context_signature": "stale"}

        with (
            patch("tabs.portfolio_page.st.tabs", return_value=tabs),
            patch("tabs.portfolio_page.st.button", return_value=True),
            patch("tabs.portfolio_page.st.markdown"),
            patch("tabs.portfolio_page.st.session_state", session_state),
            patch("tabs.portfolio_page.st.rerun") as rerun,
            patch("tabs.portfolio_page.diagnostics_enabled", return_value=False),
            patch("tabs.portfolio_page.carteira_tab.load_portfolio_ime_data") as reload_data,
            patch("tabs.portfolio_page.deep_dive_tab.render_tab_deep_dive"),
        ):
            portfolio_page._render_unavailable_portfolio_views(
                selected_portfolio=portfolio,
                period=period,
                failure=failure,
            )

        reload_data.assert_called_once_with(
            selected_portfolio=portfolio,
            period=period,
        )
        self.assertNotIn("portfolio_page_context_signature", session_state)
        rerun.assert_called_once_with()

    def test_document_curation_remains_available_when_analytics_raise(self) -> None:
        portfolio = Mock(funds=())
        period = Mock()

        with (
            patch("tabs.portfolio_page._preload_portfolio_data", side_effect=RuntimeError("falha analítica")),
            patch("tabs.portfolio_page._render_unavailable_portfolio_views") as fallback,
        ):
            ready = portfolio_page._render_portfolio_analysis_surface(
                selected_portfolio=portfolio,
                period=period,
                selected_sections=portfolio_page.DEFAULT_SECTIONS,
            )

        self.assertFalse(ready)
        fallback.assert_called_once()
        self.assertIs(portfolio, fallback.call_args.kwargs["selected_portfolio"])
        self.assertIs(period, fallback.call_args.kwargs["period"])
        failure = fallback.call_args.kwargs["failure"]
        self.assertIsInstance(failure, portfolio_page.PortfolioAnalysisUnavailable)
        self.assertIn("falha inesperada", failure.message)
        self.assertIn("RuntimeError: falha analítica", failure.details)

    def test_portfolio_monitor_keeps_calculation_lookback_before_display_filter(self) -> None:
        calculation_outputs = SimpleNamespace(name="calculation")
        display_outputs = SimpleNamespace(name="display")
        monitor_outputs = SimpleNamespace(
            consolidated_monitor=SimpleNamespace(),
            fund_monitor={},
        )
        scope = portfolio_page.PortfolioAnalysisScope(
            value="consolidated",
            label="Consolidado",
            kind="consolidated",
            cnpj="",
            dashboard=SimpleNamespace(),
        )
        analysis = portfolio_page.PortfolioAnalysisData(
            scopes=(scope,),
            aggregate_bundle=None,
            outputs=calculation_outputs,
            monitor_outputs=None,
            research_outputs=None,
            verification_report=None,
            dashboard_errors={},
            load_errors={},
        )
        portfolio = SimpleNamespace(id="portfolio-1", name="Carteira de teste", funds=())
        period = SimpleNamespace(label="Janela de teste")
        tabs = [nullcontext() for _ in portfolio_page.PORTFOLIO_VIEW_TABS]
        for tab in tabs:
            tab.open = True  # Native 1.56 tabs expose their active state.

        with (
            patch("tabs.portfolio_page._preload_portfolio_data"),
            patch("tabs.portfolio_page._load_portfolio_analysis_data", return_value=analysis),
            patch(
                "tabs.portfolio_page.somatorio_tab._render_loaded_period_window",
                return_value=display_outputs,
            ),
            patch(
                "tabs.portfolio_page._filter_analysis_dashboards_to_outputs",
                return_value=portfolio_page.replace(analysis, outputs=display_outputs),
            ),
            patch(
                "tabs.portfolio_page.somatorio_tab._build_credit_monitor_for_display",
                return_value=monitor_outputs,
            ) as build_monitor,
            patch("tabs.portfolio_page.build_meli_research_outputs", return_value=SimpleNamespace()),
            patch("tabs.portfolio_page.verify_meli_research_outputs", return_value=SimpleNamespace()),
            patch("tabs.portfolio_page._render_analysis_coverage_alert"),
            patch("tabs.portfolio_page._render_unified_portfolio_download"),
            patch("tabs.portfolio_page._render_scope_selector", return_value=(scope,)),
            patch("tabs.portfolio_page.st.tabs", return_value=tabs),
            patch("tabs.portfolio_page.deep_dive_tab.render_tab_deep_dive"),
            patch("tabs.portfolio_page._render_structure_tab"),
            patch("tabs.portfolio_page._render_credit_term_tab"),
            patch("tabs.portfolio_page._render_delinquency_tab"),
            patch("tabs.portfolio_page._render_returns_tab"),
        ):
            ready = portfolio_page._render_portfolio_analysis_surface(
                selected_portfolio=portfolio,
                period=period,
                selected_sections=portfolio_page.DEFAULT_SECTIONS,
            )

        self.assertTrue(ready)
        build_monitor.assert_called_once_with(
            outputs=calculation_outputs,
            display_outputs=display_outputs,
        )


    def test_coverage_alert_names_the_months_that_failed_to_load(self) -> None:
        funds = tuple(PortfolioFund(cnpj=f"{index:014d}", display_name=f"FIDC Alfa {index}") for index in range(1, 8))
        analysis = portfolio_page.PortfolioAnalysisData(
            scopes=(), aggregate_bundle=None, outputs=SimpleNamespace(fund_monthly={}), monitor_outputs=None,
            research_outputs=None, verification_report=None, dashboard_errors={}, load_errors={},
            not_loaded_competencias={fund.cnpj: ("10/2026", "11/2026") for fund in funds},
        )
        with patch("tabs.portfolio_page.st.warning") as warning:
            portfolio_page._render_analysis_coverage_alert(
                analysis=analysis, selected_portfolio=SimpleNamespace(funds=funds)
            )
        text = warning.call_args.args[0]
        self.assertIn("não carregado por falha na fonte: Alfa 1 (out/26, nov/26)", text)
        self.assertIn("e mais 2 fundo(s)", text)
        self.assertIn("não são tratados como zero", text)

    def test_period_line_states_window_count_and_position_once(self) -> None:
        context = SimpleNamespace(historical_window="set-25 → set-26", common_position="09/2026")
        months = ["2025-09-01", *[f"2026-{month:02d}-01" for month in range(1, 10)]]
        outputs = SimpleNamespace(metadata={"display_period_months": months, "display_period_mode": "12M"})
        single, help_text = portfolio_page._period_line(context=context, display_outputs=outputs, fund_count=1)
        basket, _ = portfolio_page._period_line(context=context, display_outputs=outputs, fund_count=5)
        self.assertEqual("set/25 – set/26 · 10 competências · posição set/26", single)
        self.assertEqual("set/25 – set/26 · 10 competências · posição comum da cesta set/26", basket)
        self.assertIn("mesmo mês do ano anterior", help_text)

if __name__ == "__main__":
    unittest.main()


def test_ppt_history_uses_previous_payments_for_short_window_and_excludes_future_periods(monkeypatch):
    from dataclasses import dataclass

    @dataclass
    class Outputs:
        metadata: dict
        fund_return_history: dict
        fund_return_summary: dict
    full = SimpleNamespace(competencias=["11/2025", "12/2025", "01/2026", "02/2026"])
    screen = SimpleNamespace(competencias=["01/2026"])
    scope = SimpleNamespace(kind="fund", cnpj="A", dashboard=screen, snapshot_dashboard=full)
    outputs = Outputs({"display_period_end": "2026-02-01"}, {"A": "history"}, {"A": "totals"})
    analysis = SimpleNamespace(scopes=[scope], outputs=outputs)
    data, dashboards = portfolio_page._portfolio_ppt_history(analysis)
    assert data is outputs and dashboards["A"] is full
    outputs.metadata["display_period_end"] = "2026-01-01"
    def recompute(source, months, *, return_window_months):
        assert source is full and months == full.competencias[:-1] and return_window_months == 12
        return SimpleNamespace(return_history_df="jan", return_summary_df="YTD")
    monkeypatch.setattr(portfolio_page, "filter_dashboard_to_competencias", recompute)
    data, dashboards = portfolio_page._portfolio_ppt_history(analysis)
    assert data.fund_return_history == {"A": "jan"} and data.fund_return_summary == {"A": "YTD"}
    assert outputs.fund_return_summary["A"] == "totals"


def test_ppt_history_uses_calculator_vintage_when_only_one_payment_is_before_display():
    from dataclasses import dataclass
    import pandas as pd
    from services.return_evidence import ReturnEvidence

    @dataclass
    class Snapshot:
        competencias: list
        event_history_df: pd.DataFrame
        quota_pl_history_df: pd.DataFrame
        return_history_df: pd.DataFrame
    screen = Snapshot(["02/2026"], pd.DataFrame(), pd.DataFrame(), pd.DataFrame())
    scope = SimpleNamespace(kind="fund", cnpj="X", dashboard=screen, snapshot_dashboard=screen)
    payments = pd.DataFrame({"competencia": ["01/2026"], "event_type": ["amortizacao"], "valor_cota": [12.]})
    evidence = ReturnEvidence(["01/2026", "02/2026"], pd.DataFrame(), payments)
    outputs = SimpleNamespace(metadata={"display_period_end": "2026-02-01"},
                              fund_return_evidence={"X": evidence}, fund_return_history={"X": pd.DataFrame()})
    _, dashboards = portfolio_page._portfolio_ppt_history(SimpleNamespace(scopes=[scope], outputs=outputs))
    assert dashboards["X"].event_history_df.at[0, "valor_cota"] == 12.
    assert dashboards["X"].competencias == ["01/2026", "02/2026"]
    assert screen.event_history_df.empty and screen.competencias == ["02/2026"]


def test_return_download_context_uses_only_active_funds_even_when_one_failed():
    import pandas as pd

    outputs = SimpleNamespace(fund_monthly={"A": pd.DataFrame({"pl": [1.0]}), "B": pd.DataFrame()})
    analysis = SimpleNamespace(outputs=outputs, scopes=(), load_errors={"C": "indisponível"})
    with patch("tabs.portfolio_page.credit_tab.resolve_fund_return_export_inputs", return_value=({}, {})) as resolve:
        assert portfolio_page._portfolio_ppt_return_inputs(analysis) == (({}, {}), None)
    resolve.assert_called_once_with(outputs=outputs, cnpjs=["A"])
