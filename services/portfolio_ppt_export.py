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
    if kind in {"money", "money_value", "number", "percent", "integer"}:
        number = _number(value)
        if number is None:
            return "N/D" if str(value).strip() in {"", "nan", "None"} else str(value)
        decimals = int(places or ("0" if kind == "integer" else "2"))
        scaled = number / 1_000_000 if kind in {"money", "money_value"} else number
        if abs(round(scaled, decimals)) >= 1000:
            # Four or more integer digits: decimals add width, not information,
            # and push a 13-month table onto two slides.
            decimals = 0
        if kind in {"percent", "money", "money_value"} and scaled and round(scaled, decimals) == 0:
            sign = "<" if scaled > 0 else ">−"
            return ("R$ " if kind == "money" else "") + sign + _br(10 ** -decimals, decimals) + (
                "%" if kind == "percent" else " MM" if kind == "money" else "")
        if kind == "money":
            return f"R$ {_br(number / 1_000_000, decimals)} mm"
        if kind == "money_value":
            return _br(number / 1_000_000, decimals)
        return _br(number, decimals) + ("%" if kind == "percent" else "")
    text = str(value).strip()
    return text if text and text not in {"nan", "None", "<NA>", "NaT"} else "N/D"


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean(text: object) -> str:
    """PowerPoint refuses control characters that come with copied clauses."""
    return _CONTROL.sub("", str(text))


def _display_text(value: object) -> str:
    """Only normalize visible units and acronyms. Keep notes and source keys intact."""
    text = re.sub(r"\bFidc(s?)\b", r"FIDC\1", _clean(value))
    text = re.sub(r"R\$ (?:milhões|mm)\b", "R$ MM", text)
    return re.sub(r"(?<=\d) mm\b", " MM", text)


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


def _measured_lines(text: str, width: float, size: float) -> int:
    """Lines a sentence takes, by the real width of its words."""
    count, used = 1, 0.0
    space = text_width(" ", size)
    for word in text.split():
        needed = text_width(word, size)
        if used and used + space + needed > width:
            count, used = count + 1, needed
        else:
            used += needed + (space if used else 0.0)
    return count


def _snapshot_headline(spec):
    """Only compare the current month, at the precision shown in the table."""
    if spec.title != "Snapshot":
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


def _header(prs, spec, style: PortfolioPptStyle):
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.background.fill.solid()
    slide.background.fill.fore_color.rgb = _rgb(style.white)
    headline = _snapshot_headline(spec)
    _text(slide, spec.title, style.margin, style.title_top, 118 if headline else style.content_width, 28,
          size=style.title_size, bold=True, color=style.ink, style=style, font=style.title_font)
    if headline:
        _text(slide, headline, style.margin + 120, style.title_top + 3, style.content_width - 120, 24,
              size=14, bold=True, color=style.ink, style=style, align=PP_ALIGN.RIGHT, font=style.title_font)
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
        top = style.reading_top if taken == 1 else style.reading_top - 5
        _text(slide, " ".join(reading), style.margin, top, style.content_width, 14 * taken,
              size=style.reading_size, color=style.text, style=style)
    source = str(spec.source or "CVM · Informe Mensal · Fundos.NET/B3")
    # The full source is retained in references and notes; this line is a reader aid.
    unique = " · ".join(dict.fromkeys(s.strip() for s in re.split(r" [·•] ", source) if s.strip()))
    footer = "Fonte: " + (unique if len(unique) <= 150 else "CVM e Fundos.NET/B3 · Documentos, datas e critérios nas notas deste slide.")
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
    title_lines = _lines(spec.title, style.content_width, 34)
    title_height = len(title_lines) * 39
    top = min(215, 300 - title_height)
    _text(slide, "\n".join(title_lines), style.margin, top, style.content_width,
          title_height, size=34, bold=True, style=style, font=style.title_font)
    _text(slide, spec.context, style.margin, top + title_height + 12, style.content_width,
          60, size=16, color=style.muted, style=style)
    metadata = spec.metadata if isinstance(spec.metadata, (tuple, list)) else (spec.metadata,)
    # The final table carries the cut, source and coverage.
    slide.notes_slide.notes_text_frame.text = "\n".join(str(item) for item in metadata if item)


