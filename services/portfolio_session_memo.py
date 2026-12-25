"""Reuso, na sessão, das etapas caras de Dados de Carteira.

Cada clique reexecuta a página inteira. Aqui ficam só os resultados da carteira
aberta: trocar de carteira descarta os anteriores, e cada etapa mantém poucas
entradas (o período atual e o anterior).

A chave de uma etapa reúne tudo que muda o resultado. Objetos grandes entram por
identidade (``SameObject``): uma recarga cria outro objeto e invalida a etapa,
sem percorrer os dados. Os objetos guardados são os mesmos usados na tela e nos
arquivos; quem os recebe não pode alterá-los.
"""

from __future__ import annotations

from collections import OrderedDict
from pathlib import Path
from typing import Any, Callable, Hashable, MutableMapping


_STATE_KEY = "portfolio_session_memo"


class SameObject:
    """Chave por identidade. Mantém o objeto vivo, para o ``id`` não ser reciclado."""

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value

    def __eq__(self, other: object) -> bool:
        return isinstance(other, SameObject) and self.value is other.value

    def __hash__(self) -> int:
        return id(self.value)


def file_version(path: Any) -> tuple[str, int, int] | None:
    """Caminho, tamanho e mtime_ns: muda quando o arquivo é regravado no mesmo lugar."""
    if path is None:
        return None
    try:
        info = Path(path).stat()
    except OSError:
        return str(path), -1, -1
    return str(path), info.st_size, info.st_mtime_ns


class PortfolioSessionMemo:
    def __init__(self, owner: str) -> None:
        self.owner = owner
        self._stages: dict[str, OrderedDict[Hashable, Any]] = {}

    def get(self, stage: str, key: Hashable, build: Callable[[], Any], *, keep: int = 2) -> Any:
        """Devolve o resultado da mesma chave ou calcula e guarda.

        Exceções e ``None`` não são guardados: uma falha é refeita na próxima vez.
        """
        entries = self._stages.setdefault(stage, OrderedDict())
        if key in entries:
            entries.move_to_end(key)
            return entries[key]
        value = build()
        if value is not None:
            entries[key] = value
            while len(entries) > keep:
                entries.popitem(last=False)
        return value


def session_memo(state: MutableMapping[str, Any], owner: str) -> PortfolioSessionMemo:
    """Memo da carteira ``owner`` nesta sessão; o de outra carteira é descartado."""
    memo = state.get(_STATE_KEY)
    # Após um deploy os módulos são recarregados e a classe é outra: os
    # resultados calculados pelo código anterior também são descartados.
    if not isinstance(memo, PortfolioSessionMemo) or memo.owner != owner:
        memo = PortfolioSessionMemo(owner)
        state[_STATE_KEY] = memo
    return memo


def discard_session_memo(state: MutableMapping[str, Any]) -> None:
    state.pop(_STATE_KEY, None)
