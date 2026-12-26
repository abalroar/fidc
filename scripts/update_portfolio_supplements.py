"""Atualiza o recorte de cadastro e informes de FIAGRO das carteiras.

python scripts/update_portfolio_supplements.py --from-month 2025-12 --through 2026-11 --offers --network
O modo local usa --directory PASTA e os mesmos nomes de arquivo da CVM.
"""
from __future__ import annotations

import argparse
import csv
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
import hashlib
from io import BytesIO, TextIOWrapper
import json
import os
from pathlib import Path
import re
import sys
from tempfile import NamedTemporaryFile
from urllib.request import urlopen
from zipfile import ZipFile
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.ime_period import shift_month  # noqa: E402
from services.industry_source_refresh import OFFERS_URL  # noqa: E402
from services.portfolio_supplements import (  # noqa: E402
    CVM_REGISTER, FIAGRO_BASE, FIELDS, PATH, check_amounts,
)


def _read(url: str, directory: Path | None) -> bytes:
    if directory is not None:
        return (directory / url.rsplit("/", 1)[1]).read_bytes()
    with urlopen(url, timeout=50) as response:
        return response.read()


def _rows(payload: bytes, member: str):
    with ZipFile(BytesIO(payload)) as archive:
        if archive.namelist().count(member) != 1:
            raise ValueError(f"Arquivo ausente ou duplicado no ZIP da CVM: {member}")
        with archive.open(member) as source:
            yield from csv.DictReader(TextIOWrapper(source, encoding="latin1"), delimiter=";")


def _key(cnpj: str) -> str:
    return re.sub(r"[-./\s]", "", cnpj)


def registry_snapshot(payload: bytes, wanted: set[str]) -> dict:
    """Class record first. Never ascribe a predecessor fund's cancellation to a live class."""
    records = {}
    for level in ("Classe", "Fundo"):
        for row in _rows(payload, f"registro_{level.lower()}.csv"):
            cnpj = _key(row[f"CNPJ_{level}"])
            if cnpj not in wanted or (level == "Fundo" and records.get(cnpj, {}).get("level") == "Classe"):
                continue
            status = row["Situacao"].strip()
            since = row.get("Data_Cancelamento") or row.get("Data_Inicio_Situacao")
            if not since or not status:
                raise ValueError(f"{cnpj}: cadastro incompleto")
            item = {"level": level, "status": status, "since": date.fromisoformat(since).isoformat(),
                    "name": row["Denominacao_Social"].strip(), "kind": row[f"Tipo_{level}"].strip()}
            prev = records.get(cnpj)
            if prev and prev["level"] == level:
                if prev["since"] > item["since"]:
                    continue
                if prev["since"] == item["since"] and prev["status"] != status:
                    raise ValueError(f"{cnpj}: situações cadastrais conflitantes")
            records[cnpj] = item
    missing = wanted - records.keys()
    if missing:
        raise ValueError("CNPJs ausentes do cadastro: " + ", ".join(sorted(missing)))
    return records


def _money(text: str) -> str | None:
    if not text.strip():
        return None
    try:
        value = Decimal(text)
        if not value.is_finite() or value != value.quantize(Decimal(".01")):
            raise ValueError("saldo inválido")
    except InvalidOperation as exc:
        raise ValueError("valor monetário inválido no informe") from exc
    return format(value, ".2f")


def fiagro_month(payload: bytes, month: str, wanted: set[str]) -> dict:
    result = {}
    name = "inf_mensal_fiagro_" + month.replace("-", "") + ".csv"
    for row in _rows(payload, name):
        cnpj = _key(row["CNPJ_Classe"])
        if cnpj not in wanted:
            continue
        if date.fromisoformat(row["Data_Referencia"]).isoformat()[:7] != month:
            raise ValueError(f"{cnpj}: competência divergente em {name}")
        item = {"version": int(row["Versao"]), "delivered": date.fromisoformat(row["Data_Entrega"]).isoformat(),
                "manager": row["Nome_Gestor"], "admin": row["Nome_Administrador"], "public": row["Publico_Alvo"],
                "investors": int(row["Numero_Cotistas"]) if row["Numero_Cotistas"] else None,
                "values": [_money(row[field]) for field in FIELDS]}
        # Reject a conflict rather than double-counting or keeping the last CSV row.
        if cnpj in result:
            old = result[cnpj]
            before = (old["version"], old["delivered"])
            after = (item["version"], item["delivered"])
            if before > after:
                continue
            if before == after and old != item:
                raise ValueError(f"{cnpj}: registros conflitantes em {month}")
        result[cnpj] = item
    for cnpj, item in result.items():
        try:
            check_amounts(item)
        except ValueError as exc:
            raise ValueError(f"{cnpj} · {month} · {exc}") from exc
    return result


