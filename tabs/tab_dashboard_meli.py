from __future__ import annotations

from contextlib import nullcontext
from datetime import date
from html import escape
import re
from typing import Any, Iterable, Mapping

import pandas as pd
import streamlit as st

from services.fidc_model.b3_cdi import B3CdiMonthlyRate, fetch_b3_cdi_monthly_rates
from services.fund_return_benchmark import (
    FundReturnBenchmarkResolution,
    resolve_fund_return_benchmarks,
)
from services.fund_return_disclosures import CVM_RETURN_REINVESTMENT_NOTE
from services.fund_return_matrix import (
    build_fund_return_matrix,
    format_fund_return_matrix,
    fund_return_cdi_date_range,
)
from services.fund_name_display import short_fund_name
from services.ime_period import ImePeriodSelection, build_custom_period, current_default_end_month, month_options, shift_month
from services.meli_credit_monitor import (
    build_ex360_memory_table,
    build_meli_chart_axis_table,
    build_meli_methodology_table,
    build_meli_monitor_outputs,
    build_somatorio_dashboard_comparison,
    latest_row,
)
from services.meli_credit_monitor_ppt_export import build_dashboard_meli_pptx_bytes
from services.meli_credit_research import build_meli_research_outputs, build_research_excel_bytes
from services.meli_credit_research_verification import verify_meli_research_outputs
from services.meli_credit_monitor_visuals import (
    cohort_chart,
    duration_chart,
    npl_severity_chart,
    portfolio_growth_chart,
    research_roll_seasonality_chart,
    roll_rates_chart,
)
from services.mercado_livre_dashboard import (
    build_mercado_livre_outputs,
    extract_official_pl_history_from_wide_csv,
    load_outputs_from_cache,
    portfolio_identity_key,
    save_outputs_to_cache,
)
from services.portfolio_store import PortfolioRecord
from services.roll_rate_controls import (
    ROLL_RATES_NOTES,
    ROLL_SEASONALITY_CHARTS,
    available_roll_seasonality_specs,
    default_roll_seasonality_metric_ids,
)
from tabs import tab_fidc_ime as ime_tab
from tabs.ime_portfolio_support import (
    build_portfolio_record_label_lookup,
    enrich_portfolio_funds_with_catalog,
    list_saved_portfolios,
    load_fidc_catalog_cached,
    resolve_default_active_portfolio_id,
)
from tabs.tab_fidc_ime_carteira import (
    _build_loaded_dashboards_by_cnpj,
    _execute_portfolio_load_for_funds,
    _get_portfolio_runtime_state,
    ime_sources_from_results,
)


_DASHBOARD_MELI_CSS = """
<style>
.meli-kpi-grid {
    display: grid;
    grid-template-columns: repeat(6, minmax(120px, 1fr));
    gap: 8px;
    margin: 0.35rem 0 1rem 0;
}
.meli-kpi-card {
    border: 1px solid #E5E5E5;
    border-radius: 8px;
    padding: 9px 10px;
    background: #FFFFFF;
}
.meli-kpi-label {
    color: #6f7a87;
    font-size: 0.72rem;
    line-height: 1.2;
    margin-bottom: 4px;
}
.meli-kpi-value {
    color: #000000;
    font-size: 1.02rem;
    font-weight: 700;
    line-height: 1.2;
}
.meli-scope-current {
    background: #FFFFFF;
    border: 1px solid #E5E5E5;
    border-left: 4px solid #E47811;
    border-radius: 8px;
    margin: 0.25rem 0 0.85rem 0;
    padding: 9px 11px;
}
.meli-scope-current span {
    color: #6F7A87;
    display: block;
    font-size: 0.72rem;
    font-weight: 600;
    margin-bottom: 3px;
    text-transform: uppercase;
}
.meli-scope-current strong {
    color: #111827;
    display: block;
    font-size: 0.95rem;
    line-height: 1.3;
}
.meli-scope-current small {
    color: #6F7A87;
    display: block;
    font-size: 0.76rem;
    margin-top: 2px;
}
.meli-period-bar {
    display: flex;
    flex-wrap: nowrap;
    gap: 6px;
    overflow-x: auto;
    padding-bottom: 4px;
    margin: 0 0 0.6rem 0;
    scrollbar-width: thin;
}
.meli-period-bar span {
    align-items: center;
    background: #f8f9fa;
    border: 1px solid #eceff3;
    border-radius: 999px;
    color: #5a5a5a;
    display: inline-flex;
    flex: 0 0 auto;
    font-size: 0.72rem;
    gap: 4px;
    line-height: 1.2;
    padding: 4px 7px;
    white-space: nowrap;
}
.meli-period-bar strong {
    color: #212529;
    font-weight: 500;
}
.meli-chart-title {
    color: #000000;
    font-size: clamp(16px, 1.45vw, 18px);
    font-weight: 600;
    line-height: 1.25;
    margin: 0;
}
.meli-chart-heading {
    align-items: center;
    display: flex;
    gap: 7px;
    margin: 8px 0 8px 0;
    min-height: 24px;
}
.meli-info-dot {
    align-items: center;
    background: #FFFFFF;
    border: 1px solid #D8DCE2;
    border-radius: 999px;
    color: #5E6875;
    cursor: help;
    display: inline-flex;
    flex: 0 0 auto;
    font-size: 11px;
    font-weight: 700;
    height: 17px;
    justify-content: center;
    line-height: 1;
    position: relative;
    width: 17px;
}
.meli-info-dot:focus {
    outline: 2px solid #AEB8C4;
    outline-offset: 2px;
}
.meli-info-tooltip {
    background: #FFFFFF;
    border: 1px solid #D8DCE2;
    border-radius: 8px;
    box-shadow: 0 10px 28px rgba(15, 23, 42, 0.14);
    color: #20252B;
    display: none;
    font-size: 12px;
    font-weight: 400;
    left: 0;
    line-height: 1.4;
    max-height: 320px;
    overflow-y: auto;
    padding: 10px 12px;
    position: absolute;
    top: 23px;
    width: min(560px, 72vw);
    z-index: 1000;
}
.meli-info-dot:hover .meli-info-tooltip,
.meli-info-dot:focus .meli-info-tooltip {
    display: block;
}
.meli-tooltip-line {
    display: block;
    margin: 0 0 7px 0;
}
.meli-tooltip-line:last-child {
    margin-bottom: 0;
}
@media (max-width: 1180px) {
    .meli-kpi-grid {
        grid-template-columns: repeat(3, minmax(120px, 1fr));
    }
}
@media (max-width: 760px) {
    .meli-kpi-grid {
        grid-template-columns: repeat(2, minmax(120px, 1fr));
    }
}
</style>
"""

PORTFOLIO_GROWTH_NOTES: tuple[str, ...] = (
    "Carteira Bruta ex-360 = carteira bruta menos vencidos acima de 360 dias.",
    "Crescimento YoY compara a competência atual com o mesmo mês do ano anterior.",
)

NPL_SEVERITY_NOTES: tuple[str, ...] = (
    "Barras empilhadas por severidade.",
    "A carteira bruta ex-360 remove vencidos acima de 360 dias do denominador.",
    "O NPL remanescente é separado entre atraso inicial, de 1 a 90 dias, e atraso maduro, de 91 a 360 dias.",
)

