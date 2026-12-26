"""Version of the regulation behind each reading, and the file a person fills in to update it."""
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from services.regulation_versions import newest_regulation, regulation_status

ROOT = Path(__file__).resolve().parents[1]
FACTS = {"documents": {"D1": {"document_id": "100", "kind": "Regulamento", "date": "01/10/2025"},
                       "D2": {"document_id": "900", "kind": "Ata", "date": "01/02/2026"}}}


def _listed(number, date="2026-08-07"):
    return {"checked": "2026-12-24", "funds": {"12345678000190": {"id": number, "date": date, "delivered": date}}}


def test_newer_regulation_is_told_from_the_one_that_was_read():
    status = regulation_status("12.345.678/0001-90", facts=FACTS, versions=_listed(200))
    # The minutes have a higher number than the regulation: they do not count.
    assert status.newer and status.read == "2025-10-01"
    assert status.sentence() == "Versão lida de 01/10/2025. Há outra, publicada em 07/08/2026, ainda não incorporada"
    assert regulation_status("12345678000190", facts=FACTS, versions=_listed(100, "2025-10-01")).sentence() == \
        "Versão lida de 01/10/2025, a mais recente no Fundos.NET"


def test_fund_without_reading_or_listing():
    assert regulation_status("12345678000190", facts=None, versions=_listed(200)).sentence() == \
        "Sem leitura revisada. O mais recente no Fundos.NET foi publicado em 07/08/2026"
    assert regulation_status("12345678000190", facts=None, versions={}).sentence() == ""


def test_date_of_the_query_is_the_one_of_the_fund():
    versions = _listed(200)
    assert regulation_status("12345678000190", facts=FACTS, versions=versions).checked == "2026-12-24"
    versions["funds"]["12345678000190"]["checked"] = "2027-01-05"  # queried alone, later
    assert regulation_status("12345678000190", facts=FACTS, versions=versions).checked == "2027-01-05"


def test_newest_regulation_ignores_cancelled_documents():
    documents = [SimpleNamespace(id=1, is_active=True, data_referencia_dt="2025-01-02", data_entrega_dt="2025-01-03"),
                 SimpleNamespace(id=9, is_active=False, data_referencia_dt="2026-01-02", data_entrega_dt="2026-01-03")]
    assert newest_regulation(documents) == {"id": 1, "date": "2025-01-02", "delivered": "2025-01-03"}
    assert newest_regulation(documents[1:]) is None


