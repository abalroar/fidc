"""Native portfolio deck compositor. Inputs and financial rules belong to producers.

The renderer builds one presentation from a content plan. It does not restyle or
concatenate the old presentations. Tables and charts are native Office objects
(charts in ``portfolio_ppt_charts``): half the slide width each, four to a
slide, labels adapted to the available space.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from io import BytesIO
import math
import re
import textwrap
from typing import Any

import pandas as pd
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.chart import XL_CHART_TYPE, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.text import MSO_AUTO_SIZE, MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.oxml.xmlchemy import OxmlElement
from pptx.util import Pt

from services.presentation_properties import prepare_presentation
from services.portfolio_ppt_materiality import NOT_YET
from services.portfolio_ppt_metrics import largest_size, text_width
from services.portfolio_ppt_style import DEFAULT_STYLE, PortfolioPptStyle, series_color


def build_portfolio_pptx_bytes(*, style: PortfolioPptStyle = DEFAULT_STYLE,
                               presentation_context=None, export_warnings=(),
                               table_placement: str = "appendix", section_dividers: str = "auto",
                               **inputs: Any) -> bytes:
    """Compose the portfolio deck.

    ``table_placement``: ``"inline"`` puts each theme's series right after its
    charts (pre-read); ``"appendix"`` moves every series table to an appendix
    in the same theme order (live presentation).
    ``section_dividers``: ``"auto"`` adds dividers only to long decks,
    ``"always"`` or ``"never"`` force the choice.
    ``fund_annex`` (in ``inputs``): ``"auto"`` shows each key metric fund by
    fund (small multiples) up to ``FUND_ANNEX_MAX_FUNDS`` funds and one row
    per fund above; ``"metrics"``, ``"full"`` or ``"summary"`` force the choice.
    """
    from services.portfolio_ppt_content import build_portfolio_deck_spec

    reference_lines = ()
    if presentation_context is not None:
        inputs.setdefault("dashboard_summary_competencia", presentation_context.common_position)
        reference_lines = tuple(presentation_context.reference_lines())
    spec = build_portfolio_deck_spec(**inputs, table_placement=table_placement,
                                     reference_lines=reference_lines, export_warnings=tuple(export_warnings))
    if presentation_context is not None:
        common, latest = (_month_text(value) for value in (presentation_context.common_position, presentation_context.latest_observed))
        dates = [f"{label}: {value}" for label, value in (("Posição comum", common), ("Última observada", latest)) if value]
        if dates:
            spec = replace(spec, metadata=(*spec.metadata, ". ".join(dates) + "."))
    if export_warnings:
        spec = replace(spec, metadata=(*spec.metadata, "Cobertura parcial. Partes indisponíveis identificadas no fim do deck."))
    return render_portfolio_deck(spec, style=style, section_dividers=section_dividers)


def _month_text(value: object) -> str:
    """"11/2026" as "nov/26", like the rest of the deck; "" when unknown."""
    text = str(value or "").strip()
    found = re.fullmatch(r"(0?[1-9]|1[0-2])/(?:20)?(\d{2})", text)
    if found:
        months = ("jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez")
        return f"{months[int(found[1]) - 1]}/{found[2]}"
    return "" if text in {"N/D", "None", "nan"} else text


def _number(value: object) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _br(value: float, decimals: int) -> str:
    if round(value, decimals) == 0:
        value = 0.0  # never "-0,0"
    return f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


_AMOUNT_SCALES = {"money": 1_000_000, "money_value": 1_000_000, "money_thousands": 1_000, "money_reais": 1}
_NUMERIC_TOKENS = {"number", "percent", "integer", *_AMOUNT_SCALES}


def format_cell(value: object, token: str = "text") -> str:
    if value is None or value is pd.NA or value is pd.NaT:
        return "N/D"
    if isinstance(value, str) and value == NOT_YET:
        return ""
    if not isinstance(value, str):
        try:
            if pd.isna(value):
                return "N/D"
        except (ValueError, TypeError):
            pass
    kind, _, places = token.partition(":")
    if kind in _NUMERIC_TOKENS:
        number = _number(value)
        if number is None:
            return "N/D" if str(value).strip() in {"", "nan", "None"} else str(value)
        decimals = int(places or ("0" if kind == "integer" else "2"))
        scaled = number / _AMOUNT_SCALES.get(kind, 1)
        if abs(round(scaled, decimals)) >= 1000:
            # Four or more integer digits: decimals add width, not information,
            # and push a 13-month table onto two slides.
            decimals = 0
        if (kind == "percent" or kind in _AMOUNT_SCALES) and scaled and round(scaled, decimals) == 0:
            sign = "<" if scaled > 0 else ">−"
            return ("R$ " if kind == "money" else "") + sign + _br(10 ** -decimals, decimals) + (
                "%" if kind == "percent" else " MM" if kind == "money" else "")
        if kind == "money":
            return f"R$ {_br(scaled, decimals)} mm"
        return _br(scaled, decimals) + ("%" if kind == "percent" else "")
    text = str(value).strip()
    return text if text and text not in {"nan", "None", "<NA>", "NaT"} else "N/D"


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean(text: object) -> str:
    """PowerPoint refuses control characters that come with copied clauses."""
    return _CONTROL.sub("", str(text))


def _display_text(value: object) -> str:
    """Clean typography only in the displayed copy. Source keys stay intact."""
    text = re.sub(r"\bFidc(s?)\b", r"FIDC\1", _clean(value))
    text = re.sub(r"\( +", "(", text)
    text = re.sub(r" +\)", ")", text)
    text = re.sub(r"R\$ (?:milhões|mm)\b", "R$ MM", text)
    return re.sub(r"(?<=\d) mm\b", " MM", text)


_FINANCIAL_UNIT = re.compile(r"R\$ (?:MM\b|[<>]?[−-]?\d[\d.,]*(?: (?:mil|MM|bi)\b)?)|"
                             r"(?:\d[\d.,]*)?% a\.a\.|\d[\d.,]* p\.p\.|vs\. \d[\d.,]*%|"
                             r"\b[Mm]ezanino [A-Z]\b")


def _keep_units(text: str, width: float, size: float, *, bold: bool) -> str:
    """Keep related tokens together only in cells that can wrap."""
    if " " not in text or text_width(text, size, bold=bold) + 14 <= width:
        return text
    parts = text.split(" · ")
    if len(parts) == 2 and all("R$ " in p and text_width(p, size, bold=bold) + 14 <= width for p in parts):
        return "\n".join(parts)

    def bind(match):
        unit = match.group()
        return unit.replace(" ", "\xa0") if text_width(unit, size, bold=bold) + 14 <= width else unit

    return _FINANCIAL_UNIT.sub(bind, text)


def _rgb(value: str) -> RGBColor:
    return RGBColor.from_string(value.lstrip("#"))


def _text(slide, text: str, x: float, y: float, w: float, h: float, *, size: float,
          style: PortfolioPptStyle, bold: bool = False, color: str | None = None,
          align=PP_ALIGN.LEFT, wrap: bool = True, font=None):
    shape = slide.shapes.add_textbox(Pt(x), Pt(y), Pt(w), Pt(h))
    shape.name = "Texto" if not bold else "Título"
    frame = shape.text_frame
    frame.clear()
    frame.word_wrap = wrap
    frame.auto_size = MSO_AUTO_SIZE.NONE
    frame.margin_left = frame.margin_right = frame.margin_top = frame.margin_bottom = 0
    for index, line in enumerate(_display_text(text).split("\n")):
        paragraph = frame.paragraphs[0] if index == 0 else frame.add_paragraph()
        paragraph.alignment = align
        paragraph.space_after = paragraph.space_before = Pt(0)
        paragraph.line_spacing = 1.05
        run = paragraph.add_run()
        run.text = line
        run.font.name = font or style.font
        run.font.size = Pt(size)
        run.font.bold = bold
        run.font.color.rgb = _rgb(color or style.text)
    return shape


def _lines(text: object, width: float, size: float, *, bold: bool = False) -> list[str]:
    # Conservative fit, including legal names and long documentary clauses.
    # Bold labels (first column, headers) are wider, often in capitals.
    capacity = max(5, int((width - 12) / (size * (0.56 if bold else 0.49))))
    return [line for paragraph in str(text).split("\n")
            for line in (textwrap.wrap(paragraph, capacity, break_long_words=True,
                                      break_on_hyphens=False) or [""])]


#: Lines between the context and the content of a slide.
READING_LINES = 2


def _measured_lines(text: str, width: float, size: float, *, bold: bool = False) -> int:
    """Lines a sentence takes, by the real width of its words."""
    count, used = 1, 0.0
    space = text_width(" ", size, bold=bold)
    for word in text.split(" "):
        needed = text_width(word.replace("\xa0", " "), size, bold=bold)
        if used and used + space + needed > width:
            count, used = count + 1, needed
        else:
            used += needed + (space if used else 0.0)
    return count


def _balanced_reading(text: str, width: float, size: float) -> str:
    """Prefer a full sentence on each line to an orphaned word under the header."""
    if "\n" in text or text_width(text, size) <= width:
        return text
    choices = []
    for match in re.finditer(r"(?<=[.,;]) +", text):
        first, second = text[:match.start()], text[match.end():]
        if (not second or first.endswith(("p.p.", "a.a.", "Sr.", "Sra.", "cl."))
                or first.endswith(".") and re.match(r"[IVXLCDM]+\b", second)):
            continue
        a, b = text_width(first, size), text_width(second, size)
        if max(a, b) <= width * .98 and min(a, b) >= width * .20:
            choices.append((not first.endswith("."), abs(a - b), first, second))
    if not choices:
        return text
    _, _, first, second = min(choices)
    return first + "\n" + second


def _snapshot_headline(spec):
    """Only compare the current month, at the precision shown in the table."""
    if spec.title != "Snapshot" and not spec.title.startswith("Snapshot (1/"):
        return ""
    for block in spec.blocks:
        if not getattr(block, "snapshot", False) or "Var. mensal" not in block.frame:
            continue
        rows = block.frame.set_index("Indicador")
        for field, label, suffix in (("NPL > 90d ex-360", "NPL > 90d ex-360", " p.p."), ("PL total", "PL", "%")):
            if field not in rows.index:
                continue
            value, delta = (str(rows.at[field, k]) for k in ("Valor", "Var. mensal"))
            if (not re.fullmatch(r"-?[\d.]+,\d+" + re.escape(suffix), delta)
                    or value.startswith(("N/", "<", ">")) or delta.lstrip("-") == "0,0" + suffix):
                continue
            verb = "caiu" if delta.startswith("-") else "subiu"
            return f"{label} {verb} {delta.lstrip('-')} no mês, para {value}"
    return ""


def _return_headline(frame):
    """Only compare complete, unqualified rows against the same visible CDI."""
    if "Meses" in frame:
        short = sum(0 < (_number(m) or 0) < 12 for m in frame["Meses"])
        if short:
            return f"O acumulado usa menos de 12 meses em {short} {'série' if short == 1 else 'séries'}"
        return ""
    if not {"Acum. 12m (%)", "CDI 12m (%)", "Série"} <= set(frame) or "Fundo" in frame:
        return ""
    if any(re.search(r"\b(?:até|com intervalos)\b", str(name), re.I) for name in frame["Série"]):
        return ""
    rows = [(_number(a), _number(b)) for a, b in zip(frame["Acum. 12m (%)"], frame["CDI 12m (%)"])]
    if len(rows) < 2 or any(a is None or b is None for a, b in rows) or len({b for _, b in rows}) != 1:
        return ""
    above = sum(round(a, 2) > round(b, 2) for a, b in rows)
    if not above:
        return ""
    if above == len(rows):
        return f"As {above} séries superaram o CDI em 12 meses"
    return f"{above} de {len(rows)} séries {'superou' if above == 1 else 'superaram'} o CDI em 12 meses"


def _headline(spec):
    """A fact from the displayed rows. Avoid inferring growth across perimeters."""
    if change := _snapshot_headline(spec):
        return change
    if spec.title.startswith("Apêndice"):
        return ""
    for block in spec.blocks:
        data = getattr(block, "frame", None)
        if data is None:
            continue
        if spec.title == "Rentabilidade" and block.title == "Retorno acumulado por série · %":
            return _return_headline(data)
        if spec.title.startswith("Snapshot") and block.snapshot and {"Indicador", "Valor"} <= set(data):
            pl = data.loc[data["Indicador"].eq("PL total"), "Valor"]
            if len(pl) == 1 and str(pl.iloc[0]).startswith("R$"):
                return "PL de " + str(pl.iloc[0])
        if {"NPL > 90d", "Meses", "PDD / NPL"} <= set(data) and not block.title.endswith("(cont.)"):
            counts = data.set_index("NPL > 90d")["Meses"]
            if "Zero" in counts and set(counts.index) <= {"Zero", "Residual", "Material"}:
                return f"NPL > 90d ex-360 igual a zero em {counts['Zero']} de {int(counts.sum())} meses"
    for block in spec.blocks:
        for line in getattr(block, "series", ()):
            if not line.values or line.values[-1] is None:
                continue
            key = line.key.rsplit(":", 1)[-1]
            if key in {"subordinacao_total_ex360_pct", "npl_over90_ex360_pct", "npl_91_360_pct"} and (
                    spec.layout != "grid" and line.unit == "%" and block.categories):
                from services.portfolio_ppt_charts import format_value
                amount = format_value(line.values[-1], line, 2)
                if key == "npl_91_360_pct":
                    return f"Vencidos de 91 a 360 dias somam {amount} da carteira ex-360 em {block.categories[-1]}"
                metric = "Subordinação ex-360" if key == "subordinacao_total_ex360_pct" else "NPL > 90d ex-360"
                return f"{metric} de {amount} em {block.categories[-1]}"
    if spec.layout == "grid":
        for block in spec.blocks:
            line = block.series[0]
            if line.key.rsplit(":", 1)[-1] != "pl_total":
                continue
            last = next((i for i in reversed(range(len(line.values))) if line.values[i] is not None), None)
            if last is not None and line.values[last] < 0:
                return f"{block.title} registrou PL negativo em {block.categories[last]}"
    return ""


def _header(prs, spec, style: PortfolioPptStyle):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = _rgb(style.white)
    headline = _headline(spec)
    title = _display_text(spec.title)
    title_w = text_width(title, style.title_size, bold=True) * 1.08 + 20
    if title_w + text_width(headline, 14, bold=True) * 1.08 > style.content_width:
        headline = ""
    size = largest_size((title,), style.content_width / 1.05, (style.title_size, 17, 16, 15, 14, 13, 12), bold=True)
    _text(slide, title, style.margin, style.title_top, title_w if headline else style.content_width, 28,
          size=size, bold=True, color=style.ink, style=style, font=style.title_font, wrap=False)
    if headline:
        _text(slide, headline, style.margin + title_w, style.title_top + 3, style.content_width - title_w, 24,
              size=14, bold=True, color=style.ink, style=style, align=PP_ALIGN.RIGHT, font=style.title_font, wrap=False)
    _text(slide, spec.context, style.margin, style.context_top, style.content_width, 34,
          size=style.context_size, color=style.muted, style=style)
    # Between the context and the content: what the data of this slide leave
    # out, then its main figures. What does not fit stays in the notes.
    sentences = (*getattr(spec, "caveat", ()), *getattr(spec, "reading", ()))
    reading, taken, room = [], 0, style.content_width * .985
    for sentence in sentences:
        lines = _measured_lines(" ".join((*reading, sentence)), room, style.reading_size)
        if lines <= READING_LINES:
            reading.append(sentence)
            taken = lines
    if reading:
        top = style.reading_top if taken == 1 else style.reading_top - 8
        line = " ".join(reading)
        if taken == 2:
            line = _balanced_reading(line, room, style.reading_size)
        _text(slide, line, style.margin, top, style.content_width, 14 * taken,
              size=style.reading_size, color=style.text, style=style)
    source = str(spec.source or "CVM · Informe Mensal · Fundos.NET/B3")
    # The full source is retained in references and notes; this line is a reader aid.
    unique = " · ".join(dict.fromkeys(s.strip() for s in re.split(r" [·•] ", source) if s.strip()))
    parts = [unique if len(unique) <= 150 else "CVM e Fundos.NET/B3 · Documentos, datas e critérios nas notas deste slide."]
    months = re.findall(r"\b(?:jan|fev|mar|abr|mai|jun|jul|ago|set|out|nov|dez)/\d{2}\b", spec.context)
    if months and ("Informe mensal" in source or "rentabilidade por cota" in source):
        parts.append(f"Base {months[-1]}")
    if "Fundos.NET/B3" in source and "Regulamento ID " not in unique:
        dates = sorted({date for note in spec.notes for date in re.findall(r"Regulamento (\d{2}/\d{2}/\d{4})", str(note))},
                       key=lambda date: date.split("/")[::-1])
        if dates:
            versions = ", ".join(dates) if len(dates) <= 3 else f"{dates[0]} a {dates[-1]}"
            parts.append(f"Regulamento{'s' if len(dates) > 1 else ''} de {versions} · Cláusulas e páginas nas notas")
    footer = "Fonte: " + " · ".join(parts)
    _text(slide, footer.replace("\n", " "), style.margin, style.footer_top,
          style.content_width - 50, 14, size=style.footer_size, color=style.muted, style=style, wrap=False, font=style.source_font)
    _slide_number(slide, style)
    notes = [spec.context, source, *sentences, *spec.notes]
    notes.extend(note for block in spec.blocks for note in getattr(block, "notes", ()))
    slide.notes_slide.notes_text_frame.text = "\n".join(dict.fromkeys(_clean(note) for note in notes if note))
    return slide


def _slide_number(slide, style) -> None:
    """A native field: it follows the slide when the deck is reordered."""
    width = 40
    shape = _text(slide, "", style.width - style.margin - width, style.footer_top, width, 14, size=style.footer_size,
                  color=style.muted, style=style, align=PP_ALIGN.RIGHT, wrap=False)
    shape.name = "Número do slide"
    paragraph = shape.text_frame.paragraphs[0]._p
    run = paragraph.find(qn("a:r"))
    field = OxmlElement("a:fld")
    field.set("id", "{B6F15528-21DE-4FAA-801E-634DDDAF4B2B}")
    field.set("type", "slidenum")
    run.addprevious(field)
    for child in list(run):
        field.append(child)
    field.find(qn("a:t")).text = "‹nº›"
    paragraph.remove(run)


def _describe(frame, kind: str, title: str) -> None:
    """Name and alternative text: the selection pane and screen readers name
    the object instead of "Chart 7"."""
    if title:
        frame.name = f"{kind} · {title}"
        frame._element.nvGraphicFramePr.cNvPr.set("descr", _clean(title))


def _cover(prs, spec, style):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = _rgb(style.white)
    width = .58 * style.content_width
    title = _display_text(spec.title)
    size = largest_size(title.split(), width / 1.08, (32, 30, 28, 24), bold=True)
    title_lines = [""]
    for word in title.split():
        line = (title_lines[-1] + " " + word).strip()
        if title_lines[-1] and text_width(line, size, bold=True) * 1.08 > width:
            title_lines.append(word)
        else:
            title_lines[-1] = line
    # Keep a trailing quarter or series number with its name. When a
    # parenthetical qualifier fits on one line, keep it together as well.
    if len(title_lines) == 2 and (len(title_lines[1].split()) == 1
                                  or text_width(title_lines[1], size, bold=True) < width * .22):
        first, sep, qualifier = title.partition(" (")
        if sep and text_width("(" + qualifier, size, bold=True) * 1.08 <= width:
            title_lines = [first, "(" + qualifier]
        else:
            first, sep, word = title_lines[0].rpartition(" ")
            last = f"{word} {title_lines[1]}"
            if sep and text_width(last, size, bold=True) * 1.08 <= width:
                title_lines = [first, last]
    title_height = len(title_lines) * size * 1.32
    top = max(90, (style.height - title_height) / 2 - 6)
    _text(slide, "\n".join(title_lines), style.margin, top, width, title_height,
          size=size, bold=True, style=style, font=style.title_font, color=style.ink)
    context = spec.context.removeprefix("Análise da carteira · ")
    _text(slide, context, style.margin, top + title_height + 9, width, 66,
          size=15, color=style.muted, style=style)
    _text(slide, "Análise de carteira", style.margin, top - 29, width, 22,
          size=14, color=style.orange, bold=True, font=style.title_font, style=style)
    metadata = spec.metadata if isinstance(spec.metadata, (tuple, list)) else (spec.metadata,)
    # The final table carries the cut, source and coverage.
    slide.notes_slide.notes_text_frame.text = "\n".join(str(item) for item in metadata if item)


def _cover_links(prs, style):
    """Internal links to real section starts after pagination, including merged pages."""
    cover = prs.slides[0]
    destinations = {}
    shared = None
    for number, slide in enumerate(prs.slides, 1):
        if number == 1 or not len(slide.shapes):
            continue
        title = slide.shapes[0].text
        heading = re.sub(r" \(\d+/\d+\)$", "", title).split(" · ")[0]
        destinations.setdefault(heading, (number, slide))
        if heading == "Apêndice" and " · Documental" in title and shared is None:
            shared = (number, slide)
    if shared:
        if shared == destinations["Apêndice"]:
            destinations.pop("Documental", None)
            destinations["Séries mensais e documentos"] = destinations.pop("Apêndice")
        else:
            destinations["Documental"] = shared
    if not 2 <= len(destinations) <= 10:
        return
    left = style.margin + .64 * style.content_width
    width = style.content_width * .36 - 40
    step = min(41, 360 / len(destinations))
    top = (style.height - step * len(destinations)) / 2 + 7
    labels = {"Apêndice": "Séries mensais", "Documental": "Documentos"}
    for index, (title, (number, target)) in enumerate(sorted(destinations.items(), key=lambda d: d[1][0])):
        caption = labels.get(title, title)
        size = largest_size((caption,), width / 1.05, (15, 14, 13, 12, 11), bold=True)
        y = top + index * step
        for text, x, w, color in ((f"{number:02d}", left, 34, style.orange), (caption, left + 40, width, style.ink)):
            link = _text(cover, text, x, y, w, step, size=size, bold=True, font=style.title_font,
                         color=color, style=style)
            link.name = "Ir para " + caption
            link.click_action.target_slide = target


def _is_numeric_column(block, column) -> bool:
    token = block.formats.get(column, "text").split(":")[0]
    return (column in set(getattr(block, "numeric_columns", ())) or token in _NUMERIC_TOKENS
            or bool(re.fullmatch(r"[a-z]{3}/\d{2}", str(column))))


def _widest_word(values, size: float, *, bold: bool) -> float:
    """Width of the longest word of a column (cell margins included), so that
    no header breaks in the middle of a word. Codes and links may break."""
    words = (word for value in values for word in str(value).split() if len(word) <= 24)
    return max((text_width(word, size, bold=bold) for word in words), default=0) + 13


def _with_floors(widths: list[float], floors: list[float], width: float) -> list[float]:
    """Columns under their widest word take the difference from the others."""
    if sum(floors) >= width:
        return widths
    short = sum(max(0.0, floor - value) for value, floor in zip(widths, floors))
    spare = sum(max(0.0, value - floor) for value, floor in zip(widths, floors))
    if not short or not spare:
        return widths
    taken = max(0.0, short - max(0.0, width - sum(widths))) / spare
    return [max(value, floor) if value <= floor else value - (value - floor) * taken for value, floor in zip(widths, floors)]


def _table_widths(block, width: float, style) -> tuple[list[float], list[float] | None]:
    """Widths of the columns and, when the row labels would wrap with room to
    spare in the other columns, the widths that keep each label on one line."""
    columns = list(block.frame.columns)
    if len(columns) == 1:
        return [width], None
    size = style.table_min_size if getattr(block, "compact", False) or len(columns) > 11 else style.table_size
    sections = set(getattr(block, "section_rows", ()) or ())
    body = block.frame.loc[[label not in sections for label in block.frame.index]] if sections else block.frame
    floors = [max(_widest_word([column], size, bold=True),
                  _widest_word([format_cell(value, block.formats.get(column, "text")) for value in body[column]], size, bold=index == 0))
              for index, column in enumerate(columns)]
    widths = _with_floors(_natural_widths(block, width, style), floors, width)
    label = max((text_width(format_cell(value), size, bold=True) for value in body.iloc[:, 0]), default=0) + 14
    # The other columns keep the room under which the table would be split.
    roomy = [label, *(max(floor, _numeric_room(block, column, size)) for floor, column in zip(floors[1:], columns[1:]))]
    if not widths[0] < label <= .56 * width or sum(roomy) > width:
        return widths, None
    return widths, _with_floors(widths, roomy, width)


def _numeric_room(block, column, size: float) -> float:
    """Width a numeric column needs for its longest value on one line."""
    token = block.formats.get(column, "text").split(":")[0]
    month = bool(re.fullmatch(r"[a-z]{3}/\d{2}", str(column)))
    if not month and column not in block.numeric_columns and token not in _NUMERIC_TOKENS:
        return 0.0
    texts = [format_cell(value, block.formats.get(column, "text")) for value in block.frame[column]]
    # The estimate by length is generous with punctuation, as in "> 1.000
    # (out/26)": the measured width decides when it is smaller.
    needed = max((min(len(text) * size * .56 + 12, text_width(text, size) + 14) for text in texts), default=0)
    return max(48 if month else 0, needed)


def _natural_widths(block, width: float, style) -> list[float]:
    """Natural widths: about 56–110pt per numeric column and the label column
    sized by its text. Narrow tables are not stretched to the slide width;
    only wrapping text columns absorb free space."""
    columns = list(block.frame.columns)
    size = style.table_min_size if getattr(block, "compact", False) else style.table_size
    weights, wants = [], []
    for index, column in enumerate(columns):
        values = [str(column), *[format_cell(v, block.formats.get(column, "text")) for v in block.frame[column]]]
        length = max((len(value) for value in values), default=10)
        if index == 0:
            # Bold label column: same character width as the line estimate.
            natural = length * size * .56 + 14
            weights.append(min(225, max(110, natural)))
        elif _is_numeric_column(block, column):
            natural = length * size * .56 + 14
            weights.append(min(110, max(56, natural)))
        else:
            natural = length * size * .49 + 14
            weights.append(min(450, max(115, natural)))
        wants.append(max(0.0, natural - weights[-1]))
    total = sum(weights)
    if total > width:
        if all(_is_numeric_column(block, column) for column in columns[1:]):
            first = min(weights[0], width * .30)
            others = weights[1:]
            return [first, *[(width - first) * value / sum(others) for value in others]]
        # Texts wrap anyway: the label column gives way last.
        label = min(weights[0], width * .34 if len(columns) == 2 else width * .25)
        others = [width * value / total for value in weights[1:]]
        return [label, *[value * (width - label) / sum(others) for value in others]]
    spare = width - total
    hungry = [index for index, want in enumerate(wants) if want > 0 and (index == 0 or not _is_numeric_column(block, columns[index]))]
    if hungry:
        need = sum(wants[index] for index in hungry)
        for index in hungry:
            weights[index] += spare * min(1.0, need / spare) * wants[index] / need
    return weights


def _table_layout(block, width: float, style, *, compact=False):
    compact = compact or getattr(block, "compact", False)
    size = style.table_min_size if compact or len(block.frame.columns) > 11 else style.table_size
    widths, wider = _table_widths(block, width, style)
    header_height, heights = _row_heights(block, widths, size)
    if wider is not None:
        other_header, other_heights = _row_heights(block, wider, size)
        if other_header + sum(other_heights) <= header_height + sum(heights) + .1:
            widths, header_height, heights = wider, other_header, other_heights
    return widths, header_height, heights, size


def _cell_lines(text: str, width: float, size: float, *, bold: bool) -> int:
    """Allow for wide capitals in legal names as well as unbroken words."""
    if "\n" not in text and text_width(text, size, bold=bold) + 14 <= width:
        return 1
    grouped = _keep_units(_display_text(text), width, size, bold=bold)
    measured = sum(_measured_lines(line, width - 14, size, bold=bold) for line in grouped.split("\n"))
    return max(measured, len(_lines(text, width, size, bold=bold)))


def _row_heights(block, widths: list[float], size: float) -> tuple[float, list[float]]:
    header_height = max(24, max(len(_lines(col, w, size, bold=True)) for col, w in zip(block.frame.columns, widths)) * size * 1.2 + 8)
    heights = []
    sections = set(getattr(block, "section_rows", ()) or ())
    for label, row in block.frame.iterrows():
        if label in sections:  # one cell across the table
            lines = len(_lines(row.iloc[0], sum(widths), size, bold=True))
        else:
            lines = max(_cell_lines(format_cell(value, block.formats.get(col, "text")), w, size, bold=index == 0)
                        for index, (col, value, w) in enumerate(zip(block.frame.columns, row, widths)))
        # Line height ≈ 1.2 × size plus the 2pt cell margins, as rendered; a
        # lower estimate lets a long table run into the footer.
        height = max(16.5 if size <= 10 else 21, lines * size * 1.2 + 4.5)
        heights.append(height)
    return header_height, heights


def _borders(cell, style, *, header=False):
    tcpr = cell._tc.get_or_add_tcPr()
    for name in ("lnL", "lnR", "lnT", "lnB"):
        for element in list(tcpr.findall("{http://schemas.openxmlformats.org/drawingml/2006/main}" + name)):
            tcpr.remove(element)
        line = OxmlElement("a:" + name)
        line.set("w", "6350")  # 0.5pt, horizontal rule only.
        if name == "lnB" and not header:
            fill = OxmlElement("a:solidFill")
            rgb = OxmlElement("a:srgbClr")
            rgb.set("val", style.grid)
            fill.append(rgb)
        else:
            fill = OxmlElement("a:noFill")
        line.append(fill)
        tcpr.append(line)


def _row_tokens(block) -> list[dict[str, str]]:
    """Formats by row. In a monthly series the same row never mixes values
    with and without decimals: once a volume needs no decimals (four digits)
    the hundreds of that row lose them too."""
    months = [column for column in block.frame.columns if re.fullmatch(r"[a-z]{3}/\d{2}", str(column))]
    rows = []
    for _, row in block.frame.iterrows():
        tokens = {}
        for kind in {block.formats.get(column, "text") for column in months}:
            name = kind.partition(":")[0]
            if name != "number" and name not in _AMOUNT_SCALES:
                continue
            scale = _AMOUNT_SCALES.get(name, 1)
            values = [abs(number) / scale for column in months if block.formats.get(column, "text") == kind
                      and (number := _number(row[column])) is not None and number != 0]
            if values and max(values) >= 999.995 and min(values) >= 100:
                tokens.update({column: f"{name}:0" for column in months if block.formats.get(column, "text") == kind})
        rows.append(tokens)
    return rows


def _panel(slide, title, x, y, width, height, style):
    """The heading interrupts the rule. Keep the chart and its legend below it."""
    title = _display_text(title)
    frame = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Pt(x - 5), Pt(y + 5),
                                   Pt(width + 10), Pt(height - 2))
    frame.name = "Quadro · " + title
    # A theme preset can reinstate a shadow when the file is reopened.
    for preset in frame._element.xpath("./p:style"):
        frame._element.remove(preset)
    frame.adjustments[0] = min(.5, 7.2 / min(width + 10, height - 2))
    frame.fill.background()
    frame.shadow.inherit = False
    frame.line.color.rgb = _rgb(style.frame)
    frame.line.width = Pt(.75)
    size = largest_size((title,), (width - 18) / 1.06, (style.section_size, 10, 9), bold=True)
    label_w = min(width - 8, 8 + text_width(title, size, bold=True) * 1.06)
    label = _text(slide, title, x + 3, y - 3, label_w, 16, size=size, bold=True, style=style,
                  color=style.ink, font=style.title_font, wrap=False)
    label.name = "Seção · " + title
    label.fill.solid()
    label.fill.fore_color.rgb = _rgb(style.white)
    label.text_frame.margin_left = Pt(4)
    label.text_frame.vertical_anchor = MSO_ANCHOR.MIDDLE


def _table(slide, block, x, y, width, *, style, compact=False, available=None, layout=None):
    widths, header_h, heights, size = layout or _table_layout(block, width, style, compact=compact)
    if width > sum(widths) and (width <= _half(style) + 1 or available or sum(widths) > .72 * width):
        widths = [w * width / sum(widths) for w in widths]
    if available and heights:
        extra = max(0, available - (22 if block.title else 0) - header_h - sum(heights))
        heights = [height + min(20., extra / len(heights)) for height in heights]
    width = sum(widths)
    if block.title:
        _panel(slide, block.title, x, y, width, 22 + header_h + sum(heights), style)
        y += 22
    tokens = _row_tokens(block)
    frame = slide.shapes.add_table(len(block.frame) + 1, len(block.frame.columns),
                                   Pt(x), Pt(y), Pt(width), Pt(header_h + sum(heights)))
    _describe(frame, "Tabela", block.title)
    table = frame.table
    table.first_row = table.horz_banding = table.vert_banding = False
    for column, column_width in zip(table.columns, widths):
        column.width = Pt(column_width)
    for row, height in zip(table.rows, [header_h, *heights]):
        row.height = Pt(height)
    numeric = set(getattr(block, "numeric_columns", ()))
    sections = set(getattr(block, "section_rows", ()) or ())
    colors = getattr(block, "cell_colors", {}) or {}
    fills = getattr(block, "cell_fills", {}) or {}
    values = [list(block.frame.columns), *block.frame.values.tolist()]
    # A snapshot normally places the current value before its variations.
    # A two-month comparison is chronological, with the latest month last.
    emphasis = None
    if getattr(block, "snapshot", False):
        emphasis = "Valor" if "Valor" in block.frame else block.frame.columns[-1]
    for row_index, row_values in enumerate(values):
        for column_index, (column, value) in enumerate(zip(block.frame.columns, row_values)):
            cell = table.cell(row_index, column_index)
            token = block.formats.get(column, "text")
            heading = row_index > 0 and block.frame.index[row_index - 1] in sections
            text = _display_text(value if row_index == 0 or heading else format_cell(value, tokens[row_index - 1].get(column, token)))
            bold = row_index == 0 or column_index == 0 or column == emphasis
            cell.text = _keep_units(text, widths[column_index], size, bold=bold)
            cell.fill.solid()
            tint = fills.get((block.frame.index[row_index - 1], str(column))) if row_index else None
            # A matrix with intensity keeps a white ground: no banding under the tints.
            band = style.white if fills else style.stripe
            cell.fill.fore_color.rgb = _rgb(style.ink if row_index == 0 else tint or (band if row_index % 2 == 0 else style.white))
            cell.margin_left = cell.margin_right = Pt(6)
            cell.margin_top = cell.margin_bottom = Pt(2)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.text_frame.word_wrap = True
            cell.text_frame.auto_size = MSO_AUTO_SIZE.NONE
            is_numeric = column in numeric or token.split(":")[0] in _NUMERIC_TOKENS
            if row_index and is_numeric:
                cell.text_frame.word_wrap = False
            for paragraph in cell.text_frame.paragraphs:
                paragraph.alignment = PP_ALIGN.RIGHT if column_index > 0 and is_numeric else PP_ALIGN.LEFT
                paragraph.space_before = paragraph.space_after = Pt(0)
                paragraph.line_spacing = 1.02
                if not paragraph.runs:
                    paragraph.font.size = Pt(size)  # an empty cell would take 18pt and stretch the row
                for run in paragraph.runs:
                    run.font.name = style.font
                    run.font.size = Pt(size)
                    run.font.bold = bold
                    color = colors.get((block.frame.index[row_index - 1], column), style.text) if row_index else style.white
                    color = {"good": style.good, "bad": style.bad, "neutral": style.muted}.get(color, color)
                    run.font.color.rgb = _rgb(style.white if row_index == 0 else color)
            _borders(cell, style, header=row_index == 0)
    for row_index, label in enumerate(block.frame.index, start=1):
        if label in sections:
            # A theme heading inside the table: one bold cell across the row.
            for column_index in range(len(widths)):
                cell = table.cell(row_index, column_index)
                cell.fill.solid()
                cell.fill.fore_color.rgb = _rgb("F2F2F2")
                for paragraph in cell.text_frame.paragraphs:
                    for run in paragraph.runs:
                        run.font.bold = True
            if len(widths) > 1:
                table.cell(row_index, 0).merge(table.cell(row_index, len(widths) - 1))
    return header_h + sum(heights) + (22 if block.title else 0)


def _axis_bounds(values):
    lo, hi = min(values), max(values)
    raw = (hi - lo) / 5
    power = 10 ** math.floor(math.log10(raw))
    step = next(factor * power for factor in (1, 2, 2.5, 5, 10) if factor * power >= raw)
    lower, upper = math.floor(lo / step) * step, math.ceil(hi / step) * step
    # A line hugging the frame (e.g. a large initial fall in PL) reads
    # like a flat baseline. Leave a small margin on both sides of the series.
    if upper - hi <= .04 * (hi - lo):
        upper += step
    if lo - lower <= .04 * (hi - lo) and lo != 0:
        lower -= step
    if lo >= 0:
        lower = max(0, lower)
    decimals = max(0, -math.floor(math.log10(step)))
    if not math.isclose(step * 10 ** decimals, round(step * 10 ** decimals)):
        decimals += 1
    return lower, upper, step, decimals


def _axis_cap(values, minimum=8):
    """Cap the axis when one or two spikes flatten the rest of the series
    (e.g. a coverage ratio over a near-zero denominator). Outliers lie beyond
    the Tukey far-out fence (3×IQR) of the remaining values and are at least
    1.5× the highest of them. The fence is measured without the candidates,
    so two spikes in a short series cannot hide each other."""
    finite = sorted(v for v in values if v is not None)
    if len(finite) < minimum:
        return None
    for count in (2, 1):
        regular, outliers = finite[:-count], finite[-count:]
        q1, q3 = regular[len(regular) // 4], regular[(3 * len(regular)) // 4]
        fence = q3 + 3 * (q3 - q1)
        if regular[-1] > 0 and outliers[0] > fence and outliers[0] >= 1.5 * regular[-1]:
            _, upper, _, _ = _axis_bounds([regular[0], regular[-1] * 1.1])
            if regular[-1] > .88 * upper:
                _, upper, _, _ = _axis_bounds([0, regular[-1] * 1.2])
            return upper
    return None


def _bar_cap(values):
    """Limit for the bars when the longest is several times the second: a
    junior class that returned 850% leaves the others as slivers."""
    longest = sorted((v for v in values if v is not None and v > 0), reverse=True)
    if len(longest) < 3 or longest[0] < 8 * longest[1]:
        return None
    return _axis_bounds([0, longest[1] * 1.25])[1]


def _flat_reading(spec, values, months):
    """A single rounded label can hide a range, or a tiny positive balance."""
    from services.portfolio_ppt_charts import format_value, places

    valid = [(m, v) for m, v in zip(months, values, strict=True) if v is not None]
    low, high = min(v for _, v in valid), max(v for _, v in valid)
    digits = max(spec.decimals, places(spec, values))

    def label(v):
        text = format_value(v, spec, digits)
        if spec.unit == "R$ mm":
            return f"R$ {text} MM"
        return text if spec.unit == "%" else f"{text} {spec.unit}"

    if len(valid) == 1:
        return f"{label(low)} em {valid[0][0]} (1 observação)"
    partial = len(valid) < len(values)
    if low == high:
        qualifier = "nas observações disponíveis" if partial else "no período"
        return f"{label(low)}, constante {qualifier}"
    while digits < 4 and label(low) == label(high):
        digits += 1
    first, last = label(low), label(high)
    if first == last:
        span = first if first.startswith(("<", ">")) else f"cerca de {first}"
    elif low == 0 and last.startswith("<"):
        span = f"máximo {last}"
    else:
        span = f"{first} a {last}"
    return span + (" nos meses informados" if partial else "")


def _chart_notes(block):
    """Sentences printed above the plot: constant series, empty series and a
    capped axis. They are computed before drawing so paired panels can share
    one band and start their plots at the same height."""
    series = [(s, [_number(v) for v in s.values]) for s in block.series]
    variable = [(s, vals) for s, vals in series
                if s.reference or s.varies
                or (block.kind == "bar" and any(v is not None for v in vals))
                # A constant part still belongs to the column it completes.
                or (block.kind == "stacked" and any(vals))]
    lines = []
    for spec, vals in series:
        if spec.reference or (spec, vals) in variable:
            continue
        if any(v is not None for v in vals):
            lines.append(f"{spec.label}: {_flat_reading(spec, vals, block.categories)}.")
        else:
            lines.append(f"Sem dados: {spec.label}.")
    cap = None
    # Only a single series of columns is capped: the cut column stays inside
    # the plot. A capped line would leave the plot area.
    if block.kind == "column" and len(variable) == 1:
        drawn = [v for s, vals in variable if not s.reference for v in vals if v is not None]
        # A single column series caps from six months: a spike there
        # flattens every other bar.
        # Preserve the magnitude of real changes in balances, particularly
        # the most recent month. Only ratio plots use the outlier fence.
        cap = _axis_cap(drawn, 6) if block.unit == "%" else None
        limit = getattr(block, "limit", None)
        if limit is not None and drawn and max(drawn) > limit:
            # Ten times is a readability aid for an isolated peak. When
            # high coverage persists, a flat ceiling hides the trend.
            outside = sum(v > limit for v in drawn)
            if outside <= 2 and 3 * outside <= len(drawn) and not any(.88 * limit < v <= limit for v in drawn):
                cap = min(cap or limit, limit)
        if cap is not None:
            # Keep the full scale if ordinary months still reach a third
            # of the peak. Only genuine spikes warrant a cut column.
            regular = max((v for v in drawn if v <= cap), default=0.)
            if cap >= max(drawn) or max(drawn) <= 3 * regular:
                cap = None
    elif block.kind == "bar":
        cap = _bar_cap([v for _, vals in variable for v in vals])
        # The common comparison may be a category or a separate series.
        # Keep the entire CDI bar even when the series barely earned a return.
        if cap is not None and any(v is not None and v > cap and
                (s.key == "cdi_12m" or str(block.categories[i]).startswith("CDI"))
                for s, vals in variable for i, v in enumerate(vals)):
            cap = None
    if cap is not None:
        peaks = [(v, block.categories[i], s) for s, vals in variable if not s.reference
                 for i, v in enumerate(vals) if v is not None and v > cap]
        if peaks:
            show = lambda v, s: f"{_br(v, 0 if v >= 1000 else s.decimals)}{'%' if s.unit == '%' else ''}"  # noqa: E731
            places = 0 if cap >= 10 and float(cap).is_integer() else 1 if cap >= 1 else 2
            while places < 6 and not math.isclose(round(cap, places), cap):
                places += 1
            text = f"Eixo limitado a {_br(cap, places)}{'%' if block.unit == '%' else ''}. "
            if block.kind == "bar" and len(peaks) <= 2:
                text += " e ".join(f"{month} ({show(v, s)})" for v, month, s in peaks)
                text += " supera esse limite" if len(peaks) == 1 else " superam esse limite"
            elif len(peaks) == 1:
                v, month, s = peaks[0]
                text += f"A coluna hachurada indica {show(v, s)} em {month}"
            elif len(peaks) == 2:
                text += "Colunas hachuradas em " + " e ".join(f"{month} ({show(v, s)})" for v, month, s in peaks)
            else:
                v, month, s = max(peaks, key=lambda item: item[0])
                if block.kind == "bar":
                    text += f"{len(peaks)} séries superam esse limite. O maior retorno foi de {show(v, s)} em {month}"
                else:
                    text += f"O limite foi superado em {len(peaks)} meses, com pico de {show(v, s)} em {month}"
            lines.append(text + ".")
    lines.extend(getattr(block, "caption", ()))
    return variable, lines, cap


def _steady(values, lo, hi, *, floor=.1):
    """Bound the zoom on nearly constant values."""
    level = max(abs(v) for v in values)
    missing = floor * level - (hi - lo)
    return (lo, hi) if missing <= 0 else (max(0, lo - missing / 2) if lo >= 0 else lo - missing / 2, hi + missing / 2)


def _band_height(lines, width):
    return len(_lines("\n".join(lines), width, 10)) * 13 + 4 if lines else 0


def _chart_band(block, width, *, compact=False):
    """Space between the title row and the plot: legend row and notes."""
    from services import portfolio_ppt_charts as charts

    variable, lines, _ = _chart_notes(block)
    return charts.legend_band(block, variable, width, compact=compact) + _band_height(lines, width)


def _kpi(slide, block, x, y, width, height, style):
    _panel(slide, block.title, x, y, width, height, style)
    lines = _lines(block.text, width - 16, 11)
    _text(slide, "\n".join(lines), x + 8, y + 16, width - 16, min(height - 18, len(lines) * 16),
          size=11, color=style.text, style=style)


def _isolated_arrears_peak(block):
    """A single large delinquency month can make the rest look like zero.

    Keep both buckets and the unrounded sum. Never add a missing bucket
    as zero or infer a total from the rounded values printed in the table.
    """
    if (block.kind != "stacked" or block.unit != "%" or block.axis_range or len(block.series) != 2
            or {s.key.rsplit(":", 1)[-1] for s in block.series} != {"npl_1_90_pct", "npl_91_360_pct"}):
        return ()
    totals = tuple(None if a is None or b is None else a + b
                   for a, b in zip(block.series[0].values, block.series[1].values, strict=True))
    known = sorted(v for v in totals if v is not None)
    if len(known) < 6 or known[-2] <= 0 or known[-1] <= 10 * known[-2]:
        return ()
    return (*block.series, replace(block.series[0], label="1–360 dias", values=totals))


def _monthly_percentages(slide, block, x, y, width, height, style):
    """Use editable rows for composition and nearly constant monthly percentages.

    Two native tables avoid a second wall of near-identical stacked columns.
    Longer histories fall back to the full native chart without skipping dates.
    """
    from services.portfolio_ppt_content import TableBlock, _shown_pct

    months = block.categories
    if not 1 <= len(months) <= 14 or len(set(months)) != len(months) or block.caption:
        return False
    composition = block.kind == "composition"
    arrears = _isolated_arrears_peak(block)
    if not composition and not arrears:
        if (block.unit != "%" or block.kind != "line" or block.axis_range or len(block.series) != 1
                or block.series[0].reference or not block.series[0].varies):
            return False
        values = [v for v in block.series[0].values if v is not None]
        if max(values) - min(values) >= .002 * max(map(abs, values)):
            return False
    step = len(months) if len(months) <= 7 else math.ceil(len(months) / 2)
    parts = []
    for start in range(0, len(months), step):
        keys = months[start:start + step]
        records = [[line.label, *("N/D" if v is None else _shown_pct(v, max(1, line.decimals) if composition else 2)
                                   for v in line.values[start:start + step])] for line in (arrears or block.series)]
        header = "Classe" if composition else "Faixa" if arrears else "Indicador"
        part = TableBlock("", pd.DataFrame(records, columns=(header, *keys)), numeric_columns=keys, compact=True)
        parts.append(part)
    gap = 7
    room = (height - 20 - (len(parts) - 1) * gap) / len(parts)
    if any(_measure(part, width, style, True) > room or
           any(text_width(v, style.table_min_size) + 13 > col_w
               for key, col_w in zip(part.numeric_columns, _table_layout(part, width, style)[0][1:])
               for v in part.frame[key]) for part in parts):
        return False
    _panel(slide, block.title, x, y, width, height, style)
    for i, part in enumerate(parts):
        _table(slide, part, x, y + 18 + i * (room + gap), width, style=style, available=room, compact=True)
        _describe(slide.shapes[-1], "Tabela", f"{block.title} · {part.numeric_columns[0]}–{part.numeric_columns[-1]}")
    return True


def _fund_scale(block):
    """Use BRL thousands (or BRL) for an entire small balance series.

    Shared ratio axes and the values in the analytical model stay untouched.
    The workbook records the unit actually used by its chart.
    """
    if block.unit != "R$ mm" or block.axis_range or len(block.series) != 1:
        return block
    line, = block.series
    peak = max((abs(v) for v in line.values if v is not None), default=0.)
    if not 0 < peak < 1:
        return block
    unit, factor = ("R$ mil", 1_000) if peak >= .001 else ("R$", 1_000_000)
    scaled = replace(line, unit=unit, label=f"{line.label} ({unit})",
                     values=tuple(None if v is None else v * factor for v in line.values))
    return replace(block, unit=unit, series=(scaled,))


def _fund_reading(slide, block, variable, x, y, width, style):
    """Latest reported value and its own date, outside the line plot."""
    from services.portfolio_ppt_charts import format_value, places

    line, values = variable[0]
    observations = [(m, v) for m, v in zip(block.categories, values, strict=True) if v is not None]
    month, value = observations[-1]
    digits = max(line.decimals, places(line, values))
    unit = {"R$ mm": " MM", "R$ mil": " mil", "R$": "", "%": ""}.get(line.unit, " " + line.unit)
    money = line.unit.startswith("R$")
    # A fund can finish below R$ 1 MM after a much larger opening balance.
    # Preserve the sign and precision of the close in the same unit as the plot.
    if money and 0 < abs(value) < 1:
        digits = max(digits, min(8, 1 - math.floor(math.log10(abs(value)))))
    number = format_value(abs(value) if money else value, line, digits)
    if money:
        number = ("−" if value < 0 else "") + "R$ " + number
    label = number + unit
    size = largest_size((label,), width - 53, (14, 13, 12, 11, 10), bold=True)
    value_w = min(width - 42, text_width(label, size, bold=True) * 1.09 + 5)
    _text(slide, label, x + 6, y, value_w, 19, size=size, bold=True, color=style.bad if money and value < 0
          else style.ink, style=style, wrap=False, font=style.title_font)
    _text(slide, month, x + value_w + 6, y + size - 10, width - value_w - 8, 14, size=10,
          color=style.muted, style=style, wrap=False)
    # One early step can obscure the whole subsequent trajectory. Label the
    # first point after it while keeping the actual endpoints on the axis.
    detail = ""
    if len(observations) >= 5 and money:
        first, second, *rest = (v for _, v in observations)
        if abs(second - first) > 5 * (max([second, *rest]) - min([second, *rest])):
            detail = f"R$ {_br(second, digits)}{unit} em {observations[1][0]}"
    elif block.axis_range and not block.caption:
        # An extra caption row here would shrink just one of the shared axes.
        points = [v for _, v in observations]
        if 0 < max(points) - min(points) < .05 * (max(block.axis_range) - min(block.axis_range)):
            detail = _flat_reading(line, values, block.categories).removesuffix(" nos meses informados")
    if detail and text_width(detail, 10) * 1.08 < width - value_w - 61:
        _text(slide, detail, x + value_w + 50, y + size - 10, width - value_w - 56, 14,
              size=10, color=style.muted, style=style, align=PP_ALIGN.RIGHT, wrap=False)


def _dated_heading(block, variable):
    """A highlighted point before a gap belongs to its month, not the last tick.

    Keep the full calendar. The last visible data point can be followed by
    several missing months, even when the benchmark continues to the end.
    """
    if block.kind == "bar" or not block.categories:
        return block.title
    last = max((i for s, values in variable if not s.reference
                for i, value in enumerate(values) if value is not None), default=-1)
    if 0 <= last < len(block.categories) - 1 and re.fullmatch(r"[a-z]{3}/\d{2}", block.categories[last]):
        title = re.sub(r" · até [a-z]{3}/\d{2}$", "", block.title)
        return f"{title} · até {block.categories[last]}"
    return block.title


def _chart(slide, block, x, y, width, height, style, *, band=None, compact=False):
    """One native chart with title, legend and selected value labels. ``compact``: a small multiple, latest value only."""
    from services import portfolio_ppt_charts as charts

    block = replace(block, title=_display_text(block.title))
    if not compact and _monthly_percentages(slide, block, x, y, width, height, style):
        return
    if block.kind == "composition":
        block = replace(block, kind="stacked")
    if compact:
        block = _fund_scale(block)
    variable, lines, cap = _chart_notes(block)
    if not compact:  # small multiples already date the value next to the number
        block = replace(block, title=_dated_heading(block, variable))
    notes_height = _band_height(lines, width - 10)
    legend = charts.legend_band(block, variable, width - 6, compact=compact)
    band = max(band or 0, legend + notes_height)
    _panel(slide, block.title, x, y, width, height, style)
    if not [s for s, _ in variable if not s.reference]:
        # Nothing to draw: the title and the sentences say why.
        if lines:
            # The title of a small multiple is the fund: the sentence below
            # does not say it again.
            said = [line.removeprefix(f"{block.title}: ") for line in lines] if compact else lines
            said = [line[:1].upper() + line[1:] for line in said]
            _text(slide, "\n".join(_lines("\n".join(said), width, 10)), x, y + (18 if compact else 24), width, notes_height,
                  size=10, color=style.muted, style=style)
        return
    inset = 15
    if compact and len(variable) == 1:
        _fund_reading(slide, block, variable, x, y + inset, width, style)
        inset += 22
    if lines:
        _text(slide, "\n".join(_lines("\n".join(lines), width - 10, 10)), x + 5, y + inset, width - 10,
              notes_height, size=10, color=style.muted, style=style)
    inset += notes_height
    x, y, width, height = x + 3, y + inset, width - 6, height - inset - 3
    top = band - notes_height + 7
    before = len(slide.shapes)
    colors = lambda spec: series_color(spec.key, style)  # noqa: E731
    if block.kind == "bar":
        _bar_chart(slide, block, variable, x, y, width, height, style, top=top, cap=cap)
    elif block.kind in {"column", "stacked"}:
        charts.column_chart(slide, block, variable, x, y, width, height, colors=colors, font=style.font, top=top, cap=cap)
    else:
        values = [v for s, vals in variable if not s.reference for v in vals if v is not None]
        references = [v for s, vals in variable if s.reference for v in vals if v is not None]
        if cap is not None:
            values = [v for v in values if v <= cap]
        if references and cap is None:
            values = [*values, *references]
        if cap is None and getattr(block, "axis_range", ()):
            values = [*values, *block.axis_range]
        floor = .04 if compact and not block.axis_range else .1
        lo, hi, step, decimals = _axis_bounds(_steady(values, min(values), max(values), floor=floor))
        if block.unit == "%" and max(values) <= 100 and hi > 100:
            hi = 100  # a share of the whole has no room above it
        if cap is not None:
            hi = max(hi, cap)
        charts.line_chart(slide, block, variable, x, y, width, height, colors=colors, font=style.font, top=top,
                          bounds=(lo, hi, step, decimals), cap=cap, compact=compact)
    for shape in list(slide.shapes)[before:]:
        if shape.has_chart:
            _describe(shape, "Gráfico", block.title)


def _bar_chart(slide, block, variable, x, y, width, height, style, *, top, cap=None):
    """Horizontal bars (one category per share series), CDI in grey. A bar
    beyond ``cap`` is cut; the note under the title has its value."""
    from services import portfolio_ppt_charts as charts

    data = CategoryChartData()
    data.categories = list(block.categories)
    for spec, vals in variable:
        data.add_series(spec.label, vals)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.BAR_CLUSTERED, Pt(x), Pt(y), Pt(width), Pt(height), data).chart
    charts.chart_legend(chart, charts.series_names(block, variable), width, height, style.font)
    chart.font.name, chart.font.size = style.font, Pt(9)
    plot = chart.plots[0]
    plot.gap_width = 50
    plot.overlap = -10
    values = [v for _, vals in variable for v in vals if v is not None]
    lo, hi, _, _ = _axis_bounds([min(0, *values) * 1.25, cap or max(0, *values) * 1.18 or 1])  # room for the labels
    if cap is not None:
        hi = cap
    charts.hide_value_axis(chart, lo, hi)
    category = chart.category_axis
    category.reverse_order = True  # first series on top, as in the table
    category.tick_labels.font.size = Pt(9)
    category.tick_labels.font.name = style.font
    category.format.line.color.rgb = _rgb(charts.GREY_LIGHT)
    category.major_tick_mark = XL_TICK_MARK.NONE
    # Names stay at the edge: next to the zero line a loss would cover them.
    category.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    charts.plot_layout(chart, width=width, height=height, top=top, left=90.0, right=40.0, bottom=8.0)
    palette = {"return_12m": charts.ORANGE, "cdi_12m": charts.GREY}
    for native, (spec, vals) in zip(chart.series, variable):
        color = palette.get(spec.key, charts.GREY_DARK)
        native.invert_if_negative = False  # absent, PowerPoint paints losses white
        native.format.fill.solid()
        native.format.fill.fore_color.rgb = _rgb(color)
        for index, category_label in enumerate(block.categories):
            if str(category_label).startswith("CDI"):
                point = native.points[index]
                point.format.fill.solid()
                point.format.fill.fore_color.rgb = _rgb(charts.GREY)
        last = max((i for i, v in enumerate(vals) if v is not None), default=None)
        if last is not None:
            # Every bar labelled; no "latest" among series of one date.
            decimals = charts.places(spec, vals)
            charts.label_series(native._element, len(vals), fmt=charts.number_format("%", decimals), position="outEnd",
                                color=charts.label_color(color), font=style.font, highlight=None, last=-1,
                                texts=[charts.format_value(v, spec, decimals) if v is not None else None for v in vals],
                                hidden={i for i, v in enumerate(vals) if cap is not None and v is not None and v > cap})


def _fits_horizontally(block, width, style):
    widths, _, _, size = _table_layout(block, width, style)
    return all(allotted + .01 >= _numeric_room(block, column, size) for column, allotted in zip(block.frame.columns, widths))


def _table_chunks(block, style, width=None, height=None):
    """Pieces of a table that fit one slide each. A continuation of one or
    two rows is avoided by trying the compact font first."""
    # Recheck the remainder as well. It may have lost its only populated
    # row for one or more months at a vertical break on the previous page.
    if block.numeric_columns or block.title.startswith(("Ficha dos fundos", "Emissões documentadas")):
        block = _visible_slice(block, remove_rows=True)
        if block is None:
            return []
    chunks = list(_split_table(block, style, width, height))
    if (len(chunks) >= 2 and len(chunks[-1].frame) <= 2 and not getattr(block, "compact", False)
            and list(chunks[-1].frame.columns) == list(block.frame.columns)):
        compact = list(_split_table(replace(block, compact=True), style, width, height))
        if len(compact) < len(chunks):
            return compact
    return chunks


#: A continuation shows at least this many rows.
MIN_CONTINUED_ROWS = 3


def _clean_break(frame, start, end, sections):
    """Where a table may stop: never right after a heading, never between a
    row and its "↳" detail, never leaving one or two rows for the next slide."""
    total, first = len(frame), start + 1
    labels = list(frame.index)
    if end < total and total - end < MIN_CONTINUED_ROWS and end - start > 2 * MIN_CONTINUED_ROWS:
        end = total - MIN_CONTINUED_ROWS
    while first < end < total and (labels[end - 1] in sections or str(frame.iat[end, 0]).lstrip().startswith("↳")):
        end -= 1
    return end


def _visible_slice(block, *, remove_rows: bool):
    """Remove unavailable cells only when every series/date in this piece is missing.

    Row identities and section headers are preserved. Chart gaps are unaffected.
    """
    from services.portfolio_ppt_content import _is_missing, _omittable_columns

    frame = block.frame
    if frame.empty or len(frame.columns) <= block.key_columns:
        return block
    sections = set(block.section_rows)
    names = list(frame.columns[block.key_columns:])
    data = frame.loc[~frame.index.isin(sections), names]
    missing = data.map(_is_missing)
    omitted = []
    if remove_rows:
        redundant = missing.all(axis=1) & ~data.index.isin(block.keep_rows)
        if redundant.all():
            return None
        if redundant.any():
            removed = data.index[redundant]
            omitted.append("Linhas sem dados neste quadro: " + ", ".join(map(str, frame.loc[removed].iloc[:, 0])))
            frame = frame.drop(index=removed)
            # Drop the heading too if no rows in this section survived.
            if sections:
                labels = frame.index.tolist()
                orphaned = [label for pos, label in enumerate(labels) if label in sections and
                            (pos + 1 == len(labels) or labels[pos + 1] in sections)]
                frame = frame.drop(index=orphaned)
    # A numeric date column or an explicit placeholder is expendable. Do not
    # discard a legal classification when its only value is "not applicable".
    empty = [col for col in names if missing[col].all() and
             (col in block.numeric_columns or data[col].isna().any()
              or data[col].isin(["N/D", "Não localizado", ""]).any())]
    empty = _omittable_columns(block, empty)
    if empty and len(empty) < len(names):
        omitted.append("Colunas sem dados neste quadro: " + ", ".join(map(str, empty)))
        frame = frame.drop(columns=empty)
    if not omitted:
        return block
    return replace(block, frame=frame, notes=(*block.notes, *omitted),
                   numeric_columns=tuple(c for c in block.numeric_columns if c in frame))


def _split_table(block, style, width=None, height=None):
    width = width or style.content_width
    height = height or style.content_bottom - style.content_top
    columns = list(block.frame.columns)
    # Repeat the identity column when a dense matrix needs another page.
    # One short text column (e.g. a position month) does not make a table textual.
    textual = [column for column in columns[1:] if not _is_numeric_column(block, column)]
    mostly_numeric = not textual or (len(textual) == 1 and block.frame[textual[0]].map(lambda value: len(str(value))).max() <= 16)
    from services.portfolio_ppt_content import YEAR_COLUMNS

    max_columns = style.month_columns + 1 + len({*YEAR_COLUMNS} & {*columns}) if len(columns) > 10 or mostly_numeric else 7
    # The value and its variations are read together: a snapshot wraps its
    # labels, it is never cut between columns.
    while max_columns > 2 and not getattr(block, "snapshot", False) and not _fits_horizontally(
            replace(block, frame=block.frame.loc[:, columns[:max_columns]]), width, style):
        max_columns -= 1
    if len(columns) <= max_columns:
        groups = [columns]
    else:
        # Even groups (7 + 6, never 12 + 1); the identity column repeats.
        keys = max(1, min(getattr(block, "key_columns", 1), max_columns - 1))
        body = columns[keys:]
        count = math.ceil(len(body) / (max_columns - keys))
        size = math.ceil(len(body) / count)
        groups = [[*columns[:keys], *body[i:i + size]] for i in range(0, len(body), size)]
    yielded = 0

    def continued(segment):
        # A table that goes on in another place says so; two pieces of the
        # same table never repeat the same subtitle.
        nonlocal yielded
        yielded += 1
        if yielded > 1 and segment.title and not segment.title.endswith("(cont.)"):
            return replace(segment, title=f"{segment.title} (cont.)")
        return segment

    sections = set(getattr(block, "section_rows", ()) or ())

    def piece(frame, start, end):
        # A continuation repeats the heading its first row belongs to.
        rows = frame.iloc[start:end]
        if start and sections and frame.index[start] not in sections:
            above = [label for label in frame.index[:start] if label in sections]
            if above:
                return pd.concat([frame.loc[[above[-1]]], rows])
        return rows

    for cols in groups:
        selected = replace(block, frame=block.frame.loc[:, cols])
        # Observations in only one horizontal slice must not create an
        # entirely unavailable row in the others. Keep original row IDs.
        if len(groups) > 1:
            selected = _visible_slice(selected, remove_rows=True)
            if selected is None:
                continue
            cols = list(selected.frame.columns)
        start = 0
        while start < len(selected.frame):
            end = start
            for candidate_end in range(start + 1, len(selected.frame) + 1):
                candidate = replace(selected, frame=piece(selected.frame, start, candidate_end))
                widths, header_h, heights, _ = _table_layout(candidate, width, style)
                if header_h + sum(heights) + (22 if block.title else 0) <= height:
                    end = candidate_end
                else:
                    break
            if end > start:
                end = _clean_break(selected.frame, start, end, sections)
                # Give the last continuation of a long monthly series
                # comparable space. Recheck the height after wrapping names.
                if (("Retorno mensal por série" in selected.title or selected.title.startswith("PL por classe no informe de cotas · "))
                        and not sections
                        and 0 < len(selected.frame) - end <= 4 and end - start >= 12):
                    middle = (start + len(selected.frame) + 1) // 2
                    tail = replace(selected, frame=selected.frame.iloc[middle:])
                    if _measure(tail, width, style, tail.compact) <= height:
                        end = middle
                # Keep the last two funds together on short, tall text tables.
                # Only move a row if the next page can hold both in full.
                if not sections and end - start >= 3 and len(selected.frame) - end == 1:
                    tail = replace(selected, frame=selected.frame.iloc[end - 1:])
                    if (not str(tail.frame.iat[0, 0]).lstrip().startswith("↳")
                            and _measure(tail, width, style) <= height):
                        end -= 1
                chunk = replace(selected, frame=piece(selected.frame, start, end))
                if start or end < len(selected.frame):
                    chunk = _visible_slice(chunk, remove_rows=False)
                yield continued(chunk)
                start = end
            else:
                # Split clauses too long for one page using that page's actual
                # column widths. Re-measuring a segment avoids height drift.
                single = replace(selected, frame=selected.frame.iloc[start:start + 1])
                widths, header_h, _, _ = _table_layout(single, width, style)
                available = height - header_h - (22 if block.title else 0)
                row = selected.frame.iloc[start]
                chunks = [textwrap.wrap(format_cell(value, selected.formats.get(col, "text")),
                                       max(12, int((w - 12) / (style.table_size * .49) * max(1, int(available / 15) - 3))),
                                       break_long_words=True, break_on_hyphens=False) or [""]
                          for col, value, w in zip(cols, row, widths)]
                for part in range(max(map(len, chunks))):
                    values = [pieces[part] if part < len(pieces) else "" for pieces in chunks]
                    values[0] = str(row.iloc[0]) if part else values[0]
                    yield continued(replace(selected, frame=pd.DataFrame([values], columns=cols), formats={}))
                start += 1
        if selected.frame.empty:
            yield continued(selected)


#: Decks longer than this get section dividers in ``section_dividers="auto"``.
DIVIDER_MIN_SLIDES = 40
#: ...and only before sections with at least this many slides.
DIVIDER_MIN_SECTION = 3
SECTION_DIVIDER_MODES = ("auto", "always", "never")


def _divider(prs, label, size, style):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = _rgb(style.white)
    _text(slide, label, style.margin, 228, style.content_width, 40, size=30, bold=True, style=style)
    _text(slide, f"{size} slides", style.margin, 276, style.content_width, 20, size=13, color=style.muted, style=style)
    slide.notes_slide.notes_text_frame.text = f"Divisória de seção: {label}."


#: Vertical gap between stacked blocks.
BLOCK_GAP = 12.0


def _chart_height(style):
    """Baseline for the 2 × 2 grid. Sparse layouts receive more room."""
    return (style.content_bottom - style.content_top - BLOCK_GAP) / 2


@dataclass
class _Item:
    """One placeable piece: a chart, a table chunk or a text."""
    block: Any
    page: Any
    full: bool
    height: float
    chart: bool = False
    band: float = 0.0
    compact: bool = False
    group: str = ""
    # The rest of the table placed right before: never to its left.
    follows: bool = False
    x: float = 0.0
    y: float = 0.0
    width: float = 0.0


def _half(style):
    return (style.content_width - style.gap) / 2


def _merged_texts(blocks):
    from services.portfolio_ppt_content import TextBlock

    merged = []
    for block in blocks:
        if merged and isinstance(block, TextBlock) and isinstance(merged[-1], TextBlock) and block.title == merged[-1].title:
            merged[-1] = replace(merged[-1], text=f"{merged[-1].text}\n{block.text}")
        else:
            merged.append(block)
    return merged


def _text_height(block, width, *, full):
    """Space for a framed reading or the 14pt-line text across the slide."""
    if full:
        return (22 if block.title else 0) + len(_lines(block.text, width, DEFAULT_STYLE.table_size)) * 14
    return 30 + len(_lines(block.text, width - 16, 11)) * 16


def _items(page, style):
    """Size every block of a page. In ``panels`` pages every block takes half
    the width (side by side); elsewhere a table takes half the width when its
    natural width fits there."""
    from services.portfolio_ppt_content import ChartBlock, TableBlock

    half, full_width = _half(style), style.content_width
    height = style.content_bottom - style.content_top
    panels = page.layout == "panels"
    # Tables beside charts use the small type; tables paired with tables keep theirs.
    beside_charts = panels and any(isinstance(block, ChartBlock) for block in page.blocks)
    for block in _merged_texts(page.blocks):
        if isinstance(block, ChartBlock):
            band = _chart_band(block, half)
            yield _Item(block, page, False, _chart_height(style), chart=True, band=band)
        elif isinstance(block, TableBlock):
            compact = beside_charts or block.compact
            if not panels and _narrow_text_table(block, style):
                # Wrapped at half the width, beside the next one.
                for order, chunk in enumerate(_table_chunks(replace(block, compact=True), style, half, height)):
                    yield _Item(chunk, page, False, _measure(chunk, half, style, True), compact=True, follows=order > 0)
                continue
            for order, chunk in enumerate(_table_chunks(replace(block, compact=compact), style, half if panels else full_width, height)):
                widths, _, _, _ = _table_layout(chunk, full_width, style)
                if panels or sum(widths) <= half:
                    yield _Item(chunk, page, False, _measure(chunk, half, style, compact), compact=compact, follows=order > 0)
                else:
                    yield _Item(chunk, page, True, _measure(chunk, full_width, style, False))
        elif _text_height(block, half, full=False) <= height / 2:
            yield _Item(block, page, False, _text_height(block, half, full=False))
        else:
            # Long text runs across the slide and continues on the next one.
            lines = _lines(block.text, full_width, style.table_size)
            per_slide = max(1, int((height - 22) // 14))
            for start in range(0, len(lines), per_slide):
                title = block.title if start == 0 or not block.title else f"{block.title} (cont.)"
                piece = replace(block, title=title, text="\n".join(lines[start:start + per_slide]))
                yield _Item(piece, page, True, _text_height(piece, full_width, full=True))


def _measure(block, width, style, compact=False):
    _, header_h, rows, _ = _table_layout(block, width, style, compact=compact)
    return header_h + sum(rows) + (22 if block.title else 0)


def _narrow_text_table(block, style):
    """A two- or three-column text table (documentary fields) reads as well
    wrapped in half the width, and then pairs with the next one."""
    if block.snapshot or len(block.frame.columns) > 3 or len(block.frame) == 0:
        return False
    if any(_is_numeric_column(block, column) for column in block.frame.columns[1:]):
        return False
    widths, _, _, _ = _table_layout(block, style.content_width, style)
    half = _half(style)
    if sum(widths) > .85 * style.content_width:
        return False
    return _measure(block, half, style, True) <= 2.0 * _measure(block, style.content_width, style, block.compact)


def _split_to_fit(item, available, style):
    """Rows of a full-width table that fill the rest of a slide; the remaining
    rows continue on the next one. None when the piece would be too small."""
    from services.portfolio_ppt_content import TableBlock

    from services.portfolio_ppt_content import SECTION_APPENDIX, SECTION_COVERAGE, SECTION_DOCUMENTS

    block = item.block
    # Only reference material is split; a table read in the body stays whole.
    if (item.page.section not in {SECTION_APPENDIX, SECTION_COVERAGE, SECTION_DOCUMENTS} or not isinstance(block, TableBlock)
            or block.snapshot or len(block.frame) < 6 or available < 110):
        return None
    width = style.content_width if item.full else _half(style)
    head = next(iter(_split_table(replace(block, compact=item.compact), style, width, available)), None)
    if head is None or len(head.frame) >= len(block.frame):
        return None
    rows = len(head.frame)
    if rows < 3 or len(block.frame) - rows < 3 or _measure(head, width, style, item.compact) > available:
        return None
    # An isolated fragment filled with N/D* has no comparison to show.
    # Keep these series next to the numeric rows on the following page.
    if ("Retorno acumulado por série" in block.title and item.height <= style.content_bottom - style.content_top
            and not any(_number(v) is not None for v in head.frame.iloc[:, block.key_columns:].to_numpy().flat)):
        return None
    title = block.title if not block.title or block.title.endswith("(cont.)") else f"{block.title} (cont.)"
    rest = _table_chunks(replace(block, frame=block.frame.iloc[rows:], title=title, compact=item.compact), style, width,
                         style.content_bottom - style.content_top)
    return [replace(item, block=piece, height=_measure(piece, width, style, item.compact), follows=item.follows or order > 0)
            for order, piece in enumerate((head, *rest))]


def _rejoined(pieces, queue, style):
    """What a split leaves goes on with the next part of the same table.
    Parts sized before the split would leave a page half empty."""
    if not pieces or not queue:
        return [*pieces, *queue]
    left, after = pieces[-1], queue[0]
    if (after.block is None or not hasattr(after.block, "frame") or getattr(left.block, "section_rows", ()) or left.full != after.full
            or list(left.block.frame.columns) != list(after.block.frame.columns)
            or left.block.title.removesuffix(" (cont.)") != after.block.title.removesuffix(" (cont.)")
            or not after.block.title.endswith("(cont.)")):
        return [*pieces, *queue]
    width = style.content_width if left.full else _half(style)
    whole = replace(left.block, frame=pd.concat([left.block.frame, after.block.frame]), compact=left.compact)
    chunks = _table_chunks(whole, style, width, style.content_bottom - style.content_top)
    joined = [replace(left, block=replace(piece, title=after.block.title), height=_measure(piece, width, style, left.compact)) for piece in chunks]
    # The last of them may in turn be short before the part that comes next.
    return [*pieces[:-1], *joined[:-1], *_rejoined(joined[-1:], queue[1:], style)]


def _pack(items, style):
    """Two-column shelves, filled in reading order. A half item goes to the
    shorter column of the open shelf; a full item closes it. A slide ends only
    when the next piece does not fit. The rest of a table comes under its
    beginning or to the right of it. Returns slides as lists of shelves."""
    from services.portfolio_ppt_content import SECTION_COVERAGE, SECTION_DOCUMENTS

    limit = style.content_bottom - style.content_top + .5
    slides, shelves, top, cols = [], [], 0.0, None
    placed_on = 0  # column of the last half item

    def close():
        nonlocal top, cols
        if cols is not None:
            top = max(sum(i.height for i in col) + BLOCK_GAP * len(col) for col in cols) + shelves[-1]["top"]
            cols = None

    def new_slide():
        nonlocal shelves, top, cols
        if shelves:
            slides.append(shelves)
        shelves, top, cols = [], 0.0, None

    queue = list(items)
    while queue:
        item = queue.pop(0)
        if item.block is None:  # a theme boundary inside a shared slide
            close()
            continue
        if item.full:
            close()
            if shelves and top + item.height > limit:
                # Preserve the balanced monthly halves from _split_table.
                # Splitting the second again repeats a header and may drop
                # a month that is empty only in the resulting fragment.
                previous = shelves[-1]["full"]
                continued = (previous and previous.page is item.page
                             and "Retorno mensal por série" in item.block.title
                             and item.block.title.endswith(" (cont.)")
                             and previous.block.title.removesuffix(" (cont.)") == item.block.title.removesuffix(" (cont.)"))
                pieces = None if continued else _split_to_fit(item, limit - top - .5, style)
                if pieces:
                    item, queue = pieces[0], _rejoined(pieces[1:], queue, style)
                else:
                    new_slide()
            shelves.append({"top": top, "full": item, "cols": None})
            top += item.height + BLOCK_GAP
            continue
        if cols is None:
            if shelves and top + item.height > limit:
                # Documentary rows go on under a short table of emissions.
                pieces = _split_to_fit(item, limit - top - .5, style) if getattr(item.page, "section", "") in {SECTION_DOCUMENTS, SECTION_COVERAGE} else None
                if pieces:
                    item, queue = pieces[0], [*pieces[1:], *queue]
                else:
                    new_slide()
            cols, placed_on = [[], []], 0
            shelves.append({"top": top, "full": None, "cols": cols})
        bottoms = [shelves[-1]["top"] + sum(i.height + BLOCK_GAP for i in col) for col in cols]
        side = 0 if bottoms[0] <= bottoms[1] else 1
        if item.follows:
            side = max(side, placed_on)
        if bottoms[side] + item.height > limit:
            # With the right column free, a table starts under the left one.
            for start in ((0, 1) if side == 1 and not cols[1] and not item.follows else (side,)):
                pieces = _split_to_fit(item, limit - bottoms[start] - .5, style)
                if pieces:
                    break
            if pieces:
                cols[start].append(pieces[0])
                placed_on = start
                queue = [*pieces[1:], *queue]
                continue
            close()
            new_slide()
            cols = [[], []]
            shelves.append({"top": 0.0, "full": None, "cols": cols})
            side = 0
        cols[side].append(item)
        placed_on = side
    if shelves:
        slides.append(shelves)
    return slides


def _balance_panels(cols, available):
    """Allocate spare room without expanding text or moving tables out of order."""
    from services.portfolio_ppt_content import TableBlock

    if not all(cols):
        return
    if all(len(col) == 2 for col in cols):
        rows = list(zip(*cols))
        needed = [max(item.height for item in row) for row in rows]
        if sum(needed) + BLOCK_GAP <= available + .1 and any(item.chart for col in cols for item in col):
            for row, size in zip(rows, needed):
                for item in row:
                    item.height = size
        return
    if max(map(len, cols)) > 2:
        return
    for col in cols:
        flexible = [item for item in col if item.chart or isinstance(item.block, TableBlock)]
        if not flexible:
            continue
        room = max(0., available - sum(item.height for item in col) - BLOCK_GAP * (len(col) - 1))
        for item in flexible:
            if item.chart:
                item.height += room * .80 / len(flexible)
            else:
                row_room = min(20. if len(col) == 1 else 12., room / len(flexible) / max(1, len(item.block.frame)))
                item.height += row_room * len(item.block.frame)


def _shelf_height(shelf):
    if shelf["full"] is not None:
        return shelf["full"].height
    return max((sum(i.height for i in col) + BLOCK_GAP * (len(col) - 1)
                for col in shelf["cols"] if col), default=0)


def _balance_last_tables(slides, style, items=()):
    """Keep a short final summary with the series to which it belongs."""
    _redistribute_last_tables(slides, style, items)
    if len(slides) < 2 or len(items) < 2:
        return
    previous, last = slides[-2:]
    history, summary = items[-2:]
    # The last monthly observations may be a continuation or the bottom
    # of a column. Move just that intact table above an isolated summary.
    if (len(last) != 1 or summary.group != "Apêndice · séries" or history.group != summary.group
            or not all(hasattr(i.block, "frame") and i.block.title.startswith("Rentabilidade · ")
                       and len(i.block.frame) <= 3 for i in (history, summary))):
        return
    content = [i for col in (last[0]["cols"] or [[last[0]["full"]]]) for i in col]
    if len(content) != 1 or content[0] is not summary:
        return
    pair = [replace(i, full=True, height=_measure(i.block, style.content_width, style, i.compact))
            for i in (history, summary)]
    if sum(i.height for i in pair) + BLOCK_GAP > style.content_bottom - style.content_top:
        return
    if previous[-1]["full"] is history and len(previous) >= 3:
        previous.pop()
    else:
        column = next((col for col in previous[-1]["cols"] or () if len(col) >= 2 and col[-1] is history), None)
        if column is None:
            return
        column.pop()
    slides[-1] = [{"full": i, "cols": None} for i in pair]


def _redistribute_last_tables(slides, style, items):
    """Balance complete tables first, keeping the original reading order."""
    if len(slides) < 2:
        return
    previous, last = slides[-2:]
    limit = style.content_bottom - style.content_top

    def height(page):
        return sum(_shelf_height(s) for s in page) + BLOCK_GAP * (len(page) - 1)

    if height(last) >= .45 * limit:
        return
    first = last[0]["full"] or last[0]["cols"][0][0]
    if not hasattr(first.block, "frame"):
        return
    # Short histories often leave a single small table on the last
    # page. Repack whole tables and, in the inline mode, whole chart pairs.
    inline = getattr(first.page, "inline_tables", False)
    if items and (inline or first.group == "Apêndice · séries") and height(last) < .38 * limit:
        parts = [item for shelf in (*previous, *last)
                 for col in (shelf["cols"] or [[shelf["full"]]]) for item in col]
        ids = {id(item) for item in parts}
        original = [item for item in items if id(item) in ids]
        if len(original) == len(parts) and all(item.group == first.group and (hasattr(item.block, "frame") or inline and item.chart)
                                               and not item.follows for item in original):
            best = min(height(previous), height(last))
            for split in range(1, len(original)):
                if original[split].block.title.endswith("(cont.)"):
                    continue
                if inline and original[split].page.layout == "panels" and original[split - 1].page is original[split].page:
                    continue
                left, right = _pack(original[:split], style), _pack(original[split:], style)
                if len(left) == len(right) == 1:
                    score = min(height(left[0]), height(right[0]))
                    if score > best:
                        slides[-2:] = [left[0], right[0]]
                        best = score
            return
    while len(previous) > 1:
        item = previous[-1]["full"]
        if not item or not hasattr(item.block, "frame") or item.group != first.group:
            break
        if item.block.title.split(" · ")[0] != first.block.title.split(" · ")[0]:
            break
        moved = item.height + BLOCK_GAP
        if height(last) + moved > limit or height(previous) - moved <= height(last):
            break
        last.insert(0, previous.pop())


def _balance_terms(cols, style):
    """Balance both halves of one regulation within its existing footprint."""
    from services.portfolio_ppt_content import TERMS_TITLE, TableBlock

    if not cols or len(cols) != 2 or any(len(col) != 1 for col in cols):
        return
    left, right = (col[0] for col in cols)
    a, b = left.block, right.block
    if (not isinstance(a, TableBlock) or not isinstance(b, TableBlock)
            or a.title != TERMS_TITLE or b.title != TERMS_TITLE + " (cont.)"
            or list(a.frame) != list(b.frame) or a.section_rows or b.section_rows
            or not right.follows or left.page is not right.page):
        return
    frame = pd.concat([a.frame, b.frame])
    height = max(left.height, right.height)
    best = abs(left.height - right.height)
    for cut in range(MIN_CONTINUED_ROWS, len(frame) - MIN_CONTINUED_ROWS + 1):
        if str(frame.iat[cut, 0]).lstrip().startswith("↳"):
            continue
        first, second = replace(a, frame=frame.iloc[:cut]), replace(b, frame=frame.iloc[cut:])
        h1 = _measure(first, _half(style), style, left.compact)
        h2 = _measure(second, _half(style), style, right.compact)
        if max(h1, h2) <= height and abs(h1 - h2) < best:
            left.block, right.block = first, second
            best = abs(h1 - h2)
    left.height = right.height = height


def _summary_below_plots(shelves, style):
    """Fit a short return or vintage table beneath its two charts.

    The packer can start a new shelf at a theme boundary. On a combined
    arrears and vintages slide, the table occupies the second shelf alone.
    """
    if len(shelves) > 2 or any(not shelf["cols"] for shelf in shelves):
        return shelves
    entries = [i for shelf in shelves for col in shelf["cols"] for i in col]
    plots = [i for i in entries if i.chart]
    if len(entries) != 3 or len(plots) != 2:
        return shelves
    table = next(i for i in entries if not i.chart)
    if not hasattr(table.block, "frame"):
        return shelves
    rows = len(table.block.frame)
    returns = (table.block.title.startswith("Retorno acumulado por série") and rows <= 3
               and len({i.group for i in entries}) == 1 and any(i.block.kind == "bar" for i in plots))
    cohorts = table.block.title.startswith("Safras ·") and rows <= 4
    if not (returns or cohorts):
        return shelves
    height = _measure(table.block, style.content_width, style, table.compact)
    if max(i.height for i in plots) + BLOCK_GAP + height > style.content_bottom - style.content_top:
        return shelves
    return [{"cols": [[i] for i in plots], "full": None},
            {"cols": None, "full": replace(table, full=True, height=height)}]


def _place(shelves, style):
    """Positions for one slide, top to bottom. Side-by-side blocks start on
    one line; a chart beside a single taller table takes its height."""
    half = _half(style)

    # Two short tables alone are easier to scan from top to bottom.
    # Align the series column along the same left margin.
    if len(shelves) == 1 and (cols := shelves[0]["cols"]) and all(len(col) == 1 for col in cols):
        pair = [col[0] for col in cols]
        returns = all(item.group == "Apêndice · séries" and hasattr(item.block, "frame")
                      and item.block.title.startswith("Rentabilidade") and len(item.block.frame) <= 3 for item in pair)
        registry = (all(item.group == "Documental" and hasattr(item.block, "frame") for item in pair)
                    and any(item.block.title == "Situação por CNPJ" for item in pair))
        exclusions = (all(hasattr(item.block, "frame") for item in pair)
                      and any(item.block.title == "Retornos excluídos da base de cálculo" for item in pair))
        issues = (all(hasattr(i.block, "frame") for i in pair)
                  and pair[0].block.title == "Emissões documentadas" and len(pair[0].block.frame) <= 4
                  and pair[1].block.title == "Condições do regulamento" and len(pair[1].block.frame) >= 8)
        # Avoid a pair of very tall bars next to a two-row return table.
        chart, table = pair
        if (chart.chart and chart.block.kind == "bar" and hasattr(table.block, "frame")
                and table.block.title.startswith("Retorno acumulado por série") and len(table.block.frame) <= 4):
            width = style.content_width
            height = _measure(table.block, width, style, table.compact) + 18 * len(table.block.frame)
            plot = style.content_bottom - style.content_top - BLOCK_GAP - height
            if plot >= _chart_height(style):
                shelves = [{"full": replace(chart, full=True, height=plot, band=_chart_band(chart.block, width)), "cols": None},
                           {"full": replace(table, full=True, height=height), "cols": None}]
        elif returns or registry or exclusions or issues:
            wide = [replace(i, full=True, compact=i.compact or issues,
                            height=_measure(i.block, style.content_width, style, i.compact or issues)) for i in pair]
            if sum(i.height for i in wide) + BLOCK_GAP <= style.content_bottom - style.content_top:
                shelves = [{"full": item, "cols": None} for item in wide]

    shelves = _summary_below_plots(shelves, style)

    # A third chart can use the whole row below a pair.
    if len(shelves) == 1 and (cols := shelves[0]["cols"]) and all(cols):
        if sorted(map(len, cols)) == [1, 2]:
            bottom = max(cols, key=len)[1]
            if bottom.chart and any(col[0].chart for col in cols):
                top_cols = [[col[0]] for col in cols]
                required = max(col[0].height for col in top_cols) + BLOCK_GAP + bottom.height
                if required <= style.content_bottom - style.content_top + .1:
                    shelves = [{**shelves[0], "cols": top_cols}, {"cols": [[bottom], []], "full": None}]

    # Match a single chart to the full-width row above or below it.
    if len(shelves) > 1:
        singletons = []
        for i, shelf in enumerate(shelves):
            items = [item for col in shelf["cols"] or () for item in col]
            if len(items) == 1 and items[0].chart:
                singletons.append(i)
        spare = style.content_bottom - style.content_top - BLOCK_GAP * (len(shelves) - 1)
        spare = max(0., spare - sum(_shelf_height(s) for s in shelves))
        for i in singletons:
            item = next(col[0] for col in shelves[i]["cols"] if col)
            wide = replace(item, full=True, height=item.height + spare / len(singletons),
                           band=_chart_band(item.block, style.content_width))
            shelves[i] = {**shelves[i], "full": wide, "cols": None}
        # A short observation below a pair of charts should not reserve a
        # whole second row. Let the plots use the remaining height equally.
        if not singletons and len(shelves) == 2 and shelves[0]["cols"] and shelves[1]["cols"]:
            first, second = (s["cols"] for s in shelves)
            if (all(len(col) == 1 and col[0].chart for col in first)
                    and all(len(col) == 1 and not col[0].chart for col in second)):
                for col in first:
                    col[0].height += spare
        if not singletons and len(shelves) == 2 and shelves[0]["cols"] and shelves[1]["full"]:
            first, second = shelves[0]["cols"], shelves[1]["full"]
            if (all(len(col) == 1 and col[0].chart for col in first)
                    and hasattr(second.block, "frame") and len(second.block.frame) <= 4):
                grow = min(14. * len(second.block.frame), spare)
                second.height += grow
                for col in first:
                    col[0].height += spare - grow

    # A small table below a full-width table no longer has a neighbour.
    # Recheck its text at the new width before sharing the spare space.
    if len(shelves) > 1 and any(s["full"] for s in shelves):
        for i, shelf in enumerate(shelves):
            items = [item for col in shelf["cols"] or () for item in col]
            if len(items) == 1 and hasattr(items[0].block, "frame"):
                item = items[0]
                height = _measure(item.block, style.content_width, style, item.compact)
                if height <= item.height:
                    shelves[i] = {**shelf, "full": replace(item, full=True, height=height), "cols": None}

    # Consecutive full-width comparison tables can share the remaining
    # room. Keep a fixed gap and cap the growth of each data row.
    if len(shelves) > 1 and all(s["full"] and hasattr(s["full"].block, "frame") for s in shelves):
        available = style.content_bottom - style.content_top - BLOCK_GAP * (len(shelves) - 1)
        extra = max(0., available - sum(_shelf_height(s) for s in shelves))
        rows = sum(len(s["full"].block.frame) for s in shelves)
        for shelf in shelves:
            item = shelf["full"]
            item.height += min(20., extra / max(rows, 1)) * len(item.block.frame)

    placed, y = [], style.content_top
    for shelf in shelves:
        if shelf["full"] is not None:
            item = shelf["full"]
            if len(shelves) == 1 and hasattr(item.block, "frame"):
                item.height = style.content_bottom - style.content_top
            item.x, item.y, item.width = style.margin, y, style.content_width
            placed.append(item)
            y += item.height + BLOCK_GAP
            continue
        if len(shelves) == 1:
            _balance_panels(shelf["cols"], style.content_bottom - style.content_top)
            # A remaining chart or table has the whole canvas to itself.
            solo = [item for col in shelf["cols"] for item in col]
            if len(solo) == 1 and (solo[0].chart or hasattr(solo[0].block, "frame")):
                item = solo[0]
                item.x, item.y, item.width = style.margin, y, style.content_width
                item.height = style.content_bottom - y
                placed.append(item)
                continue
        if all(len(col) <= 1 for col in shelf["cols"]):
            _balance_terms(shelf["cols"], style)
            charts = [col[0] for col in shelf["cols"] if col and col[0].chart]
            band = max((c.band for c in charts), default=0)
            for chart in charts:
                chart.height, chart.band = _shelf_height(shelf), band
        else:
            # Rows of charts, two by two: plots of one row start together.
            for left, right in zip(*shelf["cols"]):
                if not (left.chart and right.chart):
                    break
                left.band = right.band = max(left.band, right.band)
        for side, col in enumerate(shelf["cols"]):
            cy = y
            for item in col:
                item.x, item.y, item.width = style.margin + side * (half + style.gap), cy, half
                placed.append(item)
                cy += item.height + BLOCK_GAP
        y += _shelf_height(shelf) + BLOCK_GAP
    return placed


def _slide_spec(title, items, fallback, read=None):
    """Header of one slide: its own pages' context, source and notes only, so a
    long section no longer repeats every note on every slide. ``read`` holds
    the main figures an earlier slide of the section already printed."""
    from services.portfolio_ppt_content import NOT_REPRESENTATIVE
    from services.portfolio_ppt_materiality import PL_TOLERANCE

    read = set() if read is None else read
    pages = list(dict.fromkeys(id(item.page) for item in items))
    by_id = {id(item.page): item.page for item in items}
    first = by_id[pages[0]] if pages else fallback
    notes = [note for page_id in pages for note in by_id[page_id].notes]
    caveat = [sentence for page_id in pages for sentence in by_id[page_id].caveat]
    if NOT_REPRESENTATIVE in caveat and not any(
            hasattr(i.block, "frame") and i.block.frame.isin(["N/R"]).any().any() for i in items):
        caveat = [sentence for sentence in caveat if sentence != NOT_REPRESENTATIVE]
    if any(i.chart and _isolated_arrears_peak(i.block) for i in items):
        caveat.append("O total de 1 a 360 dias usa os valores de cada faixa antes do arredondamento.")
    if title.startswith("Apêndice") or any(i.page.inline_tables for i in items):
        for item in items:
            block = item.block
            if not hasattr(block, "frame"):
                continue
            if any(color == "bad" and row in block.frame.index and column in block.frame
                   for (row, column), color in block.cell_colors.items()):
                caveat.append(f"Em vermelho, meses em que a soma das classes difere do PL em mais de {PL_TOLERANCE:.0%} ou a subordinação fica fora de 0% a 100%.")
            if "Retorno" in block.title and any(str(v).endswith("*") for v in block.frame.to_numpy().flat):
                caveat.append("* As ressalvas das séries estão na seção de rentabilidade.")
    reading = [sentence for page_id in pages for sentence in by_id[page_id].reading if sentence not in read]
    read.update(reading)
    sources = dict.fromkeys(by_id[pid].source for pid in pages if by_id[pid].source)
    notes.extend(by_id[pid].context for pid in pages if by_id[pid].context != first.context)
    return replace(first, title=title, source=" • ".join(sources) or first.source,
                   notes=tuple(dict.fromkeys(notes)), blocks=tuple(item.block for item in items),
                   caveat=tuple(dict.fromkeys(caveat)), reading=tuple(dict.fromkeys(reading)))


def _align_months(items, style):
    """Align adjacent appendix histories when they have a common reporting horizon.

    Restore blank months as N/D only in the rendered copies. Never join two
    horizontal continuations or change the original height budget.
    """
    from services.portfolio_ppt_content import TableBlock, YEAR_COLUMNS

    histories = [i for i in items if i.full and isinstance(i.block, TableBlock)
                 and not i.block.frame.empty and len(i.block.frame.columns) > 1 and i.block.frame.columns[0] == "Indicador"
                 and all(re.fullmatch(r"[a-z]{3}/\d{2}", str(m)) for m in i.block.frame.columns[1:])]
    if len(histories) < 2:
        # A vertical continuation on the same slide may have lost its
        # empty months or annual benchmark columns during pagination.
        histories = [i for i in items if i.full and isinstance(i.block, TableBlock)
                     and not i.block.frame.empty and i.block.frame.columns[0] == "Série"
                     and "Retorno mensal" in i.block.title and len(i.block.frame.columns) > 1
                     and all(m in YEAR_COLUMNS or re.fullmatch(r"[a-z]{3}/\d{2}", str(m))
                             for m in i.block.frame.columns[1:])]
        if len(histories) < 2 or len({i.block.title.removesuffix(" (cont.)") for i in histories}) > 1:
            return {}
    longest = max(histories, key=lambda i: len(i.block.frame.columns))
    columns = list(longest.block.frame.columns)
    months = columns[1:]
    if len(set(months).difference(YEAR_COLUMNS)) > style.month_columns:
        return {}
    group = [i for i in histories if set(i.block.frame) <= set(columns)
             and 2 * (len(i.block.frame.columns) - 1) >= len(months)]
    if len(group) < 2:
        return {}
    size = style.table_min_size if len(months) > 10 or any(i.compact or i.block.compact for i in group) else style.table_size
    width = style.content_width
    needed = [max(_numeric_room(i.block, m, size) for i in group if m in i.block.frame) for m in months]
    label = min(width * .29, width - sum(needed),
                max(110, max(text_width(str(v), size, bold=True) for i in group for v in i.block.frame.iloc[:, 0]) + 16))
    if label < 85:
        return {}
    extra = (width - label - sum(needed)) / len(months)
    widths = [label, *(n + extra for n in needed)]
    layouts = {}
    for i in group:
        block = replace(i.block, frame=i.block.frame.reindex(columns=columns), numeric_columns=tuple(months))
        header, rows = _row_heights(block, widths, size)
        if header + sum(rows) + (22 if block.title else 0) > i.height + .1:
            return {}
        layouts[id(i)] = block, (widths, header, rows, size)
    return layouts


def _monthly_section(block):
    """The heading describes the columns in this fragment, after layout."""
    if "Retorno mensal" not in block.title or "no ano · %" not in block.title:
        return block
    prefix, _, suffix = block.title.partition("Retorno mensal")
    cdi, spread = "CDI ano" in block.frame, "Spread ano" in block.frame
    caption = (", CDI e spread no ano" if cdi and spread else " e CDI no ano" if cdi
               else " e spread no ano" if spread else " por série")
    return replace(block, title=prefix + "Retorno mensal" + caption + " · %" + suffix.partition(" · %")[2])


def _funds_across(block, width, height, style):
    """On an otherwise empty page, compare a few funds across 10–14 months.

    Restrict the transpose to uniform percentages. Keep the original if
    names would collide, a cell has a special meaning or the result won't fit.
    """
    data = block.frame
    if (not 4 <= len(data) <= 7 or not 11 <= len(data.columns) <= 15 or data.columns[0] != "Fundo"
            or block.cell_colors or block.cell_fills or block.section_rows or block.keep_rows
            or not data["Fundo"].is_unique or "Mês" in data["Fundo"].values):
        return block
    months = tuple(data.columns[1:])
    tokens = {block.formats.get(m, "") for m in months}
    if (len(tokens) != 1 or not next(iter(tokens)).startswith("percent:")
            or not all(re.fullmatch(r"[a-z]{3}/\d{2}", str(m)) for m in months)):
        return block
    frame = data.set_index("Fundo").T.rename_axis("Mês").reset_index()
    candidate = replace(block, frame=frame, numeric_columns=tuple(frame.columns[1:]),
                        formats=dict.fromkeys(frame.columns[1:], block.formats[months[0]]))
    if _measure(candidate, width, style, candidate.compact) > height or not _fits_horizontally(candidate, width, style):
        return block
    return candidate


def _draw_items(prs, title, items, style, fallback, read=None):
    from services.portfolio_ppt_content import ChartBlock, TableBlock

    slide = _header(prs, _slide_spec(title, items, fallback, read), style)
    series = title.startswith("Apêndice") or any(i.page.inline_tables for i in items)
    aligned = _align_months(items, style) if series else {}
    for item in items:
        if isinstance(item.block, ChartBlock):
            _chart(slide, item.block, item.x, item.y, item.width, item.height, style, band=item.band)
        elif isinstance(item.block, TableBlock):
            block, layout = aligned.get(id(item), (item.block, None))
            if len(items) == 1 and item.page.layout == "metrics" and layout is None:
                block = _funds_across(block, item.width, item.height, style)
            _table(slide, _monthly_section(block), item.x, item.y, item.width, style=style, compact=item.compact,
                   available=item.height, layout=layout)
        elif item.full:
            lines = _lines(item.block.text, item.width, style.table_size)
            y = item.y
            if item.block.title:
                _text(slide, item.block.title, item.x, y, item.width, 22, size=style.section_size, bold=True, style=style)
                y += 22
            _text(slide, "\n".join(lines), item.x, y, item.width, item.height - (y - item.y), size=style.table_size,
                  color=style.muted if item.page.kind == "appendix" else style.text, style=style)
        else:
            _kpi(slide, item.block, item.x, item.y, item.width, item.height, style)


#: Small multiples per slide: (columns, rows) by number of charts.
def _grid_shape(count):
    if count <= 2:
        return count, 1
    if count <= 8:
        return math.ceil(count / 2), 2
    return math.ceil(count / 3), 3


def _draw_grid(prs, page, style, *, below=None):
    """One small chart per fund, same size and, for ratios, the same scale."""
    charts = list(page.blocks)
    # A zero across the observed months is a fact, not a reason to reserve
    # an entire quadrant. Keep the funds and the common scale explicit.
    zero = [b for b in charts if not b.caption and len(b.series) == 1
            and any(v is not None for v in b.series[0].values)
            and all(v in (None, 0) for v in b.series[0].values)]
    if zero and len(zero) < len(charts):
        names = ", ".join(b.title for b in zero)
        text = "Valor zero nos meses informados para " + names + "."
        if _measured_lines(" ".join((*page.caveat, *page.reading, text)), style.content_width * .985,
                           style.reading_size) <= READING_LINES:
            page = replace(page, reading=(*page.reading, text),
                           notes=(*page.notes, *(note for b in zero for note in b.notes)))
            charts = [b for b in charts if b not in zero]
    # Reclaim the quadrants of other flat or one-month funds only when the
    # whole observation fits above the plots. Keep the original shared axes.
    for block in tuple(charts):
        if (len(charts) == 1 or block.caption or len(block.series) != 1 or block.kind != "line"
                or block.series[0].reference or block.series[0].varies):
            continue
        spec = block.series[0]
        values = [_number(v) for v in spec.values]
        if not any(v is not None for v in values):
            continue
        text = f"{block.title} · {_flat_reading(spec, values, block.categories)}."
        if _measured_lines(" ".join((*page.caveat, *page.reading, text)), style.content_width * .985,
                           style.reading_size) <= READING_LINES:
            page = replace(page, reading=(*page.reading, text), notes=(*page.notes, *block.notes))
            charts.remove(block)
    count = 0
    for start in range(0, len(charts), 12):
        group = charts[start:start + 12]
        columns, rows = _grid_shape(len(group)) if below is None else (len(group), 1)
        gap = style.gap
        width = (style.content_width - gap * (columns - 1)) / columns
        bottom = style.content_bottom
        if below is not None:
            table_h = _measure(below, style.content_width, style, below.compact) + len(below.frame) * 12
            bottom -= table_h + BLOCK_GAP
        height = (bottom - style.content_top - BLOCK_GAP * (rows - 1)) / rows
        base_title = page.title
        if below is not None:
            subject = base_title.split(" · escala ")[0].removesuffix(" · %")
            metric = below.title.removesuffix(" · %")
            if metric.startswith("Subordinação") and subject.endswith(" · R$ milhões"):
                subject = subject.removesuffix(" · R$ milhões")
                metric = metric[0].lower() + metric[1:]
            if metric == "Cobertura PDD / " + subject.removeprefix("Por fundo · "):
                metric = "cobertura da PDD"
            base_title = subject + " e " + metric
            if len(group) > 1:
                base_title += " · escala comum" if group[0].axis_range else " · escala própria"
        if any(b.unit == "R$ mm" and _fund_scale(b).unit != b.unit for b in group):
            base_title = base_title.replace(" · R$ milhões", "").replace(" · R$ MM", "")
        title = _numbered(base_title, count + 1, math.ceil(len(charts) / 12))
        slide = _header(prs, replace(page, title=title, blocks=tuple(group)), style)
        if below is not None:
            _table(slide, below, style.margin, bottom + BLOCK_GAP, style.content_width,
                   style=style, compact=below.compact, available=table_h)
        for index, block in enumerate(group):
            row_size = min(columns, len(group) - (index // columns) * columns)
            x = style.margin + (index % columns + (columns - row_size) / 2) * (width + gap)
            y = style.content_top + (index // columns) * (height + BLOCK_GAP)
            _chart(slide, block, x, y, width, height, style, compact=True)
        count += 1
    return count


def _numbered(title, position, total):
    """Slides of one subject say which one they are: "Atraso e provisão (1/2)"."""
    return title if total < 2 else f"{title} ({position}/{total})"


def _groups(spec):
    """Pages that read as one section are packed together: a theme's charts,
    its tables and its texts; the whole appendix; the whole documentation.
    Small-multiple pages and per-fund flows keep their own slides."""
    from services.portfolio_ppt_content import SECTION_APPENDIX, SECTION_DOCUMENTS, SECTION_FUNDS

    titles = {SECTION_APPENDIX: "Apêndice · séries", SECTION_DOCUMENTS: "Documental"}
    groups = []
    for page in spec.slides:
        own = page.layout == "grid" or (page.section == SECTION_FUNDS and page.layout != "metrics")
        key = (page.section or page.title, page.title if own else "")
        if own or not groups or groups[-1]["key"] != key:
            groups.append({"key": key, "label": page.section or page.title,
                           "title": titles.get(page.section, page.title), "pages": []})
        groups[-1]["pages"].append(page)
    return groups


def _document_subject(placed) -> str:
    """Use only section rows actually present on this continuation page."""
    titles = {
        "Emissões documentadas": "Emissões", "Emissões sem data, volume e remuneração localizados": "Emissões",
        "Ficha dos fundos": "Perfil dos fundos",
        "Regulamentos por fundo": "Regulamentos", "Condições dos regulamentos": "Regulamentos",
        "Documentos e pares": "Comparação com pares", "Comparativo da cesta": "Comparação entre fundos",
        "Documentos": "Condições contratuais", "Condições do regulamento": "Regulamento", "Observações": "",
    }
    topics = []
    for item in placed:
        if item.group != "Documental":
            continue
        block = item.block
        sections = getattr(block, "section_rows", ())
        labels = [str(block.frame.at[i, block.frame.columns[0]]) for i in block.frame.index if i in sections] if sections else []
        topic = block.title.removesuffix(" (cont.)").split(" · ")[0]
        topics.extend(labels or [titles.get(topic, topic)])
    names = list(dict.fromkeys(x for x in topics if x))
    if len(names) <= 2:
        return " · ".join(names)
    return ", ".join([names[0].split(" e ")[0], *(s.split(" e ")[0].lower() for s in names[1:])])


def _render(spec, style, dividers=None):
    prs = Presentation()
    prs.slide_width, prs.slide_height = Pt(style.width), Pt(style.height)
    prepare_presentation(prs, title=_display_text(spec.title), author="Toma Conta", subject="Análise de carteira")
    _cover(prs, spec, style)
    counts = []
    for index, group in enumerate(_merge_small_themes(_groups(spec), style)):
        if dividers and index in dividers:
            _divider(prs, *dividers[index], style)
        before = len(prs.slides._sldIdLst)
        pages = group["pages"]
        if len(pages) == 1 and pages[0].layout == "grid":
            _draw_grid(prs, pages[0], style, below=group.get("below"))
        else:
            packed = _pack(group["items"], style)
            _balance_last_tables(packed, style, group["items"])
            slides = [_place(shelves, style) for shelves in packed]
            # A slide shared by two sections names both.
            titles = [" · ".join(dict.fromkeys(item.group for item in placed if item.group)) or group["title"] for placed in slides]
            # An appendix ending with one documentary block is still part of
            # that appendix. Number the whole sequence, including the last page.
            sequence = ["Apêndice" if title.startswith("Apêndice · séries") else title for title in titles]
            read: set[str] = set()
            for position, (title, placed) in enumerate(zip(titles, slides)):
                if title.startswith("Apêndice · séries"):
                    topics = list(dict.fromkeys(item.block.title.split(" · ")[0] for item in placed
                                                if item.group == "Apêndice · séries" and item.block.title))
                    subjects = list(dict.fromkeys("Estrutura" if topic.startswith("Estrutura") else topic for topic in topics))
                    subject = " · ".join(subjects[:3]) if subjects else "Indicadores"
                    title = title.replace("Apêndice · séries", "Apêndice · " + subject)
                if title == "Documental":
                    subject = _document_subject(placed)
                    if subject and text_width(f"{title} · {subject} (99/99)", style.title_size, bold=True) < style.content_width:
                        title = f"{title} · {subject}"
                original = sequence[position]
                numbered = _numbered(title, sequence[:position + 1].count(original), sequence.count(original))
                _draw_items(prs, numbered, placed, style, pages[0], read)
        counts.append((group["label"], len(prs.slides._sldIdLst) - before))
    _cover_links(prs, style)
    return prs, counts


def _pair_fund_metrics(previous, group, style):
    """Fit one complete short metric table under a single row of fund charts."""
    from services.portfolio_ppt_content import SECTION_FUNDS, TableBlock

    if (previous is None or previous.get("below") is not None
            or previous["label"] != SECTION_FUNDS or group["label"] != SECTION_FUNDS
            or len(group["pages"]) != 1 or len(group["items"]) != 1):
        return False
    grid, metrics = previous["pages"][0], group["pages"][0]
    if (grid.layout != "grid" or metrics.layout != "metrics" or (grid.source, grid.context) != (metrics.source, metrics.context)
            or len(grid.blocks) not in (1, 2, 3) or len(metrics.blocks) != 1):
        return False
    block = metrics.blocks[0]
    if (not all(b.unit == "%" for b in grid.blocks)
            and not (all(b.unit == "R$ mm" for b in grid.blocks) and block.title.startswith("Subordinação"))):
        return False
    if (not isinstance(block, TableBlock) or len(block.frame) not in (1, 2, 3) or not block.title.endswith(" · %")
            or not _fits_horizontally(block, style.content_width, style)
            or _measure(block, style.content_width, style, block.compact) + 12 * len(block.frame) > 162):
        return False
    caveat = tuple(dict.fromkeys((*grid.caveat, *metrics.caveat)))
    reading = tuple(dict.fromkeys((*grid.reading, *metrics.reading)))
    if _measured_lines(" ".join((*caveat, *reading)), style.content_width * .985, style.reading_size) > READING_LINES:
        return False
    notes = tuple(dict.fromkeys((*grid.notes, *metrics.notes, *block.notes)))
    previous.update(pages=[replace(grid, caveat=caveat, reading=reading, notes=notes)], below=block)
    return True


def _fold_zero_credit(groups, style):
    """Use the snapshot for a zero reading over the available observations."""
    from services.portfolio_ppt_content import THEME_TITLES

    if not groups or groups[0]["title"] != "Snapshot" or not groups[0]["pages"]:
        return groups
    head = groups[0]["pages"][0]
    credit = {THEME_TITLES["atraso"], THEME_TITLES["migracao"]}
    pages = [p for group in groups if group["label"] in credit for p in group["pages"]]
    blocks = [block for page in pages for block in page.blocks]
    if (not blocks or any(page.caveat or page.reading for page in pages)
            or not all(getattr(block, "zero_indicator", "") for block in blocks)):
        return groups
    items = [block.zero_indicator for block in blocks]
    if len(items) == 1:
        line = blocks[0].title.removesuffix(" · %") + " · " + blocks[0].text
    else:
        line = "Nos meses com dados, " + ", ".join(items[:-1]) + " e " + items[-1] + " foram zero."
    reading = (*head.reading, line)
    if _measured_lines(" ".join((*head.caveat, *reading)), style.content_width * .985, style.reading_size) > READING_LINES:
        return groups
    notes = (*head.notes, *(n for p in pages for n in (*p.notes, p.source) if n),
             *(f"{b.title} · {b.text}" for b in blocks))
    updated = replace(head, reading=reading, notes=tuple(dict.fromkeys(notes)))
    return [{**groups[0], "pages": [updated, *groups[0]["pages"][1:]]},
            *(g for g in groups[1:] if g["label"] not in credit)]


def _merge_small_themes(groups, style):
    """Analysis themes keep a slide each, except when consecutive themes fit on
    one slide together (e.g. constant series that became sentences)."""
    from services.portfolio_ppt_content import (
        SECTION_APPENDIX, SECTION_COVERAGE, SECTION_DOCUMENTS, THEME_TITLES, TableBlock, TextBlock,
    )

    themes = set(THEME_TITLES.values())
    closing = {SECTION_APPENDIX, SECTION_DOCUMENTS}
    merged = []
    for group in _fold_zero_credit(groups, style):
        group = {**group, "items": [] if group["pages"][0].layout == "grid" else
                 [replace(item, group=group["title"]) for page in group["pages"] for item in _items(page, style)]}
        if group["label"] in themes and group["items"]:
            group["items"] = _fold_short_notes(group["items"], style)
            if (group["label"] == THEME_TITLES["rentabilidade"]
                    and not any(item.chart for item in group["items"]) and len(_pack(group["items"], style)) > 1):
                # A short comparison and its monthly observations can fit
                # together at the same size as the ordinary panel tables.
                compact = []
                for page in group["pages"]:
                    smaller = tuple(replace(b, compact=True) if hasattr(b, "frame") else b for b in page.blocks)
                    compact.extend(replace(item, group=group["title"]) for item in _items(replace(page, blocks=smaller), style))
                candidate = _fold_short_notes(compact, style)
                if len(_pack(candidate, style)) == 1:
                    group["items"] = candidate
        if group["label"] in {*closing, SECTION_COVERAGE} and len(_pack(group["items"], style)) > 1:
            # The smaller table size, when it is enough to save a page.
            smaller = [replace(item, group=group["title"]) for page in group["pages"] for item in _items(replace(
                page, blocks=tuple(replace(b, compact=True) if hasattr(b, "frame") else b for b in page.blocks)), style)]
            if len(_pack(smaller, style)) < len(_pack(group["items"], style)):
                group["items"] = smaller
        previous = merged[-1] if merged else None
        if _pair_fund_metrics(previous, group, style):
            continue
        # A short vintage history can close the preceding page of arrears
        # tables in the inline mode. Preserve the boundary and both titles.
        if (previous and previous["label"] == THEME_TITLES["atraso"] and group["label"] == THEME_TITLES["migracao"]
                and any(p.inline_tables for p in previous["pages"]) and not any(i.chart for i in group["items"])):
            prefix = [*previous["items"], _Item(None, None, False, 0.0)]
            count = len(_pack(previous["items"], style))
            # Align short readings with the monthly tables only when the
            # header fits. Otherwise keep the two notes side by side.
            page = group["pages"][0]
            if (len(group["pages"]) == 1 and len(page.blocks) > 1
                    and all(isinstance(b, TextBlock) for b in page.blocks)):
                rows = [(b.title.removesuffix(" · %"), b.text) for b in page.blocks]
                table = TableBlock(page.title, pd.DataFrame(rows, columns=["Indicador", "Histórico no período"]))
                tabular = replace(page, blocks=(table,))
                candidate = [replace(i, group=group["title"]) for i in _items(tabular, style)]
                if len(_pack([*prefix, *candidate], style)) == count:
                    group.update(items=candidate, pages=[tabular])
            combined = [*prefix, *group["items"]]
            if len(_pack(combined, style)) == count > 1:
                previous.update(items=combined, pages=[*previous["pages"], *group["pages"]])
                continue
        if (previous is not None and group["label"] in themes and previous["themes"]
                and group["label"] != THEME_TITLES["rentabilidade"] and previous["label"] != THEME_TITLES["rentabilidade"]
                and len(_pack(previous["items"], style)) == 1 and len(_pack(group["items"], style)) == 1):
            candidate = [*previous["items"], _Item(None, None, False, 0.0), *group["items"]]
            if (previous["label"] == THEME_TITLES["atraso"] and group["label"] == THEME_TITLES["migracao"]
                    and all(not i.chart and not i.full for i in group["items"])
                    and len(_pack(candidate, style)) > 1):
                # Two recent vintages and a short roll-rate note may share
                # the lower quadrants with a constant aging observation.
                candidate = [*previous["items"], *group["items"]]
            if len(_pack(candidate, style)) == 1:
                previous.update(items=candidate, pages=[*previous["pages"], *group["pages"]])
                continue
        if (previous is not None and previous["label"] in closing and group["label"] in {*closing, SECTION_COVERAGE} and group["items"]):
            # Series appendix, documentation and references close the deck;
            # neighbours share a slide when that saves one.
            candidate = [*previous["items"], _Item(None, None, False, 0.0), *group["items"]]
            if len(_pack(candidate, style)) < len(_pack(previous["items"], style)) + len(_pack(group["items"], style)):
                previous.update(items=candidate, pages=[*previous["pages"], *group["pages"]])
                continue
        merged.append({**group, "themes": group["label"] in themes})
    return _place_credit_summary(merged, style)


def _fold_short_notes(items, style):
    """Sentences go to the line under the title while they fit there; a
    panel or a page of its own is left for charts and tables."""
    from services.portfolio_ppt_content import TextBlock

    others = [i for i in items if not isinstance(i.block, TextBlock)]
    if not others or len(others) == len(items):
        return items
    caveats = tuple(dict.fromkeys(c for i in items for c in i.page.caveat))
    reading = tuple(dict.fromkeys(r for i in items for r in i.page.reading))
    lines, folded = [], []
    for item in items:
        if not isinstance(item.block, TextBlock):
            continue
        title = item.block.title.removesuffix(" · %")
        label, colon, rest = item.block.text.partition(": ")
        if colon and "\n" not in rest and title and label.startswith(title + " "):
            line = item.block.text
        else:
            said = rest if colon and "\n" not in rest and label in title else item.block.text
            line = f"{title}: {said}"
        line = " ".join(line.split())
        if _measured_lines(" ".join((*caveats, *reading, *lines, line)), style.content_width * .985, style.reading_size) <= READING_LINES:
            lines.append(line)
            folded.append(item)
    if not folded:
        return items
    first = others[0]
    notes = tuple(dict.fromkeys(n for i in items for n in i.page.notes))
    modified = replace(first.page, notes=notes, caveat=caveats, reading=(*reading, *lines))
    return [replace(i, page=modified) if i is first else i for i in items if not any(i is f for f in folded)]


def _place_credit_summary(groups, style):
    """Fit a wholly textual credit history next to the snapshot when possible.

    Only move the whole topic. A zero, a missing observation and a residual
    base retain their separate descriptions and presenter notes.
    """
    from services.portfolio_ppt_content import TableBlock, TextBlock, THEME_TITLES

    if not groups or groups[0]["title"] != "Snapshot":
        return groups
    credit = {THEME_TITLES["atraso"], THEME_TITLES["migracao"]}
    selected = [g for g in groups if g["label"] in credit]
    for group in selected:
        items = [i for i in group["items"] if i.block is not None]
        if any(isinstance(i.block, TableBlock) and i.block.title.startswith("Cobertura") for i in items):
            # Reunite notes folded into the header with the short history.
            # Only commit this version if the two complete tables fit below.
            items = [replace(i, group=group["title"]) for page in group["pages"] for i in _items(page, style)]
        comments = [i for i in items if isinstance(i.block, TextBlock)]
        tables = [i for i in items if isinstance(i.block, TableBlock)]
        if (len(tables) != 1 or not tables[0].block.title.startswith(("Safras", "Cobertura"))
                or len(comments) not in range(2, 6) or len(items) != len(comments) + 1):
            continue
        # A short cohort has few observable diagonals. Group constant or
        # residual indicators in a table instead of disconnected text boxes.
        frame = pd.DataFrame([{"Indicador": i.block.title.removesuffix(" · %"), "Histórico no período": i.block.text}
                              for i in comments])
        summary = TableBlock("Indicadores de atraso", frame)
        notes = tuple(dict.fromkeys(n for i in comments for n in i.page.notes))
        page = replace(comments[0].page, notes=notes, blocks=(summary,),
                       reading=tuple(dict.fromkeys(r for i in comments for r in i.page.reading)),
                       caveat=tuple(dict.fromkeys(c for i in comments for c in i.page.caveat)))
        pair = [replace(comments[0], block=summary, page=page), tables[0]]
        full = [replace(i, full=True, height=_measure(i.block, style.content_width, style, i.compact)) for i in pair]
        if len(_pack(full, style)) == 1:
            group["items"] = full
    records = [item for g in selected for item in g["items"] if item.block is not None]
    if not records or len(records) > 7 or not all(isinstance(i.block, TextBlock) for i in records):
        return groups
    head = groups[0]
    if not head["items"]:
        return groups
    rows = [{"Indicador": i.block.title.removesuffix(" · %"), "Histórico no período": i.block.text} for i in records]
    block = TableBlock("Atraso, provisão e migração", pd.DataFrame(rows), compact=True)
    notes = tuple(dict.fromkeys(t for i in records for t in (*i.page.notes, *i.page.reading, *i.page.caveat)))
    caveats = tuple(dict.fromkeys(t for i in records for t in i.page.caveat))
    page = replace(records[0].page, blocks=(block,), notes=notes, caveat=caveats, reading=(), layout="panels")
    summary = [replace(i, group=head["title"]) for i in _items(page, style)]
    first_item = head["items"][0]
    candidate = [first_item, *summary, *head["items"][1:]]
    if (len(head["items"]) == 2 and len(summary) == 1 and len(records) >= 2
            and all(not i.full and isinstance(i.block, TableBlock) for i in head["items"])
            and first_item.block.snapshot and not caveats):
        # The fund sheet and indicators remain side by side. Give a short
        # history their combined width only when the entire table fits.
        height = _measure(block, style.content_width, style, compact=True)
        free = style.content_bottom - style.content_top - height - BLOCK_GAP
        top = head["items"]
        if max(i.height for i in top) > free:
            top = [replace(i, block=replace(i.block, compact=True), compact=True,
                           height=_measure(i.block, _half(style), style, compact=True)) for i in top]
        if max(i.height for i in top) <= free:
            candidate = [*(replace(i, height=free) for i in top), replace(summary[0], full=True, height=height)]
    if (len(_pack(candidate, style)) != 1 and first_item.full and isinstance(first_item.block, TableBlock)
            and first_item.block.snapshot and all(isinstance(i.block, TableBlock) for i in head["items"])):
        # The consolidated snapshot and an all-zero history fit side by
        # side. Preserve the fund comparison across the full width below.
        narrow = replace(first_item.block, compact=True)
        if _fits_horizontally(narrow, _half(style), style):
            top = replace(first_item, block=narrow, compact=True, full=False,
                          height=_measure(narrow, _half(style), style, compact=True))
            bottom = [replace(i, block=replace(i.block, compact=True), compact=True,
                              height=_measure(i.block, style.content_width if i.full else _half(style), style, compact=True))
                      for i in head["items"][1:]]
            candidate = [top, *summary, *bottom]
    if len(_pack(candidate, style)) != 1:
        def grouped_history():
            # Snapshot already full. Keep a native, aligned summary on the
            # credit page instead of one detached text box per indicator.
            if len(records) < 2:
                return groups
            history = replace(block, compact=False)
            body = replace(page, blocks=(history,), reading=tuple(dict.fromkeys(
                r for i in records for r in i.page.reading)))
            items = [replace(i, full=True, height=_measure(i.block, style.content_width, style, i.compact))
                     for i in _items(body, style)]
            if len(_pack(items, style)) != 1:
                return groups
            return [({**g, "items": items} if g is selected[0] else g) for g in groups
                    if g["label"] not in credit or g is selected[0]]

        # Both panels are in use. The reading takes the observations when one
        # line shows all of them; otherwise the credit page groups them.
        # Only without room for either are the last ones left to the notes.
        first = head["items"][0].page
        if any(i.page is not first for i in head["items"]):
            return grouped_history()
        lines = []
        for row in rows:
            title, text = row.values()
            label = title.split(" / ")[0]
            lines.append(text if text.startswith(label) else f"{title} · {text}")
        reading = (*first.reading, *lines)
        caveats = tuple(dict.fromkeys((*first.caveat, *caveats)))
        def lines_of(texts):
            return _measured_lines(" ".join(" ".join((*caveats, *texts)).split()), style.content_width * .985, style.reading_size)
        limit = max(1, lines_of(first.reading))
        if lines_of(reading) > limit and (grouped := grouped_history()) is not groups:
            return grouped
        while len(reading) > len(first.reading) and lines_of(reading) > limit:
            reading = reading[:-1]
        if lines_of(reading) > READING_LINES:
            return groups
        updated = replace(first, notes=(*first.notes, *notes), reading=(" ".join(" ".join(reading).split()),), caveat=caveats)
        candidate = [replace(i, page=updated) for i in head["items"]]
        # Across several snapshot pages, print the summary only on the first.
        # Every page still carries the point-in-time restrictions and sources.
    return [{**head, "items": candidate}, *(g for g in groups[1:] if g["label"] not in credit)]


def _section_dividers(counts, mode):
    if mode == "never" or (mode == "auto" and 1 + sum(count for _, count in counts) <= DIVIDER_MIN_SLIDES):
        return {}
    sections = []
    for index, (label, count) in enumerate(counts):
        if sections and sections[-1][0] == label:
            sections[-1][2] += count
        else:
            sections.append([label, index, count])
    # Short sections do not need a divider.
    return {index: (label, size) for label, index, size in sections if label and size >= DIVIDER_MIN_SECTION}


def render_portfolio_deck(spec, *, style=DEFAULT_STYLE, section_dividers="auto") -> bytes:
    if section_dividers not in SECTION_DIVIDER_MODES:
        raise ValueError(f"section_dividers deve ser um de {SECTION_DIVIDER_MODES}.")
    prs, counts = _render(spec, style)
    dividers = _section_dividers(counts, section_dividers)
    if dividers:
        prs, _ = _render(spec, style, dividers)
    stream = BytesIO()
    prs.save(stream)
    return stream.getvalue()
