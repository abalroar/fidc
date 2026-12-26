from __future__ import annotations

from contextlib import nullcontext
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import pandas as pd
from pptx import Presentation
from pptx.util import Inches
import pytest

from services.deep_dive_models import DeepDiveManifest
from services.deep_dive_ppt_export import build_document_comparison_pptx_bytes
from services import deep_dive_ppt_export as documentary_export
from services.document_curation_comparison import DocumentComparisonPage
from services.portfolio_store import PortfolioFund, PortfolioRecord, portfolio_basket_signature
from services.pptx_merge import merge_pptx_bytes
from tabs import portfolio_page


def _manifest() -> DeepDiveManifest:
    return DeepDiveManifest.from_dict(
        {
            "deep_dive_id": "documentos",
            "title": "FIDC Auto BV",
            "portfolio_id": "carteira-auto",
            "generated_at": "2026-10-07T11:08:04-03:00",
            "source": "CVM / Fundos.NET",
            "funds": [{"cnpj": "57532556000146", "name": "FIDC Auto I", "short_name": "FIDC Auto I"}],
        },
        package_dir=Path("unused"),
    )


def _page() -> DocumentComparisonPage:
    return DocumentComparisonPage(
        "Critérios e estrutura",
        pd.DataFrame({"Critério": ["LTV individual", "Índice de perdas 90"], "FIDC Auto I": ["≤ 80%", "≤ 5%"]}),
        notes=("Perdas contratuais usam o valor de face histórico das CCBs.",),
        sources=("Regulamento, ID CVM 101, 12/03/2025, cláusula 9.1, página 18. https://fnet.bmfbovespa.com.br/fnet/publico/exibirDocumento?id=101",),
    )


def _blank_deck(title: str) -> bytes:
    presentation = Presentation()
    presentation.slide_width = Inches(13.333)
    presentation.slide_height = Inches(7.5)
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(Inches(0.5), Inches(0.5), Inches(8), Inches(1)).text = title
    buffer = BytesIO()
    presentation.save(buffer)
    return buffer.getvalue()


def _native_tables(presentation: Presentation) -> list:
    return [shape.table for slide in presentation.slides for shape in slide.shapes if shape.has_table]


def test_document_comparison_matches_reference_as_native_editable_table() -> None:
    payload = build_document_comparison_pptx_bytes(_manifest(), [_page()])
    presentation = Presentation(BytesIO(payload))
    assert len(presentation.slides) == 1
    table = _native_tables(presentation)[0]
    assert table.cell(0, 0).text == "Critério"
    assert tuple(table.cell(0, 1).fill.fore_color.rgb) == (255, 98, 0)
    assert tuple(table.cell(1, 1).fill.fore_color.rgb) == (255, 255, 255)
    assert tuple(table.cell(0, 1).text_frame.paragraphs[0].runs[0].font.color.rgb) == (255, 255, 255)
    assert table.cell(1, 0).text_frame.paragraphs[0].runs[0].font.bold
    assert table.cell(1, 1).text == "≤ 80%"
    slide = presentation.slides[0]
    all_text = "\n".join(shape.text for shape in slide.shapes if shape.has_text_frame)
    assert "07/10/2026" in all_text
    assert "valor de face histórico" in all_text
    assert _page().sources[0] in slide.notes_slide.notes_text_frame.text
    assert "CNPJ 57532556000146" in slide.notes_slide.notes_text_frame.text
    with ZipFile(BytesIO(payload)) as archive:
        assert "<a:tbl>" in archive.read("ppt/slides/slide1.xml").decode()
        assert not any(path.startswith("ppt/media/") for path in archive.namelist())


def test_document_comparison_paginates_all_funds_and_rows() -> None:
    frame = pd.DataFrame({"Critério": [f"Critério {row}" for row in range(45)]})
    for fund in range(7):
        frame[f"Fundo {fund}"] = [f"Valor {fund}-{row}" for row in range(45)]
    payload = build_document_comparison_pptx_bytes(_manifest(), [DocumentComparisonPage("Comparativo", frame)])
    tables = _native_tables(Presentation(BytesIO(payload)))
    assert len(tables) >= 6
    observed = set()
    for table in tables:
        assert len(table.columns) <= 5
        assert table.cell(0, 0).text == "Critério"
        for row in range(1, len(table.rows)):
            for col in range(1, len(table.columns)):
                observed.add(table.cell(row, col).text)
    assert observed == {f"Valor {fund}-{row}" for fund in range(7) for row in range(45)}