def registered_offers(payload: bytes, wanted: set[str], through: date) -> dict:
    """One record per closed primary FIDC offering, never per tranche or investor."""
    by_id = {}
    for row in _rows(payload, "oferta_resolucao_160.csv"):
        key = _key(row["CNPJ_Emissor"])
        if (key not in wanted or row["Status_Requerimento"] != "Oferta Encerrada"
                or row["Valor_Mobiliario"] != "Cotas de FIDC" or row["Tipo_Oferta"] != "PRIMARIA"):
            continue
        request = row["Numero_Requerimento"].strip()
        closed = date.fromisoformat(row["Data_Encerramento"])
        registered = date.fromisoformat(row["Data_Registro"])
        if max(closed, registered) >= shift_month(through, 1):
            continue
        amount = _money(row["Valor_Total_Registrado"])
        if (not request.isdigit() or not amount or Decimal(amount) <= 0
                or request in by_id):
            raise ValueError(f"Requerimento CVM inválido ou duplicado: {request}")
        by_id[request] = (key, {"request": request, "registered": registered.isoformat(),
                                "closed": closed.isoformat(), "amount": amount})
    result = {}
    for key, item in sorted(by_id.values(), key=lambda x: (x[0], x[1]["closed"], x[1]["request"])):
        result.setdefault(key, []).append(item)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--directory", type=Path)
    source.add_argument("--network", action="store_true")
    parser.add_argument("--from-month", required=True, metavar="AAAA-MM")
    parser.add_argument("--through", required=True, metavar="AAAA-MM")
    parser.add_argument("--offers", action="store_true", help="atualiza também a série de ofertas encerradas da RCVM 160")
    parser.add_argument("--portfolios", type=Path, default=ROOT / "portfolios.json")
    parser.add_argument("--output", type=Path, default=PATH)
    args = parser.parse_args()
    start, end = (date.fromisoformat(m + "-01") for m in (args.from_month, args.through))
    if start > end:
        parser.error("A competência final deve ser igual ou posterior à inicial.")
    raw = json.loads(args.portfolios.read_text(encoding="utf-8"))
    baskets = raw if isinstance(raw, list) else raw["portfolios"]
    wanted = {_key(f["cnpj"]) for basket in baskets for f in basket["funds"]}
    if not wanted or not all(re.fullmatch("[0-9]{14}", k) for k in wanted):
        parser.error("Verifique os CNPJs das carteiras.")
    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat()
    register = _read(CVM_REGISTER, args.directory)
    records = registry_snapshot(register, wanted)
    data = {"schema": 1, "checked": today, "register": {"url": CVM_REGISTER,
            "sha256": hashlib.sha256(register).hexdigest(), "records": dict(sorted(records.items()))},
            "fields": list(FIELDS), "months": {}}
    # Refresh this date range atomically. Keep existing earlier months and the
    # date of each archive, even after the CVM rolls them off its download page.
    if args.output.exists():
        old = json.loads(args.output.read_text(encoding="utf-8"))
        if old.get("fields") != list(FIELDS) or old.get("schema") != 1:
            parser.error("Esquema anterior incompatível. Selecione outro destino.")
        if previous := old.get("offers"):
            data["offers"] = {**previous, "records": {k: v for k, v in previous["records"].items() if k in wanted}}
        for m, block in old["months"].items():
            data["months"][m] = {**block, "classes": {k: r for k, r in block["classes"].items() if k in wanted}}
    if args.offers:
        if data.get("offers", {}).get("through", "") > args.through:
            parser.error("A atualização das ofertas não pode apagar competências mais recentes.")
        offers = _read(OFFERS_URL, args.directory)
        rows = registered_offers(offers, wanted, end)
        if not rows and data.get("offers", {}).get("records"):
            raise ValueError("A base de ofertas anterior continha registros. Confira o ZIP.")
        data["offers"] = {"url": OFFERS_URL, "through": args.through, "checked": today,
                          "sha256": hashlib.sha256(offers).hexdigest(), "records": rows}
        print(f"{sum(map(len, rows.values()))} ofertas primárias encerradas · {len(rows)} CNPJs")
    current = start
    while current <= end:
        month = current.isoformat()[:7]
        url = FIAGRO_BASE + f"inf_mensal_fiagro_{current:%Y%m}.zip"
        payload = _read(url, args.directory)
        classes = fiagro_month(payload, month, wanted)
        if not classes and any("FIAGRO" in v["kind"] for v in records.values()):
            raise ValueError(f"Nenhuma classe registrada localizada em {month}. Verifique o arquivo.")
        data["months"][month] = {"url": url, "checked": today, "sha256": hashlib.sha256(payload).hexdigest(),
                                 "classes": dict(sorted(classes.items()))}
        print(f"{month} · {len(classes)} classes")
        current = shift_month(current, 1)
    data["months"] = dict(sorted(data["months"].items()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=args.output.parent, delete=False, encoding="utf-8") as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        os.replace(temp, args.output)
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
