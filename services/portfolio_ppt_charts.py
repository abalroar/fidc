"""Native Office charts of the portfolio deck: lines, columns and stacked columns.

Charts retain their native series and workbooks. The title sits on the
surrounding frame, outside the coordinates that Office uses for the legend.
"""

from __future__ import annotations

from datetime import date
import math

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_AXIS_CROSSES, XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.dml import MSO_LINE_DASH_STYLE, MSO_PATTERN_TYPE
from pptx.oxml.ns import qn
from pptx.util import Pt

from services.portfolio_ppt_metrics import text_width

INK = "000512"
ORANGE = "EC7000"
GREY_DARK = "595959"
GREY = "878787"
GREY_LIGHT = "C4C4C4"
WHITE = "FFFFFF"

#: Labels above this many series are reduced to the latest period.
FULL_LABEL_SERIES = 2
#: A stacked segment smaller than this share of the tallest column has no label.
SEGMENT_LABEL_SHARE = .08
LABEL_SIZE = 9.0
LAST_LABEL_SIZE = 10.0
LEGEND_ROW = 14.0

_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"


def _el(tag, **attributes):
    prefix, name = tag.split(":")
    element = etree.Element(f"{{{_C if prefix == 'c' else _A}}}{name}")
    for key, value in attributes.items():
        element.set(key, str(value))
    return element


def _sub(parent, tag, **attributes):
    element = _el(tag, **attributes)
    parent.append(element)
    return element


def _rgb(value):
    return RGBColor.from_string(value)


def _light(color):
    """A grey that needs dark text on it (and is too pale to be a text colour)."""
    red, green, blue = (int(color[index:index + 2], 16) for index in (0, 2, 4))
    return color == ORANGE or (red + green + blue > 384 and max(red, green, blue) - min(red, green, blue) < 24)


def number_format(unit, decimals):
    places = "." + "0" * decimals if decimals else ""
    # Some readers interpret Excel's locale marker as a dollar sign, even
    # on percentages. The unit is already present in the panel heading.
    return f'0{places}' + ('"%"' if unit == "%" else "")


def _text_properties(parent, *, size, bold, color, font, rotate=False):
    tx = _sub(parent, "c:txPr")
    body = _sub(tx, "a:bodyPr")
    if rotate:
        body.set("rot", "-5400000")
        body.set("vert", "horz")
    _sub(tx, "a:lstStyle")
    paragraph = _sub(tx, "a:p")
    properties = _sub(_sub(paragraph, "a:pPr"), "a:defRPr", sz=int(size * 100), b=int(bold))
    _sub(_sub(properties, "a:solidFill"), "a:srgbClr", val=color)
    _sub(properties, "a:latin", typeface=font)
    _sub(paragraph, "a:endParaRPr", lang="pt-BR")


def _shape(parent, fill):
    sp = _sub(parent, "c:spPr")
    if fill:
        _sub(_sub(sp, "a:solidFill"), "a:srgbClr", val=fill)
    else:
        _sub(sp, "a:noFill")
    _sub(_sub(sp, "a:ln"), "a:noFill")


def _flags(parent, *, value=False):
    for name, flag in (("showLegendKey", 0), ("showVal", int(value)), ("showCatName", 0), ("showSerName", 0),
                       ("showPercent", 0), ("showBubbleSize", 0)):
        _sub(parent, f"c:{name}", val=flag)


def _localized_label(label, text, *, size, bold, color, font):
    """Editable PowerPoint data label. Never infer the display locale from the OS."""
    rich = _sub(_sub(label, "c:tx"), "c:rich")
    _sub(rich, "a:bodyPr")
    _sub(rich, "a:lstStyle")
    run = _sub(_sub(rich, "a:p"), "a:r")
    attrs = _sub(run, "a:rPr", lang="pt-BR", sz=int(size * 100), b=int(bold))
    _sub(_sub(attrs, "a:solidFill"), "a:srgbClr", val=color)
    _sub(attrs, "a:latin", typeface=font)
    _sub(run, "a:t").text = text


