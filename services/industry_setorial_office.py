"""Exportadores da aba Dados da Indústria. Os dados de entrada são os mesmos da tela.

A exportação funciona em memória, sem rede, arquivos temporários ou dependência
de um aplicativo Office no servidor.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import textwrap

from services.industry_setorial_report import INDEX, NUM_FORMATS, Page, Table, chart_number_format, fmt, precision

INK, SECONDARY, MUTED = "212932", "374654", "515F6D"
ACCENT, TINT, PAPER, ALT = "BC490C", "FDEBDC", "FFFFFF", "F3F5F7"
ORANGE = "E46820"
FONT = "Calibri"
SLIDE_W, SLIDE_H, LEFT = 40 / 3, 7.5, .31
BODY = SLIDE_W - LEFT * 2


def palette(page: int, idx: int) -> tuple[str, ...]:
    if page == 2:
        return ("263848", "697B89", ORANGE, "5B8F90", "CAD3DA")
    if page == 8:
        return ("687885", "253D40", ORANGE, "6C5587", "D6DCE2")
    if page == 3:
        return ("354758", ORANGE) if idx == 0 else (ORANGE, "354758")
    if page == 4:
        return ("84909A", "273643", ORANGE)
    return (ORANGE,)


def _sequence(pages):
    if [p.number for p in pages] != list(range(1, len(INDEX) + 1)):
        raise ValueError("As páginas devem seguir a ordem do setorial.")


def build_workbook(pages: list[Page]) -> bytes:
    """Uma planilha por página. A unidade e a origem aparecem em cada quadro."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    _sequence(pages)
    book = Workbook()
    book.remove(book.active)
    book.properties.creator = "toma.conta fidcs"
    book.properties.title = "Dados da Indústria de FIDCs"
    book.properties.lastModifiedBy = book.properties.creator
    book.properties.subject = "Dados públicos"
    for page in pages:
        sheet = book.create_sheet(page.sheet)
        sheet.sheet_view.showGridLines = False
        sheet.sheet_properties.pageSetUpPr.fitToPage = True
        sheet.page_setup.orientation = "landscape"
        sheet.page_setup.paperSize = sheet.PAPERSIZE_A3
        sheet.page_setup.fitToWidth = 1
        sheet.page_setup.fitToHeight = 0
        sheet.print_title_rows = "1:3"
        sheet.sheet_properties.tabColor = SECONDARY
        sheet.freeze_panes = "B5"
        tables = (*page.tables, *page.supporting)
        columns = max(3, max(len(t.headers) for t in tables))
        widths = [max(16, min(40, int(140 / columns)))] * columns
        for t in tables:
            for i, (head, kind) in enumerate(zip(t.headers, t.formats)):
                width = max([len(head), *(len(fmt(r[i], kind)) for r in t.rows)])
                widths[i] = max(widths[i], min(42 if kind == "txt" else 24, width + 4))
        for i, width in enumerate(widths, 1):
            sheet.column_dimensions[get_column_letter(i)].width = width
        row = 0

        def line(values, *, kinds=(), fg=INK, bg=PAPER, size=11, bold=False, wide=False, link=None):
            nonlocal row
            row += 1
            height = 1
            if wide:
                sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=columns)
            for col, v in enumerate(values, 1):
                cell = sheet.cell(row, col)
                # Códigos, nomes e títulos são literais, inclusive quando começam por "=".
                if v is None or v == "":
                    v = "N/D"
                cell.value = v
                if isinstance(v, str):
                    cell.data_type = "s"
                if link:
                    cell.hyperlink = link
                kind = kinds[col - 1] if kinds else "txt"
                cell.number_format = NUM_FORMATS.get(kind, "General")
                cell.font = Font(name=FONT, size=size, bold=bold, color=fg, underline="single" if link else None)
                cell.fill = PatternFill("solid", fgColor=bg)
                cell.alignment = Alignment(horizontal="left" if kind == "txt" else "right", vertical="center",
                                           wrap_text=True, indent=1)
                usable = sum(widths) if wide else widths[col - 1]
                height = max(height, len(textwrap.wrap(str(v), max(6, int((usable - 3) * 10 / size)))))
            sheet.row_dimensions[row].height = max(23, height * (size + 4) + 8)

        line([f"{page.number:02}   {page.title}"], fg=PAPER, bg=INK, size=17, bold=True, wide=True)
        reference = "Consulta das fontes públicas em " + page.consulted if page.consulted else ""
        line(["    /    ".join(filter(None, (page.source, reference if page.number <= 8 else "")))],
             fg=ACCENT, bg=TINT, bold=True, wide=True)
        line([page.headline], fg=INK, wide=True, size=12)
        for t in tables:
            row += 1
            line([t.title], fg=ACCENT, bold=True, size=12, wide=True)
            line(t.headers, fg=PAPER, bg=SECONDARY, bold=True)
            for j, values in enumerate(t.rows):
                strong = j in t.highlights
                line(values, kinds=t.formats, fg=ACCENT if strong else INK,
                     bg=TINT if strong else ALT if j % 2 else PAPER, bold=strong)
        row += 1
        line(["Fontes e critérios"], fg=PAPER, bg=SECONDARY, bold=True, wide=True)
        for note in (*page.notes, *page.detail):
            line([note], fg=SECONDARY, wide=True)
        for name, url in page.links:
            line([name], fg="165E8D", wide=True, link=url)
        sheet.print_area = f"A1:{get_column_letter(columns)}{row}"
    output = BytesIO()
    book.save(output)
    return output.getvalue()


