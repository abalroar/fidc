"""Documentos tab: comparative table built from reviewed per-fund facts."""
from __future__ import annotations

import math
import re
from html import escape
from typing import Any

import pandas as pd
import streamlit as st

from services.documentary_facts import (
    FACTS_DIR, IME_NOTE, build_view, competence_label, facts_csv_bytes, facts_zip_bytes, view_frames, latest_review,
)

NOTE_CSS = (
    "<style>.facts-box{border-left:3px solid #ff6200;background:#fff7f1;padding:0.55rem 0.8rem;margin:0.3rem 0 0.6rem;"
    "font-size:0.9rem;color:#202020}.facts-box p{margin:0.15rem 0}.facts-foot{font-size:0.78rem;color:#6b6b6b;"
    "margin:0.15rem 0 0.2rem;line-height:1.35}.facts-foot strong{color:#4a4a4a}</style>"
)


def _table(title: str, frame: pd.DataFrame, number: int) -> str:
    from tabs.tab_deep_dive import _comparison_table_html
    return _comparison_table_html(title, frame, number, raw_values=True, min_column_px=150)


def _box(title: str, lines: list[str]) -> None:
    if lines:
        items = "".join(f"<p>· {escape(line)}</p>" for line in lines)
        st.markdown(f"<div class='facts-box'><p><strong>{escape(title)}</strong></p>{items}</div>", unsafe_allow_html=True)


def _foot(label: str, text: str) -> None:
    if text:
        st.markdown(f"<div class='facts-foot'><strong>{escape(label)}</strong> {escape(text)}</div>", unsafe_allow_html=True)


def _evidence(section, key: str) -> None:
    funds = list(dict.fromkeys(item["fund"] for item in section.evidence))
    if not funds:
        return
    with st.expander("Texto integral e fontes", expanded=False):
        chosen = st.selectbox("Fundo", funds, index=None, placeholder="Escolha um fundo para ver os trechos",
                              key=f"facts_evidence::{key}", label_visibility="collapsed")
        if not chosen:
            return
        for item in section.evidence:
            if item["fund"] != chosen:
                continue
            source = escape(item["source"])
            if item["url"]:
                source = f"<a href='{escape(item['url'], quote=True)}' target='_blank' rel='noopener noreferrer'>{source}</a>"
            st.markdown(f"**{escape(item['row'])}** — {escape(item['display'])}<br><span class='facts-foot'>{source}</span>",
                        unsafe_allow_html=True)
            st.markdown(f"> {escape(item['excerpt'])}")


def render_regulation_readings(portfolio: Any) -> bool:
    """Show the current, scoped readings separately from the dated, full matrices."""
    from services.fund_name_display import short_fund_name
    from services.identifier_utils import format_cnpj
    from services.regulation_versions import comparable_terms, portfolio_regulation_status

    readings = portfolio_regulation_status(portfolio.funds)
    if not any(s.highlights or s.historical or (s.latest_id and not s.current) for s in readings):
        return False
    names = {fund.cnpj: short_fund_name(getattr(fund, "display_name", "") or fund.cnpj) for fund in portfolio.funds}
    st.markdown("### Regulamentos")
    comparison = comparable_terms(readings, names)
    if comparison:
        st.markdown(_table("Condições dos regulamentos", pd.DataFrame(comparison), 0), unsafe_allow_html=True)
        for item in readings:
            st.markdown(f"[{names[item.cnpj]} · {item.document}]({item.url})")
        st.caption("Fundos.NET · comparação dos critérios indicados. As páginas do PDF incluem a capa.")
        return True
    by_fund = {s.cnpj: s for s in readings}
    key = next(iter(by_fund))
    if len(by_fund) > 1:
        order = sorted(by_fund, key=lambda k: (not by_fund[k].highlights, names[k]))
        key = st.selectbox(
            "Fundo do regulamento", options=order,
            format_func=lambda c: f"{names[c]} · {format_cnpj(c)}",
            key=f"portfolio_regulation::{portfolio.id}",
        )
    item = by_fund[key]
    if item.url:
        st.markdown(f"[Regulamento · {item.document}]({item.url})")
    if item.sentence():
        st.caption(item.sentence() + ".")
    if item.highlights:
        frame = pd.DataFrame([
            {"Parâmetro": fact.field, "Condição contratual": fact.text, "Página": fact.citation}
            for fact in item.highlights
        ])
        st.markdown(_table("Principais parâmetros", frame, 0), unsafe_allow_html=True)
    if item.checked:
        st.caption(f"Fundos.NET · consulta em {item.checked_label} · páginas do PDF, contadas a partir da capa.")
    if any(s.historical for s in readings):
        st.caption("A matriz detalhada inclui documentos anteriores ou sem confirmação de versão. "
                   "As datas e as fontes de cada campo constam da leitura documental.")
    return bool(item.highlights)


