from __future__ import annotations

import csv
from dataclasses import dataclass, replace
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import shutil
import threading
import time
from typing import Any, Iterable
from urllib import error, request
import uuid
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

import pandas as pd

from services.fundonet_export import build_excel_from_csvs
from services.fundonet_errors import NoDocumentsFoundError
from services.fundonet_service import InformeMensalResult, InformeMensalService


IME_CACHE_SCHEMA_VERSION = 1
DEFAULT_RUNTIME_CACHE_ROOT = Path(".cache/fundonet-ime")
DEFAULT_PORTABLE_CACHE_ROOT = Path("data/ime_cache/fundonet-ime")
REMOTE_CACHE_BASE_URL_ENV = "FIDC_IME_CACHE_BASE_URL"
MISSING_COMPETENCE_REFRESH_TTL_SECONDS = 24 * 60 * 60
# Espera antes de repetir uma busca que falhou. Uma queda passageira se resolve na
# próxima visita; um documento sempre inválido na origem cai para uma busca por dia.
FAILED_REFRESH_RETRY_SECONDS = (60, 5 * 60, 30 * 60, 2 * 60 * 60, 12 * 60 * 60, 24 * 60 * 60)
# Quantas buscas seguidas podem perder o mesmo mês já salvo antes de valerem no lugar do cache.
# Sem limite, um documento retificado e ilegível seguraria para sempre os meses novos.
KEEP_CACHE_FAILED_REFRESHES = 3
REFRESH_STATE_FILENAME = "refresh_state.json"
_DASHBOARD_FILE_ATTRS = ("wide_csv_path", "listas_csv_path", "docs_csv_path")
_CACHE_WRITE_LOCK = threading.RLock()
REQUIRED_CACHE_FILE_KEYS = {
    "docs_csv_path",
    "contas_csv_path",
    "listas_csv_path",
    "wide_csv_path",
    "excel_path",
    "audit_json_path",
    "audit_csv_path",
}


@dataclass(frozen=True)
class CachedInformeLoad:
    result: InformeMensalResult
    cache_key: str
    cache_dir: Path
    cache_status: str
    cache_source: str = ""
    source_refresh_attempted: bool = False
    # Preenchidos quando a última busca falhou: hora da próxima tentativa e se faltou
    # confirmar na fonte o que já foi publicado.
    refresh_retry_at: float = 0.0
    source_unverified: bool = False


@dataclass(frozen=True)
class CachedInformeProbe:
    cache_key: str
    cache_dir: Path
    manifest_path: Path
    is_cached: bool
    cache_status: str = "miss"
    cache_source: str = ""
    requested_cache_key: str = ""
    source_refresh_attempted: bool = False


def missing_competence_refresh_reason(
    cached,  # noqa: ANN001
    *,
    missing_competences: list[str],
    now_timestamp: float | None = None,
) -> str:
    """Decide whether an incomplete cached period should query Fundos.NET again."""

    docs_df = getattr(getattr(cached, "result", None), "docs_df", None)
    return _refresh_reason(
        cache_status=str(getattr(cached, "cache_status", "") or ""),
        cache_dir=Path(getattr(cached, "cache_dir", "") or ""),
        source_refresh_attempted=bool(getattr(cached, "source_refresh_attempted", False)),
        refresh_retry_at=float(getattr(cached, "refresh_retry_at", 0.0) or 0.0),
        missing_competences=missing_competences,
        failed_competences=failed_document_competences(docs_df),
        now_timestamp=now_timestamp,
    )


def _refresh_reason(
    *,
    cache_status: str,
    cache_dir: Path,
    source_refresh_attempted: bool,
    refresh_retry_at: float,
    missing_competences: list[str],
    failed_competences: list[str],
    now_timestamp: float | None = None,
) -> str:
    if not missing_competences or cache_status in {"miss", "refresh"}:
        return ""
    now = now_timestamp if now_timestamp is not None else time.time()
    if now < refresh_retry_at:
        return ""
    if set(missing_competences) & set(failed_competences):
        return "cache_requested_competencies_failed_to_load"
    if cache_status in {"partial_hit", "github_cache_partial"}:
        return "cache_partial_or_compatible_missing_requested_competencies"
    if not source_refresh_attempted:
        return "cache_missing_requested_competencies_without_prior_source_refresh"
    if refresh_retry_at:
        return "cache_previous_source_refresh_failed"
    manifest_path = cache_dir / "manifest.json"
    try:
        cache_age_seconds = now - manifest_path.stat().st_mtime
    except OSError:
        return ""
    if cache_age_seconds >= MISSING_COMPETENCE_REFRESH_TTL_SECONDS:
        return "cache_missing_requested_competencies_stale_after_prior_refresh"
    return ""


