from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from services import ime_manifest_index
from services.cloudwalk_financial_cost import load_ime_financial_snapshots
from services.ime_manifest_index import load_ime_manifest_index


CNPJ = "08417544000165"
OTHER = "26749095000134"


def _write_entry(root: Path, name: str, cnpj: str, competencias: list[str], *, pl: str = "1") -> Path:
    directory = root / name
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "informes_wide.csv").write_text(
        f"tag_path,{','.join(competencias)}\n"
        f"DOC_ARQ/LISTA_INFORM/PATRLIQ/VL_PATRIM_LIQ,{','.join([pl] * len(competencias))}\n",
        encoding="utf-8",
    )
    manifest = directory / "manifest.json"
    manifest.write_text(
        json.dumps({"cnpj_fundo": cnpj, "competencias": competencias, "files": {"wide_csv_path": "informes_wide.csv"}}),
        encoding="utf-8",
    )
    return manifest


def _competencias(root: Path, cnpj: str) -> list[tuple[str, ...]]:
    return sorted(entry.content.competencias for entry in load_ime_manifest_index(root).get(cnpj, ()))


def _count_parses(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []
    original = json.loads
    monkeypatch.setattr(ime_manifest_index.json, "loads", lambda text: (calls.append(1), original(text))[1])
    return calls


def test_manifests_are_parsed_once_for_all_funds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cnpjs = [f"{index:014d}" for index in range(1, 21)]
    for cnpj in cnpjs:
        _write_entry(tmp_path, cnpj, cnpj, ["05/2026"])
    calls = _count_parses(monkeypatch)

    first = load_ime_financial_snapshots(cnpjs, cache_root=tmp_path, portable_cache_root=None)
    second = load_ime_financial_snapshots(cnpjs, cache_root=tmp_path, portable_cache_root=None)

    assert len(calls) == len(cnpjs)
    assert first == second
    assert all(item.included and item.pl_total == 1.0 for item in first)


def test_index_sees_entries_created_and_changed_while_running(tmp_path: Path) -> None:
    assert load_ime_manifest_index(tmp_path / "ausente") == {}
    manifest = _write_entry(tmp_path, "a", CNPJ, ["05/2026"])
    assert _competencias(tmp_path, CNPJ) == [("05/2026",)]

    _write_entry(tmp_path, "b", CNPJ, ["06/2026"])
    assert _competencias(tmp_path, CNPJ) == [("05/2026",), ("06/2026",)]

    # Mesmo tamanho, só o horário do arquivo muda.
    stat = manifest.stat()
    _write_entry(tmp_path, "a", CNPJ, ["07/2026"])
    os.utime(manifest, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1))
    assert manifest.stat().st_size == stat.st_size
    assert _competencias(tmp_path, CNPJ) == [("06/2026",), ("07/2026",)]

    manifest.unlink()
    assert _competencias(tmp_path, CNPJ) == [("06/2026",)]


def test_manifest_created_after_its_directory_is_seen(tmp_path: Path) -> None:
    (tmp_path / "a").mkdir()
    assert load_ime_manifest_index(tmp_path) == {}
    _write_entry(tmp_path, "a", CNPJ, ["05/2026"])
    assert _competencias(tmp_path, CNPJ) == [("05/2026",)]


def test_partial_manifest_is_skipped_and_retried(tmp_path: Path) -> None:
    manifest = _write_entry(tmp_path, "a", CNPJ, ["05/2026"])
    _write_entry(tmp_path, "b", OTHER, ["05/2026"])
    complete = manifest.read_text(encoding="utf-8")
    manifest.write_text(complete[:20], encoding="utf-8")
    assert set(load_ime_manifest_index(tmp_path)) == {OTHER}

    manifest.write_text(complete, encoding="utf-8")
    assert set(load_ime_manifest_index(tmp_path)) == {CNPJ, OTHER}


def test_cached_manifest_cannot_be_changed_by_callers(tmp_path: Path) -> None:
    _write_entry(tmp_path, "a", CNPJ, ["05/2026"])
    index = load_ime_manifest_index(tmp_path)
    with pytest.raises(TypeError):
        index[CNPJ] = ()  # type: ignore[index]
    with pytest.raises(TypeError):
        index[CNPJ][0].content.files["wide_csv_path"] = "outro.csv"  # type: ignore[index]
    assert load_ime_manifest_index(tmp_path)[CNPJ][0].content.files["wide_csv_path"] == "informes_wide.csv"