def render_documentary_facts(portfolio: Any) -> None:
    view = build_view(portfolio)
    st.markdown("### Documentos")
    st.markdown(NOTE_CSS, unsafe_allow_html=True)
    if view.competence:
        st.caption(f"Leitura documental por fundo, com fonte em cada célula. Confronto com o IME de "
                   f"{competence_label(view.competence)}, última competência da base documental comum a todos "
                   "os fundos; as demais abas podem mostrar uma posição mais recente.")
    else:
        st.caption("Leitura documental por fundo, com fonte em cada célula. Sem competência de IME comum à cesta; confronto suspenso.")
    st.caption("— não se aplica ao fundo · n/d não localizado nos documentos lidos (motivo em Pendências)")
    if view.missing:
        names = ", ".join(c.short for c in view.columns if c.cnpj in view.missing)
        st.info(f"Sem matriz detalhada para {names}. A comparação mantém os fundos com matriz disponível.")

    token = re.sub(r"[^A-Za-z0-9_-]", "", str(getattr(portfolio, "id", "carteira")))
    readings = [(c.short, c.leitura) for c in view.columns if c.leitura]
    if view.layout == "single" and readings:
        _box("Leitura de crédito", [readings[0][1]])
    elif view.layout == "side_by_side" and readings:
        frame = pd.DataFrame([["Leitura de crédito", *[c.leitura or "—" for c in view.columns]]],
                             columns=["Critério", *[c.short for c in view.columns]])
        st.markdown(_table("Leitura de crédito", frame, 0), unsafe_allow_html=True)

    if view.layout == "transposed":
        frame = pd.DataFrame(view.transposed)
        st.markdown(_table(f"Comparativo da cesta ({len(view.columns)} fundos)", frame, 1), unsafe_allow_html=True)
        notes = [line for section in view.sections for line in section.differences]
        _box("O que difere", notes[:6])
        _foot("Nota:", IME_NOTE)
        with st.expander("Leitura de crédito por fundo", expanded=False):
            st.dataframe(pd.DataFrame(readings, columns=["Fundo", "Leitura de crédito"]), hide_index=True, width="stretch")
    else:
        frames = view_frames(view)
        for number, ((title, frame, notes), section) in enumerate(zip(frames, view.sections), start=1):
            st.markdown(_table(title, frame, number), unsafe_allow_html=True)
            _box("Onde o fundo se afasta dos pares" if view.layout == "single" else "O que difere", section.differences)
            for note in notes:
                _foot("Nota:", note)
            _foot("Fontes:", " | ".join(section.sources))
            _evidence(section, f"{token}::{number}")

    if view.pending:
        with st.expander(f"Pendências ({len(view.pending)})", expanded=False):
            st.dataframe(pd.DataFrame(view.pending).rename(columns={"fund": "Fundo", "row": "Critério", "reason": "Motivo"}),
                         hide_index=True, width="stretch")

    with st.expander("Downloads", expanded=False):
        _downloads(portfolio, view, token)


def _downloads(portfolio: Any, view, token: str) -> None:
    from services.on_demand_download import current_download_store, download_context_signature, render_native_deferred_download
    from services.regulation_versions import VERSIONS_PATH, HIGHLIGHTS_PATH
    paths = (VERSIONS_PATH, HIGHLIGHTS_PATH, *(FACTS_DIR / f"{c.cnpj}.json" for c in view.columns))
    signature = download_context_signature(getattr(portfolio, "id", ""), tuple(c.cnpj for c in view.columns), view.competence, source_paths=paths)
    namespace = "documentary_facts"
    store = current_download_store(st.session_state, namespace=namespace, signature=signature)
    render_native_deferred_download(store=store, namespace=namespace, artifact="facts_csv", label="Comparativo e fontes (CSV)",
                                    file_name=f"documentos_{token}.csv", mime="text/csv", producer=lambda: facts_csv_bytes(view))
    render_native_deferred_download(store=store, namespace=namespace, artifact="facts_zip", label="Fatos e trechos completos (JSON em ZIP)",
                                    file_name=f"documentos_{token}.zip", mime="application/zip", producer=lambda: facts_zip_bytes(view))
    render_native_deferred_download(store=store, namespace=namespace, artifact="facts_pptx", label="Comparativo (PPTX)",
                                    file_name=f"documentos_{token}.pptx",
                                    mime="application/vnd.openxmlformats-officedocument.presentationml.presentation",
                                    producer=lambda: facts_pptx_bytes(portfolio, view))


