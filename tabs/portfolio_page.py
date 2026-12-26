from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date
from html import escape
import re
from typing import Any, Callable

import pandas as pd
import streamlit as st

from services.cvm_cadastro import fetch_fidc_reporting_statuses
from services.dashboard_ui import analytical_components_css, diagnostics_enabled
from services.fund_name_display import short_fund_name
from services.fundonet_dashboard import filter_dashboard_to_competencias
from services.fundonet_portfolio_dashboard import PortfolioDashboardBundle, build_portfolio_dashboard_bundle
from services.ime_period import ImePeriodSelection, parse_competencia_label, select_available_months_for_period
from services.meli_credit_monitor import MeliMonitorOutputs, build_meli_monitor_outputs
from services.meli_credit_research import MeliResearchOutputs, build_meli_research_outputs
from services.meli_credit_research_verification import verify_meli_research_outputs
from services.meli_credit_monitor_visuals import (
    cohort_chart,
    duration_chart,
    npl_severity_chart,
    portfolio_growth_chart,
    roll_rates_chart,
)
from services.mercado_livre_dashboard import (
    build_consolidated_snapshot_excel_bytes,
    build_full_variable_csv_zip_bytes,
    build_full_variable_excel_export_bytes,
)
from services.portfolio_session_memo import (
    PortfolioSessionMemo, SameObject, discard_session_memo, file_version, session_memo,
)
from services.portfolio_store import PortfolioRecord, portfolio_basket_signature
from services.portfolio_presentation_context import build_portfolio_presentation_context
from tabs import tab_deep_dive as deep_dive_tab
from tabs import tab_dashboard_meli as credit_tab
from tabs import tab_fidc_ime as ime_tab
from tabs import tab_fidc_ime_carteira as carteira_tab
from tabs import tab_fidc_monitoring as monitoring_tab
from tabs import tab_mercado_livre as somatorio_tab


SECTION_AGING = "Aging e visão executiva"
SECTION_RETURNS = "Retornos e análise de crédito"
SECTION_MONITORING = "Monitoramento e base regulatória"
SECTION_DEEP_DIVE = "Curadoria de Leitura (Documentos)"
DEFAULT_SECTIONS = (SECTION_AGING, SECTION_RETURNS, SECTION_DEEP_DIVE)

PORTFOLIO_VIEW_TABS = (
    "Estrutura",
    "Crédito e prazo",
    "Inadimplência",
    "Rentabilidade",
    "Documentos",
)


@dataclass(frozen=True)
class PortfolioPageBlock:
    section_id: str
    title: str
    group: str
    position: int


@dataclass(frozen=True)
class PortfolioAnalysisScope:
    value: str
    label: str
    kind: str
    cnpj: str
    dashboard: Any
    position_competence: str | None = None
    snapshot_dashboard: Any = None


@dataclass(frozen=True)
class PortfolioAnalysisData:
    scopes: tuple[PortfolioAnalysisScope, ...]
    aggregate_bundle: PortfolioDashboardBundle | None
    outputs: Any
    monitor_outputs: MeliMonitorOutputs | None
    research_outputs: MeliResearchOutputs | None
    verification_report: pd.DataFrame | None
    dashboard_errors: dict[str, str]
    load_errors: dict[str, str]
    reference_context: Any = None
    not_loaded_competencias: dict[str, tuple[str, ...]] = field(default_factory=dict)