def label_series(ser, count, *, fmt, position, color, font, highlight=None, hidden=(), last=None,
                 size=LABEL_SIZE, positions=None, texts=None, backed=()):
    """Opt in to each displayed point. A series-wide showVal resurrects
    deleted labels in some viewers. The numeric cells always stay intact."""
    for existing in ser.findall(qn("c:dLbls")):
        ser.remove(existing)
    indices = [i for i in range(count) if i not in hidden and (texts is None or texts[i] is not None)]
    if not indices:
        return
    labels = _el("c:dLbls")
    last = count - 1 if last is None else last
    for index in indices:
        end = index == last
        fill = highlight if end else None
        ink = (INK if _light(fill) else WHITE) if fill else color
        pts = LAST_LABEL_SIZE if end else size
        label = _sub(labels, "c:dLbl")
        _sub(label, "c:idx", val=index)
        # Integers do not require punctuation. Keep these linked directly
        # to the workbook. Decimal and grouped labels retain Brazilian text.
        text = texts[index] if texts is not None else ""
        literal = any(symbol in text for symbol in ".,<>")
        if literal:
            _localized_label(label, text, size=pts, bold=end, color=ink, font=font)
        _sub(label, "c:numFmt", formatCode=fmt, sourceLinked=0)
        _shape(label, fill or (WHITE if index in backed else None))
        _text_properties(label, size=pts, bold=end, color=ink, font=font)
        _sub(label, "c:dLblPos", val=(positions or {}).get(index, position))
        _flags(label, value=not literal)
    _sub(labels, "c:numFmt", formatCode=fmt, sourceLinked=0)
    _shape(labels, None)
    _text_properties(labels, size=size, bold=False, color=color, font=font)
    _sub(labels, "c:dLblPos", val=position)
    _flags(labels)
    ser.find(qn("c:cat")).addprevious(labels)


def _manual_layout(target, x, y, w=None, h=None, *, inner=False):
    layout = target.find(qn("c:layout"))
    if layout is None:
        layout = _el("c:layout")
        # Schema position: first in plotArea; after c:tx in a title; after
        # c:legendPos and any c:legendEntry in a legend.
        anchors = [child for child in target if child.tag in {qn("c:tx"), qn("c:legendPos"), qn("c:legendEntry")}]
        if anchors:
            anchors[-1].addnext(layout)
        else:
            target.insert(0, layout)
    for child in list(layout):
        layout.remove(child)
    manual = _sub(layout, "c:manualLayout")
    if inner:
        _sub(manual, "c:layoutTarget", val="inner")
    items = [("xMode", "edge"), ("yMode", "edge")]
    if w is not None:
        items += [("wMode", "factor"), ("hMode", "factor")]
    items += [("x", round(x, 4)), ("y", round(y, 4))]
    if w is not None:
        items += [("w", round(w, 4)), ("h", round(h, 4))]
    for name, value in items:
        _sub(manual, f"c:{name}", val=value)


def legend_rows(names, width, *, lines=False):
    """Reserve a row of its own for the legend in every application."""
    if len(names) < 2:
        return 0
    used, rows = 0., 1
    for name in names:
        entry = text_width(name, 9) * 1.10 + (46 if lines else 30)
        if used and used + entry > width - 12:
            rows += 1
            used = 0
        used += entry
    return rows


def chart_legend(chart, names, width, height, font, *, lines=False):
    # Viewers recentre a built-in title even if its manual layout says x=0.
    # The panel owns that title. Exclude it from native chart layout entirely.
    chart.has_title = False
    chart.has_legend = len(names) > 1
    if not chart.has_legend:
        return
    chart.legend.position = XL_LEGEND_POSITION.TOP
    chart.legend.include_in_layout = False
    chart.legend.font.size = Pt(9)
    chart.legend.font.name = font
    chart.legend.font.color.rgb = _rgb(GREY_DARK)
    rows = legend_rows(names, width, lines=lines)
    element = chart._chartSpace.find(qn("c:chart")).find(qn("c:legend"))
    _manual_layout(element, .01, 0., .98, min(.42, (rows * LEGEND_ROW + 4) / height))


