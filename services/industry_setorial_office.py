"""Exportadores da aba Dados da Indústria. Os dados de entrada são os mesmos da tela.

A exportação funciona em memória, sem rede, arquivos temporários ou dependência
de um aplicativo Office no servidor.
"""
from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import ZipFile
import textwrap

from services.industry_setorial_report import INDEX, Page, Table, fmt

INK, SECONDARY, MUTED = "212932", "374654", "515F6D"
ACCENT, TINT, PAPER, ALT = "BC490C", "FDEBDC", "FFFFFF", "F3F5F7"
ORANGE = "E46820"
FONT = "Calibri"
SLIDE_W, SLIDE_H, LEFT = 40 / 3, 7.5, .46
BODY = SLIDE_W - LEFT * 2
NUM_FORMATS = {
    "n0": "#,##0", "n1": "#,##0.0", "n2": "#,##0.00", "p0": "0%",
    "pct": "0.0%", "p2": "0.00%", "delta": "+0.0%;-0.0%;0.0%", "rank": '0"º"',
}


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


def _rgb(code):
    from pptx.dml.color import RGBColor
    return RGBColor.from_string(code)


def _style(font, size, color, bold=False):
    from pptx.util import Pt
    font.name, font.size, font.bold = FONT, Pt(size), bold
    font.color.rgb = _rgb(color)


def _text(slide, value, x, y, w, h, size, *, color=INK, bold=False, right=False):
    from pptx.enum.text import MSO_ANCHOR, MSO_AUTO_SIZE, PP_ALIGN
    from pptx.util import Inches, Pt
    box = slide.shapes.add_textbox(*map(Inches, (x, y, w, h)))
    frame = box.text_frame
    frame.word_wrap = True
    frame.margin_bottom = frame.margin_top = frame.margin_left = frame.margin_right = 0
    frame.vertical_anchor, frame.auto_size = MSO_ANCHOR.MIDDLE, MSO_AUTO_SIZE.NONE
    p = frame.paragraphs[0]
    p.alignment = PP_ALIGN.RIGHT if right else PP_ALIGN.LEFT
    p.space_after = p.space_before = Pt(0)
    p.line_spacing = 1.0
    p.text = value
    _style(p.font, size, color, bold)
    return box


def _table(slide, t, x, y, w, h, widths, size, *, label=True):
    """Ajusta a altura das linhas sem alterar a área total."""
    from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches, Pt

    if label:
        _text(slide, t.title, x, y, w, .25, 12, color=ACCENT, bold=True)
        y += .32
        h -= .32
    count = len(t.headers)
    rows = [t.headers, *[tuple(fmt(v, k) for v, k in zip(row, t.formats)) for row in t.rows]]
    shape = slide.shapes.add_table(len(rows), count, *map(Inches, (x, y, w, h)))
    shape.name = t.title
    table = shape.table
    table.first_row = table.horz_banding = table.vert_banding = False
    col_widths = [w * value / sum(widths) for value in widths]
    for j, col in enumerate(table.columns):
        col.width = Inches(col_widths[j])
    # Distribui o espaço livre conforme o conteúdo, sem alterar a altura do quadro.
    weights = []
    for i, row in enumerate(rows):
        wraps = max(len(textwrap.wrap(v, max(3, int((col_widths[j]*72-11)/(size*(.53 if i == 0 else .51))))))
                    for j, v in enumerate(row))
        weights.append(max(1, wraps) + .42)
    unit = h / sum(weights)
    for i, row in enumerate(rows):
        table.rows[i].height = Inches(weights[i] * unit)
        strong = (i - 1) in t.highlights
        bg = INK if not i else TINT if strong else ALT if i % 2 == 0 else PAPER
        color = PAPER if not i else ACCENT if strong else INK
        for j, v in enumerate(row):
            cell = table.cell(i, j)
            cell.fill.solid()
            cell.fill.fore_color.rgb = _rgb(bg)
            cell.margin_top = cell.margin_bottom = Pt(0)
            cell.margin_left = cell.margin_right = Pt(5)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            pr = cell._tc.get_or_add_tcPr()
            for side in ("B", "T", "R", "L"):
                border = OxmlElement(f"a:ln{side}")
                border.append(OxmlElement("a:noFill"))
                pr.insert(0, border)
            frame = cell.text_frame
            frame.word_wrap = True
            p = frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT if t.formats[j] == "txt" else PP_ALIGN.RIGHT
            p.space_before = p.space_after = Pt(0)
            p.line_spacing = 1.0
            p.text = v
            _style(p.font, size, color, strong or i == 0 or (j == 0 and size >= 12))


