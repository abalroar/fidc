"""Reopen one trusted local batch. Validate Office geometry, keys and chart workbooks offline."""
from __future__ import annotations

import argparse
from bisect import bisect_right
from collections import Counter
from datetime import date
import hashlib
from io import BytesIO
from itertools import accumulate
import json
import math
from pathlib import Path
import re
import sys
from unicodedata import normalize
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import range_to_tuple
from openpyxl.utils.datetime import to_excel
from pptx import Presentation
from pptx.util import Pt


def _check_categories(series, workbook, categories):
    # A correct value under the wrong month is still a wrong chart.
    refs = series._ser.xpath("./c:cat/c:strRef | ./c:cat/c:numRef")
    if len(refs) != 1:
        raise ValueError("gráfico sem intervalo único de categorias")
    ref, = refs
    address = ref.find("{*}f").text
    if address not in categories:
        tab, (col, first, last_col, last) = range_to_tuple(address)
        if col != last_col:
            raise ValueError(f"categorias inválidas em {address}")
        categories[address] = tuple(v for (v,) in workbook[tab].iter_rows(
            min_col=col, max_col=col, min_row=first, max_row=last, values_only=True))
    numeric = ref.tag.endswith("}numRef")
    cache = "{*}numCache" if numeric else "{*}strCache"
    cached = {int(p.get("idx")): p.findtext("{*}v", "") for p in ref.findall(cache + "/{*}pt")}
    labels = categories[address]
    if len(labels) != len(series.values) or any(i < 0 or i >= len(labels) for i in cached):
        raise ValueError(f"categorias do gráfico divergem da planilha em {address}")
    for i, value in enumerate(labels):
        got = cached.get(i, "")
        if numeric and value is not None:
            expected = to_excel(value, workbook.epoch) if isinstance(value, date) else float(value)
            same = got and math.isclose(float(got), expected, rel_tol=0, abs_tol=1e-8)
        else:
            same = got == ("" if value is None else str(value))
        if not same:
            raise ValueError(f"categorias do gráfico divergem da planilha em {address}, posição {i+1}")


def _check_labels(series, values, address):
    for label in series._ser.xpath("./c:dLbls/c:dLbl"):
        idx = int(label.find("{*}idx").get("val"))
        if not 0 <= idx < len(values) or values[idx] is None:
            raise ValueError(f"rótulo sem valor em {address}")
        # A localized label can contain a rounded number in pt-BR.
        # The workbook remains numeric. Check both representations.
        text = "".join(label.xpath("./c:tx/c:rich//a:t/text()"))
        if text:
            fmt = label.find("{*}numFmt")
            if (fmt is None or ("%" in fmt.get("formatCode", "")) != text.endswith("%")
                    or not re.fullmatch(r"[<>]?[−-]?\d{1,3}(?:\.\d{3})*(?:,\d+)?%?", text)):
                raise ValueError(f"unidade ou formato de rótulo inválido em {address}: {text}")
            raw = text.rstrip("%").replace(".", "").replace(",", ".").replace("−", "-")
            value = values[idx]
            step = 10 ** -len(raw.partition(".")[2])
            if raw[0] in "<>":
                # A precision marker denotes a non-zero observation inside
                # one display unit of the boundary, not any smaller balance.
                boundary = float(raw[1:])
                distance = boundary - value if raw[0] == "<" else value - boundary
                matches = value != 0 and 0 < distance <= step
            else:
                matches = math.isclose(float(raw), value, rel_tol=1e-12, abs_tol=.5 * step)
            if not matches:
                raise ValueError(f"rótulo {text} diverge de {value} em {address}")


