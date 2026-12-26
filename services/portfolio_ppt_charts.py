"""Native Office charts of the portfolio deck: lines, columns and stacked columns.

Charts carry the title, legend and all data. Labels are selected according
to available room, giving priority to endpoints and extrema.
"""

from __future__ import annotations

from datetime import date
import math

from lxml import etree
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_AXIS_CROSSES, XL_CHART_TYPE, XL_LEGEND_POSITION, XL_MARKER_STYLE, XL_TICK_LABEL_POSITION, XL_TICK_MARK
from pptx.enum.dml import MSO_LINE_DASH_STYLE
from pptx.oxml.ns import qn
from pptx.util import Pt

from services.portfolio_ppt_metrics import largest_size, text_width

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
LAST_LABEL_SIZE = 9.5
#: Smaller sizes for months narrower than their labels.
LABEL_SIZES = (LABEL_SIZE,)
TITLE_ROW = 20.0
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
    return f'[$-416]#,##0{places}' + ('"%"' if unit == "%" else "")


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


def _flags(parent):
    for name, value in (("showLegendKey", 0), ("showVal", 1), ("showCatName", 0), ("showSerName", 0),
                        ("showPercent", 0), ("showBubbleSize", 0)):
        _sub(parent, f"c:{name}", val=value)


def label_series(ser, count, *, fmt, position, color, font, highlight=None, hidden=(), last=None,
                 rotate=False, size=LABEL_SIZE, only_last=False, positions=None):
    """Write the ``c:dLbls`` of one series. ``highlight`` is the fill of the
    latest label (None keeps it plain but bold); ``hidden`` points carry no
    label; ``only_last`` labels the latest point alone. ``positions`` moves
    single points to the other side of the line (``{index: "t" or "b"}``)."""
    for existing in ser.findall(qn("c:dLbls")):
        ser.remove(existing)
    labels = _el("c:dLbls")
    last = count - 1 if last is None else last
    positions = positions or {}
    for index in range(count):
        if index == last and last not in hidden:
            label = _sub(labels, "c:dLbl")
            _sub(label, "c:idx", val=index)
            _sub(label, "c:numFmt", formatCode=fmt, sourceLinked=0)
            _shape(label, highlight)
            _text_properties(label, size=LAST_LABEL_SIZE, bold=True, color=(INK if _light(highlight) else WHITE) if highlight else color, font=font)
            _sub(label, "c:dLblPos", val=positions.get(index, position))
            _flags(label)
        elif index in hidden or only_last:
            label = _sub(labels, "c:dLbl")
            _sub(label, "c:idx", val=index)
            _sub(label, "c:delete", val=1)
        elif positions.get(index, position) != position:
            label = _sub(labels, "c:dLbl")
            _sub(label, "c:idx", val=index)
            _sub(label, "c:numFmt", formatCode=fmt, sourceLinked=0)
            _shape(label, None)
            _text_properties(label, size=size, bold=False, color=color, font=font, rotate=rotate)
            _sub(label, "c:dLblPos", val=positions[index])
            _flags(label)
    _sub(labels, "c:numFmt", formatCode=fmt, sourceLinked=0)
    _shape(labels, None)
    _text_properties(labels, size=size, bold=False, color=color, font=font, rotate=rotate)
    _sub(labels, "c:dLblPos", val=position)
    _flags(labels)
    # Schema order: dLbls sits right before the categories.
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