# As cores da apresentação são independentes da tela e da planilha principal.
PPT_FONT = "Arial"
TITLE, TEXT, CAPTION = "000512", "262626", "595959"
FRAME, STRIPE, EMPHASIS = "BFBFBF", "F2F2F2", "D9D9D9"
NAVY, HIGHLIGHT, RISK = "1F2A44", "FF5500", "C00000"
TOP, BOTTOM, GUTTER = .97, 6.47, .22


def _slide_palette(page, idx):
    if page == 2:
        return (TITLE, "7F8BA6", HIGHLIGHT, "425571", EMPHASIS)
    if page == 3:
        return (TITLE, HIGHLIGHT) if idx == 0 else (HIGHLIGHT, TITLE)
    if page == 4:
        return ("7F8BA6", TITLE, HIGHLIGHT)
    if page == 8:
        return ("7F8BA6", TITLE, HIGHLIGHT, "425571", EMPHASIS)
    return (HIGHLIGHT,)


def _rgb(code):
    from pptx.dml.color import RGBColor
    return RGBColor.from_string(code)


def _style(font, size, color, bold=False):
    from pptx.util import Pt
    font.name, font.size, font.bold = PPT_FONT, Pt(size), bold
    font.color.rgb = _rgb(color)
    font._element.set("lang", "pt-BR")


def _text(slide, name, value, x, y, w, h, size, *, color=TEXT, bold=False, align="left"):
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.util import Inches, Pt
    box = slide.shapes.add_textbox(*map(Inches, (x, y, w, h)))
    box.name = name
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_bottom = frame.margin_top = frame.margin_left = frame.margin_right = 0
    frame.vertical_anchor, frame.auto_size = MSO_ANCHOR.MIDDLE, MSO_AUTO_SIZE.NONE
    p = frame.paragraphs[0]
    p.alignment = {"left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER, "right": PP_ALIGN.RIGHT}[align]
    p.space_after = p.space_before = Pt(0)
    p.line_spacing = 1.0
    p.text = value
    _style(p.font, size, color, bold)
    return box


def _outline(slide, name, x, y, w, h):
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches, Pt
    box = slide.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, *map(Inches, (x, y, w, h)))
    box.name = name
    box.fill.background()
    box.line.width = Pt(.75)
    box.line.color.rgb = _rgb(FRAME)
    # Alguns leitores ainda aplicam a sombra do tema quando effectLst está vazio.
    style = box._element.find("{*}style")
    if style is not None:
        box._element.remove(style)
    # O ajuste é uma fração do lado menor. O raio permanece em 0,1 pol.
    box.adjustments[0] = .10 / min(w, h)


def _width(value, size, bold=False):
    # Métricas equivalentes às da fonte do slide, sem depender de fontes no servidor.
    from reportlab.pdfbase.pdfmetrics import stringWidth
    return stringWidth(value, "Helvetica-Bold" if bold else "Helvetica", size)


def _panel(slide, label, x, y, w, h):
    from pptx.util import Pt
    _outline(slide, "Quadro · " + label, x, y, w, h)
    # A aba branca interrompe apenas a borda superior, sem cobrir o conteúdo.
    width = min(w - .24, (_width(label, 11, True) * 1.025 + 12) / 72)
    tab = _text(slide, "Panel heading · " + label, label, x + .10, y - .12, width, .24,
                11, color=TITLE, bold=True)
    tab.text_frame.margin_left = Pt(4)
    tab.fill.solid()
    tab.fill.fore_color.rgb = _rgb(PAPER)
    return x + .105, y + .185, w - .21, h - .285


