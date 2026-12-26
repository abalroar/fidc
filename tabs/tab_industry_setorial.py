"""Dados da Indústria. O painel e os dois downloads usam a mesma base validada."""
from __future__ import annotations

from html import escape
import json
import logging
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st

from services.industry_setorial_data import FILENAME, ND, period
from services.industry_setorial_office import INK, label_ink, palette, public_exports
from services.industry_setorial_report import INDEX, Page, Table, br_date, build_pages, fmt

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "industry_study" / FILENAME
INDUSTRY_VIEW_TABS = INDEX
_TOPICS = ("Panorama", "Crédito", "Emissões", "Tíquetes", "Ranking", "Maiores ofertas",
           "Originação", "Tipos de FIDC", "Riscos", "Critérios")
_NAVIGATION = "setorial_tema"
_CSS = """
<style>
.st-key-setorial { font-variant-numeric: tabular-nums;color:#262626; }
.st-key-setorial .set-head {
  display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:.2rem 1rem;
}
.st-key-setorial .set-head h1 {
  font-size:1.53rem!important;letter-spacing:0;font-weight:600;line-height:1.22;
  margin:0;padding:0;color:#171717;
}
.st-key-setorial .set-meta {color:#595959;font-size:.83rem;line-height:1.45;}
.st-key-setorial .set-meta strong {color:#994009;}
.st-key-setorial .set-lead {padding:.12rem 0;}
.st-key-setorial .set-source {
  color:#94400c;font-size:.84rem;letter-spacing:.012em;font-weight:600;line-height:1.4;
  margin:0 0 .28rem;
}
.st-key-setorial .set-claim {font-size:1.08rem;line-height:1.4;font-weight:500;color:#262626;}
.st-key-setorial .set-key {font-weight:600;font-size:1rem;line-height:1.4;margin:.36rem 0 0;}
.st-key-setorial .set-scroll {max-width:100%;overflow-x:auto;scrollbar-width:thin;}
.st-key-setorial .set-grid {
  width:100%;border-collapse:collapse;border:0;line-height:1.32;
  font-variant-numeric:tabular-nums;font-size:.88rem;color:#262626;margin:.45rem 0 .25rem;
}
.st-key-setorial .set-grid td, .st-key-setorial .set-grid th{
  padding:.45rem .67rem;border:0;text-align:left;vertical-align:middle;line-height:1.33;
}
.st-key-setorial .set-grid th{background:#171717;color:white;font-weight:500;font-size:.81rem;}
.st-key-setorial .set-grid tbody tr:nth-child(even){background:#f2f2f2;}
.st-key-setorial .set-grid .set-num{text-align:right;white-space:nowrap;}
.st-key-setorial .set-grid tbody tr.set-mark{background:#fff0e4;color:#913904;font-weight:600;}
.st-key-setorial .set-grid tbody tr:hover{background:#fff5ed;}
.st-key-setorial .set-grid .set-na{color:#666666;font-weight:400;}
.st-key-setorial .set-fine {
  font-size:.84rem;line-height:1.45;color:#595959;border-top:1px solid #e5e5e5;
  padding-top:.62rem;margin-top:.15rem;
}
.st-key-setorial .set-fine div+div {margin-top:.18rem;}
.st-key-setorial .set-more {color:#383838;font-size:.9rem;line-height:1.52;margin:.3rem 0;}
.st-key-setorial .set-links {display:flex;gap:.45rem 1.25rem;flex-wrap:wrap;}
.st-key-setorial .set-links a {font-size:.84rem;color:#994009;text-underline-offset:3px;}
.st-key-setorial_tema [role="radiogroup"] {
  display:flex!important;flex-wrap:wrap!important;gap:.15rem .25rem;border-bottom:1px solid #dedede;
}
.st-key-setorial_tema [role="radiogroup"] button {
  flex:1 0 auto!important;width:auto!important;min-width:max-content!important;min-height:2.45rem;padding:.35rem .58rem;
  border:0!important;border-radius:0!important;background:#fff!important;color:#494949!important;
}
.st-key-setorial_tema button p {font-size:.91rem!important;color:inherit!important;font-weight:500;}
.st-key-setorial_tema [data-testid="stBaseButton-segmented_controlActive"],
.st-key-setorial_tema button[aria-checked="true"] {
  box-shadow:inset 0 -3px #ff5500!important;color:#171717!important;
}
.st-key-setorial_tema [data-testid="stBaseButton-segmented_controlActive"] p,
.st-key-setorial_tema button[aria-checked="true"] p {font-weight:600;}
.st-key-setorial_tema button:hover {background:#f5f5f5!important;color:#171717!important;}
.st-key-setorial_tema button:focus-visible {outline:2px solid #a63d00;outline-offset:-2px;}
.st-key-setorial .set-kpis {
  display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:.7rem;margin:0;padding:0;
}
.st-key-setorial .set-kpis div {padding:.63rem .92rem;border:1px solid #dedede;border-radius:.48rem;}
.st-key-setorial .set-kpis dt {font-size:.85rem;font-weight:500;color:#404040;}
.st-key-setorial .set-kpis dd {margin:0;font-size:clamp(1.12rem,1.65vw,1.55rem);line-height:1.5;font-weight:600;color:#171717;}
.st-key-setorial .set-kpis small {display:block;font-size:.78rem;line-height:1.4;color:#595959;}
.st-key-setorial_toolbar [data-testid="stDownloadButton"] button {min-height:2.2rem;}
@media(max-width:1000px) {
  .st-key-setorial_tema [role="radiogroup"] {display:grid!important;grid-template-columns:repeat(5,minmax(0,1fr));}
  .st-key-setorial_tema [role="radiogroup"] button {width:100%!important;min-width:0!important;padding:.25rem!important;}
  .st-key-setorial .set-kpis {grid-template-columns:repeat(2,minmax(0,1fr));}
}
@media(max-width:760px) {
  .st-key-setorial_tema [role="radiogroup"] {grid-template-columns:repeat(2,minmax(0,1fr));}
  .st-key-setorial_tema [role="radiogroup"] button {min-height:44px!important;}
  .st-key-setorial_tema button p {font-size:.84rem!important;white-space:normal!important;line-height:1.18;}
  .st-key-setorial .set-kpis {gap:.38rem;}
  .st-key-setorial .set-kpis div {padding:.5rem;}
  .st-key-setorial .set-kpis dd {font-size:clamp(1rem,4.6vw,1.4rem);}
  .st-key-setorial .set-kpis dt, .st-key-setorial .set-kpis small {font-size:.76rem;}
  .st-key-setorial .set-claim {font-size:1.04rem;}
  .st-key-setorial .set-grid {font-size:.82rem;}
  .st-key-setorial .set-grid td,.st-key-setorial .set-grid th{padding:.44rem .52rem;}
  .st-key-setorial .st-key-setorial_toolbar[data-testid="stHorizontalBlock"] {
    display:grid!important;grid-template-columns:minmax(0,1fr) minmax(0,1fr)!important;
    gap:.55rem!important;align-items:center!important;
  }
  .st-key-setorial_toolbar[data-testid="stHorizontalBlock"] > div:first-child {
    grid-column:1/-1;min-width:0!important;width:100%!important;flex-basis:auto!important;
  }
  .st-key-setorial_toolbar[data-testid="stHorizontalBlock"] > div,
  .st-key-setorial_toolbar [data-testid="stDownloadButton"] button {width:100%!important;}
}
</style>
"""