def _chart(slide, page, idx, x, y, w, h, *, legend=True):
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import (XL_CHART_TYPE, XL_DATA_LABEL_POSITION, XL_LEGEND_POSITION,
                                 XL_TICK_MARK, XL_TICK_LABEL_POSITION)
    from pptx.oxml.xmlchemy import OxmlElement
    from pptx.util import Inches

    t = page.tables[idx]
    _text(slide, t.title, x, y, w, .23, 12, color=ACCENT, bold=True)
    y += .27
    h -= .27
    data = CategoryChartData()
    data.categories = [str(r[0]) for r in t.rows]
    colors = palette(page.number, idx)
    stacked = t.chart in ("stack", "share")
    for j, label in enumerate(t.headers[1:], 1):
        data.add_series(label, [row[j] for row in t.rows], number_format=NUM_FORMATS[t.formats[j]])
    chart_type = XL_CHART_TYPE.COLUMN_STACKED if stacked else XL_CHART_TYPE.COLUMN_CLUSTERED
    shape = slide.shapes.add_chart(chart_type, *map(Inches, (x, y, w, h)), data)
    shape.name = t.title
    chart = shape.chart
    chart.has_title = False
    chart.has_legend = legend and len(colors) > 1
    if chart.has_legend:
        chart.legend.position = XL_LEGEND_POSITION.BOTTOM
        chart.legend.include_in_layout = False
        _style(chart.legend.font, 9 if page.number == 8 else 10, SECONDARY)
    plot = chart.plots[0]
    plot.gap_width = 55 if stacked else (35 if page.number == 4 else 65)
    plot.overlap = 100 if stacked else 0
    maximum = max((sum(v or 0 for v in row[1:]) if stacked else max(v or 0 for v in row[1:])) for row in t.rows)
    axis = chart.value_axis
    axis.minimum_scale = 0.0
    axis.maximum_scale = 1.0 if t.chart == "share" else max(.01, maximum * (1.05 if stacked else 1.23))
    axis.has_major_gridlines = False
    axis.tick_label_position = XL_TICK_LABEL_POSITION.NONE
    for ax in [axis, chart.category_axis]:
        ax.major_tick_mark = ax.minor_tick_mark = XL_TICK_MARK.NONE
        ax.format.line.fill.background()
    _style(chart.category_axis.tick_labels.font, 9 if page.number == 4 else 10, MUTED)
    chart.category_axis.tick_labels.offset = 60
    plot.has_data_labels = True
    labels = plot.data_labels
    labels.show_value = True
    labels.number_format_is_linked = False
    labels.position = XL_DATA_LABEL_POSITION.CENTER if stacked else XL_DATA_LABEL_POSITION.OUTSIDE_END
    number_format = NUM_FORMATS[t.formats[1]]
    if stacked:
        number_format = "0%" if t.chart == "share" else "#,##0"
    labels.number_format = number_format
    _style(labels.font, {2: 9.5, 4: 8.2, 8: 9}.get(page.number, 10.5), PAPER if stacked else INK, True)
    for j, series in enumerate(plot.series):
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = _rgb(colors[j])
        series.format.line.fill.background()
        if page.number == 1:
            for point in list(series.points)[:-1]:
                point.format.fill.solid()
                point.format.fill.fore_color.rgb = _rgb(SECONDARY)
        if stacked:
            # Faixas estreitas continuam nos dados nativos. Evita sobreposição de rótulos.
            series_xml = series._ser
            overrides = OxmlElement("c:dLbls")
            for i, row in enumerate(t.rows):
                label = OxmlElement("c:dLbl")
                position = OxmlElement("c:idx")
                position.set("val", str(i))
                label.append(position)
                minimum = .106 if page.number == 8 else (.036 if j == 2 else .068)
                if (row[j+1] or 0) / axis.maximum_scale < minimum:
                    deleted = OxmlElement("c:delete")
                    deleted.set("val", "1")
                    label.append(deleted)
                else:
                    continue
                overrides.append(label)
            if len(overrides) or j == len(colors) - 1:
                import copy
                defaults = plot._element.find("{http://schemas.openxmlformats.org/drawingml/2006/chart}dLbls")
                for child in defaults:
                    overrides.append(copy.deepcopy(child))
                if j == len(colors) - 1:
                    for node in overrides.xpath(".//a:solidFill/a:srgbClr"):
                        node.set("val", INK)
                series_xml.insert_element_before(overrides, "c:cat", "c:val")