def _slide_formats(number, table):
    """Uma escala por unidade comparável, inclusive no gráfico e na planilha embutida."""
    kinds = tuple("pct" if k == "p0" else "n1" if k == "n2" and number != 6 else k for k in table.formats)
    chosen = {k: precision(k, (v for row in table.rows for fmt_k, v in zip(kinds, row) if fmt_k == k))
              for k in set(kinds)}
    return tuple(chosen[k] for k in kinds)


def _with_issuers(page, table):
    """Insere só a coluna nominal no PPT, na chave da própria linha."""
    column, key = ("Emissor / FIDC", "Requerimento") if page.number == 6 else ("Emissor", "Registro CVM")
    pos = table.headers.index(key)
    names = page.slide.issuers
    if len(names) != len(table.rows) or set(names) != {r[pos] for r in table.rows}:
        raise ValueError("Emissores e identificadores de operações divergentes.")

    def insert(row, value):
        return (*row[:pos], value, *row[pos:])

    return replace(table, headers=insert(table.headers, column), formats=insert(table.formats, "txt"),
                   rows=[insert(row, names[row[pos]]) for row in table.rows])


def _slide_tables(page):
    tables = list(page.tables)
    for i, t in enumerate(tables):
        t = replace(t, formats=_slide_formats(page.number, t))
        if t.slide_cells:
            rows = [list(row) for row in t.rows]
            labels = [row[0] for row in rows]
            for (label, header), text in t.slide_cells.items():
                rows[labels.index(label)][t.headers.index(header)] = text
            t = replace(t, rows=[tuple(row) for row in rows])
        tables[i] = _with_issuers(page, t) if page.number in (6, 7) else t
    return tables


def _table(slide, t, x, y, w, h, widths, *, caption=None, risk=False, summary=False):
    """Cada tabela conserva as células editáveis e o nome do quadro de origem."""
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt

    from reportlab.lib.utils import simpleSplit

    x, y, w, h = _panel(slide, caption or t.title, x, y, w, h)
    headers = tuple(v.replace("R$ mi", "R$ MM") for v in t.headers)
    rows = [headers, *[tuple(fmt(v, k) for v, k in zip(row, t.formats)) for row in t.rows]]
    shape = slide.shapes.add_table(len(rows), len(headers), *map(Inches, (x, y, w, h)))
    shape.name = t.title
    table = shape.table
    table.first_row = table.horz_banding = table.vert_banding = False
    if len(widths) != len(headers):
        raise ValueError(f"Larguras incompatíveis com as colunas de {t.title}.")
    col_widths = [w * value / sum(widths) for value in widths]
    for j, col in enumerate(table.columns):
        col.width = Inches(col_widths[j])

    margin = 3 if w < 8 or len(headers) >= 8 else 6
    left_margins = [6 if name == "Regime" else margin for name in headers]
    size = 10 if w < 8 or len(headers) >= 7 else 10.5
    weights = []
    for i, row in enumerate(rows):
        lines = 1
        for j, value in enumerate(row):
            bold = i == 0 or i - 1 in t.highlights or summary or (j == 0 and len(headers) <= 3)
            available = col_widths[j] * 72 - left_margins[j] - margin
            if risk and i and j == 2:
                available -= 15
            font = "Helvetica-Bold" if bold else "Helvetica"
            lines = max(lines, len(simpleSplit(value, font, size, available)))
        weights.append(lines + .40)
    header_h = min(h * weights[0] / sum(weights), .36 if weights[0] < 2 else .52)
    # Nas tabelas com bastante espaço, as linhas têm a mesma altura mesmo com quebra de texto.
    if len(rows) > 1 and (h - header_h) * 72 / (len(rows) - 1) >= max(weights[1:]) * size * 1.2:
        weights[1:] = [1] * (len(rows) - 1)
    unit = (h - header_h) / (sum(weights[1:]) or 1)
    for i, row in enumerate(rows):
        table.rows[i].height = Inches(header_h if not i else weights[i] * unit)
        strong = (i - 1) in t.highlights
        bg = TITLE if not i else EMPHASIS if strong else STRIPE if i % 2 == 0 else PAPER
        for j, v in enumerate(row):
            cell = table.cell(i, j)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(bg)
            cell.margin_top = cell.margin_bottom = Pt(0)
            cell.margin_left = Pt(left_margins[j])
            cell.margin_right = Pt(margin)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            pr = cell._tc.get_or_add_tcPr()
            for side in ("B", "T", "R", "L"):
                border = OxmlElement(f"a:ln{side}")
                border.append(OxmlElement("a:noFill"))
                pr.insert(0, border)
            frame = cell.text_frame
            frame.word_wrap = True
            p = frame.paragraphs[0]
            p.alignment = (PP_ALIGN.CENTER if summary or headers[j] == "#" else PP_ALIGN.LEFT if t.formats[j] == "txt"
                           else PP_ALIGN.RIGHT)
            p.space_before = p.space_after = Pt(0)
            p.line_spacing = 1.0
            p.text = v
            color = PAPER if i == 0 else RISK if risk and j == 0 else NAVY if strong or summary else TEXT
            _style(p.font, size, color, strong or summary or i == 0 or (j == 0 and len(headers) <= 3))
            if risk and i and j == 2:
                # Marcador nativo mantém o texto da célula igual ao do Excel.
                props = p._p.get_or_add_pPr()
                props.set("marL", str(Pt(15)))
                props.set("indent", str(-Pt(15)))
                font = OxmlElement("a:buFont")
                font.set("typeface", PPT_FONT)
                props.insert_element_before(font, "a:defRPr")
                bullet = OxmlElement("a:buChar")
                bullet.set("char", "→")
                props.insert_element_before(bullet, "a:defRPr")