@pytest.fixture
def tool():
    spec = importlib.util.spec_from_file_location("documentary_facts_tool", ROOT / "scripts" / "documentary_facts_tool.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_template_has_one_line_per_question_and_blank_lines_are_unanswered(tool, tmp_path):
    cnpj = "12345678000190"
    (tmp_path / f"{cnpj}.json").write_text(json.dumps({"cnpj": cnpj, "labels": {"100": "D1"}, "modules": [],
                                                       "candidates": {"c7": {"row": "sub_senior", "document_id": "100", "left": 0, "right": 1, "start": 0}}}))
    template = tool.build_template(cnpj, tmp_path)
    lines = template.splitlines()
    assert "sub_senior:" in lines and "# Trechos no dossiê: c7" in lines and "D1 = id 100" in template
    parsed = tool._parse_facts(template)
    assert parsed["rows"] == {} and parsed["type"] == "" and parsed["leitura"] == ""
    filled = tool._parse_facts(template.replace("\nsub_senior:", "\nsub_senior: 40% do PL | c7"))
    assert filled["rows"]["sub_senior"]["display"] == "40% do PL" and filled["rows"]["sub_senior"]["evidence"] == ["c7"]


def test_missing_documents_say_the_command_that_downloads_them(tool, monkeypatch):
    monkeypatch.setattr(tool, "current_documents", lambda cnpj: ([], []))
    assert "refresh_documentary_corpus.py --only-cnpj 12345678000190 --network" in tool.missing_documents("12.345.678/0001-90")
    monkeypatch.setattr(tool, "current_documents", lambda cnpj: ([object()], []))
    assert tool.missing_documents("12345678000190") == ""


def test_late_delivery_of_an_older_document_is_not_the_most_recent_regulation():
    documents = [SimpleNamespace(id=90, is_active=True, data_referencia_dt="2026-01-15", data_entrega_dt="2026-01-16"),
                 SimpleNamespace(id=99, is_active=True, data_referencia_dt="2025-10-06", data_entrega_dt="2026-01-28")]
    assert newest_regulation(documents)["id"] == 90
    assert regulation_status("12345678000190", facts=FACTS, versions=_listed(90)).newer


def _highlights():
    return {"schema": 1, "reviewed_at": "2026-10-01", "funds": {"12345678000190": {
        **_listed(200)["funds"]["12345678000190"], "sha256": "a" * 64, "facts": [
            {"field": "Recebíveis", "text": "CCBs.", "evidence": [
                {"anchor": "cédulas", "page": 13}, {"anchor": "CCB", "page": 12}]}]}}}


def test_updated_summary_preserves_scope_and_separate_previous_matrix_date():
    status = regulation_status("12345678000190", facts=FACTS, versions=_listed(200), highlights=_highlights())
    assert status.newer and status.current and not status.matched and status.historical
    assert status.highlights[0].citation == "p. 12, 13"
    assert "matriz detalhada" in status.sentence() and "01/10/2025" in status.sentence()
    assert "07/08/2026" in status.sentence() and "ainda não" not in status.sentence()
    assert status.url.endswith("id=200")


@pytest.mark.parametrize("field,value", [
    ("date", "2026-08-08"), ("id", 199), ("delivered", "2026-08-09"), ("sha256", "bad"),
    ("facts", [{}]), ("facts", [{"field": "Prazo", "text": "x", "evidence": [{"anchor": "a", "page": 0}]}]),
])
def test_review_never_follows_another_document_or_accepts_missing_sources(field, value):
    data = _highlights()
    data["funds"]["12345678000190"][field] = value
    status = regulation_status("12345678000190", facts=None, versions=_listed(200), highlights=data)
    assert not status.current and not status.highlights


def test_identity_and_approval_are_required_before_using_a_detailed_reading():
    listed = _listed(100, "2025-10-01")
    for facts in (dict(FACTS, validation={"approved": False}), dict(FACTS, cnpj="99999999000110")):
        assert not regulation_status("12345678000190", facts=facts, versions=listed).current
    assert not regulation_status("12345678000190x", facts=FACTS, versions=listed).current
    assert not regulation_status("12345678000190", facts=FACTS, versions=_listed(100, "2025-10-02")).current


def test_offline_document_check_compares_original_file_and_physical_pages(monkeypatch, tmp_path):
    import hashlib
    from scripts import check_regulation_versions as check

    key = "12345678000190"
    payload = b"local test file"
    (tmp_path / (key + ".pdf")).write_bytes(payload)
    highlights = _highlights()
    with pytest.raises(ValueError, match="difere"):
        check.check_evidence(key, tmp_path, _listed(200), highlights)
    highlights["funds"][key]["sha256"] = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(check.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout=("\f" * 11 + "CCB\fCÉDU-LAS").encode()))
    check.check_evidence(key, tmp_path, _listed(200), highlights)
    highlights["funds"][key]["facts"][0]["evidence"][0]["page"] = 11
    with pytest.raises(ValueError, match="página 11"):
        check.check_evidence(key, tmp_path, _listed(200), highlights)


