"""Complementary data for registered classes without a current FIDC report."""
from __future__ import annotations

import pandas as pd
import streamlit as st

from services.identifier_utils import format_cnpj
from services.on_demand_download import render_native_deferred_download
from services.portfolio_supplements import (
    AGING, CVM_REGISTER, closed_before_operation, fiagro_history, fiagro_positions, register_entry, special_status,
)


def _balances(history):
    from services.portfolio_supplement_ppt import _AGE_LABELS, _BALANCES

    rows = []
    for point in history:
        row = {"Competência": point["month"].strftime("%m/%Y"), "Cotistas": point["investors"]}
        for field, label in (*_BALANCES.items(), *zip(AGING, _AGE_LABELS, strict=True)):
            row[label + " (R$)"] = point["amounts"][field]
        row.update({"Vencidos (%)": point["late_pct"], "> 90d (%)": point["over90_pct"],
                    "Versão": point["version"], "Entrega": point["delivered"], "Fonte": point["url"]})
        rows.append(row)
    return pd.DataFrame(rows)


def _history(history, frame):
    from services.portfolio_ppt_content import _month
    from services.portfolio_ppt_export import format_cell
    import plotly.graph_objects as go

    last = history[-1]
    st.caption(f"FIAGRO · classe · {_month(history[0]['month'])}–{_month(last['month'])} · "
               f"informe v{last['version']} entregue em {pd.Timestamp(last['delivered']):%d/%m/%Y}")
    for column, (label, value, fmt) in zip(st.columns(3), (
        ("PL", last["amounts"]["Patrimonio_Liquido"], "money:2"),
        ("Vencidos / ativos por prazo", last["late_pct"], "percent:2"),
        ("Acima de 90 dias / ativos por prazo", last["over90_pct"], "percent:2"),
    )):
        column.metric(label, format_cell(value, fmt).replace(" mm", " MM"))
    if len(history) > 1:
        left, right = st.columns(2)
        timeline = pd.date_range(history[0]["month"], history[-1]["month"], freq="MS")
        by_date = {p["month"]: p for p in history}
        labels = [_month(d) for d in timeline]
        for col, title, fields in (
            (left, "Patrimônio líquido · R$ MM", (("PL", "Patrimonio_Liquido", "#000512"),)),
            (right, "Ativos vencidos · % dos ativos por prazo",
             (("Total", "late_pct", "#000512"), ("> 90 dias", "over90_pct", "#FF5500"))),
        ):
            series = go.Figure()
            for name, field, color in fields:
                points = [by_date.get(d.date(), {}) for d in timeline]
                values = ([float(p["amounts"][field]) / 1e6 if p and p["amounts"][field] is not None else None for p in points]
                          if name == "PL" else [p.get(field) for p in points])
                if any(v is not None for v in values):
                    series.add_scatter(name=name, x=labels, y=values, mode="lines+markers", connectgaps=False,
                                       line={"color": color, "width": 2}, marker={"size": 5},
                                       hovertemplate="%{x} · %{y:,.2f}<extra>%{fullData.name}</extra>")
            if not series.data:
                continue
            col.markdown(f"**{title}**")
            series.update_layout(height=270, margin=dict(l=46, r=22, t=12, b=48), separators=",.",
                                 showlegend=len(fields) > 1, legend=dict(orientation="h", y=-.28),
                                 xaxis=dict(nticks=7, automargin=True, showgrid=False),
                                 yaxis=dict(gridcolor="#E6E6E6", rangemode="tozero", automargin=True),
                                 paper_bgcolor="white", plot_bgcolor="white", font=dict(color="#262626"))
            col.plotly_chart(series, theme=None, config={"displayModeBar": False}, width="stretch")
    st.caption("A base inclui os ativos com prazo de vencimento informado. As faixas acima de 90 dias incluem os saldos acima de 360 dias.")
    if any(not p["valid_aging"] for p in history):
        st.caption("As faixas negativas ou ausentes impedem o cálculo acima de 90 dias nas competências afetadas.")
    st.dataframe(frame.iloc[::-1], hide_index=True, width="stretch",
                 column_config={"Fonte": st.column_config.LinkColumn("Fonte", display_text="CVM")})
    st.caption(f"Fonte: [CVM · informe mensal de FIAGRO]({last['url']}) · dados da classe.")