def render_tab_dashboard_meli(period: ImePeriodSelection | None = None) -> None:
    portfolios = list_saved_portfolios()
    catalog_df = load_fidc_catalog_cached()
    selected_period = _render_period_panel(period)
    selected_portfolio = _render_portfolio_controls(portfolios)
    if selected_portfolio is None:
        st.info("Salve uma carteira na Soma de FIDCs para usar a Carteira de Crédito.")
        return
    selected_portfolio = _enrich_portfolio_record(selected_portfolio=selected_portfolio, catalog_df=catalog_df)
    runtime_state = _get_portfolio_runtime_state(selected_portfolio=selected_portfolio, period=selected_period)
    results = runtime_state.get("results") or {}
    session_key = _outputs_session_key(selected_portfolio=selected_portfolio, period=selected_period)

    if st.session_state.pop("_dashboard_meli_load_requested", False):
        cached_outputs = load_outputs_from_cache(
            portfolio_id=selected_portfolio.id,
            period_key=selected_period.cache_key,
            portfolio_funds=selected_portfolio.funds,
        )
        if cached_outputs is not None:
            st.session_state[session_key] = cached_outputs
            st.session_state[f"{session_key}::source"] = "cache"
            st.toast("Base da Carteira de Crédito reutilizada do storage.")
            st.rerun()
        _execute_portfolio_load_for_funds(
            selected_portfolio=selected_portfolio,
            period=selected_period,
            funds=tuple(selected_portfolio.funds),
            existing_results=None,
        )
        st.rerun()

    session_outputs = st.session_state.get(session_key)
    if session_outputs is not None:
        _render_outputs(
            outputs=session_outputs,
            selected_portfolio=selected_portfolio,
            period=selected_period,
            storage_source=str(st.session_state.get(f"{session_key}::source") or "cache"),
        )
        return

    if not results:
        _render_status_bar(selected_portfolio=selected_portfolio, period=selected_period, outputs=None, storage_source="não carregado")
        st.info("Clique em **Carregar análise** para montar as visões de crédito.")
        return

    dashboards_by_cnpj, dashboard_errors = _build_loaded_dashboards_by_cnpj(
        selected_portfolio=selected_portfolio,
        results=results,
    )
    if dashboard_errors:
        with st.expander("Fundos sem dashboard base", expanded=False):
            for cnpj, message in dashboard_errors.items():
                st.caption(f"**{cnpj}** - {message}")
    if not dashboards_by_cnpj:
        _render_status_bar(selected_portfolio=selected_portfolio, period=selected_period, outputs=None, storage_source="não carregado")
        st.warning("Nenhum fundo carregado com sucesso para montar a Carteira de Crédito.")
        return

    outputs = build_mercado_livre_outputs(
        portfolio_id=selected_portfolio.id,
        portfolio_name=selected_portfolio.name,
        dashboards_by_cnpj=dashboards_by_cnpj,
        period_label=selected_period.label,
        official_pl_by_cnpj=_build_official_pl_by_cnpj(results=results, cnpjs=list(dashboards_by_cnpj)),
    )
    save_outputs_to_cache(
        outputs,
        portfolio_id=selected_portfolio.id,
        period_key=selected_period.cache_key,
        portfolio_funds=selected_portfolio.funds,
        ime_sources=ime_sources_from_results(results),
    )
    st.session_state[session_key] = outputs
    st.session_state[f"{session_key}::source"] = "recalculado"
    _render_outputs(outputs=outputs, selected_portfolio=selected_portfolio, period=selected_period, storage_source="recalculado")


def _render_period_panel(global_period: ImePeriodSelection | None = None) -> ImePeriodSelection:
    end_month = current_default_end_month()
    options = ("12M", "24M", "36M", "YTD", "Customizado")
    selected = st.radio(
        "Janela da Carteira de Crédito",
        options=options,
        index=options.index("24M"),
        horizontal=True,
        key="dashboard_meli_load_window",
        help="Use 24M ou 36M para ler variação anual, roll rates e cohorts com mais contexto.",
    )
    if selected == "Customizado":
        max_options = month_options(end_month, months_back=119)
        default_start = global_period.start_month if global_period is not None else shift_month(end_month, -23)
        default_end = global_period.end_month if global_period is not None else end_month
        if default_start not in max_options:
            default_start = shift_month(end_month, -23)
        if default_end not in max_options:
            default_end = end_month
        left, right = st.columns(2)
        with left:
            start_month = st.selectbox(
                "Competência inicial",
                options=max_options,
                index=max_options.index(default_start),
                key="dashboard_meli_period_start",
                format_func=_format_month_label,
            )
        end_candidates = [value for value in max_options if value >= start_month]
        if default_end not in end_candidates:
            default_end = end_candidates[-1]
        with right:
            end_month_selected = st.selectbox(
                "Competência final",
                options=end_candidates,
                index=end_candidates.index(default_end),
                key="dashboard_meli_period_end",
                format_func=_format_month_label,
            )
        selected_period = build_custom_period(start_month=start_month, end_month=end_month_selected)
    elif selected == "YTD":
        selected_period = build_custom_period(start_month=date(end_month.year, 1, 1), end_month=end_month)
    else:
        months = int(selected.removesuffix("M"))
        selected_period = build_custom_period(start_month=shift_month(end_month, -(months - 1)), end_month=end_month)
    st.caption(f"{_format_month_label(selected_period.start_month)} → {_format_month_label(selected_period.end_month)}")
    return selected_period


def _render_portfolio_controls(portfolios: list[PortfolioRecord]) -> PortfolioRecord | None:
    if not portfolios:
        return None
    try:
        left, right = st.columns([5.0, 1.6], vertical_alignment="bottom")
    except TypeError:
        left, right = st.columns([5.0, 1.6])
    options = [portfolio.id for portfolio in portfolios]
    labels = build_portfolio_record_label_lookup(portfolios)
    default_id = st.session_state.get("dashboard_meli_portfolio_active_id")
    if default_id not in options:
        default_id = resolve_default_active_portfolio_id(portfolios)
        st.session_state["dashboard_meli_portfolio_active_id"] = default_id
    with left:
        selected_id = st.selectbox(
            "Carteira salva",
            options=options,
            index=options.index(default_id),
            key="dashboard_meli_portfolio_active_id",
            format_func=lambda value: labels.get(value, value),
        )
    with right:
        if st.button("Carregar análise", key="dashboard_meli_load_button", type="secondary", use_container_width=True):
            st.session_state["_dashboard_meli_load_requested"] = True
            st.rerun()
    return next((portfolio for portfolio in portfolios if portfolio.id == selected_id), None)


def _render_outputs(
    *,
    outputs,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    storage_source: str,
    use_tabs: bool = True,
) -> None:  # noqa: ANN001
    _render_status_bar(selected_portfolio=selected_portfolio, period=period, outputs=outputs, storage_source=storage_source)
    render_dashboard_meli_analysis(
        outputs=outputs,
        selected_portfolio=selected_portfolio,
        download_key_prefix="dashboard_meli",
        pptx_file_token=_safe_file_token(selected_portfolio.name),
        use_tabs=use_tabs,
    )


