"""Which regulation each documentary reading used, and whether Fundos.NET has a newer one.

The reading itself is a reviewed file (``data/documentary_facts``). This module
only compares document numbers and dates: ``scripts/check_regulation_versions.py``
queries the public listing and writes ``data/regulation_versions.json``; the
export reads that file, so preparing a deck never waits for the network.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
from typing import Any, Iterable

ROOT = Path(__file__).resolve().parents[1]
VERSIONS_PATH = ROOT / "data" / "regulation_versions.json"


def _digits(value: object) -> str:
    return "".join(char for char in str(value or "") if char.isdigit())


def _iso(value: object) -> str:
    """aaaa-mm-dd from dd/mm/aaaa or an ISO timestamp; "" when absent."""
    text = str(value or "").strip()[:10]
    if len(text) == 10 and text[2] == "/" and text[5] == "/":
        return f"{text[6:]}-{text[3:5]}-{text[:2]}"
    return text if len(text) == 10 and text[4] == "-" else ""


def _br(iso: str) -> str:
    return f"{iso[8:]}/{iso[5:7]}/{iso[:4]}" if iso else ""


@dataclass(frozen=True)
class RegulationStatus:
    cnpj: str
    read: str = ""       # date of the regulation that was read
    latest: str = ""     # date of the latest one published
    delivered: str = ""  # date it was filed at Fundos.NET
    newer: bool = False  # published after the one that was read
    checked: str = ""    # date of the query

    @property
    def latest_label(self) -> str:
        return _br(self.delivered or self.latest)

    def sentence(self) -> str:
        """"" when neither the reading nor the listing has a regulation."""
        if self.read and self.newer:
            return f"Versão lida de {_br(self.read)}. Há outra, publicada em {self.latest_label}, ainda não incorporada"
        if self.read:
            return f"Versão lida de {_br(self.read)}" + (", a mais recente no Fundos.NET" if self.latest else "")
        return f"Sem leitura revisada. O mais recente no Fundos.NET foi publicado em {self.latest_label}" if self.latest_label else ""


def newest_regulation(documents: Iterable[Any]) -> dict[str, Any] | None:
    """The regulation in force among listed documents: active, latest number."""
    active = [document for document in documents if document.is_active]
    if not active:
        return None
    document = max(active, key=lambda item: int(item.id))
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


def regulation_status(cnpj: object, *, facts: dict[str, Any] | None, versions: dict[str, Any]) -> RegulationStatus:
    """Compare the regulations cited by the reading with the listed one."""
    key = _digits(cnpj)
    listed = (versions.get("funds") or {}).get(key) or {}
    read = [document for document in ((facts or {}).get("documents") or {}).values()
            if "regulamento" in f"{document.get('kind', '')} {document.get('title', '')}".casefold()]
    numbers = [int(document["document_id"]) for document in read if _digits(document.get("document_id"))]
    dates = [date for document in read if (date := _iso(document.get("date")))]
    latest = int(listed.get("id") or 0)
    return RegulationStatus(key, max(dates, default=""), str(listed.get("date") or ""), str(listed.get("delivered") or ""),
                            bool(numbers and latest > max(numbers)), str(listed.get("checked") or versions.get("checked") or ""))


def portfolio_regulation_status(funds: Iterable[Any]) -> tuple[RegulationStatus, ...]:
    from services.documentary_facts import load_facts

    versions = load_versions()
    return tuple(regulation_status(fund.cnpj, facts=load_facts(fund.cnpj), versions=versions) for fund in funds)