def _check_chart(chart) -> int:
    """Compare cached values, including gaps, to the native Excel data."""
    space = chart._chartSpace
    if space.xpath(".//c:numFmt[contains(@formatCode,'[$-')]"):
        raise ValueError("formato de localidade pode mostrar $ em rótulos e percentuais")
    if space.xpath(".//c:multiLvlStrRef"):
        raise ValueError("eixo hierárquico pode sobrepor mês e ano")
    if space.xpath(".//c:dLbls/c:showVal[@val='1']"):
        raise ValueError("rótulos ativados para a série inteira")
    if space.xpath(".//c:title") and space.xpath(".//c:legend"):
        raise ValueError("título e legenda disputam espaço no gráfico")
    part = chart.part.chart_workbook.xlsx_part
    if part is None:
        raise ValueError("gráfico sem planilha incorporada")
    workbook = load_workbook(BytesIO(part.blob), read_only=True)
    points = 0
    nonzero = False
    categories = {}
    try:
        for series in chart.series:
            _check_categories(series, workbook, categories)
            formula, = series._ser.xpath("./c:val/c:numRef/c:f")
            sheet, (left, start, right, end) = range_to_tuple(formula.text)
            values = series.values
            if left != right or end - start + 1 != len(values) or not any(v is not None for v in values):
                raise ValueError(f"intervalo vazio ou inválido em {formula.text}")
            _check_labels(series, values, formula.text)
            cells = workbook[sheet].iter_rows(min_col=left, max_col=right, min_row=start, max_row=end, values_only=True)
            for row, (expected, (actual,)) in enumerate(zip(values, cells, strict=True), start):
                if actual is None and expected is None:
                    continue
                if (expected is None or not isinstance(actual, (int, float)) or not math.isfinite(actual)
                        or not math.isclose(expected, actual, rel_tol=1e-10, abs_tol=1e-12)):
                    raise ValueError(f"{series.name}, linha {row}, gráfico {expected}, planilha {actual}")
                points += 1
                nonzero |= actual != 0
    finally:
        workbook.close()
    if not points:
        raise ValueError("gráfico sem valores")
    if not nonzero:
        raise ValueError("gráfico inteiramente zerado")
    return points


def check_presentation(data: bytes, *, pdf: Path | None = None) -> Counter:
    with ZipFile(BytesIO(data)) as package:
        if bad := package.testzip():
            raise ValueError(f"componente inválido em {bad}")
    deck = Presentation(BytesIO(data))
    if 9 * deck.slide_width != 16 * deck.slide_height or len(deck.slides) < 2:
        raise ValueError("formato diferente de 16:9 ou apresentação incompleta")
    counts = Counter(slides=len(deck.slides))
    tolerance = Pt(.5)
    for number, slide in enumerate(deck.slides, 1):
        if not len(slide.shapes):
            raise ValueError(f"slide {number} vazio")
        for shape in slide.shapes:
            if (min(shape.left, shape.top) < -tolerance or shape.left + shape.width > deck.slide_width + tolerance
                    or shape.top + shape.height > deck.slide_height + tolerance):
                raise ValueError(f"slide {number}, {shape.name} fora da área da página")
            if shape.has_table:
                counts["tables"] += 1
                if len(shape.table.rows) < 2:
                    raise ValueError(f"slide {number}, tabela sem dados")
            if shape.has_chart:
                counts["charts"] += 1
                try:
                    counts["points"] += _check_chart(shape.chart)
                except Exception as exc:
                    raise ValueError(f"slide {number}, {shape.name}, {exc}") from exc
    if pdf is not None:
        _check_pdf(pdf, deck)
        counts["pdfs"] += 1
    return counts


def _check_words(words, width, height):
    """Catch crowded ticks and stray currency signs in an actual Office rendering."""
    ordered = sorted(words, key=lambda word: word["top"])
    for i, a in enumerate(ordered):
        if a["x0"] < -1 or a["top"] < -1 or a["x1"] > width + 1 or a["bottom"] > height + 1:
            raise ValueError(f'texto fora da página em {a["text"]!r}')
        if re.search(r"(?<!R)\$[-−\d]|\$[\d.,]+%|^\|$|\ufffd", a["text"]):
            raise ValueError(f'rótulo inválido em {a["text"]!r}')
        for j in range(i + 1, len(ordered)):
            b = ordered[j]
            if b["top"] >= a["bottom"]:
                break
            dx = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
            dy = min(a["bottom"], b["bottom"]) - b["top"]
            if dx > 1 and dy > .28 * min(a["bottom"] - a["top"], b["bottom"] - b["top"]):
                raise ValueError(f'possível sobreposição entre {a["text"]!r} e {b["text"]!r}')