class PortfolioAnalysisUnavailable(RuntimeError):
    def __init__(
        self,
        *,
        message: str,
        details: tuple[str, ...] = (),
        retryable: bool = True,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details = details
        self.retryable = retryable


_PORTFOLIO_PAGE_CSS = """
<style>
.portfolio-center-header {
    border-bottom: 1px solid #dde3ea;
    margin: 0.25rem 0 0.85rem 0;
    padding-bottom: 0.7rem;
}
.portfolio-center-title {
    color: #283241;
    font-size: 1.22rem;
    font-weight: 700;
    line-height: 1.25;
    margin: 0;
}
.portfolio-center-meta {
    color: #6f7a87;
    display: flex;
    flex-wrap: wrap;
    font-size: 0.78rem;
    gap: 0.45rem;
    line-height: 1.35;
    margin-top: 0.35rem;
}
.portfolio-center-meta span {
    background: #f8f9fa;
    border: 1px solid #eceff3;
    border-radius: 999px;
    padding: 0.18rem 0.55rem;
}
.portfolio-entity {
    align-items: center;
    display: flex;
    flex-wrap: wrap;
    gap: 0 .4rem;
    min-width: 0;
}
.portfolio-entity-title {
    color: #202832;
    font-size: 1.3rem;
    font-weight: 600;
    letter-spacing: 0;
    line-height: 1.3;
    overflow-wrap: anywhere;
}
.portfolio-entity .portfolio-scope-identity {
    font-size: .8rem;
    margin-left: 0;
}
.portfolio-entity .portfolio-scope-identity summary {
    align-items: center;
    color: #66717d;
    display: inline-flex;
    justify-content: center;
    list-style: none;
    min-height: 44px;
    padding: 0;
    width: 32px;
}
.portfolio-entity .portfolio-scope-identity summary::-webkit-details-marker { display: none; }
.portfolio-entity .portfolio-scope-identity summary span {
    align-items: center;
    border: 1px solid #cfd4da;
    border-radius: 50%;
    display: inline-flex;
    font-size: 12px;
    height: 19px;
    justify-content: center;
    width: 19px;
}
.portfolio-entity .portfolio-scope-identity[open] { flex-basis: 100%; }
.portfolio-entity .portfolio-scope-identity[open] summary { color: #ff5a00; }
.portfolio-scope-current {
    background: #ffffff;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    margin: 0.35rem 0 0.8rem 0;
    padding: 5px 9px;
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 0.3rem 0.7rem;
}
.portfolio-scope-current span {
    color: #6f7a87;
    display: inline;
    font-size: 0.72rem;
    margin-bottom: 2px;
}
.portfolio-scope-current strong {
    color: #111827;
    display: inline;
    font-size: 0.95rem;
}
.portfolio-scope-identity {
    font-size: 0.78rem;
    margin-left: auto;
    max-width: min(100%, 42rem);
    overflow-wrap: anywhere;
}
.portfolio-scope-identity summary {
    cursor: pointer;
    min-height: 44px;
    padding-top: 0.6rem;
}
.st-key-fidc_page_carteira .portfolio-loading-state {
    align-items: start;
    background: #f7f8fa;
    border: 1px solid var(--dashboard-grid, #e5e8ec);
    border-radius: 8px;
    color: var(--dashboard-ink, #202832);
    display: grid;
    gap: 0.7rem;
    grid-template-columns: 1rem minmax(0, 1fr);
    margin: 0.75rem 0 1rem;
    padding: 0.85rem 1rem;
    width: 100%;
}
.st-key-fidc_page_carteira .portfolio-loading-indicator {
    animation: portfolio-loading-spin 800ms linear infinite;
    border: 2px solid #cfd4da;
    border-radius: 50%;
    border-top-color: var(--dashboard-accent, #ff5a00);
    height: 1rem;
    margin-top: 0.16rem;
    width: 1rem;
}
.st-key-fidc_page_carteira .portfolio-loading-copy {
    min-width: 0;
}
.st-key-fidc_page_carteira .portfolio-loading-copy strong {
    color: var(--dashboard-ink, #202832);
    display: block;
    font-size: 0.92rem;
    font-weight: 600;
    line-height: 1.35;
    overflow-wrap: anywhere;
}
.st-key-fidc_page_carteira .portfolio-loading-meta {
    color: var(--dashboard-muted, #66717d);
    display: flex;
    flex-wrap: wrap;
    font-size: 0.78rem;
    gap: 0.2rem 0.75rem;
    line-height: 1.4;
    margin-top: 0.12rem;
}
.st-key-fidc_page_carteira .portfolio-loading-copy p {
    color: #4d5864;
    font-size: 0.84rem;
    line-height: 1.45;
    margin: 0.32rem 0 0;
    max-width: 65ch;
}
.st-key-fidc_page_carteira .portfolio-error-state {
    background: #f7f8fa;
    border: 1px solid var(--dashboard-grid, #e5e8ec);
    border-left: 3px solid var(--dashboard-accent, #ff5a00);
    border-radius: 8px;
    color: var(--dashboard-ink, #202832);
    margin: 0.75rem 0 0.65rem;
    padding: 0.85rem 1rem;
}
.st-key-fidc_page_carteira .portfolio-error-state strong {
    display: block;
    font-size: 0.92rem;
    font-weight: 600;
    line-height: 1.35;
}
.st-key-fidc_page_carteira .portfolio-error-state p {
    color: #4d5864;
    font-size: 0.84rem;
    line-height: 1.45;
    margin: 0.3rem 0 0;
    max-width: 72ch;
}
.st-key-fidc_page_carteira .portfolio-unavailable-note {
    color: var(--dashboard-muted, #66717d);
    font-size: 0.82rem;
    margin: 0.75rem 0;
}
.st-key-fidc_page_carteira .st-key-ime_portfolio_entry_mode [data-baseweb="button-group"] {
    display: flex !important;
    width: 100%;
}
.st-key-fidc_page_carteira .st-key-ime_portfolio_entry_mode [data-testid^="stBaseButton-segmented_control"] {
    flex: 1 1 0 !important;
    white-space: nowrap !important;
}
/* The Exportar popover sits in the narrow last column of the period toolbar. */
.st-key-fidc_page_carteira [class*="st-key-portfolio_exports-"] button p {
    white-space: nowrap;
}
@keyframes portfolio-loading-spin {
    to { transform: rotate(360deg); }
}
@media (max-width: 640px) {
    .st-key-fidc_page_carteira .portfolio-loading-state,
    .st-key-fidc_page_carteira .portfolio-error-state {
        padding: 0.75rem;
    }
    .st-key-fidc_page_carteira .st-key-ime_portfolio_entry_mode [data-baseweb="button-group"] {
        flex-wrap: wrap !important;
    }
    .st-key-fidc_page_carteira .st-key-ime_portfolio_entry_mode [data-testid^="stBaseButton-segmented_control"] {
        flex: 1 1 100% !important;
        width: 100% !important;
    }
}
@media (prefers-reduced-motion: reduce) {
    .st-key-fidc_page_carteira .portfolio-loading-indicator {
        animation: none;
    }
}
</style>
"""

# Finish shared by every analysis tab: one title scale, one disclosure marker,
# a single scroll axis in wide comparisons. Scoped to this page only.
_PORTFOLIO_ANALYSIS_POLISH_CSS = """
<style>
.st-key-portfolio_analysis .meli-chart-title,
.st-key-portfolio_analysis .fidc-chart-title,
.st-key-portfolio_analysis h4 {
    color: #202832; font-size: 1rem; font-weight: 600; line-height: 1.35; letter-spacing: 0;
}
.st-key-portfolio_analysis .meli-chart-heading { margin: 1.5rem 0 .35rem; }
.st-key-portfolio_analysis .fidc-chart-title { margin: 1.5rem 0 .35rem; }
.st-key-portfolio_analysis .fidc-chart-caption { color: #66717d; font-size: .78rem; margin: 0 0 .2rem; }
.st-key-portfolio_analysis .portfolio-wide-section > summary,
.st-key-portfolio_analysis .monitor-wide-section > summary,
.st-key-portfolio_analysis .wide-section > summary,
.st-key-portfolio_analysis .financial-fund-identity > summary {
    list-style: none; display: flex; align-items: center; gap: .6rem;
}
.st-key-portfolio_analysis .portfolio-wide-section > summary::-webkit-details-marker,
.st-key-portfolio_analysis .monitor-wide-section > summary::-webkit-details-marker,
.st-key-portfolio_analysis .wide-section > summary::-webkit-details-marker,
.st-key-portfolio_analysis .financial-fund-identity > summary::-webkit-details-marker { display: none; }
.st-key-portfolio_analysis .portfolio-wide-section > summary::before,
.st-key-portfolio_analysis .monitor-wide-section > summary::before,
.st-key-portfolio_analysis .wide-section > summary::before,
.st-key-portfolio_analysis .financial-fund-identity > summary::before {
    content: ""; flex: 0 0 auto; width: .4rem; height: .4rem; margin: 0 .1rem 0 .2rem;
    border-right: 1.5px solid #66717d; border-bottom: 1.5px solid #66717d;
    transform: rotate(-45deg); transition: transform .15s ease;
}
.st-key-portfolio_analysis .portfolio-wide-section[open] > summary::before,
.st-key-portfolio_analysis .monitor-wide-section[open] > summary::before,
.st-key-portfolio_analysis .wide-section[open] > summary::before,
.st-key-portfolio_analysis .financial-fund-identity[open] > summary::before { transform: rotate(45deg); }
.st-key-portfolio_analysis .monitor-wide-wrapper { max-height: none; }
.st-key-portfolio_analysis .portfolio-return-gaps { color: #66717d; font-size: .8rem; margin: .1rem 0 .8rem; }
.st-key-portfolio_analysis .portfolio-return-gaps > summary { cursor: pointer; list-style: none; display: flex; align-items: center; gap: .55rem; min-height: 32px; }
.st-key-portfolio_analysis .portfolio-return-gaps > summary::-webkit-details-marker { display: none; }
.st-key-portfolio_analysis .portfolio-return-gaps > summary::before {
    content: ""; width: .38rem; height: .38rem; border-right: 1.5px solid #66717d; border-bottom: 1.5px solid #66717d;
    transform: rotate(-45deg); transition: transform .15s ease; margin-left: .2rem;
}
.st-key-portfolio_analysis .portfolio-return-gaps[open] > summary::before { transform: rotate(45deg); }
.st-key-portfolio_analysis .portfolio-return-gaps p { margin: .35rem 0 0 1.1rem; line-height: 1.45; overflow-wrap: anywhere; }
@media (prefers-reduced-motion: reduce) {
    .st-key-portfolio_analysis summary::before { transition: none; }
}
</style>
"""

_BLOCKS = (
    PortfolioPageBlock(SECTION_AGING, "Diagnóstico da carteira", "Contexto e risco", 10),
    PortfolioPageBlock(SECTION_RETURNS, "Retorno e crédito", "Contexto e risco", 20),
    PortfolioPageBlock(SECTION_MONITORING, "Monitoramento recorrente", "Monitoramento e governança", 30),
    PortfolioPageBlock(SECTION_DEEP_DIVE, SECTION_DEEP_DIVE, "Monitoramento e governança", 40),
)
_BLOCK_BY_ID = {block.section_id: block for block in _BLOCKS}
_SECTION_DEPENDENCIES: dict[str, tuple[str, ...]] = {}
_GROUP_ORDER = ("Contexto e risco", "Monitoramento e governança")


def render_portfolio_center_page(period: ImePeriodSelection | None = None, *, period_renderer=None) -> None:
    """``period_renderer`` draws the period toolbar after the entity title.

    It returns (period, "Ajustar período" popover, trailing toolbar column).
    """
    st.html(
        "\n".join(
            (
                _PORTFOLIO_PAGE_CSS,
                ime_tab._FIDC_REPORT_CSS,
                credit_tab._DASHBOARD_MELI_CSS,
                somatorio_tab._SOMATORIO_FIDCS_UI_CSS,
            )
        )
    )
    selected_portfolio, _ = carteira_tab.render_portfolio_control_panel(
        load_button_label="Carregar IME",
        load_button_key="portfolio_center_load_ime",
        show_load_button=False,
        compact=True,
    )
    if selected_portfolio is None:
        discard_session_memo(st.session_state)
        return
    adjust_popover = toolbar_actions = None
    if period_renderer is not None:
        period, adjust_popover, toolbar_actions = period_renderer()
        # Limpe o download antes de exibir a nova competência. Durante o
        # recálculo o Streamlit ainda permite clicar no botão da consulta anterior.
        if toolbar_actions is not None:
            toolbar_actions = toolbar_actions.empty()
    _restore_portfolio_widget_choices(selected_portfolio.id)

    selected_sections = _render_workflow_selector()
    if not selected_sections:
        st.info("Selecione ao menos um bloco para montar a página da carteira.")
        return

    _render_portfolio_context_header(
        selected_portfolio=selected_portfolio,
        period=period,
        selected_sections=selected_sections,
    )

    context_signature = "|".join(
        (
            selected_portfolio.id,
            portfolio_basket_signature(selected_portfolio.funds),
            period.cache_key,
            *selected_sections,
        )
    )
    previous_signature = st.session_state.get("portfolio_page_context_signature")
    analysis_surface = st.empty()
    analysis_surface.empty()
    analysis_ready = False
    try:
        with analysis_surface.container():
            loading_surface = st.empty()
            if previous_signature != context_signature:
                with loading_surface.container():
                    st.markdown(
                        _portfolio_loading_state_html(
                            selected_portfolio=selected_portfolio,
                            period=period,
                        ),
                        unsafe_allow_html=True,
                    )
            try:
                analysis_ready = _render_portfolio_analysis_surface(
                    selected_portfolio=selected_portfolio,
                    period=period,
                    selected_sections=selected_sections,
                    adjust_popover=adjust_popover,
                    export_slot=toolbar_actions,
                )
            finally:
                loading_surface.empty()
    except Exception:
        _restore_portfolio_context_signature(previous_signature)
        raise
    else:
        if analysis_ready:
            st.session_state["portfolio_page_context_signature"] = context_signature
            _remember_portfolio_widget_choices(selected_portfolio.id)
        else:
            _restore_portfolio_context_signature(previous_signature)


def _restore_portfolio_context_signature(previous_signature: object) -> None:
    if previous_signature is None:
        st.session_state.pop("portfolio_page_context_signature", None)
    else:
        st.session_state["portfolio_page_context_signature"] = previous_signature


def _portfolio_choice_prefixes(portfolio_id: str) -> tuple[str, ...]:
    return (
        f"pl_view_portfolio_structure::{portfolio_id}::",
        f"return_labels_portfolio_returns::{portfolio_id}::",
        f"memory_types_portfolio_structure_memory::{portfolio_id}::",
        f"portfolio_delinquency_roll::{portfolio_id}::",
        f"portfolio_returns_fund::{portfolio_id}",
        f"portfolio_analysis_scopes::{portfolio_id}",
        f"portfolio_analysis_show_all::{portfolio_id}",
        f"portfolio_active_scope::{portfolio_id}",
        f"portfolio_audit::{portfolio_id}",
        f"portfolio_compare::{portfolio_id}",
    )


def _restore_portfolio_widget_choices(portfolio_id: str) -> None:
    for key, value in st.session_state.get(f"portfolio_widget_choices::{portfolio_id}", {}).items():
        if key not in st.session_state:
            st.session_state[key] = list(value) if isinstance(value, list) else value


def _remember_portfolio_widget_choices(portfolio_id: str) -> None:
    key = f"portfolio_widget_choices::{portfolio_id}"
    saved = dict(st.session_state.get(key, {}))
    prefixes = _portfolio_choice_prefixes(portfolio_id)
    for widget_key in st.session_state:
        if widget_key.startswith(prefixes):
            value = st.session_state[widget_key]
            saved[widget_key] = list(value) if isinstance(value, list) else value
    st.session_state[key] = saved


def _portfolio_loading_state_html(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> str:
    fund_count = len(selected_portfolio.funds)
    fund_label = f"{fund_count} fundo{'s' if fund_count != 1 else ''}"
    return f"""
<div class="portfolio-loading-state" role="status" aria-live="polite" aria-atomic="true">
  <span class="portfolio-loading-indicator" aria-hidden="true"></span>
  <div class="portfolio-loading-copy">
    <strong>Carregando {escape(selected_portfolio.name)}</strong>
    <span class="portfolio-loading-meta">
      <span>{escape(period.label)}</span>
      <span>{escape(fund_label)}</span>
    </span>
    <p>Buscando informes mensais e calculando os indicadores. A primeira consulta pode levar alguns instantes.</p>
  </div>
</div>
"""


def _render_portfolio_analysis_surface(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    selected_sections: tuple[str, ...],
    adjust_popover: Any = None,
    export_slot: Any = None,
) -> bool:
    with st.container(key="portfolio_analysis"):
        st.html(analytical_components_css("portfolio_analysis") + _PORTFOLIO_ANALYSIS_POLISH_CSS)
        return _render_portfolio_analysis_content(
            selected_portfolio=selected_portfolio, period=period,
            selected_sections=selected_sections, adjust_popover=adjust_popover,
            export_slot=export_slot,
        )


def _render_portfolio_analysis_content(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    selected_sections: tuple[str, ...],
    adjust_popover: Any = None,
    export_slot: Any = None,
) -> bool:
    """``export_slot`` is the toolbar column that receives the Exportar popover."""
    # Documents can be opened before any multi-year financial preload. This
    # keeps documentary diligence usable for baskets without an IME cache and
    # avoids fetching 24 months merely to read a regulation.
    from services.documentary_diligence import has_documentary_diligence
    from services.regulation_versions import portfolio_regulation_status
    from services.portfolio_supplements import standalone_kind, special_status
    from tabs.portfolio_supplement_view import render_other_reports, render_supplement

    kind = standalone_kind(selected_portfolio, period)
    if kind:
        return render_supplement(selected_portfolio, period, kind, export_slot=export_slot)
    partial_fiagro = standalone_kind(selected_portfolio, period, include_partial=True) == "fiagro"
    # Scope, display window and coverage notes are filled after the data loads
    # but must read above the tabs they govern.
    header_slot = st.container()
    early_tabs = None
    if not partial_fiagro and (has_documentary_diligence(selected_portfolio) or any(
        s.highlights for s in portfolio_regulation_status(selected_portfolio.funds)
    )):
        early_tabs = _render_portfolio_view_tabs(selected_portfolio)
        if early_tabs[-1].open:
            with early_tabs[-1]:
                deep_dive_tab.render_tab_deep_dive(
                    selected_portfolio=selected_portfolio,
                    show_portfolio_selector=False,
                    show_curation_tools=False,
                    compact=True,
                    portfolio_mode=True,
                )
            return True
    # Antes da carga: os resultados de outra carteira saem da memória primeiro.
    memo = session_memo(st.session_state, selected_portfolio.id)
    try:
        _preload_portfolio_data(
            selected_portfolio=selected_portfolio,
            period=period,
            selected_sections=selected_sections,
        )
        analysis = _load_portfolio_analysis_data(
            selected_portfolio=selected_portfolio,
            period=period,
        )
    except PortfolioAnalysisUnavailable as exc:
        if partial_fiagro:
            return render_supplement(selected_portfolio, period, "fiagro", export_slot=export_slot,
                                     partial="Não há série de FIDC disponível para complementar a janela solicitada.")
        _render_unavailable_portfolio_views(
            selected_portfolio=selected_portfolio,
            period=period,
            failure=exc,
        )
        return False
    except Exception as exc:  # noqa: BLE001
        _render_unavailable_portfolio_views(
            selected_portfolio=selected_portfolio,
            period=period,
            failure=PortfolioAnalysisUnavailable(
                message="Ocorreu uma falha inesperada ao montar os indicadores. Tente novamente.",
                details=(f"{exc.__class__.__name__}: {exc}",),
            ),
        )
        return False

    # Preserve the calculation window (which includes the 12-month YoY
    # lookback) until after the monitor has been built.  Building the monitor
    # from ``display_outputs`` discards the prior-year bases and leaves the YoY
    # panel empty even though the portfolio values themselves are available.
    calculation_outputs = analysis.outputs
    with header_slot:
        # Period line first; a basket adds its scope and fund choices below it.
        period_line_slot = st.empty()
        multi_scope = len(analysis.scopes) > 1
        if multi_scope:
            scope_column, funds_column, _ = st.columns([2, 1.3, 3], vertical_alignment="bottom")
        else:
            scope_column = funds_column = header_slot
    # The displayed window is a period setting: it joins the loaded interval in
    # the toolbar's "Ajustar período" popover when the page provides one.
    if adjust_popover is not None:
        window_host = adjust_popover
    else:
        with header_slot:
            window_host = st.popover("Exibição", help="Meses exibidos; o período solicitado permanece selecionado.")
    with window_host:
        if adjust_popover is not None:
            st.divider()
            st.markdown("**Recorte exibido**")
        display_outputs = somatorio_tab._render_loaded_period_window(
            calculation_outputs, show_caption=False,
            control_label="Histórico exibido", state_namespace=selected_portfolio.id,
            filter_outputs=lambda outputs, *, months, label, mode: memo.get(
                "window", (SameObject(outputs), tuple(months), label, mode),
                lambda: somatorio_tab._filter_outputs_by_competencia_months(outputs, months=months, label=label, mode=mode),
            ),
        )
    # Preserve the producer's snapshot reference separately from the selected
    # historical window. The financial filtering rules remain unchanged.
    context = build_portfolio_presentation_context(
        analysis=replace(analysis, outputs=display_outputs),
        portfolio=selected_portfolio, period=period,
    )
    analysis = replace(analysis, scopes=tuple(
        replace(scope, position_competence=getattr(scope.dashboard, "latest_competencia", "N/D"), snapshot_dashboard=scope.dashboard)
        for scope in analysis.scopes
    ), reference_context=context)
    coverage_analysis = analysis
    # Avisos e horário da consulta vêm sempre desta execução.
    analysis = replace(
        memo.get(
            "analysis",
            (
                SameObject(calculation_outputs), SameObject(display_outputs), SameObject(analysis.aggregate_bundle),
                tuple((scope.value, scope.label, SameObject(scope.dashboard)) for scope in analysis.scopes),
            ),
            lambda: _analyze_display_window(coverage_analysis, calculation_outputs, display_outputs),
        ),
        dashboard_errors=analysis.dashboard_errors,
        load_errors=analysis.load_errors,
        not_loaded_competencias=analysis.not_loaded_competencias,
        reference_context=context,
    )
    text, help_text = _period_line(
        context=context, display_outputs=display_outputs, fund_count=len(selected_portfolio.funds),
    )
    period_line_slot.caption(text, help=help_text)
    with header_slot:
        if len(selected_portfolio.funds) == 1 and (status := special_status(selected_portfolio.funds[0].cnpj)):
            st.caption(status + ". A posição financeira abaixo conserva o corte do informe.")
        _render_analysis_coverage_alert(analysis=coverage_analysis, selected_portfolio=selected_portfolio)
        render_other_reports(selected_portfolio, period)

    if len(analysis.scopes) > 1:
        # Which funds enter the comparison is a choice about the entity.
        with funds_column, st.popover("Fundos exibidos", icon=":material/filter_list:", width="stretch"):
            selected_scopes = _render_scope_selector(scopes=analysis.scopes, portfolio_id=selected_portfolio.id)
    else:
        selected_scopes = analysis.scopes
    if not selected_scopes:
        _render_unavailable_portfolio_views(
            selected_portfolio=selected_portfolio,
            period=period,
            failure=PortfolioAnalysisUnavailable(
                message=("Selecione ao menos um fundo ou o consolidado para exibir a análise."
                         if analysis.scopes else "Sem informe no recorte exibido. Ajuste o período."),
                retryable=False,
            ),
        )
        return False

    with scope_column:
        active_scope = _render_active_portfolio_scope(selected_scopes, selected_portfolio.id)
    # A single fund is already named, with its identity, in the entity title.
    if len(analysis.scopes) > 1 and st.session_state.get(f"portfolio_analysis_view::{selected_portfolio.id}") not in {"Documentos", SECTION_DEEP_DIVE}:
        with header_slot:
            _render_scope_header(active_scope, common_position=context.common_position, show_label=False)
    visible_scopes = (active_scope,)
    structure_tab, credit_term_tab, delinquency_tab, returns_tab, curation_tab = early_tabs or _render_portfolio_view_tabs(selected_portfolio)
    if curation_tab.open:
        with curation_tab:
            deep_dive_tab.render_tab_deep_dive(
                selected_portfolio=selected_portfolio,
                show_portfolio_selector=False,
                show_curation_tools=False,
                compact=True,
                portfolio_mode=True,
                reference_competence=context.common_position,
                dashboards={
                    scope.cnpj: scope.snapshot_dashboard if scope.snapshot_dashboard is not None else scope.dashboard
                    for scope in coverage_analysis.scopes if scope.kind == "fund"
                },
            )
    if structure_tab.open:
        with structure_tab:
            _render_structure_tab(
                analysis=analysis,
                selected_scopes=visible_scopes,
                selected_portfolio=selected_portfolio,
                period=period,
                comparison_scopes=selected_scopes,
            )
    if credit_term_tab.open:
        with credit_term_tab:
            _render_credit_term_tab(
                analysis=analysis,
                selected_scopes=visible_scopes,
                selected_portfolio=selected_portfolio,
                comparison_scopes=selected_scopes,
            )
    if delinquency_tab.open:
        with delinquency_tab:
            _render_delinquency_tab(
                analysis=analysis,
                selected_scopes=visible_scopes,
                selected_portfolio=selected_portfolio,
            )
    if returns_tab.open:
        with returns_tab:
            _render_returns_tab(
                analysis=analysis,
                selected_scopes=visible_scopes,
                selected_portfolio=selected_portfolio,
            )
    # Exports sit with the period toolbar, beside the entity actions. The
    # popover is drawn into that earlier column now that the analysis exists.
    with (export_slot if export_slot is not None else st.container()):
        with st.popover(
            "Exportar", icon=":material/download:", width="stretch",
            help="Apresentação da carteira (PPTX) e bases editáveis (Excel/CSV).",
            key=f"portfolio_exports::{selected_portfolio.id}",
        ):
            _render_portfolio_exports(
                analysis=analysis, selected_portfolio=selected_portfolio, period=period,
            )
    _render_portfolio_audit(analysis=analysis, scope=active_scope, portfolio_id=selected_portfolio.id)
    return True


_PT_MONTHS = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")


def _month_label(value: object) -> str:
    """mmm/aa from ISO dates, MM/AAAA or mmm-aa; anything else is kept."""
    text = str(value or "").strip()
    match = re.fullmatch(r"(\d{4})-(\d{2})(?:-\d{2})?", text) or re.fullmatch(r"(\d{2})/(\d{4})", text)
    if match:
        year, month = (match.group(1), match.group(2)) if "-" in text else (match.group(2), match.group(1))
        if 1 <= int(month) <= 12:
            return f"{_PT_MONTHS[int(month) - 1]}/{year[-2:]}"
    return re.sub(r"\b(jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)-(\d{2})\b", r"\1/\2", text, flags=re.IGNORECASE)


def _period_line(*, context: Any, display_outputs: Any, fund_count: int) -> tuple[str, str]:
    """One line for the displayed window and position, in mmm/aa."""
    metadata = getattr(display_outputs, "metadata", {}) or {}
    months = list(metadata.get("display_period_months") or [])
    contiguous = metadata.get("display_period_mode") not in {"Dezembros + Ano Atual"}
    if months and contiguous:
        window = f"{_month_label(months[0])} – {_month_label(months[-1])}"
    else:
        window = _month_label(context.historical_window)
    parts = [window]
    if months:
        parts.append(f"{len(months)} competência{'s' if len(months) != 1 else ''}")
    position = _month_label(context.common_position)
    parts.append(f"posição comum da cesta {position}" if fund_count > 1 else f"posição {position}")
    help_text = (
        "Janelas anuais mostram também o mesmo mês do ano anterior, base das variações em 12 meses. "
        + ("A posição comum é a competência mais recente informada por todos os fundos da cesta."
           if fund_count > 1 else "A posição é a competência mais recente informada pelo fundo.")
    )
    return " · ".join(parts), help_text


def _render_portfolio_audit(*, analysis: PortfolioAnalysisData, scope: PortfolioAnalysisScope, portfolio_id: str) -> None:
    with st.expander("Auditoria e fontes", expanded=False):
        selected = st.selectbox(
            "Conteúdo da auditoria",
            ("Referências", "Memória da estrutura", "Auditoria de crédito", "Metodologia de crédito"),
            key=f"portfolio_audit::{portfolio_id}", label_visibility="collapsed",
        )
        if selected == "Memória da estrutura":
            ime_tab._render_calculation_memory_section(
                scope.dashboard, slot_key=f"portfolio_structure_memory::{portfolio_id}::{scope.value}",
                show_heading=False,
            )
        elif selected == "Auditoria de crédito":
            credit_tab._render_audit(
                analysis.outputs, analysis.monitor_outputs, analysis.research_outputs,
                analysis.verification_report, compact=True,
            )
        elif selected == "Metodologia de crédito":
            credit_tab._render_methodology(analysis.research_outputs, embedded=True)
        else:
            if analysis.reference_context is not None:
                for line in analysis.reference_context.reference_lines()[1:]:
                    st.caption(line)
            st.caption(
                "Históricos anuais podem incluir a competência anterior como âncora. "
                "Zero é valor observado; N/D indica ausência. "
                "Razões com denominador zero mantêm a ressalva do indicador."
            )


def _render_unavailable_portfolio_views(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    failure: PortfolioAnalysisUnavailable,
) -> None:
    st.markdown(
        f"""
<div class="portfolio-error-state" role="alert">
  <strong>Não foi possível concluir a análise</strong>
  <p>{escape(failure.message)}</p>
</div>
""",
        unsafe_allow_html=True,
    )
    if failure.retryable and st.button(
        "Tentar novamente",
        key=f"portfolio_analysis_retry::{selected_portfolio.id}::{period.cache_key}",
        type="primary",
    ):
        carteira_tab.load_portfolio_ime_data(
            selected_portfolio=selected_portfolio,
            period=period,
        )
        st.session_state.pop("portfolio_page_context_signature", None)
        st.rerun()
    if diagnostics_enabled() and failure.details:
        with st.expander("Detalhes técnicos", expanded=False):
            st.code("\n".join(failure.details), language=None)

    tabs = st.tabs(PORTFOLIO_VIEW_TABS)
    for tab in tabs[:-1]:
        with tab:
            st.markdown(
                '<p class="portfolio-unavailable-note">Esta seção será exibida após uma carga bem-sucedida.</p>',
                unsafe_allow_html=True,
            )
    with tabs[-1]:
        deep_dive_tab.render_tab_deep_dive(
            selected_portfolio=selected_portfolio,
            show_portfolio_selector=False,
            show_curation_tools=False,
            compact=True,
            portfolio_mode=True,
        )


def _render_workflow_selector() -> tuple[str, ...]:
    return DEFAULT_SECTIONS


def _render_portfolio_context_header(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    selected_sections: tuple[str, ...],
) -> None:
    # The selected-portfolio control already carries its exact name, basket
    # size and requested period. Effective references follow loaded data.
    st.html(analytical_components_css("portfolio_structure_context"))


def _dashboard_load_period(period: ImePeriodSelection) -> ImePeriodSelection:
    """Use the same IME files for the rolling view and its monthly calculation.

    An exact cache for Dec–Nov lacks the November comparison point. A covering
    portable archive can include it. Both loads must request the same history
    explicitly, then trim it to the actual months shown. Custom bounds stay exact.
    """
    if getattr(period, "mode", None) == "preset":
        return somatorio_tab._period_with_yoy_lookback(period)
    return period


def _preload_portfolio_data(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    selected_sections: tuple[str, ...],
) -> None:
    dashboard_period = _dashboard_load_period(period) if SECTION_AGING in selected_sections else None
    if SECTION_RETURNS in selected_sections:
        calculation_period = somatorio_tab._period_with_yoy_lookback(period)
        if calculation_period != dashboard_period and not _returns_outputs_cached(
            selected_portfolio=selected_portfolio, period=calculation_period,
        ):
            carteira_tab.ensure_portfolio_ime_data(selected_portfolio=selected_portfolio, period=calculation_period, show_spinner=False)
    if dashboard_period is not None:
        carteira_tab.ensure_portfolio_ime_data(selected_portfolio=selected_portfolio, period=dashboard_period, show_spinner=False)


def _returns_outputs_cached(*, selected_portfolio: PortfolioRecord, period: ImePeriodSelection) -> bool:
    cache_session_key = somatorio_tab._outputs_session_key(selected_portfolio=selected_portfolio, period=period)
    if st.session_state.get(cache_session_key) is not None:
        return True
    return (
        somatorio_tab.load_outputs_from_cache(
            portfolio_id=selected_portfolio.id,
            period_key=period.cache_key,
            portfolio_funds=selected_portfolio.funds,
        )
        is not None
    )


def _load_fund_dashboards(
    memo: PortfolioSessionMemo,
    *,
    selected_portfolio: PortfolioRecord,
    results: dict[str, dict[str, Any]],
) -> tuple[dict[str, tuple[str, Any]], dict[str, str]]:
    """Remonta só os fundos cujo informe, arquivos ou nome exibido mudaram.

    O nome gravado na carteira fica fora da chave: a própria carga pode
    regravá-lo, e o dashboard usa o nome resolvido pelo informe.
    """
    dashboards_by_cnpj: dict[str, tuple[str, Any]] = {}
    dashboard_errors: dict[str, str] = {}
    for fund in selected_portfolio.funds:
        result = (results.get(fund.cnpj) or {}).get("result")

        def load() -> tuple[str, Any] | None:
            loaded, errors = carteira_tab._build_loaded_dashboards_by_cnpj(
                selected_portfolio=replace(selected_portfolio, funds=(fund,)), results=results,
            )
            dashboard_errors.update(errors)
            return loaded.get(fund.cnpj)  # Falha (None) não é guardada; a próxima execução tenta de novo.

        loaded = memo.get(
            "dashboard",
            (
                fund.cnpj, SameObject(result), ime_tab.DASHBOARD_SCHEMA_VERSION,
                carteira_tab._resolve_portfolio_fund_display_name(fund.cnpj, results, fallback_name=fund.display_name),
                *(file_version(getattr(result, name, None)) for name in ("wide_csv_path", "listas_csv_path", "docs_csv_path")),
            ),
            load,
            keep=2 * len(selected_portfolio.funds),
        )
        if loaded is not None:
            dashboards_by_cnpj[fund.cnpj] = loaded
    return dashboards_by_cnpj, dashboard_errors


def _load_portfolio_analysis_data(
    *,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> PortfolioAnalysisData:
    runtime_state = carteira_tab.ensure_portfolio_ime_data(
        selected_portfolio=selected_portfolio,
        period=_dashboard_load_period(period),
        show_spinner=False,
    )
    results = runtime_state.get("results") or {}
    load_errors = {
        fund.cnpj: str((results.get(fund.cnpj) or {}).get("error") or "Fundo não carregado")
        for fund in selected_portfolio.funds
        if (results.get(fund.cnpj) or {}).get("result") is None
    }
    # The dashboard resolves service providers from the local CVM register.
    # Load it once, before the first dashboard is cached, even on a fresh install.
    received = {f.cnpj for f in selected_portfolio.funds if f.cnpj not in load_errors}
    registry_error = None
    try:
        reporting_statuses = fetch_fidc_reporting_statuses(received) if received else {}
    except Exception as exc:  # A registration error must not hide the individual IMEs.
        registry_error = exc
        reporting_statuses = {}
    memo = session_memo(st.session_state, selected_portfolio.id)
    dashboards_by_cnpj, dashboard_errors = _load_fund_dashboards(
        memo, selected_portfolio=selected_portfolio, results=results,
    )
    if not dashboards_by_cnpj:
        retryable = any(
            carteira_tab._is_retryable_portfolio_failure(results.get(fund.cnpj) or {})
            for fund in selected_portfolio.funds
        )
        if retryable:
            message = (
                "A fonte regulatória demorou mais que o esperado. "
                "Tente novamente; os dados já carregados serão reaproveitados."
            )
        elif dashboard_errors:
            message = (
                "Os arquivos foram recebidos, mas não foi possível montar os indicadores. "
                "Tente novamente ou selecione outro período."
            )
        else:
            message = (
                "Não encontramos informes utilizáveis para o período selecionado. "
                "Tente outro período ou faça uma nova tentativa."
            )
        details = tuple(
            f"{short_fund_name(fund.display_name)} ({fund.cnpj}): {load_errors[fund.cnpj]}"
            for fund in selected_portfolio.funds
            if fund.cnpj in load_errors
        ) + tuple(
            f"Dashboard {cnpj}: {error}"
            for cnpj, error in dashboard_errors.items()
        )
        raise PortfolioAnalysisUnavailable(
            message=message,
            details=details,
        )

    try:
        if registry_error is not None:
            raise registry_error
        reporting_statuses = {k: v for k, v in reporting_statuses.items() if k in dashboards_by_cnpj}
        aggregate_bundle = memo.get(
            "bundle",
            (
                selected_portfolio.name,
                tuple((cnpj, SameObject(loaded)) for cnpj, loaded in dashboards_by_cnpj.items()),
                repr(reporting_statuses),
                date.today(),  # A nota de cobertura diz se o prazo regulatório já venceu.
            ),
            lambda: build_portfolio_dashboard_bundle(
                portfolio_name=selected_portfolio.name,
                dashboards_by_cnpj=dashboards_by_cnpj,
                reporting_status_by_cnpj=reporting_statuses,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        aggregate_bundle = None
        dashboard_errors["CONSOLIDADO"] = f"{exc.__class__.__name__}: {exc}"

    scopes: list[PortfolioAnalysisScope] = []
    if aggregate_bundle is not None and len(dashboards_by_cnpj) > 1:
        scopes.append(
            PortfolioAnalysisScope(
                value=somatorio_tab.CONSOLIDATED_SCOPE_VALUE,
                label="Consolidado",
                kind="consolidated",
                cnpj="",
                dashboard=aggregate_bundle.dashboard,
            )
        )
    for fund in selected_portfolio.funds:
        loaded = dashboards_by_cnpj.get(fund.cnpj)
        if loaded is None:
            continue
        fund_name, dashboard = loaded
        scopes.append(
            PortfolioAnalysisScope(
                value=f"fund::{fund.cnpj}",
                label=short_fund_name(fund_name),
                kind="fund",
                cnpj=fund.cnpj,
                dashboard=dashboard,
            )
        )

    outputs = somatorio_tab.resolve_somatorio_outputs(
        period=period,
        selected_portfolio=selected_portfolio,
    )
    if outputs is None:
        raise PortfolioAnalysisUnavailable(
            message=(
                "Os informes foram carregados, mas a consolidação não foi concluída. "
                "Tente novamente para recalcular os indicadores."
            ),
            details=tuple(
                f"{short_fund_name(fund.display_name)} ({fund.cnpj}): {load_errors[fund.cnpj]}"
                for fund in selected_portfolio.funds
                if fund.cnpj in load_errors
            ),
        )
    # O histórico de comparação pode ter informes mesmo quando não há
    # nenhuma posição no intervalo escolhido pelo usuário.
    if period.mode == "custom" and not select_available_months_for_period(
        somatorio_tab._available_competencia_months(outputs.consolidated_monthly), period,
    ):
        raise PortfolioAnalysisUnavailable(
            message=f"Sem informes mensais no intervalo de {period.label}. Escolha outro período.",
        )
    return PortfolioAnalysisData(
        scopes=tuple(scopes),
        aggregate_bundle=aggregate_bundle,
        outputs=outputs,
        monitor_outputs=None,
        research_outputs=None,
        verification_report=None,
        dashboard_errors=dashboard_errors,
        load_errors=load_errors,
        not_loaded_competencias=carteira_tab.competencias_not_loaded_by_fund(
            selected_portfolio=selected_portfolio,
            results=results,
            ime_sources=(getattr(outputs, "metadata", None) or {}).get("ime_sources") or {},
        ),
    )


def _filter_analysis_dashboards_to_outputs(
    analysis: PortfolioAnalysisData,
    display_outputs: Any,
) -> PortfolioAnalysisData:
    monthly = getattr(display_outputs, "consolidated_monthly", pd.DataFrame())
    if monthly is None or monthly.empty or "competencia" not in monthly.columns:
        return replace(analysis, outputs=display_outputs)
    competencias = [
        str(value)
        for value in monthly["competencia"].dropna().astype(str).drop_duplicates().tolist()
    ]
    if not competencias:
        return replace(analysis, outputs=display_outputs)

    # A fund that only reported during the calculation buffer must not
    # reappear with its old balances if the selected window has no overlap.
    selected = set(competencias)
    filtered_scopes = tuple(
        replace(
            scope,
            dashboard=filter_dashboard_to_competencias(scope.dashboard, competencias),
        )
        for scope in analysis.scopes
        if not selected.isdisjoint(scope.dashboard.competencias)
    )
    filtered_bundle = analysis.aggregate_bundle
    if filtered_bundle is not None and selected.isdisjoint(filtered_bundle.dashboard.competencias):
        filtered_bundle = None
    if filtered_bundle is not None:
        filtered_bundle = replace(
            filtered_bundle,
            dashboard=filter_dashboard_to_competencias(filtered_bundle.dashboard, competencias),
        )
    return replace(
        analysis,
        scopes=filtered_scopes,
        aggregate_bundle=filtered_bundle,
        outputs=display_outputs,
    )


def _not_loaded_months_note(*, analysis: PortfolioAnalysisData, selected_portfolio: PortfolioRecord) -> str:
    entries = [
        f"{short_fund_name(fund.display_name)} ({', '.join(map(_month_label, analysis.not_loaded_competencias[fund.cnpj]))})"
        for fund in selected_portfolio.funds
        if fund.cnpj in analysis.not_loaded_competencias
    ]
    remaining = len(entries) - 5
    return (
        f"Informe mensal não carregado por falha na fonte: {'; '.join(entries[:5])}"
        f"{f'; e mais {remaining} fundo(s)' if remaining > 0 else ''}. "
        "Esses meses ficam fora dos cálculos e não são tratados como zero. "
        "Recarregue a página em alguns minutos para nova tentativa."
    )


def _analyze_display_window(
    analysis: PortfolioAnalysisData, calculation_outputs: Any, display_outputs: Any,
) -> PortfolioAnalysisData:
    monitor_outputs = somatorio_tab._build_credit_monitor_for_display(
        outputs=calculation_outputs,
        display_outputs=display_outputs,
    )
    research_outputs = build_meli_research_outputs(monitor_outputs)
    return replace(
        _filter_analysis_dashboards_to_outputs(analysis, display_outputs),
        outputs=display_outputs,
        monitor_outputs=monitor_outputs,
        research_outputs=research_outputs,
        verification_report=verify_meli_research_outputs(monitor_outputs, research_outputs),
    )


def _render_analysis_coverage_alert(
    *,
    analysis: PortfolioAnalysisData,
    selected_portfolio: PortfolioRecord,
) -> None:
    # One notice carries every coverage caveat; the per-fund detail stays on demand.
    notes: list[str] = []
    coverage_detail = None
    if analysis.aggregate_bundle is not None:
        competence_coverage = analysis.aggregate_bundle.competence_coverage_df
        latest_incomplete = (
            not competence_coverage.empty
            and str(competence_coverage.iloc[-1].get("status") or "") != "Completa"
        )
        if latest_incomplete or analysis.aggregate_bundle.fund_scope_df["elegivel_competencia"].eq("Não").any():
            latest = competence_coverage.iloc[-1] if not competence_coverage.empty else {}
            notes.append(
                f"Última observada: {_month_label(latest.get('competencia', 'N/D'))} · "
                f"{latest.get('fundos_reportantes', 'N/D')}/{latest.get('fundos_elegiveis', 'N/D')} elegíveis. "
                "O comparativo conserva a posição comum."
            )
            coverage_detail = analysis.aggregate_bundle
    if analysis.load_errors:
        notes.append(
            f"Análise parcial · {len(analysis.load_errors)} fundo(s) não carregado(s). "
            "Ausências não são tratadas como zero."
        )
    if analysis.not_loaded_competencias:
        notes.append(_not_loaded_months_note(analysis=analysis, selected_portfolio=selected_portfolio))
    dashboard_cnpjs = {scope.cnpj for scope in analysis.scopes if scope.kind == "fund"}
    output_cnpjs = set(getattr(analysis.outputs, "fund_monthly", {}) or {})
    if dashboard_cnpjs != output_cnpjs:
        notes.append(
            "As fontes carregadas não cobrem o mesmo conjunto de fundos. "
            "A apresentação pode conter apenas as partes disponíveis; confira as ressalvas do arquivo preparado."
        )
    if notes:
        st.warning("  \n".join(notes))
    if coverage_detail is not None:
        with st.expander("Competências e cobertura por fundo", expanded=False):
            st.caption(coverage_detail.competence_note)
            st.dataframe(coverage_detail.fund_scope_df, hide_index=True, width="stretch")
    if analysis.load_errors:
        with st.expander("Fundos não carregados", expanded=True):
            for fund in selected_portfolio.funds:
                message = analysis.load_errors.get(fund.cnpj)
                if message is not None:
                    st.caption(f"{fund.display_name} · {fund.cnpj} — {message}")


@st.fragment
def _render_portfolio_exports(
    *, analysis: PortfolioAnalysisData, selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> None:
    """Preparing a file reruns only this block, not the whole page."""
    _render_unified_portfolio_download(
        analysis=analysis, selected_portfolio=selected_portfolio,
        period=period, compact=True,
    )


def _render_unified_portfolio_download(
    *,
    analysis: PortfolioAnalysisData,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    compact: bool = False,
) -> None:
    from services.on_demand_download import (
        current_download_store, discard_other_download_stores, download_context_signature,
        render_on_demand_download, render_native_deferred_download,
    )

    if analysis.monitor_outputs is None or analysis.research_outputs is None:
        st.warning("Os dados avançados ainda não estão prontos para a exportação completa.")
        return

    signature = _portfolio_download_context_signature(
        analysis=analysis, selected_portfolio=selected_portfolio, period=period,
    )
    if compact:
        # Inside the Exportar popover: the presentation leads, its options sit
        # below it (popovers cannot nest) and fill in before the button below.
        st.markdown("**Apresentação da carteira**")
        ppt_slot = st.container()
        options_host = st.expander("Opções da apresentação", expanded=False)
    else:
        ppt_slot = st.container()
        options_host = st.popover("Opções do PowerPoint", type="tertiary")
    with options_host:
        include_conclusions = st.checkbox(
            "Adicionar síntese",
            value=False, key=f"portfolio_ppt_conclusions::{selected_portfolio.id}",
            help="Mostra os extremos da série e compara os fundos com dados válidos no último mês da carteira.",
        )
        table_placement = st.radio(
            "Tabelas das séries",
            options=("appendix", "inline"),
            format_func={"inline": "Logo após os gráficos de cada tema", "appendix": "Em apêndice, na ordem dos temas"}.get,
            key=f"portfolio_ppt_table_placement::{selected_portfolio.id}",
            help="Em apêndice o corpo fica com gráficos e uma tabela-complemento por tema; junto dos gráficos favorece a leitura prévia.",
        )
    signature = download_context_signature(signature, include_conclusions, table_placement)
    namespace = f"portfolio::{selected_portfolio.id}"
    discard_other_download_stores(st.session_state, family="portfolio::", namespace=namespace)
    store = current_download_store(st.session_state, namespace=namespace, signature=signature)
    # Rentabilidade uses this same cached resolver. Its realized CDI rates and
    # documentary benchmark values are part of the PPT context, even when the
    # loaded IME frames themselves remain unchanged after a source correction.
    ppt_namespace = f"{namespace}::pptx"
    ppt_state_key = f"prepared_downloads::{ppt_namespace}"
    previous_ppt = st.session_state.get(ppt_state_key, {})
    return_inputs, return_inputs_error = (
        _portfolio_ppt_return_inputs(analysis)
        if previous_ppt.get("files", {}).get("complete_pptx") is not None else (None, None)
    )
    ppt_signature = download_context_signature(signature, return_inputs, return_inputs_error)
    ppt_store = current_download_store(
        st.session_state, namespace=ppt_namespace, signature=ppt_signature,
    )
    store.pop("complete_pptx", None)  # Migrate files prepared before separate PPT contexts.
    file_token = _safe_file_token(selected_portfolio.name)

    ppt_slot.caption(
        f"Carteira completa · {len(selected_portfolio.funds)} fundos · dados mensais no histórico exibido. "
        "Estrutura, emissões e documentos mantêm seus cortes."
        if compact else
        f"Downloads da carteira completa · {len(selected_portfolio.funds)} fundos. "
        "A janela visual da análise é aplicada aos dados mensais. A escolha de escopos "
        "abaixo controla a tela; os arquivos mantêm a cesta completa. "
        "Estrutura, emissões e documentos conservam seus cortes próprios, indicados nos arquivos."
    )

    def prepare_current_pptx():
        nonlocal return_inputs, return_inputs_error
        if return_inputs is None and return_inputs_error is None:
            return_inputs, return_inputs_error = _portfolio_ppt_return_inputs(analysis)
        return _prepare_complete_portfolio_pptx(
            analysis=analysis, selected_portfolio=selected_portfolio, period=period,
            return_inputs=return_inputs, return_inputs_error=return_inputs_error,
            include_conclusions=include_conclusions, table_placement=table_placement,
        )

    with ppt_slot:
        render_on_demand_download(
            store=ppt_store, namespace=namespace, artifact="complete_pptx",
            label="Apresentação (PPTX)" if compact else "Apresentação da carteira (PPTX)",
            file_name=f"carteira_completa_{file_token}.pptx",
            mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
            producer=prepare_current_pptx,
            primary=True,
            help_text="Tabelas editáveis e fontes nas notas. Partes indisponíveis são informadas após a preparação.",
        )
    if ppt_store.get("complete_pptx") is not None:
        # The first request resolves the cached inputs inside its producer.
        # Store that resulting context so that later reruns can validate the
        # file, without fetching CDI for an as-yet unrequested presentation.
        st.session_state[ppt_state_key]["signature"] = download_context_signature(
            signature, return_inputs, return_inputs_error,
        )
    if return_inputs_error is not None:
        ppt_slot.caption(
            "Os insumos de rentabilidade não puderam ser conferidos nesta execução. "
            "A apresentação informa a parte indisponível; os downloads de dados permanecem disponíveis."
        )
    def add_export_context(payload: bytes, *, csv_zip: bool = False, structure: bool = False) -> bytes:
        if not compact:
            return payload
        from services.portfolio_export_metadata import with_csv_export_context, with_xlsx_export_context
        context = _portfolio_snapshot_export_context(
            analysis=analysis, selected_portfolio=selected_portfolio, period=period,
        )
        if structure:
            context.update({
                "Fonte": "CVM · vehicle_monthly; perfis regulatórios curados · Fundos.NET/B3; cadastro documental RDB",
                "Corte deste arquivo": "Última competência disponível por CNPJ; emissões e documentos conservam suas próprias datas",
                "Unidades": "PL e volumes em R$ milhões; razões e percentuais conforme os cabeçalhos originais",
            })
        return with_csv_export_context(payload, context) if csv_zip else with_xlsx_export_context(payload, context)

    if compact:
        st.divider()
        st.markdown("**Dados editáveis**")
        data_host = st.container()
    else:
        data_host = st.expander(
            "Downloads de dados editáveis", expanded=False,
            key=f"portfolio_download_data::{selected_portfolio.id}",
        )
    with data_host:
        if compact:
            st.caption("Um clique baixa o arquivo. RDB limitado aos CNPJs da cesta; ausências documentais aparecem como Não localizado/N/D.")
        for artifact, label, name, mime, producer in (
            (
                "snapshot_excel", "Resumo histórico da carteira (Excel)",
                f"carteira_resumo_{file_token}.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                lambda: build_consolidated_snapshot_excel_bytes(
                    analysis.outputs,
                    export_context=_portfolio_snapshot_export_context(
                        analysis=analysis, selected_portfolio=selected_portfolio, period=period,
                    ),
                ),
            ),
            (
                "full_excel", "Base completa e rentabilidade por série (Excel)",
                f"carteira_base_completa_{file_token}.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                lambda: add_export_context(build_full_variable_excel_export_bytes(
                    analysis.outputs, monitor_outputs=analysis.monitor_outputs,
                )),
            ),
            (
                "full_csv", "Base completa (CSV)",
                f"carteira_base_completa_{file_token}.zip", "application/zip",
                lambda: add_export_context(build_full_variable_csv_zip_bytes(analysis.outputs), csv_zip=True),
            ),
            (
                "analytical_excel", "Estrutura, emissões e RDB (Excel auditável)",
                f"carteira_estrutura_emissoes_rdb_{file_token}.xlsx",
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                lambda: add_export_context(_prepare_analytical_portfolio_xlsx(selected_portfolio), structure=True),
            ),
        ):
            render_download = render_native_deferred_download if compact else render_on_demand_download
            render_download(
                store=store, namespace=namespace, artifact=artifact, label=label,
                file_name=name, mime=mime, producer=producer,
                help_text=(
                    "Soma mensal com cobertura variável; a posição comum do dashboard é identificada na tela. "
                    "A aba Contexto da exportação registra competências, fonte, consulta e CNPJs."
                    if artifact == "snapshot_excel" else None
                ),
            )


def _portfolio_snapshot_export_context(
    *, analysis: PortfolioAnalysisData, selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> dict[str, Any]:
    from datetime import datetime, timezone

    monthly = getattr(analysis.outputs, "consolidated_monthly", pd.DataFrame())
    competencias = (
        monthly["competencia"].dropna().astype(str).drop_duplicates().tolist()
        if isinstance(monthly, pd.DataFrame) and "competencia" in monthly.columns else []
    )
    bundle = analysis.aggregate_bundle
    common_competencia = analysis.reference_context.common_position if analysis.reference_context is not None else getattr(getattr(bundle, "dashboard", None), "latest_competencia", "N/D")
    coverage = []
    if isinstance(monthly, pd.DataFrame) and "competencia" in monthly.columns:
        for _, row in monthly.iterrows():
            present = row.get("funds_present_count")
            expected = row.get("funds_expected_count")
            present_text = "N/D" if pd.isna(present) or present is None else str(int(present))
            expected_text = "N/D" if pd.isna(expected) or expected is None else str(int(expected))
            coverage.append(f"{row['competencia']}: {present_text}/{expected_text} fundos")
    return {
        "Carteira": selected_portfolio.name,
        "Identificador da carteira": selected_portfolio.id,
        "Data e hora da consulta (UTC)": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "Fonte": "Informe Mensal CVM/Fundos.NET — dados mensais carregados na análise",
        "Período solicitado": period.label,
        "Janela visual exportada": f"{competencias[0]} a {competencias[-1]}" if competencias else "N/D",
        "Competências exportadas": "; ".join(competencias) or "N/D",
        "Posição comum do dashboard": common_competencia,
        "Critério do resumo histórico": (
            "Soma mensal dos fundos com dados em cada competência; cobertura variável. "
            "Este histórico pode ter universo diferente da posição comum do dashboard."
        ),
        "Critério da posição comum": getattr(bundle, "temporal_rule", "N/D"),
        "Cobertura por competência": "; ".join(coverage) or "N/D",
        "Unidades": "Valores monetários em R$; percentuais em células numéricas com formato percentual",
        "Fundos solicitados": len(selected_portfolio.funds),
        "CNPJs da cesta solicitada": "; ".join(fund.cnpj for fund in selected_portfolio.funds),
        "CNPJs carregados no histórico": "; ".join(sorted(getattr(analysis.outputs, "fund_monthly", {}))) or "N/D",
        "Escopos escolhidos na tela": "Filtro visual; os arquivos conservam a cesta completa",
        "Ausências": "Dados ausentes preservados conforme o produtor; ausência não implica zero",
    }


def _portfolio_download_context_signature(
    *, analysis: PortfolioAnalysisData, selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> str:
    from pathlib import Path
    from services.on_demand_download import download_context_signature

    root = Path(__file__).resolve().parents[1]
    source_paths = {
        root / "data/industry_study/vehicle_monthly.csv.gz",
        root / "data/regulatory_profiles/meutudo_ago26_rdb_evidence.csv",
    }
    source_paths.update(root / path for path in (
        "services/fundonet_ppt_export.py", "services/somatorio_fidcs_ppt_export.py",
        "services/fidc_analytical_slide.py", "services/deep_dive_ppt_export.py",
        "services/portfolio_presentation_context.py", "services/pptx_merge.py",
        "services/portfolio_ppt_presentation.py", "services/portfolio_document_display.py",
        "services/portfolio_presentation_state.py", "services/portfolio_export_metadata.py",
        "services/portfolio_ppt_export.py", "services/portfolio_ppt_content.py", "services/presentation_properties.py",
        "services/portfolio_ppt_style.py", "services/portfolio_ppt_charts.py",
        "services/portfolio_ppt_metrics.py", "services/portfolio_data_quality.py",
        "services/portfolio_supplements.py", "services/portfolio_supplement_ppt.py",
        "data/portfolio_supplements.json", "data/portfolio_closures.json", "data/industry_study/industry_anbima_classification.csv.gz",
        "services/documentary_facts.py", "tabs/documentary_facts_view.py",
        "services/portfolio_ppt_materiality.py", "services/fund_return_matrix.py", "services/portfolio_return_distribution.py",
        "services/regulation_versions.py", "data/regulation_versions.json", "data/regulation_highlights.json",
    ))
    source_paths.update(root / "data/documentary_facts" / f"{f.cnpj}.json" for f in selected_portfolio.funds)
    for directory in ("data/regulatory_profiles", "data/regulatory_knowledge", "data/deep_dives"):
        source_paths.update(path for path in (root / directory).rglob("*") if path.is_file())
    # Os valores carregados são resumidos uma vez; as versões dos arquivos, a cada execução.
    values = (
        analysis.outputs, analysis.monitor_outputs, analysis.research_outputs,
        analysis.aggregate_bundle, analysis.scopes,
    )
    values_digest = session_memo(st.session_state, selected_portfolio.id).get(
        "download_values", tuple(SameObject(value) for value in values),
        lambda: download_context_signature(*values),
    )
    return download_context_signature(
        selected_portfolio, getattr(period, "cache_key", period.label),
        values_digest, analysis.load_errors,
        source_paths=tuple(source_paths),
    )


def _prepare_analytical_portfolio_xlsx(portfolio: PortfolioRecord) -> bytes:
    from services.fidc_analytical_slide import build_fidc_analytical_xlsx_bytes

    return build_fidc_analytical_xlsx_bytes(portfolio.funds, portfolio_name=portfolio.name, portfolio_mode=True)


def _portfolio_ppt_history(analysis: PortfolioAnalysisData):
    """Preserve the 12-month calculation buffer up to the displayed cutoff.

    The filtered dashboard may hold only three observations. Checking a
    trailing return needs the earlier quota balances and payments too.
    Conversely, a user can move the visual end date back within a loaded
    window. In that case both the return producer and CDI must end there.
    """
    outputs = analysis.outputs
    metadata = getattr(outputs, "metadata", None) or {}
    end = metadata.get("display_period_end")
    cutoff = date.fromisoformat(end) if end else None
    dashboards, updates = {}, {}
    evidence = getattr(outputs, "fund_return_evidence", {})
    for scope in analysis.scopes:
        if scope.kind != "fund":
            continue
        history = getattr(scope, "snapshot_dashboard", None)
        if history is None:
            history = getattr(scope, "dashboard", None)
        source = evidence.get(scope.cnpj)
        if source is not None and source.competencias:
            # Reuse the calculator's inputs even on a cache hit. A fresh IME
            # query could mix vintages or rebuild a large basket twice.
            history = replace(
                history, competencias=source.competencias,
                return_history_df=outputs.fund_return_history[scope.cnpj],
                quota_pl_history_df=source.quota_pl_history_df, event_history_df=source.event_history_df,
            )
        months = getattr(history, "competencias", ())
        if cutoff and months:
            available = [m for m in months if parse_competencia_label(m) <= cutoff]
            if available and len(available) < len(months):
                history = filter_dashboard_to_competencias(history, available, return_window_months=12)
                updates[scope.cnpj] = history
        dashboards[scope.cnpj] = history
    if updates:
        outputs = replace(outputs, fund_return_history={
            **outputs.fund_return_history, **{k: d.return_history_df for k, d in updates.items()}},
            fund_return_summary={**outputs.fund_return_summary, **{k: d.return_summary_df for k, d in updates.items()}})
    return outputs, dashboards


def _funds_with_monthly_data(outputs: Any) -> set[str]:
    """Only contributors to the displayed interval, including partial baskets."""
    frames = getattr(outputs, "fund_monthly", {}) or {}
    return {cnpj for cnpj, frame in frames.items() if frame is not None and not getattr(frame, "empty", False)}


def _portfolio_ppt_return_inputs(analysis: PortfolioAnalysisData) -> tuple[Any, str | None]:
    # Use the same contributors as the producer. Otherwise a correction
    # to the CDI can leave a prepared partial-basket PPT in session storage.
    output_cnpjs = _funds_with_monthly_data(analysis.outputs)
    try:
        outputs, _ = _portfolio_ppt_history(analysis)
        return credit_tab.resolve_fund_return_export_inputs(
            outputs=outputs, cnpjs=sorted(output_cnpjs),
        ), None
    except Exception as exc:  # noqa: BLE001 — Excel and the analysis remain usable.
        return None, f"{type(exc).__name__}: {exc}"


def _prepare_complete_portfolio_pptx(
    *, analysis: PortfolioAnalysisData, selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection, return_inputs: Any = None,
    return_inputs_error: str | None = None, include_conclusions: bool = False,
    table_placement: str = "appendix",
):
    """Compose the requested portfolio once, using the existing analytical results."""
    from services.documentary_facts import minimum_subordination, without_minimum
    from services.fidc_analytical_slide import build_slide_data
    from services.portfolio_data_quality import clean_dashboard, clean_for_presentation
    from services.portfolio_supplements import market_references, special_status
    from services.portfolio_supplement_ppt import supplement_pages
    from services.portfolio_ppt_export import build_portfolio_pptx_bytes
    from services.regulation_versions import comparison_notice, portfolio_regulation_status
    from services.on_demand_download import PreparedDownload

    regulation_status = portfolio_regulation_status(selected_portfolio.funds)
    dashboard_cnpjs = {scope.cnpj for scope in analysis.scopes if scope.kind == "fund"}
    fund_monthly = getattr(analysis.outputs, "fund_monthly", {}) or {}
    expected = {fund.cnpj for fund in selected_portfolio.funds}
    # A large basket almost always has a fund that fails to load. The monthly
    # base of the funds that did load is still shown, stating that the
    # consolidated sums only them; the aggregate IME needs every fund.
    with_data = _funds_with_monthly_data(analysis.outputs)
    # An empty frame may be present for a fund whose only reports precede
    # the selected interval. It is not a contributor to that interval.
    consistent = dashboard_cnpjs == expected == with_data and not analysis.load_errors
    quantitative = bool(with_data)
    warnings: list[str] = []
    calculation, history_dashboards = _portfolio_ppt_history(analysis)
    if quantitative and return_inputs_error is None and return_inputs is None:
        try:
            return_inputs = credit_tab.resolve_fund_return_export_inputs(
                outputs=calculation, cnpjs=sorted(with_data),
            )
        except Exception as exc:  # noqa: BLE001
            return_inputs_error = f"{type(exc).__name__}: {exc}"
    if return_inputs_error:
        warnings.append(f"CDI e remuneração de emissão: {return_inputs_error}")
    if not quantitative:
        warnings.append("Base mensal: fundos inconsistentes entre as fontes carregadas. Ausências não são zero.")
    elif not consistent:
        total = len(selected_portfolio.funds)
        if len(with_data) < total:
            warnings.append(
                f"Base mensal de FIDC com {len(with_data)} de {total} fundos em pelo menos uma competência. "
                "Ausências não são zero."
            )
        warnings.append(
            f"Informe mensal agregado não exibido: {total - len(dashboard_cnpjs)} de {total} fundos sem informe carregado."
            if len(dashboard_cnpjs) < total else "Informe mensal agregado indisponível para o conjunto completo no período exibido."
        )
    try:
        end = getattr(period, "end_month", None)
        analytical_data = (build_slide_data(selected_portfolio.funds, through=end)
                           if isinstance(end, date) else build_slide_data(selected_portfolio.funds))
    except Exception as exc:  # noqa: BLE001
        analytical_data = ()
        warnings.append(f"Estrutura, emissões e RDB: {exc}")
    try:
        documentary_manifest, documentary_pages = _documentary_portfolio_content(
            selected_portfolio,
            reference_competence=getattr(analysis.reference_context, "common_position", None),
            dashboards={
                scope.cnpj: scope.snapshot_dashboard if scope.snapshot_dashboard is not None else scope.dashboard
                for scope in analysis.scopes if scope.kind == "fund"
            },
            fund_monthly=fund_monthly if quantitative else None,
        )
        # A current individual reading is sufficient for the single-fund
        # sheet. It cannot replace a missing comparison across several funds.
        has_individual_reading = len(regulation_status) == 1 and bool(regulation_status[0].highlights)
        if not documentary_pages and not has_individual_reading:
            notice = comparison_notice(regulation_status) if len(regulation_status) == len(selected_portfolio.funds) else ""
            warnings.append(notice or "Curadoria documental: pacote comparativo não localizado para esta cesta.")
    except Exception as exc:  # noqa: BLE001
        documentary_manifest, documentary_pages = None, ()
        warnings.append(f"Curadoria documental: {exc}")
    bundle = analysis.aggregate_bundle
    dashboard = getattr(bundle, "dashboard", None) if consistent else None
    # Aggregating one fund loses its administrator, manager and custodian.
    if consistent and len(selected_portfolio.funds) == 1:
        scope = next((scope for scope in analysis.scopes if scope.kind == "fund"), None)
        if getattr(scope, "dashboard", None) is not None:
            dashboard = scope.dashboard
    context = analysis.reference_context or build_portfolio_presentation_context(
        analysis=analysis, portfolio=selected_portfolio, period=period,
    )
    monthly_cdi, spreads = return_inputs or (None, None)
    # Filed values that contradict the fund's own report become N/D in the
    # deck only; the page and the spreadsheets keep what was filed.
    outputs, monitor_outputs, research_outputs, data_issues = analysis.outputs, analysis.monitor_outputs, analysis.research_outputs, ()
    if quantitative:
        outputs, monitor_outputs, data_issues = clean_for_presentation(
            calculation, monitor_outputs, history_dashboards,
        )
        if any(issue.kind in {"faixas", "saldo", "prazos", "carteira"} for issue in data_issues):
            if len(selected_portfolio.funds) == 1:
                filed, cleaned = (next(iter((getattr(source, "fund_monitor", None) or {}).values()), pd.DataFrame())
                                  for source in (analysis.monitor_outputs, monitor_outputs))
            else:
                filed, cleaned = (getattr(source, "consolidated_monitor", pd.DataFrame())
                                  for source in (analysis.monitor_outputs, monitor_outputs))
            dashboard = clean_dashboard(dashboard, filed, cleaned)
            research_outputs = build_meli_research_outputs(monitor_outputs)
    payload = build_portfolio_pptx_bytes(
        portfolio_name=selected_portfolio.name, funds=selected_portfolio.funds,
        outputs=outputs if quantitative else None,
        monitor_outputs=monitor_outputs if quantitative else None,
        research_outputs=research_outputs if quantitative else None,
        dashboard=dashboard, analytical_data=analytical_data,
        documentary_pages=documentary_pages, documentary_manifest=documentary_manifest,
        requested_period_label=period.label,
        monthly_cdi_rates_by_fund=monthly_cdi, benchmark_spreads_by_fund=spreads,
        presentation_context=context, export_warnings=tuple(warnings),
        include_conclusions=include_conclusions, table_placement=table_placement,
        data_issues=data_issues, regulation_status=regulation_status,
        registration_notice=special_status(selected_portfolio.funds[0].cnpj) if len(selected_portfolio.funds) == 1 else "",
        supplementary=supplement_pages(selected_portfolio, period),
        market=market_references(selected_portfolio.funds, period),
        subordination_minimums={fund.cnpj: minimum_subordination(fund.cnpj) or without_minimum(fund.cnpj) for fund in selected_portfolio.funds},
    )
    return PreparedDownload(data=payload, warnings=tuple(warnings))


def _render_legacy_portfolio_download(
    *,
    analysis: PortfolioAnalysisData,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> None:
    from services.fundonet_ppt_export import build_dashboard_pptx_bytes
    from services.fidc_analytical_slide import (
        build_fidc_analytical_pptx_bytes,
        build_fidc_analytical_xlsx_bytes,
    )
    from services.pptx_merge import merge_pptx_bytes
    from services.somatorio_fidcs_ppt_export import build_somatorio_fidcs_pptx_bytes

    if analysis.monitor_outputs is None or analysis.research_outputs is None:
        st.warning("Os dados avançados ainda não estão prontos para a exportação completa.")
        return

    dashboard_cnpjs = {scope.cnpj for scope in analysis.scopes if scope.kind == "fund"}
    output_cnpjs = set(getattr(analysis.outputs, "fund_monthly", {}) or {})
    ppt_scope_consistent = dashboard_cnpjs == output_cnpjs and not analysis.load_errors
    decks: list[bytes] = []
    export_warnings: list[str] = []
    if analysis.aggregate_bundle is not None and ppt_scope_consistent:
        try:
            decks.append(
                build_dashboard_pptx_bytes(
                    analysis.aggregate_bundle.dashboard,
                    requested_period_label=period.label,
                )
            )
        except Exception as exc:  # noqa: BLE001
            export_warnings.append(f"Visão Fundos.NET: {exc}")
    if ppt_scope_consistent:
        try:
            monthly_cdi_rates_by_fund, benchmark_spreads_by_fund = (
                credit_tab.resolve_fund_return_export_inputs(
                    outputs=analysis.outputs,
                    cnpjs=sorted(output_cnpjs),
                )
            )
            decks.append(
                build_somatorio_fidcs_pptx_bytes(
                    outputs=analysis.outputs,
                    monitor_outputs=analysis.monitor_outputs,
                    research_outputs=analysis.research_outputs,
                    monthly_cdi_rates_by_fund=monthly_cdi_rates_by_fund,
                    benchmark_spreads_by_fund=benchmark_spreads_by_fund,
                )
            )
        except Exception as exc:  # noqa: BLE001
            export_warnings.append(f"Base analítica: {exc}")
    try:
        decks.append(
            build_fidc_analytical_pptx_bytes(
                selected_portfolio.funds,
                portfolio_name=selected_portfolio.name,
            )
        )
        analytical_xlsx_bytes = build_fidc_analytical_xlsx_bytes(
            selected_portfolio.funds,
            portfolio_name=selected_portfolio.name,
        )
    except Exception as exc:  # noqa: BLE001
        analytical_xlsx_bytes = None
        export_warnings.append(f"Estrutura, emissões e RDB: {exc}")

    try:
        documentary_deck = _build_documentary_portfolio_deck(selected_portfolio)
        if documentary_deck is not None:
            decks.append(documentary_deck)
    except Exception as exc:  # noqa: BLE001
        export_warnings.append(f"Curadoria documental: {exc}")

    file_token = _safe_file_token(selected_portfolio.name)
    if decks:
        try:
            pptx_bytes = decks[0] if len(decks) == 1 else merge_pptx_bytes(decks[0], *decks[1:])
        except Exception as exc:  # noqa: BLE001
            export_warnings.append(f"Concatenação dos decks: {exc}")
        else:
            st.download_button(
                "Exportar apresentação completa da carteira (PPTX)",
                data=pptx_bytes,
                file_name=f"carteira_completa_{file_token}.pptx",
                mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                key=f"portfolio_unified_pptx::{selected_portfolio.id}",
                type="primary",
                use_container_width=True,
                help="Slides comparativos da carteira e da curadoria documental disponível, com tabelas editáveis e fontes nas notas.",
            )
    elif not ppt_scope_consistent:
        st.warning("O PPT completo será habilitado quando todos os fundos estiverem consistentes nas duas fontes.")
    else:
        st.warning("A apresentação completa não pôde ser gerada nesta execução.")

    with st.expander("Downloads de dados editáveis", expanded=False):
        snapshot_bytes = build_consolidated_snapshot_excel_bytes(analysis.outputs)
        full_excel_bytes = build_full_variable_excel_export_bytes(
            analysis.outputs,
            monitor_outputs=analysis.monitor_outputs,
        )
        csv_zip_bytes = build_full_variable_csv_zip_bytes(analysis.outputs)
        st.download_button(
            "Resumo exibido (Excel)",
            data=snapshot_bytes,
            file_name=f"carteira_resumo_{file_token}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"portfolio_snapshot_excel::{selected_portfolio.id}",
            use_container_width=True,
        )
        st.download_button(
            "Base completa e rentabilidade por série (Excel)",
            data=full_excel_bytes,
            file_name=f"carteira_base_completa_{file_token}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"portfolio_full_excel::{selected_portfolio.id}",
            use_container_width=True,
        )
        st.download_button(
            "Base completa (CSV)",
            data=csv_zip_bytes,
            file_name=f"carteira_base_completa_{file_token}.zip",
            mime="application/zip",
            key=f"portfolio_full_csv::{selected_portfolio.id}",
            use_container_width=True,
        )
        if analytical_xlsx_bytes is not None:
            st.download_button(
                "Estrutura, emissões e RDB (Excel auditável)",
                data=analytical_xlsx_bytes,
                file_name=f"carteira_estrutura_emissoes_rdb_{file_token}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key=f"portfolio_analytical_excel::{selected_portfolio.id}",
                use_container_width=True,
            )
        for warning in export_warnings:
            st.caption(f"Parte não incluída no PPT: {warning}")


def _documentary_portfolio_content(portfolio: PortfolioRecord, *, reference_competence=None, dashboards=None, fund_monthly=None):
    """Reviewed per-fund facts when the whole basket is approved; legacy package otherwise.

    ``fund_monthly`` brings the observed positions to the month of the deck."""
    _ = reference_competence, dashboards
    from services.documentary_facts import build_view, monthly_positions, portfolio_ready
    if portfolio_ready(portfolio):
        from tabs.documentary_facts_view import facts_comparison_content
        if fund_monthly:
            manifest, pages = facts_comparison_content(portfolio, build_view(portfolio, monthly_positions(fund_monthly)))
        else:
            manifest, pages = facts_comparison_content(portfolio)
        return manifest, tuple(pages)

    from services.deep_dive_store import deep_dive_portfolio_match_rank, list_deep_dives
    from services.document_curation_comparison import build_document_comparison_pages

    signature = portfolio_basket_signature(portfolio.funds)
    matches = [manifest for manifest in list_deep_dives()
               if deep_dive_portfolio_match_rank(manifest, portfolio.id, signature) > 0]
    if not matches:
        return None, ()
    manifest = max(matches, key=lambda item: (
        deep_dive_portfolio_match_rank(item, portfolio.id, signature), item.generated_at or "",
    ))
    return manifest, tuple(build_document_comparison_pages(manifest))


def _build_documentary_portfolio_deck(portfolio: PortfolioRecord, *, portfolio_mode: bool = False) -> bytes | None:
    from services.deep_dive_ppt_export import build_document_comparison_pptx_bytes

    manifest, pages = _documentary_portfolio_content(portfolio)
    if not pages:
        return None
    if manifest.deep_dive_id.startswith(("documentary_diligence_", "documentary_facts_")):
        return build_document_comparison_pptx_bytes(manifest, pages, portfolio_mode=True, compact=False)
    return (build_document_comparison_pptx_bytes(manifest, pages, portfolio_mode=True, compact=True)
            if portfolio_mode else build_document_comparison_pptx_bytes(manifest, pages))


def _safe_file_token(value: object) -> str:
    return "".join(ch if ch.isalnum() else "_" for ch in str(value or "").strip().lower()).strip("_") or "carteira"


def _render_scope_selector(
    *,
    scopes: tuple[PortfolioAnalysisScope, ...],
    portfolio_id: str,
) -> tuple[PortfolioAnalysisScope, ...]:
    if len(scopes) <= 1:
        return scopes

    show_all = st.toggle(
        "Mostrar consolidado e todos os fundos",
        value=True,
        key=f"portfolio_analysis_show_all::{portfolio_id}",
        help="Desative para escolher somente os escopos que deseja consultar.",
    )
    if show_all:
        return scopes

    values = [scope.value for scope in scopes]
    labels = {
        scope.value: (
            "Consolidado da carteira"
            if scope.kind == "consolidated"
            else f"{scope.label} · CNPJ {scope.cnpj}"
        )
        for scope in scopes
    }
    key = f"portfolio_analysis_scopes::{portfolio_id}"
    current = [value for value in st.session_state.get(key, values) if value in values]
    if not current:
        current = values
    st.session_state[key] = current
    selected_values = st.multiselect(
        "Escopos exibidos",
        options=values,
        key=key,
        format_func=lambda value: labels.get(value, str(value)),
        placeholder="Selecione o consolidado e/ou fundos individuais",
    )
    selected = set(selected_values)
    return tuple(scope for scope in scopes if scope.value in selected)


def _render_active_portfolio_scope(scopes: tuple[PortfolioAnalysisScope, ...], portfolio_id: str) -> PortfolioAnalysisScope:
    if len(scopes) == 1:
        st.session_state[f"portfolio_active_scope::{portfolio_id}"] = scopes[0].value
        return scopes[0]
    options = [scope.value for scope in scopes]
    labels = _structure_scope_labels(scopes)
    key = f"portfolio_active_scope::{portfolio_id}"
    if st.session_state.get(key) not in options:
        st.session_state[key] = options[0]
    selected = st.selectbox(
        "Escopo", options=options, key=key,
        format_func=lambda value: labels[value],
        help="Escopo dos indicadores. Documentos e downloads conservam a carteira completa.",
    )
    return next(scope for scope in scopes if scope.value == selected)


def _render_stateful_tabs(labels: tuple[str, ...], *, key: str):
    """Keep the active label through reruns and temporarily hidden navigation."""
    selection_key = f"{key}::selection"
    selected = st.session_state.get(key, st.session_state.get(selection_key))
    if selected not in labels:
        selected = labels[0]
    # A separate, non-widget value survives Streamlit's widget cleanup when
    # the analyst leaves this page or the scope selector removes a tab.
    if st.session_state.get(key) != selected:
        st.session_state[key] = selected
    containers = st.tabs(labels, key=key, on_change="rerun")
    st.session_state[selection_key] = st.session_state[key]
    return containers


def _render_portfolio_view_tabs(selected_portfolio: PortfolioRecord):
    key = f"portfolio_analysis_view::{selected_portfolio.id}"
    for state_key in (key, f"{key}::selection"):
        if st.session_state.get(state_key) == SECTION_DEEP_DIVE:
            st.session_state[state_key] = "Documentos"
    return _render_stateful_tabs(
        PORTFOLIO_VIEW_TABS,
        key=key,
    )


def _structure_scope_labels(scopes: tuple[PortfolioAnalysisScope, ...]) -> dict[str, str]:
    """Disambiguate repeated short names using the complete, unfiltered basket."""
    counts = Counter(scope.label for scope in scopes)
    return {
        scope.value: (
            f"{scope.label} · {scope.cnpj or scope.value}"
            if counts[scope.label] > 1 else scope.label
        )
        for scope in scopes
    }


def _render_scoped_views(
    selected_scopes: tuple[PortfolioAnalysisScope, ...],
    renderer: Callable[[PortfolioAnalysisScope], None],
    *,
    key: str | None = None,
    labels_by_value: dict[str, str] | None = None,
) -> None:
    labels = tuple(
        labels_by_value.get(scope.value, scope.label) if labels_by_value is not None else scope.label
        for scope in selected_scopes
    )
    if len(selected_scopes) == 1:
        if key is not None:
            # No tab widget is needed, but remember the remaining valid scope.
            st.session_state[f"{key}::selection"] = labels[0]
        renderer(selected_scopes[0])
        return
    scope_tabs = _render_stateful_tabs(labels, key=key) if key is not None else st.tabs(list(labels))
    for scope_tab, scope in zip(scope_tabs, selected_scopes, strict=False):
        with scope_tab:
            renderer(scope)


def _render_scope_header(
    scope: PortfolioAnalysisScope, *, structure_pilot: bool = False,
    common_position: str | None = None, show_label: bool = True,
) -> None:
    position = scope.position_competence or getattr(scope.dashboard, "latest_competencia", "N/D")
    detail = (
        f"Posição {'comum ' if scope.kind == 'consolidated' else ''}{position}"
        if common_position is None or position != common_position else ""
    )
    identity = ""
    if scope.kind == "fund":
        info = getattr(scope.dashboard, "fund_info", {}) or {}
        legal_name = next((value for value in (info.get("nome_fundo"), info.get("nome_classe"), info.get("denominacao"), scope.label) if value and str(value).strip() not in {"N/D", "-"}), scope.label)
        identity = (
            "<details class='portfolio-scope-identity'><summary aria-label='Identificação do fundo'><span aria-hidden='true'>i</span></summary>"
            f"<div>{escape(str(legal_name))}<br>CNPJ {escape(scope.cnpj)}</div></details>"
        )
    if not (identity or detail or show_label):
        return
    st.markdown(
        f"""
<div class="portfolio-scope-current">
  <span>{escape(detail)}</span>
  {f'<strong>{escape(short_fund_name(scope.label))}</strong>' if show_label else ''}{identity}
</div>
""",
        unsafe_allow_html=True,
    )


def _base_scope_lookup(
    *,
    analysis: PortfolioAnalysisData,
    selected_portfolio: PortfolioRecord,
) -> dict[str, Any]:
    return {
        option.value: option
        for option in somatorio_tab._build_base_scope_options(
            display_outputs=analysis.outputs,
            selected_portfolio=selected_portfolio,
        )
    }


def _scope_monitor(analysis: PortfolioAnalysisData, scope: PortfolioAnalysisScope) -> pd.DataFrame:
    if analysis.monitor_outputs is None:
        return pd.DataFrame()
    if scope.kind == "consolidated":
        return analysis.monitor_outputs.consolidated_monitor
    return analysis.monitor_outputs.fund_monitor.get(scope.cnpj, pd.DataFrame())


def _scope_cohorts(analysis: PortfolioAnalysisData, scope: PortfolioAnalysisScope) -> pd.DataFrame:
    if analysis.monitor_outputs is None:
        return pd.DataFrame()
    if scope.kind == "consolidated":
        return analysis.monitor_outputs.consolidated_cohorts
    return analysis.monitor_outputs.fund_cohorts.get(scope.cnpj, pd.DataFrame())


def _render_structure_tab(
    *,
    analysis: PortfolioAnalysisData,
    selected_scopes: tuple[PortfolioAnalysisScope, ...],
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
    comparison_scopes: tuple[PortfolioAnalysisScope, ...] | None = None,
) -> None:
    # Retain the component key and widget identities across existing sessions.
    with st.container(key="portfolio_structure_pilot"):
        cockpit_cnpjs = None
        compared = selected_scopes if comparison_scopes is None else comparison_scopes
        if not any(scope.kind == "consolidated" for scope in compared):
            cockpit_cnpjs = {scope.cnpj for scope in compared if scope.kind == "fund"}
        context_items = ()
        if len(getattr(selected_portfolio, "funds", ())) > 1:
            comparison = st.expander(
                "Comparar fundos", expanded=False, key=f"portfolio_compare::{selected_portfolio.id}",
                on_change="rerun",
            )
            with comparison:
                if getattr(comparison, "open", True):
                    monitoring_tab.render_portfolio_cockpit_snapshot(
                        period=period, selected_portfolio=selected_portfolio,
                        selected_cnpjs=cockpit_cnpjs, context_items=context_items,
                        portfolio_mode=True,
                    )
        base_scope_by_value = _base_scope_lookup(
            analysis=analysis,
            selected_portfolio=selected_portfolio,
        )

        def render_scope(scope: PortfolioAnalysisScope) -> None:
            ime_tab._render_financial_snapshot_cards(
                scope.snapshot_dashboard or scope.dashboard, interactive_help=True, portfolio_mode=True,
                slot_key=scope.value,
            )
            ime_tab._render_structural_risk_section(
                scope.dashboard,
                slot_key=f"portfolio_structure::{selected_portfolio.id}::{scope.value}",
                show_return_section=False,
                responsive_labels=True,
                portfolio_mode=True,
            )
            base_scope = base_scope_by_value.get(scope.value)
            st.markdown("#### Séries mensais")
            if base_scope is None:
                st.caption("Séries mensais N/D para este escopo.")
            else:
                st.markdown(
                    somatorio_tab._render_wide_table_html(
                        somatorio_tab._display_wide_table(base_scope.wide_df, compact=True),
                        accessible=True, portfolio_mode=True,
                    ),
                    unsafe_allow_html=True,
                )

        _render_scoped_views(
            selected_scopes, render_scope,
            key=f"portfolio_structure_scope::{selected_portfolio.id}",
            labels_by_value=_structure_scope_labels(analysis.scopes),
        )
        if analysis.dashboard_errors:
            with st.expander("Fundos não incluídos por falha no dashboard base", expanded=False):
                for cnpj, message in analysis.dashboard_errors.items():
                    st.caption(f"{cnpj} — {message}")


def _render_credit_term_tab(
    *,
    analysis: PortfolioAnalysisData,
    selected_scopes: tuple[PortfolioAnalysisScope, ...],
    selected_portfolio: PortfolioRecord,
    comparison_scopes: tuple[PortfolioAnalysisScope, ...] | None = None,
) -> None:
    def render_scope(scope: PortfolioAnalysisScope) -> None:
        ime_tab._render_liquidity_risk_section(
            scope.dashboard,
            show_duration_history_chart=True, portfolio_mode=True,
        )
        monitor = _scope_monitor(analysis, scope)
        if monitor.empty:
            st.caption("Histórico de carteira bruta ex-360 indisponível para este escopo.")
            return
        credit_tab._chart_title(
            "Carteira ex-360",
            credit_tab.PORTFOLIO_GROWTH_NOTES,
            interactive_help=True,
        )
        from services.meli_credit_monitor_visuals import _chart_base
        from services.portfolio_chart_display import render_portfolio_series
        render_portfolio_series(
            monitor, columns=("carteira_ex360", "carteira_ex360_yoy_pct"),
            title="Carteira ex-360 e YoY", chart_factory=lambda frame: portfolio_growth_chart(frame, portfolio_mode=True),
            comparable_frame=_chart_base(monitor),
            absence_reason="Nenhuma observação na base comparável exigida; cortes e lacunas estão na auditoria.",
        )
        from services.portfolio_presentation_state import classify_component
        if classify_component(_chart_base(monitor), ("carteira_ex360_yoy_pct",)).status == "absent":
            st.caption("YoY N/D · sem base anual comparável no período.")

    _render_scoped_views(selected_scopes, render_scope)

    compared = selected_scopes if comparison_scopes is None else comparison_scopes
    selected_fund_cnpjs = {scope.cnpj for scope in compared if scope.kind == "fund" and scope.cnpj}
    comparison_funds = {
        cnpj: monitor
        for cnpj, monitor in (analysis.monitor_outputs.fund_monitor if analysis.monitor_outputs else {}).items()
        if cnpj in selected_fund_cnpjs
    }
    if len(comparison_funds) > 1:
        st.markdown("#### Prazo médio por fundo")
        include_consolidated = any(scope.kind == "consolidated" for scope in compared)
        st.caption(
            "Uma linha por fundo selecionado"
            + (" e a linha do consolidado integral da carteira." if include_consolidated else ".")
        )
        st.altair_chart(
            duration_chart(
                analysis.monitor_outputs.consolidated_monitor if include_consolidated else pd.DataFrame(),
                comparison_funds,
                portfolio_mode=True,
            ),
            use_container_width=True,
        )


def _render_delinquency_tab(
    *,
    analysis: PortfolioAnalysisData,
    selected_scopes: tuple[PortfolioAnalysisScope, ...],
    selected_portfolio: PortfolioRecord,
) -> None:
    def render_scope(scope: PortfolioAnalysisScope) -> None:
        ime_tab._render_credit_risk_section(scope.dashboard, portfolio_mode=True)
        monitor = _scope_monitor(analysis, scope)
        if monitor.empty:
            st.caption("Monitor de inadimplência indisponível para este escopo.")
            return

        credit_tab._chart_title("NPL ex-360 por severidade", credit_tab.NPL_SEVERITY_NOTES, interactive_help=True)
        from services.meli_credit_monitor_visuals import _chart_base
        from services.portfolio_chart_display import render_portfolio_series
        comparable = _chart_base(monitor)
        render_portfolio_series(
            monitor, columns=("npl_1_90_pct", "npl_91_360_pct"), title="NPL por severidade",
            chart_factory=lambda frame: npl_severity_chart(frame, portfolio_mode=True), comparable_frame=comparable,
            absence_reason="Nenhuma observação na base comparável exigida; consulte a auditoria.",
        )
        credit_tab._chart_title("Migração", credit_tab.ROLL_RATES_NOTES, interactive_help=True)
        render_portfolio_series(
            monitor, columns=("roll_61_90_m3_pct", "roll_91_120_m4_pct", "roll_121_150_m5_pct", "roll_151_180_m6_pct"),
            title="Migração", chart_factory=lambda frame: roll_rates_chart(frame, portfolio_mode=True), comparable_frame=comparable,
            absence_reason="Bases defasadas ou competências comparáveis indisponíveis nesta janela.",
        )

        research_key = (
            "consolidado::"
            if scope.kind == "consolidated"
            else credit_tab._research_scope_key("fundo", scope.cnpj)
        )
        roll_df = credit_tab._filter_research_scope(
            getattr(analysis.research_outputs, "roll_seasonality", pd.DataFrame()),
            research_key,
        )
        if not roll_df.empty:
            credit_tab._render_research_roll_charts(
                roll_df,
                key=f"portfolio_delinquency_roll::{selected_portfolio.id}::{scope.value}",
                interactive_help=True,
                portfolio_mode=True,
            )

        credit_tab._chart_title("Safras", credit_tab._cohort_notes(), interactive_help=True)
        cohorts = _scope_cohorts(analysis, scope)
        comparable_cohorts = cohorts
        if not cohorts.empty:
            # Match the existing chart's eight most recent cohorts for presence only.
            dated = cohorts.assign(cohort_dt=pd.to_datetime(cohorts["cohort_dt"], errors="coerce"))
            recent = dated[["cohort", "cohort_dt"]].drop_duplicates().sort_values("cohort_dt").tail(8)["cohort"]
            comparable_cohorts = cohorts[cohorts["cohort"].isin(recent)]
        render_portfolio_series(
            cohorts, columns=("valor_pct",), title="Safras",
            chart_factory=lambda frame: cohort_chart(frame, portfolio_mode=True), comparable_frame=comparable_cohorts,
            absence_reason="Safras sem observação nesta janela.",
        )

    _render_scoped_views(selected_scopes, render_scope)


def _render_returns_tab(
    *,
    analysis: PortfolioAnalysisData,
    selected_scopes: tuple[PortfolioAnalysisScope, ...],
    selected_portfolio: PortfolioRecord,
) -> None:
    fund_monthly = getattr(analysis.outputs, "fund_monthly", {}) or {}
    available_cnpjs = list(fund_monthly)
    selected_cnpjs = [
        scope.cnpj
        for scope in selected_scopes
        if scope.kind == "fund" and scope.cnpj in fund_monthly
    ]
    fund_options = selected_cnpjs or available_cnpjs
    if not fund_options:
        st.info("Sem fundos individuais carregados para a rentabilidade por série.")
        return

    labels = {cnpj: short_fund_name(somatorio_tab._fund_name_from_frame(fund_monthly[cnpj], fallback=cnpj), max_length=48) for cnpj in fund_options}
    counts = Counter(labels.values())
    labels = {cnpj: f"{name} · {cnpj}" if counts[name] > 1 else name for cnpj, name in labels.items()}
    fund_key = f"portfolio_returns_fund::{selected_portfolio.id}"
    if st.session_state.get(fund_key) not in fund_options:
        st.session_state[fund_key] = fund_options[0]
    if len(fund_options) == 1:
        selected_cnpj = fund_options[0]
    else:
        selected_cnpj = st.selectbox(
            "Fundo da rentabilidade", options=fund_options, key=fund_key,
            format_func=lambda value: labels.get(value, str(value)),
            help="Rentabilidade por série, sem média entre CNPJs diferentes.",
        )
    selected_scope = next(
        (scope for scope in analysis.scopes if scope.kind == "fund" and scope.cnpj == selected_cnpj),
        None,
    )
    monitor = (
        analysis.monitor_outputs.fund_monitor.get(selected_cnpj, pd.DataFrame())
        if analysis.monitor_outputs is not None
        else pd.DataFrame()
    )
    active_scope = selected_scopes[0]
    if selected_scope is not None and selected_scope.value != active_scope.value:
        _render_scope_header(selected_scope, show_label=len(fund_options) == 1)
        if active_scope.kind == "fund":
            st.caption("Sem rentabilidade por série para o fundo selecionado. Exibindo o fundo identificado acima.")
    elif selected_scope is None:
        st.markdown(f"**{escape(labels[selected_cnpj])}**")

    credit_tab._render_fund_return_table(outputs=analysis.outputs, cnpj=selected_cnpj, compact=True, portfolio_mode=True)
    if selected_scope is not None:
        class_key = f"return_labels_portfolio_returns::{selected_portfolio.id}::{selected_cnpj}"
        if class_key in st.session_state:
            allowed_classes = set(ime_tab._return_ordered_labels(selected_scope.dashboard))
            st.session_state[class_key] = [value for value in st.session_state[class_key] if value in allowed_classes]
        ime_tab._render_quota_return_section(
            selected_scope.dashboard,
            slot_key=f"portfolio_returns::{selected_portfolio.id}::{selected_cnpj}",
            return_months=12,
            show_table=False,
            selector_label="Classes no histórico acumulado base 100",
            portfolio_mode=True,
        )

def _render_section(
    *,
    section: str,
    selected_portfolio: PortfolioRecord,
    period: ImePeriodSelection,
) -> None:
    if section == SECTION_AGING:
        carteira_tab.render_portfolio_aging_analysis(
            selected_portfolio=selected_portfolio,
            period=period,
            section_mode="stacked",
        )
        return

    if section == SECTION_RETURNS:
        somatorio_tab.render_tab_somatorio_fidcs(
            period=period,
            selected_portfolio=selected_portfolio,
            show_portfolio_controls=False,
            use_tabs=False,
            show_guide=False,
        )
        return

    if section == SECTION_MONITORING:
        monitoring_tab.render_tab_fidc_monitoring(
            period=period,
            selected_portfolio=selected_portfolio,
            show_portfolio_selector=False,
            use_tabs=False,
        )
        return

    if section == SECTION_DEEP_DIVE:
        deep_dive_tab.render_tab_deep_dive(
            selected_portfolio=selected_portfolio,
            show_portfolio_selector=False,
            show_curation_tools=False,
            compact=True,
        )

def _format_section_option(section: str) -> str:
    block = _BLOCK_BY_ID.get(section)
    if block is None:
        return section
    return block.title


def _resolve_workflow_sections(selected_sections: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    resolved: list[str] = []
    for section in selected_sections:
        if section not in _BLOCK_BY_ID:
            continue
        for dependency in _SECTION_DEPENDENCIES.get(section, ()):
            if dependency not in resolved:
                resolved.append(dependency)
        if section not in resolved:
            resolved.append(section)
    return tuple(sorted(resolved, key=lambda section: _BLOCK_BY_ID[section].position))


def _sections_grouped_for_render(selected_sections: tuple[str, ...]) -> tuple[tuple[str, tuple[str, ...]], ...]:
    groups: list[tuple[str, tuple[str, ...]]] = []
    selected_lookup = set(selected_sections)
    for group_name in _GROUP_ORDER:
        group_sections = tuple(
            block.section_id
            for block in _BLOCKS
            if block.group == group_name and block.section_id in selected_lookup
        )
        if group_sections:
            groups.append((group_name, group_sections))
    return tuple(groups)