def _text(value, css="set-more"):
    return f'<div class="{css}">{escape(value)}</div>'


def _show_table(table: Table):
    def cells(row, tag):
        markup = []
        for v, kind in zip(row, table.formats):
            text = fmt(v, kind) if tag == "td" else str(v)
            classes = "set-num" if kind != "txt" else ""
            if text == ND:
                classes += " set-na"
            attrs = ' scope="col"' if tag == "th" else ""
            markup.append(f'<{tag}{attrs} class="{classes}">{escape(text)}</{tag}>')
        return "".join(markup)

    markup = []
    for i, row in enumerate(table.rows):
        cls = ' class="set-mark"' if i in table.highlights else ""
        markup.append(f"<tr{cls}>{cells(row, 'td')}</tr>")
    # Apenas o contêiner da tabela rola horizontalmente em telas pequenas.
    min_width = sum(138 if k == "txt" else 92 for k in table.formats)
    st.html(_text(table.title, "set-key") +
            f'<div class="set-scroll" tabindex="0" role="region" aria-label="{escape(table.title)}">'
            f'<table class="set-grid" style="min-width:{min_width}px">'
            f'<thead><tr>{cells(table.headers, "th")}</tr></thead><tbody>{"".join(markup)}</tbody></table></div>')


def _figure(page: Page, i: int) -> go.Figure:
    table = page.tables[i]
    stacked = table.chart in ("share", "stack")
    pct = table.formats[1] in ("pct", "p0")
    x = [str(row[0]) for row in table.rows]
    ceiling = max((sum(v or 0 for v in r[1:]) if stacked else max(v or 0 for v in r[1:])) for r in table.rows)
    colors = palette(page.number, i)
    fig = go.Figure()
    for j, name in enumerate(table.headers[1:], 1):
        values = [row[j] for row in table.rows]
        color = "#" + colors[j-1]
        if page.number == 1:
            color = ["#" + INK]*(len(values)-1) + [color]
        raw = [fmt(v, table.formats[j]) for v in values]
        unit = "" if pct else "R$ "
        suffix = "" if pct else " bi"
        labels = ["" if v is None or (stacked and v < .065 * ceiling) else
                  fmt(v, table.formats[j]) for v in values]
        if page.number == 4:
            name = f"{name} · faixa em R$ mi" if j == 1 else name
        fig.add_bar(name=name, x=x, y=values, marker_color=color, text=labels,
                    texttemplate="%{text}", textposition="inside" if stacked else "outside",
                    insidetextanchor="middle", textangle=0, cliponaxis=False,
                    textfont={"size": 12, "color": "#" + (label_ink(colors[j-1]) if stacked else INK)},
                    customdata=[f"{unit}{v}{suffix}" if v != ND else ND for v in raw],
                    hovertemplate=("%{x}" + (" mi" if page.number == 4 else "") +
                                   "<br>" + escape(table.headers[j]) + " · %{customdata}<extra></extra>"))
    fig.update_layout(
        template="none", plot_bgcolor="white", paper_bgcolor="white",
        barmode="stack" if stacked else "group", bargap=.20 if page.number == 4 else .30,
        bargroupgap=.045 if not stacked else 0, showlegend=len(colors)>1,
        legend=dict(orientation="h", y=-.15, x=0, yanchor="top", font=dict(size=12)),
        hoverlabel={"bgcolor":"#171717", "font_color":"white"},
        margin=dict(l=4, r=6, t=16, b=8), separators=",.", uniformtext=dict(minsize=10, mode="hide"),
        height={1:300, 2:370, 8:290}.get(page.number, 295),
        font=dict(family="IBM Plex Sans, Arial, sans-serif", size=12, color="#595959"),
    )
    fig.update_xaxes(type="category", tickmode="array", tickvals=x, ticktext=x, fixedrange=True,
                     showline=True, linecolor="#d4d4d4", showgrid=False, automargin=True)
    fig.update_yaxes(rangemode="tozero", range=[0, 1 if table.chart == "share" else max(ceiling, .01) * (1.04 if stacked else 1.19)],
                     tickformat=".0%" if pct else ",.0f", fixedrange=True, nticks=5,
                     gridcolor="#ededed", zeroline=False, automargin=True)
    return fig