def test_documentary_notes_follow_exact_four_fund_segments_without_source_loss() -> None:
    records = [{"cnpj": f"{index:014d}", "name": f"Razão social {index}", "short_name": f"Fundo {index}"} for index in range(1, 9)]
    manifest = replace(_manifest(), funds=tuple(records))
    frame = pd.DataFrame({"Critério": ["Alocação"]})
    sources = []
    for fund in records:
        frame[f"{fund['short_name']} · {fund['cnpj']}"] = [f"Piso específico {fund['cnpj']}"]
        sources.extend((f"CNPJ {fund['cnpj']} · Regulamento · cláusula 4.1 · https://example.org/{fund['cnpj']}",
                        f"CNPJ {fund['cnpj']} · Excerto integral exclusivo do fundo {fund['cnpj']}"))
    common = "Fonte comum: definição do perímetro na Resolução CVM 175."
    page = DocumentComparisonPage("Comparativo", frame, sources=tuple([*sources, common]), preserve_typed_statuses=True)
    underlying = "41970012000126"
    link = f"Vínculo: Fundo 1 · CNPJ {records[0]['cnpj']} → CNPJ {underlying} · posição auditada"
    lookthrough = DocumentComparisonPage("Fundo 1 · classe investida", pd.DataFrame({"Critério": ["Natureza"], f"Mercado Crédito II · {underlying}": ["CCBs de crédito pessoal"]}), sources=(link, f"CNPJ {underlying} · Regulamento investido · cláusula 5.1"))
    presentation = Presentation(BytesIO(build_document_comparison_pptx_bytes(manifest, [page, lookthrough], portfolio_mode=True)))
    assert len(presentation.slides) == 3
    seen = set()
    for slide in list(presentation.slides)[:2]:
        table = next(shape.table for shape in slide.shapes if shape.has_table)
        headers = [table.cell(0, index).text.replace("\n", " ") for index in range(1, len(table.columns))]
        visible = {fund["cnpj"] for fund in records if any(fund["cnpj"] in label for label in headers)}
        assert len(visible) == 4
        notes = slide.notes_slide.notes_text_frame.text
        assert common in notes
        for fund in records:
            cnpj = fund["cnpj"]
            if cnpj in visible:
                seen.add(cnpj)
                assert all(source in notes for source in sources if source.startswith(f"CNPJ {cnpj} ·"))
                assert fund["name"] in notes
                assert f"Piso específico {cnpj}" in " ".join(table.cell(1, column).text.replace("\n", " ") for column in range(1, len(table.columns)))
            else:
                assert cnpj not in notes
                assert fund["name"] not in notes
    assert seen == {fund["cnpj"] for fund in records}
    own_notes = presentation.slides[2].notes_slide.notes_text_frame.text
    assert link in own_notes and f"CNPJ {underlying} · Regulamento investido" in own_notes
    assert underlying in own_notes
    assert records[-1]["cnpj"] not in own_notes


def test_ambiguous_legacy_columns_keep_unassigned_references():
    page = DocumentComparisonPage("Legado", pd.DataFrame({"Critério": ["Limite"], "Alias sem cadastro": ["50%"]}),
                                  sources=("CNPJ 57532556000146 · referência sem correspondência de coluna", "Fonte comum sem CNPJ"))
    presentation = Presentation(BytesIO(build_document_comparison_pptx_bytes(_manifest(), [page], portfolio_mode=True)))
    notes = presentation.slides[0].notes_slide.notes_text_frame.text
    assert all(source in notes for source in page.sources)


def test_source_notes_follow_visible_criterion_rows_and_their_continuations():
    cnpj = "57532556000146"
    first = f"CNPJ {cnpj} · Natureza · Excerto integral da cláusula de natureza"
    second = f"CNPJ {cnpj} · Subordinação · Excerto integral da cláusula de subordinação"
    common = "Fonte comum sem identificação de critério"
    untyped = f"CNPJ {cnpj} · Regulamento consolidado sem rótulo de critério · cláusula 2.1"
    relation = "Vínculo: origem CNPJ 12345678000199 → CNPJ 57532556000146 · fonte histórica"
    frame = pd.DataFrame({"Critério": ["Natureza", "Subordinação"], f"FIDC Auto I · {cnpj}": ["origem do crédito " * 650, "proteção por subordinação " * 650]})
    page = DocumentComparisonPage("Regras", frame, sources=(first, second, common, untyped, relation), preserve_typed_statuses=True)
    presentation = Presentation(BytesIO(build_document_comparison_pptx_bytes(_manifest(), [page], portfolio_mode=True)))
    assert len(presentation.slides) > 3
    seen = set()
    continuation_seen = False
    for slide in presentation.slides:
        table = next(shape.table for shape in slide.shapes if shape.has_table)
        labels = [table.cell(row, 0).text.replace("\n", " ") for row in range(1, len(table.rows))]
        visible = {label.removesuffix(" (continuação)") for label in labels}
        notes = slide.notes_slide.notes_text_frame.text
        if "Natureza" in visible:
            assert first in notes
            seen.add(first)
        else:
            assert first not in notes
        if "Subordinação" in visible:
            assert second in notes
            seen.add(second)
        else:
            assert second not in notes
        assert all(reference in notes for reference in (common, untyped, relation))
        continuation_seen |= any("(continuação)" in label for label in labels)
    assert seen == {first, second}
    assert continuation_seen