def category_axis(chart, categories, *, font, size=9, width=440.0):
    axis = chart.category_axis
    axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
    axis.tick_labels.font.name = font
    axis.tick_labels.font.size = Pt(size)
    axis.tick_labels.font.color.rgb = _rgb(GREY_DARK)
    axis.format.line.color.rgb = _rgb(GREY_LIGHT)
    axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE
    # python-pptx has no writer for this pair of OOXML properties. A bare
    # Python attribute would leave PowerPoint free to rotate crowded months.
    dates = chart._chartSpace.xpath(".//c:dateAx")
    if dates:
        # Multi-level text categories ignore tickLblSkip in some Office
        # renderers. A real monthly axis preserves the full date in Excel.
        ax = dates[0]
        ax.find(qn("c:auto")).set("val", "0")
        ax.find(qn("c:baseTimeUnit")).set("val", "months")
        room = max(2, int((width - 62) / 37))
        step = max(1, math.ceil((len(categories) - 1) / (room - 1)))
        major = next((v for v in (1, 2, 3, 4, 6, 12, 18, 24) if v >= step), step)
        _sub(ax, "c:majorUnit", val=major)
        _sub(ax, "c:majorTimeUnit", val="months")
        axis.tick_labels.number_format = "mm/yy"
        axis.tick_labels.number_format_is_linked = False
    elif categories:
        ax = chart._chartSpace.xpath(".//c:catAx")[0]
        room = max(2, int((width - 52) / 39))
        step = max(1, math.ceil((len(categories) - 1) / (room - 1)))
        skip = next((v for v in (1, 2, 3, 4, 6, 12, 18, 24) if v >= step), step)
        for name in ("tickLblSkip", "tickMarkSkip"):
            for existing in ax.findall(qn("c:" + name)):
                ax.remove(existing)
            node = _el("c:" + name, val=skip)
            after = ax.xpath("./c:noMultiLvlLbl | ./c:extLst")
            if after:
                after[0].addprevious(node)
            else:
                ax.append(node)
    for body in chart._chartSpace.xpath(".//c:catAx/c:txPr/a:bodyPr"):
        body.set("rot", "0")


def hide_value_axis(chart, lo, hi):
    axis = chart.value_axis
    axis.minimum_scale, axis.maximum_scale = lo, hi
    axis.visible = False
    axis.tick_label_position = XL_TICK_LABEL_POSITION.NONE
    axis.format.line.fill.background()
    axis.has_major_gridlines = False
    axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE


def month_categories(data, categories, width=440.0):
    """One complete month key per cell, never a hierarchy rendered as 11 | 25."""
    months = "jan fev mar abr mai jun jul ago set out nov dez".split()
    parsed = [str(label).split("/") for label in categories]
    if len(parsed) > 14 and len(parsed) * 13 > width - 54 and all(
        len(pair) == 2 and pair[0] in months and pair[1].isdigit() and len(pair[1]) in (2, 4)
        for pair in parsed
    ):
        dates = [date(int(y) + (2000 if len(y) == 2 else 0), months.index(m) + 1, 1) for m, y in parsed]
        if all((b.year - a.year) * 12 + b.month - a.month == 1 for a, b in zip(dates, dates[1:])):
            data.categories = dates
            data.categories.number_format = "mm/yy"
            return
    data.categories = list(categories)


def plot_layout(chart, *, width, height, top, left=6.0, right=6.0, bottom=23.0):
    area = chart._chartSpace.xpath(".//c:plotArea")[0]
    _manual_layout(area, left / width, top / height, max(.3, 1 - (left + right) / width),
                   max(.25, 1 - (top + bottom) / height), inner=True)


def _gaps(chart):
    main = chart._chartSpace.xpath("./c:chart")[0]
    elements = main.xpath("./c:dispBlanksAs")
    gaps = elements[0] if elements else _el("c:dispBlanksAs")
    gaps.set("val", "gap")
    if not elements:
        main.append(gaps)


def label_color(color):
    return "B74D00" if color == ORANGE else GREY_DARK if _light(color) else color


def series_names(block, variable, *, compact=False):
    """Legend text of each series. With more lines than can be labelled the
    legend carries the latest value, so end labels never overlap."""
    drawn = [spec for spec, _ in variable if not spec.reference]
    if block.kind == "stacked" and len(block.categories) > 16 and 1 < len(drawn) <= 3 and block.unit == "%":
        return [f"{s.label} {format_value(vals[-1], s, 1)}" if vals and vals[-1] is not None else s.label
                for s, vals in variable]
    if block.kind == "line" and not compact and len(drawn) == 2:
        last_month = max((_last_index(v) for s, v in variable if not s.reference and _last_index(v) is not None), default=-1)
        labels = []
        for s, v in variable:
            i = _last_index(v)
            if not s.reference and i is not None and i < last_month:
                labels.append(f"{s.label} ({block.categories[i]} · {format_value(v[i], s, places(s, v))})")
            else:
                labels.append(s.label)
        return labels
    if block.kind != "line" or compact or len(drawn) <= FULL_LABEL_SERIES:
        return [spec.label for spec, _ in variable]
    names = []
    for spec, values in variable:
        last = _last_index(values)
        names.append(spec.label if spec.reference or last is None else
                     f"{spec.label}: {format_value(values[last], spec, places(spec, values))}")
    return names


def legend_band(block, variable, width, *, compact=False):
    """Height the legend needs below the title row."""
    rows = legend_rows(series_names(block, variable, compact=compact), width, lines=block.kind == "line")
    return rows * LEGEND_ROW