def _show_chart(page: Page, i: int):
    st.html(_text(page.tables[i].title, "set-key"))
    st.plotly_chart(_figure(page, i), theme=None, width="stretch", key=f"setorial_chart_{page.number}_{i}",
                    config={"displayModeBar":False, "scrollZoom":False, "responsive":True})


def _details(page: Page):
    supporting = page.supporting
    details = page.detail
    if page.number == 8:
        st.html(_text(details[0]))
        with st.expander("O que muda com a proposta da ANBIMA"):
            st.html("".join(_text(p) for p in details[1:4]))
            _show_table(supporting[1])
        with st.expander("Outros por foco, segmento e período"):
            _show_table(supporting[2])
            st.html(_text(details[4]))
            _show_table(supporting[0])
            _show_table(supporting[3])
        supporting = supporting[4:]
        details = ()
    if not (details or supporting or page.links):
        return
    if page.number == 5:
        with st.expander("Quando uma operação do grupo entra no ranking?"):
            _show_table(supporting[1])
            st.html("".join(_text(p) for p in (details[2], details[3])))
        details = (*details[:2], details[4], details[5])
        supporting = supporting[:1]
    with st.expander("Fontes e memória de cálculo"):
        if details:
            st.html("".join(_text(p) for p in details))
        if page.links:
            links = "".join(
                f'<a href="{escape(url)}" rel="noopener noreferrer" target="_blank">{escape(name)}</a>'
                for name, url in page.links if url.startswith("https://")
            )
            st.html(f'<div class="set-links">{links}</div>')
        for table in (*[t for t in page.tables if t.chart], *supporting):
            _show_table(table)


