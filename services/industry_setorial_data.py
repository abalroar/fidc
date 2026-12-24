"""Dados do setorial. Unidades monetárias em reais, participações em frações.

A observação no informe é um CNPJ por mês, com preferência por classe.
"""
from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
import math
import re

import pandas as pd

from services.industry_anbima import ANBIMA_FOCUS_BY_TYPE, ANBIMA_TYPES
from services.industry_comparative_period import ComparisonCut, MONTH_LABELS
from services.industry_public_offers import FIDC_CANONICAL, normalize_text

SCHEMA = "fidc-setorial-publico-v3"
FILENAME = "setorial.json"
ND = "N/D"
FOCI = ("Poder Público", "Multicarteira Outros", "Recuperação", "Sem foco")
TYPES = (*ANBIMA_TYPES, ND)
BUCKETS = ("< 10", "10–25", "25–50", "50–100", "100–200", "200–500", "≥ 500")
INSTRUMENTS = {
    FIDC_CANONICAL: "FIDCs",
    "DEBENTURES": "Debêntures",
    "CERTIFICADOS DE RECEBIVEIS IMOBILIARIOS": "CRI",
    "NOTAS COMERCIAIS": "Notas comerciais",
    "CERTIFICADOS DE RECEBIVEIS DO AGRONEGOCIO": "CRA",
}
# Recorte fixo. Impede que um novo rótulo CVM seja somado sem revisão.
OTHER_DEBT = {
    "NOTAS PROMISSORIAS", "CEDULA DE PRODUTO RURAL FINANCEIRA",
    "CERTIFICADO DE DIREITOS CREDITORIOS DO AGRONEGOCIO",
    "OUTROS TITULOS DE SECURITIZACAO", "CERTIFICADOS DE RECEBIVEIS",
}


def period(comp: str, *, stock: bool = False) -> str:
    year, month = map(int, comp.split("-"))
    if stock:
        return f"{MONTH_LABELS[month - 1]}/{year % 100:02d}"
    if month == 12:
        return str(year)
    if month == 1:
        return f"jan/{year % 100:02d}"
    return f"jan–{MONTH_LABELS[month - 1]}/{year % 100:02d}"


def comparisons(comp: str, years: int = 3, previous: bool = True) -> list[str]:
    cut = ComparisonCut.from_competence(comp)
    full = [f"{year}-12" for year in range(cut.year - years, cut.year)]
    if previous and cut.month != 12:
        full.append(f"{cut.year - 1}-{cut.month:02d}")
    return full + [comp]


def matched_month(frame: pd.DataFrame, comp: str, *, semester: bool = False) -> pd.DataFrame:
    cut = ComparisonCut.from_competence(comp)
    start = f"{cut.year}-07-01" if semester and cut.month == 12 else f"{cut.year}-01-01"
    return frame.loc[frame.closing_date.between(start, pd.Timestamp(cut.period_end))]


def windows(comp: str) -> dict[str, tuple[str, bool]]:
    """A primeira janela é o semestre fechado. Após a virada, o anexo pode ter só o ano novo."""
    cut = ComparisonCut.from_competence(comp)
    choices = {}
    if cut.month >= 6:
        number = 2 if cut.month == 12 else 1
        choices[f"{number}º sem/{cut.year % 100:02d}"] = (f"{cut.year}-{number*6:02d}", True)
    if cut.month != 6:
        choices[period(comp)] = (comp, False)
    return choices


def ratio(numerator: float, denominator: float) -> float | None:
    if pd.isna(numerator) or pd.isna(denominator) or denominator <= 0:
        return None
    return float(numerator / denominator)


def type_lookup(mapping: pd.DataFrame) -> dict[str, tuple[str, str]]:
    """O documento de classe prevalece. Fundo só entra se identifica uma única classe."""
    if mapping.cnpj_classe.isna().any() or mapping.cnpj_classe.eq("").any():
        raise ValueError("Classe sem CNPJ no cadastro ANBIMA.")
    if mapping.cnpj_classe.duplicated().any():
        raise ValueError("Cadastro ANBIMA com mais de uma linha por classe.")
    unique_funds = set(mapping.loc[~mapping.cnpj_fundo.duplicated(False), "cnpj_fundo"])
    fund_only = unique_funds - set(mapping.cnpj_classe)
    result = {}
    for row in mapping.itertuples():
        if row.mapping_status != "publicada":
            continue
        if (row.tipo_anbima not in ANBIMA_TYPES or
                row.foco_anbima and row.foco_anbima not in ANBIMA_FOCUS_BY_TYPE[row.tipo_anbima]):
            raise ValueError("Tipo ou foco ANBIMA fora do vocabulário publicado. Confira a versão do cadastro.")
        pair = (row.tipo_anbima, row.foco_anbima or "Sem foco")
        result[row.cnpj_classe] = pair
        if row.cnpj_fundo and row.cnpj_fundo in fund_only:
            result[row.cnpj_fundo] = pair
    return result


