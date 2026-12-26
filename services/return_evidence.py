"""Keep the quota and payment evidence that belongs to a calculated return.

The interactive dashboard can show a shorter window than the calculator.
Keep only the columns needed for the checks and historical cutoffs, in one
compressed, non-executable file per basket, alongside the tabular cache.
"""
from __future__ import annotations

from dataclasses import dataclass
import gzip
import json
from pathlib import Path
from typing import Any
import zlib

import pandas as pd

_QUOTAS = ("competencia", "class_kind", "class_macro", "class_key", "class_label", "label",
           "qt_cotas", "vl_cota", "pl", "pl_reconciliacao_role")
_PAYMENTS = ("competencia", "class_key", "label", "event_type", "valor_total", "valor_cota")
_FILE = "return_evidence.json.gz"


def _columns(frame: Any, names: tuple[str, ...]) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        return pd.DataFrame()
    return frame.loc[:, [name for name in names if name in frame]].copy()


@dataclass(frozen=True)
class ReturnEvidence:
    competencias: list[str]
    quota_pl_history_df: pd.DataFrame
    event_history_df: pd.DataFrame

    @classmethod
    def from_dashboard(cls, dashboard: Any) -> ReturnEvidence:
        events = _columns(getattr(dashboard, "event_history_df", None), _PAYMENTS)
        if "event_type" in events:
            events = events[events["event_type"].astype(str).str.startswith("amortiza")]
        return cls(
            list(getattr(dashboard, "competencias", ())),
            _columns(getattr(dashboard, "quota_pl_history_df", None), _QUOTAS),
            events.reset_index(drop=True),
        )


def _pack(frame: pd.DataFrame) -> dict:
    # pandas' default JSON precision rounds small unit values. Preserve the
    # float round trip and distinguish nulls from zero and empty labels.
    return frame.astype(object).where(frame.notna(), None).to_dict("split", index=False)


def save_evidence(root: Path, by_fund: dict[str, ReturnEvidence]) -> None:
    records = {key: [item.competencias, _pack(item.quota_pl_history_df), _pack(item.event_history_df)]
               for key, item in by_fund.items()}
    binary = json.dumps(records, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()
    (root / _FILE).write_bytes(gzip.compress(binary, compresslevel=3, mtime=0))


def load_evidence(root: Path) -> dict[str, ReturnEvidence] | None:
    try:
        records = json.loads(gzip.decompress((root / _FILE).read_bytes()))
        if not isinstance(records, dict):
            return None
        return {key: ReturnEvidence(months, pd.DataFrame(data=q["data"], columns=q["columns"]),
                                    pd.DataFrame(data=e["data"], columns=e["columns"]))
                for key, (months, q, e) in records.items()}
    except (OSError, EOFError, ValueError, KeyError, TypeError, zlib.error):
        return None