def failed_document_competences(docs_df: pd.DataFrame | None) -> list[str]:
    """Competências publicadas cujo documento não pôde ser baixado ou lido."""

    if docs_df is None or docs_df.empty or not {"competencia", "processamento"}.issubset(docs_df.columns):
        return []
    status = docs_df["processamento"].astype(str)
    competencias = docs_df["competencia"].astype(str)
    loaded = set(competencias[status == "ok"])
    return [value for value in dict.fromkeys(competencias[status == "erro"]) if value not in loaded]


def informe_files_signature(paths: Iterable[Path | str]) -> tuple[tuple[int, int], ...]:
    """Tamanho e mtime_ns: mudam sempre que um informe é regravado no mesmo caminho."""

    stats = [Path(path).stat() for path in paths]
    return tuple((item.st_size, item.st_mtime_ns) for item in stats)


def _file_signature(path: Path | str | None) -> list[int] | None:
    try:
        return list(informe_files_signature([path])[0])
    except (OSError, TypeError):
        return None


def informe_source_record(cached: CachedInformeLoad, *, not_loaded: Iterable[str] = ()) -> dict[str, Any]:
    """Registro serializável dos arquivos IME usados, guardado junto das saídas derivadas."""

    return {
        "cache_dir": str(cached.cache_dir),
        "files": {attr: _file_signature(getattr(cached.result, attr, None)) for attr in _DASHBOARD_FILE_ATTRS},
        "failed_competencias": failed_document_competences(cached.result.docs_df),
        "not_loaded_competencias": list(not_loaded),
    }


def informe_source_is_current(
    source: dict[str, Any],
    *,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    now_timestamp: float | None = None,
) -> bool:
    """Diz se uma saída derivada ainda reflete o informe em disco e nada há a buscar na fonte."""

    cache_dir = Path(str(source.get("cache_dir") or ""))
    manifest = _read_cache_manifest(cache_dir / "manifest.json")
    files = _resolve_cache_files(cache_dir=cache_dir, manifest=manifest) if manifest is not None else None
    if manifest is None or files is None:
        return False
    recorded = source.get("files") or {}
    if any(_file_signature(files[attr]) != recorded.get(attr) for attr in _DASHBOARD_FILE_ATTRS):
        return False
    failed = [str(value) for value in source.get("failed_competencias") or []]
    missing = _missing_after_first_published(
        [str(value) for value in manifest.get("competencias") or []],
        failed_competences=failed,
        data_inicial=data_inicial,
        data_final=data_final,
    )
    cache_key = _build_cache_key(cnpj_fundo=cnpj_fundo, data_inicial=data_inicial, data_final=data_final)
    return not _refresh_reason(
        cache_status="hit" if cache_dir.name == cache_key else "partial_hit",
        cache_dir=cache_dir,
        source_refresh_attempted=bool(manifest.get("source_refresh_attempted")),
        refresh_retry_at=_refresh_state_fields(cache_dir, cache_dir.parent / cache_key)["refresh_retry_at"],
        missing_competences=missing,
        failed_competences=failed,
        now_timestamp=now_timestamp,
    )


def _missing_after_first_published(
    competencias: list[str], *, failed_competences: list[str], data_inicial: date, data_final: date
) -> list[str]:
    """Meses não carregados, sem contar os anteriores ao primeiro informe do fundo."""

    found = set(competencias)
    published = found | set(failed_competences)
    labels: list[str] = []
    year, month = data_inicial.year, data_inicial.month
    while (year, month) <= (data_final.year, data_final.month):
        labels.append(f"{month:02d}/{year}")
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    first = next((index for index, label in enumerate(labels) if label in published), 0)
    return [label for label in labels[first:] if label not in found]