def _source(page):
    return page.slide.source + (f" Consulta em {page.consulted}." if page.consulted else "")


def _chart_sheet(chart, page, t, number_format):
    """Mantém as referências do gráfico e documenta a unidade fora da área plotada."""
    from openpyxl import load_workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb_part = chart.part.chart_workbook
    book = load_workbook(BytesIO(wb_part.xlsx_part.blob))
    book.properties.creator = book.properties.lastModifiedBy = "toma.conta fidcs"
    book.properties.title = t.title
    sheet = book.active
    sheet["A1"] = t.headers[0].replace("R$ mi", "R$ MM")
    for j, label in enumerate(t.headers, 1):
        sheet.column_dimensions[get_column_letter(j)].width = max(18, len(label) + 4)
    for i, row in enumerate(sheet, 1):
        for j, cell in enumerate(row, 1):
            cell.font = Font(name=PPT_FONT, size=10, bold=i == 1)
            if j > 1 and i > 1:
                cell.number_format = number_format
    for line in (t.title, _source(page)):
        cell = sheet.cell(sheet.max_row + 2, 1, line)
        cell.font = Font(name=PPT_FONT, size=10, color=CAPTION)
    result = BytesIO()
    book.save(result)
    book.close()
    wb_part.update_from_xlsx_blob(result.getvalue())

    # O OOXML da planilha limita as casas significativas na gravação. Use exatamente
    # o decimal persistido também no cache, inclusive ao abrir sem recalcular.
    with ZipFile(result) as archive:
        doc = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    values = {cell.get("r"): cell.findtext("{*}v") for cell in doc.iterfind(".//{*}c")}
    for j, series in enumerate(chart.series, 2):
        # O serializador inicial não escapa o "<" dos formatos condicionais.
        # Atribuir o código ao nó de texto preserva os limites e o XML válido.
        for code in series._ser.xpath("./c:val/c:numRef/c:numCache/c:formatCode"):
            code.text = number_format
        for point in series._ser.xpath("./c:val/c:numRef/c:numCache/c:pt"):
            ref = f'{get_column_letter(j)}{int(point.get("idx")) + 2}'
            point.find("{*}v").text = values[ref]


