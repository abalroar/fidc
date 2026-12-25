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