def test_file_batches_keep_global_order_native_cells_notes_and_footers():
    records = [{"cnpj": f"{index:014d}", "name": f"Fundo legal {index}", "short_name": f"Fundo {index}"} for index in range(1, 9)]
    manifest = replace(_manifest(), funds=tuple(records))
    frame = pd.DataFrame({"Critério": ["Natureza"]})
    sources = []
    for fund in records:
        frame[f"{fund['short_name']} · {fund['cnpj']}"] = [f"Crédito do fundo {fund['cnpj']}"]
        sources.append(f"CNPJ {fund['cnpj']} · Natureza · Documento completo {fund['cnpj']} · cláusula 1.1")
    pages = [DocumentComparisonPage("Comparação", frame, sources=tuple(sources), preserve_typed_statuses=True),
             DocumentComparisonPage("Classe investida", pd.DataFrame({"Critério": ["Lastro"], "MCII · 41970012000126": ["CCBs"]}), sources=("Vínculo: origem documentada → CNPJ41970012000126", "CNPJ 41970012000126 · Lastro · regulamento específico"))]
    expected = Presentation(BytesIO(build_document_comparison_pptx_bytes(manifest, pages, portfolio_mode=True)))
    with patch.object(documentary_export, "_DOCUMENT_SLIDE_BATCH_SIZE", 2):
        actual = Presentation(BytesIO(build_document_comparison_pptx_bytes(manifest, pages, portfolio_mode=True)))
    assert len(actual.slides) == len(expected.slides) == 3
    for index, (before, after) in enumerate(zip(expected.slides, actual.slides), start=1):
        before_text = [shape.text for shape in before.shapes if shape.has_text_frame]
        after_text = [shape.text for shape in after.shapes if shape.has_text_frame]
        assert after_text == before_text
        assert f"{index}/3" in after_text
        before_table = next(shape.table for shape in before.shapes if shape.has_table)
        after_table = next(shape.table for shape in after.shapes if shape.has_table)
        assert [[cell.text for cell in row.cells] for row in after_table.rows] == [[cell.text for cell in row.cells] for row in before_table.rows]
        assert after.notes_slide.notes_text_frame.text == before.notes_slide.notes_text_frame.text


def test_document_comparison_retains_long_payment_schedule_without_overflow() -> None:
    schedule = "\n".join(f"10/{month:02d}/2027: pagamento contratual {month} conforme waterfall" for month in range(1, 13))
    schedule += "\n" + " ".join(f"cláusula{i}" for i in range(200))
    page = DocumentComparisonPage("Calendário", pd.DataFrame({"Critério": ["Amortização"], "Fundo A": [schedule]}))
    presentation = Presentation(BytesIO(build_document_comparison_pptx_bytes(_manifest(), [page])))
    texts = "\n".join(table.cell(row, 1).text for table in _native_tables(presentation) for row in range(1, len(table.rows)))
    assert "10/12/2027" in texts
    assert all(f"cláusula{i}" in texts for i in range(200))
    assert "..." not in texts and "…" not in texts
    assert len(presentation.slides) > 1
    for slide in presentation.slides:
        for shape in slide.shapes:
            assert shape.top + shape.height <= presentation.slide_height
            assert shape.left + shape.width <= presentation.slide_width


def test_document_comparison_missing_is_explicit_and_zero_remains_zero() -> None:
    page = DocumentComparisonPage("Lacunas", pd.DataFrame({"Critério": ["Taxa", "Quantidade"], "Fundo A": [None, 0]}, dtype=object))
    table = _native_tables(Presentation(BytesIO(build_document_comparison_pptx_bytes(_manifest(), [page]))))[0]
    assert table.cell(1, 1).text == "-"
    assert table.cell(2, 1).text == "0"
    with pytest.raises(ValueError, match="Não há tabelas"):
        build_document_comparison_pptx_bytes(_manifest(), [])