def test_side_by_side_comparison_uses_the_same_clauses_and_preserves_prior_approval(monkeypatch):
    from dataclasses import replace
    import services.regulation_versions as versions
    briefs = _highlights()
    cnpj = "12345678000190"
    entry = briefs["funds"][cnpj]
    entry["facts"].append({**entry["facts"][0], "field": "Prazo", "text": "Cinco dias úteis."})
    monkeypatch.setattr(versions, "load_versions", lambda *args: briefs)
    current = regulation_status(cnpj, facts=None, versions=_listed(200), highlights=briefs)
    approved = replace(current, matched=True, highlights=())
    peer = replace(current, cnpj="98765432000100")
    rows = versions.comparable_terms((approved, peer), {cnpj: "I", peer.cnpj: "II"})
    assert rows[2]["Parâmetro"] == "Prazo" and "Cinco dias úteis" in rows[2]["I"]
    assert versions.comparison_notice((approved, peer)) == "Comparação restrita a " + rows[1]["Parâmetro"].lower() + " e prazo."
    assert not versions.comparison_notice((approved, replace(peer, highlights=peer.highlights[1:])))
    assert not approved.highlights and approved.matched
    assert not versions.comparable_terms((replace(approved, latest_id=201), peer), {})
    assert not versions.comparable_terms((approved, replace(peer, highlights=peer.highlights[1:])), {})
    assert not versions.comparable_terms((approved, approved), {})


def _document(number, category="Regulamento", date="2026-08-07", kind="", active=True):
    return SimpleNamespace(id=number, categoria=category, tipo=kind, is_active=active,
                           data_referencia_dt=date, data_entrega_dt=date)


def test_fund_filing_requires_explicit_class_link_and_no_later_class_annex():
    from scripts.check_regulation_versions import lookup_regulation

    cnpj, parent = "12345678000190", "12345678000100"
    files = {cnpj: [_document(102, "Anexo ao Regulamento", "2026-05-01")], parent: [_document(200)]}
    client = SimpleNamespace(listar_documentos=lambda key, **kwargs: files[key])
    briefs = _highlights()
    entry = briefs["funds"][cnpj]
    entry.update(source_cnpj=parent, section="Anexo I", scope_note="Classe A")
    versions = _listed(200)
    assert not regulation_status(cnpj, facts=None, versions=versions, highlights=briefs).current
    listed = lookup_regulation(client, cnpj, entry)
    assert listed["id"] == 200 and listed["source_cnpj"] == parent
    versions["funds"][cnpj] = listed
    status = regulation_status(cnpj, facts=None, versions=versions, highlights=briefs)
    assert status.current and "Anexo I" in status.document and status.sentence() == "Classe A"
    files[cnpj].append(_document(300, "Anexo ao Regulamento", "2026-09-01"))
    assert lookup_regulation(client, cnpj, entry) is None
    files[cnpj].append(_document(301, date="2026-10-01"))
    assert lookup_regulation(client, cnpj, entry)["id"] == 301
    with pytest.raises(ValueError):
        lookup_regulation(client, cnpj, {"source_cnpj": cnpj})


def test_only_the_reviewed_consolidation_is_eligible_not_all_supplements_or_later_amendments():
    from scripts.check_regulation_versions import lookup_regulation

    key = "12345678000190"
    kind = "Instrumento Particular de Alteração do Regulamento"
    documents = [_document(200, "Atos", kind=kind), _document(209, "Atos", kind=kind, active=False)]
    client = SimpleNamespace(listar_documentos=lambda *args, **kwargs: documents)
    briefs = _highlights()
    entry = briefs["funds"][key]
    entry.update(instrument=True, section="Anexo A", scope_note="Histórico")
    listed = lookup_regulation(client, key, entry)
    matrix = {"documents": {"D1": {"document_id": "200", "kind": kind, "date": "07/08/2026"}}}
    status = regulation_status(key, facts=matrix, versions={"funds": {key: listed}}, highlights=briefs)
    assert status.highlights and not status.matched and status.historical
    assert "Anexo A" in status.document
    documents.append(_document(220, "Atos", "2026-09-01", kind))
    assert lookup_regulation(client, key, entry) is None
