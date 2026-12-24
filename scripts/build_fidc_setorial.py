"""Atualiza apenas as séries que aparecem no setorial da indústria."""
from __future__ import annotations

import argparse
from datetime import date
import fcntl
from itertools import product
import json
from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from services.industry_comparative_period import ComparisonCut
from services.industry_setorial_data import FILENAME
from services.industry_setorial_office import validate_exports
from services.industry_setorial_report import build_pages
from services.industry_setorial_sources import make_dataset
from services.industry_source_refresh import (
    OFFERS_URL, REGISTRATION_URL, discover_sources, file_sha256, refresh_archive, write_json_atomic,
)


def source_files(records: list[dict], base: str, as_of: str) -> dict:
    latest_closed = str(pd.Period(as_of, freq="M") - 1)
    files, monthly = {}, {}
    for source in records:
        path = Path(source["path"])
        name = path.name
        if name.startswith("inf_mensal_fidc_") and len(name.split("_")[-1]) == 10:
            comp = ComparisonCut.from_competence(path.stem[-6:]).competence
            if base <= comp <= latest_closed:
                monthly[comp] = source
        elif source["url"] == REGISTRATION_URL:
            files["registry"] = source
        elif source["url"] == OFFERS_URL:
            files["offers"] = source
        elif name.lower().endswith(".xlsx"):
            if "Boletim_MK_Anexo" in name:
                files["bulletin"] = source
            elif "Anexo_ao_Ranking" in name:
                files["annex"] = source
            elif "Ranking_de_Renda_Fixa" in name:
                files["ranking"] = source
    missing = {"registry", "offers", "bulletin", "annex", "ranking"} - files.keys()
    if missing or not monthly:
        raise ValueError(f"Fontes incompletas para o setorial. Confira o informe mensal e {sorted(missing)}.")
    months = {str(m) for m in pd.period_range(base, max(monthly), freq="M")}
    if set(monthly) != months or len({Path(r["path"]).parent for r in monthly.values()}) != 1:
        raise ValueError("Informes mensais ausentes ou em pastas diferentes no manifesto.")
    files.update(latest=max(monthly), monthly=monthly[max(monthly)], months=tuple(monthly.values()))
    return files


def _used_sources(selected):
    # Os manifestos da rotina integral também contêm arquivos fora da janela.
    for key in ("registry", "offers", "ranking", "annex", "bulletin"):
        yield selected[key]
    yield from selected.get("months", ())


def refresh(cache, data_dir, as_of):
    source_dir = cache / "sources"
    base = ComparisonCut.from_data_dir(data_dir).competence
    available = discover_sources(source_dir, source_dir, source_dir, include_history=False)
    sources = [{"url": s.url, "path": str(s.path)} for s in available]
    selected = source_files(sources, base, as_of)
    urls = {s["url"] for s in _used_sources(selected)}
    state = cache / "sources.json"
    previous = json.loads(state.read_text()) if state.is_file() else {}
    records = {}
    for item in available:
        if item.url not in urls:
            continue
        print(f"Fonte · {item.path.name}", flush=True)
        records[item.url] = refresh_archive(item, previous.get(item.url, {}), cache / "backups")
    write_json_atomic(state, records)
    write_json_atomic(cache / "source-date.json", {"as_of": as_of})
    return list(records.values())


def sanitize(value):
    if isinstance(value, dict):
        return {k: sanitize(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(x) for x in value]
    if pd.isna(value):
        return None
    return value.item() if hasattr(value, "item") else value


def validate_windows(data):
    """Confere também os períodos que só aparecem após mudar os seletores da aba."""
    windows = product(data["offers"], data["ranking"]["registrations"])
    # A validação estrutural de build_pages também recusa edições sem janelas.
    for offer, registration in list(windows) or [(None, None)]:
        validate_exports(build_pages(data, offer_window=offer, reg_window=registration))


def build(data_dir, records, cache, *, as_of, online, output):
    sources = source_files(records, ComparisonCut.from_data_dir(data_dir).competence, as_of)
    def check_inputs():
        for record in _used_sources(sources):
            if not record.get("sha256") or file_sha256(Path(record["path"])) != record["sha256"]:
                raise ValueError("Arquivo de entrada mudou durante a atualização.")

    check_inputs()
    data = sanitize(make_dataset(data_dir, sources, cache, as_of=as_of, online=online))
    serialized = json.loads(json.dumps(data, allow_nan=False))
    validate_windows(serialized)
    if output.is_file():
        previous = json.loads(output.read_text())
        for key, get_date in [("consulta", lambda r: r["as_of"]), ("cadastro", lambda r: r["taxonomy_date"]),
                              ("CVM", lambda r: r["meta"]["comp"]), ("ofertas", lambda r: r["offers_comp"]),
                              ("SGS", lambda r: r["credit"][-1]["competencia"]),
                              ("ranking", lambda r: r["ranking"]["comp"]), ("boletim", lambda r: r["bulletin_comp"])]:
            if get_date(previous) > get_date(serialized):
                raise ValueError(f"Recusa de retrocesso no corte de {key}.")
    check_inputs()
    write_json_atomic(output, serialized)
    output.chmod(0o644)
    return serialized


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT / "data/industry_study")
    parser.add_argument("--cache", type=Path, default=ROOT / ".cache/industry-setorial")
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--offline", action="store_true", help="usa os arquivos já consultados no cache")
    parser.add_argument("--records", type=Path, help="manifesto privado de fontes oficiais congeladas")
    parser.add_argument("--check-only", action="store_true", help="valida o arquivo atual, sem acessar a rede")
    args = parser.parse_args(argv)
    output = args.output or args.data_dir / FILENAME
    args.cache.mkdir(parents=True, exist_ok=True)
    with (args.cache / "setorial.lock").open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.check_only:
            data = json.loads(output.read_text())
            validate_windows(data)
        else:
            as_of = (args.as_of or date.today()).isoformat()
            if args.offline:
                saved = args.cache / "source-date.json"
                if args.as_of is None and (args.records or not saved.exists()):
                    parser.error("Para fontes sem data preservada informe --as-of AAAA-MM-DD.")
                if not args.records and saved.exists():
                    archived = json.loads(saved.read_text())["as_of"]
                    if args.as_of and as_of != archived:
                        raise ValueError("A data solicitada diverge da consulta salva.")
                    as_of = archived
            if args.records or args.offline:
                records = list(json.loads((args.records or args.cache / "sources.json").read_text()).values())
            else:
                records = refresh(args.cache, args.data_dir, as_of)
            data = build(args.data_dir, records, args.cache, as_of=as_of, online=not args.offline, output=output)
        print(f"{output} · PL {data['meta']['comp']} · BCB {data['credit'][-1]['competencia']} "
              f"· CVM {data['offers_comp']} · Boletim {data['bulletin_comp']} · ranking {data['ranking']['comp']}")


if __name__ == "__main__":
    main()