def render_other_reports(portfolio, period):
    """Same requested period as the appendix, outside the visual FIDC window."""
    from services.fund_name_display import short_fund_name
    from services.portfolio_ppt_content import _month

    positions = fiagro_positions(portfolio, period)
    if not positions:
        return
    names = {f.cnpj: short_fund_name(f.display_name) for f in portfolio.funds}
    label = ("Histórico de FIAGRO" if len(positions) == 1 else f"FIAGRO · {len(positions)} classes")
    label += " · fora dos totais de FIDC"
    with st.expander(label):
        st.caption(f"Período solicitado de {period.label}. O filtro visual de FIDC não altera os informes de FIAGRO.")
        key = next(iter(positions))
        if len(positions) > 1:
            key = st.selectbox("Classe de FIAGRO", sorted(positions, key=names.get),
                               key=f"agro_position::{portfolio.id}",
                               format_func=lambda k: f"{names[k]} · {format_cnpj(k)}")
        else:
            st.caption(f"{names[key]} · {format_cnpj(key)}")
        history = positions[key]
        if history[-1]["month"] < period.end_month:
            st.caption(f"Último informe de FIAGRO disponível em {_month(history[-1]['month'])}.")
        _history(history, _balances(history))


def render_supplement(portfolio, period, kind, *, export_slot=None, partial=""):
    from services.portfolio_supplement_ppt import build_standalone_pptx
    from tabs.portfolio_page import _render_stateful_tabs, _safe_file_token, deep_dive_tab

    fund = portfolio.funds[0]
    key = fund.cnpj
    suffix = _safe_file_token(portfolio.name)
    history = fiagro_history(key, period) if kind == "fiagro" else []
    frame = _balances(history) if history else None
    label = "Histórico de FIAGRO" if history else "Situação cadastral"
    if partial:
        st.caption(partial)
    with (export_slot if export_slot is not None else st.container()):
        with st.popover("Exportar", icon=":material/download:", width="stretch", key=f"portfolio_exports::{portfolio.id}"):
            st.caption(f"{label} · {format_cnpj(key)}")
            render_native_deferred_download(
                store={}, namespace=f"supplement::{portfolio.id}", artifact="pptx",
                label="Apresentação da carteira (PPTX)", file_name=f"carteira_completa_{suffix}.pptx",
                mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                producer=lambda: build_standalone_pptx(portfolio, period),
            )
            if frame is not None:
                st.download_button("Informe de FIAGRO (CSV)", data=frame.to_csv(
                    sep=";", index=False, decimal=",").encode("utf-8-sig"),
                    file_name=f"fiagro_{suffix}.csv", mime="text/csv", width="stretch", on_click="ignore")
    view, docs = _render_stateful_tabs((label, "Documentos"), key=f"supplement_view::{portfolio.id}")
    if docs.open:
        with docs:
            if closed_before_operation(key):
                st.caption(f"{special_status(key)}. O fundo foi liquidado antes da subscrição das cotas. "
                           "As condições contratuais abaixo são históricas.")
            deep_dive_tab.render_tab_deep_dive(selected_portfolio=portfolio, show_portfolio_selector=False,
                                              show_curation_tools=False, compact=True, portfolio_mode=True)
        return True
    with view:
        if history:
            _history(history, frame)
        elif entry := closed_before_operation(key):
            st.markdown("**Fundo liquidado antes do início das atividades**")
            st.write(entry["decision"], entry["reason"])
            st.caption(f"{register_entry(key)['name']} · {format_cnpj(key)} · {special_status(key)}")
            link = f"https://fnet.bmfbovespa.com.br/fnet/publico/visualizarDocumento?id={entry['id']}"
            st.caption(f"Fontes: [Cadastro CVM]({CVM_REGISTER}) e [{entry['source']} · ID {entry['id']} · p. {entry['page']}]({link}).")
    return True