def classify(cnpjs: pd.Series, lookup: dict) -> pd.DataFrame:
    pairs = cnpjs.map(lambda key: lookup.get(key, (ND, ND)))
    return pd.DataFrame(pairs.tolist(), index=cnpjs.index, columns=["type", "focus"])


def mix(frame: pd.DataFrame, *, value: str, comp: str, stock: bool) -> dict:
    if frame.empty or frame[value].isna().any() or frame[value].sum() <= 0:
        raise ValueError(f"Saldo insuficiente para calcular a composição de {comp}.")
    kind = frame["type"]
    amount = frame[value]
    groups = amount.groupby(kind).sum().reindex(TYPES, fill_value=0)
    other = kind.eq("Outros")
    detail = amount[other].groupby(frame.loc[other, "focus"]).sum().reindex(FOCI, fill_value=0)
    if not math.isclose(detail.sum(), groups["Outros"], abs_tol=.01):
        raise ValueError("Os focos publicados de Outros e o saldo sem foco não conciliam com a categoria.")
    total = float(amount.sum())
    if not math.isclose(groups.sum(), total, abs_tol=.01):
        raise ValueError("Tipos e N/D não conciliam com o total.")
    return dict(comp=comp, label=period(comp, stock=stock), total=total, count=len(frame),
                covered=int(kind.ne(ND).sum()), coverage=1 - float(groups[ND])/total,
                amounts=groups.to_dict(), others=detail.to_dict())


def ticket(frame: pd.DataFrame, comp: str) -> dict:
    """A quantidade de PF só tem valor financeiro onde o preço é estimável."""
    amounts = frame.registered_volume_brl
    if amounts.empty or amounts.isna().any() or amounts.le(0).any():
        raise ValueError(f"Ofertas de {comp} ausentes ou sem valor registrado.")
    bins = pd.cut(amounts, [0, 1e7, 2.5e7, 5e7, 1e8, 2e8, 5e8, math.inf],
                  labels=BUCKETS, right=False)
    unit = amounts.div(frame.registered_quantity.where(frame.registered_quantity.gt(0)))
    placed = frame.placed_quantity
    people = frame.natural_person_quantity
    valid = unit.notna() & placed.gt(0) & people.between(0, placed)
    # Mesma convenção de industry_closed_offers_source. Quantidades inconsistentes
    # não podem multiplicar o volume de uma oferta acima do valor registrado.
    placed_brl = (placed * unit).clip(upper=amounts)
    pf_brl = (people * unit).clip(upper=amounts)
    target = frame.target_public.fillna("").map(normalize_text)
    covered = target.isin(["PROFISSIONAL", "QUALIFICADO", "PUBLICO GERAL"])
    total = amounts.sum()
    return dict(
        comp=comp, label=period(comp), count=len(amounts), total=float(total),
        mean=float(amounts.mean()), median=float(amounts.median()),
        counts=bins.value_counts(sort=False).reindex(BUCKETS, fill_value=0).to_dict(),
        amounts=amounts.groupby(bins, observed=False).sum().to_dict(),
        pf=ratio(pf_brl[valid].sum(), placed_brl[valid].sum()),
        capped=int((valid & placed.gt(frame.registered_quantity)).sum()),
        pf_coverage=ratio(amounts[valid].sum(), total),
        professional=ratio(amounts[target.eq("PROFISSIONAL")].sum(), amounts[covered].sum()),
        target_coverage=ratio(amounts[covered].sum(), total),
    )


def market(frame: pd.DataFrame, comp: str) -> dict:
    rows = matched_month(frame, comp)
    amounts = rows.groupby("canonical_instrument").registered_volume_brl.sum()
    values = {label: float(amounts[key]) if key in amounts else None
              for key, label in INSTRUMENTS.items()}
    others = rows.loc[rows.canonical_instrument.isin((set(INSTRUMENTS) | OTHER_DEBT) - {FIDC_CANONICAL})]
    if not len(others) or values["FIDCs"] is None:
        raise ValueError(f"Janela de emissões incompleta em {comp}.")
    return dict(comp=comp, label=period(comp), **values, demais=float(others.registered_volume_brl.sum()))