_NUMERIC_TOKENS = {"number", "money", "money_value", "percent", "integer"}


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
    """One line when the text fits by its real width; otherwise the estimate,
    which is on the safe side."""
    if "\n" not in text and text_width(text, size, bold=bold) + 14 <= width:
        return 1
    return len(_lines(text, width, size, bold=bold))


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
            if name not in {"money", "money_value", "number"}:
                continue
            scale = 1_000_000 if name != "number" else 1
            values = [abs(number) / scale for column in months if block.formats.get(column, "text") == kind
                      and (number := _number(row[column])) is not None and number != 0]
            if values and max(values) >= 999.995 and min(values) >= 100:
                tokens.update({column: f"{name}:0" for column in months if block.formats.get(column, "text") == kind})
        rows.append(tokens)
    return rows


def _table(slide, block, x, y, width, *, style, compact=False, available=None):
    widths, header_h, heights, size = _table_layout(block, width, style, compact=compact)
    if block.title:
        # The title may be wider than a narrow table: it uses the free width.
        title_size = largest_size((block.title,), width, (style.section_size, 12, 11, 10), bold=True)
        _text(slide, block.title, x, y, width, 19, size=title_size, bold=True, style=style)
        y += 22
    if width > sum(widths) and (width <= _half(style) + 1 or available or sum(widths) > .72 * width):
        widths = [w * width / sum(widths) for w in widths]
    if available and heights:
        extra = max(0, available - (22 if block.title else 0) - header_h - sum(heights))
        heights = [height + min(20., extra / len(heights)) for height in heights]
    width = sum(widths)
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
    for row_index, row_values in enumerate(values):
        for column_index, (column, value) in enumerate(zip(block.frame.columns, row_values)):
            cell = table.cell(row_index, column_index)
            token = block.formats.get(column, "text")
            heading = row_index > 0 and block.frame.index[row_index - 1] in sections
            cell.text = _display_text(value if row_index == 0 or heading else format_cell(value, tokens[row_index - 1].get(column, token)))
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
            is_numeric = column in numeric or token.split(":")[0] in {"money", "money_value", "number", "percent", "integer"}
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
                    run.font.bold = row_index == 0 or column_index == 0 or bool(getattr(block, "snapshot", False) and column_index == 1)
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
    if math.isclose(upper, hi):
        upper += step
    if math.isclose(lower, lo) and lo != 0:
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
            cap = min(cap or limit, limit)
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
            places = 0 if cap >= 10 else 1 if cap >= 1 else 2
            text = f"Eixo limitado a {_br(cap, places)}{'%' if block.unit == '%' else ''} para legibilidade; "
            if len(peaks) <= 2:
                text += "pico de " + "; ".join(f"{show(v, s)} em {month}" for v, month, s in peaks)
            else:
                v, month, s = max(peaks, key=lambda item: item[0])
                text += f"{len(peaks)} meses acima dele, até {show(v, s)} em {month}"
            lines.append(text + ".")
    lines.extend(getattr(block, "caption", ()))
    return variable, lines, cap


def _steady(values, lo, hi):
    """Bounds around an almost flat series: a change of less than a tenth of
    the level must not look like a swing over the whole plot."""
    level = max(abs(v) for v in values)
    missing = .1 * level - (hi - lo)
    return (lo, hi) if missing <= 0 else (max(0, lo - missing / 2) if lo >= 0 else lo - missing / 2, hi + missing / 2)


def _band_height(lines, width):
    return len(_lines("\n".join(lines), width, 10)) * 13 + 4 if lines else 0


def _chart_band(block, width, *, compact=False):
    """Space between the title row and the plot: legend row and notes."""
    from services import portfolio_ppt_charts as charts

    variable, lines, _ = _chart_notes(block)
    return charts.legend_band(block, variable, width, compact=compact) + _band_height(lines, width)


def _kpi(slide, block, x, y, width, height, style):
    _text(slide, block.title, x, y, width, 22, size=style.section_size, bold=True, style=style)
    lines = _lines(block.text, width, 13)
    _text(slide, "\n".join(lines), x, y + 30, width, min(height - 30, len(lines) * 18),
          size=13, color=style.muted, style=style)


