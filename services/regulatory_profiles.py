from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import json
import os
import re
from typing import Any

import pandas as pd

from services.regulatory_knowledge import (
    REGULATORY_KNOWLEDGE_DIR,
    emission_rows,
    extracted_criteria_rows,
    load_regulatory_knowledge,
    normalize_cnpj,
)


REGULATORY_PROFILES_DIR = Path("data/regulatory_profiles")
DOCUMENTARY_DILIGENCE_DIR = Path(__file__).resolve().parents[1] / "data/documentary_diligence/funds"


@dataclass(frozen=True)
class CuratedRegulatoryProfile:
    cnpj: str
    emissions_df: pd.DataFrame
    criteria_df: pd.DataFrame
    source_files: tuple[Path, ...]
    profile_type: str = "curado"

    @property
    def available(self) -> bool:
        return not self.emissions_df.empty or not self.criteria_df.empty


@dataclass(frozen=True)
class _CuratedCsv:
    """Linhas de um CSV de curadoria, localizáveis por CNPJ. Uso interno: não expor `frame`."""

    kind: str
    frame: pd.DataFrame
    positions: dict[str, Any]

    def rows(self, cnpj: str) -> pd.DataFrame | None:
        # `take` devolve uma cópia; quem recebe pode alterá-la sem afetar o cache.
        positions = self.positions.get(cnpj)
        return None if positions is None else self.frame.take(positions)


@lru_cache(maxsize=64)
def _read_curated_csv(path: str, mtime_ns: int, size: int) -> _CuratedCsv | None:
    """Lê e indexa o CSV uma vez por versão do arquivo."""

    _ = (mtime_ns, size)
    frame = pd.read_csv(path, dtype=str, keep_default_na=False)
    columns = set(frame.columns)
    if "CNPJ" not in columns:
        return None
    if {"Cota/Classe", "Amortização principal"} <= columns:
        kind = "emissions"
    elif {"Critério", "Monitorabilidade IME"} <= columns:
        kind = "criteria"
    else:
        return None
    return _CuratedCsv(kind, frame, frame.groupby(frame["CNPJ"].map(normalize_cnpj), sort=False).indices)


def load_curated_regulatory_profile(
    cnpj: str,
    *,
    base_dir: Path = REGULATORY_PROFILES_DIR,
    emissions_only: bool = False,
) -> CuratedRegulatoryProfile | None:
    """Curadoria do fundo.

    Com `emissions_only`, um fundo que tem emissões volta com `criteria_df`
    vazio: os critérios exigem abrir o JSON documental, que chega a 0,5 MB por
    fundo. Sem emissões, a carga é a completa.
    """

    digits = normalize_cnpj(cnpj)
    if len(digits) != 14 or not base_dir.exists():
        return None

    manual_emissions_frames: list[pd.DataFrame] = []
    manual_criteria_frames: list[pd.DataFrame] = []
    manual_sources: list[Path] = []
    triage_emissions_frames: list[pd.DataFrame] = []
    triage_criteria_frames: list[pd.DataFrame] = []
    triage_sources: list[Path] = []
    reviewed_emissions_frames: list[pd.DataFrame] = []
    reviewed_criteria_frames: list[pd.DataFrame] = []
    reviewed_sources: list[Path] = []

    for path in sorted(base_dir.glob("*.csv")):
        try:
            stat = path.stat()
            curated_csv = _read_curated_csv(os.path.abspath(path), stat.st_mtime_ns, stat.st_size)
        except (OSError, pd.errors.ParserError):
            continue
        frame = curated_csv.rows(digits) if curated_csv is not None else None
        if frame is None:
            continue
        is_triage = path.name.startswith("all_fidcs_")
        is_reviewed = path.name.startswith("documentary_review_")
        sources = reviewed_sources if is_reviewed else triage_sources if is_triage else manual_sources
        emissions_frames = reviewed_emissions_frames if is_reviewed else triage_emissions_frames if is_triage else manual_emissions_frames
        criteria_frames = reviewed_criteria_frames if is_reviewed else triage_criteria_frames if is_triage else manual_criteria_frames
        sources.append(path)
        (emissions_frames if curated_csv.kind == "emissions" else criteria_frames).append(frame)

    emissions_frames = reviewed_emissions_frames or manual_emissions_frames or triage_emissions_frames
    criteria_frames = reviewed_criteria_frames or manual_criteria_frames or triage_criteria_frames
    sources = reviewed_sources or manual_sources or triage_sources
    emissions_df = _concat_or_empty(emissions_frames)
    if emissions_only and not emissions_df.empty:
        return CuratedRegulatoryProfile(
            cnpj=digits,
            emissions_df=emissions_df,
            criteria_df=pd.DataFrame(),
            source_files=tuple(dict.fromkeys(sources)),
            profile_type=_profile_type_from_sources(sources),
        )
    criteria_df = _concat_or_empty(criteria_frames)
    # The typed documentary corpus supersedes old heuristic criteria. Emission
    # calendars keep their independently curated provenance and consumer rules.
    if base_dir == REGULATORY_PROFILES_DIR:
        documentary = _documentary_criteria(digits)
        if documentary is not None:
            criteria_df, documentary_path = documentary
            sources = [*sources, documentary_path]
    if emissions_df.empty and criteria_df.empty:
        return None
    return CuratedRegulatoryProfile(
        cnpj=digits,
        emissions_df=emissions_df,
        criteria_df=criteria_df,
        source_files=tuple(dict.fromkeys(sources)),
        profile_type=_profile_type_from_sources(sources),
    )