def load_or_extract_informe(
    *,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    service: InformeMensalService | None = None,
    cache_root: Path | None = None,
    portable_cache_root: Path | None = None,
    remote_cache_base_url: str | None = None,
    force_refresh: bool = False,
    progress_callback=None,  # noqa: ANN001
) -> CachedInformeLoad:
    cache_key = _build_cache_key(cnpj_fundo=cnpj_fundo, data_inicial=data_inicial, data_final=data_final)
    runtime_cache_root = (cache_root or DEFAULT_RUNTIME_CACHE_ROOT).resolve()
    cache_dir = runtime_cache_root / cache_key
    manifest_path = cache_dir / "manifest.json"

    if not force_refresh:
        cached = _load_cached_result(
            cache_dir=cache_dir,
            manifest_path=manifest_path,
            cache_key=cache_key,
            cache_status="hit",
            cache_source="runtime",
        )
        if cached is not None:
            return _with_refresh_retry(cached, requested_dir=cache_dir)

        cached = _load_portable_cached_result(
            cache_key=cache_key,
            cnpj_fundo=cnpj_fundo,
            data_inicial=data_inicial,
            data_final=data_final,
            runtime_cache_root=runtime_cache_root,
            portable_cache_root=portable_cache_root,
            remote_cache_base_url=remote_cache_base_url,
        )
        if cached is not None:
            return _with_refresh_retry(cached, requested_dir=cache_dir)

    runtime_service = service or InformeMensalService()
    try:
        fresh = runtime_service.run(
            cnpj_fundo=cnpj_fundo,
            data_inicial=data_inicial,
            data_final=data_final,
            progress_callback=progress_callback,
        )
    except Exception as exc:
        if force_refresh:
            # Quem força a atualização já tem dados salvos: espaça a próxima tentativa.
            _register_failed_refresh(cache_dir, source_unverified=not isinstance(exc, NoDocumentsFoundError))
        raise
    _persist_result_to_cache(
        result=fresh,
        cache_dir=cache_dir,
        manifest_path=manifest_path,
        cache_key=cache_key,
        cnpj_fundo=cnpj_fundo,
        data_inicial=data_inicial,
        data_final=data_final,
    )
    # Tudo já foi copiado para o cache; a pasta temporária deixaria uns 10 MB por fundo no disco.
    shutil.rmtree(fresh.workspace_dir, ignore_errors=True)
    cache_status = "refresh" if force_refresh else "miss"
    cached = _load_cached_result(
        cache_dir=cache_dir,
        manifest_path=manifest_path,
        cache_key=cache_key,
        cache_status=cache_status,
        cache_source="fundonet",
    )
    if cached is None:
        raise RuntimeError("Falha ao reconstruir a extração a partir do cache persistido.")
    return CachedInformeLoad(
        result=cached.result,
        cache_key=cached.cache_key,
        cache_dir=cached.cache_dir,
        cache_status=cache_status,
        cache_source="fundonet",
        source_refresh_attempted=True,
        **_refresh_state_fields(cache_dir),
    )


def peek_cached_informe(
    *,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    cache_root: Path | None = None,
    portable_cache_root: Path | None = None,
) -> CachedInformeProbe:
    cache_key = _build_cache_key(cnpj_fundo=cnpj_fundo, data_inicial=data_inicial, data_final=data_final)
    runtime_cache_root = (cache_root or DEFAULT_RUNTIME_CACHE_ROOT).resolve()
    cache_dir = runtime_cache_root / cache_key
    manifest_path = cache_dir / "manifest.json"
    if _is_cache_complete(cache_dir=cache_dir, manifest_path=manifest_path):
        return CachedInformeProbe(
            cache_key=cache_key,
            cache_dir=cache_dir,
            manifest_path=manifest_path,
            is_cached=True,
            cache_status="hit",
            cache_source="runtime",
            requested_cache_key=cache_key,
            source_refresh_attempted=bool((_read_cache_manifest(manifest_path) or {}).get("source_refresh_attempted")),
        )
    portable_root = _portable_cache_root_path(portable_cache_root)
    if portable_root is not None:
        portable_dir = portable_root / cache_key
        portable_manifest_path = portable_dir / "manifest.json"
        if _is_cache_complete(cache_dir=portable_dir, manifest_path=portable_manifest_path):
            return CachedInformeProbe(
                cache_key=cache_key,
                cache_dir=portable_dir,
                manifest_path=portable_manifest_path,
                is_cached=True,
                cache_status="github_cache",
                cache_source="portable_dir",
                requested_cache_key=cache_key,
                source_refresh_attempted=bool((_read_cache_manifest(portable_manifest_path) or {}).get("source_refresh_attempted")),
            )
        portable_zip = portable_root / f"{cache_key}.zip"
        if _is_cache_zip_complete(portable_zip):
            return CachedInformeProbe(
                cache_key=cache_key,
                cache_dir=cache_dir,
                manifest_path=manifest_path,
                is_cached=True,
                cache_status="github_cache",
                cache_source="portable_zip",
                requested_cache_key=cache_key,
                source_refresh_attempted=bool((_read_cache_zip_manifest(portable_zip) or {}).get("source_refresh_attempted")),
            )
    compatible = _find_compatible_cache_manifest(
        cnpj_fundo=cnpj_fundo,
        data_inicial=data_inicial,
        data_final=data_final,
        search_root=runtime_cache_root,
    )
    if compatible is not None:
        compatible_dir, compatible_manifest = compatible
        return CachedInformeProbe(
            cache_key=str(compatible_manifest.get("cache_key") or cache_key),
            cache_dir=compatible_dir,
            manifest_path=compatible_dir / "manifest.json",
            is_cached=True,
            cache_status="partial_hit",
            cache_source="runtime_compatible",
            requested_cache_key=cache_key,
            source_refresh_attempted=bool(compatible_manifest.get("source_refresh_attempted")),
        )
    if portable_root is not None:
        compatible_package = _find_compatible_portable_package(
            cnpj_fundo=cnpj_fundo,
            data_inicial=data_inicial,
            data_final=data_final,
            portable_root=portable_root,
        )
        if compatible_package is not None:
            package_path, package_manifest = compatible_package
            return CachedInformeProbe(
                cache_key=str(package_manifest.get("cache_key") or cache_key),
                cache_dir=cache_dir,
                manifest_path=manifest_path,
                is_cached=True,
                cache_status="github_cache_partial",
                cache_source=f"portable_index:{package_path.name}",
                requested_cache_key=cache_key,
                source_refresh_attempted=bool(package_manifest.get("source_refresh_attempted")),
            )
    return CachedInformeProbe(
        cache_key=cache_key,
        cache_dir=cache_dir,
        manifest_path=manifest_path,
        is_cached=False,
        requested_cache_key=cache_key,
    )


