"""Cache em disco dos XMLs de informe mensal já baixados do Fundos.NET."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
import gzip
import os
from pathlib import Path
import threading
import uuid
import xml.etree.ElementTree as ET
import zlib


DEFAULT_DOCUMENT_CACHE_ROOT = Path(".cache/fundonet-docs")
# Cobre 101 fundos em 36 meses cinco vezes.
MAX_CACHED_DOCUMENTS = 20_000


class InformeDocumentCache:
    """Guarda cada documento pelo id do Fundos.NET.

    O id identifica uma versão entregue e não muda: um informe retificado recebe outro id,
    e a listagem, que nunca vem do cache, passa a apontar para ele.
    """

    def __init__(self, root: Path | None = None, *, max_documents: int = MAX_CACHED_DOCUMENTS) -> None:
        self.root = (root or DEFAULT_DOCUMENT_CACHE_ROOT).resolve()
        self.max_documents = max_documents
        self._lock = threading.Lock()
        self._loading: dict[int, Future[bytes]] = {}
        self._count: int | None = None

    def load(self, doc_id: int, *, download: Callable[[int], bytes]) -> bytes:
        with self._lock:
            pending = self._loading.get(doc_id)
            owner = pending is None
            if pending is None:
                pending = self._loading[doc_id] = Future()
        if not owner:
            return pending.result()  # outra sessão já está buscando o mesmo documento
        try:
            body = self._read(doc_id)
            if body is None:
                body = download(doc_id)
                if _is_complete_informe(body):
                    self._write(doc_id, body)
            pending.set_result(body)
            return body
        except BaseException as exc:
            pending.set_exception(exc)
            raise
        finally:
            with self._lock:
                self._loading.pop(doc_id, None)

    def _path(self, doc_id: int) -> Path:
        return self.root / f"{int(doc_id)}.xml.gz"

    def _read(self, doc_id: int) -> bytes | None:
        path = self._path(doc_id)
        try:
            body = gzip.decompress(path.read_bytes())
            os.utime(path)  # a limpeza descarta os menos usados
            return body
        except (OSError, EOFError, zlib.error):  # ausente ou corrompido: baixa de novo
            return None

    def _write(self, doc_id: int, body: bytes) -> None:
        temporary = self.root / f".{doc_id}.{uuid.uuid4().hex}.tmp"
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            temporary.write_bytes(gzip.compress(body, mtime=0))
            os.replace(temporary, self._path(doc_id))
        except OSError:
            temporary.unlink(missing_ok=True)
            return
        with self._lock:
            self._count = self._count + 1 if self._count is not None else len(self._entries())
            if self._count > self.max_documents:
                self._discard_least_used()

    def _entries(self) -> list[Path]:
        return list(self.root.glob("*.xml.gz"))

    def _discard_least_used(self) -> None:
        dated: list[tuple[float, Path]] = []
        for path in self._entries():
            try:
                dated.append((path.stat().st_mtime, path))
            except OSError:
                continue
        dated.sort()
        keep = max(int(self.max_documents * 0.9), 1)
        for _, path in dated[: max(len(dated) - keep, 0)]:
            path.unlink(missing_ok=True)
        self._count = min(len(dated), keep)


def _is_complete_informe(body: bytes) -> bool:
    """Só guarda um informe íntegro; um corpo cortado ou uma página de erro é buscado de novo.

    O mês do XML não precisa ser o da listagem: a origem tem informes com essa divergência.
    """

    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return False
    return bool((root.findtext("./CAB_INFORM/DT_COMPT") or "").strip())


_SHARED_CACHES_LOCK = threading.Lock()
_SHARED_CACHES: dict[Path, InformeDocumentCache] = {}


def shared_document_cache() -> InformeDocumentCache:
    """O mesmo cache para todas as sessões, para que não baixem o mesmo documento juntas."""

    root = DEFAULT_DOCUMENT_CACHE_ROOT.resolve()
    with _SHARED_CACHES_LOCK:
        return _SHARED_CACHES.setdefault(root, InformeDocumentCache(root))
