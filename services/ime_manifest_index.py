"""Índice dos manifestos do cache de IME por CNPJ.

O cache tem um diretório por fundo e período. Procurar cada CNPJ relendo todos
os manifestos custa fundos x diretórios leituras; aqui a pasta é varrida uma vez
por chamada e cada manifesto só é relido quando o arquivo muda.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import json
import os
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


@dataclass(frozen=True)
class ImeManifestContent:
    cnpj: str
    competencias: tuple[Any, ...]
    files: Mapping[str, Any]


@dataclass(frozen=True)
class ImeManifestEntry:
    cache_dir: Path
    content: ImeManifestContent


ImeManifestIndex = Mapping[str, tuple[ImeManifestEntry, ...]]


@lru_cache(maxsize=4096)
def _read_manifest(path: str, mtime_ns: int, size: int) -> ImeManifestContent:
    # Falhas de leitura propagam e, por isso, não ficam no cache: um manifesto
    # ainda em gravação é tentado de novo na próxima varredura.
    _ = (mtime_ns, size)
    manifest = json.loads(Path(path).read_text(encoding="utf-8"))
    return ImeManifestContent(
        cnpj="".join(ch for ch in str(manifest.get("cnpj_fundo") or "") if ch.isdigit()),
        competencias=tuple(manifest.get("competencias") or ()),
        files=MappingProxyType(dict(manifest.get("files") or {})),
    )


def load_ime_manifest_index(cache_root: str | Path) -> ImeManifestIndex:
    """Varre a pasta e devolve os manifestos legíveis, na ordem do diretório."""

    output: dict[str, list[ImeManifestEntry]] = {}
    for manifest_path in Path(cache_root).glob("*/manifest.json"):
        try:
            stat = manifest_path.stat()
            content = _read_manifest(os.path.abspath(manifest_path), stat.st_mtime_ns, stat.st_size)
        except (OSError, json.JSONDecodeError):
            continue
        output.setdefault(content.cnpj, []).append(ImeManifestEntry(manifest_path.parent, content))
    return MappingProxyType({cnpj: tuple(entries) for cnpj, entries in output.items()})