def test_merge_preserves_documentary_source_notes_and_office_roundtrip() -> None:
    first = build_document_comparison_pptx_bytes(_manifest(), [_page()])
    second_page = replace(_page(), title="Reservas", sources=("Regulamento ID CVM 202, página 30, cláusula 11",))
    second = build_document_comparison_pptx_bytes(_manifest(), [second_page])
    merged = merge_pptx_bytes(_blank_deck("IME"), first, second)
    presentation = Presentation(BytesIO(merged))
    assert len(presentation.slides) == 3
    assert _page().sources[0] in presentation.slides[1].notes_slide.notes_text_frame.text
    assert second_page.sources[0] in presentation.slides[2].notes_slide.notes_text_frame.text
    with ZipFile(BytesIO(merged)) as archive:
        assert "notesMasterIdLst" in archive.read("ppt/presentation.xml").decode()
        assert "notesSlide" in archive.read("ppt/slides/_rels/slide2.xml.rels").decode()
    saved = BytesIO()
    presentation.save(saved)
    reopened = Presentation(BytesIO(saved.getvalue()))
    assert _page().sources[0] in reopened.slides[1].notes_slide.notes_text_frame.text
    assert second_page.sources[0] in reopened.slides[2].notes_slide.notes_text_frame.text


def _portfolio() -> PortfolioRecord:
    return PortfolioRecord(
        id="carteira-auto", name="FIDC AUTO BV",
        funds=(PortfolioFund(cnpj="57532556000146", display_name="FIDC Auto I"),),
        created_at="2026-10-07", updated_at="2026-10-07",
    )


def test_documentary_export_selects_exact_current_basket_before_newer_fallback() -> None:
    portfolio = _portfolio()
    # Force the legacy fallback even if this CNPJ now has an approved facts file.
    signature = portfolio_basket_signature(portfolio.funds)
    exact = replace(_manifest(), portfolio_signature=signature)
    fallback = replace(exact, portfolio_id="outra-carteira", generated_at="2026-10-08")
    stale = replace(exact, portfolio_signature="99999999000199", generated_at="2026-10-09")
    with (
        patch("services.documentary_facts.portfolio_ready", return_value=False),
        patch("services.deep_dive_store.list_deep_dives", return_value=[stale, fallback, exact]),
        patch("services.document_curation_comparison.build_document_comparison_pages", return_value=[_page()]) as load,
    ):
        payload = portfolio_page._build_documentary_portfolio_deck(portfolio)
    load.assert_called_once_with(exact)
    assert _native_tables(Presentation(BytesIO(payload)))[0].cell(1, 1).text == "≤ 80%"
    with patch("services.documentary_facts.portfolio_ready", return_value=False), patch("services.deep_dive_store.list_deep_dives", return_value=[stale]):
        assert portfolio_page._build_documentary_portfolio_deck(portfolio) is None


def test_prepared_portfolio_download_contains_comparison_and_documentary_notes() -> None:
    portfolio = _portfolio()
    cnpj = portfolio.funds[0].cnpj
    outputs = SimpleNamespace(fund_monthly={cnpj: SimpleNamespace()})
    analysis = portfolio_page.PortfolioAnalysisData(
        scopes=(portfolio_page.PortfolioAnalysisScope(value=cnpj, label="FIDC A", kind="fund", cnpj=cnpj, dashboard=SimpleNamespace()),),
        aggregate_bundle=None, outputs=outputs, monitor_outputs=SimpleNamespace(),
        research_outputs=SimpleNamespace(), verification_report=None,
        dashboard_errors={}, load_errors={},
    )
    manifest = replace(_manifest(), portfolio_signature=portfolio_basket_signature(portfolio.funds))
    with (
        patch("services.documentary_facts.portfolio_ready", return_value=False),
        patch("tabs.portfolio_page.credit_tab.resolve_fund_return_export_inputs", return_value=({}, {})),
        patch("services.somatorio_fidcs_ppt_export.build_somatorio_fidcs_pptx_bytes") as legacy,
        patch("services.fidc_analytical_slide.build_slide_data", return_value=()),
        patch("services.deep_dive_store.list_deep_dives", return_value=[manifest]),
        patch("services.document_curation_comparison.build_document_comparison_pages", return_value=[_page()]),
    ):
        prepared = portfolio_page._prepare_complete_portfolio_pptx(
            analysis=analysis, selected_portfolio=portfolio,
            period=SimpleNamespace(label="09/2026"),
        )
    assert prepared.warnings == ()
    legacy.assert_not_called()
    presentation = Presentation(BytesIO(prepared.data))
    assert len(presentation.slides) >= 2  # the references share the documentary slide
    rows=[[cell.text for cell in row.cells] for table in _native_tables(presentation) for row in table.rows]
    assert any('LTV individual' in row and '≤ 80%' in row for row in rows)
    assert any('Índice de perdas 90' in row and '≤ 5%' in row for row in rows)
    notes='\n'.join(slide.notes_slide.notes_text_frame.text for slide in presentation.slides if slide.has_notes_slide)
    assert _page().sources[0] in notes
    assert cnpj in notes
