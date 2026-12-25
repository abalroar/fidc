"""Gera o PPT completo de carteiras fora do Streamlit, como a página faz.

Uso (da raiz do repositório):
    python scripts/render_portfolio_decks.py OUT_DIR "Nome da carteira" [...]
    python scripts/render_portfolio_decks.py OUT_DIR --all
    python scripts/render_portfolio_decks.py --jobs 4 OUT_DIR --all

``--jobs N`` divide as carteiras entre N processos, as maiores primeiro. Cada
processo pode chegar a 2 GB na "Carteira 1": use no máximo RAM livre / 2 GB.

Variáveis de ambiente:
    CACHE=<dir>      cache privado opcional, fora de OUT_DIR, apenas de origem confiável
    FETCH_ONLY=1     só carrega e guarda a análise (CVM), sem gerar o PPT
    PLACEMENT=...    "appendix" (padrão) ou "inline"
    MONTHS=13        compatibilidade com a janela visual antiga (inclui a âncora)

Use --months 24 --through 2026-11 para 24 meses e o mês de comparação anual.
Cada ID tem arquivo próprio. O índice do lote fica em manifest.json.

Serve para comparar o deck antes/depois de uma mudança: carregue uma vez
(FETCH_ONLY) e gere com cada versão do código usando o mesmo CACHE.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import date, datetime
import hashlib
import json
import logging
import multiprocessing
import os
import pickle
import sys
import time
import unicodedata
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
if __name__ in ("__main__", "__mp_main__"):
    logging.disable(logging.WARNING)

from services.ime_period import (  # noqa: E402
    PERIOD_PRESET_OPTIONS, build_custom_period, build_preset_period, current_default_end_month, display_month_count_for_period, shift_month,
)
from services.portfolio_supplements import standalone_kind  # noqa: E402
from services.portfolio_supplement_ppt import build_standalone_pptx  # noqa: E402
from services.meli_credit_research import build_meli_research_outputs  # noqa: E402
from services.portfolio_presentation_context import build_portfolio_presentation_context  # noqa: E402
from services.portfolio_store import PortfolioRecord  # noqa: E402
from tabs import portfolio_page as pp  # noqa: E402
from tabs import tab_mercado_livre as somatorio_tab  # noqa: E402


def _analysis(record, period, visual_months=None):
    analysis = pp._load_portfolio_analysis_data(selected_portfolio=record, period=period)
    calc = analysis.outputs
    available = somatorio_tab._available_competencia_months(calc.consolidated_monthly)
    if not available:
        raise pp.PortfolioAnalysisUnavailable(message="Sem dados mensais nessa janela.")
    # Bound by calendar month. A hole never pulls a much older period into a window.
    count = visual_months or display_month_count_for_period(period)
    start = period.start_month if period.mode == "custom" else shift_month(available[-1], 1 - count)
    months = somatorio_tab._continuous_months(max(available[0], start), available[-1])
    display = somatorio_tab._filter_outputs_by_competencia_months(
        calc, months=months, label=somatorio_tab._display_month_range_label(months), mode="Customizado")
    context = build_portfolio_presentation_context(analysis=replace(analysis, outputs=display), portfolio=record, period=period)
    analysis = replace(analysis, scopes=tuple(
        replace(s, position_competence=getattr(s.dashboard, "latest_competencia", "N/D"), snapshot_dashboard=s.dashboard)
        for s in analysis.scopes), reference_context=context)
    analysis = pp._filter_analysis_dashboards_to_outputs(analysis, display)
    monitor = somatorio_tab._build_credit_monitor_for_display(outputs=calc, display_outputs=display)
    return replace(analysis, outputs=display, monitor_outputs=monitor, research_outputs=build_meli_research_outputs(monitor))


def _atomic(path: Path, payload: bytes) -> None:
    handle = NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _private_cache(cache: Path, out: Path) -> None:
    """Serialized objects are executable. Only opt in to a trusted local cache."""
    if cache.resolve().is_relative_to(out.resolve()) or cache.is_symlink():
        raise ValueError("Use um CACHE privado, separado da pasta de exportação.")
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = cache.stat()
    if hasattr(os, "getuid") and (info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise ValueError("O CACHE deve pertencer ao usuário e não pode admitir gravação por terceiros.")


def _cache_key(record, period, visual_months, today):
    from services.mercado_livre_dashboard import CALCULATION_SCHEMA_VERSION
    from tabs.tab_fidc_ime import DASHBOARD_SCHEMA_VERSION

    selection = (4, CALCULATION_SCHEMA_VERSION, DASHBOARD_SCHEMA_VERSION, sys.version_info[:2], record.id, record.name, [f.to_dict() for f in record.funds],
                 period.cache_key, period.mode, visual_months or display_month_count_for_period(period), today)
    return hashlib.sha256(json.dumps(selection, sort_keys=True).encode()).hexdigest()


def _cached_analysis(record, period, args):
    if not args.cache:
        return _analysis(record, period, args.visual_months), False
    key = _cache_key(record, period, args.visual_months, args.today)
    cache = args.cache / (key + ".analysis.pkl")
    if not args.refresh and cache.is_file() and not cache.is_symlink():
        info = cache.stat()
        if not hasattr(os, "getuid") or (info.st_uid == os.getuid() and not info.st_mode & 0o077):
            try:
                with cache.open("rb") as stream:
                    stored_key, analysis = pickle.load(stream)
                if stored_key == key and isinstance(analysis, pp.PortfolioAnalysisData):
                    return analysis, True
            except (OSError, ValueError, TypeError, AttributeError, ImportError, EOFError, pickle.UnpicklingError):
                pass  # incompatible/corrupt cache: rebuild
    analysis = _analysis(record, period, args.visual_months)
    _atomic(cache, pickle.dumps((key, analysis), protocol=pickle.HIGHEST_PROTOCOL))
    return analysis, False


def _tokens(records):
    """Derive filenames from the complete catalogue, even for a named subset."""
    if any(not isinstance(p.get("id"), str) or not p["id"].strip() for p in records):
        raise ValueError("Cada carteira precisa de um ID.")
    bases = {p["id"]: pp._safe_file_token(unicodedata.normalize("NFC", p["name"]))[:70] for p in records}
    if len(bases) != len(records):
        raise ValueError("Os IDs de carteira precisam ser únicos e preenchidos.")
    counts = Counter(bases.values())
    result = {}
    for data in records:
        ident = data["id"]
        name = bases[ident]
        if counts[name] > 1:
            suffix = hashlib.sha256(ident.encode()).hexdigest()[:10]
            name += "_" + suffix
        result[ident] = name
    if len(set(result.values())) != len(result):
        raise ValueError("Nomes de arquivos coincidentes. Confira os IDs do cadastro.")
    return result


def _render(payload, token, period, args):
    from services.portfolio_supplements import fiagro_positions, special_status

    started = time.monotonic()
    item = {"id": payload["id"], "name": payload["name"], "status": "error", "warnings": []}
    try:
        record = PortfolioRecord.from_dict(payload)
        item["fund_count"] = len(record.funds)
        kind = standalone_kind(record, period)
        if not kind:
            try:
                analysis, item["cache_hit"] = _cached_analysis(record, period, args)
            except pp.PortfolioAnalysisUnavailable:
                kind = standalone_kind(record, period, include_partial=True)
                if not kind:
                    raise
                item["warnings"].append("Histórico parcial de FIAGRO. Não foi possível carregar uma série de FIDC.")
        item["type"] = kind or "fidc"
        positions = fiagro_positions(record, period)
        if positions:
            item["fiagro"] = {cnpj: [p["month"].isoformat() for p in history] for cnpj, history in positions.items()}
        unusual = {f.cnpj: text for f in record.funds if (text := special_status(f.cnpj))}
        if unusual:
            item["register"] = unusual
        if kind == "fiagro":
            item["months"] = item["fiagro"][record.funds[0].cnpj]
        elif not kind:
            item["months"] = list(analysis.outputs.metadata.get("display_period_months", []))
            item["funds_with_reports"] = sum(not f.empty for f in analysis.outputs.fund_monthly.values())
            if positions:
                item["warnings"].append(f"{len(positions)} classe(s) de FIAGRO em separado, fora dos totais de FIDC.")
        if item.get("months") and item["months"][-1] < period.end_month.isoformat():
            label = "FIAGRO" if kind else "FIDC"
            item["warnings"].append(f"Última competência de {label} em {item['months'][-1][:7]}.")
        if args.fetch_only:
            item["status"] = "loaded"
        else:
            if kind:
                data = build_standalone_pptx(record, period)
            else:
                prepared = pp._prepare_complete_portfolio_pptx(
                    analysis=analysis, selected_portfolio=record, period=period, table_placement=args.placement,
                )
                data = prepared.data
                item["warnings"].extend(prepared.warnings)
            target = args.out / f"{token}.pptx"
            _atomic(target, data)
            item.update(status="ok", file=target.name, sha256=hashlib.sha256(data).hexdigest())
    except Exception as exc:  # noqa: BLE001 — collect independent failures and return a nonzero batch exit.
        item["error"] = f"{type(exc).__name__}: {exc}"
        if not args.fetch_only and (args.out / f"{token}.pptx").exists():
            item["warnings"].append("Já existe um arquivo de outra execução. Ele não faz parte deste lote.")
    item["seconds"] = round(time.monotonic() - started, 1)
    return item


def _period(end, months):
    """Explicit presets use the page semantics. MONTHS counts the actual columns."""
    if months is not None or not os.environ.get("MONTHS"):
        return build_preset_period(end_month=end, months=months or 12)
    count = int(os.environ["MONTHS"])
    if not 1 <= count <= max(PERIOD_PRESET_OPTIONS) + 1:
        raise ValueError("MONTHS deve estar entre 1 e 37.")
    for size in PERIOD_PRESET_OPTIONS:
        candidate = build_preset_period(end_month=end, months=size)
        if display_month_count_for_period(candidate) == count:
            return candidate
    return build_custom_period(start_month=shift_month(end, 1 - count), end_month=end)


def main(argv):
    parser = argparse.ArgumentParser(description="Gera os PowerPoints de carteiras e um índice por ID.")
    parser.add_argument("--jobs", type=int, default=1, help="número de processos em paralelo")
    parser.add_argument("--all", action="store_true", help="inclui cada ID do cadastro, inclusive os homônimos")
    parser.add_argument("--months", type=int, choices=PERIOD_PRESET_OPTIONS, help="janela da tela, em meses (padrão: 12)")
    parser.add_argument("--through", help="última competência AAAA-MM (padrão: último mês fechado)")
    parser.add_argument("--portfolios", type=Path, default=os.environ.get("PORTFOLIOS", "portfolios.json"))
    parser.add_argument("--cache", type=Path, default=os.environ.get("CACHE") or None,
                        help="diretório de cache local de confiança, fora do destino dos arquivos")
    parser.add_argument("--refresh", action="store_true", help="ignora análises salvas pelo lote")
    parser.add_argument("--fetch-only", action="store_true", default=os.environ.get("FETCH_ONLY") == "1")
    parser.add_argument("--placement", choices=("appendix", "inline"), default=os.environ.get("PLACEMENT", "appendix"))
    parser.add_argument("out", type=Path)
    parser.add_argument("names", nargs="*", help="nomes ou IDs exatos")
    args = parser.parse_intermixed_args(argv[1:])
    if args.jobs < 1 or args.all == bool(args.names):
        parser.error("Escolha --all ou informe nomes/IDs. O número de processos deve ser positivo.")
    if args.fetch_only and not args.cache:
        parser.error("--fetch-only requer --cache ou CACHE para guardar a análise.")
    args.today = datetime.now(ZoneInfo("America/Sao_Paulo")).date().isoformat()
    try:
        end = date.fromisoformat(args.through + "-01") if args.through else current_default_end_month(date.fromisoformat(args.today))
        period = _period(end, args.months)
        args.visual_months = display_month_count_for_period(period)
        args.out.mkdir(parents=True, exist_ok=True)
        if args.cache:
            _private_cache(args.cache, args.out)
        raw = json.loads(args.portfolios.read_text(encoding="utf-8"))
        records = raw if isinstance(raw, list) else raw["portfolios"]
        if not records:
            raise ValueError("Cadastro sem carteiras.")
        tokens = _tokens(records)
    except (ValueError, TypeError, OSError, KeyError) as exc:
        parser.error(str(exc))
    chosen = {}
    if args.all:
        chosen = {p["id"]: p for p in records}
    for name in args.names:
        hits = [p for p in records if p["id"] == name] or [p for p in records if p["name"] == name]
        if not hits:
            parser.error(f"Carteira não encontrada: {name}")
        chosen.update((p["id"], p) for p in hits)

    results = {}

    def consume(item):
        results[item["id"]] = item
        flag = "FAIL" if item["status"] == "error" else "OK"
        print(f"{flag} {item['name']} · {item.get('file', item.get('error', item['status']))}", flush=True)

    if args.jobs == 1:
        for p in chosen.values():
            consume(_render(p, tokens[p["id"]], period, args))
    else:
        ordering = sorted(chosen.values(), key=lambda p: len(p.get("funds", [])), reverse=True)
        with ProcessPoolExecutor(args.jobs, mp_context=multiprocessing.get_context("spawn")) as pool:
            futures = {pool.submit(_render, p, tokens[p["id"]], period, args): p for p in ordering}
            for future in as_completed(futures):
                try:
                    consume(future.result())
                except Exception as exc:  # noqa: BLE001 — worker may have been stopped by the operating system.
                    p = futures[future]
                    consume({"id": p["id"], "name": p["name"], "status": "error", "error": str(exc)})
    manifest = {"schema": 1, "date": args.today, "period": period.label, "placement": args.placement,
                "display_months": args.visual_months,
                "portfolios": [results[ident] for ident in chosen]}
    index = "fetch.json" if args.fetch_only else "manifest.json"
    _atomic(args.out / index, (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return int(any(item["status"] == "error" for item in results.values()))


if __name__ == "__main__":
    sys.exit(main(sys.argv))
