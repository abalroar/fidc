"""Reopen one trusted local batch. Validate Office geometry, keys and chart workbooks offline."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
from io import BytesIO
import json
import math
from pathlib import Path
import sys
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils.cell import range_to_tuple
from pptx import Presentation
from pptx.util import Pt


def _check_chart(chart) -> int:
    """Compare cached values, including gaps, to the native Excel data."""
    part = chart.part.chart_workbook.xlsx_part
    if part is None:
        raise ValueError("gráfico sem planilha incorporada")
    workbook = load_workbook(BytesIO(part.blob), read_only=True)
    points = 0
    nonzero = False
    categories = {}
    try:
        for series in chart.series:
            # A correct value under the wrong month is still a wrong chart.
            for ref in series._ser.xpath("./c:cat/c:strRef"):
                address = ref.find("{*}f").text
                if address not in categories:
                    tab, (col, first, last_col, last) = range_to_tuple(address)
                    if col != last_col:
                        raise ValueError(f"categorias inválidas em {address}")
                    categories[address] = tuple(
                        "" if v is None else str(v) for (v,) in workbook[tab].iter_rows(
                            min_col=col, max_col=col, min_row=first, max_row=last, values_only=True))
                cached = {int(p.get("idx")): p.findtext("{*}v", "") for p in ref.findall("{*}strCache/{*}pt")}
                labels = categories[address]
                if (len(labels) != len(series.values) or any(i < 0 or i >= len(labels) for i in cached)
                        or any(cached.get(i, "") != label for i, label in enumerate(labels))):
                    raise ValueError(f"categorias do gráfico divergem da planilha em {address}")
            formula, = series._ser.xpath("./c:val/c:numRef/c:f")
            sheet, (left, start, right, end) = range_to_tuple(formula.text)
            values = series.values
            if left != right or end - start + 1 != len(values) or not any(v is not None for v in values):
                raise ValueError(f"intervalo vazio ou inválido em {formula.text}")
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


def check_presentation(data: bytes) -> Counter:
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
    return counts


def check_batch(folder: Path, catalogue: Path | None = None) -> tuple[Counter, list[str]]:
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
            totals.update(check_presentation(data))
            totals["decks"] += 1
        except Exception as exc:  # report every failed portfolio, even in a partially written batch
            errors.append(f"{row['id']} · {row.get('name', '')} · {exc}")
    return totals, errors


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Confere localmente os PPTX listados no índice do lote.")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--portfolios", type=Path, help="exige cobertura de todos os IDs deste cadastro")
    args = parser.parse_args(argv)
    try:
        totals, errors = check_batch(args.folder, args.portfolios)
    except (KeyError, TypeError, OSError, ValueError) as exc:
        parser.error(str(exc))
    for error in errors:
        print(error, file=sys.stderr)
    print(json.dumps({**totals, "errors": len(errors)}))
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