def render_dashboard_meli_analysis(
    *,
    outputs,
    selected_portfolio: PortfolioRecord,
    monitor_outputs=None,
    research_outputs=None,
    verification_report: pd.DataFrame | None = None,
    pptx_bytes: bytes | None = None,
    pptx_label: str = "Exportar deck de comitê (PPTX)",
    pptx_file_name: str | None = None,
    excel_label: str = "Baixar base research Excel",
    excel_file_name: str | None = None,
    download_key_prefix: str = "dashboard_meli",
    pptx_file_token: str | None = None,
    use_tabs: bool = True,
    show_guide: bool = True,
    show_downloads: bool = True,
) -> None:  # noqa: ANN001
    """Renderiza a visão de crédito MELI a partir da base canônica já carregada."""
    if monitor_outputs is None:
        monitor_outputs = build_meli_monitor_outputs(outputs)
    if research_outputs is None:
        research_outputs = build_meli_research_outputs(monitor_outputs)
    if verification_report is None:
        verification_report = verify_meli_research_outputs(monitor_outputs, research_outputs)
    if show_guide:
        _render_guide()
    file_token = pptx_file_token or _safe_file_token(selected_portfolio.name)
    if pptx_bytes is None:
        pptx_bytes = build_dashboard_meli_pptx_bytes(monitor_outputs, research_outputs)
    if show_downloads:
        excel_bytes = build_research_excel_bytes(research_outputs, verification_report)
        st.download_button(
            pptx_label,
            data=pptx_bytes,
            file_name=pptx_file_name or f"analise_credito_graficos_{file_token}.pptx",
            mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            key=f"{download_key_prefix}_pptx_download::{selected_portfolio.id}",
            use_container_width=True,
        )
        with st.expander("Dados da análise para diligência", expanded=False):
            st.download_button(
                excel_label,
                data=excel_bytes,
                file_name=excel_file_name or f"analise_credito_research_{file_token}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"{download_key_prefix}_research_xlsx_download::{selected_portfolio.id}",
                use_container_width=True,
            )
    def _render_main_view() -> None:
        _render_consolidated_dashboard(
            monitor_outputs,
            research_outputs,
            key_prefix=download_key_prefix,
        )

    def _render_funds_view() -> None:
        _render_fund_dashboards(
            outputs,
            monitor_outputs,
            research_outputs=research_outputs,
            selected_portfolio=selected_portfolio,
        )

    def _render_audit_view() -> None:
        _render_audit(outputs, monitor_outputs, research_outputs, verification_report)

    _render_kpis(monitor_outputs.consolidated_monitor)
    if use_tabs:
        main_tab, funds_tab, audit_tab = st.tabs(["Consolidado", "Fundo individual", "Auditoria"])
        with main_tab:
            _render_main_view()
        with funds_tab:
            _render_funds_view()
        with audit_tab:
            _render_audit_view()
    else:
        _render_stacked_funds_view(
            outputs=outputs,
            monitor_outputs=monitor_outputs,
            selected_portfolio=selected_portfolio,
            research_outputs=research_outputs,
        )
        st.markdown("#### Consolidado")
        _render_main_view()
        with st.expander("Auditoria e conciliações da análise de crédito", expanded=False):
            _render_audit(outputs, monitor_outputs, research_outputs, verification_report, compact=True)
    _render_methodology(research_outputs)


def _render_consolidated_dashboard(
    monitor_outputs,
    research_outputs=None,
    *,
    key_prefix: str = "dashboard_meli",
) -> None:  # noqa: ANN001
    _chart_title("Carteira Bruta ex-360 e crescimento YoY", PORTFOLIO_GROWTH_NOTES)
    st.altair_chart(portfolio_growth_chart(monitor_outputs.consolidated_monitor), use_container_width=True)

    _chart_title("NPL ex-360 por severidade", NPL_SEVERITY_NOTES)
    st.altair_chart(npl_severity_chart(monitor_outputs.consolidated_monitor), use_container_width=True)

    _chart_title(
        "Roll rates",
        ROLL_RATES_NOTES,
    )
    st.altair_chart(roll_rates_chart(monitor_outputs.consolidated_monitor), use_container_width=True)

    _render_consolidated_research_charts(research_outputs, key_prefix=key_prefix)

    _chart_title("Duration por FIDC", ("Consolidado ponderado por saldo.", *_duration_notes()))
    st.altair_chart(duration_chart(monitor_outputs.consolidated_monitor, monitor_outputs.fund_monitor), use_container_width=True)

    _chart_title("Cohorts recentes", _cohort_notes())
    st.altair_chart(cohort_chart(monitor_outputs.consolidated_cohorts), use_container_width=True)


def _render_consolidated_research_charts(research_outputs, *, key_prefix: str = "dashboard_meli") -> None:  # noqa: ANN001
    if research_outputs is None:
        return
    roll_df = _filter_research_scope(getattr(research_outputs, "roll_seasonality", pd.DataFrame()), "consolidado::")
    if roll_df.empty:
        return
    _render_research_roll_charts(roll_df, key=f"{key_prefix}_roll_seasonality_metrics")


def _render_research_roll_charts(
    roll_df: pd.DataFrame, *, key: str, interactive_help: bool = False,
    portfolio_mode: bool = False,
) -> None:
    specs = available_roll_seasonality_specs(roll_df)
    if not specs:
        return
    metric_ids = [spec["metric_id"] for spec in specs]
    labels = {spec["metric_id"]: spec["title"].removesuffix(" por mês do ano") for spec in specs}
    if portfolio_mode:
        _chart_title(
            "Sazonalidade",
            (
                "Eixo X: mês do ano. Cada linha compara anos diferentes dentro do mesmo bucket.",
                "O percentual é recalculado por numerador e denominador do escopo selecionado.",
            ),
            interactive_help=True,
        )
    selected_metric_ids = st.multiselect(
        "Faixas de atraso" if portfolio_mode else "Rolls por mês do ano",
        options=metric_ids,
        default=default_roll_seasonality_metric_ids(specs),
        key=key,
        format_func=lambda value: labels.get(value, str(value)),
        help="Escolha quais buckets sazonais quer ver. O gráfico principal de Roll rates permanece sempre exibido acima.",
        **({"label_visibility": "collapsed"} if portfolio_mode else {}),
    )
    if not selected_metric_ids:
        st.caption("Selecione ao menos um bucket de roll para exibir a sazonalidade.")
        return
    selected = set(selected_metric_ids)
    for spec in specs:
        if spec["metric_id"] not in selected:
            continue
        _chart_title(
            labels[spec["metric_id"]] if portfolio_mode else spec["title"],
            (
                spec["note"],
                "Eixo X: mês do ano. Cada linha compara anos diferentes dentro do mesmo bucket.",
                "O percentual é recalculado por numerador e denominador do escopo selecionado.",
            ),
            **({"interactive_help": True} if interactive_help or portfolio_mode else {}),
        )
        st.altair_chart(
            research_roll_seasonality_chart(
                roll_df, metric_id=spec["metric_id"],
                **({"portfolio_mode": True} if portfolio_mode else {}),
            ),
            use_container_width=True,
        )


def _render_stacked_funds_view(
    *,
    outputs,
    monitor_outputs,
    selected_portfolio: PortfolioRecord,
    research_outputs=None,
) -> None:  # noqa: ANN001
    fund_monitor = getattr(monitor_outputs, "fund_monitor", {}) or {}
    if fund_monitor:
        st.markdown("#### Fundo individual")
    if len(fund_monitor) == 1:
        _render_fund_return_table(outputs=outputs, cnpj=next(iter(fund_monitor)))
        return
    _render_fund_dashboards(
        outputs,
        monitor_outputs,
        research_outputs=research_outputs,
        selected_portfolio=selected_portfolio,
    )


def _render_fund_dashboards(
    outputs,
    monitor_outputs,
    *,
    research_outputs=None,
    selected_portfolio: PortfolioRecord,
) -> None:  # noqa: ANN001
    if not monitor_outputs.fund_monitor:
        st.info("Sem fundos individuais carregados.")
        return
    selected_cnpj = _render_monitor_fund_selectbox(
        monitor_outputs,
        key=f"dashboard_meli_fund::{selected_portfolio.id}",
    )
    selected_cnpjs = [selected_cnpj] if selected_cnpj else []
    if not selected_cnpjs:
        st.caption("Selecione um fundo para exibir a análise individual.")
        return
    for cnpj in selected_cnpjs:
        monitor = monitor_outputs.fund_monitor[cnpj]
        _render_selected_fund_context(monitor, cnpj=cnpj)
        _render_fund_return_table(outputs=outputs, cnpj=cnpj)
        _chart_title("Carteira Bruta ex-360 e crescimento YoY", PORTFOLIO_GROWTH_NOTES)
        st.altair_chart(portfolio_growth_chart(monitor), use_container_width=True)

        _chart_title("NPL ex-360 por severidade", NPL_SEVERITY_NOTES)
        st.altair_chart(npl_severity_chart(monitor), use_container_width=True)

        _chart_title("Roll rates", ROLL_RATES_NOTES)
        st.altair_chart(roll_rates_chart(monitor), use_container_width=True)

        if research_outputs is not None:
            roll_df = _filter_research_scope(
                getattr(research_outputs, "roll_seasonality", pd.DataFrame()),
                _research_scope_key("fundo", cnpj),
            )
            if not roll_df.empty:
                _render_research_roll_charts(
                    roll_df,
                    key=f"dashboard_meli_fund_roll::{selected_portfolio.id}::{cnpj}",
                )

        _chart_title("Duration", _duration_notes())
        st.altair_chart(duration_chart(pd.DataFrame(), {cnpj: monitor}), use_container_width=True)

        _chart_title("Cohorts recentes", _cohort_notes())
        st.altair_chart(cohort_chart(monitor_outputs.fund_cohorts.get(cnpj, pd.DataFrame())), use_container_width=True)


