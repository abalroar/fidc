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
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from services.documentary_facts import load_facts  # noqa: E402
from services.fundonet_client import REGULAMENTO_CATEGORIA_ID, FundosNetClient  # noqa: E402
from services.regulation_versions import VERSIONS_PATH, newest_regulation, regulation_status  # noqa: E402


def registered_funds(path: Path = ROOT / "portfolios.json") -> dict[str, str]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    portfolios = payload if isinstance(payload, list) else payload.get("portfolios", [])
    return {"".join(filter(str.isdigit, str(fund["cnpj"]))): str(fund.get("name") or fund.get("display_name") or fund["cnpj"])
            for portfolio in portfolios for fund in portfolio.get("funds", ())}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cnpj", nargs="*", help="only these funds (the others keep their last result)")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    names = registered_funds()
    wanted = ["".join(filter(str.isdigit, value)) for value in args.cnpj] or sorted(names)
    previous = json.loads(VERSIONS_PATH.read_text(encoding="utf-8")) if VERSIONS_PATH.exists() else {}
    funds, failures = dict(previous.get("funds", {})), []
    today, last_full = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat(), str(previous.get("checked") or "")

    def query(cnpj: str):
        try:
            return cnpj, newest_regulation(FundosNetClient().listar_documentos(cnpj, categoria_id=REGULAMENTO_CATEGORIA_ID)), None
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
                "source": "Fundos.NET · listagem pública de documentos · categoria Regulamento", "funds": dict(sorted(funds.items()))}
    VERSIONS_PATH.write_text(json.dumps(versions, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    status = {cnpj: regulation_status(cnpj, facts=load_facts(cnpj), versions=versions) for cnpj in wanted}
    for title, selected in (("Regulamento mais novo que a leitura", [c for c, s in status.items() if s.newer]),
                            ("Sem leitura revisada", [c for c, s in status.items() if not s.read])):
        print(f"{title}: {len(selected)}")
        for cnpj in selected:
            print(f"  {cnpj} · {names.get(cnpj, '')} · {status[cnpj].latest_label or 'sem regulamento público'}")
    for failure in failures:
        print(f"Falha na consulta · {failure}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