def _overview(data):
    """Saldos em suas competências. Os dois fluxos usam o último período comum."""
    pl, credit, issues = data["pl"][-1], data["credit"][-1], data["comparison"]
    window = period(issues["comp"])
    metrics = (
        ("PL dos FIDCs ex-FIC", pl["pl"], f'CVM · {period(pl["comp"], stock=True)}'),
        ("Direitos creditórios", credit["fidc_receivables_brl"],
         f'CVM e BCB · {period(credit["competencia"], stock=True)}'),
        ("Ofertas primárias · registro", issues["cvm"], f"CVM · {window}"),
        ("Ofertas encerradas", issues["bulletin"], f"ANBIMA · {window}"),
    )
    return _metrics((label, _billions(raw), source) for label, raw, source in metrics)


def _billions(raw):
    return f"R$ {fmt(raw / 1e9)} bi" if raw is not None else ND


def _credit_overview(data):
    """A participação é uma estimativa no mesmo mês da conciliação CVM e BCB."""
    row = data["credit"][-1]
    month = period(row["competencia"], stock=True)
    receivables, total = row["fidc_receivables_brl"], row["securitization_brl"]
    share = receivables / total if receivables is not None and total is not None and total > 0 else None
    return _metrics((
        ("Securitizações", _billions(total), f"BCB · {month}"),
        ("Direitos dos FIDCs", _billions(receivables), f"CVM · Tabela I · {month}"),
        ("Demais securitizações", _billions(row["other_securitization_brl"]), f"Por diferença · {month}"),
        ("FIDCs / securitizações", fmt(share, "pct"), f"Estimativa · {month}"),
    ))


def _metrics(metrics):
    cells = []
    for label, value, source in metrics:
        cells.append(f"<div><dt>{escape(label)}</dt><dd>{escape(value)}</dd><small>{escape(source)}</small></div>")
    return '<dl class="set-kpis" aria-label="Indicadores dos FIDCs">' + "".join(cells) + "</dl>"


def _render(page: Page):
    if page.number != 1:
        st.html('<div class="set-lead">' + _text(page.source, "set-source") +
                _text(page.headline, "set-claim") + "</div>")
    if page.number == 1:
        chart, rates = st.columns([2.3, 1], gap="medium")
        with chart:
            _show_chart(page, 0)
        with rates:
            _show_table(page.tables[1])
        _show_table(page.tables[2])
    elif page.number in (3, 4, 8):
        for i in range(0, len(page.tables)-1, 2):
            for j, slot in enumerate(st.columns(2, gap="medium")):
                with slot:
                    _show_chart(page, i+j)
        _show_table(page.tables[-1])
    else:
        for i, table in enumerate(page.tables):
            if table.chart:
                _show_chart(page, i)
            else:
                _show_table(table)
            if page.number == 5 and i == 0:
                st.html(_text("Uma oferta pública pode gerar crédito de originação mesmo com compra pelo próprio grupo. Os totais de originação e distribuição seguem critérios diferentes."))
    st.html('<div class="set-fine">' + "".join(f"<div>{escape(n)}</div>" for n in page.notes) + "</div>")
    _details(page)