@st.cache_data(ttl=3600, show_spinner="Buscando e compondo o CDI realizado na B3...")
def _fetch_fund_return_cdi_rates(
    start_date_iso: str,
    end_date_iso: str,
) -> tuple[B3CdiMonthlyRate, ...]:
    return fetch_b3_cdi_monthly_rates(
        date.fromisoformat(start_date_iso),
        date.fromisoformat(end_date_iso),
        cache_bdi=True,
    )


def _resolve_fund_return_cdi_rates(
    *,
    outputs: Any,
    cnpj: str,
) -> tuple[tuple[B3CdiMonthlyRate, ...], str | None]:
    query_range = fund_return_cdi_date_range(outputs, cnpj)
    if query_range is None:
        return (), None
    start_date, end_date = query_range
    try:
        rates = _fetch_fund_return_cdi_rates(start_date.isoformat(), end_date.isoformat())
    except Exception as exc:  # noqa: BLE001
        return (), f"{type(exc).__name__}: {exc}"
    return rates, None


def _build_fund_return_table(
    *,
    outputs: Any,
    cnpj: str,
    monthly_cdi_rates: tuple[B3CdiMonthlyRate, ...] | None = None,
    benchmark_spreads: Mapping[str, float] | None = None,
) -> pd.DataFrame:
    return format_fund_return_matrix(
        build_fund_return_matrix(
            outputs,
            cnpj,
            months=12,
            monthly_cdi_rates=monthly_cdi_rates,
            benchmark_spreads=benchmark_spreads,
        )
    )


def _fund_return_period_caption(table: pd.DataFrame, summary: pd.DataFrame) -> str:
    month_columns = [
        str(column).lower().replace("-", "/") for column in table.columns
        if re.fullmatch(r"(?:jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)[-/]\d{2}", str(column), flags=re.IGNORECASE)
    ]
    if month_columns:
        period = month_columns[0] if len(month_columns) == 1 else f"{month_columns[0]}–{month_columns[-1]}"
        return f"Janela de 12 meses · {period} · retornos em %; spreads em % a.a.; gaps em bps."
    if not summary.empty and "latest_competencia" in summary:
        dates = pd.to_datetime(summary["latest_competencia"], format="%m/%Y", errors="coerce").dropna()
        if not dates.empty:
            latest = dates.max()
            period = _format_month_label(latest.date())
            return f"Janela de 12 meses até {period} · retornos em %; spreads em % a.a.; gaps em bps."
    return "Janela própria de 12 meses · retornos em %; spreads em % a.a.; gaps em bps."


def _render_fund_return_table(
    *, outputs, cnpj: str, compact: bool = False, portfolio_mode: bool = False,
) -> None:  # noqa: ANN001
    monthly_cdi_rates, cdi_error = _resolve_fund_return_cdi_rates(outputs=outputs, cnpj=cnpj)
    benchmark_resolution = _resolve_fund_return_benchmark(outputs=outputs, cnpj=cnpj)
    table_df = _build_fund_return_table(
        outputs=outputs,
        cnpj=cnpj,
        monthly_cdi_rates=monthly_cdi_rates,
        benchmark_spreads=benchmark_resolution.spreads_by_class_key,
    )
    if table_df.empty:
        st.caption("Rentabilidade por série não disponível para este fundo.")
        return

    summary_df = (getattr(outputs, "fund_return_summary", {}) or {}).get(cnpj, pd.DataFrame())
    cdi_source = str(table_df.attrs.get("cdi_source") or "B3 CDI realizado")
    cdi_note = (
        f"Fonte do CDI: {cdi_source}, composto diariamente; sem uso de curva projetada. "
        "O spread implícito é a taxa anual que reconcilia a rentabilidade observada com esse CDI nas mesmas "
        "competências; é um diagnóstico econômico, não uma taxa contratual."
    )
    chart_notes = (
        "Últimos 12 meses-calendário até a competência mais recente do fundo.",
        "Acumulados compostos geometricamente; YTD considera janeiro até a competência mais recente.",
        "CDI realizado B3/Cetip composto nos mesmos meses efetivamente usados pela rentabilidade de cada série.",
        "Spread CDI implícito anualizado em 252 dias úteis e comparado ao CDI+ fixo da emissão quando a associação documental é inequívoca.",
    )
    concise = compact or portfolio_mode
    if concise:
        _chart_title(
            "Rentabilidade" if portfolio_mode else "Rentabilidade por série",
            (*chart_notes, cdi_note, CVM_RETURN_REINVESTMENT_NOTE),
            interactive_help=True,
        )
    else:
        _chart_title("Rentabilidade por série", chart_notes)
    if portfolio_mode:
        st.caption(_fund_return_period_caption(table_df, summary_df))
        # The series name stays visible while the monthly columns scroll.
        st.dataframe(table_df, width="stretch", hide_index=True,
                     column_config={str(table_df.columns[0]): st.column_config.Column(pinned=True)})
    else:
        st.dataframe(table_df, width="stretch", hide_index=True)
    if concise:
        _render_fund_return_benchmark_diagnostics(benchmark_resolution, compact=True)
    else:
        st.caption(cdi_note)
        st.caption(r"\* " + CVM_RETURN_REINVESTMENT_NOTE)
        _render_fund_return_benchmark_diagnostics(benchmark_resolution)
    if cdi_error:
        st.warning("CDI acumulado indisponível: a consulta à B3/Cetip falhou. Nenhum fallback projetado foi aplicado.")
    missing_cdi = tuple(table_df.attrs.get("cdi_missing_competencias") or ())
    if missing_cdi and not cdi_error:
        st.warning(
            "CDI acumulado indisponível nas linhas afetadas: a base B3/Cetip está ausente ou incompleta em "
            + ", ".join(missing_cdi)
            + "."
        )
    gaps = (
        ("Acumulado de 12 meses indisponível", "trailing_12m_status", "trailing_12m_competencias_ausentes"),
        ("YTD indisponível", "ytd_status", "ytd_competencias_ausentes"),
    )
    if portfolio_mode:
        # One short line on screen; the missing competences stay one click away.
        details = [
            (prefix, _return_gap_details(summary_df, status_column=status, missing_column=missing))
            for prefix, status, missing in gaps
        ]
        details = [(prefix, items) for prefix, items in details if items]
        if details:
            summary = " · ".join(f"{prefix} em {len(items)} série(s)" for prefix, items in details)
            body = "".join(
                f"<p><b>{escape(prefix)}</b> porque há competência necessária sem retorno reportado. "
                f"{escape('; '.join(items))}</p>"
                for prefix, items in details
            )
            st.markdown(
                f"<details class='portfolio-return-gaps'><summary>{escape(summary)}</summary>{body}</details>",
                unsafe_allow_html=True,
            )
        return
    for prefix, status, missing in gaps:
        _render_return_gap_warning(summary_df, status_column=status, missing_column=missing, prefix=prefix)


def _resolve_fund_return_benchmark(
    *,
    outputs: Any,
    cnpj: str,
) -> FundReturnBenchmarkResolution:
    history_df = (getattr(outputs, "fund_return_history", {}) or {}).get(cnpj, pd.DataFrame())
    summary_df = (getattr(outputs, "fund_return_summary", {}) or {}).get(cnpj, pd.DataFrame())
    series_df = history_df if isinstance(history_df, pd.DataFrame) and not history_df.empty else summary_df
    return resolve_fund_return_benchmarks(cnpj, series_df)