# Menções no campo textual da oferta. Não determinam o setor ou o tipo do fundo.
_ASSET_MENTIONS = (
    (r"CARTAO (?:DE )?BENEFICIO", "Cartão benefício"),
    (r"CONSIGNAD[OA]S?|CONSIGNACAO", "Consignado"),
    (r"INSS", "INSS"),
    (r"FGTS", "FGTS"),
    (r"VEICULOS?|AUTOMOVEIS?", "Veículos"),
    (r"RECEBIVEIS COMERCIAIS", "Recebíveis comerciais"),
    (r"(?:TRANSAC|OPERAC)(?:AO|OES) DE PAGAMENTO", "Pagamentos"),
    (r"FOTOVOLTAIC[OA]S?|ENERGIA SOLAR", "Energia solar"),
    (r"CREDITOS? JUDICIAIS|PRECATORIOS?", "Crédito judicial"),
    (r"EMPRESTIMOS? (?:PESSOAL|PESSOAIS)", "Crédito pessoal"),
    (r"CCBS?|CEDULAS? DE CREDITO BANCARI[OA]S?", "CCB"),
)


def asset_mention(value: object) -> str:
    """Mostra uma menção literal específica e, se só houver instrumento, a CCB."""
    if pd.isna(value):
        return ND
    description = normalize_text(value)
    return next((short for pattern, short in _ASSET_MENTIONS
                 if re.search(rf"\b(?:{pattern})\b", description)), ND)


def top_offers(frame: pd.DataFrame, comp: str) -> dict:
    result = {}
    for label, (end, sem) in windows(comp).items():
        cohort = matched_month(frame, end, semester=sem)
        selected = cohort.sort_values(["registered_volume_brl", "offer_id"],
                                      ascending=[False, True], kind="stable").head(15)
        rows = []
        for row in selected.itertuples():
            rows.append(dict(
                id=row.offer_id, date=row.closing_date.date().isoformat(),
                amount=row.registered_volume_brl, type=row.type, focus=row.focus,
                regime=row.distribution_regime or ND, asset=asset_mention(row.assets_target),
            ))
        if not rows:
            raise ValueError(f"Sem ofertas FIDC na janela de {label}.")
        result[label] = dict(rows=rows, universe=float(cohort.registered_volume_brl.sum()),
                             count=len(cohort), total=float(selected.registered_volume_brl.sum()))
    return result


def top_registrations(annex: pd.DataFrame, comp: str) -> dict:
    """Uma linha por registro, inclusive ligadas, como no quadro das maiores séries."""
    selected = annex.loc[annex.role.eq("originacao") & annex.block_code.astype(str).isin(["1", "2", "3"])].copy()
    selected["closing_date"] = pd.to_datetime(selected.data_encerramento)
    result = {}
    for label, (end, sem) in windows(comp).items():
        period_frame = matched_month(selected, end, semester=sem)
        if period_frame.registro_cvm.fillna("").str.strip().eq("").any():
            raise ValueError("O anexo ANBIMA contém originação sem registro.")
        rows = []
        if period_frame.valor_brl.isna().any() or period_frame.valor_brl.lt(0).any():
            raise ValueError("Anexo de originação com crédito ausente ou negativo.")
        # Um registro pode ter várias integralizações e parcelas nos tipos 1 e 3.
        for (reg, issuer_id, cls), group in period_frame.groupby(
            ["registro_cvm", "cnpj_emissor", "classe"], sort=False, dropna=False
        ):
            first = group.iloc[0]
            split = group.groupby(group.participante.str.strip().str.rstrip("*")).valor_brl.sum(min_count=1)
            amount = float(group.valor_brl.sum())
            if amount == 0:
                continue
            if not math.isclose(float(split.sum()), amount, abs_tol=.01):
                raise ValueError("Registro sem identificação completa dos coordenadores.")
            name = first.classe_label.split(" — ")[0]
            registered = group.data_registro_cvm.dropna().unique()
            rows.append(dict(id=reg, cnpj=issuer_id, offer_id=None, offer_amount=None,
                             registered=str(registered[0])[:10] if len(registered) == 1 else None,
                             date=group.closing_date.max().date().isoformat(), amount=amount,
                             linked=float(group.loc[group.block_code.astype(str).eq("3"), "valor_brl"].sum()) / amount,
                             coordinators=int(split.gt(0).sum()), largest=float(split.max())/amount,
                             instrument={"Fundo de Investimento Imobiliário": "FII",
                                         "Debêntures simples": "Debênture"}.get(name, name)))
        result[label] = sorted(rows, key=lambda r: (-r["amount"], r["id"]))[:12]
    return result