def _build_cache_key(*, cnpj_fundo: str, data_inicial: date, data_final: date) -> str:
    payload = f"{''.join(ch for ch in str(cnpj_fundo) if ch.isdigit())}|{data_inicial.isoformat()}|{data_final.isoformat()}|{IME_CACHE_SCHEMA_VERSION}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _portable_cache_root_path(portable_cache_root: Path | None) -> Path | None:
    root = portable_cache_root if portable_cache_root is not None else DEFAULT_PORTABLE_CACHE_ROOT
    resolved = root.resolve()
    return resolved if resolved.exists() else None


def _remote_cache_base_url(value: str | None) -> str:
    return str(value or os.environ.get(REMOTE_CACHE_BASE_URL_ENV) or "").strip().rstrip("/")


def materialize_latest_portable_cache_for_cnpj(
    cnpj_fundo: str,
    *,
    runtime_cache_root: Path | None = None,
    portable_cache_root: Path | None = None,
) -> Path | None:
    portable_root = _portable_cache_root_path(portable_cache_root)
    if portable_root is None:
        return None

    requested_cnpj = _normalize_cnpj(cnpj_fundo)
    candidates: list[tuple[tuple[date, int, str], Path, dict[str, object]]] = []
    for package_path, manifest in _iter_portable_package_manifests(portable_root):
        if _normalize_cnpj(manifest.get("cnpj_fundo")) != requested_cnpj:
            continue
        if not _is_cache_zip_complete(package_path):
            continue
        manifest_end = _parse_manifest_month(manifest.get("data_final"))
        if manifest_end is None:
            continue
        competencias = manifest.get("competencias") or []
        competencia_count = len(competencias) if isinstance(competencias, list) else int(manifest.get("competencias") or 0)
        cache_key = str(manifest.get("cache_key") or package_path.stem)
        candidates.append(((manifest_end, competencia_count, cache_key), package_path, manifest))

    if not candidates:
        return None

    _, package_path, manifest = max(candidates, key=lambda item: item[0])
    cache_key = str(manifest.get("cache_key") or package_path.stem)
    target_dir = (runtime_cache_root or DEFAULT_RUNTIME_CACHE_ROOT).resolve() / cache_key
    return target_dir if _extract_cache_zip(package_path, target_dir) else None


def _load_portable_cached_result(
    *,
    cache_key: str,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    runtime_cache_root: Path,
    portable_cache_root: Path | None,
    remote_cache_base_url: str | None,
) -> CachedInformeLoad | None:
    runtime_cache_dir = runtime_cache_root / cache_key
    runtime_manifest_path = runtime_cache_dir / "manifest.json"
    portable_root = _portable_cache_root_path(portable_cache_root)
    if portable_root is not None:
        portable_dir = portable_root / cache_key
        portable_manifest_path = portable_dir / "manifest.json"
        if _is_cache_complete(cache_dir=portable_dir, manifest_path=portable_manifest_path):
            return _load_cached_result(
                cache_dir=portable_dir,
                manifest_path=portable_manifest_path,
                cache_key=cache_key,
                cache_status="github_cache",
                cache_source="portable_dir",
            )
        portable_zip = portable_root / f"{cache_key}.zip"
        if _extract_cache_zip(portable_zip, runtime_cache_dir):
            cached = _load_cached_result(
                cache_dir=runtime_cache_dir,
                manifest_path=runtime_manifest_path,
                cache_key=cache_key,
                cache_status="github_cache",
                cache_source="portable_zip",
            )
            if cached is not None:
                return cached

    remote_base_url = _remote_cache_base_url(remote_cache_base_url)
    if remote_base_url:
        remote_zip = _download_remote_cache_zip(
            cache_key=cache_key,
            runtime_cache_root=runtime_cache_root,
            remote_cache_base_url=remote_base_url,
        )
        if remote_zip is not None and _extract_cache_zip(remote_zip, runtime_cache_dir):
            return _load_cached_result(
                cache_dir=runtime_cache_dir,
                manifest_path=runtime_manifest_path,
                cache_key=cache_key,
                cache_status="github_cache",
                cache_source="remote_zip",
            )
    compatible = _find_compatible_cache_manifest(
        cnpj_fundo=cnpj_fundo,
        data_inicial=data_inicial,
        data_final=data_final,
        search_root=runtime_cache_root,
    )
    if compatible is not None:
        compatible_dir, compatible_manifest = compatible
        compatible_key = str(compatible_manifest.get("cache_key") or compatible_dir.name)
        cached = _load_cached_result(
            cache_dir=compatible_dir,
            manifest_path=compatible_dir / "manifest.json",
            cache_key=compatible_key,
            cache_status="partial_hit",
            cache_source="runtime_compatible",
        )
        if cached is not None:
            return cached
    if portable_root is not None:
        compatible_package = _find_compatible_portable_package(
            cnpj_fundo=cnpj_fundo,
            data_inicial=data_inicial,
            data_final=data_final,
            portable_root=portable_root,
        )
        if compatible_package is not None:
            package_path, package_manifest = compatible_package
            compatible_key = str(package_manifest.get("cache_key") or package_path.stem)
            compatible_cache_dir = runtime_cache_root / compatible_key
            if _extract_cache_zip(package_path, compatible_cache_dir):
                cached = _load_cached_result(
                    cache_dir=compatible_cache_dir,
                    manifest_path=compatible_cache_dir / "manifest.json",
                    cache_key=compatible_key,
                    cache_status="github_cache_partial",
                    cache_source=f"portable_index:{package_path.name}",
                )
                if cached is not None:
                    return cached
    return None