def _chart(slide, page, idx, t, x, y, w, h, *, caption=None, legend=True):
    from copy import deepcopy
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import (XL_CHART_TYPE, XL_DATA_LABEL_POSITION, XL_LEGEND_POSITION,
                                 XL_TICK_MARK, XL_TICK_LABEL_POSITION)
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches

    x, y, w, h = _panel(slide, caption or t.title, x, y, w, h)
    data = CategoryChartData()
    data.categories = [str(r[0]) for r in t.rows]
    colors = _slide_palette(page.number, idx)
    stacked = t.chart in ("stack", "share")
    kind = t.formats[1]
    number_format = chart_number_format(kind, (v for row in t.rows for v in row[1:]))
    for j, label in enumerate(t.headers[1:], 1):
        data.add_series(label, [row[j] for row in t.rows], number_format=NUM_FORMATS[kind])
    chart_type = XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED
    shape = slide.shapes.add_chart(chart_type, *map(Inches, (x, y, w, h)), data)
    shape.name = t.title
    chart = shape.chart
    # O modelo de colunas pode trazer IDs negativos. Os eixos e seus cruzamentos
    # precisam compartilhar identificadores válidos ao reabrir o gráfico nativo.
    refs = chart._chartSpace.xpath(".//c:axId | .//c:crossAx")
    if any(int(ref.get("val")) < 0 for ref in refs):
        axis_ids = {}
        for ref in refs:
            axis_id = axis_ids.setdefault(ref.get("val"), len(axis_ids) + 1)
            ref.set("val", str(axis_id))
    lang = OxmlElement("c:lang")
    lang.set("val", "pt-BR")
    chart._chartSpace.insert_element_before(lang, "c:chart")
    _chart_sheet(chart, page, t, number_format)
    chart.has_title = False
    chart.has_legend = legend and len(colors) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
        _style(chart.legend.font, 10, CAPTION)
    plot = chart.plots[0]
    plot.gap_width = 48 if stacked else (50 if page.number == 4 else 65)
    plot.overlap = 100 if stacked else 0
    maximum = max((sum(v or 0 for v in row[1:]) if stacked else max(v or 0 for v in row[1:])) for row in t.rows)
    axis = chart.value_axis
    axis.minimum_scale = 0.0
    scale = 1.01 if stacked else (1.34 if page.number == 4 else 1.22)
    axis.maximum_scale = 1.0 if t.chart == "share" else max(.01, maximum * scale)
    axis.has_major_gridlines = False
    axis.tick_label_position = XL_TICK_LABEL_POSITION.NONE
    for ax in [axis, chart.category_axis]:
        ax.major_tick_mark = ax.minor_tick_mark = XL_TICK_MARK.NONE
        ax.format.line.fill.background()
    _style(chart.category_axis.tick_labels.font, 10, CAPTION)
    chart.category_axis.tick_labels.offset = 60
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.show_value = True
    labels.number_format_is_linked = False
    labels.position = XL_DATA_LABEL_POSITION.CENTER if stacked else XL_DATA_LABEL_POSITION.OUTSIDE_END
    labels.number_format = "[$-416]" + number_format
    _style(labels.font, 10, PAPER if stacked else TITLE, True)
    for j, series in enumerate(plot.series):
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = _rgb(colors[j])
        series.format.line.fill.background()
        if page.number == 1:
            for point in list(series.points)[:-1]:
                point.format.fill.solid()
                point.format.fill.fore_color.rgb = _rgb(TITLE)
        if stacked:
            # Os segmentos estreitos mantêm o valor na série e na planilha do gráfico.
            overrides = OxmlElement("c:dLbls")
            usable_pt = h * 72 - (34 if legend else 18)
            for i, row in enumerate(t.rows):
                if (row[j+1] or 0) * usable_pt / axis.maximum_scale >= 9:
                    continue
                label = OxmlElement("c:dLbl")
                for tag, value in (("idx", str(i)), ("delete", "1")):
                    child = OxmlElement(f"c:{tag}")
                    child.set("val", value)
                    label.append(child)
                overrides.append(label)
            dark_text = colors[j] in (HIGHLIGHT, EMPHASIS, "7F8BA6")
            if len(overrides) or dark_text:
                defaults = plot._element.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}dLbls")
                for child in defaults:
                    overrides.append(deepcopy(child))
                if dark_text:
                    for node in overrides.xpath(".//a:solidFill/a:srgbClr"):
                        node.set("val", TITLE)
                series._ser.insert_element_before(overrides, "c:cat", "c:val")


def _legend(slide, page, x, y, width):
    # Uma legenda identifica as séries de todos os gráficos do mesmo quadro.
    box = _text(slide, "Legenda", "", x, y, width, .23, 10, align="center")
    p = box.text_frame.paragraphs[0]
    for i, (code, label) in enumerate(zip(_slide_palette(page.number, 0), page.tables[0].headers[1:])):
        key = p.add_run()
        key.text = ("      " if i else "") + "■"
        _style(key.font, 11, code)
        run = p.add_run()
        run.text = "  " + label
        _style(run.font, 10, CAPTION)


