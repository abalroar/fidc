"""Dated public records outside the FIDC monthly series. No network at export."""
from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
from functools import lru_cache
import gzip
import json
from pathlib import Path
from typing import Any

from services.ime_period import display_month_count_for_period, shift_month

DATA = Path(__file__).resolve().parents[1] / "data"
PATH = DATA / "portfolio_supplements.json"
CLASSIFICATION = DATA / "industry_study" / "industry_anbima_classification.csv.gz"
CLOSURES = DATA / "portfolio_closures.json"
CVM_REGISTER = "https://dados.cvm.gov.br/dados/FI/CAD/DADOS/registro_fundo_classe.zip"
FIAGRO_BASE = "https://dados.cvm.gov.br/dados/FIAGRO/DOC/INF_MENSAL/DADOS/"
AGING = ("Vencidos_Ate30Dias", "Vencidos_31a60Dias", "Vencidos_61a90Dias", "Vencidos_91a120Dias",
         "Vencidos_121a180Dias", "Vencidos_181a360Dias", "Vencidos_361a720Dias",
         "Vencidos_721a1080Dias", "Vencidos_Acima1080Dias")
FIELDS = ("Valor_Ativo", "Patrimonio_Liquido", "Total_Passivo", "Total_Necessidades_Liquidez", "Total_Investido",
          "Total_Ativos_Prazo_Vencimento", "A_Vencer", "Vencidos", *AGING)


def check_amounts(item: dict) -> dict[str, Decimal | None]:
    """Keep missing cells and the original precision, including actual zeros."""
    amounts = {k: Decimal(v) if v is not None else None for k, v in zip(FIELDS, item["values"], strict=True)}
    if not all(v is None or v.is_finite() for v in amounts.values()):
        raise ValueError("Valor não finito no informe.")
    for total, fields in (("Valor_Ativo", ("Patrimonio_Liquido", "Total_Passivo")),
                          ("Total_Ativos_Prazo_Vencimento", ("A_Vencer", "Vencidos")), ("Vencidos", AGING)):
        parts = [amounts[k] for k in fields]
        if amounts[total] is not None and None not in parts and abs(sum(parts) - amounts[total]) > Decimal("0.01"):
            raise ValueError(f"{total} não fecha com os componentes.")
    return amounts


@lru_cache(maxsize=4)
def _load(path: Path, stamp: int) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schema") != 1 or (path == PATH and data.get("fields") != list(FIELDS)):
        raise ValueError("Formato incompatível nos dados complementares da carteira.")
    return data


def _data(path: Path = PATH) -> dict:
    try:
        return _load(path, path.stat().st_mtime_ns)
    except FileNotFoundError:
        return {}


def register_entry(cnpj: str) -> dict:
    data = _data()
    record = data.get("register", {}).get("records", {}).get(cnpj)
    return {**record, "checked": data["checked"]} if record else {}


def special_status(cnpj: str) -> str:
    record = register_entry(cnpj)
    if not record or record["status"] == "Em Funcionamento Normal":
        return ""
    since = date.fromisoformat(record["since"]).strftime("%d/%m/%Y")
    checked = date.fromisoformat(record["checked"]).strftime("%d/%m/%Y")
    return f"{record['status']} desde {since} · cadastro CVM de {checked}"


def closed_before_operation(cnpj: str) -> dict | None:
    record = register_entry(cnpj)
    entry = _data(CLOSURES).get("funds", {}).get(cnpj)
    if entry and record.get("status") == "Cancelado" and record.get("since") == entry.get("cancelled"):
        return entry
    return None