def _check_line_labels(words, paths, rects=()):
    """Check numbers against line segments and horizontal axes in a vector export.

    A descending line can go through the next number even though the text
    boxes do not intersect. A chart axis can pass behind an opaque label.
    """
    segments, axes = [], []
    for path in paths:
        pts = path["pts"]
        if not path["stroke"] or path["fill"] or len(pts) < 2 or pts[0] == pts[-1]:
            continue
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            if abs(x1 - x0) > 60 and abs(y1 - y0) < .05:
                axes.append((min(x0, x1), max(x0, x1), y0))
            if abs(x1 - x0) < 4 or abs(y1 - y0) < 1:
                continue
            segments.append((min(x0, x1), max(x0, x1), x0, y0, (y1 - y0) / (x1 - x0)))
    if not segments and not axes:
        return
    for word in words:
        if not re.fullmatch(r"[<>]?[−-]?\d[\d.,]*%?", word["text"]):
            continue
        for left, right, y in axes:
            if (word["x1"] <= left or word["x0"] >= right or
                    not word["top"] + 1 < y < word["bottom"] - 2):
                continue
            if not any(box["fill"] and box["x0"] <= word["x0"] + .25 and box["x1"] >= word["x1"] - .25
                       and box["top"] < y < box["bottom"] and box["height"] < 30 for box in (*rects, *paths)):
                raise ValueError(f'possível eixo sobre o rótulo {word["text"]!r}')
        for left, right, x, y, slope in segments:
            a, b = max(left, word["x0"] - .65), min(right, word["x1"] + .65)
            if a > b:
                continue
            low, high = sorted((y + slope * (a - x), y + slope * (b - x)))
            if low <= word["bottom"] - 1.15 and high >= word["top"] + .5:
                raise ValueError(f'possível linha sobre o rótulo {word["text"]!r}')


def _check_table_borders(rects, curves):
    """PowerPoint can expand a row past its frame after wrapping a cell.

    In vector exports, the first column starts 5 pt inside the rounded
    outline. Restrict the check to panels with a matching header rectangle.
    """
    cells = [r for r in rects if r["fill"] and r["height"] > 8 and r["width"] > 15]
    for frame in curves:
        if not frame["stroke"] or frame["fill"] or frame["width"] < 100 or frame["height"] < 40:
            continue
        left, top = frame["x0"] + 5, frame["top"] + 17
        rows = [r for r in cells if abs(r["x0"] - left) < .75 and r["x1"] < frame["x1"]
                and top - .75 <= r["top"] < frame["bottom"]]
        if not any(abs(r["top"] - top) < .75 for r in rows):
            continue
        if any(r["bottom"] > frame["bottom"] + .75 for r in rows):
            raise ValueError("a tabela ultrapassa a borda inferior do quadro")


