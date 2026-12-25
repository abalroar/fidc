"""Fontes do setorial. Somente o processo de atualização acessa a rede."""
from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import unicodedata
from zipfile import ZipFile

import pandas as pd

from scripts.build_anbima_fixed_income_ranking import workbook_reference_cut
from scripts.build_fidc_industry_study import (
    FIC_FIDC_PATTERN, RawStore, _stable_one_row_per_cnpj, load_tab4,
)
from services.anbima_fixed_income_ranking import parse_annex_workbook, parse_ranking_totals, parse_ranking_workbook
from services.fic_perimeter import load_fic_perimeter_overrides
from services.industry_anbima_market_source import build_anbima_market_snapshot
from services.industry_bcb_expanded_credit import BCB_SERIES, _download_series, build_expanded_credit_history
from services.industry_comparative_period import ComparisonCut
from services.industry_intelligence import build_competence_status
from services.industry_public_offers import FIDC_CANONICAL, load_public_primary_closed_offers, normalize_text
from services.industry_setorial_data import (
    FOCI, ND, SCHEMA, SEGMENT_FIELDS, classify, comparisons, issuer_digest, market, matched_month,
    mix, ranking, ticket, top_offers, type_lookup, valid_issuer,
)
from services.industry_source_refresh import file_sha256

logger = logging.getLogger(__name__)


def registry_counts(path: Path) -> dict:
    """O cadastro CVM pode conter a coluna sem trazer um tipo de FIDC utilizável."""
    with ZipFile(path) as archive:
        rows = pd.read_csv(archive.open("registro_classe.csv"), sep=";", encoding="latin1",
                           dtype=str, keep_default_na=False, usecols=["Tipo_Classe", "Classificacao_Anbima"])
    names = rows.loc[rows.Tipo_Classe.str.contains("FIDC"), "Classificacao_Anbima"].str.strip()
    if not len(names):
        raise ValueError("Cadastro CVM sem classes de FIDC.")
    return {"total": len(names), "missing": int(names.eq("").sum()),
            "filled": int(names.ne("").sum())}


def _numeric(table, col):
    if col not in table:
        raise ValueError(f"Informe CVM sem o campo {col}.")
    return pd.to_numeric(table[col].replace("", None), errors="raise")