PRODUCTS = {
    "1": "Renda fixa consolidada", "1.3.1": "FIDC", "1.3.2": "CRI", "1.3.3": "CRA",
    "1.3.4": "CR", "2.2": "FII", "2.4": "FIP-IE", "2.5": "FIAGRO",
}


def ranking(official: pd.DataFrame, totals: pd.DataFrame, annex: pd.DataFrame, comp: str) -> dict:
    """Totais oficiais por produto e posições sem identificação nominal."""
    values = totals.set_index(["measure", "window", "ranking_code"], verify_integrity=True).total
    products = []
    for code, product in PRODUCTS.items():
        row = {"ranking_code": code, "product": product}
        for period_name, suffix in (("acumulado_ano", "ytd"), ("ultimos_12_meses", "ltm")):
            for measure, key in (("originacao_numero_operacoes", "operations"),
                                 ("originacao_valor", "market_volume_brl"), ("distribuicao_valor", "distribution")):
                value = values.get((measure, period_name, code))
                if pd.isna(value) or value < 0:
                    raise ValueError("Total por produto ausente no ranking.")
                row[f"{key}_{suffix}"] = float(value)
        products.append(row)

    fidc = official.loc[official.window.eq("acumulado_ano") & official.ranking_code.eq("1.3.1")].copy()
    fidc["key"] = fidc.participant.str.strip().str.rstrip("*").str.strip()
    counts = fidc.loc[fidc.measure.eq("originacao_numero_operacoes")].set_index("key", verify_integrity=True)
    placed = fidc.loc[fidc.measure.eq("originacao_valor") & fidc["rank"].notna()].sort_values("rank", kind="stable")
    # A ordem oficial pode divergir da ordem de volume após retificações.
    peers = [dict(rank=int(rank), volume_brl=float(amount), share=float(share),
                  operations=counts.value_brl_or_count.get(key))
             for rank, amount, share, key in placed[["rank", "value_brl_or_count", "share", "key"]].itertuples(index=False, name=None)]
    market_row = products[1]
    return dict(comp=comp, origination=market_row["market_volume_brl_ytd"],
                distribution=market_row["distribution_ytd"], operations=int(market_row["operations_ytd"]),
                products=products, peers=peers, registrations=top_registrations(annex, comp))


# Os nomes institucionais excluídos da publicação são verificados sem gravar as
# marcas nos artefatos. A comparação usa a grafia normalizada, inclusive siglas.
_EXCLUDED_TERMS = frozenset({
    "cfeb7dec6a21eb4de14df0161a44de22d92c3bb406921c0c790a1daa55ab9b1b",
    "4750622eb187faecfa6618c9e6c3ef3d286c50346cf3079d5ebbeda95499103b",
    "735ff2109a063ee1178abd3203153f92f8dc83a9ae7c93b7a77fce34372c65a8",
})


def valid_issuer(value: object) -> bool:
    """Admite só uma denominação empresarial, sem fórmulas, contatos ou notas."""
    if not isinstance(value, str) or not re.fullmatch(
        r"[A-ZÀ-ÖØ-Þ0-9][A-ZÀ-ÖØ-Þ0-9 '&.,()/ºª°+-]{1,159}", value
    ):
        return False
    plain = normalize_text(value)
    if value != " ".join(value.split()) or re.search(
        r"(?<!\w)(?:SIGILOS[OA]|CONFIDENCIAL|INTERN[OA]|RESTRIT[OA]|HTTP[S]?|WWW|CPF|CNPJ)(?!\w)"
        r"|\d(?:[./ -]*\d){10}|\.(?:COM|BR)\b", plain
    ):
        return False
    words = re.findall("[A-Z0-9]+", plain)
    if not re.search("[A-Z]{2}", plain) or plain in {"NAO INFORMADO", "NAO DISPONIVEL", "FIDC", "FII", "N/A"}:
        return False
    return all(sha256("".join(words[i:i+n]).encode()).hexdigest() not in _EXCLUDED_TERMS
               for i in range(len(words)) for n in range(1, min(4, len(words)-i) + 1))