def fiagro_history(cnpj: str, period: Any) -> list[dict]:
    """Only class-level reports within the selected window, never the subclass file."""
    if not getattr(period, "end_month", None) or not getattr(period, "start_month", None):
        return []
    begin = shift_month(period.end_month, 1 - display_month_count_for_period(period))
    history = []
    for month, block in sorted(_data().get("months", {}).items()):
        current = date.fromisoformat(month + "-01")
        if not begin <= current <= period.end_month:
            continue
        item = block["classes"].get(cnpj)
        if not item:
            continue
        balances = check_amounts(item)
        age = [balances[k] for k in AGING]
        total = balances["Total_Ativos_Prazo_Vencimento"]
        late = balances["Vencidos"]
        valid = all(x is not None and x >= 0 for x in age) and late is not None and late >= 0
        over = sum(age[3:]) if valid else None
        covered = total is not None and total > 0 and balances["A_Vencer"] is not None and balances["A_Vencer"] >= 0
        ratio = float(late / total * 100) if covered and late is not None and late >= 0 else None
        over_ratio = float(over / total * 100) if covered and over is not None else None
        history.append({**item, "month": current, "url": block["url"], "checked": block["checked"],
                        "sha256": block["sha256"], "amounts": balances, "late_pct": ratio,
                        "over90": over, "over90_pct": over_ratio, "valid_aging": valid})
    return history


def fiagro_positions(portfolio: Any, period: Any) -> dict[str, list[dict]]:
    """A separate perimeter, including funds that initially reported as FIDCs."""
    return {f.cnpj: history for f in portfolio.funds if (history := fiagro_history(f.cnpj, period))}


def standalone_kind(portfolio: Any, period: Any, *, include_partial: bool = False) -> str:
    """Do not substitute a documentary result for an arbitrary FIDC loading failure."""
    if len(portfolio.funds) != 1:
        return ""
    key = portfolio.funds[0].cnpj
    if closed_before_operation(key):
        return "documentary"
    record = register_entry(key)
    if "FIAGRO" in record.get("kind", ""):
        points = fiagro_history(key, period)
        # For a period spanning a migration, try loading the earlier FIDC
        # series first. If there were none, the dated FIAGRO data still stand.
        if points and points[-1]["month"] >= period.start_month and (
                include_partial or points[0]["month"] <= period.start_month):
            return "fiagro"
    return ""


@lru_cache(maxsize=2)
def _anbima(path: Path, stamp: int) -> dict:
    """Class identity only. Never borrow a sibling's focus from the parent fund."""
    labels = {}
    with gzip.open(path, "rt", encoding="utf-8-sig") as stream:
        for row in csv.DictReader(stream):
            key = row["cnpj_classe"]
            focus = row["foco_anbima"].strip()
            if not key or row["mapping_status"] != "publicada" or not focus or not row["source_snapshot_date"]:
                continue
            current = (focus, row["source_snapshot_date"], row["codigo_anbima"])
            labels[key] = current if labels.get(key, current) == current else None
    return labels


def market_references(funds, period) -> dict[str, dict]:
    """Dated catalogue and completed registrations. No cash-flow inference."""
    end = getattr(period, "end_month", None)
    if not isinstance(end, date):
        return {}
    ceiling = shift_month(end, 1).isoformat()
    source = _data().get("offers", {})
    try:
        classes = _anbima(CLASSIFICATION, CLASSIFICATION.stat().st_mtime_ns)
    except FileNotFoundError:
        classes = {}
    result = {}
    for fund in funds:
        entry = {}
        classification = classes.get(fund.cnpj)
        if classification and classification[1] < ceiling:
            focus, day, code = classification
            entry["focus"] = focus
            entry["date"] = date.fromisoformat(day).strftime("%d/%m/%Y")
            entry["code"] = code
        records = [r for r in source.get("records", {}).get(fund.cnpj, ())
                   if max(r["closed"], r["registered"]) < ceiling]
        if records:
            # Retain inverted dates in the evidence, never in totals or ranges.
            entry.update(offers=[r for r in records if r["closed"] >= r["registered"]],
                         conflicts=[r for r in records if r["closed"] < r["registered"]],
                         url=source["url"], checked=source["checked"],
                         through=min(source["through"], end.strftime("%Y-%m")), sha256=source["sha256"])
        if entry:
            result[fund.cnpj] = entry
    return result