def _ppt_references(frame, view):
    """Identify the numeric reference of each comparison in the exported table.

    A cell can describe both an initial minimum and a later contractual test.
    The numeric reference is already in the reviewed record used by observe().
    Never reconstruct it from rounded ratios or from the first number in prose.
    """
    from services.documentary_facts_catalog import ROWS

    def referenced(delta, fact):
        limit = fact.get("value")
        if delta not in ("", "—") and fact.get("status") == "confirmed" and limit is not None:
            ref = format(float(limit), ".12g").replace(".", ",")
            return f"{delta} vs. {ref}%"
        return delta

    if "Critério" not in frame:
        if "Fundo" not in frame or "Folga subord." not in frame:
            return frame
        # The large-basket view sorts by type, not by registration order.
        # Match only unambiguous fund labels.
        lookup = {}
        for column in view.columns:
            lookup[column.short] = None if column.short in lookup else column
        for i, fund in frame["Fundo"].items():
            column = lookup.get(fund)
            if column is not None:
                delta = frame.at[i, "Folga subord."]
                frame.at[i, "Folga subord."] = referenced(delta, column.facts.get("sub_senior") or {})
        return frame
    by_label = {r.label: r.id for r in ROWS if r.ime}
    key = None
    for i, label in enumerate(frame["Critério"]):
        if not label.startswith("↳"):
            key = by_label.get(label)
        elif key and label == "↳ Folga sobre o mínimo":
            frame.iat[i, 0] = "↳ Diferença para a referência"
            for j, column in enumerate(view.columns, 1):
                frame.iat[i, j] = referenced(frame.iat[i, j], column.facts.get(key) or {})
    return frame


def facts_comparison_content(portfolio: Any, view=None):
    """(manifest, pages) for the PowerPoint export, mirroring the screen layout."""
    from services.deep_dive_store import DeepDiveManifest
    from services.document_curation_comparison import DocumentComparisonPage
    view = view or build_view(portfolio)
    funds = [{"cnpj": c.cnpj, "name": c.name, "short_name": c.short} for c in view.columns]
    manifest = DeepDiveManifest.from_dict({
        "schema_version": 1, "deep_dive_id": f"documentary_facts_{getattr(portfolio, 'id', 'carteira')}",
        "title": "Documentos · " + str(getattr(portfolio, "name", "Carteira")),
        "generated_at": latest_review(c.cnpj for c in view.columns),
        "portfolio_id": getattr(portfolio, "id", ""), "source": "Leitura documental por fundo; IME " + competence_label(view.competence),
        "funds": funds}, package_dir=FACTS_DIR.parent.parent)
    pages = []
    if view.layout == "transposed":
        frame = _ppt_references(pd.DataFrame(view.transposed), view)
        # Even chunks avoid a one-fund tail for baskets of 21, 41, … funds.
        size = max(1, math.ceil(len(frame) / max(1, math.ceil(len(frame) / 20))))
        for start in range(0, len(frame), size):
            group = frame.iloc[start:start + size].reset_index(drop=True)
            included = set(group["Fundo"])
            source = tuple(f"{c.short}: {d.get('kind', 'Documento')} {d.get('date', '')} (ID {d['document_id']})"
                           for c in view.columns if c.short in included
                           for d in c.documents.values() if d.get("document_id"))
            pages.append(DocumentComparisonPage("Comparativo da cesta", group, (IME_NOTE,), source,
                                                preserve_typed_statuses=True))
    else:
        for (title, frame, notes), section in zip(view_frames(view), view.sections):
            frame = _ppt_references(frame, view)
            # Two instruments can have the same date and kind. Cite the actual
            # source of each field instead of reconstructing its ID from a date.
            sources = list(dict.fromkeys(
                f"{item['fund']}: {item['row']} · {item['source']}"
                + (f" (ID {item['document_id']})" if item.get("document_id") else "")
                for item in section.evidence
            )) or section.sources
            pages.append(DocumentComparisonPage(title, frame, tuple(notes) + tuple(section.differences), tuple(sources),
                                                preserve_typed_statuses=True))
    return manifest, pages


def facts_pptx_bytes(portfolio: Any, view) -> bytes:
    from services.deep_dive_ppt_export import build_document_comparison_pptx_bytes
    manifest, pages = facts_comparison_content(portfolio, view)
    return build_document_comparison_pptx_bytes(manifest, pages, portfolio_mode=True, compact=False)