def _set_window(key, field):
    st.session_state[key] = st.session_state[field]


def _window(key, windows, active):
    # O período selecionado continua valendo no arquivo ao consultar outro tema.
    field = f"_{key}"
    if st.session_state.get(key) not in windows:
        st.session_state[key] = windows[0]
    if active and len(windows) > 1:
        st.session_state[field] = st.session_state[key]
        st.segmented_control("Período da lista", options=windows, key=field,
                             required=True, label_visibility="collapsed", on_change=_set_window, args=(key, field))
    return st.session_state[key]


@st.cache_data(show_spinner=False, max_entries=6)
def _public_downloads(pages):
    return public_exports(pages)


def _toolbar(data):
    with st.container(horizontal=True, key="setorial_toolbar", vertical_alignment="center"):
        status = (f'PL {period(data["meta"]["comp"], stock=True)} · Ofertas CVM {period(data["offers_comp"], stock=True)}'
                  f' · BCB {period(data["credit"][-1]["competencia"], stock=True)}'
                  f' · Ranking {period(data["ranking"]["comp"], stock=True)}')
        st.html('<div class="set-head"><h1>Dados da Indústria</h1><div class="set-meta">' +
                escape(status) + '</div></div>')
        return st.empty(), st.empty()


def _waiting(slots):
    # Desativados, os botões não entregam o arquivo da seleção anterior.
    for slot, label in zip(slots, ("PowerPoint", "Excel")):
        slot.download_button(label, b"", key=f"setorial_espera_{label}", disabled=True,
                             icon=":material/download:", help="Arquivo em preparação.")


def _downloads(slots, pages, data):
    ppt_slot, xls_slot = slots
    try:
        ppt, xls = _public_downloads(pages)
    except Exception:
        logging.exception("Falha ao gerar o setorial.")
        xls_slot.empty()
        ppt_slot.error("Os arquivos estão indisponíveis. Os quadros seguem disponíveis para consulta.")
        return False
    name = "FIDCs-" + data["as_of"]
    help_text = "Todos os temas, com os períodos escolhidos em Maiores ofertas e Originação."
    ppt_slot.download_button("PowerPoint", ppt, file_name=name + ".pptx", key="setorial_pptx",
                             mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                             icon=":material/download:", help=help_text, on_click="ignore")
    xls_slot.download_button("Excel", xls, file_name=name + ".xlsx", key="setorial_xlsx",
                             mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             icon=":material/download:", help=help_text, on_click="ignore")
    return True


def render_tab_industry_study() -> None:
    with st.container(key="setorial"):
        st.html(_CSS)
        try:
            data = json.loads(DATA.read_bytes())
            # A barra permanece acima da navegação e exporta a seleção atual.
            toolbar = st.empty()
            current = st.segmented_control(
                "Tema da indústria", range(1, len(INDEX) + 1), default=1,
                format_func=lambda n: _TOPICS[n - 1], key=_NAVIGATION,
                label_visibility="collapsed", required=True, width="stretch",
            )
            offers = list(data["offers"])
            offer_window = _window("setorial_ofertas", offers, current == 6)
            reg_window = _window("setorial_registros", list(data["ranking"]["registrations"]), current == 7)
            pages = build_pages(data, offer_window=offer_window, reg_window=reg_window)
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            logging.exception("Setorial não disponível")
            st.error("Não foi possível validar a base do setorial. A atualização deve ser conferida.")
            return
        with toolbar.container():
            slots = _toolbar(data)
        # Em uma seleção nova, os quadros aparecem antes de os arquivos serem gerados.
        selection = (data["as_of"], offer_window, reg_window)
        ready = st.session_state.get("setorial_arquivos") == selection
        if ready:
            _downloads(slots, pages, data)
        else:
            _waiting(slots)
        if current == 1:
            st.html(_overview(data))
        elif current == 2:
            st.html(_credit_overview(data))
        _render(pages[current - 1])
        st.caption(f"Consulta em {br_date(data['as_of'])}")
        if not ready and _downloads(slots, pages, data):
            st.session_state["setorial_arquivos"] = selection