def _documentary_criteria(cnpj: str) -> tuple[pd.DataFrame, Path] | None:
    path = DOCUMENTARY_DILIGENCE_DIR / f"{cnpj}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if payload.get("schema_version") != 2 or payload.get("cnpj") != cnpj:
        return None
    rows = []
    for criterion in payload.get("criteria", []):
        sources = criterion.get("sources", [])
        source_text = "; ".join(
            f'{source.get("title") or "Documento"} ID {source.get("document_id")}, '
            f'{source.get("reference_date")}, '
            f'cláusula {source.get("clause") or "—"}, página {source.get("page") or "—"}; '
            f'{source.get("url") or ""}'
            for source in sources
        )
        rows.append({
            "Fundo": payload.get("fund_name") or payload.get("name", cnpj), "CNPJ": _format_cnpj(cnpj),
            "Critério": criterion.get("label", criterion.get("criterion_id", "")),
            "Chave": criterion.get("criterion_id", ""),
            "Limite/regra": criterion.get("value", ""),
            # The old checker uses the first percentage and has no effective-date
            # or quota-layer guard. Typed rules use the dedicated v2 comparator.
            "Monitorabilidade IME": "Comparação documental na aba Documentos",
            "Métrica IME / proxy": "", "Condição de alerta sugerida": "",
            "Observação técnica": criterion.get("risk_note") or criterion.get("reason", ""),
            "Fonte": source_text,
            "Status curadoria": criterion.get("status", "extraction_pending"),
        })
    return pd.DataFrame(rows), path


def load_regulatory_profile(
    cnpj: str,
    *,
    curated_dir: Path = REGULATORY_PROFILES_DIR,
    knowledge_dir: Path = REGULATORY_KNOWLEDGE_DIR,
    emissions_only: bool = False,
) -> CuratedRegulatoryProfile | None:
    curated = load_curated_regulatory_profile(cnpj, base_dir=curated_dir, emissions_only=emissions_only)
    if curated is not None and curated.available:
        return curated

    digits = normalize_cnpj(cnpj)
    knowledge = load_regulatory_knowledge(digits, base_dir=knowledge_dir)
    if knowledge is None:
        return None

    emissions_df = _normalize_knowledge_emissions(pd.DataFrame(emission_rows(knowledge)), knowledge.fund_name, digits)
    criteria_df = _normalize_knowledge_criteria(pd.DataFrame(extracted_criteria_rows(knowledge)), knowledge.fund_name, digits)
    if emissions_df.empty and criteria_df.empty:
        return None
    return CuratedRegulatoryProfile(
        cnpj=digits,
        emissions_df=emissions_df,
        criteria_df=criteria_df,
        source_files=(knowledge.path,) if knowledge.path is not None else (),
        profile_type="heurístico",
    )


def payment_calendar_rows(emissions_df: pd.DataFrame) -> list[dict[str, str]]:
    if emissions_df.empty:
        return []

    rows: list[dict[str, str]] = []
    for _, item in emissions_df.iterrows():
        cota = str(item.get("Cota/Classe") or "").strip()
        tipo = str(item.get("Tipo") or "").strip()
        source = str(item.get("Fonte") or "").strip()

        juros = str(item.get("Juros/remuneração") or "").strip()
        if _has_calendar_info(juros):
            rows.append(
                {
                    "Data/janela": "Recorrente",
                    "Cota/Classe": cota,
                    "Tipo": tipo,
                    "Evento": "Juros/remuneração",
                    "Detalhe": juros,
                    "Fonte": source,
                }
            )

        amortizacao = str(item.get("Amortização principal") or "").strip()
        if not _has_calendar_info(amortizacao):
            continue

        dated = _dated_payment_entries(amortizacao)
        if dated:
            for date_label, detail in dated:
                rows.append(
                    {
                        "Data/janela": date_label,
                        "Cota/Classe": cota,
                        "Tipo": tipo,
                        "Evento": "Amortização principal",
                        "Detalhe": detail,
                        "Fonte": source,
                    }
                )
            continue

        rows.append(
            {
                "Data/janela": _payment_window_label(amortizacao),
                "Cota/Classe": cota,
                "Tipo": tipo,
                "Evento": "Amortização principal",
                "Detalhe": amortizacao,
                "Fonte": source,
            }
        )
    return rows