def issuer_digest(issuers: dict, registrations: dict, lineage: dict) -> str:
    """Detecta mudanças no índice ou nos vínculos depois de processar os dois arquivos."""
    links = sorted((window, r["id"], r["offer_id"]) for window, rows in registrations.items() for r in rows)
    payload = [lineage["offers"], lineage["annex"], issuers, links]
    return sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# A única denominação admitida é a do emissor dos requerimentos selecionados.
SEGMENT_FIELDS = {
    "Industrial": "TAB_II_A_VL_INDUST", "Imobiliário": "TAB_II_B_VL_IMOBIL",
    "Comercial": "TAB_II_C_VL_COMERC", "Serviços": "TAB_II_D_VL_SERV",
    "Agronegócio": "TAB_II_E_VL_AGRONEG", "Financeiro": "TAB_II_F_VL_FINANC",
    "Consignado": "TAB_II_F2_VL_CRED_PESSOA_CONSIG", "Veículos": "TAB_II_F5_VL_VEICULO",
    "Outros financeiros": "TAB_II_F8_VL_OUTRO", "Cartão de crédito": "TAB_II_G_VL_CREDITO",
    "Factoring": "TAB_II_H_VL_FACTOR", "Setor público": "TAB_II_I_VL_SETOR_PUBLICO",
    "Precatórios": "TAB_II_I1_VL_PRECAT", "Ações judiciais": "TAB_II_J_VL_JUDICIAL",
    "Propriedade intelectual, marcas e patentes": "TAB_II_K_VL_MARCA", "Total da Tabela II": "TAB_II_VL_CARTEIRA",
}