def _chart(slide, block, x, y, width, height, style, *, band=None, compact=False):
    """One native chart with title, legend and selected value labels. ``compact``: a small multiple, latest value only."""
    from services import portfolio_ppt_charts as charts

    block = replace(block, title=_display_text(block.title))
    variable, lines, cap = _chart_notes(block)
    notes_height = _band_height(lines, width)
    legend = charts.legend_band(block, variable, width, compact=compact)
    band = max(band or 0, legend + notes_height)
    before = len(slide.shapes)
    if not [s for s, _ in variable if not s.reference]:
        # Nothing to draw: the title and the sentences say why.
        _text(slide, block.title, x, y, width, 22, size=10 if compact else style.section_size, bold=True, style=style)
        if lines:
            # The title of a small multiple is the fund: the sentence below
            # does not say it again.
            said = [line.removeprefix(f"{block.title}: ") for line in lines] if compact else lines
            said = [line[:1].upper() + line[1:] for line in said]
            _text(slide, "\n".join(_lines("\n".join(said), width, 10)), x, y + (18 if compact else 24), width, notes_height,
                  size=10, color=style.muted, style=style)
        return
    # Keep the native chart editable. The surrounding line sits inside the
    # gap between panels and has the same physical corner radius at all sizes.
    frame = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Pt(x - 5), Pt(y - 2),
                                   Pt(width + 10), Pt(height + 4))
    frame.name = "Quadro · " + block.title
    # Some readers apply the theme's shadow even with an empty effectLst.
    for preset in frame._element.xpath("./p:style"):
        frame._element.remove(preset)
    frame.adjustments[0] = min(.5, 7.2 / min(width + 10, height + 4))
    frame.fill.background()
    frame.shadow.inherit = False
    frame.line.color.rgb = _rgb(style.frame)
    frame.line.width = Pt(.75)
    if lines:
        # A note under the title (constant series, capped axis): the only
        # text box a chart may need.
        _text(slide, "\n".join(_lines("\n".join(lines), width, 10)), x + 4, y + charts.TITLE_ROW + legend, width - 8, notes_height,
              size=9, color=style.muted, style=style)
    top = charts.TITLE_ROW + band + 6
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
        lo, hi, step, decimals = _axis_bounds(_steady(values, min(values), max(values)))
        if block.unit == "%" and max(values) < 100.05 and hi > 100:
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
    charts.title_and_legend(chart, block.title, width=width, height=height, legend=len(variable) > 1, font=style.font,
                            names=charts.series_names(block, variable))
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
    from services.portfolio_ppt_content import _is_missing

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
    textual = [column for column in columns[1:] if not (column in block.numeric_columns or block.formats.get(column, "text").split(":")[0] in {"number", "money", "money_value", "percent", "integer"})]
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
    """As drawn: ``_kpi`` beside other blocks (30pt title band, 13pt type on
    18pt lines); the 14pt-line flow text across the slide."""
    if full:
        return (22 if block.title else 0) + len(_lines(block.text, width, DEFAULT_STYLE.table_size)) * 14
    return 30 + len(_lines(block.text, width, 13)) * 18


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
                pieces = _split_to_fit(item, limit - top - .5, style)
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
    # page. Repack only complete appendix tables, in their original order.
    if items and first.group == "Apêndice · séries" and height(last) < .38 * limit:
        parts = [item for shelf in (*previous, *last)
                 for col in (shelf["cols"] or [[shelf["full"]]]) for item in col]
        ids = {id(item) for item in parts}
        original = [item for item in items if id(item) in ids]
        if len(original) == len(parts) and all(item.group == first.group and hasattr(item.block, "frame")
                                               and not item.follows for item in original):
            best = min(height(previous), height(last))
            for split in range(1, len(original)):
                if original[split].block.title.endswith("(cont.)"):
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