def _assemble(slide, page):
    n, t = page.number, page.tables
    right = SLIDE_W / 2 + .14
    half = (BODY - .28) / 2
    _text(slide, f"{n:02}   /   {len(INDEX)}     INDÚSTRIA DE FIDCS", LEFT, .18, 4.3, .20,
          10, color=ACCENT, bold=True)
    reference = page.source
    if page.consulted and n <= 8:
        reference += "    /    Consulta em " + page.consulted
    _text(slide, reference, LEFT + 4.3, .18, BODY - 4.3, .20, 10, color=MUTED, right=True)
    _text(slide, page.title, LEFT, .43, BODY, .43, 25, bold=True)
    _text(slide, page.headline, LEFT, .89, BODY, .39, 13, color=SECONDARY)
    if n == 1:
        _chart(slide, page, 0, LEFT, 1.49, 8.87, 3.17)
        _table(slide, t[1], LEFT + 9.12, 1.49, BODY - 9.12, 3.03, [65, 35], 11)
        _table(slide, t[2], LEFT, 4.79, BODY, 1.78, [12, 88], 11)
    elif n == 2:
        _chart(slide, page, 0, LEFT, 1.44, BODY, 3.66)
        _table(slide, t[1], LEFT, 5.19, BODY, 1.42, [18, 25, 16, 25, 16], 10.5)
    elif n in (3, 4):
        for j, x in enumerate((LEFT, right)):
            _chart(slide, page, j, x, 1.45, half, 2.84)
        _table(slide, t[2], LEFT, 4.40, BODY, 2.21,
               [54, 23, 23] if n == 3 else [14, 12, 15, 16, 21, 22], 11)
    elif n == 5:
        _table(slide, t[0], LEFT, 1.40, BODY, .90, [25, 25, 25, 25], 11)
        _table(slide, t[1], LEFT, 2.49, BODY, 1.93, [24, 11, 13, 13, 11, 14, 14], 9.3)
        _table(slide, t[2], LEFT, 4.56, BODY, 2.06, [22, 28, 25, 25], 9.3)
    elif n == 6:
        widths = [3, 12, 22, 15, 12, 7, 10, 19]
        _table(slide, t[0], LEFT, 1.46, BODY, 5.13, widths, 10.3)
    elif n == 7:
        _table(slide, t[0], LEFT, 1.46, BODY, 5.13, [30, 13, 12, 8, 13, 13, 11], 10.2)
    elif n == 8:
        for i, x in enumerate((LEFT, right, LEFT, right)):
            _chart(slide, page, i, x, 1.36 if i < 2 else 3.37, half, 1.90, legend=False)
        # Uma legenda comum evita repetir quatro vezes os mesmos cinco tipos.
        cursor = LEFT
        for color, name, share in zip(palette(8, 0), t[0].headers[1:], (.236, .315, .186, .147, .116)):
            _text(slide, "■", cursor, 5.27, .21, .21, 12, color=color)
            _text(slide, name, cursor + .22, 5.27, BODY*share - .22, .21, 10, color=SECONDARY)
            cursor += BODY*share
        _table(slide, t[4], LEFT, 5.62, BODY, 1.05, [19, 13, 18, 12, 11, 14, 13], 10)
    elif n == 9:
        widths = [20, 36, 44]
        _table(slide, t[0], LEFT, 1.55, BODY, 4.93, widths, 14)
    elif n == 10:
        widths = [19, 42, 39]
        _table(slide, t[0], LEFT, 1.53, BODY, 5.00, widths, 14)
    notes = page.notes
    for j, note in enumerate(notes):
        _text(slide, note, LEFT, (6.76 if len(notes) == 3 else 6.83) + .19*j, BODY, .19, 9.3, color=MUTED)
    slide.notes_slide.notes_text_frame.text = "\n\n".join(
        [reference, *page.notes, *page.detail, *(f"{label} · {url}" for label, url in page.links)]
    )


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
        for t in page.tables:
            if t.chart:
                series = charts[t.title].series
                if len(series) != len(t.headers)-1:
                    raise ValueError(f"Séries ausentes em {t.title}.")
                for j, s in enumerate(series, 1):
                    if s.name != t.headers[j] or len(s.values) != len(t.rows) or any(
                        not match(v, row[j]) for v, row in zip(s.values, t.rows)
                    ):
                        raise ValueError(f"Dados de gráfico divergentes em {t.title}.")
            else:
                table = tables[t.title]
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