def resolve_fund_return_export_inputs(
    *,
    outputs: Any,
    cnpjs: Iterable[str],
) -> tuple[
    dict[str, tuple[B3CdiMonthlyRate, ...]],
    dict[str, dict[str, float]],
]:
    """Resolve os mesmos insumos de CDI e benchmark usados pela subaba."""
    monthly_cdi_rates_by_fund: dict[str, tuple[B3CdiMonthlyRate, ...]] = {}
    benchmark_spreads_by_fund: dict[str, dict[str, float]] = {}
    for raw_cnpj in cnpjs:
        cnpj = str(raw_cnpj)
        rates, _ = _resolve_fund_return_cdi_rates(outputs=outputs, cnpj=cnpj)
        benchmark = _resolve_fund_return_benchmark(outputs=outputs, cnpj=cnpj)
        monthly_cdi_rates_by_fund[cnpj] = rates
        benchmark_spreads_by_fund[cnpj] = dict(benchmark.spreads_by_class_key)
    return monthly_cdi_rates_by_fund, benchmark_spreads_by_fund


_BENCHMARK_STATUS_LABELS = {
    "resolved": "Aplicado",
    "invalid_cnpj": "CNPJ inválido",
    "profile_load_error": "Falha ao ler perfil documental",
    "profile_unavailable": "Perfil documental indisponível",
    "profile_not_manually_curated": "Perfil sem curadoria manual",
    "profile_cnpj_mismatch": "CNPJ divergente no perfil",
    "missing_class_key": "Identidade da série ausente",
    "ambiguous_series_identity": "Identidade da série ambígua",
    "missing_class_macro": "Tipo de cota não identificado",
    "missing_explicit_series_number": "Número da série não explícito",
    "no_matching_emission": "Emissão correspondente não localizada",
    "unsupported_remuneration": "Remuneração complexa ou incompatível",
    "ambiguous_or_unsupported_terms": "Termos documentais ambíguos",
    "ambiguous_spread": "Mais de um spread documental",
}


def _render_fund_return_benchmark_diagnostics(
    resolution: FundReturnBenchmarkResolution,
    *, compact: bool = False,
) -> None:
    diagnostics = resolution.diagnostics_df
    if not isinstance(diagnostics, pd.DataFrame) or diagnostics.empty:
        return

    display = diagnostics.copy()
    display["Benchmark"] = display["spread_aa"].map(_format_cdi_plus_benchmark)
    display["Situação"] = display["status"].map(
        lambda value: _BENCHMARK_STATUS_LABELS.get(str(value), str(value) or "N/D")
    )
    display = display.rename(
        columns={
            "class_label": "Série",
            "matched_class": "Emissão documental",
            "remuneration": "Remuneração documental",
            "source": "Fonte",
        }
    )[
        [
            "Série",
            "Benchmark",
            "Situação",
            "Emissão documental",
            "Remuneração documental",
            "Fonte",
        ]
    ]
    resolved_count = int((diagnostics["status"].astype(str) == "resolved").sum())
    total_count = len(diagnostics.index)
    method = (
        f"Benchmark de emissão aplicado com vínculo documental conservador em "
        f"{resolved_count} de {total_count} série(s). Termos com cap, step-up, adicional, percentual do CDI "
        "ou ambiguidade permanecem N/D."
    )
    if compact:
        unavailable = total_count - resolved_count
        st.caption(
            f"Benchmark documental: {resolved_count}/{total_count} séries vinculadas."
            + (f" {unavailable} sem vínculo válido (N/D)." if unavailable else "")
        )
    else:
        st.caption(method)
    with st.expander("Memória do benchmark de emissão", expanded=False):
        if compact:
            st.caption(method)
        st.dataframe(display, width="stretch", hide_index=True)


def _format_cdi_plus_benchmark(value: object) -> str:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return "N/D"
    if pd.isna(numeric):
        return "N/D"
    formatted = f"{numeric * 100.0:.2f}".replace(".", ",")
    return f"CDI + {formatted}% a.a."


def _render_return_gap_warning(
    summary_df: pd.DataFrame,
    *,
    status_column: str,
    missing_column: str,
    prefix: str,
) -> None:
    details = _return_gap_details(summary_df, status_column=status_column, missing_column=missing_column)
    if details:
        st.caption(f"{prefix} porque há competência necessária sem retorno reportado. " + "; ".join(details))


def _return_gap_details(summary_df: pd.DataFrame, *, status_column: str, missing_column: str) -> list[str]:
    if summary_df.empty or status_column not in summary_df.columns:
        return []
    incomplete = summary_df[summary_df[status_column].astype(str) == "incompleto"]
    if incomplete.empty:
        return []
    label_column = ime_tab._class_display_column(incomplete)
    details: list[str] = []
    for _, row in incomplete.iterrows():
        label_raw = row.get(label_column)
        missing_raw = row.get(missing_column)
        label = "Cota" if pd.isna(label_raw) or not str(label_raw).strip() else str(label_raw)
        missing = (
            "competência não reportada"
            if pd.isna(missing_raw) or not str(missing_raw).strip()
            else str(missing_raw)
        )
        details.append(f"{label}: {missing}")
    return details


def _render_monitor_fund_selectbox(monitor_outputs, *, key: str) -> str | None:  # noqa: ANN001
    options = list(getattr(monitor_outputs, "fund_monitor", {}).keys())
    if not options:
        return None
    labels: dict[str, str] = {}
    for cnpj, frame in getattr(monitor_outputs, "fund_monitor", {}).items():
        name = _monitor_fund_name(frame, fallback=str(cnpj))
        labels[cnpj] = f"{short_fund_name(name)} · {cnpj}"
    if len(options) == 1:
        return options[0]
    selected = st.selectbox(
        "Fundo individual analisado",
        options=options,
        index=0,
        key=key,
        format_func=lambda value: labels.get(value, str(value)),
        help="Todos os gráficos e a tabela abaixo pertencem ao fundo selecionado aqui.",
    )
    return selected if selected in monitor_outputs.fund_monitor else None


def _render_selected_fund_context(monitor: pd.DataFrame, *, cnpj: str) -> None:
    name = _monitor_fund_name(monitor, fallback=cnpj)
    st.markdown(
        f"""
<div class="meli-scope-current">
  <span>Fundo individual analisado</span>
  <strong>{escape(short_fund_name(name))}</strong>
  <small>{escape(name)} · CNPJ {escape(cnpj)}</small>
</div>
""",
        unsafe_allow_html=True,
    )


def _monitor_fund_name(frame: pd.DataFrame, *, fallback: str) -> str:
    if frame is not None and not frame.empty and "fund_name" in frame.columns and frame["fund_name"].notna().any():
        name = str(frame["fund_name"].dropna().iloc[0]).strip()
        if name:
            return name
    return str(fallback)


def _render_research_dashboard(research_outputs, verification_report: pd.DataFrame) -> None:  # noqa: ANN001
    scopes = _research_scope_options(research_outputs)
    if not scopes:
        st.info("Sem dados suficientes para montar a visão research.")
        return
    selected_scope = st.selectbox(
        "Escopo da visão research",
        options=list(scopes),
        format_func=lambda key: scopes.get(key, key),
        key="dashboard_meli_research_scope",
    )
    roll_df = _filter_research_scope(research_outputs.roll_seasonality, selected_scope)
    npl_table = _filter_research_scope(research_outputs.npl_research_table, selected_scope)
    portfolio_table = _filter_research_scope(research_outputs.portfolio_duration_table, selected_scope)
    verification = _filter_research_scope(verification_report, selected_scope)

    _render_research_roll_charts(roll_df, key=f"dashboard_meli_research_roll::{selected_scope}")

    st.markdown("**Tabela NPL e carteira bruta ex-360**")
    st.dataframe(_format_research_table(npl_table), use_container_width=True, hide_index=True)
    st.markdown("**Tabela carteira e duration**")
    st.dataframe(_format_research_table(portfolio_table), use_container_width=True, hide_index=True)
    _render_verification_summary(verification)


def _render_kpis(monitor_df: pd.DataFrame) -> None:
    row = latest_row(monitor_df)
    cards = _dashboard_kpi_cards(row)
    html = ["<div class='meli-kpi-grid'>"]
    for label, value in cards:
        html.append(
            f"<div class='meli-kpi-card'><div class='meli-kpi-label'>{escape(label)}</div><div class='meli-kpi-value'>{escape(value)}</div></div>"
        )
    html.append("</div>")
    st.markdown("".join(html), unsafe_allow_html=True)