def _normalize_knowledge_emissions(frame: pd.DataFrame, fund_name: str, cnpj: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    rows: list[dict[str, str]] = []
    for _, item in frame.iterrows():
        cota = str(item.get("Classe/Série") or "").strip()
        event = str(item.get("Evento") or "").strip()
        remuneration = str(item.get("Remuneração") or "").strip()
        amortization = str(item.get("Amortização/Vencimento") or "").strip()
        rows.append(
            {
                "Fundo": fund_name,
                "CNPJ": _format_cnpj(cnpj),
                "Cota/Classe": cota,
                "Tipo": _infer_quota_type(cota),
                "Data deliberação": "",
                "Data emissão / 1ª integralização": str(item.get("Data") or "").strip(),
                "Data encerramento/oferta": "",
                "Quantidade": "",
                "Volume": str(item.get("Volume") or "").strip(),
                "VNU": "",
                "Remuneração": remuneration,
                "Juros/remuneração": remuneration,
                "Amortização principal": amortization,
                "Status/evidência": event,
                "Fonte": str(item.get("Fonte") or "").strip(),
            }
        )
    return pd.DataFrame(rows)


def _normalize_knowledge_criteria(frame: pd.DataFrame, fund_name: str, cnpj: str) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    rows: list[dict[str, str]] = []
    for _, item in frame.iterrows():
        rows.append(
            {
                "Fundo": fund_name,
                "CNPJ": _format_cnpj(cnpj),
                "Critério": str(item.get("Critério") or "").strip(),
                "Chave": str(item.get("Chave") or "").strip(),
                "Limite/regra": str(item.get("Limite") or "").strip(),
                "Monitorabilidade IME": str(item.get("Monitoramento") or "").strip(),
                "Métrica IME / proxy": str(item.get("Métrica IME sugerida") or "").strip(),
                "Condição de alerta sugerida": _alert_text_for_criterion(item),
                "Observação técnica": str(item.get("Comentário") or "").strip(),
                "Fonte": str(item.get("Fonte") or "").strip(),
            }
        )
    return pd.DataFrame(rows)


def _alert_text_for_criterion(item: pd.Series) -> str:
    comparison = str(item.get("Comparação") or "").strip()
    limit = str(item.get("Limite") or "").strip()
    if not comparison or not limit:
        return ""
    if comparison in {">=", ">"}:
        return f"Alerta se valor IME ficar abaixo de {limit}"
    if comparison in {"<=", "<"}:
        return f"Alerta se valor IME ficar acima de {limit}"
    return f"Validar {comparison} {limit}"


def _infer_quota_type(value: str) -> str:
    lowered = str(value or "").lower()
    if "senior" in lowered or "sênior" in lowered:
        return "Sênior"
    if "mezan" in lowered:
        return "Mezanino"
    if "sub" in lowered or "junior" in lowered or "júnior" in lowered:
        return "Subordinada"
    return ""


def _format_cnpj(cnpj: str) -> str:
    digits = normalize_cnpj(cnpj)
    if len(digits) != 14:
        return cnpj
    return f"{digits[:2]}.{digits[2:5]}.{digits[5:8]}/{digits[8:12]}-{digits[12:]}"


def _concat_or_empty(frames: list[pd.DataFrame]) -> pd.DataFrame:
    if not frames:
        return pd.DataFrame()
    return pd.concat(frames, ignore_index=True).drop_duplicates().reset_index(drop=True)


def _profile_type_from_sources(sources: list[Path]) -> str:
    names = {path.name for path in sources}
    if any(name.startswith("pravaler_") for name in names):
        return "curado parcial"
    if any(name.startswith("all_fidcs_") for name in names):
        return "triagem estruturada"
    return "curado"


def _has_calendar_info(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    lowered = text.lower()
    return lowered not in {
        "não identificado",
        "não identificada",
        "não identificado nos pdfs baixados",
        "sem calendário fixo identificado",
    }


def _dated_payment_entries(value: str) -> list[tuple[str, str]]:
    entries: list[tuple[str, str]] = []
    for match in re.finditer(r"(\d{2}/\d{2}/\d{4})\s*:\s*([^;]+)", value):
        entries.append((match.group(1), match.group(2).strip()))
    return entries


def _payment_window_label(value: str) -> str:
    match = re.search(r"(\d{2}/\d{2}/\d{4})\s+a\s+(\d{2}/\d{2}/\d{4})", value)
    if match:
        return f"{match.group(1)} → {match.group(2)}"
    return "Conforme regra"