def _validate_schema(data: dict) -> None:
    """Recusa campos adicionais e texto livre, inclusive em séries auxiliares."""
    def require(valid):
        if not valid:
            raise ValueError("Campo ou valor fora do formato de publicação do setorial.")

    def matches(value, pattern):
        require(isinstance(value, str) and re.fullmatch(pattern, value, flags=re.ASCII))

    def numeric(value):
        require(value is None or (type(value) in (int, float) and math.isfinite(value)))

    def exact(obj, keys):
        require(isinstance(obj, dict) and set(obj) == set(keys))

    def fields(obj, numbers="", other=""):
        exact(obj, numbers.split() + other.split())
        for key in numbers.split():
            numeric(obj[key])

    def amounts(mapping, keys):
        exact(mapping, keys)
        for value in mapping.values():
            numeric(value)

    def rows(sequence):
        require(isinstance(sequence, list) and sequence)
        return sequence

    month = r"[0-9]{4}-(?:0[1-9]|1[0-2])"
    day = month + r"-[0-9]{2}"
    digest = r"[0-9a-f]{64}"
    number = r"[0-9]{1,12}"
    fields(data, other="schema as_of meta pl credit stocks evidence offers_comp issues offers issuers tickets market "
                       "ranking bulletin bulletin_comp bulletin_available comparison taxonomy_date registry lineage")
    meta, rank, evidence = data["meta"], data["ranking"], data["evidence"]
    fields(meta, "possible_fic possible_fic_pl vehicles tab2 raw_pl", "base comp preliminary monthly base_created")
    fields(data["registry"], "total missing filled")
    fields(data["comparison"], "cvm bulletin", "comp")
    fields(rank, "origination distribution operations", "comp products peers registrations comparison")
    fields(rank["comparison"], "cvm bulletin")
    for value in (data["as_of"], data["taxonomy_date"], meta["base_created"]):
        matches(value, day)
        date.fromisoformat(value)
    for value in (meta["base"], meta["comp"], data["offers_comp"], data["bulletin_comp"],
                  data["bulletin_available"], data["comparison"]["comp"], rank["comp"]):
        matches(value, month)
    if meta["preliminary"] is not None:
        matches(meta["preliminary"], month)
    for key, value in meta["monthly"].items():
        matches(key, month)
        matches(value, digest)
    for key, value in data["bulletin"].items():
        matches(key, month)
        numeric(value)
    hashes = data["lineage"]
    fields(hashes, other="registry offers ranking annex bulletin vehicles fic classification bcb issuers")
    exact(hashes["bcb"], (str(i) for i in range(28183, 28193)))
    for key, value in hashes.items():
        if key != "bcb":
            matches(value, digest)
    for value in hashes["bcb"].values():
        matches(value, digest)
    for row in rows(data["pl"]):
        fields(row, "pl count", "comp")
        matches(row["comp"], month)
    for row in rows(data["credit"]):
        fields(row, "credit_total_brl loans_brl private_debt_brl fidc_receivables_brl other_securitization_brl "
                    "external_debt_brl securitization_brl", "competencia")
        matches(row["competencia"], month)
    for key in ("stocks", "issues", "market", "tickets"):
        for row in rows(data[key]):
            matches(row["comp"], month)
            require(row["label"] == period(row["comp"], stock=key == "stocks"))
            if key == "market":
                amounts({k: v for k, v in row.items() if k not in ("comp", "label")}, (*INSTRUMENTS.values(), "demais"))
            elif key == "tickets":
                fields(row, "count total mean median pf capped pf_coverage professional target_coverage",
                       "comp label counts amounts")
                amounts(row["counts"], BUCKETS)
                amounts(row["amounts"], BUCKETS)
            else:
                fields(row, "total count covered coverage" + (" excluded gross" if key == "issues" else ""),
                       "comp label amounts others")
                amounts(row["amounts"], TYPES)
                amounts(row["others"], FOCI)
    fields(evidence, other="detail fields by_focus new_columns")
    require(evidence["fields"] == SEGMENT_FIELDS and isinstance(evidence["new_columns"], list))
    for group in rows(evidence["detail"]):
        fields(group, "vehicles multi_cedent", "items label")
        exact(group["items"], SEGMENT_FIELDS)
        for item in group["items"].values():
            fields(item, "value count")
    for focus in rows(evidence["by_focus"]):
        fields(focus, "vehicles pl multi_cedent multi_pl judicial public_debt", "focus")
    require([r["ranking_code"] for r in rows(rank["products"])] == list(PRODUCTS))
    for product in rank["products"]:
        fields(product, "operations_ytd market_volume_brl_ytd distribution_ytd operations_ltm "
                        "market_volume_brl_ltm distribution_ltm", "ranking_code product")
        require(product["product"] == PRODUCTS[product["ranking_code"]])
    for item in rows(rank["peers"]):
        fields(item, "rank volume_brl share operations")
    exact(data["offers"], windows(data["offers_comp"]))
    requests = set()
    for selection in data["offers"].values():
        fields(selection, "universe count total", "rows")
        for item in rows(selection["rows"]):
            fields(item, "amount", "id date type focus regime asset")
            matches(item["id"], number)
            requests.add(item["id"])
            matches(item["date"], day)
            require(item["asset"] in (ND, *(tag for _, tag in _ASSET_MENTIONS)))
            require(item["type"] in TYPES)
            allowed = ANBIMA_FOCUS_BY_TYPE.get(item["type"], ())
            require(item["focus"] in ((ND,) if item["type"] == ND else (*allowed, "Sem foco")))
            require(item["regime"] in ("Garantia Firme de Colocação", "Melhores Esforços", "Misto", ND))
    exact(rank["registrations"], windows(rank["comp"]))
    for selection in rank["registrations"].values():
        for item in rows(selection):
            fields(item, "amount linked coordinators largest offer_amount", "id registered date instrument offer_id")
            matches(item["id"], r"(?:CVM/SRE/(?:AUT|ORD)/)?(?:FDC|FII|CPR|DEB|OTS|NOC|CRA|CRI|CR|FIP|NC|FIA)/"
                                r"(?:PRI/)?[0-9]{4}/[0-9]{1,8}")
            matches(item["date"], day)
            if item["registered"] is not None:
                matches(item["registered"], day)
            if item["offer_id"] is not None:
                matches(item["offer_id"], number)
                requests.add(item["offer_id"])
            require(item["instrument"] in ("FIDC", "CPR-F", "Notas comerciais", "Debênture", "FII",
                                           "CRI", "CRA", "CR", "FIAGRO", "FIP-IE"))
    exact(data["issuers"], requests)
    require(all(value == ND or valid_issuer(value) for value in data["issuers"].values()))
    require(hashes["issuers"] == issuer_digest(data["issuers"], rank["registrations"], hashes))


