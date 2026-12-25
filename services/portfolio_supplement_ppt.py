"""Dated FIAGRO reports and pre-operational closures in the native portfolio deck.

These documents have their own perimeter. They never feed FIDC series, class
returns, or tests of contractual thresholds.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import date

import pandas as pd

from services.fund_name_display import short_fund_name
from services.identifier_utils import format_cnpj
from services.ime_period import shift_month
from services.portfolio_ppt_content import (
    SECTION_DOCUMENTS, ChartBlock, ChartSeries, DeckSpec, SlideSpec, TableBlock, _is_trivial, _month,
)
from services.portfolio_ppt_export import format_cell, render_portfolio_deck
from services.portfolio_supplements import (
    AGING, CVM_REGISTER, closed_before_operation, fiagro_positions, register_entry, special_status,
)
from services.regulation_versions import portfolio_regulation_status

_SOURCE = "CVM · Informe mensal de FIAGRO · classe"
_BASE = "Os percentuais usam o total de ativos por prazo de vencimento do informe de FIAGRO."
_MIXED = "As posições de FIAGRO ficam fora do consolidado de FIDC. Cada regime conserva suas próprias competências."
_AGE_LABELS = ("Até 30d", "31–60d", "61–90d", "91–120d", "121–180d", "181–360d", "361–720d", "721–1.080d", "Acima de 1.080d")
_BALANCES = {
    "Valor_Ativo": "Ativo", "Total_Passivo": "Passivo", "Patrimonio_Liquido": "PL",
    "Total_Investido": "Total investido", "Total_Necessidades_Liquidez": "Necessidades de liquidez",
    "Total_Ativos_Prazo_Vencimento": "Ativos por prazo", "A_Vencer": "A vencer", "Vencidos": "Vencidos",
}


def _br_date(day):
    return date.fromisoformat(day).strftime("%d/%m/%Y")


def _range(history):
    first, last = (_month(i["month"]) for i in (history[0], history[-1]))
    return first if first == last else f"{first}–{last}"


def _report_notes(cnpj, history):
    return tuple(f"CNPJ {cnpj} · {_month(pt['month'])} · versão {pt['version']} · "
                 f"entrega em {_br_date(pt['delivered'])} · consulta em {_br_date(pt['checked'])} · "
                 f"{pt['url']} · SHA-256 {pt['sha256']}." for pt in history)


def _pairs(title, items):
    return TableBlock(title, pd.DataFrame(items, columns=["Campo", "Informação"]))


def _regulation(portfolio):
    """Show only conditions sourced in the identified document. Keep evidence in notes."""
    from services.documentary_facts import load_facts, ROW_BY_ID

    status, = portfolio_regulation_status(portfolio.funds)
    rows, notes = [], [status.sentence(), status.url]
    if status.highlights:
        rows = [(r.field, r.text, r.citation) for r in status.highlights]
    elif status.matched:
        facts = load_facts(status.cnpj) or {}
        if (facts.get("validation") or {}).get("approved") is not True:
            return status, None
        for key, fact in facts.get("facts", {}).items():
            if key not in ROW_BY_ID or fact.get("status") != "confirmed" or not fact.get("display"):
                continue
            sources = fact.get("sources") or []
            if not sources or any(str(s.get("document_id")) != str(status.latest_id) or not s.get("page") for s in sources):
                continue
            label = ROW_BY_ID[key].label
            text = fact["display"]
            if any(r[1] == text for r in rows):
                continue
            refs = list(dict.fromkeys(" · ".join(filter(None, (s.get("clause"), f"p. {s['page']}"))) for s in sources))
            rows.append((label, text, " / ".join(refs)))
            notes.extend(f"{label} · p. {s['page']} · {s.get('excerpt', '')}" for s in sources)
    if not rows:
        return status, None
    frame = pd.DataFrame(rows, columns=["Parâmetro", "Condição regulamentar", "Referência"])
    return status, TableBlock(f"Regulamento · {status.document}", frame, notes=tuple(notes), compact=True)


def _documentary(portfolio, period, entry, status, conditions):
    key = portfolio.funds[0].cnpj
    reg = register_entry(key)
    identifier = format_cnpj(key)
    context = f"{portfolio.name} · {identifier} · cadastro de {_br_date(reg['checked'])}"
    event = f"Fundos.NET · ID {entry['id']} · {_br_date(entry['date'])} · p. {entry['page']}"
    record = _pairs("Identificação e situação cadastral", [
        ("Nome da carteira", portfolio.name), ("Denominação na CVM", " ".join(reg["name"].split())),
        ("CNPJ", identifier), ("Situação", special_status(key)),
        ("Período solicitado", period.label),
    ])
    reason = _pairs("Liquidação", [
        ("Deliberação", entry["decision"]), ("Motivo", entry["reason"]),
        ("Documento", f"{entry['source']} · {event}"),
        ("Histórico financeiro", "Sem operações para apurar patrimônio, inadimplência ou rentabilidade."),
    ])
    source = f"CVM · cadastro de fundos · {_br_date(reg['checked'])} e {event}"
    link = f"https://fnet.bmfbovespa.com.br/fnet/publico/visualizarDocumento?id={entry['id']}"
    title = "Fundo liquidado antes do início das atividades"
    slides = [SlideSpec(title, context, (record, reason), source, (CVM_REGISTER, link), layout="panels")]
    if conditions is not None:
        slides.append(SlideSpec("Condições previstas antes da liquidação", context, (conditions,),
                                f"Fundos.NET · regulamento · {status.document} e {event}",
                                caveat=("Condições históricas. A administradora liquidou o fundo antes da subscrição das cotas.",)))
    return DeckSpec(portfolio.name, f"Histórico documental · cancelamento em {_br_date(entry['cancelled'])}",
                    (context, source, link), tuple(slides))


def _series(history):
    # Internal gaps occupy a calendar position. Do not interpolate.
    lookup = {p["month"]: p for p in history}
    current, end = history[0]["month"], history[-1]["month"]
    keys = []
    while current <= end:
        keys.append(current)
        current = shift_month(current, 1)
    months = tuple(map(_month, keys))
    charts = []
    for field, label, ident, money in (
            ("Patrimonio_Liquido", "Patrimônio líquido", "pl_total", True),
            ("Vencidos", "Saldo vencido", "over_1_pct", True),
            ("late_pct", "Vencidos / ativos por prazo", "inadimplencia_pct", False),
            ("over90_pct", "Vencidos > 90d / ativos por prazo", "npl_over90_pct", False)):
        vals = []
        for month in keys:
            point = lookup.get(month, {})
            raw = point.get("amounts", {}).get(field) if money else point.get(field)
            vals.append(float(raw) / (1e6 if money else 1) if raw is not None else None)
        unit = "R$ MM" if money else "%"
        spec = ChartSeries(ident, label, tuple(vals), unit, 2)
        block = ChartBlock(f"{label} · {unit}", months, (spec,), unit, kind="column" if money else "line")
        if not _is_trivial(block):
            charts.append(block)
    return tuple(charts)


def _table(history, *, aging):
    fields = dict(zip(AGING, _AGE_LABELS, strict=True)) if aging else _BALANCES
    rows, colors = [], {}
    for pt in history:
        row = {"Mês": _month(pt["month"]), **{name: pt["amounts"][k] for k, name in fields.items()}}
        if aging:
            row["> 90d"] = pt["over90"]
            for k, label in fields.items():
                if row[label] is not None and row[label] < 0:
                    colors[len(rows), label] = "bad"
        else:
            row.update({"Cotistas": pt["investors"], "Vencidos (%)": pt["late_pct"], "> 90d (%)": pt["over90_pct"]})
        rows.append(row)
    frame = pd.DataFrame(rows)
    formats = {name: "integer" if name == "Cotistas" else "percent:2" if "(%)" in name else "money_value:2"
               for name in frame.columns[1:]}
    title = "Prazo dos ativos vencidos · R$ MM" if aging else "Saldos · R$ MM, cotistas e atrasos"
    return TableBlock(title, frame, formats, numeric_columns=tuple(formats), cell_colors=colors, compact=True)


def _fiagro_slides(portfolio, period, history, *, mixed=False):
    cnpj = portfolio.funds[0].cnpj
    reg = register_entry(cnpj)
    last = history[-1]
    month = _month(last["month"])
    source = f"{_SOURCE} · {_range(history)} · consulta em {_br_date(last['checked'])}"
    context = f"{portfolio.name} · {format_cnpj(cnpj)} · {_range(history)}"
    notes = _report_notes(cnpj, history)
    status, conditions = _regulation(portfolio)
    values = [(label, format_cell(last["amounts"][key], "money:2").replace(" mm", " MM"))
              for key, label in _BALANCES.items() if last["amounts"][key] is not None]
    values.extend((f"{title} / ativos por prazo", format_cell(last[key], "percent:2"))
                  for key, title in (("late_pct", "Vencidos"), ("over90_pct", "Vencidos > 90d")))
    fields = [
        ("Administração", last["admin"]), ("Gestão", last["manager"]), ("Público no informe", last["public"]),
        ("Cotistas", format_cell(last["investors"], "integer")),
        ("Situação", f"{reg['status']} · CVM em {_br_date(reg['checked'])}"),
        ("Informe mensal", f"Versão {last['version']} · entrega em {_br_date(last['delivered'])}"),
    ]
    if status.current:
        fields.append(("Regulamento", status.document))
        if conditions is not None:
            featured = conditions.frame[conditions.frame["Parâmetro"].isin(["Alocação mínima em DC", "Estrutura de cotas"])]
            fields.extend((key, f"{text} · {ref}") for key, text, ref in featured.itertuples(index=False, name=None))
    if status.highlights:
        for fact in status.highlights:
            fields.append((fact.field, f"{fact.text.rstrip('.')} · {fact.citation}"))
    invalid = [_month(p["month"]) for p in history if not p["valid_aging"]]
    checks = ("As faixas de atraso têm saldos negativos ou ausentes em " + ", ".join(invalid) +
              ". O saldo acima de 90 dias fica indisponível.") if invalid else ""
    notice = _MIXED + f" Período solicitado de {period.label}." if mixed else _BASE
    slides = [SlideSpec("Posição da classe de FIAGRO", context,
                       (_pairs(f"Posição de {month}", values), _pairs("Ficha da classe", fields)),
                       source + " · Cadastro CVM e Fundos.NET", (*notes, status.url, status.sentence(), CVM_REGISTER),
                       layout="panels", reading=(notice,))]
    charts = _series(history)
    if charts:
        slides.append(SlideSpec("Patrimônio e vencimento dos ativos", context, charts, source, notes, layout="panels",
                                caveat=(checks,) if checks else (), reading=(_BASE,)))
    balances, age = _table(history, aging=False), _table(history, aging=True)
    slides.append(SlideSpec("Apêndice · saldos e faixas de atraso", context, (balances, age), source, notes,
                            kind="appendix", caveat=(checks,) if checks else (), reading=(_BASE,)))
    if conditions is not None and not status.highlights and not mixed:
        # Split the regulatory table into two balanced halves on the same
        # page when a single, long column would leave a very short tail.
        table = conditions.frame
        middle = (len(table) + 1) // 2
        pair = (replace(conditions, frame=table.iloc[:middle]),
                replace(conditions, title="Demais condições", frame=table.iloc[middle:]))
        slides.append(SlideSpec("Parâmetros regulamentares", context, pair if len(table) > 10 else (conditions,),
                                f"Fundos.NET · {status.document} · consulta em {status.checked_label}",
                                kind="appendix", layout="panels" if len(table) > 10 else "flow",
                                reading=("Cada referência identifica a página do regulamento consultado.",)))
    if not mixed:
        details = [
            ("Período solicitado", period.label),
            ("Informes de FIAGRO", f"{len(history)} competências em {_range(history)}. Versões e entregas nas notas."),
            ("Base dos percentuais", _BASE + " O saldo acima de 90 dias soma as faixas a partir de 91 dias, inclusive acima de 360 dias."),
            ("Escopo", "Os indicadores de FIDC ex-360, migração e retorno por série de cotas não são apurados com este informe."),
            ("Limites do regulamento", "A apuração dos índices contratuais requer as bases e os critérios previstos no regulamento."),
            ("Leitura documental", status.sentence() or "Sem regulamento identificado na consulta."),
        ]
        if last["month"] < period.end_month:
            details.append(("Último mês disponível", f"A série termina em {month}. As competências posteriores não entraram na análise."))
        slides.append(SlideSpec("Referências e cobertura", context, (_pairs("Fontes e critérios", details),),
                                source + " · Fundos.NET", (*notes, status.url, CVM_REGISTER), kind="appendix"))
    return tuple(slides)


def standalone_spec(portfolio, period) -> DeckSpec:
    if len(portfolio.funds) != 1:
        raise ValueError("O histórico individual requer exatamente uma classe.")
    key = portfolio.funds[0].cnpj
    entry = closed_before_operation(key)
    if entry:
        return _documentary(portfolio, period, entry, *_regulation(portfolio))
    history = fiagro_positions(portfolio, period).get(key)
    if not history:
        raise ValueError("Sem informe de FIAGRO na janela selecionada.")
    return DeckSpec(portfolio.name, f"FIAGRO · {_range(history)}", (period.label, _SOURCE),
                    _fiagro_slides(portfolio, period, history))


def build_standalone_pptx(portfolio, period) -> bytes:
    return render_portfolio_deck(standalone_spec(portfolio, period))


def supplement_pages(portfolio, period) -> tuple[SlideSpec, ...]:
    """Fund-level positions only. Do not sum FIAGRO into any FIDC perimeter."""
    positions = fiagro_positions(portfolio, period)
    if len(portfolio.funds) == 1:
        if positions:
            return _fiagro_slides(portfolio, period, next(iter(positions.values())), mixed=True)
        return ()
    rows, notes, statuses = [], [], []
    cuts = {_month(h[-1]["month"]) for h in positions.values()}
    for fund in portfolio.funds:
        key = fund.cnpj
        name = short_fund_name(fund.display_name) or format_cnpj(key)
        if special_status(key):
            statuses.append({"Fundo": name, "CNPJ": format_cnpj(key), "Situação na CVM": special_status(key)})
        if key not in positions:
            continue
        history = positions[key]
        pt = history[-1]
        notes.extend(_report_notes(key, history))
        if len(cuts) > 1:
            name += f" ({_month(pt['month'])})"
        rows.append({"Classe": name, "CNPJ": format_cnpj(key),
                     "PL": pt["amounts"]["Patrimonio_Liquido"], "Ativos por prazo": pt["amounts"]["Total_Ativos_Prazo_Vencimento"],
                     "Vencidos": pt["amounts"]["Vencidos"], "Vencidos (%)": pt["late_pct"], "> 90d (%)": pt["over90_pct"]})
    pages = []
    if rows:
        data = pd.DataFrame(rows)
        fmt = {c: "percent:2" if "(%)" in c else "money_value:2" for c in data.columns[2:]}
        heading = "FIAGRO · última posição por classe · R$ MM e %" + (" · " + next(iter(cuts)) if len(cuts) == 1 else "")
        table = TableBlock(heading, data, fmt, tuple(notes), tuple(fmt), compact=True)
        pages.append(SlideSpec("FIAGRO · posições fora do consolidado de FIDC", portfolio.name, (table,),
                               _SOURCE + f" · período solicitado de {period.label}",
                               kind="appendix", section=SECTION_DOCUMENTS if len(rows) <= 4 else "", reading=(_MIXED, _BASE)))
    if statuses:
        frame = pd.DataFrame(statuses)
        table = TableBlock("Situação por CNPJ", frame, notes=(CVM_REGISTER,), compact=True)
        pages.append(SlideSpec("Cadastro · liquidações e cancelamentos", portfolio.name, (table,),
                               "CVM · registro de fundos e classes", kind="appendix", section=SECTION_DOCUMENTS if len(frame) <= 4 else "",
                               reading=("A situação cadastral é a da consulta. Os informes anteriores permanecem no histórico.",)))
    return tuple(pages)
