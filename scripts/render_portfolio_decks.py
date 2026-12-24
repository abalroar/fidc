"""Gera o PPT completo de carteiras fora do Streamlit, como a página faz.

Uso (da raiz do repositório):
    python scripts/render_portfolio_decks.py OUT_DIR "Nome da carteira" [...]
    python scripts/render_portfolio_decks.py OUT_DIR --all
    python scripts/render_portfolio_decks.py --jobs 4 OUT_DIR --all

``--jobs N`` divide as carteiras entre N processos, as maiores primeiro. Cada
processo pode chegar a 2 GB na "Carteira 1": use no máximo RAM livre / 2 GB.

Variáveis de ambiente:
    CACHE=<dir>      onde guardar/ler a análise carregada (.analysis.pkl); padrão OUT_DIR
    FETCH_ONLY=1     só carrega e guarda a análise (CVM), sem gerar o PPT
    PLACEMENT=...    "appendix" (padrão) ou "inline"
    MONTHS=13        competências exibidas (janela visual)

Serve para comparar o deck antes/depois de uma mudança: carregue uma vez
(FETCH_ONLY) e gere com cada versão do código usando o mesmo CACHE.
"""
import argparse
import json
import logging
import multiprocessing
import os
import pickle
import sys
import time
import traceback
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
logging.disable(logging.WARNING)
warnings.filterwarnings("ignore")

from services.ime_period import build_preset_period, current_default_end_month  # noqa: E402
from services.meli_credit_research import build_meli_research_outputs  # noqa: E402
from services.portfolio_presentation_context import build_portfolio_presentation_context  # noqa: E402
from services.portfolio_store import PortfolioFund, PortfolioRecord  # noqa: E402
from tabs import portfolio_page as pp  # noqa: E402
from tabs import tab_mercado_livre as somatorio_tab  # noqa: E402


def _analysis(record, period):
    analysis = pp._load_portfolio_analysis_data(selected_portfolio=record, period=period)
    calc = analysis.outputs
    available = somatorio_tab._available_competencia_months(calc.consolidated_monthly)
    months = available[-int(os.environ.get("MONTHS", "13")):]
    display = somatorio_tab._filter_outputs_by_competencia_months(
        calc, months=months, label=somatorio_tab._display_month_range_label(months), mode="Customizado")
    context = build_portfolio_presentation_context(analysis=replace(analysis, outputs=display), portfolio=record, period=period)
    analysis = replace(analysis, scopes=tuple(
        replace(s, position_competence=getattr(s.dashboard, "latest_competencia", "N/D"), snapshot_dashboard=s.dashboard)
        for s in analysis.scopes), reference_context=context)
    analysis = pp._filter_analysis_dashboards_to_outputs(analysis, display)
    monitor = somatorio_tab._build_credit_monitor_for_display(outputs=calc, display_outputs=display)
    return replace(analysis, outputs=display, monitor_outputs=monitor, research_outputs=build_meli_research_outputs(monitor))


def _render(p, out, cache_dir, period):
    """Gera uma carteira e devolve a linha de resultado; uma falha não interrompe as outras."""

    name = p["name"]
    started = time.time()
    try:
        record = PortfolioRecord(id=p["id"], name=name, funds=tuple(PortfolioFund.from_dict(f) for f in p["funds"]),
                                 created_at=p.get("created_at", ""), updated_at=p.get("updated_at", ""))
        token = pp._safe_file_token(name)
        cache = cache_dir / f"{token}.analysis.pkl"
        if cache.exists():
            analysis = pickle.loads(cache.read_bytes())
        else:
            analysis = _analysis(record, period)
            cache.write_bytes(pickle.dumps(analysis))
        if os.environ.get("FETCH_ONLY"):
            return f"OK {name} {time.time() - started:.0f}s fetched"
        kwargs = {"table_placement": os.environ["PLACEMENT"]} if os.environ.get("PLACEMENT") else {}
        prepared = pp._prepare_complete_portfolio_pptx(analysis=analysis, selected_portfolio=record, period=period, **kwargs)
        (out / f"{token}.pptx").write_bytes(prepared.data)
        return f"OK {name} {time.time() - started:.0f}s warnings={len(prepared.warnings)}"
    except Exception as exc:  # noqa: BLE001 — one basket never stops the batch.
        traceback.print_exc(limit=3)
        return f"FAIL {name}: {type(exc).__name__}: {exc}"


def main(argv):
    parser = argparse.ArgumentParser(description="Gera o PPT completo de carteiras fora do Streamlit.")
    parser.add_argument("--jobs", type=int, default=1, help="processos em paralelo (padrão: 1)")
    parser.add_argument("--all", action="store_true", help="todas as carteiras")
    parser.add_argument("out", type=Path)
    parser.add_argument("names", nargs="*")
    args = parser.parse_intermixed_args(argv[1:])

    args.out.mkdir(parents=True, exist_ok=True)
    cache_dir = Path(os.environ.get("CACHE", args.out))
    cache_dir.mkdir(parents=True, exist_ok=True)
    data = json.loads(Path(os.environ.get("PORTFOLIOS", "portfolios.json")).read_text())
    records = {p["name"]: p for p in data["portfolios"]}
    chosen = [records[name] for name in (records if args.all else args.names)]
    period = build_preset_period(end_month=current_default_end_month(), months=12)
    if args.jobs <= 1:
        for p in chosen:
            print(_render(p, args.out, cache_dir, period), flush=True)
        return

    chosen.sort(key=lambda p: len(p["funds"]), reverse=True)
    with ProcessPoolExecutor(args.jobs, mp_context=multiprocessing.get_context("spawn")) as pool:
        futures = {pool.submit(_render, p, args.out, cache_dir, period): p["name"] for p in chosen}
        for future in as_completed(futures):
            try:
                print(future.result(), flush=True)
            except Exception as exc:  # noqa: BLE001 — processo morto, em geral por falta de memória.
                print(f"FAIL {futures[future]}: {type(exc).__name__}: {exc}", flush=True)


if __name__ == "__main__":
    main(sys.argv)