def legend_layout(title, names, width, *, lines=False, size=11.0):
    """(width of the legend, rows below the title). The legend shares the
    title row when both fit; otherwise it goes under the title."""
    if len(names) < 2:
        return 0.0, 0
    entries = [text_width(name, 9) + (30 if lines else 15) + 6 for name in names]
    wanted = sum(entries) * 1.06 + 8
    if text_width(title, size, bold=True) + 14 + wanted <= width:
        return wanted, 0
    # Entries are laid out in columns as wide as the widest one.
    per_row = max(1, int((width - 8) // (max(entries) * 1.06)))
    return min(width, wanted), 1 if wanted <= width else math.ceil(len(names) / per_row)


def title_and_legend(chart, title, *, width, height, legend, font, size=11.0, names=(), lines=False):
    """Title at the top left and, when there are several series, the legend
    at the right of the same row (or right below it, when the row is too
    short for both): no text box."""
    chart.has_title = True
    frame = chart.chart_title.text_frame
    frame.text = title
    for paragraph in frame.paragraphs:
        for run in paragraph.runs:
            run.font.name, run.font.size, run.font.bold = font, Pt(size), True
            run.font.color.rgb = _rgb(INK)
    title_element = chart._chartSpace.find(qn("c:chart")).find(qn("c:title"))
    overlay = title_element.find(qn("c:overlay"))
    if overlay is None:
        overlay = _sub(title_element, "c:overlay")
    overlay.set("val", "0")
    _manual_layout(title_element, 0.0, 0.0)
    chart.has_legend = legend
    if legend:
        chart.legend.position = XL_LEGEND_POSITION.TOP
        chart.legend.include_in_layout = False
        chart.legend.font.size = Pt(9)
        chart.legend.font.name = font
        chart.legend.font.color.rgb = _rgb(GREY_DARK)
        legend_element = chart._chartSpace.find(qn("c:chart")).find(qn("c:legend"))
        wanted, rows = legend_layout(title, names, width, lines=lines, size=size)
        if rows:
            _manual_layout(legend_element, 0.0, (TITLE_ROW - 2) / height, wanted / width, (rows * LEGEND_ROW + 2) / height)
        else:
            _manual_layout(legend_element, 1 - wanted / width, 0.0, wanted / width, min(.12, (TITLE_ROW + 2) / height))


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
    elif len(categories) * 13 > width - 40:
        ax = chart._chartSpace.xpath(".//c:catAx")[0]
        skip = max(1, math.ceil(len(categories) * 15 / (width - 40)))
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
    axis.has_major_gridlines = False
    axis.major_tick_mark = axis.minor_tick_mark = XL_TICK_MARK.NONE


def hierarchical_categories(data, categories, width=440.0):
    """Month on the first row, the year once on the second."""
    parsed = [str(label).split("/") for label in categories]
    if parsed and all(len(parts) == 2 for parts in parsed):
        dense = width / len(parsed) < 24
        months = "jan fev mar abr mai jun jul ago set out nov dez".split()
        if len(parsed) * 13 > width - 54 and all(m in months and y.isdigit() and len(y) in (2, 4) for m, y in parsed):
            dates = [date(int(y) + (2000 if len(y) == 2 else 0), months.index(m) + 1, 1) for m, y in parsed]
            if all((b.year - a.year) * 12 + b.month - a.month == 1 for a, b in zip(dates, dates[1:])):
                data.categories = dates
                data.categories.number_format = "mm/yy"
                return
        previous, year_category = None, None
        for month, year in parsed:
            if dense and month in months:
                month = f"{months.index(month) + 1:02d}"
            year = "20" + year if len(year) == 2 and not dense else year
            if year != previous:
                year_category = data.categories.add_category(year)
                previous = year
            year_category.add_sub_category(month)
    else:
        data.categories = list(categories)


def plot_layout(chart, *, width, height, top, left=6.0, right=6.0, bottom=38.0):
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
    rows = legend_layout(block.title, series_names(block, variable, compact=compact), width,
                         lines=block.kind == "line", size=10 if compact else 11)[1]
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


def _last_index(values):
    return max((index for index, value in enumerate(values) if value is not None), default=None)


def _hidden_labels(values, *, slot, decimals, unit="%", blocked=()):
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
        return f"{values[i]:,.{decimals}f}" + suffix
    def half(i):
        return (text_width(label(i), LAST_LABEL_SIZE, bold=True) + 6) / 2
    def bend(i):
        if i in (0, len(values) - 1) or values[i - 1] is None or values[i + 1] is None:
            return 0.
        return abs(values[i] - (values[i - 1] + values[i + 1]) / 2)

    # A positive balance below display precision must not acquire a zero label.
    choices = [i for i in available if not (values[i] and round(values[i], decimals) == 0)]
    if not choices:
        return set(range(len(values)))
    first, last = choices[0], choices[-1]
    priority = [last, first, max(choices, key=values.__getitem__), min(choices, key=values.__getitem__)]
    priority.extend(sorted(choices, key=bend, reverse=True))
    kept = set()
    for i in dict.fromkeys(priority):
        if any(abs(i - j) * slot < half(i) + half(j) for j in kept):
            continue
        if i not in (first, last) and any(label(i) == label(j) and
                (round(values[i], decimals) in (0, 100) or abs(i - j) < 4) for j in kept):
            continue
        kept.add(i)
    return set(range(len(values))) - kept


def coincident_pair(pair):
    """Only actual observations, never rounded matches or two missing values."""
    if len(pair) != 2:
        return set(), 0
    common = {i for i, (a, b) in enumerate(zip(*pair)) if a is not None and b is not None}
    same = {i for i in common if pair[0][i] == pair[1][i]}
    return same, len(common)


def line_chart(slide, block, variable, x, y, width, height, *, colors, font, top, bounds, cap=None, compact=False):
    """Use readable labels for up to two series and a legend with last values for more."""
    drawn = [spec for spec, _ in variable if not spec.reference]
    full = len(drawn) <= FULL_LABEL_SERIES and not compact
    data = CategoryChartData()
    hierarchical_categories(data, block.categories, width)
    names = series_names(block, variable, compact=compact)
    for name, (_, values) in zip(names, variable):
        data.add_series(name, values)
    chart = slide.shapes.add_chart(XL_CHART_TYPE.LINE, Pt(x), Pt(y), Pt(width), Pt(height), data).chart
    title_and_legend(chart, block.title, width=width, height=height, legend=len(variable) > 1, font=font,
                     size=10 if compact else 11, names=names, lines=True)
    chart.font.name, chart.font.size = font, Pt(9)
    lo, hi, step, decimals = bounds
    if full:
        # Room above (and, with a second series labelled below, under) the lines.
        span = (hi - lo) or 1
        lows = [values[index] for spec, values in variable if len(drawn) == 1 and not spec.reference for index in _labels_below(values, span)]
        under = len(drawn) == 2 or lo < 0 or any(value - lo < span * .15 for value in lows)
        hide_value_axis(chart, lo - span * .15 if under else lo, hi + span * .15)
        if lo >= 0:
            # The room under the lines is not a negative area: the months
            # stay at the bottom, not across the labels.
            chart.value_axis.crosses = XL_AXIS_CROSSES.MINIMUM
    else:
        axis = chart.value_axis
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
    plot_layout(chart, width=width, height=height, top=top, left=6.0 if full else 34.0, right=30.0)
    order = 0
    # Two labelled lines: at each month the higher value goes above its point
    # and the lower one below, also where the lines cross. A single line has
    # each label on the outer side of its bend.
    pair = [values for spec, values in variable if not spec.reference] if full and len(drawn) == 2 else []
    same, common = coincident_pair(pair)
    mostly_equal = len(same) >= 3 and 2 * len(same) >= common
    slot = (width - 36) / max(1, len(block.categories))
    occupied = []
    plot_height = max(1., height - top - 38.)
    plot_span = (chart.value_axis.maximum_scale - chart.value_axis.minimum_scale) or 1.
    for native, (spec, values) in zip(chart.series, variable):
        color = GREY_DARK if spec.reference else colors(spec)
        native.format.line.color.rgb = _rgb(color)
        native.format.line.width = Pt(1.0 if spec.reference else 1.75)
        if spec.reference or (mostly_equal and order == 1):
            native.format.line.dash_style = MSO_LINE_DASH_STYLE.DASH
        native.marker.style = XL_MARKER_STYLE.CIRCLE if not spec.reference and not compact else XL_MARKER_STYLE.NONE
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
        if full or compact:
            default = "b" if full and order == 1 else "t"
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
                # With the axis drawn there is no room under the lowest points.
                span = (hi - lo) or 1
                positions = {index: "b" for index in _labels_below(values, span) if full or values[index] - lo > .16 * span}
            precision = places(spec, values)
            hidden = _hidden_labels(values, slot=slot, decimals=precision, unit=spec.unit, blocked=hidden)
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
            shown = [format_value(v, spec, precision) for v in values if v is not None]
            label_series(native._element, len(values), fmt=number_format(spec.unit if spec.unit == "%" else "", places(spec, values)),
                         position=default, color=label_color(color), font=font, size=largest_size(shown, slot, LABEL_SIZES) if full else LABEL_SIZE,
                         highlight=color, hidden=hidden, last=last, only_last=not full, positions=positions)
        order += 1
    return chart


def column_chart(slide, block, variable, x, y, width, height, *, colors, font, top, cap=None):
    """Columns. One series: history in grey, the latest month in orange.
    Several: side by side. ``stacked``: parts with their total on top."""
    stacked = block.kind == "stacked" and len(variable) > 1
    data = CategoryChartData()
    hierarchical_categories(data, block.categories, width)
    for name, (_, values) in zip(series_names(block, variable), variable):
        data.add_series(name, values)
    totals = [sum(v for v in column if v is not None) if any(v is not None for v in column) else None
              for column in zip(*(values for _, values in variable))]
    shares = all(t is None or abs(t - 100) < .5 for t in totals)
    show_total = stacked and len(variable) > 1 and not shares
    if show_total:
        data.add_series("Total", totals)
    kind = XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED
    chart = slide.shapes.add_chart(kind, Pt(x), Pt(y), Pt(width), Pt(height), data).chart
    title_and_legend(chart, block.title, width=width, height=height, legend=len(variable) > 1, font=font,
                     names=series_names(block, variable))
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
        axis.maximum_scale, axis.major_unit = 100, 25
        axis.tick_labels.font.name, axis.tick_labels.font.size = font, Pt(9)
        axis.tick_labels.font.color.rgb = _rgb(GREY_DARK)
        axis.tick_labels.number_format = number_format("%", 0)
        axis.tick_labels.number_format_is_linked = False
        axis.format.line.fill.background()
    plot_layout(chart, width=width, height=height, top=top, left=32.0 if shares and stacked and dense else 6., right=8.0)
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
        shown = [format_value(v, spec, places(spec, values)) for v in values if v is not None and (cap is None or v <= cap)]
        size = LABEL_SIZE if stacked else largest_size(shown, slot, LABEL_SIZES)
        if stacked:
            # No label for slivers, nor for a part that is the whole column
            # (the total above already says it).
            hidden = {i for i, v in enumerate(values) if v is None or (peak and abs(v) < SEGMENT_LABEL_SHARE * peak)
                      or (show_total and totals[i] and abs(v - totals[i]) < 1e-9 * max(1.0, abs(totals[i])))}
            # The label must fit inside its own coloured segment.
            bar_width = (width - (42 if shares and dense else 14)) / len(values) / (1 + plot.gap_width / 100)
            precision = places(spec, values)
            hidden.update(i for i, value in enumerate(values) if value is not None and
                          text_width(format_value(value, spec, precision), LAST_LABEL_SIZE, bold=True) + 2 > bar_width)
            hidden = _hidden_labels(values, slot=slot, decimals=precision, unit=spec.unit, blocked=hidden)
            text = INK if _light(color) else WHITE
            label_series(native._element, len(values), fmt=fmt, position="ctr", color=text, font=font,
                         highlight=None, hidden=hidden, last=last)
        elif len(variable) == 1:
            # History in grey, the latest month in the accent colour.
            native.format.fill.fore_color.rgb = _rgb(GREY)
            point = native.points[last]
            point.format.fill.solid()
            point.format.fill.fore_color.rgb = _rgb(ORANGE)
            # A column cut by the capped axis has its value in the note under
            # the title; its label would land on the title.
            hidden = {i for i, v in enumerate(values) if cap is not None and v is not None and v > cap}
            hidden = _hidden_labels(values, slot=slot, decimals=places(spec, values), unit=spec.unit, blocked=hidden)
            label_series(native._element, len(values), fmt=fmt, position="outEnd", color=GREY_DARK, font=font,
                         highlight=ORANGE, hidden=hidden, last=last, size=size)
        else:
            label_series(native._element, len(values), fmt=fmt, position="outEnd", color=label_color(color), font=font,
                         highlight=color, last=last, size=size,
                         hidden=_hidden_labels(values, slot=slot, decimals=places(spec, values), unit=spec.unit))
    if show_total:
        unit = variable[0][0].unit
        precision = places(variable[0][0], totals)
        _total_as_line(chart, totals, fmt=number_format(unit if unit == "%" else "", precision), font=font,
                       hidden=_hidden_labels(totals, slot=slot, decimals=precision, unit=unit))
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


def _total_as_line(chart, totals, *, fmt, font, hidden=()):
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
        label_series(total, len(totals), fmt=fmt, position="t", color=INK, font=font, highlight=INK, last=last, hidden=hidden)
    # The legend names the parts, not the helper series.
    legend = chart._chartSpace.find(qn("c:chart")).find(qn("c:legend"))
    if legend is not None:
        entry = _el("c:legendEntry")
        _sub(entry, "c:idx", val=total.find(qn("c:idx")).get("val"))
        _sub(entry, "c:delete", val=1)
        anchors = [child for child in legend if child.tag in {qn("c:legendPos"), qn("c:legendEntry")}]
        anchors[-1].addnext(entry)