def _find_compatible_cache_manifest(
    *,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    search_root: Path,
) -> tuple[Path, dict[str, object]] | None:
    requested_cnpj = _normalize_cnpj(cnpj_fundo)
    candidates: list[tuple[tuple[int, date, str], Path, dict[str, object]]] = []
    for manifest_path in search_root.glob("*/manifest.json"):
        cache_dir = manifest_path.parent
        manifest = _read_cache_manifest(manifest_path)
        if manifest is None:
            continue
        if not _cache_manifest_matches_request(
            manifest=manifest,
            requested_cnpj=requested_cnpj,
            requested_start=data_inicial,
            requested_end=data_final,
        ):
            continue
        if _resolve_cache_files(cache_dir=cache_dir, manifest=manifest) is None:
            continue
        manifest_start = _parse_manifest_month(manifest.get("data_inicial"))
        if manifest_start is None:
            continue
        candidates.append((_compatible_cache_score(manifest_start, data_inicial, cache_dir.name), cache_dir, manifest))
    if not candidates:
        return None
    _, cache_dir, manifest = min(candidates, key=lambda item: item[0])
    return cache_dir, manifest


def _find_compatible_portable_package(
    *,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
    portable_root: Path,
) -> tuple[Path, dict[str, object]] | None:
    requested_cnpj = _normalize_cnpj(cnpj_fundo)
    candidates: list[tuple[tuple[int, date, str], Path, dict[str, object]]] = []
    for package_path, manifest in _iter_portable_package_manifests(portable_root):
        if not _cache_manifest_matches_request(
            manifest=manifest,
            requested_cnpj=requested_cnpj,
            requested_start=data_inicial,
            requested_end=data_final,
        ):
            continue
        if not _is_cache_zip_complete(package_path):
            continue
        manifest_start = _parse_manifest_month(manifest.get("data_inicial"))
        if manifest_start is None:
            continue
        candidates.append(
            (
                _compatible_cache_score(manifest_start, data_inicial, str(manifest.get("cache_key") or package_path.stem)),
                package_path,
                manifest,
            )
        )
    if not candidates:
        return None
    _, package_path, manifest = min(candidates, key=lambda item: item[0])
    return package_path, manifest