def _dashboard_kpi_cards(row: pd.Series) -> list[tuple[str, str]]:
    cards = [
        ("Carteira Bruta ex-360", _format_brl_compact(row.get("carteira_ex360"))),
        ("NPL Over 1d ex-360", _format_percent(row.get("npl_over1_ex360_pct"))),
        ("NPL Over 30d ex-360", _format_percent(row.get("npl_over30_ex360_pct"))),
        ("NPL Over 60d ex-360", _format_percent(row.get("npl_over60_ex360_pct"))),
        ("NPL Over 90d ex-360", _format_percent(row.get("npl_over90_ex360_pct"))),
        ("Duration", f"{_format_decimal(row.get('duration_months'), 1)} meses"),
    ]
    return cards


def _render_audit(
    outputs,
    monitor_outputs,
    research_outputs=None,
    verification_report: pd.DataFrame | None = None,
    *,
    compact: bool = False,
) -> None:  # noqa: ANN001
    if monitor_outputs.warnings:
        if compact:
            st.markdown("**Warnings do monitor**")
            for warning in monitor_outputs.warnings:
                st.caption(warning)
        else:
            with st.expander("Warnings do monitor", expanded=False):
                for warning in monitor_outputs.warnings:
                    st.caption(warning)
    if research_outputs is not None and getattr(research_outputs, "warnings", None):
        if compact:
            st.markdown("**Warnings da visão research**")
            for warning in research_outputs.warnings:
                st.caption(warning)
        else:
            with st.expander("Warnings da visão research", expanded=False):
                for warning in research_outputs.warnings:
                    st.caption(warning)
    audit = monitor_outputs.audit_table.copy()
    if audit.empty:
        st.info("Sem tabela de auditoria.")
        return
    display = audit.copy()
    for column in ("scope", "fund_name", "cnpj", "competencia"):
        if column in display.columns:
            display[column] = display[column].map(
                lambda value: "" if pd.isna(value) else str(value)
            )
    for column in [col for col in display.columns if col.endswith("_pct")]:
        display[column] = display[column].map(_format_percent)
    for column in [
        "carteira_bruta",
        "vencidos_360",
        "npl_over360",
        "baixa_over360_carteira",
        "carteira_ex360",
        "pdd_total",
        "baixa_over360_pdd",
        "pdd_ex360",
        "baixa_over360_pl",
        "pl_total",
        "pl_total_ex360",
        "carteira_a_vencer",
        "npl_1_90",
        "npl_91_360",
        "roll_61_90_m3_den",
        "roll_91_120_m4_den",
        "roll_121_150_m5_den",
        "roll_151_180_m6_den",
    ]:
        if column in display.columns:
            display[column] = display[column].map(_format_brl_compact)
    if "duration_months" in display.columns:
        display["duration_months"] = display["duration_months"].map(lambda value: f"{_format_decimal(value, 1)} meses")
    display = _normalise_audit_identifier_columns(display)
    st.dataframe(display, width="stretch")
    if verification_report is not None and not verification_report.empty:
        st.markdown("**Verificação independente**")
        st.dataframe(_format_verification_table(verification_report), width="stretch", hide_index=True)
    comparison = build_somatorio_dashboard_comparison(outputs, monitor_outputs)
    if not comparison.empty:
        st.markdown("**Conciliação base x carteira de crédito**")
        st.caption("Conferência entre base do Somatório e métricas derivadas.")
        st.dataframe(_format_somatorio_dashboard_comparison(comparison), width="stretch", hide_index=True)
    ex360_memory = build_ex360_memory_table(outputs)
    if not ex360_memory.empty:
        st.markdown("**Memória de cálculo da carteira bruta ex-360**")
        st.caption("Carteira Bruta ex-360 = carteira bruta - NPL Over 360.")
        st.dataframe(_format_ex360_memory_table(ex360_memory), width="stretch", hide_index=True)


def _normalise_audit_identifier_columns(frame: pd.DataFrame) -> pd.DataFrame:
    output = frame.copy()
    for column in ("cnpj", "cnpj_fundo"):
        if column in output.columns:
            output[column] = output[column].map(lambda value: "" if pd.isna(value) else str(value))
    return output


def _research_scope_options(research_outputs) -> dict[str, str]:  # noqa: ANN001
    frames = [
        getattr(research_outputs, "roll_seasonality", pd.DataFrame()),
        getattr(research_outputs, "cohort_research", pd.DataFrame()),
        getattr(research_outputs, "npl_research_table", pd.DataFrame()),
        getattr(research_outputs, "portfolio_duration_table", pd.DataFrame()),
    ]
    options: dict[str, str] = {}
    for frame in frames:
        if frame is None or frame.empty or "scope" not in frame.columns:
            continue
        for _, row in frame[["scope", "cnpj", "fund_name"]].drop_duplicates().iterrows():
            key = _research_scope_key(row.get("scope"), row.get("cnpj"))
            options[key] = str(row.get("fund_name") or key)
    if "consolidado::" in options:
        options = {"consolidado::": options["consolidado::"], **{key: value for key, value in options.items() if key != "consolidado::"}}
    return options


def _filter_research_scope(frame: pd.DataFrame, selected_scope: str) -> pd.DataFrame:
    if frame is None or frame.empty or "scope" not in frame.columns:
        return pd.DataFrame()
    scope, cnpj = selected_scope.split("::", 1) if "::" in selected_scope else (selected_scope, "")
    out = frame[frame["scope"].astype(str).eq(scope)].copy()
    if cnpj:
        out = out[out.get("cnpj", pd.Series(dtype="object")).astype(str).eq(cnpj)].copy()
    return out


def _research_scope_key(scope: object, cnpj: object) -> str:
    scope_text = str(scope or "")
    cnpj_text = "" if pd.isna(cnpj) else str(cnpj or "")
    return f"{scope_text}::{cnpj_text}"


def _format_research_table(frame: pd.DataFrame) -> pd.DataFrame:
    if frame is None or frame.empty:
        return pd.DataFrame()
    cols = [
        "block",
        "metric_name",
        "competencia",
        "value",
        "unit",
        "mom_value",
        "yoy_value",
        "variation_unit",
        "numerator",
        "denominator",
        "formula",
    ]
    display = frame[[col for col in cols if col in frame.columns]].copy()
    for column in ["value", "mom_value", "yoy_value", "numerator", "denominator"]:
        if column in display.columns:
            display[column] = display[column].astype("object")
    for idx, row in display.iterrows():
        unit = str(row.get("unit") or "")
        variation_unit = str(row.get("variation_unit") or "")
        display.loc[idx, "value"] = _format_research_value(row.get("value"), unit=unit)
        if "mom_value" in display.columns:
            display.loc[idx, "mom_value"] = _format_research_value(row.get("mom_value"), unit=variation_unit)
        if "yoy_value" in display.columns:
            display.loc[idx, "yoy_value"] = _format_research_value(row.get("yoy_value"), unit=variation_unit)
        if "numerator" in display.columns:
            display.loc[idx, "numerator"] = _format_research_value(row.get("numerator"), unit="R$" if unit == "R$" else "")
        if "denominator" in display.columns:
            display.loc[idx, "denominator"] = _format_research_value(row.get("denominator"), unit="R$" if unit == "%" else "")
    return display.rename(
        columns={
            "block": "Bloco",
            "metric_name": "Métrica",
            "competencia": "Competência",
            "value": "Valor",
            "unit": "Unidade",
            "mom_value": "m/m",
            "yoy_value": "YoY",
            "variation_unit": "Unidade var.",
            "numerator": "Numerador",
            "denominator": "Denominador",
            "formula": "Fórmula",
        }
    )