def _assemble(slide, page):
    n, t, copy = page.number, _slide_tables(page), page.slide
    half = (BODY - GUTTER) / 2
    right = LEFT + half + GUTTER
    _text(slide, "Página", f"{n:02}", LEFT, .15, .52, .35, 18, color=HIGHLIGHT, bold=True, align="center")
    _text(slide, "Title", copy.title, 1.08, .15, SLIDE_W - LEFT - 1.08, .35, 18, color=TITLE, bold=True)
    _text(slide, "Subtitle", copy.subtitle, 1.08, .515,
          (7.4 if n == 4 else SLIDE_W - LEFT - 1.08), .23, 11, color=TEXT)

    if n == 1:
        _chart(slide, page, 0, t[0], LEFT, TOP, 8.86, 3.42, caption="Patrimônio líquido dos FIDCs ex-FIC (R$ bi)")
        _table(slide, t[1], LEFT + 9.08, TOP, BODY - 9.08, 3.42, [65, 35])
        _table(slide, t[2], LEFT, 4.65, BODY, BOTTOM - 4.65, [12, 88], caption="Marcos regulatórios")
    elif n == 2:
        _chart(slide, page, 0, t[0], LEFT, TOP, BODY, 3.84)
        _table(slide, t[1], LEFT, 5.07, BODY, BOTTOM - 5.07, [16, 26, 15, 28, 15],
               caption="Saldos e variações desde dezembro do ano anterior")
    elif n == 3:
        for j, x in enumerate((LEFT, right)):
            _chart(slide, page, j, t[j], x, TOP, half, 2.98)
        _table(slide, t[2], LEFT, 4.21, BODY, BOTTOM - 4.21, [54, 23, 23])
    elif n == 4:
        _legend(slide, page, 8.55, .51, SLIDE_W - LEFT - 8.55)
        for j, y in enumerate((TOP, 2.95)):
            _chart(slide, page, j, t[j], LEFT, y, BODY, 1.73, legend=False,
                   caption=t[j].title + " por faixa de valor (R$ MM)")
        _table(slide, t[2], LEFT, 4.93, BODY, BOTTOM - 4.93, [14, 12, 15, 16, 21, 22])
    elif n == 5:
        _table(slide, t[0], LEFT, TOP, BODY, 1.04, [1, 1, 1, 1], summary=True,
               caption="Volumes de FIDCs por fonte e critério (R$ bi)")
        split = 7.52
        _table(slide, t[1], LEFT, 2.28, split, BOTTOM - 2.28, [24, 12, 13, 14, 12, 12, 13],
               caption="Renda fixa e híbridos no ano e em 12 meses (R$ bi)")
        _table(slide, t[2], LEFT + split + GUTTER, 2.28, BODY - split - GUTTER, BOTTOM - 2.28,
               [24, 30, 25, 21], caption="Originação de FIDCs por coordenador")
    elif n == 6:
        _table(slide, t[0], LEFT, TOP, BODY, BOTTOM - TOP, [3, 31, 8.6, 14.2, 12.1, 8.6, 4.5, 6.5, 11.5])
    elif n == 7:
        _table(slide, t[0], LEFT, TOP, BODY, BOTTOM - TOP, [31.5, 19.75, 9.85, 9.15, 5.25, 9.5, 8.65, 6.35])
    elif n == 8:
        for i, x in enumerate((LEFT, right, LEFT, right)):
            _chart(slide, page, i, t[i], x, TOP if i < 2 else 3.05, half, 1.83, legend=False)
        _legend(slide, page, LEFT, 4.94, BODY)
        _table(slide, t[4], LEFT, 5.36, BODY, BOTTOM - 5.36, [19, 13, 18, 12, 11, 14, 13],
               caption="Patrimônio e emissões do tipo “Outros” por foco da ANBIMA (R$ bi)")
    elif n == 9:
        _table(slide, t[0], LEFT, TOP, BODY, BOTTOM - TOP, [16, 36, 48], risk=True)
    elif n == 10:
        _table(slide, t[0], LEFT, TOP, BODY, BOTTOM - TOP, [17, 42, 41],
               caption="Definições e critérios por indicador")

    for j, note in enumerate(copy.notes or page.notes):
        _text(slide, f"Nota {j + 1}", note, LEFT + .06, 6.535 + .202*j, BODY - .12, .198, 9.5, color=CAPTION)
    source = _source(page)
    _text(slide, "Fontes", source, LEFT + .06, 7.19, BODY - .12, .19, 9.5, color=CAPTION)
    notes = slide.notes_slide.notes_text_frame
    detail = [copy.detail.get(i, paragraph) for i, paragraph in enumerate(page.detail)]
    notes.text = "\n\n".join([source, *(copy.notes or page.notes), *detail, *(f"{label} · {url}" for label, url in page.links)])
    for paragraph in notes.paragraphs:
        _style(paragraph.font, 10, TEXT)