def _labels_below(values, span):
    """Points whose label goes under the line: where the line bends upwards,
    and at an end it comes down to. Above the point it would cross the line."""
    below = []
    for index, value in enumerate(values):
        around = [values[i] for i in (index - 1, index + 1) if 0 <= i < len(values) and values[i] is not None]
        if value is not None and around and sum(around) / len(around) - value > .035 * span:
            below.append(index)
    return below


def _crosses_label(lines, index, value, position, half_width, slot, y_scale):
    """Project the two neighbouring segments into the label's footprint.

    A label above a falling line can be crossed even when all the text
    boxes are disjoint. Allow for the marker and for Office's inset.
    """
    direction = 1 if position == "t" else -1
    fraction = min(1., half_width / slot)
    for line in lines:
        if line[index] is None:
            continue
        start = (line[index] - value) * y_scale * direction
        for j in (index - 1, index + 1):
            if not 0 <= j < len(line) or line[j] is None:
                continue
            end = start + (line[j] - line[index]) * y_scale * direction * fraction
            if min(start, end) <= 18 and max(start, end) >= 4:
                return True
    return False


def _last_index(values):
    return max((index for index, value in enumerate(values) if value is not None), default=None)


def _hidden_labels(values, *, slot, decimals, unit="%", blocked=(), y_scale=0.):
    """Keep endpoints, extremes and inflections if their labels fit.

    We hide labels rather than points. No interpolation, thinning of the
    workbook or change in the scale is involved.
    """
    unavailable = set(blocked)
    available = [i for i, value in enumerate(values) if value is not None and i not in unavailable]
    if not available:
        return set(range(len(values)))
    # Width also accounts for the backing of the latest label.
    suffix = "%" if unit == "%" else ""
    def label(i):
        if values[i] and not round(values[i], decimals):
            return (">−" if values[i] < 0 else "<") + f"{10 ** -decimals:.{decimals}f}" + suffix
        return f"{values[i]:,.{decimals}f}" + suffix
    def half(i):
        return (text_width(label(i), LAST_LABEL_SIZE, bold=True) + 6) / 2
    def bend(i):
        if i in (0, len(values) - 1) or values[i - 1] is None or values[i + 1] is None:
            return 0.
        return abs(values[i] - (values[i - 1] + values[i + 1]) / 2)

    # The explicit inequality badge keeps a tiny amount distinct from zero.
    choices = available
    first, last = choices[0], choices[-1]
    priority = [last, first, max(choices, key=values.__getitem__), min(choices, key=values.__getitem__)]
    priority.extend(sorted(choices, key=bend, reverse=True))
    kept = set()
    for i in dict.fromkeys(priority):
        # On a single line, an isolated peak can be far above either
        # endpoint despite their neighbouring months. Its label goes on
        # the outside of the bend and needs no horizontal separation.
        if any(abs(i - j) * slot < half(i) + half(j)
               and abs(values[i] - values[j]) * y_scale < 32 for j in kept):
            continue
        if i not in (first, last) and any(label(i) == label(j) and
                (round(values[i], decimals) in (0, 100) or abs(i - j) < 4) for j in kept):
            continue
        kept.add(i)
    return set(range(len(values))) - kept


def _select_labels(values, hidden, budget):
    """Preserve endpoint and extreme readings. Do not fill a quiet line with labels."""
    candidates = [i for i, v in enumerate(values) if v is not None and i not in hidden]
    if len(candidates) <= budget:
        return set(hidden)
    chosen = list(dict.fromkeys((candidates[-1], candidates[0], max(candidates, key=values.__getitem__),
                                 min(candidates, key=values.__getitem__))))
    return set(range(len(values))).difference(chosen[:budget])


def coincident_pair(pair):
    """Only actual observations, never rounded matches or two missing values."""
    if len(pair) != 2:
        return set(), 0
    common = {i for i, (a, b) in enumerate(zip(*pair)) if a is not None and b is not None}
    same = {i for i in common if pair[0][i] == pair[1][i]}
    return same, len(common)


def _legible_step(lo, hi, step, height):
    """At least 14 pt between the 9 pt labels, including in a three-row grid."""
    intervals = max(1, int(height / 14))
    multiple = max(1, math.ceil((hi - lo) / (step * intervals) - 1e-8))
    return multiple * step