def _format_verification_table(frame: pd.DataFrame) -> pd.DataFrame:
    display = frame.copy()
    for column in ["calculated_value", "verified_value", "abs_diff"]:
        if column in display.columns:
            display[column] = display[column].map(lambda value: _format_decimal(value, 6) if pd.notna(pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]) else "N/D")
    if "rel_diff_pct" in display.columns:
        display["rel_diff_pct"] = display["rel_diff_pct"].map(_format_percent)
    return display


def _format_somatorio_dashboard_comparison(frame: pd.DataFrame) -> pd.DataFrame:
    display = frame.copy()
    for column in ["somatorio", "dashboard_meli", "diferenca_abs", "diferenca_rel_pct"]:
        if column in display.columns:
            display[column] = display[column].astype("object")
    for idx, row in display.iterrows():
        unit = str(row.get("unidade") or "")
        for column in ["somatorio", "dashboard_meli", "diferenca_abs"]:
            if column in display.columns:
                display.loc[idx, column] = _format_research_value(row.get(column), unit=unit)
        if "diferenca_rel_pct" in display.columns:
            display.loc[idx, "diferenca_rel_pct"] = _format_research_value(row.get("diferenca_rel_pct"), unit="%")
    return display.rename(
        columns={
            "escopo": "Escopo",
            "cnpj": "CNPJ",
            "competencia": "Competência",
            "metrica": "Métrica",
            "somatorio": "Soma de FIDCs",
            "dashboard_meli": "Carteira de Crédito",
            "diferenca_abs": "Diferença abs.",
            "diferenca_rel_pct": "Diferença rel.",
            "unidade": "Unidade",
            "status": "Status",
            "formula_somatorio": "Fórmula Somatório",
            "formula_dashboard": "Fórmula Dashboard",
        }
    )


def _format_ex360_memory_table(frame: pd.DataFrame) -> pd.DataFrame:
    display = frame.copy()
    money_columns = [
        "carteira_bruta",
        "vencidos_360",
        "npl_over360",
        "baixa_over360_carteira",
        "carteira_ex360",
        "pdd_total",
        "baixa_over360_pdd",
        "pdd_ex360",
        "pl_total",
        "baixa_over360_pl",
        "pl_total_ex360",
    ]
    for column in money_columns:
        if column in display.columns:
            display[column] = display[column].astype("object")
            display[column] = display[column].map(_format_brl_compact)
    return display.rename(
        columns={
            "escopo": "Escopo",
            "cnpj": "CNPJ",
            "competencia": "Competência",
            "carteira_bruta": "Carteira bruta",
            "vencidos_360": "Vencidos > 360d",
            "npl_over360": "NPL Over 360d",
            "baixa_over360_carteira": "Baixa carteira > 360d",
            "carteira_ex360": "Carteira Bruta ex-360",
            "pdd_total": "PDD total",
            "baixa_over360_pdd": "Baixa PDD > 360d",
            "pdd_ex360": "PDD ex-360",
            "pl_total": "PL total",
            "baixa_over360_pl": "Baixa PL > 360d",
            "pl_total_ex360": "PL ex-360",
            "formula_carteira_ex360": "Fórmula carteira bruta ex-360",
            "formula_pl_ex360": "Fórmula PL ex-360",
        }
    )


def _render_verification_summary(verification: pd.DataFrame) -> None:
    if verification is None or verification.empty:
        st.info("Sem relatório de verificação independente para este escopo.")
        return
    counts = verification["status"].value_counts(dropna=False).to_dict() if "status" in verification.columns else {}
    status_text = " · ".join(f"{key}: {value}" for key, value in counts.items()) or "Sem status"
    if counts.get("ERRO", 0):
        st.error(f"Verificação independente: {status_text}")
    elif counts.get("ALERTA", 0):
        st.warning(f"Verificação independente: {status_text}")
    else:
        st.success(f"Verificação independente: {status_text}")


def _format_research_value(value: object, *, unit: str) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/D"
    if unit == "R$":
        return _format_brl_compact(float(numeric))
    if unit in {"%", "p.p."}:
        suffix = "p.p." if unit == "p.p." else "%"
        return f"{_format_decimal(float(numeric), 1)}{suffix}"
    if unit == "meses":
        return f"{_format_decimal(float(numeric), 1)} meses"
    return _format_decimal(float(numeric), 1)


def _render_methodology(research_outputs=None, *, embedded: bool = False) -> None:  # noqa: ANN001
    container = nullcontext() if embedded else st.expander("Metodologia, fórmulas e fontes dos indicadores", expanded=False)
    with container:
        st.markdown(
            """
O consolidado soma valores absolutos por competência e recalcula percentuais; não há média simples de percentuais.

**Ex-360:** remove vencidos acima de 360 dias da carteira. NPL por severidade usa `NPL 1-90d / carteira bruta ex-360` e `NPL 91-360d / carteira bruta ex-360`.

**Roll rates:** medem migração de risco. A defasagem acompanha o bucket: `61-90 M-3`, `91-120 M-4`, `121-150 M-5` e `151-180 M-6`.

**YoY:** compara a competência atual com o mesmo mês do ano anterior.

**Duration:** `duration_dias = Σ(saldo_bucket × prazo_proxy_bucket) / Σ(saldo_bucket)`. O gráfico mostra `duration_meses = duration_dias / 30,4375`. Exemplo: bucket 61-90 dias usa `75,5` dias, o ponto médio da faixa.

**Cohorts:** cada linha é uma safra proxy definida pelo saldo que estava a vencer em até 30 dias no mês-base. Esse saldo é o denominador fixo da linha.

Exemplo: se em fev/26 havia R$ 100 milhões a vencer em até 30 dias, a linha `Fev-26` usa R$ 100 milhões como base. `M1` é mar/26, `M2` é abr/26, `M3` é mai/26. Se mar/26 tem R$ 39,6 milhões em atraso até 30 dias, `M1 = 39,6 / 100 = 39,6%`.

`M1 = atraso até 30d no mês seguinte / base`; `M2 = atraso 31-60d dois meses depois / base`; `M3 = atraso 61-90d três meses depois / base`; `M4`, `M5` e `M6` seguem a mesma lógica para 91-120d, 121-150d e 151-180d.
            """
        )
        st.markdown("**Eixos dos gráficos**")
        st.dataframe(build_meli_chart_axis_table(), use_container_width=True, hide_index=True)
        st.markdown("**Fórmulas e fontes das métricas**")
        st.dataframe(build_meli_methodology_table(), use_container_width=True, hide_index=True)
        if research_outputs is not None and getattr(research_outputs, "methodology", pd.DataFrame()).empty is False:
            st.markdown("**Métricas complementares do consolidado: fórmulas e fontes**")
            st.dataframe(research_outputs.methodology, use_container_width=True, hide_index=True)


def _render_status_bar(*, selected_portfolio: PortfolioRecord, period: ImePeriodSelection, outputs, storage_source: str) -> None:  # noqa: ANN001
    if outputs is not None and getattr(outputs, "consolidated_monthly", pd.DataFrame()).empty is False:
        loaded = _loaded_period_label(outputs)
    else:
        loaded = "N/D"
    st.markdown(
        f"""
<div class="meli-period-bar">
  <span><strong>{escape(selected_portfolio.name)}</strong></span>
  <span>{escape(period.label)}</span>
  <span>{escape(loaded)}</span>
</div>
""",
        unsafe_allow_html=True,
    )
    _ = storage_source


def _render_guide() -> None:
    with st.expander("Como usar e interpretar a Carteira de Crédito", expanded=False):
        st.markdown(
            """
1. Use 24M ou 36M para ler YoY, roll rates e cohorts com contexto.
2. Comece por carteira bruta ex-360, crescimento e NPL; depois leia roll rates, duration e cohorts.
3. No consolidado, percentuais são recalculados a partir da soma dos numeradores e denominadores.
            """
        )