def build_presentation(pages: list[Page]) -> bytes:
    from pptx import Presentation
    from pptx.opc.constants import RELATIONSHIP_TYPE as RT
    from pptx.util import Inches

    _sequence(pages)
    deck = Presentation()
    deck.slide_width, deck.slide_height = Inches(SLIDE_W), Inches(SLIDE_H)
    deck._element.sldSz.set("type", "screen16x9")
    # O modelo embutido inclui opções de impressora, miniatura e propriedades
    # de um documento anterior. Esses itens são opcionais no arquivo de saída.
    package = deck.part.package
    for rel in list(package._rels.values()):
        if rel.reltype in {RT.THUMBNAIL, RT.EXTENDED_PROPERTIES}:
            package.drop_rel(rel.rId)
    for rel in list(deck.part.rels.values()):
        if rel.reltype == RT.PRINTER_SETTINGS:
            deck.part.drop_rel(rel.rId)
    deck.core_properties.author = "toma.conta fidcs"
    deck.core_properties.last_modified_by = deck.core_properties.author
    deck.core_properties.comments = ""
    deck.core_properties.created = deck.core_properties.modified = datetime.now(timezone.utc).replace(tzinfo=None)
    deck.core_properties.title = "Dados da Indústria de FIDCs"
    deck.core_properties.subject = "Dados públicos"
    for page in pages:
        _assemble(deck.slides.add_slide(deck.slide_layouts[6]), page)
    output = BytesIO()
    deck.save(output)
    return output.getvalue()


def _check_package(content: bytes, *, links: set[str], charts: int = 0) -> None:
    """Somente XML do Office e as planilhas dos gráficos. Links vêm do catálogo da página."""
    with ZipFile(BytesIO(content)) as archive:
        embedded = 0
        for name in archive.namelist():
            if name.startswith("ppt/embeddings/") and name.endswith(".xlsx") and charts:
                embedded += 1
                _check_package(archive.read(name), links=set())
                continue
            if (not name.endswith((".xml", ".rels")) or name.startswith(("customXml/", "docProps/custom"))
                    or "comments" in name.lower() or "externalLinks" in name):
                raise ValueError("Componente inesperado no documento.")
            if name.endswith(".rels"):
                for rel in ET.fromstring(archive.read(name)):
                    if rel.get("TargetMode") == "External" and (
                        not rel.get("Type", "").endswith("/hyperlink") or rel.get("Target") not in links
                    ):
                        raise ValueError("Vínculo externo inesperado no documento.")
            if name == "xl/workbook.xml":
                for sheet in ET.fromstring(archive.read(name)).findall(".//{*}sheet"):
                    if sheet.get("state", "visible") != "visible":
                        raise ValueError("Planilha oculta no documento.")
            if name.startswith("xl/worksheets/sheet") and name.endswith(".xml"):
                root = ET.fromstring(archive.read(name))
                if root.find(".//{*}f") is not None or root.find(".//*[@hidden='1']") is not None:
                    raise ValueError("Fórmula ou conteúdo oculto no documento.")
        if embedded != charts:
            raise ValueError("Quantidade de planilhas dos gráficos divergente.")


def public_exports(pages: list[Page]) -> tuple[bytes, bytes]:
    deck, workbook = build_presentation(pages), build_workbook(pages)
    charts = sum(bool(table.chart) for page in pages for table in page.tables)
    _check_package(deck, links=set(), charts=charts)
    _check_package(workbook, links={url for page in pages for _, url in page.links})
    return deck, workbook


def _check_issuer_layout(table, number: int) -> None:
    """Verifica o espaço da razão social e impede que os códigos sejam partidos."""
    from reportlab.lib.utils import simpleSplit

    first = 1 if number == 6 else 0
    for i, row in enumerate(table.rows):
        for j in (first, first + 1):
            cell = row.cells[j]
            font = cell.text_frame.paragraphs[0].font
            face = "Helvetica-Bold" if font.bold else "Helvetica"
            width = table.columns[j].width.pt - cell.margin_left.pt - cell.margin_right.pt
            wrapped = simpleSplit(cell.text, face, font.size.pt, width)
            if (not wrapped or any(_width(s, font.size.pt, font.bold) > width for s in wrapped)
                    or len(wrapped) * 1.15 * font.size.pt > row.height.pt
                    or (j == first + 1 and len(wrapped) != 1)):
                raise ValueError(f"Nome ou código sem espaço na página {number}, linha {i}.")


