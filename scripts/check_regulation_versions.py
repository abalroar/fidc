"""Compare the regulations already read with the latest ones at Fundos.NET.

Uses only the public document listing (no download, no language model):

    python scripts/check_regulation_versions.py            # registered portfolios
    python scripts/check_regulation_versions.py 08417544000165

Writes ``data/regulation_versions.json`` and prints the funds whose reading
should be refreshed (``docs/documentary_diligence.md``).
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
import unicodedata
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.documentary_facts import load_facts  # noqa: E402
from services.fundonet_client import REGULAMENTO_CATEGORIA_ID, FundosNetClient  # noqa: E402
from services.regulation_versions import HIGHLIGHTS_PATH, VERSIONS_PATH, load_versions, newest_regulation, regulation_status  # noqa: E402


def registered_funds(path: Path = ROOT / "portfolios.json") -> dict[str, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    portfolios = payload if isinstance(payload, list) else payload.get("portfolios", [])
    return {re.sub(r"[./\s-]", "", str(fund["cnpj"])): str(fund.get("name") or fund.get("display_name") or fund["cnpj"])
            for portfolio in portfolios for fund in portfolio.get("funds", ())}


def _clean_text(text: str) -> str:
    # Poppler may split hyphenated words or include soft hyphens.
    return re.sub("[^a-z0-9%]", "", unicodedata.normalize("NFD", text.lower()))


def check_evidence(cnpj: str, directory: Path, versions: dict, highlights: dict) -> None:
    """Offline editorial check only. The dashboard never reads PDFs or spawns a process."""
    review = regulation_status(cnpj, facts=None, versions=versions, highlights=highlights)
    if not review.highlights:
        raise ValueError("leitura ausente, inválida ou associada a outra versão")
    entry = highlights["funds"][cnpj]
    payload = (directory / f"{cnpj}.pdf").read_bytes()
    if hashlib.sha256(payload).hexdigest() != entry["sha256"]:
        raise ValueError("o arquivo difere do original da leitura")
    result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", "-", "-"],
                            input=payload, capture_output=True, check=True, timeout=60)
    pages = [_clean_text(page) for page in result.stdout.decode("utf-8").split("\f")]
    for fact in entry["facts"]:
        for item in fact["evidence"]:
            page, anchor = item["page"], _clean_text(item["anchor"])
            if page > len(pages) or not anchor or anchor not in pages[page - 1]:
                raise ValueError(f"{fact['field']} sem trecho na página {page}")


def lookup_regulation(client: FundosNetClient, cnpj: str, reading: dict) -> dict | None:
    """Use a reviewed fund/class link or consolidation, never a similarity of names."""
    def regulations(key):
        # Do not filter by fund type. Some classes retained their CNPJ as FIAGROs.
        return client.listar_documentos(key, tipo_fundo="", categoria_id=REGULAMENTO_CATEGORIA_ID)

    parent = reading.get("source_cnpj")
    instrument = reading.get("instrument")
    if not parent and not instrument:
        return newest_regulation(regulations(cnpj))

    # A new class filing can supersede the text filed by its umbrella fund.
    documents = client.listar_documentos(cnpj, tipo_fundo="")
    direct = [d for d in documents if d.categoria == "Regulamento"]
    attachments = [d for d in documents if d.categoria == "Anexo ao Regulamento"]
    if parent:
        if not re.fullmatch(r"[0-9]{14}", parent) or parent == cnpj or instrument:
            raise ValueError("Vínculo entre classe e fundo inválido.")
        related = regulations(parent)
    else:
        related = [d for d in documents if d.tipo == "Instrumento Particular de Alteração do Regulamento"]
    latest = newest_regulation([*direct, *attachments, *related])
    if not latest or any(d.id == latest["id"] for d in direct):
        return latest
    if any(d.id == latest["id"] for d in attachments):
        return None  # a standalone annex needs a new whole-document check
    if parent:
        return {**latest, "source_cnpj": parent}
    # An amendment is usable only if its consolidation was actually read.
    if instrument is True and all(latest[k] == reading.get(k) for k in ("id", "date", "delivered")):
        return {**latest, "instrument": True}
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cnpj", nargs="*", help="only these funds (the others keep their last result)")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--verify-pdfs", type=Path, metavar="PASTA",
                        help="valida os PDFs locais <CNPJ>.pdf contra os destaques, sem rede nem gravação")
    args = parser.parse_args()
    names = registered_funds()
    wanted = ["".join(filter(str.isdigit, value)) for value in args.cnpj] or sorted(names)
    if any(not re.fullmatch(r"[0-9]{14}", cnpj) for cnpj in wanted) or any(re.search(r"[^0-9./\s-]", c) for c in args.cnpj):
        parser.error("Informe CNPJs numéricos de 14 dígitos.")
    if args.verify_pdfs:
        versions, highlights = load_versions(), load_versions(HIGHLIGHTS_PATH)
        identifiers = wanted if args.cnpj else list(highlights.get("funds", {}))
        failures = []
        for cnpj in identifiers:
            try:
                check_evidence(cnpj, args.verify_pdfs, versions, highlights)
            except (ValueError, OSError, subprocess.SubprocessError) as exc:
                failures.append(f"{cnpj} · {exc}")
        for failure in failures:
            print(failure, file=sys.stderr)
        print(f"Documentos conferidos: {len(identifiers) - len(failures)} de {len(identifiers)}")
        return 1 if failures or not identifiers else 0
    previous = json.loads(VERSIONS_PATH.read_text(encoding="utf-8")) if VERSIONS_PATH.exists() else {}
    funds, failures = dict(previous.get("funds", {})), []
    today, last_full = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat(), str(previous.get("checked") or "")

    highlights = load_versions(HIGHLIGHTS_PATH)

    def query(cnpj: str):
        try:
            reading = highlights.get("funds", {}).get(cnpj, {})
            return cnpj, lookup_regulation(FundosNetClient(), cnpj, reading), None
        except Exception as exc:  # noqa: BLE001 - one fund never stops the others
            return cnpj, None, f"{type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max(1, args.workers)) as pool:
        for cnpj, latest, error in pool.map(query, wanted):
            if error:
                failures.append(f"{names.get(cnpj, cnpj)}: {error}")
                if cnpj in funds:  # keeps its last result, with the date of that query
                    funds[cnpj] = {"checked": last_full, **funds[cnpj]}
            elif latest:
                funds[cnpj] = {**latest, "checked": today} if args.cnpj else latest
            else:
                funds.pop(cnpj, None)
    # The general date is the one of the last query of every fund.
    versions = {"checked": last_full if args.cnpj and last_full else today,
                "source": "Fundos.NET · regulamentos, vínculos entre fundo e classe e instrumentos com texto consolidado", "funds": dict(sorted(funds.items()))}
    with NamedTemporaryFile("w", dir=VERSIONS_PATH.parent, encoding="utf-8", delete=False) as out:
        temp = Path(out.name)
    try:
        temp.write_text(json.dumps(versions, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(temp, VERSIONS_PATH)
    finally:
        temp.unlink(missing_ok=True)
    status = {cnpj: regulation_status(cnpj, facts=load_facts(cnpj), versions=versions, highlights=highlights) for cnpj in wanted}
    for title, selected in (("Regulamento mais novo que a leitura", [c for c, s in status.items() if s.newer and not s.current]),
                            ("Sem leitura revisada", [c for c, s in status.items() if not s.read and not s.current]),
                            ("Leitura dos principais parâmetros", [c for c, s in status.items() if s.highlights]),
                            ("Versão não confirmada na categoria Regulamento", [c for c, s in status.items() if not s.latest_id])):
        print(f"{title}: {len(selected)}")
        for cnpj in selected:
            print(f"  {cnpj} · {names.get(cnpj, '')} · {status[cnpj].latest_label or 'sem regulamento público'}")
    for failure in failures:
        print(f"Falha na consulta · {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
