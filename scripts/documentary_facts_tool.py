"""Reading workflow for documentary facts, one fund at a time.

  dossier <cnpj> [--work DIR]   print a compact reading dossier (legacy answers + candidate passages)
  template <cnpj> [--work DIR]   print a facts file to fill in: one line per question, with its passages
  update <cnpj> [--out FILE]     compare the published reading with a newer regulation: what is unchanged is
                                 carried over, what changed is listed and left blank in the facts file
  compile <cnpj> <facts.txt> [--work DIR] [--reader NAME]   validate a reader's facts file and write data/documentary_facts/<cnpj>.json

The dossier only locates passages. Every answer is written by the reader in the
facts file, citing candidate ids; ``compile`` checks that each number and name
in the answer appears in the cited passage before anything is published. No
step calls a language model: docs/incluir_regulamento.md has the walk-through.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.documentary_facts_catalog import MODULE_TYPES, ROW_BY_ID, ROWS, FUND_TYPES, row_applies  # noqa: E402
from services.documentary_facts_sources import (  # noqa: E402
    NOTICE_PAGES, Document, clause_at, current_documents, digits, documents, fold, legacy_answers, parse_legacy_source,
)
from services.documentary_facts_update import Tokens, new_runs, relocate  # noqa: E402
from services.documentary_facts_validation import check_answer, numbers_in  # noqa: E402

FACTS_DIR = ROOT / "data" / "documentary_facts"
DEFAULT_WORK = Path("/tmp/documentary_facts_work")

LONG_ROWS = {"eligibility": 1300, "eval_triggers": 1400, "liquidation": 1100, "amortization": 900, "reserve": 800, "pdd": 800}
SHORT_ROWS = {"administrator": 320, "manager": 320, "custodian": 320, "investors": 300, "duration": 360}
MODULE_SIGNALS = {
    "consignado": (r"consign|saque.aniversario|fgts", 3),
    "cartao": (r"unidades? de recebiveis|arranjos? de pagamento|recebiveis de cartao|subcredenciador|credenciador", 3),
    "agro": (r"agroneg|cedula de produto rural|\bcpr\b|fiagro", 5),
    "garantia_real": (r"alienacao fiduciaria de (veiculo|imove|bem)|\bveiculos?\b|home equity|garantia imobiliaria", 3),
    "multicedente": (r"\bsacad[oa]s?\b|duplicata", 6),
    "fic": (r"classe investida|fundo investido|cotas de (outros )?(fundos|fidc|classes)", 3),
}


def _compile(pattern: str) -> re.Pattern:
    return re.compile(pattern.replace(" ", r"\s+"))


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text.replace("\f", " ")).strip()


def _window(doc: Document, start: int, end: int, size: int) -> tuple[int, int]:
    text = doc.text
    left = max(0, start - min(260, size // 3))
    cut = text.rfind("\n", left, start)
    if cut > 0 and start - cut < 260:
        left = cut + 1
    right = min(len(text), end + size)
    # "Name, ... (“Gestor”)": the defined party precedes the term.
    if "(“" in text[max(0, start - 3):start + 2]:
        left = max(0, start - 420)
        cut = max(text.rfind(". ", left, start), text.rfind(";", left, start))
        return (cut + 1 if cut > 0 else left), min(len(text), end + 40)
    # A glossary entry ends where the next defined term starts.
    if "“" in text[max(0, start - 3):start + 1]:
        left = max(left, text.rfind("“", 0, start + 1))
        nxt = re.search(r";\s*“|\.\s*“", text[end:right])
        if nxt and nxt.start() > 40:
            return left, end + nxt.start() + 1
    stop = max(text.rfind(". ", end, right), text.rfind(";\n", end, right), text.rfind(".\n", end, right))
    if stop > end + size // 3:
        right = stop + 1
    return left, right


# "Reserva prevista no Capítulo 13 e detalhada no Anexo": points to the clause, does not state it.
_POINTER = re.compile(r"(previst|detalhad|definid|descrit|dispost|indicad)[oa]s?\s+(n[oa]s?|d[oa]s?)\s+(respectiv[oa]s?\s+)?(capitulo|clausula|anexo|artigo|item|suplemento|apendice)")
# What tells the operative clause of a question from a mere mention of its subject.
OPERATIVE = {
    "eval_triggers": r"(sao|serao|constitu(em|ira|irao|i)|configur(am|ara|arao|a)|considerad[oa]s?|seguintes)\s+(considerad[oa]s?\s+)?(como\s+|um\s+)?(os\s+)?(seguintes\s+)?(“)?eventos?\s+de\s+avaliacao",
    "liquidation": r"(sao|serao|constitu(em|ira|irao|i)|configur(am|ara|arao|a)|considerad[oa]s?|seguintes)\s+(considerad[oa]s?\s+)?(como\s+|um\s+)?(os\s+)?(seguintes\s+)?(“)?eventos?\s+de\s+liquidacao",
    "eligibility": r"(seguintes|atendam|atender)[^.]{0,80}(criterios\s+de\s+elegibilidade|condicoes\s+de\s+cessao)",
    "reserve": r"reserva[^.]{0,260}(equivalente|correspondente|suficiente|montante|valor|estimad)",
    "receivables": r"(representad|oriund|decorrent|lastread|emitid)[oa]s?\s+(por|de|em|das?|dos?)\b",
    "debtor_limit": r"(maximo|ate|exceder|superior|limite)[^.]{0,60}\d\s*%",
    "assignor_limit": r"(maximo|ate|exceder|superior|limite)[^.]{0,60}\d\s*%",
    "term_max": r"(vencimento|prazo)[^.]{0,80}\(?[^.]{0,30}(dias|meses|anos)",
    "admin_fee": r"\d\s*%[^.]{0,80}(a\.\s*a|ao\s+ano)|r\$\s*\d",
    "mgmt_fee": r"\d\s*%[^.]{0,80}(a\.\s*a|ao\s+ano)|r\$\s*\d",
    "perf_fee": r"\d\s*%|nao\s+(sera|serao|ha|havera|possui|cobra)",
    "administrator": r"cnpj", "manager": r"cnpj", "custodian": r"cnpj", "servicer": r"cnpj",
    "investors": r"(destinad|exclusivamente|publico.alvo)[^.]{0,80}investidores",
}

EVENT_LISTS = {
    row: rf"(hipoteses|eventos|situacoes|ocorrencias)[^.:]{{0,120}}(constitu|configur|considerad)[^.:]{{0,40}}eventos?\s+de\s+{word}|eventos?\s+de\s+{word}[^.:]{{0,60}}:\s*\(?(i|a)\)"
    for row, word in (("eval_triggers", "avaliacao"), ("liquidation", "liquidacao"))
}

GOVERNANCE_ROWS = {"administrator", "manager", "custodian", "investors", "duration", "quota_structure"}


def _score(row, index: int, doc_rank: int, doc: Document, start: int, window: str) -> float:
    score = 10.0 - 1.5 * index - 1.0 * doc_rank
    before = doc.text[max(0, start - 3):start + 1]
    if "“" in before or '"' in before:
        score += 4
    if row.unit in {"pct", "brl"} or row.numeric:
        score += 3 if re.search(r"\d\s*%|R\$\s*\d", window) else -2
    if re.search(r"\.{6,}|…{3,}", window):
        score -= 8
    if len(re.findall(r"\brisco", fold(window))) >= 2:
        score -= 3
    folded = fold(window)
    if _POINTER.search(folded) and not re.search(r"\d\s*%|r\$\s*\d|cnpj", folded):
        score -= 5
    operative = OPERATIVE.get(row.id)
    if operative and re.search(operative, folded):
        score += 5
    # "As seguintes hipóteses constituem Evento de Avaliação: (i)...": the list itself.
    if row.id in EVENT_LISTS and re.search(EVENT_LISTS[row.id], folded):
        score += 5
    # A party definition carries the company number close to the term.
    if row.unit == "entity" and re.search(r"cnpj|cadastro nacional", folded) and ("“" in before or '"' in before):
        score += 4
    if row.id not in GOVERNANCE_ROWS and doc.page_at(start) <= 3:
        score -= 3
    if re.search(r"\(i{1,3}v?\)[^()]{0,60}\(v?i{1,3}\)[^()]{0,60}\(i?x\)", fold(window)) and "elegib" not in row.id:
        score -= 2
    return score


def candidates(row, docs: list[Document], *, limit: int, taken: list[tuple] | None = None) -> list[dict]:
    size = LONG_ROWS.get(row.id) or SHORT_ROWS.get(row.id) or 620
    found = []
    for doc_rank, doc in enumerate(docs):
        folded = doc.folded
        for index, pattern in enumerate(row.patterns):
            for match in _compile(pattern).finditer(folded):
                left, right = _window(doc, match.start(), match.end(), size)
                window = _clean(doc.text[left:right])
                if len(window) < 40:
                    continue
                found.append({"score": _score(row, index, doc_rank, doc, match.start(), window), "doc": doc, "left": left,
                              "right": right, "start": match.start(), "text": window})
                if len(found) > 400:
                    break
    found.sort(key=lambda c: -c["score"])
    chosen: list[dict] = []
    taken = taken or []
    for item in found:
        if any(item["doc"] is c["doc"] and min(item["right"], c["right"]) - max(item["left"], c["left"]) > 0.4 * (item["right"] - item["left"]) for c in chosen):
            continue
        if any(item["doc"].id == d.id and min(item["right"], r) - max(item["left"], l) > 0.4 * (item["right"] - item["left"]) for d, l, r in taken):
            continue
        chosen.append(item)
        if len(chosen) >= limit:
            break
    return chosen


def _legacy_snippet(entry: dict, all_docs: dict[str, Document]) -> dict | None:
    doc_id, pages = parse_legacy_source(entry.get("source", ""))
    doc = all_docs.get(doc_id)
    if not doc or not pages:
        return None
    nums = []
    for number, unit in re.findall(r"(\d+(?:[.,]\d+)?)\s*(%|mil|mi\b|dias|meses|anos|DU)?", entry["value"]):
        if number in {"0", "1"} and not unit:
            continue
        base = re.escape(number.replace(".", ""))
        if unit == "%":
            nums.append(base + r"(?:,0+)?\s*%")
        elif unit == "mil":
            nums.append(re.escape(number) + r"\.000")
        elif unit in {"dias", "meses", "anos", "DU"}:
            nums.append(base + r"\s*\(")
        else:
            nums.append(base)
    row = ROW_BY_ID[entry["row"]]
    for page in pages:
        try:
            start, end = doc.page_text(page)
        except Exception:  # noqa: BLE001
            continue
        segment = doc.text[start:end]
        folded = fold(segment)
        position = None
        for number in nums:
            hit = re.search(r"(?<![\d.,])" + number + r"(?![\dº°ª])", segment)
            if hit:
                position = hit.start()
                break
        if position is None:
            for pattern in row.patterns:
                hit = _compile(pattern).search(folded)
                if hit:
                    position = hit.start()
                    break
        if position is None:
            continue
        left, right = _window(doc, start + position, start + position + 1, 520)
        return {"doc": doc, "left": left, "right": right, "start": start + position, "text": _clean(doc.text[left:right])}
    return None


def _modules(docs: list[Document]) -> set[str]:
    text = " ".join(d.folded[:400000] for d in docs)
    return {m for m, (pattern, minimum) in MODULE_SIGNALS.items() if len(re.findall(pattern, text)) >= minimum}


def _fund_name(cnpj: str) -> str:
    path = ROOT / "data" / "documentary_diligence" / "funds" / f"{cnpj}.json"
    if path.exists():
        return json.loads(path.read_text()).get("name", cnpj)
    registered = json.loads((ROOT / "portfolios.json").read_text()).get("portfolios", [])
    return next((fund.get("display_name") or cnpj for portfolio in registered for fund in portfolio.get("funds", [])
                 if digits(fund.get("cnpj")) == cnpj), cnpj)


def missing_documents(cnpj: str) -> str:
    """What to run when the documents of the fund are not on this machine."""
    if any(current_documents(cnpj)):
        return ""
    return (f"Sem regulamento de {digits(cnpj)} nesta máquina. Baixe do Fundos.NET e repita:\n"
            f"  python scripts/refresh_documentary_corpus.py --only-cnpj {digits(cnpj)} --network --resume --acquisition-pass current")


def build_dossier(cnpj: str, work: Path) -> str:
    cnpj = digits(cnpj)
    regs, issuance = current_documents(cnpj)
    every = {d.id: d for d in documents(cnpj)}
    labels: dict[str, str] = {}
    lines = [f"# {cnpj} · {_fund_name(cnpj)}"]
    for i, doc in enumerate([*regs, *issuance], 1):
        labels[doc.id] = f"D{i}"
        lines.append(f"D{i} = {doc.kind} {doc.display_date} · id {doc.id} · {doc.title[:60]} · {doc.pages or '?'} p.")
    modules = _modules(regs)
    lines.append("módulos sugeridos: " + (", ".join(sorted(modules)) or "nenhum") + "  | tipos: " + "; ".join(FUND_TYPES))
    legacy = legacy_answers(cnpj)
    cache: dict[str, dict] = {}
    counter = 0
    for row in ROWS:
        if row.module != "core" and row.module not in modules:
            continue
        lines.append(f"\n## {row.id} — {row.label} [{row.unit}]")
        taken = []
        for entry in legacy.get(row.id, [])[:3]:
            counter += 1
            key = f"o{counter}"
            snippet = _legacy_snippet(entry, every)
            src = entry["source"][:110]
            if not snippet:
                cache[key] = {"row": row.id, "legacy": entry["value"], "document_id": "", "text": entry["value"]}
                lines.append(f"  {key} antiga (sem trecho localizável): {entry['value'][:160]}  ‹{src}›")
                continue
            doc = snippet["doc"]
            labels.setdefault(doc.id, f"D{len(labels) + 1}")
            cache[key] = {"row": row.id, "document_id": doc.id, "left": snippet["left"], "right": snippet["right"], "start": snippet["start"], "legacy": entry["value"]}
            duplicate = any(doc.id == d.id and min(snippet["right"], r) - max(snippet["left"], l) > 0 for d, l, r in taken)
            taken.append((doc, snippet["left"], snippet["right"]))
            if duplicate:
                lines.append(f"  {key} antiga: {entry['value'][:160]}  (trecho já mostrado acima)")
                continue
            lines.append(f"  {key} antiga: {entry['value'][:160]}  ‹{src}›")
            lines.append(f"     [{labels[doc.id]} p{doc.page_at(snippet['start'])} {clause_at(doc, snippet['start'])}] {snippet['text'][:700]}")
        scope = issuance + regs if row.docs == "issuance" else regs
        limit = 1 if row.id in SHORT_ROWS else (2 if legacy.get(row.id) else 3)
        for item in candidates(row, scope, limit=limit, taken=taken):
            counter += 1
            key = f"c{counter}"
            doc = item["doc"]
            cache[key] = {"row": row.id, "document_id": doc.id, "left": item["left"], "right": item["right"], "start": item["start"]}
            lines.append(f"  {key} [{labels[doc.id]} p{doc.page_at(item['start'])} {clause_at(doc, item['start'])}] {item['text']}")
    for doc in every.values():
        doc.release()
    work.mkdir(parents=True, exist_ok=True)
    (work / f"{cnpj}.json").write_text(json.dumps({"cnpj": cnpj, "labels": labels, "modules": sorted(modules), "candidates": cache}, ensure_ascii=False))
    return "\n".join(lines)


UNIT_HINTS = {"pct": "percentual, ex.: 20% do PL", "brl": "valor, ex.: R$ 500 mil", "days": "dias", "months": "meses",
              "entity": "nome", "enum": "opção da lista", "list": "itens separados por ;"}


def build_template(cnpj: str, work: Path) -> str:
    """A facts file to fill in by hand. An empty line counts as unanswered,
    so a half-filled file never passes ``compile``."""
    cnpj = digits(cnpj)
    cache_path = work / f"{cnpj}.json"
    if not cache_path.exists():
        build_dossier(cnpj, work)
    cache = json.loads(cache_path.read_text())
    published_path = FACTS_DIR / f"{cnpj}.json"
    published = json.loads(published_path.read_text()) if published_path.exists() else {}
    documents_read = {doc.get("document_id") for doc in published.get("documents", {}).values()}
    lines = [
        f"# {cnpj} · {_fund_name(cnpj)}",
        "# Preencha depois dos dois-pontos:  resposta | trechos | observação",
        "#   sub_senior: 20% do PL | c12",
        "#   reserve: Não prevista | c30          reserve: n/d | c30 | why=motivo          collateral: —  (não se aplica)",
        '# Trecho fora do dossiê: declare  q1: D1 "texto exato do documento"  e cite q1.',
        "# Documentos: " + ("; ".join(f"{label} = id {doc_id}{'' if not published or doc_id in documents_read else ' (novo)'}"
                                      for doc_id, label in cache["labels"].items()) or "nenhum nesta máquina"),
        "", "# Um destes tipos: " + "; ".join(FUND_TYPES), f"type: {published.get('fund_type', '')}".rstrip(),
        "", "# Leitura de crédito em até 140 caracteres, só com números que estejam nas respostas", "leitura: ".rstrip(),
    ]
    for row in ROWS:
        applies = row.module == "core" or row.module in cache["modules"] or row_applies(row, published.get("fund_type", ""))
        if row.id == "fund_type" or not applies:
            continue
        found = [key for key, item in cache["candidates"].items() if item.get("row") == row.id]
        hint = UNIT_HINTS.get(row.unit)
        lines += ["", f"# {row.label}: {row.definition}" + (f" [{hint}]" if hint else "")]
        if found:
            lines.append("# Trechos no dossiê: " + ", ".join(found))
        fact = published.get("facts", {}).get(row.id)
        if fact:
            source = next(iter(fact.get("sources", [])), {})
            where = " ".join(str(part) for part in (source.get("kind"), source.get("date"), source.get("clause")) if part)
            lines.append(f"# Publicado hoje: {fact['display']}" + (f" ({where})" if where else ""))
        lines.append(f"{row.id}:")
    return "\n".join(lines)


# Compile ----------------------------------------------------------------------

_EVIDENCE = re.compile(r"^[coqu]\d+(?:\s*,\s*[coqu]\d+)*$")
STATUS_BY_DISPLAY = {"—": "not_applicable", "-": "not_applicable", "n/d": "nd"}


def _parse_facts(text: str) -> dict:
    out = {"rows": {}, "quotes": {}, "lookthrough": [], "type": "", "leitura": ""}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, rest = line.partition(":")
        key = key.strip()
        rest = rest.strip()
        if not rest and (key in ROW_BY_ID or key in {"type", "leitura"}):
            continue  # left blank in the template: still unanswered
        if key == "type":
            out["type"] = rest
        elif key == "leitura":
            out["leitura"] = rest
        elif re.fullmatch(r"q\d+", key):
            # q1: D2 "exact passage from the document"
            m = re.match(r"((?:D|id)\d+|\*)\s+[\"“](.+)[\"”]\s*$", rest)
            if not m:
                raise ValueError(f"Citação mal formada: {line}")
            out["quotes"][key] = (m.group(1), m.group(2))
        elif key == "lookthrough":
            parts = [p.strip() for p in rest.split("|")]
            out["lookthrough"].append({"cnpj": digits(parts[0]), "subclass": parts[1] if len(parts) > 1 else "",
                                       "share": parts[2] if len(parts) > 2 else ""})
        elif key in ROW_BY_ID:
            parts = [p.strip() for p in rest.split(" | ")]
            fact = {"display": parts[0], "evidence": [], "reason": "", "extra": {}}
            for part in parts[1:]:
                if _EVIDENCE.match(part):
                    fact["evidence"] = [p.strip() for p in part.split(",")]
                elif re.match(r"^[a-z_]+=", part):
                    k, _, v = part.partition("=")
                    fact["extra"][k] = v
                else:
                    fact["reason"] = part
            out["rows"][key] = fact
        else:
            raise ValueError(f"Linha não reconhecida: {line}")
    return out


def _source(doc: Document, left: int, right: int, start: int, label: str) -> dict:
    return {"doc": label, "document_id": doc.id, "kind": doc.kind, "title": doc.title, "date": doc.display_date,
            "page": doc.page_at(start), "clause": clause_at(doc, start), "url": doc.url,
            "excerpt": _clean(doc.text[left:right])}


DEFAULT_READER = "Leitura documental validada por fonte"


def compile_facts(cnpj: str, facts_path: Path, work: Path, reader: str = "") -> dict:
    cnpj = digits(cnpj)
    cache = json.loads((work / f"{cnpj}.json").read_text())
    parsed = _parse_facts(facts_path.read_text(encoding="utf-8"))
    every = {d.id: d for d in documents(cnpj)}
    by_label = {label: every[doc_id] for doc_id, label in cache["labels"].items() if doc_id in every}
    issues: list[str] = []
    fund_type = parsed["type"]
    if fund_type not in FUND_TYPES:
        issues.append(f"Tipo de fundo fora da lista: {fund_type!r}")
    quotes = {}
    for key, (label, quote) in parsed["quotes"].items():
        words = re.findall(r"\S+", fold(quote))
        pattern = re.compile(r"\s+".join(re.escape(w) for w in words)) if words else None
        if label == "*":  # any labelled document, in label order
            label, doc, match = next(((lab, d, pattern.search(d.folded)) for lab, d in sorted(by_label.items(), key=lambda item: int(item[0][1:]))
                                      if pattern and pattern.search(d.folded)), ("*", None, None))
            if not doc:
                issues.append(f"{key}: citação não encontrada em nenhum documento")
                continue
        else:
            doc = every.get(label[2:]) if label.startswith("id") else by_label.get(label)
            if not doc:
                issues.append(f"{key}: documento {label} inexistente")
                continue
            match = pattern.search(doc.folded) if pattern else None
        if not match:
            issues.append(f"{key}: citação não encontrada em {label}")
            continue
        position = match.start()
        left = max(0, position - 120)
        right = min(len(doc.text), match.end() + 1100)
        stop = max(doc.text.rfind(". ", match.end(), right), doc.text.rfind(";", match.end(), right))
        if stop > match.end() + 300:
            right = stop + 1
        quotes[key] = _source(doc, left, right, position, label)
    legacy = legacy_answers(cnpj)
    facts: dict[str, dict] = {}
    kept: dict[str, dict] = {}  # published documents that are not on this machine
    for row in ROWS:
        if row.id == "fund_type":
            facts[row.id] = {"display": fund_type, "status": "confirmed", "unit": "enum", "reason": "Classificação pelo lastro e pela estrutura", "sources": []}
            continue
        applies = row_applies(row, fund_type)
        entry = parsed["rows"].get(row.id)
        if entry is None:
            if applies and row.module == "core":
                issues.append(f"{row.id}: linha obrigatória ausente")
            continue
        display = entry["display"]
        lowered = display.casefold()
        status = STATUS_BY_DISPLAY.get(lowered) or ("not_named" if lowered.startswith("não nomead") else
                                                    "absent" if re.match(r"^n[ãa]o previst", lowered) else "confirmed")
        sources = []
        for ref in entry["evidence"]:
            if ref.startswith("q"):
                if ref in quotes:
                    sources.append(quotes[ref])
                continue
            cand = cache["candidates"].get(ref)
            if not cand:
                issues.append(f"{row.id}: evidência {ref} inexistente")
                continue
            if cand.get("source"):
                sources.append(cand["source"])
                kept[cand["source"]["doc"]] = {key: cand["source"][key] for key in ("document_id", "kind", "title", "date", "url")}
                continue
            doc = every.get(cand.get("document_id", ""))
            if not doc:
                issues.append(f"{row.id}: {ref} sem documento local (resposta antiga sem fonte)")
                continue
            label = cache["labels"].get(doc.id, "")
            sources.append(_source(doc, cand["left"], cand["right"], cand["start"], label))
        reason = entry["reason"]
        problems = check_answer(row, display, status, sources, reason)
        issues.extend(f"{row.id}: {p}" for p in problems)
        fact = {"display": display, "status": status, "unit": row.unit, "reason": reason, "sources": sources}
        if entry["extra"].get("basis"):
            fact["basis"] = entry["extra"]["basis"]
        if row.numeric or row.ime:
            values = numbers_in(display)
            if entry["extra"].get("value") == "none":
                pass
            elif entry["extra"].get("value"):
                fact["value"] = float(entry["extra"]["value"].replace(",", "."))
            elif values and status == "confirmed":
                fact["value"] = values[0]
        old = legacy.get(row.id, [])
        if old:
            previous = old[0]["value"]
            decision = "kept"
            if status in {"nd"}:
                decision = "regression"
                if not entry["extra"].get("why"):
                    issues.append(f"{row.id}: resposta antiga '{previous[:60]}' virou n/d sem justificativa (why=)")
            else:
                old_numbers = set(numbers_in(previous))
                new_numbers = set(numbers_in(display))
                if old_numbers and not old_numbers <= new_numbers:
                    decision = "revised"
            fact["legacy"] = {"value": previous, "decision": decision, "why": entry["extra"].get("why", "")}
            if decision == "revised" and sources:
                src = sources[0]
                fact["legacy"]["why"] = fact["legacy"]["why"] or f"Texto integral prevalece: {src['kind']} {src['date']}, {src['clause'] or 'p. ' + str(src['page'])}"
        elif status == "confirmed":
            fact["legacy"] = {"value": "", "decision": "new"}
        facts[row.id] = fact
    for row in ROWS:
        if row.id not in facts and row.module != "core" and row_applies(row, fund_type):
            issues.append(f"{row.id}: módulo aplicável ao tipo {fund_type} sem resposta")
    leitura = parsed["leitura"]
    if not leitura or len(leitura) > 140:
        issues.append("leitura de crédito ausente ou acima de 140 caracteres")
    shown = " ".join(f["display"] for f in facts.values())
    loose = [n for n in numbers_in(leitura) if not any(abs(n - v) < 1e-6 * max(1, abs(v)) for v in numbers_in(shown))]
    if loose:
        issues.append("leitura com número que não está nos fatos: " + ", ".join(f"{n:g}" for n in loose))
    # Look-through is owed whenever the regulation names the investee; an unnamed one is recorded as such.
    if fund_type == "FIC" and not parsed["lookthrough"] and facts.get("investee", {}).get("status") != "not_named":
        issues.append("FIC sem look-through")
    labels = {label: doc_id for doc_id, label in cache["labels"].items()}
    payload = {
        "schema_version": 1, "cnpj": cnpj, "name": _fund_name(cnpj), "fund_type": fund_type,
        "reviewed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reader": reader.strip() or DEFAULT_READER,
        "documents": {label: {"document_id": doc_id, "kind": every[doc_id].kind, "title": every[doc_id].title,
                              "date": every[doc_id].display_date, "url": every[doc_id].url}
                      for label, doc_id in labels.items() if doc_id in every} | kept,
        "facts": facts, "leitura": leitura, "lookthrough": parsed["lookthrough"],
        "validation": {"approved": not issues, "issues": issues},
    }
    for doc in every.values():
        doc.release()
    return payload


# Update -----------------------------------------------------------------------

def _answer_line(row_id: str, fact: dict, refs: list[str]) -> str:
    parts = [fact["display"]]
    if refs:
        parts.append(", ".join(refs))
    if fact.get("basis"):
        parts.append(f"basis={fact['basis']}")
    if "value" not in fact and numbers_in(fact["display"]) and fact.get("status") == "confirmed" and (ROW_BY_ID[row_id].numeric or ROW_BY_ID[row_id].ime):
        parts.append("value=none")
    elif "value" in fact and numbers_in(fact["display"])[:1] != [fact["value"]]:
        parts.append(f"value={fact['value']:g}")
    if fact.get("status") == "nd" and (fact.get("legacy") or {}).get("why"):
        parts.append(f"why={fact['legacy']['why']}")
    if fact.get("reason"):
        parts.append(fact["reason"])
    return f"{row_id}: " + " | ".join(parts)


def _brief(text: str, size: int = 160) -> str:
    return text if len(text) <= size else text[:size // 2] + " … " + text[-size // 2:]


def build_update(cnpj: str, work: Path) -> tuple[str, str]:
    """(report, facts file) for a fund whose regulation has a newer version."""
    cnpj = digits(cnpj)
    published = json.loads((FACTS_DIR / f"{cnpj}.json").read_text())
    build_dossier(cnpj, work)
    cache = json.loads((work / f"{cnpj}.json").read_text())
    regs, issuance = current_documents(cnpj)
    every = {d.id: d for d in documents(cnpj)}
    cited = {doc["document_id"] for doc in published["documents"].values()}
    last_read = max((int(doc["document_id"]) for doc in published["documents"].values()
                     if "regulamento" in f"{doc.get('kind', '')} {doc.get('title', '')}".casefold() and digits(doc["document_id"])), default=0)
    fresh = [d for d in regs if d.id not in cited and int(digits(d.id) or 0) > last_read]
    report = [f"# {cnpj} · {published['name']}"]
    if not fresh:
        return report[0] + "\nA leitura publicada já usa os documentos mais recentes.", ""
    full = [d for d in fresh if (d.pages or 99) > NOTICE_PAGES]
    notices = [d for d in fresh if d not in full]
    # The new text replaces the regulations cited, not an issuance document that is only missing from this machine.
    issued = {doc["document_id"] for doc in published["documents"].values() if "emiss" in str(doc.get("kind", "")).casefold()}
    # Minutes long enough to carry the whole regulation as an annex are replaced too.
    whole = {doc_id for doc_id in cited - issued if doc_id in every and (every[doc_id].classification in {"regulamento", "anexo"} or (
        every[doc_id].classification == "assembleia" and (every[doc_id].pages or 0) > NOTICE_PAGES))}
    replaced = whole | {doc_id for doc_id in cited - issued if doc_id not in every} if full else set()
    labels = cache["labels"]
    for doc in fresh:
        labels.setdefault(doc.id, f"D{len(labels) + 1}")  # citable even when no published passage is in it
        report.append(f"Novo: {labels[doc.id]} · {doc.kind} {doc.display_date} · id {doc.id} · {doc.pages or '?'} p.")
    for doc in notices:
        report.append(f"\n## Ato curto, leia inteiro ({labels[doc.id]}, id {doc.id})\n{_clean(doc.text)[:6000]}")

    older = [every[doc_id] for doc_id in sorted(whole)]
    base = Tokens.of("\n".join(doc.folded for doc in older)) if older else None
    candidates_cache = cache["candidates"]
    tokens: dict[str, Tokens] = {}

    def tokens_of(doc: Document) -> Tokens:
        if doc.id not in tokens:
            tokens[doc.id] = Tokens.of(doc.folded)
        return tokens[doc.id]

    counter, same, reworded, review, lines = 0, [], [], [], []
    for row in ROWS:
        fact = published["facts"].get(row.id)
        if row.id == "fund_type" or not fact:
            continue
        refs, notes, wording = [], [], True
        for source in fact["sources"]:
            targets = full if source["document_id"] in replaced else [every[source["document_id"]]] if source["document_id"] in every else []
            if source["document_id"] not in every and source["document_id"] not in replaced:
                # Still in force, only not on this machine: the published passage stands.
                counter += 1
                label = labels.setdefault(source["document_id"], f"D{len(labels) + 1}")
                candidates_cache[f"u{counter}"] = {"row": row.id, "document_id": source["document_id"], "source": {**source, "doc": label}}
                refs.append(f"u{counter}")
                continue
            found = [(doc, hit) for doc in targets if (hit := relocate(fold(source["excerpt"]), int(source.get("page") or 0), tokens_of(doc), doc.page_at, base))]
            if not found:
                wording = False
                notes.append(f"   trecho não encontrado na versão nova (era {source['kind']} {source['date']}, p. {source.get('page')}): {_brief(source['excerpt'], 300)}")
                continue
            doc, hit = min(found, key=lambda item: len(item[1].changes))
            counter += 1
            key = f"u{counter}"
            labels.setdefault(doc.id, f"D{len(labels) + 1}")
            candidates_cache[key] = {"row": row.id, "document_id": doc.id, "left": hit.left, "right": hit.right, "start": hit.left}
            refs.append(key)
            wording = wording and hit.wording_only(fold(fact["display"]))
            for before, now in hit.changes:
                notes.append(f"   {key} [{labels[doc.id]} p{doc.page_at(hit.left)}] antes «{_brief(before)}» agora «{_brief(now)}»")
        answer = _answer_line(row.id, fact, refs)
        if notes and wording:
            reworded.append((row.id, fact["display"], notes))
            lines += ["# Mudou só a redação do trecho; confira no relatório.", answer]
        elif notes:
            review.append((row.id, fact["display"], notes))
            lines += ["", "# Mudou o trecho. Se a resposta continua valendo, apague o # da linha abaixo.", f"# {answer}", f"{row.id}:"]
        else:
            same.append(row.id)
            lines.append(answer)
    report.append(f"\nTrecho igual: {len(same)} respostas. Só redação: {len(reworded)}. A responder: {len(review)}.")
    for title, group in (("A responder", review), ("Só redação", reworded)):
        for row_id, display, notes in group:
            report += [f"\n## {title} · {row_id}: {display}", *notes]
    if full and base:
        runs = {doc.id: new_runs(base, tokens_of(doc), doc.page_at) for doc in full}
        # A question left open before may be answered by the new text.
        for row in ROWS:
            fact = published["facts"].get(row.id)
            if not fact or fact["sources"] or fact.get("status") == "not_applicable":
                continue
            for item in candidates(row, full, limit=1):
                doc = item["doc"]
                if any(min(right, item["right"]) - max(left, item["left"]) > 25 for left, right in runs[doc.id]):
                    report.append(f"\n## Em aberto, com texto novo · {row.id}: {fact['display']}\n   p{doc.page_at(item['start'])} {clause_at(doc, item['start'])}: {_brief(item['text'], 700)}")
        for doc in full:
            spans = runs[doc.id]
            report.append(f"\n## Texto novo em id {doc.id}: {len(spans)} pontos")
            report += [f"  p{doc.page_at(left)} {clause_at(doc, left)}: …{_clean(doc.text[max(0, left - 60):left])} «{_brief(_clean(doc.text[left:right]), 420)}» {_clean(doc.text[right:right + 40])}…"
                       for left, right in spans]
    elif full:
        report.append("\nA versão lida não está nesta máquina: só os trechos citados foram comparados.")
    facts_file = [f"# {cnpj} · {published['name']} · atualização", f"type: {published['fund_type']}", f"leitura: {published['leitura']}",
                  *("lookthrough: " + " | ".join([item["cnpj"], item.get("subclass", ""), item.get("share", "")]) for item in published.get("lookthrough", [])),
                  *lines]
    for doc in every.values():
        doc.release()
    (work / f"{cnpj}.json").write_text(json.dumps(cache, ensure_ascii=False))
    return "\n".join(report), "\n".join(facts_file) + "\n"


def search(cnpj: str, pattern: str, work: Path, *, every_doc: bool = False, limit: int = 8, width: int = 380) -> str:
    cnpj = digits(cnpj)
    cache_path = work / f"{cnpj}.json"
    labels = json.loads(cache_path.read_text())["labels"] if cache_path.exists() else {}
    regs, issuance = current_documents(cnpj)
    docs = documents(cnpj) if every_doc else [*regs, *issuance]
    compiled = _compile(fold(pattern))
    out = []
    for doc in docs:
        for match in compiled.finditer(doc.folded):
            label = labels.get(doc.id) or f"id{doc.id}"
            out.append(f"[{label} {doc.kind} {doc.display_date} p{doc.page_at(match.start())} {clause_at(doc, match.start())}] "
                       + _clean(doc.text[max(0, match.start() - width // 3):match.end() + width]))
            if len(out) >= limit:
                return "\n".join(out)
    return "\n".join(out) or "(sem ocorrências)"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["dossier", "template", "update", "compile", "search"])
    parser.add_argument("cnpj")
    parser.add_argument("facts", nargs="?")
    parser.add_argument("--work", default=str(DEFAULT_WORK))
    parser.add_argument("--force", action="store_true", help="grava mesmo com pendências de validação")
    parser.add_argument("--out", default="", help="update: arquivo de respostas a gravar")
    parser.add_argument("--reader", default="", help="compile: quem leu os documentos (fica gravado no arquivo)")
    parser.add_argument("--all", action="store_true", help="search: todos os documentos do fundo")
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument("--width", type=int, default=380)
    args = parser.parse_args()
    work = Path(args.work)
    if args.command in {"dossier", "template"}:
        print(build_dossier(args.cnpj, work) if args.command == "dossier" else build_template(args.cnpj, work))
        warning = missing_documents(args.cnpj)
        if warning:
            print("\n" + warning, file=sys.stderr)
        return
    if args.command == "update":
        report, facts_file = build_update(args.cnpj, work)
        print(report)
        if facts_file:
            out = Path(args.out or f"respostas_{digits(args.cnpj)}.txt")
            out.write_text(facts_file, encoding="utf-8")
            print(f"\nRespostas para completar: {out}")
        return
    if args.command == "search":
        print(search(args.cnpj, args.facts, work, every_doc=args.all, limit=args.limit, width=args.width))
        return
    payload = compile_facts(args.cnpj, Path(args.facts), work, args.reader)
    issues = payload["validation"]["issues"]
    if issues and not args.force:
        print("REPROVADO:\n- " + "\n- ".join(issues))
        sys.exit(1)
    FACTS_DIR.mkdir(parents=True, exist_ok=True)
    (FACTS_DIR / f"{digits(args.cnpj)}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n")
    print(("APROVADO" if not issues else "GRAVADO COM PENDÊNCIAS") + f": {len(payload['facts'])} fatos · tipo {payload['fund_type']}")
    if issues:
        print("- " + "\n- ".join(issues))


if __name__ == "__main__":
    main()