def line_chart(slide, block, variable, x, y, width, height, *, colors, font, top, bounds, cap=None, compact=False):
    """Use readable labels for up to two series and a legend with last values for more."""
    drawn = [spec for spec, _ in variable if not spec.reference]
    full = len(drawn) <= FULL_LABEL_SERIES and not compact
    data = CategoryChartData()
    month_categories(data, block.categories, width)
    names = series_names(block, variable, compact=compact)
    for name, (_, values) in zip(names, variable):
        data.add_series(name, values)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.LINE, Pt(x), Pt(y), Pt(width), Pt(height), data).chart
    chart_legend(chart, names, width, height, font, lines=True)
    chart.font.name, chart.font.size = font, Pt(9)
    lo, hi, step, decimals = bounds
    if full:
        # Room above (and, with a second series labelled below, under) the lines.
        span = (hi - lo) or 1
        lows = [values[index] for spec, values in variable if len(drawn) == 1 and not spec.reference for index in _labels_below(values, span)]
        # Include label height, not just a fraction of the data range. A
        # legend can leave less than 100 pt of plot on a two-row slide.
        plot_height = max(60., height - top - 23.)
        pad = max(.15, 20. / (plot_height - 20))
        under = len(drawn) == 2 or lo < 0 or any(value - lo < span * pad for value in lows)
        if under:
            pad = max(.15, 20. / (plot_height - 40))
        hide_value_axis(chart, lo - span * pad if under else lo, hi + span * pad)
        if lo >= 0:
            # The room under the lines is not a negative area: the months
            # stay at the bottom, not across the labels.
            chart.value_axis.crosses = XL_AXIS_CROSSES.MINIMUM
    else:
        axis = chart.value_axis
        step = _legible_step(lo, hi, step, height - top - 23)
        if decimals and math.isclose(step, round(step), abs_tol=1e-10):
            # Also require the origin of the ticks to be integral.
            if math.isclose(lo, round(lo), abs_tol=1e-10):
                decimals = 0
        axis.minimum_scale, axis.maximum_scale, axis.major_unit = lo, hi, step
        axis.tick_labels.font.name, axis.tick_labels.font.size = font, Pt(9)
        axis.tick_labels.font.color.rgb = _rgb(GREY_DARK)
        axis.tick_labels.number_format = number_format(block.unit if block.unit == "%" else "", decimals)
        axis.tick_labels.number_format_is_linked = False
        axis.has_major_gridlines = True
        axis.major_gridlines.format.line.color.rgb = _rgb("E6E6E6")
        axis.format.line.fill.background()
        axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE
    category_axis(chart, block.categories, font=font, size=9, width=width)
    _gaps(chart)
    axis_width = max((text_width(f"{v:.{decimals}f}" + ("%" if block.unit == "%" else ""), 9)
                      for v in (lo, hi)), default=0)
    plot_layout(chart, width=width, height=height, top=top, left=6.0 if full else max(34., axis_width + 10),
                right=30.0 if full else 14.)
    order = 0
    # Two labelled lines: at each month the higher value goes above its point
    # and the lower one below, also where the lines cross. A single line has
    # each label on the outer side of its bend.
    pair = [values for spec, values in variable if not spec.reference] if full and len(drawn) == 2 else []
    same, common = coincident_pair(pair)
    mostly_equal = len(same) >= 3 and 2 * len(same) >= common
    slot = (width - 36) / max(1, len(block.categories))
    occupied = []
    plot_height = max(1., height - top - 23.)
    plot_span = (chart.value_axis.maximum_scale - chart.value_axis.minimum_scale) or 1.
    for native, (spec, values) in zip(chart.series, variable):
        color = GREY_DARK if spec.reference else colors(spec)
        native.format.line.color.rgb = _rgb(color)
        native.format.line.width = Pt(1.0 if spec.reference else 1.75)
        if spec.reference or (mostly_equal and order == 1):
            native.format.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        isolated = any(value is not None and (i == 0 or values[i-1] is None)
                       and (i + 1 == len(values) or values[i+1] is None) for i, value in enumerate(values))
        native.marker.style = (XL_MARKER_STYLE.CIRCLE if not spec.reference and (not compact or isolated)
                               else XL_MARKER_STYLE.NONE)
        if native.marker.style == XL_MARKER_STYLE.CIRCLE:
            native.marker.size = 4
            native.marker.format.fill.solid()
            native.marker.format.fill.fore_color.rgb = _rgb(color)
            native.marker.format.line.fill.background()
        native.smooth = False
        if spec.reference:
            continue
        last = _last_index(values)
        if last is None:
            continue
        hidden = {index for index, value in enumerate(values) if value is not None and cap is not None and value > cap}
        if full:
            default = "b" if order == 1 else "t"
            positions = {}
            if pair:
                other = pair[1 - order]
                positions = {index: "t" if value > other[index] else "b" for index, value in enumerate(values)
                             if value is not None and other[index] is not None and value != other[index]}
                # At identical values, one label on the outside of the
                # bend is enough. Keep both native lines and both cells.
                below = set(_labels_below(values, plot_span))
                positions.update({i: "b" if i in below else "t" for i in same})
            else:
                positions = {index: "b" for index in _labels_below(values, (hi - lo) or 1)}
            precision = places(spec, values)
            hidden = _hidden_labels(values, slot=slot, decimals=precision, unit=spec.unit, blocked=hidden,
                                    y_scale=plot_height / plot_span if len(variable) == 1 else 0.)
            if pair:
                if order == 1:
                    hidden.update(same)
                # A series that stops early has its value and date in the
                # legend. Two adjacent end boxes can overlap at this scale.
                other_end = _last_index(other)
                if other_end is not None and last < other_end:
                    hidden.add(last)
                if mostly_equal:
                    for i, v in enumerate(values):
                        if v is None or other[i] is None or i in same or i == last:
                            continue
                        if abs(v - other[i]) * plot_height <= 4 * plot_span:
                            # Keep the outside label of a near-coincident
                            # local extremum; the inner one crosses the line.
                            if (positions.get(i, default) == "b") != (i in below):
                                hidden.add(i)
                # Adjacent months of different lines can collide even when
                # every series fits on its own. Retain both endpoint labels.
                for i, value in enumerate(values):
                    if value is None or i in hidden:
                        continue
                    near = (i * slot, value * plot_height / plot_span + (10 if positions.get(i, default) == "t" else -10))
                    width_pt = text_width(format_value(value, spec, precision), LAST_LABEL_SIZE, bold=True) + 7
                    if i != last and any(abs(near[0] - x0) < (w0 + width_pt) / 2 and abs(near[1] - y0) < 15
                                         for x0, y0, w0 in occupied):
                        hidden.add(i)
                    else:
                        occupied.append((*near, width_pt))
            labels = [format_value(v, spec, precision) if v is not None else None for v in values]
            hidden = _select_labels(values, hidden, 3 if pair else 4)
            lines = [line for _, line in variable]
            for i, value in enumerate(values):
                if value is None or i in hidden:
                    continue
                side = positions.get(i, default)
                opposite = "b" if side == "t" else "t"
                size = LAST_LABEL_SIZE if i == last else LABEL_SIZE
                half = text_width(labels[i], size, bold=i == last) / 2 + 1.5
                args = (half, slot, plot_height / plot_span)
                if not _crosses_label(lines, i, value, side, *args):
                    continue
                # With both lines present, switching sides can cover the other
                # series or swap their labels. Keep the final badge outside.
                if (not pair or other[i] is None or i in same) and not _crosses_label(
                        lines, i, value, opposite, *args):
                    positions[i] = opposite
                elif i == last:
                    if 2 * half + 8 <= 30 + slot / 2 and (not pair or other[i] is None
                            or abs(other[i] - value) * plot_height / plot_span >= 17):
                        positions[i] = "r"
                else:
                    hidden.add(i)
            # In a mixed-sign series the zero axis crosses the plot. A thin
            # grey line through a positive number can look like a minus sign.
            # Protect just the labels facing the axis within its footprint.
            backed = {i for i, v in enumerate(values) if lo < 0 and v is not None and i not in hidden
                      and positions.get(i, default) == ("b" if v > 0 else "t")
                      and 4 <= abs(v) * plot_height / plot_span <= 19}
            label_series(native._element, len(values), fmt=number_format(spec.unit, precision),
                         position=default, color=label_color(color), font=font, texts=labels,
                         highlight=color, hidden=hidden, last=last, positions=positions, backed=backed)
        order += 1
    return chart