def _place(shelves, style):
    """Positions for one slide, top to bottom. Side-by-side blocks start on
    one line; a chart beside a single taller table takes its height."""
    half = _half(style)

    # Two short tables alone are easier to scan from top to bottom.
    # Align the series column along the same left margin.
    if len(shelves) == 1 and (cols := shelves[0]["cols"]) and all(len(col) == 1 for col in cols):
        pair = [col[0] for col in cols]
        if all(item.group == "Apêndice · séries" and hasattr(item.block, "frame")
               and item.block.title.startswith("Rentabilidade") and len(item.block.frame) <= 3 for item in pair):
            wide = [replace(i, full=True, height=_measure(i.block, style.content_width, style, i.compact)) for i in pair]
            if sum(i.height for i in wide) + BLOCK_GAP <= style.content_bottom - style.content_top:
                shelves = [{"full": item, "cols": None} for item in wide]

    # A third chart can use the whole row below a pair. Keep
    # small supplementary tables with the data they qualify in other cases.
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
    read = set() if read is None else read
    pages = list(dict.fromkeys(id(item.page) for item in items))
    by_id = {id(item.page): item.page for item in items}
    first = by_id[pages[0]] if pages else fallback
    notes = [note for page_id in pages for note in by_id[page_id].notes]
    caveat = [sentence for page_id in pages for sentence in by_id[page_id].caveat]
    reading = [sentence for page_id in pages for sentence in by_id[page_id].reading if sentence not in read]
    read.update(reading)
    sources = dict.fromkeys(by_id[pid].source for pid in pages if by_id[pid].source)
    notes.extend(by_id[pid].context for pid in pages if by_id[pid].context != first.context)
    return replace(first, title=title, source=" • ".join(sources) or first.source,
                   notes=tuple(dict.fromkeys(notes)), blocks=tuple(item.block for item in items),
                   caveat=tuple(dict.fromkeys(caveat)), reading=tuple(dict.fromkeys(reading)))


def _draw_items(prs, title, items, style, fallback, read=None):
    from services.portfolio_ppt_content import ChartBlock, TableBlock

    slide = _header(prs, _slide_spec(title, items, fallback, read), style)
    for item in items:
        if isinstance(item.block, ChartBlock):
            _chart(slide, item.block, item.x, item.y, item.width, item.height, style, band=item.band)
        elif isinstance(item.block, TableBlock):
            _table(slide, item.block, item.x, item.y, item.width, style=style, compact=item.compact, available=item.height)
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
    return (count, 1) if count <= 2 else (2, 2) if count <= 4 else (3, 2) if count <= 6 else (3, 3) if count <= 9 else (4, 3)


def _draw_grid(prs, page, style):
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
        columns, rows = _grid_shape(len(group))
        gap = style.gap
        width = (style.content_width - gap * (columns - 1)) / columns
        height = (style.content_bottom - style.content_top - BLOCK_GAP * (rows - 1)) / rows
        title = _numbered(page.title, count + 1, math.ceil(len(charts) / 12))
        slide = _header(prs, replace(page, title=title, blocks=tuple(group)), style)
        for index, block in enumerate(group):
            row_size = min(columns, len(group) - (index // columns) * columns)
            x = style.margin + (index % columns + (columns - row_size) / 2) * (width + gap)
            y = style.content_top + (index // columns) * (height + BLOCK_GAP)
            if block.axis_range and len(block.series) == 1 and not block.caption:
                spec = block.series[0]
                values = [v for v in spec.values if v is not None]
                span = max(block.axis_range) - min(block.axis_range)
                if values and 0 < max(values) - min(values) < .05 * span:
                    # Keep the cross-fund scale and spell out the variation
                    # that otherwise disappears against the larger funds.
                    note = _flat_reading(spec, spec.values, block.categories)
                    if _measured_lines(note, width - 8, 10) == 1:
                        block = replace(block, caption=(note,))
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
            _draw_grid(prs, pages[0], style)
        else:
            packed = _pack(group["items"], style)
            _balance_last_tables(packed, style, group["items"])
            slides = [_place(shelves, style) for shelves in packed]
            # A slide shared by two sections names both.
            titles = [" · ".join(dict.fromkeys(item.group for item in placed if item.group)) or group["title"] for placed in slides]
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
                original = titles[position]
                numbered = _numbered(title, titles[:position + 1].count(original), titles.count(original))
                _draw_items(prs, numbered, placed, style, pages[0], read)
        counts.append((group["label"], len(prs.slides._sldIdLst) - before))
    return prs, counts


def _merge_small_themes(groups, style):
    """Analysis themes keep a slide each, except when consecutive themes fit on
    one slide together (e.g. constant series that became sentences)."""
    from services.portfolio_ppt_content import SECTION_APPENDIX, SECTION_COVERAGE, SECTION_DOCUMENTS, THEME_TITLES

    themes = set(THEME_TITLES.values())
    closing = {SECTION_APPENDIX, SECTION_DOCUMENTS}
    merged = []
    for group in groups:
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
        said = rest if colon and "\n" not in rest and title.startswith(label) else item.block.text
        line = " ".join(f"{title}: {said}".split())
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