def _check_table_text(slide, words, x_scale, y_scale):
    """Compare actual PDF words with each native cell, including signs and small values.

    A prior export may have exactly the same filename, page count and layout.
    Use word centres so that wrapped text stays with its cell.
    """
    def compact(text):
        return "".join(normalize("NFKC", text).split()).replace("\u00ad", "")

    for shape in slide.shapes:
        if not shape.has_table:
            continue
        table = shape.table
        xs = list(accumulate((c.width for c in table.columns), initial=shape.left))
        ys = list(accumulate((r.height for r in table.rows), initial=shape.top))
        cells = {}
        for word in words:
            x = (word["x0"] + word["x1"]) / 2 * x_scale
            y = (word["top"] + word["bottom"]) / 2 * y_scale
            if xs[0] <= x < xs[-1] and ys[0] <= y < ys[-1]:
                key = (bisect_right(ys, y) - 1, bisect_right(xs, x) - 1)
                cells.setdefault(key, []).append((round(y / y_scale, 1), x, word["text"]))
        for i, row in enumerate(table.rows):
            for j, cell in enumerate(row.cells):
                actual = "".join(t for _, _, t in sorted(cells.get((i, j), ())))
                if compact(actual) != compact(cell.text):
                    raise ValueError(f"{shape.name}, linha {i+1}, coluna {j+1}, "
                                     f"texto {actual!r} diverge de {cell.text!r}")


def _check_pdf(path: Path, deck):
    """Optional offline second pass. The user supplies the PDFs exported by PowerPoint."""
    import pdfplumber

    if path.is_symlink() or not path.is_file():
        raise ValueError(f"PDF ausente ou inválido em {path.name}")
    with pdfplumber.open(path) as document:
        if len(document.pages) != len(deck.slides):
            raise ValueError(f"PDF com {len(document.pages)} páginas para {len(deck.slides)} slides")
        for number, page in enumerate(document.pages, 1):
            words = page.extract_words(use_text_flow=True, x_tolerance=1, y_tolerance=2)
            if not words or abs(9 * page.width - 16 * page.height) > 16:
                raise ValueError(f"PDF sem texto ou fora de 16:9 na página {number}")
            try:
                _check_words(words, page.width, page.height)
                _check_line_labels(words, (*page.lines, *page.curves), page.rects)
                _check_table_borders(page.rects, page.curves)
                _check_table_text(deck.slides[number - 1], words, deck.slide_width / page.width,
                                  deck.slide_height / page.height)
            except ValueError as exc:
                raise ValueError(f"PDF, página {number}, {exc}") from exc


def check_batch(folder: Path, catalogue: Path | None = None, pdfs: Path | None = None) -> tuple[Counter, list[str]]:
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    rows = manifest["portfolios"]
    ids = {p["id"] for p in rows}
    if not rows or len(ids) != len(rows):
        raise ValueError("índice vazio ou IDs duplicados")
    if catalogue:
        raw = json.loads(catalogue.read_text(encoding="utf-8"))
        records = raw if isinstance(raw, list) else raw["portfolios"]
        if ids != {p["id"] for p in records} or len(ids) != len(records):
            raise ValueError("o lote não cobre exatamente os IDs do cadastro")
    totals, errors, seen = Counter(), [], set()
    for row in rows:
        try:
            if row["status"] != "ok":
                raise ValueError(row.get("error", "exportação pendente"))
            name = row["file"]
            target = folder / name
            if (name != target.name or target.suffix != ".pptx" or target.is_symlink()
                    or name.casefold() in seen):
                raise ValueError("nome de arquivo inválido ou repetido")
            seen.add(name.casefold())
            data = target.read_bytes()
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("o conteúdo diverge do índice SHA-256")
            pdf = pdfs / target.with_suffix(".pdf").name if pdfs is not None else None
            counts = check_presentation(data, pdf=pdf)
            totals.update(counts)
            totals["decks"] += 1
        except Exception as exc:  # report every failed portfolio, even in a partially written batch
            errors.append(f"{row['id']} · {row.get('name', '')} · {exc}")
    return totals, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Confere localmente os PPTX listados no índice do lote.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--portfolios", type=Path, help="exige cobertura de todos os IDs deste cadastro")
    parser.add_argument("--pdfs", type=Path, help="confere também os PDFs de mesmo nome exportados pelo PowerPoint")
    args = parser.parse_args(argv)
    try:
        totals, errors = check_batch(args.folder, args.portfolios, args.pdfs)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        parser.error(str(exc))
    for error in errors:
        print(error, file=sys.stderr)
    print(json.dumps({**totals, "errors": len(errors)}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