def column_chart(slide, block, variable, x, y, width, height, *, colors, font, top, cap=None):
    """Columns. One series: history in grey, the latest month in orange.
    Several: side by side. ``stacked``: parts with their total on top."""
    stacked = block.kind == "stacked" and len(variable) > 1
    data = CategoryChartData()
    month_categories(data, block.categories, width)
    for name, (_, values) in zip(series_names(block, variable), variable):
        data.add_series(name, values)
    totals = [sum(v for v in column if v is not None) if any(v is not None for v in column) else None
              for column in zip(*(values for _, values in variable))]
    shares = block.unit == "%" and all(t is None or abs(t - 100) < .5 for t in totals)
    show_total = stacked and len(variable) > 1 and not shares
    if show_total:
        data.add_series("Total", totals)
    kind = XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED
    chart = slide.shapes.add_chart(kind, Pt(x), Pt(y), Pt(width), Pt(height), data).chart
    chart_legend(chart, series_names(block, variable), width, height, font)
    chart.font.name, chart.font.size = font, Pt(9)
    plot = chart.plots[0]
    dense = width / len(block.categories) < 28
    plot.gap_width = 22 if dense else (45 if stacked or len(variable) == 1 else 35)
    plot.overlap = 100 if stacked else 0
    values_all = [v for _, values in variable for v in values if v is not None]
    # Positive and negative portions extend independently.
    peak = max((sum(v for v in column if v is not None and v > 0) for column in
                zip(*(values for _, values in variable))), default=0.) if stacked else max([*values_all, 0.0])
    low = min((sum(v for v in column if v is not None and v < 0) for column in
               zip(*(values for _, values in variable))), default=0.) if stacked else min([0., *values_all])
    hide_value_axis(chart, low * 1.15 if low < 0 else 0.0, cap or (peak or 1) * (1.22 if not stacked or show_total else 1.08))
    category_axis(chart, block.categories, font=font, width=width)
    _gaps(chart)
    if shares and stacked and dense:
        axis = chart.value_axis
        axis.visible = True
        axis.tick_label_position = XL_TICK_LABEL_POSITION.LOW
        axis.maximum_scale, axis.major_unit = 100, 25
        axis.tick_labels.font.name, axis.tick_labels.font.size = font, Pt(9)
        axis.tick_labels.font.color.rgb = _rgb(GREY_DARK)
        axis.tick_labels.number_format = number_format("%", 0)
        axis.tick_labels.number_format_is_linked = False
        axis.format.line.fill.background()
    plot_layout(chart, width=width, height=height, top=top, left=32.0 if shares and stacked and dense else 6., right=8.0)
    if stacked:
        # The same share occupies fewer points in a panel with a long
        # legend, a footnote or a total. Reserve space for decimal commas.
        span = chart.value_axis.maximum_scale - chart.value_axis.minimum_scale
        points_per_unit = max(0., height - top - 23.) / span if span > 0 else 0.
    slot = (width - 14) / max(1, len(block.categories)) * (1 if stacked else 1 / (len(variable) + .3))
    for index, (native, (spec, values)) in enumerate(zip(chart.series, variable)):
        color = colors(spec)
        native.format.fill.solid()
        native.format.fill.fore_color.rgb = _rgb(color)
        native.invert_if_negative = False
        last = _last_index(values)
        if last is None:
            continue
        fmt = number_format(spec.unit if spec.unit == "%" else "", places(spec, values))
        # Thin labels to reserve nine points of type even in long histories.
        shown = [format_value(v, spec, places(spec, values)) if v is not None else None for v in values]
        size = LABEL_SIZE
        if stacked:
            # No label for slivers, nor for a part that is the whole column
            # (the total above already says it).
            precision = places(spec, values)
            total_digits = places(variable[0][0], totals)
            hidden = {i for i, v in enumerate(values) if v is None or (peak and abs(v) < SEGMENT_LABEL_SHARE * peak)
                      or (show_total and totals[i] is not None and
                          round(v, precision) == round(totals[i], total_digits))}
            # Check both dimensions of the segment. A point hidden here
            # still appears in the native series and its workbook.
            bar_width = (width - (42 if shares and dense else 14)) / len(values) / (1 + plot.gap_width / 100)
            for i, value in enumerate(values):
                if i in hidden:
                    continue
                font_size = LAST_LABEL_SIZE if i == last else size
                if (abs(value) * points_per_unit < font_size + 3 or
                        text_width(shown[i], LAST_LABEL_SIZE, bold=True) + 2 > bar_width):
                    hidden.add(i)
            hidden = _hidden_labels(values, slot=slot, decimals=precision, unit=spec.unit, blocked=hidden)
            text = INK if _light(color) else WHITE
            label_series(native._element, len(values), fmt=fmt, position="ctr", color=text, font=font,
                         highlight=None, hidden=_select_labels(values, hidden, 3), last=last, texts=shown)
        elif len(variable) == 1:
            # History in grey, the latest month in the accent colour.
            native.format.fill.fore_color.rgb = _rgb(GREY)
            point = native.points[last]
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = _rgb(ORANGE)
            # A column cut by the capped axis has its value in the note under
            # the title; its label would land on the title.
            hidden = {i for i, v in enumerate(values) if cap is not None and v is not None and v > cap}
            # A flat top alone can suggest two equal observations. Use a
            # native pattern for every off-scale column and date its value
            # in the caption. The embedded series retains the full value.
            for i in sorted(hidden):
                fill = native.points[i].format.fill
                fill.patterned()
                fill.pattern = MSO_PATTERN_TYPE.LIGHT_UPWARD_DIAGONAL
                fill.fore_color.rgb = _rgb(ORANGE if i == last else GREY_DARK)
                fill.back_color.rgb = _rgb(WHITE)
            span = chart.value_axis.maximum_scale - chart.value_axis.minimum_scale
            hidden = _hidden_labels(values, slot=slot, decimals=places(spec, values), unit=spec.unit, blocked=hidden,
                                    y_scale=max(0., height - top - 23.) / span if span > 0 else 0.)
            label_series(native._element, len(values), fmt=fmt, position="outEnd", color=GREY_DARK, font=font,
                         highlight=ORANGE, hidden=_select_labels(values, hidden, 5), last=last, size=size, texts=shown)
        else:
            label_series(native._element, len(values), fmt=fmt, position="outEnd", color=label_color(color), font=font,
                         highlight=color, last=last, size=size,
                         hidden=_select_labels(values, _hidden_labels(values, slot=slot, decimals=places(spec, values),
                                                                     unit=spec.unit), 3), texts=shown)
    if show_total:
        unit = variable[0][0].unit
        precision = places(variable[0][0], totals)
        _total_as_line(chart, totals, fmt=number_format(unit, precision), font=font,
                       texts=[format_value(v, variable[0][0], precision) if v is not None else None for v in totals],
                       hidden=_select_labels(totals, _hidden_labels(totals, slot=slot, decimals=precision, unit=unit), 5))
    return chart