def stock_snapshot(store: RawStore, comp: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Usa apenas I, II e IV. Chaves têm precedência de classe e PL da IV."""
    key = comp.replace("-", "")
    pl = load_tab4(store, key)
    assets = store.read_table(key, "tab_I")
    sectors = store.read_table(key, "tab_II")
    if any(f is None or f.empty for f in (pl, assets, sectors)):
        raise ValueError(f"Informe CVM de {comp} sem as tabelas I, II ou IV.")
    if _numeric(pl, "TAB_IV_A_VL_PL").isna().any():
        raise ValueError(f"Informe CVM de {comp} com PL em branco.")
    assets = _stable_one_row_per_cnpj(assets).set_index("cnpj")
    sectors = _stable_one_row_per_cnpj(sectors).set_index("cnpj")
    pl = pl.set_index("cnpj")
    for table in [assets, sectors]:
        if not pl.index.isin(table.index).all():
            raise ValueError(f"Informe de {comp} com cobertura incompleta da Tabela IV.")
    assets, sectors = assets.loc[pl.index], sectors.loc[pl.index]
    dc = pd.concat([_numeric(assets, key) for key in
                    ("TAB_I2A_VL_DIRCRED_RISCO", "TAB_I2B_VL_DIRCRED_SEM_RISCO")], axis=1).sum(axis=1, min_count=1)
    quotas = pd.concat([_numeric(assets, key) for key in
                       ("TAB_I2H_VL_COTA_FIDC", "TAB_I2I_VL_COTA_FIDC_NP")], axis=1).sum(axis=1, min_count=1)
    book = _numeric(assets, "TAB_I2_VL_CARTEIRA")
    frame = pd.DataFrame(dict(competencia=comp, pl=pl.pl, carteira_dc=dc,
                              is_fic_fidc=pl.DENOM_SOCIAL.str.contains(FIC_FIDC_PATTERN, na=False),
                              invested=quotas.div(book.where(book.gt(0)))),
                         index=pl.index).reset_index()
    return frame, assets, sectors


def stock_history(data_dir: Path, raw_dir: Path, *, through: str) -> tuple:
    """Estende a história validada, sem depender de painéis de prestadores ou de cenários."""
    base = ComparisonCut.from_data_dir(data_dir).competence
    if through < base:
        raise ValueError("O setorial não pode recuar em relação ao histórico publicado.")
    panel = pd.read_csv(data_dir / "vehicle_monthly.csv.gz", dtype={"cnpj": str}, low_memory=False,
                        usecols=["cnpj", "competencia", "pl", "carteira_dc", "is_fic_fidc",
                                 "reports_carteira_dc", "tp_registro"])
    panel = panel.loc[panel.competencia.le(base) & panel.tp_registro.ne("Sem Tab IV")].copy()
    panel.loc[~panel.reports_carteira_dc.eq(True), "carteira_dc"] = float("nan")
    if panel.duplicated(["competencia", "cnpj"]).any() or panel.pl.isna().any():
        raise ValueError("Histórico com PL ausente ou CNPJ duplicado na mesma competência.")
    curated = set(load_fic_perimeter_overrides(data_dir).cnpj_fundo)
    panel["fic"] = panel.is_fic_fidc.eq(True) | panel.cnpj.isin(curated)
    previous = panel[panel.competencia.eq(base)]
    store = RawStore(raw_dir, allow_download=False)
    sources, preliminary = {}, None
    past_dc = set(panel.loc[panel.carteira_dc.gt(0), "cnpj"])
    # O mês-base também fornece o detalhe da Tabela II se o mês novo for preliminar.
    latest = base
    try:
        for month in pd.period_range(base, through, freq="M")[1:]:
            comp = str(month)
            frame, a, s = stock_snapshot(store, comp)
            stats = pd.DataFrame([dict(competencia=x.competencia.iloc[0], n_veiculos=len(x), pl_total=x.pl.sum())
                                  for x in (previous, frame)])
            if build_competence_status(stats).publication_status.iloc[-1] != "completa":
                preliminary = comp
                break
            past_dc.update(frame.loc[frame.carteira_dc.gt(0), "cnpj"])
            if frame.loc[frame.cnpj.isin(curated), "carteira_dc"].gt(0).any():
                raise ValueError(f"FIC confirmado passou a reportar direitos creditórios em {comp}.")
            frame["fic"] = frame.is_fic_fidc | frame.cnpj.isin(curated)
            current = frame
            panel = pd.concat([panel, frame], ignore_index=True)
            previous = frame
            latest, assets, sectors = comp, a, s
            sources[comp] = file_sha256(store.ensure_month(month.strftime("%Y%m")))
        if latest == base:
            current, assets, sectors = stock_snapshot(store, base)
            if (set(previous.cnpj) != set(current.cnpj)
                or abs(previous.pl.sum() - current.pl.sum()) > .01):
                raise ValueError("O informe da competência-base mudou. Reconstrua o histórico antes de usá-lo.")
            sources[base] = file_sha256(store.ensure_month(base.replace("-", "")))
    finally:
        for archive in store._zip_cache.values():
            archive.close()
    candidates = current.invested.ge(.5) & current.carteira_dc.eq(0) & ~current.cnpj.isin(past_dc)
    uncertain = current.loc[candidates & ~current.cnpj.isin(previous.loc[previous.fic, "cnpj"])]
    return panel, assets, sectors, {"base": base, "comp": latest, "preliminary": preliminary,
                                     "possible_fic": len(uncertain), "possible_fic_pl": float(uncertain.pl.sum()),
                                     "monthly": sources, "vehicles": len(previous),
                                     "tab2": len(sectors), "raw_pl": float(previous.pl.sum())}


def look_through(stocks: pd.DataFrame, assets: pd.DataFrame, sectors: pd.DataFrame) -> dict:
    """Saldos de carteira e evidências de concentração, sem imputação ao PL."""
    cols = SEGMENT_FIELDS
    # Documentos dos cedentes não saem deste cálculo.
    ids = [c for c in assets if "_CPF_CNPJ_CEDENTE_" in c]
    multiple = assets[ids].apply(lambda s: s.str.replace(r"\D", "", regex=True)).replace(
        r"^0*$", pd.NA, regex=True
    ).nunique(axis=1).ge(2) if ids else None
    detail = []
    for label, group in [("Outros", stocks[stocks.type.eq("Outros")]),
                         (ND, stocks[stocks.type.eq(ND)]), ("Total ex-FIC", stocks)]:
        subset = sectors.loc[group.cnpj]
        values = {}
        for title, key in cols.items():
            x = _numeric(subset, key)
            values[title] = dict(value=x.sum(min_count=max(1, len(group))), count=int(x.notna().sum()))
        count = int(multiple.loc[group.cnpj].sum()) if multiple is not None else None
        detail.append(dict(label=label, items=values, vehicles=len(group), multi_cedent=count))
    by_focus = []
    for focus in FOCI:
        group = stocks.loc[stocks.type.eq("Outros") & stocks.focus.eq(focus)]
        subset = sectors.loc[group.cnpj]
        detected = group.cnpj.isin(multiple[multiple].index) if multiple is not None else None
        by_focus.append(dict(
            focus=focus, vehicles=len(group), pl=float(group.pl.sum()),
            multi_cedent=int(detected.sum()) if detected is not None else None,
            multi_pl=float(group.loc[detected, "pl"].sum()) if detected is not None else None,
            judicial=_numeric(subset, cols["Ações judiciais"]).sum(min_count=1),
            public_debt=_numeric(subset, cols["Precatórios"]).sum(min_count=1),
        ))
    return {"detail": detail, "fields": cols, "by_focus": by_focus,
            "new_columns": [x for x in sectors if "ANBIMA" in x.upper()]}


def stock_data(panel, assets, sectors, meta, lookup, series):
    eligible = panel.loc[~panel.fic & panel.competencia.ge("2015-01")].copy()
    eligible[["type", "focus"]] = classify(eligible.cnpj, lookup)
    receivables = eligible.groupby("competencia", as_index=False).carteira_dc.sum(min_count=1)
    bcb = build_expanded_credit_history(receivables, series_frames=series, latest_complete=meta["comp"])
    bcb_fields = ["competencia", "private_expanded_credit_total_brl", "loans_brl", "private_debt_brl",
                  "fidc_receivables_brl", "other_securitization_brl", "external_debt_brl", "securitization_brl"]
    periods = sorted(set(eligible.loc[eligible.competencia.str.endswith("-12"), "competencia"]) | {meta["comp"]})
    levels, opening = [], []
    for comp in periods:
        sub = eligible[eligible.competencia.eq(comp)]
        levels.append({"comp": comp, "pl": float(sub.pl.sum()), "count": len(sub)})
        if comp in periods[-4:]:
            opening.append(mix(sub, value="pl", comp=comp, stock=True))
    current = eligible[eligible.competencia.eq(meta["comp"])]
    return dict(meta=meta, pl=levels, credit=bcb[bcb_fields].rename(
                    columns={"private_expanded_credit_total_brl": "credit_total_brl"}).to_dict("records"),
                stocks=opening, evidence=look_through(current, assets, sectors))


def offer_data(offers, panel, lookup, comp):
    fidc = offers.loc[offers.canonical_instrument.eq(FIDC_CANONICAL)].copy()
    fidc[["type", "focus"]] = classify(fidc.issuer_cnpj, lookup)
    # Usa o último informe do emissor até o encerramento. Não atribui um setor pela razão social.
    by_cnpj = panel.set_index(["cnpj", "competencia"]).fic
    history = pd.merge_asof(
        fidc[["offer_id", "issuer_cnpj", "closing_date"]].sort_values("closing_date"),
        by_cnpj.reset_index().rename(columns={"cnpj": "issuer_cnpj"}).assign(
            report=lambda x: pd.to_datetime(x.competencia + "-01")
        ).sort_values("report"), by="issuer_cnpj", left_on="closing_date", right_on="report", direction="backward",
    ).set_index("offer_id")
    flags = fidc.offer_id.map(history.fic)
    fidc["fic"] = flags.eq(True) | fidc.issuer_name.str.contains(FIC_FIDC_PATTERN, na=False)
    mixes = []
    for end in comparisons(comp):
        cohort = matched_month(fidc, end)
        row = mix(cohort.loc[~cohort.fic], value="registered_volume_brl", comp=end, stock=False)
        row["excluded"] = float(cohort.loc[cohort.fic].registered_volume_brl.sum())
        row["gross"] = float(cohort.registered_volume_brl.sum())
        mixes.append(row)
    return dict(offers_comp=comp, issues=mixes, offers=top_offers(fidc, comp),
                tickets=[ticket(matched_month(fidc, end), end) for end in comparisons(comp, 4, False)],
                market=[market(offers, end) for end in comparisons(comp)])


# Alguns títulos de securitização são classificados como debêntures no anexo.
_INSTRUMENT_CVM = {
    "FIDC": {"COTAS DE FIDC"},
    "FII": {"COTAS DE FII"},
    "Debênture": {"DEBENTURES", "OUTROS TITULOS DE SECURITIZACAO"},
    "Notas comerciais": {"NOTAS COMERCIAIS"},
    "CPR-F": {"CEDULA DE PRODUTO RURAL FINANCEIRA"},
    "CRI": {"CERTIFICADOS DE RECEBIVEIS IMOBILIARIOS"},
    "CRA": {"CERTIFICADOS DE RECEBIVEIS DO AGRONEGOCIO"},
}


def issuer_label(raw: str) -> str:
    """Abrevia somente expressões societárias na denominação da oferta da CVM."""
    if not isinstance(raw, str) or not raw or not raw.isprintable():
        return ND
    name = " ".join(unicodedata.normalize("NFC", raw).upper().split())
    if not valid_issuer(name):
        return ND
    name = re.sub(r"\bFUNDO DE INVESTIMENTOS? EM DIREITOS CREDIT[ÓO]RIOS\b", "FIDC", name)
    name = re.sub(r"\bFUNDO DE INVESTIMENTO IMOBILI[ÁA]RIO\b", "FII", name)
    if re.search(r"\b(?:FIDC|FII)\b", name):
        # O campo de algumas ofertas termina no meio do sufixo de responsabilidade.
        name = re.sub(r"[\s-]+(?:DE )?(?:RESPONSABILID(?:ADE)?|(?:RESPONSABILIDADE|RESP\.?) "
                      r"(?:LIMITADA|LTDA)\.?|RL)$", "", name)
        name = name.replace("SEGMENTO ", "SEG. ")
    name = re.sub(r"\bS\.?A\.?$", "S.A.", name)
    return name if valid_issuer(name) else ND


def link_offers(ranks: dict, path: Path, *, selections: dict | None = None) -> dict[str, str]:
    """Indexa denominações por requerimento sem juntar linhas às séries financeiras."""
    columns = {"Numero_Requerimento", "Data_Registro", "Data_Encerramento", "CNPJ_Emissor",
               "Nome_Emissor", "Valor_Total_Registrado", "Valor_Mobiliario", "Tipo_Oferta",
               "Status_Requerimento"}
    with ZipFile(path) as archive:
        frame = pd.read_csv(archive.open("oferta_resolucao_160.csv"), sep=";", encoding="latin1",
                            dtype=str, keep_default_na=False, usecols=columns.__contains__)
    frame = frame.loc[frame.Status_Requerimento.eq("Oferta Encerrada") & frame.Tipo_Oferta.eq("PRIMARIA")].copy()
    frame["cnpj"] = frame.CNPJ_Emissor.str.replace(r"[./\s-]", "", regex=True).str.upper()
    frame["Numero_Requerimento"] = frame.Numero_Requerimento.str.strip()
    frame["instrument"] = frame.Valor_Mobiliario.map(normalize_text)
    frame["unique_request"] = ~frame.Numero_Requerimento.duplicated(keep=False)
    complete = frame.cnpj.str.fullmatch(r"[A-Z0-9]{12}[0-9]{2}") & frame.Numero_Requerimento.str.fullmatch(r"\d+")
    frame = frame.loc[complete]
    # unique_request is computed before incomplete rows are dropped, so an
    # ambiguous request never becomes a unique one during filtering.
    by_request = frame.loc[frame.unique_request].set_index("Numero_Requerimento")
    by_key = frame.groupby(["cnpj", "Data_Registro", "Data_Encerramento"], sort=False)
    issuers = {}

    def identify(request, instrument):
        if request in by_request.index:
            record = by_request.loc[request]
            if record.instrument in _INSTRUMENT_CVM.get(instrument, ()):
                return issuer_label(record.get("Nome_Emissor"))
        return ND

    for window, selection in (selections or {}).items():
        for row in selection["rows"]:
            request = row["id"]
            issuers[request] = identify(request, "FIDC")
            if issuers[request] == ND:
                logger.warning("Emissor N/D no requerimento %s (%s). Confira a identificação da CVM.", request, window)

    for window, period in ranks["registrations"].items():
        for row in period:
            key = (row.pop("cnpj"), row["registered"], row["date"])
            reason = "CNPJ, datas ou instrumento sem correspondência única"
            row.update(offer_id=None, offer_amount=None)
            if key[0] and key[1] and key in by_key.indices:
                group = by_key.get_group(key)
                match = group[group.instrument.isin(_INSTRUMENT_CVM.get(row["instrument"], ()))]
                if len(match) == 1 and match.iloc[0].unique_request:
                    offer = match.iloc[0]
                    amount = pd.to_numeric(offer.Valor_Total_Registrado, errors="coerce")
                    reason = "valor do requerimento ausente ou inferior à originação"
                    if pd.notna(amount) and amount + .01 >= row["amount"]:
                        request = offer.Numero_Requerimento
                        row.update(offer_id=request, offer_amount=float(amount))
                        issuers[request] = identify(request, row["instrument"])
                        if issuers[request] != ND:
                            continue
                        reason = "denominação ausente ou não publicável"
            logger.warning("Emissor N/D no registro %s (%s). Motivo: %s.", row.get("id", ND), window, reason)
    return issuers


def _bulletin(path: Path, url: str, cut: str, as_of: str) -> tuple[dict, str]:
    table, metadata = build_anbima_market_snapshot(
        path, comparison_cut=ComparisonCut.from_competence(cut), source_url=url, source_as_of_date=as_of,
    )
    data = table.loc[table.instrument_label.eq("FIDCs")].copy()
    return dict(zip(data.period_end.str[:7], data.closed_volume_brl)), metadata["source_reference_competence"]


def make_dataset(data_dir: Path, files: dict, cache: Path, *, as_of: str, online: bool) -> dict:
    """Calcula tudo em memória. As datas do Boletim, do ranking e do SGS são independentes."""
    def source(key):
        return Path(files[key]["path"])

    through = files["latest"]
    panel, assets, sectors, meta = stock_history(data_dir, source("monthly").parent, through=through)
    catalog = json.loads((data_dir / "metadata.json").read_text())
    meta["base_created"] = catalog["gerado_em_utc"][:10]
    reg = registry_counts(source("registry"))
    mapping_file = data_dir / "industry_anbima_classification.csv.gz"
    mapping = pd.read_csv(mapping_file, dtype=str, keep_default_na=False)
    version = json.loads((data_dir / "industry_anbima_classification_manifest.json").read_text())
    photo = version["source_published_date"]
    if (set(mapping.source_snapshot_date) != {photo} or len(mapping) != version["fidc_mapping_rows"]
            or mapping.mapping_status.eq("publicada").sum() != version["published_rows"]
            or version.get("mapping_sha256", file_sha256(mapping_file)) != file_sha256(mapping_file)):
        raise ValueError("Data ou contagem do cadastro ANBIMA divergente do manifesto.")
    lookup = type_lookup(mapping)
    if not lookup:
        raise ValueError("Cadastro ANBIMA sem classificação publicada.")
    all_series, bcb_hashes = {}, {}
    cache.mkdir(parents=True, exist_ok=True)
    for k, code in BCB_SERIES.items():
        path = cache / f"{code}.csv"
        if online:
            data = _download_series(code, end=ComparisonCut.from_competence(meta["comp"]).period_end.strftime("%d/%m/%Y"))
            data.to_csv(path, index=False)
        all_series[k] = pd.read_csv(path, dtype={"competencia": str})
        bcb_hashes[str(code)] = file_sha256(path)
    stocks = stock_data(panel, assets, sectors, meta, lookup, all_series)

    # A oferta tem seu próprio arquivo e pode avançar antes do PL.
    closing_limit = str(pd.Period(as_of, freq="M") - 1)
    offers, digest = load_public_primary_closed_offers(
        source("offers"), cutoff=ComparisonCut.from_competence(closing_limit).period_end.isoformat()
    )
    fidc = offers[offers.canonical_instrument.eq(FIDC_CANONICAL)]
    comp = fidc.closing_date.max().strftime("%Y-%m")
    if comp < meta["comp"]:
        raise ValueError("O arquivo de ofertas CVM termina antes do último informe consolidado.")
    flows = offer_data(offers, panel, lookup, comp)
    ranking_cut = workbook_reference_cut(source("ranking")).competence
    if ranking_cut != workbook_reference_cut(source("annex")).competence:
        raise ValueError("Ranking e anexo têm datas diferentes.")
    ranks = ranking(parse_ranking_workbook(source("ranking")), parse_ranking_totals(source("ranking")),
                    parse_annex_workbook(source("annex")), ranking_cut)
    issuers = link_offers(ranks, source("offers"), selections=flows["offers"])
    bulletin, available = _bulletin(source("bulletin"), files["bulletin"]["url"], comp, as_of)
    common = min(comp, available)
    compare = {"comp": common, "cvm": market(offers, common)["FIDCs"], "bulletin": bulletin[common]}
    # O ranking só fornece totais agregados. Nunca prorrogá-los ou encurtá-los.
    joined = {"cvm": None, "bulletin": None}
    if ranking_cut <= comp:
        joined["cvm"] = market(offers, ranking_cut)["FIDCs"]
    if ranking_cut <= available:
        if ranking_cut in bulletin:
            joined["bulletin"] = bulletin[ranking_cut]
        else:
            aligned, _ = _bulletin(source("bulletin"), files["bulletin"]["url"], ranking_cut, as_of)
            joined["bulletin"] = aligned[ranking_cut]
    ranks["comparison"] = joined
    lineage = {k: file_sha256(source(k)) for k in ("registry", "offers", "ranking", "annex", "bulletin")}
    lineage["issuers"] = issuer_digest(issuers, ranks["registrations"], lineage)
    if digest != lineage["offers"]:
        raise ValueError("Arquivo de ofertas alterado durante a leitura.")
    lineage.update(vehicles=file_sha256(data_dir / "vehicle_monthly.csv.gz"),
                   fic=file_sha256(data_dir / "fic_perimeter_overrides.csv"),
                   classification=file_sha256(mapping_file), bcb=bcb_hashes)
    return dict(schema=SCHEMA, as_of=as_of, **stocks, **flows, ranking=ranks, issuers=issuers, bulletin=bulletin,
                bulletin_comp=common, bulletin_available=available, comparison=compare,
                taxonomy_date=photo, registry=reg, lineage=lineage)