def _chart_title(title: str, subtitle: object = "", *, interactive_help: bool = False) -> None:
    notes = _normalise_chart_notes(subtitle)
    info_html = _portfolio_chart_info_html(title, notes) if interactive_help else _chart_info_html(notes)
    css = _PORTFOLIO_CHART_HELP_CSS if interactive_help and notes else ""
    classes = "meli-chart-heading portfolio-chart-heading" if interactive_help else "meli-chart-heading"
    st.markdown(
        css + f"<div class='{classes}'><div class='meli-chart-title'>{escape(title)}</div>{info_html}</div>",
        unsafe_allow_html=True,
    )


_PORTFOLIO_CHART_HELP_CSS = """<style>
.portfolio-chart-heading {position:relative;}
.portfolio-chart-heading>.meli-chart-title {min-width:0;overflow-wrap:anywhere;}
.portfolio-chart-heading .portfolio-monitor-help {position:relative;margin-left:auto;flex:0 0 44px;}
.portfolio-chart-heading .portfolio-monitor-help summary {
    display:flex;align-items:center;justify-content:center;min-width:44px;min-height:44px;
    list-style:none;cursor:pointer;color:#66717d;
}
.portfolio-chart-heading .portfolio-monitor-help summary::-webkit-details-marker {display:none;}
.portfolio-chart-heading .portfolio-monitor-help summary span {
    display:flex;align-items:center;justify-content:center;width:19px;height:19px;
    border:1px solid #cfd4da;border-radius:50%;font-size:12px;
}
.portfolio-chart-heading .portfolio-monitor-help summary:focus-visible {outline:2px solid #ff5a00;outline-offset:-2px;}
.portfolio-chart-heading .portfolio-monitor-help[open] summary {color:#a94100;}
.portfolio-chart-heading .portfolio-monitor-help-body {
    position:absolute;right:0;top:calc(100% + 4px);z-index:30;
    width:min(500px,calc(100vw - 72px));max-height:min(460px,70vh);overflow:auto;
    background:#fff;border:1px solid #e5e8ec;border-radius:4px;padding:.75rem;
    box-shadow:0 4px 16px rgba(32,40,50,.08);
}
.portfolio-chart-heading .portfolio-monitor-help-body p {font-size:.86rem;line-height:1.45;margin:0 0 .5rem;overflow-wrap:anywhere;}
.portfolio-chart-heading .portfolio-monitor-help-body p:last-child {margin-bottom:0;}
</style>"""


def _portfolio_chart_info_html(title: str, notes: list[str]) -> str:
    if not notes:
        return ""
    body = "".join(f"<p>{escape(note)}</p>" for note in notes)
    return (
        "<details class='portfolio-monitor-help'>"
        f"<summary aria-label='Metodologia de {escape(title, quote=True)}'><span aria-hidden='true'>i</span></summary>"
        f"<div class='portfolio-monitor-help-body'>{body}</div></details>"
    )


def _chart_info_html(notes: list[str]) -> str:
    if not notes:
        return ""
    body = "".join(f"<span class='meli-tooltip-line'>{escape(note)}</span>" for note in notes)
    return f"<span class='meli-info-dot' tabindex='0' aria-label='Metodologia'>i<span class='meli-info-tooltip'>{body}</span></span>"


def _normalise_chart_notes(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        candidates = [value]
    else:
        try:
            candidates = list(value)  # type: ignore[arg-type]
        except TypeError:
            candidates = [value]
    notes: list[str] = []
    for item in candidates:
        text = str(item or "").strip()
        if text:
            notes.append(text)
    return notes


def _cohort_notes() -> tuple[str, ...]:
    return (
        "Cada linha é uma safra proxy: a base fixa é o saldo que estava a vencer em até 30 dias no mês-base da safra.",
        "Se a linha Fev-26 mostra 39,6% em M1, leia assim: M1 é Mar-26 e o valor é atraso até 30d em Mar-26 dividido pelo saldo que estava a vencer em até 30d em Fev-26.",
        "M1 = mês seguinte à safra, usando atraso até 30d; M2 = dois meses depois, usando atraso 31-60d; M3 = três meses depois, usando atraso 61-90d.",
        "M4 = quatro meses depois, usando atraso 91-120d; M5 = cinco meses depois, usando atraso 121-150d; M6 = seis meses depois, usando atraso 151-180d.",
        "Exemplo: se Fev-26 tinha R$ 100 milhões a vencer em até 30 dias e Mar-26 tem R$ 39,6 milhões em atraso até 30d, M1 = 39,6 / 100 = 39,6%.",
        "M1, M2, M3... são meses de maturação depois da safra, não meses fixos do calendário; compare sempre o mesmo M entre safras.",
        "Linha mais alta no mesmo M indica pior deterioração relativa daquela safra.",
    )


def _duration_notes() -> tuple[str, ...]:
    return (
        "Fórmula: duration_dias = Σ(saldo de cada faixa de vencimento × prazo proxy da faixa) ÷ Σ(saldos das faixas).",
        "O gráfico mostra duration_meses = duration_dias ÷ 30,4375; 30,4375 = 365,25 ÷ 12, a média de dias por mês em um ano com ajuste bissexto.",
        "Exemplo: um crédito a vencer entre 61 e 90 dias usa 75,5 dias como prazo proxy, que é o ponto médio (61 + 90) ÷ 2.",
    )


def _outputs_session_key(*, selected_portfolio: PortfolioRecord, period: ImePeriodSelection) -> str:
    identity = portfolio_identity_key(selected_portfolio.funds, fallback=selected_portfolio.id)
    return f"dashboard_meli_outputs::{identity}::{period.cache_key}"


def _build_official_pl_by_cnpj(*, results: dict[str, dict[str, Any]], cnpjs: list[str]) -> dict[str, pd.DataFrame]:
    frames: dict[str, pd.DataFrame] = {}
    for cnpj in cnpjs:
        payload = results.get(cnpj) or {}
        result = payload.get("result")
        wide_csv_path = getattr(result, "wide_csv_path", None)
        if wide_csv_path is None:
            continue
        frames[cnpj] = extract_official_pl_history_from_wide_csv(wide_csv_path)
    return frames


def _enrich_portfolio_record(*, selected_portfolio: PortfolioRecord, catalog_df: pd.DataFrame) -> PortfolioRecord:
    return PortfolioRecord(
        id=selected_portfolio.id,
        name=selected_portfolio.name,
        funds=tuple(enrich_portfolio_funds_with_catalog(selected_portfolio.funds, catalog_df)),
        created_at=selected_portfolio.created_at,
        updated_at=selected_portfolio.updated_at,
        notes=selected_portfolio.notes,
    )


def _loaded_period_label(outputs) -> str:  # noqa: ANN001
    frame = outputs.consolidated_monthly
    if frame is None or frame.empty or "competencia" not in frame.columns:
        return "N/D"
    competencias = frame["competencia"].astype(str).tolist()
    return f"{ime_tab._format_competencia_label(competencias[0])} a {ime_tab._format_competencia_label(competencias[-1])}"


def _format_month_label(value: date) -> str:
    return ime_tab._format_competencia_label(f"{value.month:02d}/{value.year}")


def _format_brl_compact(value: object) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/D"
    number = float(numeric)
    if abs(number) >= 1_000_000_000_000:
        return f"R$ {_format_decimal(number / 1_000_000_000, 1)} bi"
    if abs(number) >= 1_000_000:
        return f"R$ {_format_decimal(number / 1_000_000, 1)} mm"
    if abs(number) >= 1_000:
        return f"R$ {_format_decimal(number / 1_000, 1)} mil"
    return f"R$ {_format_decimal(number, 2)}"


def _format_percent(value: object) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/D"
    return f"{_format_decimal(float(numeric), 1)}%"


def _safe_file_token(value: object) -> str:
    text = str(value or "analise_credito").strip().lower()
    token = "".join(char if char.isalnum() else "_" for char in text)
    token = "_".join(part for part in token.split("_") if part)
    return token or "analise_credito"


def _format_decimal(value: object, decimals: int) -> str:
    numeric = pd.to_numeric(pd.Series([value]), errors="coerce").iloc[0]
    if pd.isna(numeric):
        return "N/D"
    return f"{float(numeric):,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