def _iter_portable_package_manifests(portable_root: Path) -> list[tuple[Path, dict[str, object]]]:
    index_path = portable_root / "index.json"
    indexed_rows: list[dict[str, object]] = []
    if index_path.exists():
        try:
            raw_index = json.loads(index_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            raw_index = []
        if isinstance(raw_index, list):
            indexed_rows = [row for row in raw_index if isinstance(row, dict)]
    if indexed_rows:
        packages: list[tuple[Path, dict[str, object]]] = []
        for row in indexed_rows:
            package_name = str(row.get("package") or f"{row.get('cache_key', '')}.zip")
            package_path = portable_root / package_name
            if package_path.exists():
                packages.append((package_path, row))
        return packages

    manifests: list[tuple[Path, dict[str, object]]] = []
    for package_path in sorted(portable_root.glob("*.zip")):
        manifest = _read_cache_zip_manifest(package_path)
        if manifest is not None:
            manifests.append((package_path, manifest))
    return manifests


def _cache_manifest_matches_request(
    *,
    manifest: dict[str, object],
    requested_cnpj: str,
    requested_start: date,
    requested_end: date,
) -> bool:
    manifest_start = _parse_manifest_month(manifest.get("data_inicial"))
    manifest_end = _parse_manifest_month(manifest.get("data_final"))
    return (
        _normalize_cnpj(manifest.get("cnpj_fundo")) == requested_cnpj
        and manifest_start is not None
        and manifest_end == requested_end
        and manifest_end >= requested_start
        and manifest_start <= requested_end
    )


def _compatible_cache_score(manifest_start: date, requested_start: date, tie_breaker: str) -> tuple[int, date, str]:
    coverage_rank = 0 if manifest_start <= requested_start else 1
    return coverage_rank, manifest_start, tie_breaker


def _normalize_cnpj(value: object) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def _parse_manifest_month(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _download_remote_cache_zip(
    *,
    cache_key: str,
    runtime_cache_root: Path,
    remote_cache_base_url: str,
) -> Path | None:
    package_dir = runtime_cache_root / "_packages"
    package_dir.mkdir(parents=True, exist_ok=True)
    package_path = package_dir / f"{cache_key}.zip"
    if _is_cache_zip_complete(package_path):
        return package_path
    url = f"{remote_cache_base_url}/{cache_key}.zip"
    try:
        with request.urlopen(url, timeout=12) as response:  # noqa: S310 - user-configured cache URL
            package_path.write_bytes(response.read())
    except error.HTTPError as exc:
        if exc.code == 404:
            return None
        return None
    except (OSError, error.URLError):
        return None
    return package_path if _is_cache_zip_complete(package_path) else None


def _extract_cache_zip(package_path: Path, target_dir: Path) -> bool:
    if not _is_cache_zip_complete(package_path):
        return False
    if _is_cache_complete(cache_dir=target_dir, manifest_path=target_dir / "manifest.json"):
        return True
    if target_dir.exists():
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    target_root = target_dir.resolve()
    try:
        with ZipFile(package_path) as archive:
            for member in archive.infolist():
                destination = (target_dir / member.filename).resolve()
                if destination != target_root and target_root not in destination.parents:
                    raise ValueError("Pacote de cache IME contém caminho inválido.")
                archive.extract(member, target_dir)
    except (BadZipFile, OSError, ValueError):
        shutil.rmtree(target_dir, ignore_errors=True)
        return False
    return _is_cache_complete(cache_dir=target_dir, manifest_path=target_dir / "manifest.json")


def export_cached_informe_package(
    *,
    cache_key: str,
    cache_root: Path | None = None,
    output_root: Path | None = None,
) -> Path:
    runtime_cache_root = (cache_root or DEFAULT_RUNTIME_CACHE_ROOT).resolve()
    cache_dir = runtime_cache_root / cache_key
    manifest_path = cache_dir / "manifest.json"
    if not _is_cache_complete(cache_dir=cache_dir, manifest_path=manifest_path):
        raise FileNotFoundError(f"Cache IME incompleto para {cache_key}.")
    destination_root = (output_root or DEFAULT_PORTABLE_CACHE_ROOT).resolve()
    destination_root.mkdir(parents=True, exist_ok=True)
    package_path = destination_root / f"{cache_key}.zip"
    manifest = _read_cache_manifest(manifest_path)
    assert manifest is not None
    files = manifest.get("files") or {}
    with ZipFile(package_path, mode="w", compression=ZIP_DEFLATED, compresslevel=6) as archive:
        archive.write(manifest_path, "manifest.json")
        for filename in files.values():
            source = cache_dir / str(filename)
            archive.write(source, str(filename))
    return package_path


def repair_cached_informes(cache_root: Path | None = None) -> int:
    """Corrige caches antigos que registraram como carregado um mês cujo documento falhou.

    A carga da carteira corrige cada cache que lê. Esta varredura serve às telas que leem os
    manifestos direto, sem passar por ``load_or_extract_informe``.
    """

    repaired = 0
    for manifest_path in (cache_root or DEFAULT_RUNTIME_CACHE_ROOT).resolve().glob("*/manifest.json"):
        manifest = _read_cache_manifest(manifest_path)
        if manifest is None or manifest.get("failed_competencias") is not None:
            continue
        repaired += _repair_failed_competences(manifest_path.parent)
    return repaired


def _repair_failed_competences(cache_dir: Path) -> bool:
    """Tira do cache o mês com falha que versões anteriores gravaram como coluna vazia."""

    with _CACHE_WRITE_LOCK:
        try:
            return _drop_failed_competences(cache_dir)
        except (OSError, ValueError):
            return False


def _drop_failed_competences(cache_dir: Path) -> bool:
    manifest_path = cache_dir / "manifest.json"
    manifest = _read_cache_manifest(manifest_path)
    files = _resolve_cache_files(cache_dir=cache_dir, manifest=manifest) if manifest is not None else None
    if manifest is None or files is None:
        return False
    failed = failed_document_competences(pd.read_csv(files["docs_csv_path"], dtype=str, keep_default_na=False))
    listed = [str(value) for value in manifest.get("competencias") or []]
    poisoned = set(listed) & set(failed)
    if not poisoned and manifest.get("failed_competencias") is not None:
        return False
    if poisoned:
        wide_tmp, excel_tmp = _temporary_sibling(files["wide_csv_path"]), _temporary_sibling(files["excel_path"])
        with files["wide_csv_path"].open("r", encoding="utf-8", newline="") as source, wide_tmp.open(
            "w", encoding="utf-8", newline=""
        ) as target:
            reader, writer = csv.reader(source), csv.writer(target)
            header = next(reader, [])
            kept = [index for index, column in enumerate(header) if column not in poisoned]
            writer.writerow([header[index] for index in kept])
            writer.writerows([row[index] for index in kept] for row in reader)
        build_excel_from_csvs(
            wide_csv_path=wide_tmp,
            listas_csv_path=files["listas_csv_path"],
            docs_csv_path=files["docs_csv_path"],
            audit_csv_path=files["audit_csv_path"],
            output_path=excel_tmp,
        )
        os.replace(excel_tmp, files["excel_path"])
        os.replace(wide_tmp, files["wide_csv_path"])
    stat = manifest_path.stat()
    manifest["competencias"] = [value for value in listed if value not in poisoned]
    manifest["failed_competencias"] = failed
    _write_text_atomically(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
    if not poisoned:
        # A idade do manifesto controla quando buscar meses ainda não publicados.
        os.utime(manifest_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return bool(poisoned)


def _temporary_sibling(path: Path) -> Path:
    return path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")


def _write_text_atomically(path: Path, text: str) -> None:
    temporary = _temporary_sibling(path)
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def _read_refresh_state(cache_dir: Path) -> dict[str, Any]:
    try:
        state = json.loads((cache_dir / REFRESH_STATE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _refresh_state_fields(*cache_dirs: Path) -> dict[str, Any]:
    states = [_read_refresh_state(cache_dir) for cache_dir in cache_dirs]
    return {
        "refresh_retry_at": max(float(state.get("retry_at") or 0.0) for state in states),
        "source_unverified": any(bool(state.get("source_unverified")) for state in states),
    }


def _with_refresh_retry(cached: CachedInformeLoad, *, requested_dir: Path) -> CachedInformeLoad:
    return replace(cached, **_refresh_state_fields(requested_dir, cached.cache_dir))


def _repeated_failures(cache_dir: Path, failed_competences: list[str]) -> int:
    """Buscas seguidas que falharam nos mesmos meses; uma falha diferente recomeça a conta."""

    state = _read_refresh_state(cache_dir)
    return int(state.get("failures") or 0) if state.get("failed_competencias") == sorted(failed_competences) else 0


def _register_failed_refresh(
    cache_dir: Path, *, source_unverified: bool, failed_competences: Iterable[str] = ()
) -> None:
    with _CACHE_WRITE_LOCK:
        failed = sorted(failed_competences)
        failures = _repeated_failures(cache_dir, failed) + 1
        wait_seconds = FAILED_REFRESH_RETRY_SECONDS[min(failures, len(FAILED_REFRESH_RETRY_SECONDS)) - 1]
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
            _write_text_atomically(
                cache_dir / REFRESH_STATE_FILENAME,
                json.dumps(
                    {
                        "failures": failures,
                        "failed_competencias": failed,
                        "retry_at": time.time() + wait_seconds,
                        "source_unverified": source_unverified,
                    }
                ),
            )
        except OSError:
            return


def _persist_result_to_cache(
    *,
    result: InformeMensalResult,
    cache_dir: Path,
    manifest_path: Path,
    cache_key: str,
    cnpj_fundo: str,
    data_inicial: date,
    data_final: date,
) -> None:
    failed = failed_document_competences(result.docs_df)
    file_map = {
        "docs_csv_path": result.docs_csv_path,
        "contas_csv_path": result.contas_csv_path,
        "listas_csv_path": result.listas_csv_path,
        "wide_csv_path": result.wide_csv_path,
        "excel_path": result.excel_path,
        "audit_json_path": result.audit_json_path,
        "audit_csv_path": result.workspace_dir / "audit_log.csv",
    }
    manifest = {
        "schema_version": IME_CACHE_SCHEMA_VERSION,
        "cache_key": cache_key,
        "cnpj_fundo": "".join(ch for ch in str(cnpj_fundo) if ch.isdigit()),
        "data_inicial": data_inicial.isoformat(),
        "data_final": data_final.isoformat(),
        "competencias": list(result.competencias),
        "failed_competencias": failed,
        "source_refresh_attempted": True,
        "contas_row_count": int(result.contas_row_count),
        "listas_row_count": int(result.listas_row_count),
        "wide_row_count": int(result.wide_row_count),
        "files": {logical_name: source_path.name for logical_name, source_path in file_map.items()},
    }
    with _CACHE_WRITE_LOCK:
        previous = _load_cached_result(cache_dir=cache_dir, manifest_path=manifest_path, cache_key=cache_key)
        # Uma nova busca que perdeu um mês já salvo não substitui o cache; tenta de novo depois.
        keep_previous = (
            previous is not None
            and bool(set(previous.result.competencias) & set(failed))
            and _repeated_failures(cache_dir, failed) < KEEP_CACHE_FAILED_REFRESHES
        )
        if not keep_previous:
            _replace_cache_files(file_map.values(), cache_dir=cache_dir)
            _write_text_atomically(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
        if failed:
            _register_failed_refresh(cache_dir, source_unverified=keep_previous, failed_competences=failed)
        else:
            (cache_dir / REFRESH_STATE_FILENAME).unlink(missing_ok=True)


def _replace_cache_files(source_paths: Iterable[Path], *, cache_dir: Path) -> None:
    """Copia tudo antes de trocar: outra sessão pode estar lendo os arquivos atuais."""

    cache_dir.mkdir(parents=True, exist_ok=True)
    staged = [(path, _temporary_sibling(cache_dir / path.name)) for path in source_paths]
    try:
        for source_path, temporary in staged:
            shutil.copy2(source_path, temporary)
        for source_path, temporary in staged:
            os.replace(temporary, cache_dir / source_path.name)
    finally:
        for _, temporary in staged:
            temporary.unlink(missing_ok=True)


def _load_cached_result(
    *,
    cache_dir: Path,
    manifest_path: Path,
    cache_key: str,
    cache_status: str = "hit",
    cache_source: str = "runtime",
) -> CachedInformeLoad | None:
    manifest = _read_cache_manifest(manifest_path)
    if manifest is None:
        return None
    resolved_files = _resolve_cache_files(cache_dir=cache_dir, manifest=manifest)
    if resolved_files is None:
        return None

    docs_df = pd.read_csv(resolved_files["docs_csv_path"], dtype=str, keep_default_na=False)
    failed = set(failed_document_competences(docs_df))
    if failed & {str(value) for value in manifest.get("competencias") or []}:
        _repair_failed_competences(cache_dir)
        manifest = _read_cache_manifest(manifest_path) or manifest
    audit_df = pd.read_csv(resolved_files["audit_csv_path"], dtype=str, keep_default_na=False)
    result = InformeMensalResult(
        docs_df=docs_df,
        audit_df=audit_df,
        competencias=[value for value in manifest.get("competencias") or [] if str(value) not in failed],
        workspace_dir=cache_dir,
        docs_csv_path=resolved_files["docs_csv_path"],
        contas_csv_path=resolved_files["contas_csv_path"],
        listas_csv_path=resolved_files["listas_csv_path"],
        wide_csv_path=resolved_files["wide_csv_path"],
        excel_path=resolved_files["excel_path"],
        audit_json_path=resolved_files["audit_json_path"],
        contas_row_count=int(manifest.get("contas_row_count") or 0),
        listas_row_count=int(manifest.get("listas_row_count") or 0),
        wide_row_count=int(manifest.get("wide_row_count") or 0),
    )
    return CachedInformeLoad(
        result=result,
        cache_key=cache_key,
        cache_dir=cache_dir,
        cache_status=cache_status,
        cache_source=cache_source,
        source_refresh_attempted=bool(manifest.get("source_refresh_attempted")),
    )


def _read_cache_manifest(manifest_path: Path) -> dict[str, object] | None:
    if not manifest_path.exists():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if int(manifest.get("schema_version") or 0) != IME_CACHE_SCHEMA_VERSION:
        return None
    return manifest


def _resolve_cache_files(*, cache_dir: Path, manifest: dict[str, object]) -> dict[str, Path] | None:
    files = manifest.get("files") or {}
    if not isinstance(files, dict):
        return None
    if not REQUIRED_CACHE_FILE_KEYS.issubset(files):
        return None
    resolved_files = {name: cache_dir / str(filename) for name, filename in files.items()}
    if not all(path.exists() for path in resolved_files.values()):
        return None
    return resolved_files


def _is_cache_complete(*, cache_dir: Path, manifest_path: Path) -> bool:
    manifest = _read_cache_manifest(manifest_path)
    return manifest is not None and _resolve_cache_files(cache_dir=cache_dir, manifest=manifest) is not None


def _read_cache_zip_manifest(package_path: Path) -> dict[str, object] | None:
    if not package_path.exists():
        return None
    try:
        with ZipFile(package_path) as archive:
            if "manifest.json" not in {name.rstrip("/") for name in archive.namelist()}:
                return None
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
    except (BadZipFile, KeyError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(manifest, dict):
        return None
    if int(manifest.get("schema_version") or 0) != IME_CACHE_SCHEMA_VERSION:
        return None
    return manifest


def _is_cache_zip_complete(package_path: Path) -> bool:
    manifest = _read_cache_zip_manifest(package_path)
    if manifest is None:
        return False
    try:
        with ZipFile(package_path) as archive:
            names = {name.rstrip("/") for name in archive.namelist()}
            files = manifest.get("files") or {}
            if not isinstance(files, dict) or not REQUIRED_CACHE_FILE_KEYS.issubset(files):
                return False
            return all(str(filename).rstrip("/") in names for filename in files.values())
    except (BadZipFile, OSError):
        return False