def places(spec, values):
    """Decimals a label needs: none for volumes of a hundred or more (R$ mm)
    or for any value of four integer digits."""
    peak = max((abs(v) for v in values if v is not None), default=0.0)
    if peak >= 1000 or (spec.unit != "%" and peak >= 100):
        return 0
    if 0 < peak < 1:
        # Small values keep two significant digits (0,018%, not 0,02%).
        return min(4, max(spec.decimals, 1 - math.floor(math.log10(peak))))
    return spec.decimals


def format_value(value, spec, decimals):
    prefix = ""
    if value and round(value, decimals) == 0:
        prefix = "<" if value > 0 else ">−"
        value = 10 ** -decimals
    elif spec.unit == "%" and round(value, decimals) == 100 and not math.isclose(value, 100):
        prefix = ">" if value < 100 else "<"
        value = 100 + math.copysign(10 ** -decimals, value - 100)
    text = prefix + f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    return text + ("%" if spec.unit == "%" else "")


def _total_as_line(chart, totals, *, fmt, font, texts, hidden=()):
    """The last series ("Total") leaves the stack for an invisible line on
    the same axes: its labels sit on top of each column."""
    plot_area = chart._chartSpace.xpath(".//c:plotArea")[0]
    bar = plot_area.find(qn("c:barChart"))
    total = bar.findall(qn("c:ser"))[-1]
    bar.remove(total)
    line = _el("c:lineChart")
    _sub(line, "c:grouping", val="standard")
    _sub(line, "c:varyColors", val=0)
    line.append(total)
    for child in list(total):
        if child.tag in {qn("c:invertIfNegative"), qn("c:spPr")}:
            total.remove(child)
    sp = _el("c:spPr")
    _sub(_sub(sp, "a:ln"), "a:noFill")
    total.find(qn("c:tx")).addnext(sp)
    marker = _el("c:marker")
    _sub(marker, "c:symbol", val="none")
    sp.addnext(marker)
    _sub(line, "c:marker", val=1)
    for axis in bar.findall(qn("c:axId")):
        _sub(line, "c:axId", val=axis.get("val"))
    bar.addnext(line)
    last = _last_index(totals)
    if last is not None:
        label_series(total, len(totals), fmt=fmt, position="t", color=INK, font=font, highlight=INK, last=last, hidden=hidden, texts=texts)
    # The legend names the parts, not the helper series.
    legend = chart._chartSpace.find(qn("c:chart")).find(qn("c:legend"))
    if legend is not None:
        entry = _el("c:legendEntry")
        _sub(entry, "c:idx", val=total.find(qn("c:idx")).get("val"))
        _sub(entry, "c:delete", val=1)
        anchors = [child for child in legend if child.tag in {qn("c:legendPos"), qn("c:legendEntry")}]
        anchors[-1].addnext(entry)