def validate(data: dict) -> None:
    """Verificações independentes das apresentações HTML, Excel e PowerPoint."""
    if data.get("schema") != SCHEMA:
        raise ValueError("Versão de dados do setorial incompatível.")

    _validate_schema(data)

    def check(left, right, label, tol=.01):
        if not math.isclose(left, right, rel_tol=1e-10, abs_tol=tol):
            raise ValueError(f"Divergência em {label}.")

    actual_date = date.fromisoformat(data["as_of"])
    rank = data["ranking"]
    for comp in (data["meta"]["comp"], data["offers_comp"], rank["comp"],
                 data["bulletin_comp"], data["bulletin_available"], data["credit"][-1]["competencia"]):
        if ComparisonCut.from_competence(comp).period_end > actual_date:
            raise ValueError("Competência posterior à data de consulta.")
    if date.fromisoformat(data["taxonomy_date"]) > actual_date:
        raise ValueError("Cadastro ANBIMA posterior à data de consulta.")
    meta = data["meta"]
    if meta["tab2"] != meta["vehicles"] or meta["vehicles"] < data["pl"][-1]["count"]:
        raise ValueError("Cobertura dos informes divergente.")
    if data["registry"]["total"] != data["registry"]["missing"] + data["registry"]["filled"]:
        raise ValueError("Cadastro de classes da CVM inconsistente.")
    pl = {row["comp"]: row["pl"] for row in data["pl"]}
    cut = data["meta"]["comp"]
    if (len(pl) != len(data["pl"]) or list(pl) != sorted(pl) or max(pl) != cut or
            any(f"{y}-12" not in pl for y in range(2015, int(cut[:4])))):
        raise ValueError("Série de PL com lacuna ou competência divergente.")
    if data["credit"][-1]["competencia"] > cut:
        raise ValueError("SGS posterior à última carteira de FIDCs.")
    credit_dates = [r["competencia"] for r in data["credit"]]
    if credit_dates != [m for m in pl if m < credit_dates[-1] and m.endswith("-12")] + [credit_dates[-1]]:
        raise ValueError("Histórico de crédito ampliado com lacuna ou período repetido.")
    for r in data["credit"]:
        check(r["fidc_receivables_brl"] + r["other_securitization_brl"], r["securitization_brl"], "securitização")
        check(sum(r[x + "_brl"] for x in ("loans", "private_debt", "securitization", "external_debt")),
              r["credit_total_brl"], "crédito ampliado", 3e6)
    flows = {r["comp"]: r["FIDCs"] for r in data["market"]}
    if list(flows) != comparisons(data["offers_comp"]):
        raise ValueError("Comparativos de emissões incompletos.")
    if [t["comp"] for t in data["tickets"]] != comparisons(data["offers_comp"], 4, False):
        raise ValueError("Série de tíquetes incompleta.")
    for t in data["tickets"]:
        if set(t["counts"]) != set(BUCKETS) or set(t["amounts"]) != set(BUCKETS):
            raise ValueError("Faixas de tíquete divergentes.")
        check(t["mean"] * t["count"], t["total"], "tíquete médio")
        check(sum(t["counts"].values()), t["count"], "número de ofertas")
        check(sum(t["amounts"].values()), t["total"], "volume por faixa")
        if t["comp"] in flows:
            check(t["total"], flows[t["comp"]], "volume por oferta")
        for key in ("professional", "pf", "target_coverage", "pf_coverage"):
            if t[key] is not None and not 0 <= t[key] <= 1:
                raise ValueError("Participação inválida na tabela de tíquete.")
    for source, expected in [("stocks", list(pl)[-4:]), ("issues", list(flows))]:
        if [x["comp"] for x in data[source]] != expected:
            raise ValueError("Períodos inconsistentes na classificação.")
        for r in data[source]:
            if set(r["amounts"]) != set(TYPES) or set(r["others"]) != set(FOCI) or not 0 <= r["covered"] <= r["count"]:
                raise ValueError("Cobertura ou categorias de FIDC inconsistentes.")
            check(sum(r["others"].values()), r["amounts"]["Outros"], "abertura de Outros")
            check(sum(r["amounts"].values()), r["total"], "tipos + N/D")
            check(r["coverage"], 1 - r["amounts"][ND] / r["total"], "cobertura de tipos", 1e-9)
            if source == "stocks":
                check(r["total"], pl[r["comp"]], "PL do gráfico por tipo")
            else:
                check(r["total"] + r["excluded"], flows[r["comp"]], "emissões brutas e ex-FIC")
    evidence = data["evidence"]
    split = evidence["by_focus"]
    if [row["focus"] for row in split] != list(FOCI) or [row["label"] for row in evidence["detail"]] != ["Outros", ND, "Total ex-FIC"]:
        raise ValueError("Foco ou universo ausente na abertura de Outros.")
    if evidence["new_columns"]:
        raise ValueError("Novo campo ANBIMA no informe CVM. Confira a classificação antes de atualizar.")
    fields = evidence["fields"]
    main_segments = {code.split("_")[2]: name for name, code in fields.items() if len(code.split("_")[2]) == 1}
    if set(main_segments) != set("ABCDEFGHIJK") or "Total da Tabela II" not in fields:
        raise ValueError("Faltam segmentos da Tabela II.")
    for group in evidence["detail"]:
        items = group["items"]
        if set(items) != set(fields) or any(
            not 0 <= entry["count"] <= group["vehicles"]
            or (entry["value"] is not None) != (entry["count"] == group["vehicles"] > 0)
            for entry in items.values()
        ):
            raise ValueError("Cobertura dos valores da Tabela II inconsistente.")
        total = items["Total da Tabela II"]["value"]
        balances = [items[k]["value"] for k in main_segments.values()]
        if total is not None and all(x is not None for x in balances):
            check(sum(balances), total, "segmentos da Tabela II", max(.01, .01 * group["vehicles"]))
    for row in split:
        check(row["pl"], data["stocks"][-1]["others"][row["focus"]], "PL de Outros por foco")
    check(sum(row["vehicles"] for row in split), evidence["detail"][0]["vehicles"], "CNPJs de Outros")
    if evidence["detail"][0]["multi_cedent"] is not None:
        check(sum(row["multi_cedent"] for row in split), evidence["detail"][0]["multi_cedent"], "cedentes de Outros")
    common = data["comparison"]
    if common["comp"] != min(data["offers_comp"], data["bulletin_available"]) or common["comp"] != data["bulletin_comp"]:
        raise ValueError("CVM e Boletim em janelas diferentes.")
    check(common["bulletin"], data["bulletin"][common["comp"]], "valor do Boletim")
    if common["comp"] in flows:
        check(common["cvm"], flows[common["comp"]], "comparação com a CVM")
    for key, available in [("cvm", data["offers_comp"]), ("bulletin", data["bulletin_available"])]:
        aligned = (rank["comparison"] or {}).get(key)
        if (aligned is not None) != (rank["comp"] <= available):
            raise ValueError("Comparação em janela indisponível para o ranking.")
        if rank["comp"] == common["comp"]:
            check(aligned, common[key], "ranking e emissões")
        series = flows if key == "cvm" else data["bulletin"]
        if rank["comp"] in series:
            check(aligned, series[rank["comp"]], f"total comparável de {key}")
    product = next(x for x in rank["products"] if x["ranking_code"] == "1.3.1")
    check(rank["origination"], product["market_volume_brl_ytd"], "originação de FIDCs")
    check(rank["distribution"], product["distribution_ytd"], "distribuição de FIDCs")
    check(rank["operations"], product["operations_ytd"], "número de operações ANBIMA")
    check(sum(x["volume_brl"] for x in rank["peers"]), rank["origination"], "parcelas por coordenador")
    for x in rank["peers"]:
        check(x["share"], x["volume_brl"] / rank["origination"], "participação por coordenador", 1e-8)
    if list(data["offers"]) != list(windows(data["offers_comp"])) or list(rank["registrations"]) != list(windows(rank["comp"])):
        raise ValueError("Períodos das listas de maiores operações divergentes.")

    def check_rows(rows, label, comp):
        end, semester = windows(comp)[label]
        start = end[:4] + ("-07" if semester and end.endswith("-12") else "-01")
        if any(not start <= row["date"][:7] <= end for row in rows):
            raise ValueError("Operação fora da janela selecionada.")
        if any(a["amount"] < b["amount"] for a, b in zip(rows, rows[1:])):
            raise ValueError("Operações fora de ordem.")

    for label, top in data["offers"].items():
        rows = top["rows"]
        check_rows(rows, label, data["offers_comp"])
        check(sum(r["amount"] for r in rows), top["total"], "maiores ofertas")
        if (len(rows) != min(15, top["count"]) or len({r["id"] for r in rows}) != len(rows)
                or top["total"] > top["universe"] + .01):
            raise ValueError("Seleção de ofertas inconsistente.")
    for label, rows in rank["registrations"].items():
        check_rows(rows, label, rank["comp"])
        keys = {x["id"] for x in rows}
        if not rows or len(keys) != len(rows) or len(rows) > 12 or any(
            not (0 < r["largest"] <= 1 and 0 <= r["linked"] <= 1 and r["coordinators"] >= 1)
            or (r["offer_id"] is None) != (r["offer_amount"] is None)
            or (r["offer_id"] and r["offer_amount"] + .01 < r["amount"])
            for r in rows
        ):
            raise ValueError("Maiores registros do anexo inconsistentes.")
