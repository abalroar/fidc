"""Which regulation each documentary reading used, and whether Fundos.NET has a newer one.

The reading itself is a reviewed file (``data/documentary_facts``). This module
only compares document numbers and dates: ``scripts/check_regulation_versions.py``
queries the public listing and writes ``data/regulation_versions.json``; the
export reads that file, so preparing a deck never waits for the network.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date as calendar_date
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any, Iterable, Mapping

ROOT = Path(__file__).resolve().parents[1]
VERSIONS_PATH = ROOT / "data" / "regulation_versions.json"
HIGHLIGHTS_PATH = ROOT / "data" / "regulation_highlights.json"


def _digits(value: object) -> str:
    digits = re.sub(r"[./\s-]", "", str(value or ""))
    return digits if re.fullmatch(r"[0-9]{14}", digits) else ""


def _iso(value: object) -> str:
    """aaaa-mm-dd from dd/mm/aaaa or an ISO timestamp; "" when absent."""
    text = str(value or "").strip()[:10]
    if len(text) == 10 and text[2] == "/" and text[5] == "/":
        text = f"{text[6:]}-{text[3:5]}-{text[:2]}"
    try:
        return calendar_date.fromisoformat(text).isoformat() if len(text) == 10 else ""
    except ValueError:
        return ""


def _br(iso: str) -> str:
    return f"{iso[8:]}/{iso[5:7]}/{iso[:4]}" if iso else ""


@dataclass(frozen=True)
class RegulationFact:
    field: str
    text: str
    pages: tuple[int, ...]

    @property
    def citation(self) -> str:
        return "p. " + ", ".join(map(str, self.pages))


@dataclass(frozen=True)
class RegulationStatus:
    cnpj: str
    read: str = ""       # date of the regulation that was read
    latest: str = ""     # date of the latest one published
    delivered: str = ""  # date it was filed at Fundos.NET
    newer: bool = False  # published after the one that was read
    checked: str = ""    # date of the query
    latest_id: int = 0
    matched: bool = False
    highlights: tuple[RegulationFact, ...] = ()
    reviewed_at: str = ""
    read_title: str = ""
    read_id: int = 0
    section: str = ""
    scope_note: str = ""

    @property
    def document(self) -> str:
        suffix = f" · {self.section}" if self.section else ""
        return f"ID {self.latest_id} · {_br(self.latest) or self.latest_label}{suffix}" if self.latest_id else ""

    @property
    def url(self) -> str:
        return f"https://fnet.bmfbovespa.com.br/fnet/publico/visualizarDocumento?id={self.latest_id}" if self.latest_id else ""

    @property
    def current(self) -> bool:
        return self.matched or bool(self.highlights)

    @property
    def historical(self) -> bool:
        return bool(self.read) and not self.matched

    @property
    def latest_label(self) -> str:
        return _br(self.delivered or self.latest)

    @property
    def checked_label(self) -> str:
        return _br(self.checked)

    def sentence(self) -> str:
        """Describe the latest comparison, or return an empty string."""
        if self.highlights and self.scope_note:
            return self.scope_note
        if self.highlights:
            comparison = f". A matriz detalhada usa o documento de {_br(self.read)}" if self.historical else ""
            return f"Leitura dos principais parâmetros do regulamento de {_br(self.latest)}, entregue em {self.latest_label}{comparison}"
        if self.read and self.newer:
            return f"Versão lida de {_br(self.read)}. Há outra, publicada em {self.latest_label}, ainda não incorporada"
        if self.read:
            text = f"Versão lida de {_br(self.read)}"
            if self.matched:
                return text + ", a mais recente no Fundos.NET"
            if self.read_title and self.read_title.casefold() != "regulamento":
                text = f"{self.read_title} de {_br(self.read)}" + (f" (ID {self.read_id})" if self.read_id else "")
            return text + ". A consulta não confirmou a mesma versão na categoria Regulamento"
        return f"Sem leitura revisada. O mais recente no Fundos.NET foi publicado em {self.latest_label}" if self.latest_label else ""


def _review_facts(highlights: dict[str, Any], cnpj: str, listed: dict[str, Any]) -> tuple[RegulationFact, ...]:
    """Fail closed on an obsolete document, malformed review or incorrect date."""
    if highlights.get("schema") != 1 or not listed.get("id") or not _iso(highlights.get("reviewed_at")):
        return ()
    try:
        entry = highlights["funds"][cnpj]
        if any(not entry[k] or entry[k] != listed[k] for k in ("id", "date", "delivered")):
            return ()
        if any(entry.get(k) != listed.get(k) for k in ("source_cnpj", "instrument")):
            return ()
        if "source_cnpj" in entry and (_digits(entry["source_cnpj"]) in {"", cnpj} or "instrument" in entry):
            return ()
        if "instrument" in entry and entry["instrument"] is not True:
            return ()
        if ("source_cnpj" in entry or "instrument" in entry) and not (entry.get("section") and entry.get("scope_note")):
            return ()
        if not re.fullmatch("[a-f0-9]{64}", entry["sha256"]):
            return ()
        facts = []
        for row in entry["facts"]:
            label, text = row["field"].strip(), row["text"].strip()
            if not label or not text or not row["evidence"] or any(f.field == label for f in facts):
                return ()
            pages = set()
            for item in row["evidence"]:
                page = item["page"]
                if type(page) is not int or page < 1 or not item["anchor"].strip():
                    return ()
                pages.add(page)
            facts.append(RegulationFact(label, text, tuple(sorted(pages))))
        return tuple(facts)
    except (AttributeError, KeyError, TypeError, ValueError):
        return ()


def newest_regulation(documents: Iterable[Any]) -> dict[str, Any] | None:
    """Latest active filing in this category. Delivery alone does not establish legal effect."""
    active = [document for document in documents if document.is_active]
    if not active:
        return None
    # Later deliveries can be re-filings of a previous regulation.
    document = max(active, key=lambda item: (
        _iso(item.data_referencia_dt), _iso(item.data_entrega_dt), int(item.id)
    ))
    return {"id": int(document.id), "date": _iso(document.data_referencia_dt), "delivered": _iso(document.data_entrega_dt)}


@lru_cache(maxsize=2)
def _versions(path: str, signature: int) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def load_versions(path: Path = VERSIONS_PATH) -> dict[str, Any]:
    try:
        return _versions(str(path), path.stat().st_mtime_ns)
    except OSError:
        return {}


def regulation_status(cnpj: object, *, facts: dict[str, Any] | None, versions: dict[str, Any],
                      highlights: dict[str, Any] | None = None) -> RegulationStatus:
    """Compare the regulations cited by the reading with the listed one."""
    key = _digits(cnpj)
    if not key:
        return RegulationStatus("")
    catalog = versions.get("funds")
    listed = catalog.get(key) if isinstance(catalog, dict) else None
    if not isinstance(listed, dict) or not str(listed.get("id", "")).isdigit() or not _iso(listed.get("date")):
        listed = {}
    latest = int(listed.get("id") or 0)
    latest_date = _iso(listed.get("date"))
    facts = facts or {}
    if (facts.get("cnpj") and _digits(facts["cnpj"]) != key) or (
        "validation" in facts and (facts["validation"] or {}).get("approved") is not True
    ):
        facts = {}
    read = [d for d in (facts.get("documents") or {}).values()
            if isinstance(d, dict) and "regulamento" in f"{d.get('kind', '')} {d.get('title', '')}".casefold()]
    # An instrument can also contain superseded quota supplements. Only the
    # reviewed clauses of its consolidated text have been checked here.
    matching = [d for d in read if latest and not listed.get("instrument") and str(d.get("document_id")) == str(latest)
                and _iso(d.get("date")) == latest_date]
    document = max(matching or read, key=lambda d: _iso(d.get("date")), default={})
    date = _iso(document.get("date"))
    read_id = int(document["document_id"]) if str(document.get("document_id", "")).isdigit() else 0
    highlights = highlights or {}
    reviewed = _review_facts(highlights, key, listed) if not matching else ()
    detail = highlights["funds"][key] if reviewed else {}
    return RegulationStatus(
        cnpj=key, read=date, latest=latest_date, delivered=_iso(listed.get("delivered")),
        newer=bool(date and latest and (latest_date, latest) > (date, read_id)),
        checked=_iso(listed.get("checked", versions.get("checked"))),
        latest_id=latest, matched=bool(matching), highlights=reviewed,
        reviewed_at=_iso(highlights.get("reviewed_at")) if reviewed else "",
        read_title=str(document.get("title") or ""), read_id=read_id,
        section=str(detail.get("section") or ""), scope_note=str(detail.get("scope_note") or ""),
    )


def portfolio_regulation_status(funds: Iterable[Any]) -> tuple[RegulationStatus, ...]:
    from services.documentary_facts import load_facts

    versions = load_versions()
    highlights = load_versions(HIGHLIGHTS_PATH)
    return tuple(regulation_status(fund.cnpj, facts=load_facts(fund.cnpj), versions=versions, highlights=highlights)
                 for fund in funds)


def comparable_terms(readings: Iterable[RegulationStatus], names: Mapping[str, str]) -> list[dict[str, str]]:
    """Align only complete, current sets of the very same reviewed clauses.

    A brief for an already approved document may supplement that matrix in
    a comparison. It cannot replace the individual approved reading.
    """
    funds = tuple(readings)
    if not 2 <= len(funds) <= 3 or len({s.cnpj for s in funds}) != len(funds):
        return []
    columns, clauses = [], []
    for item in funds:
        if not item.current:
            return []
        facts = item.highlights
        if item.matched:
            listed = {"id": item.latest_id, "date": item.latest, "delivered": item.delivered}
            facts = _review_facts(load_versions(HIGHLIGHTS_PATH), item.cnpj, listed)
        if len(facts) < 2:
            return []
        by_field = {f.field: f for f in facts}
        if clauses and by_field.keys() != clauses[0].keys():
            return []  # do not drop a criterion to make a comparison fit
        clauses.append(by_field)
        label = names.get(item.cnpj) or item.cnpj
        columns.append(label if label not in columns and label != "Parâmetro" else f"{label} · {item.cnpj}")
    rows = [{"Parâmetro": "Regulamento", **{key: s.document for key, s in zip(columns, funds)}}]
    for field in clauses[0]:
        rows.append({"Parâmetro": field, **{key: f"{lookup[field].text.rstrip('.')} · {lookup[field].citation}"
                                           for key, lookup in zip(columns, clauses)}})
    return rows


def comparison_notice(readings: Iterable[RegulationStatus]) -> str:
    """Identify the shared fields without claiming a complete matrix."""
    rows = comparable_terms(readings, {})
    if not rows:
        return ""
    fields = [row["Parâmetro"].lower() for row in rows[1:]]
    return "Comparação restrita a " + ", ".join(fields[:-1]) + " e " + fields[-1] + "."