def validate_exports(pages: list[Page]) -> None:
    """Reabre os arquivos durante a atualização e confere números e objetos nativos."""
    from math import isclose
    from openpyxl import load_workbook
    from pptx import Presentation

    deck, workbook = public_exports(pages)
    ppt = Presentation(BytesIO(deck))
    book = load_workbook(BytesIO(workbook), data_only=False)
    if len(ppt.slides) != len(pages) or book.sheetnames != [p.sheet for p in pages]:
        raise ValueError("O arquivo exportado diverge da ordem das páginas.")

    def match(a, b):
        return (isclose(a, b, rel_tol=1e-10, abs_tol=1e-9)
                if isinstance(a, (int, float)) and isinstance(b, (int, float)) else a == b)

    for slide, page in zip(ppt.slides, pages):
        charts = {s.name: s.chart for s in slide.shapes if s.has_chart}
        tables = {s.name: s.table for s in slide.shapes if s.has_table}
        if len(charts) + len(tables) != len(page.tables):
            raise ValueError(f"Quadros ou gráficos ausentes na página {page.number}.")
        texts = {s.name: s.text for s in slide.shapes if s.has_text_frame}
        if ("Moldura" in texts or texts.get("Title") != page.slide.title
                or texts.get("Subtitle") != page.slide.subtitle or texts.get("Fontes") != _source(page)
                or any(texts.get(f"Nota {i}") != n for i, n in enumerate(page.slide.notes, 1))):
            raise ValueError(f"Texto ou moldura divergente na página {page.number}.")
        for t in _slide_tables(page):
            if t.chart:
                chart = charts[t.title]
                series = chart.series
                if len(series) != len(t.headers)-1:
                    raise ValueError(f"Séries ausentes em {t.title}.")
                embedded = load_workbook(BytesIO(chart.part.chart_workbook.xlsx_part.blob))
                ws = embedded.active
                if any(c.label != str(r[0]) or ws.cell(i, 1).value != str(r[0])
                       for i, (c, r) in enumerate(zip(chart.plots[0].categories, t.rows, strict=True), 2)):
                    raise ValueError(f"Categorias divergentes em {t.title}.")
                for j, s in enumerate(series, 1):
                    if (s.name != t.headers[j] or ws.cell(1, j+1).value != s.name or len(s.values) != len(t.rows)
                            or any(not match(v, row[j]) or v != ws.cell(i, j+1).value
                                   for i, (v, row) in enumerate(zip(s.values, t.rows), 2))):
                        raise ValueError(f"Dados de gráfico divergentes em {t.title}.")
                embedded.close()
            else:
                table = tables[t.title]
                headers = tuple(v.replace("R$ mi", "R$ MM") for v in t.headers)
                if len(table.rows) != len(t.rows) + 1 or tuple(c.text for c in table.rows[0].cells) != headers:
                    raise ValueError(f"Dimensões ou cabeçalho divergentes em {t.title}.")
                if page.number in (6, 7):
                    _check_issuer_layout(table, page.number)
                for i, row in enumerate(t.rows, 1):
                    for j, v in enumerate(row):
                        if table.cell(i, j).text != fmt(v, t.formats[j]):
                            raise ValueError(f"Tabela divergente em {t.title}.")
        sheet = book[page.sheet]
        if sheet["A1"].value != f"{page.number:02}   {page.title}":
            raise ValueError(f"Identificação incorreta da folha {page.sheet}.")
        line = 3
        for t in (*page.tables, *page.supporting):
            line += 3
            if sheet.cell(line-1, 1).value != t.title:
                raise ValueError(f"Quadro ausente na folha {page.sheet}.")
            for row in t.rows:
                line += 1
                for j, value in enumerate(row, 1):
                    cell = sheet.cell(line, j)
                    if cell.data_type in {"f", "e"} or not match(cell.value, "N/D" if value in (None, "") else value):
                        raise ValueError(f"Célula divergente em {page.sheet} {cell.coordinate}.")
    book.close()
