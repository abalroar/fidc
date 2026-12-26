"""Uma ordem e uma memória de cálculo para a tela, o Excel e o PowerPoint."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite

from services.industry_setorial_data import (
    BUCKETS, FOCI, INSTRUMENTS, ND, TYPES, period, validate,
)

INDEX = (
    "Evolução da indústria",
    "Crédito ampliado e carteira dos FIDCs",
    "Emissões de renda fixa",
    "Emissões por tíquete",
    "Ranking ANBIMA",
    "As 15 maiores ofertas de FIDCs",
    "Maiores operações de renda fixa e híbridos",
    "Saldo e tipos de FIDCs",
    "Riscos e mitigantes",
    "Lições aprendidas",
)
SHEETS = ("Indústria", "Crédito", "Emissões", "Tíquete", "Ranking", "Ofertas", "Registros",
          "Tipos", "Riscos", "Lições")
CVM = ("Informe mensal da CVM", "https://dados.cvm.gov.br/dataset/fidc-doc-inf_mensal")
OFFER = ("Ofertas da CVM", "https://dados.cvm.gov.br/dataset/oferta-distrib")
SGS = ("Séries do BCB", "https://www3.bcb.gov.br/sgspub/")
RANK = ("Ranking de renda fixa e híbridos", "https://data.anbima.com.br/publicacoes/ranking-de-renda-fixa-e-hibridos")
RULES = ("Metodologia do ranking, itens 6 a 26", "https://data-strapi.prd.anbima.com.br/uploads/Metodologia_RF_Hib_2026_2_b892ba3858.pdf#page=4")
REGISTER = ("Fundos 175 da ANBIMA", "https://data.anbima.com.br/datasets/fundos-175-caracteristicas-publico/detalhes")
CIRCULAR = ("Circular ANBIMA 2026/000033", "https://www.anbima.com.br/pt_br/autorregular/circulares/integra/circular/proposta-de-nova-classificacao-para-fidcs-entra-em-audiencia-publica/numero/2026-000033.htm")
DRAFT = ("Minuta da ANBIMA, arts. 37 a 45", "https://www.anbima.com.br/data/files/22/04/28/35/2FEE1A103AD8EA1A692BA2A8/Compare%20-%20Regras%20e%20Procedimentos%20do%20Codigo%20de%20AGRT.pdf#page=210")
SUPPLEMENT = ("Suplemento G da Resolução CVM 175", "https://conteudo.cvm.gov.br/export/sites/cvm/legislacao/resolucoes/anexos/100/resol175consolid_Suplementos.pdf#page=31")
BULLETIN = ("Boletim ANBIMA", "https://data.anbima.com.br/publicacoes/boletim-de-mercado-de-capitais")
LAWS = (
    ("Lei 14.031/2020", "https://www.planalto.gov.br/ccivil_03/_ato2019-2022/2020/lei/l14031.htm"),
    ("Lei 14.430/2022", "https://www.planalto.gov.br/ccivil_03/_ato2019-2022/2022/lei/l14430.htm"),
    ("Resolução CVM 175", "https://conteudo.cvm.gov.br/legislacao/resolucoes/resol175.html"),
    ("Decreto 12.466/2025", "https://www.planalto.gov.br/ccivil_03/_ato2023-2026/2025/decreto/d12466.htm"),
)
NATURES = (
    ("Consignado, inclusive operações com saque-aniversário do FGTS", "F2 cobre consignado, sem isolar FGTS"),
    ("Empréstimos pessoais ou corporativos", "F1, F3 e F4 são aproximações"),
    ("Financiamento educacional", "D3 identifica serviços educacionais"),
    ("Financiamento à saúde", "Sem abertura específica"),
    ("Financiamento imobiliário residencial", "F7"),
    ("Financiamento imobiliário comercial", "F6 trata de empresas"),
    ("Financiamento de veículos", "F5"),
    ("Financiamento da cadeia produtiva", "Sem abertura específica"),
    ("Financiamento ao consumo", "C2 identifica varejo"),
    ("Recebíveis comerciais ou de serviços", "C e D têm escopo mais amplo"),
    ("Cartões e fluxos de meios de pagamento", "G cobre cartão de crédito"),
    ("Fornecimento contínuo", "D2 cobre parte dos serviços públicos"),
    ("Créditos públicos, judiciais e não padronizados", "I e J cobrem parte dos créditos"),
    ("Outras modalidades de direitos creditórios", "F8 só trata de outros financeiros"),
    ("Multirrecebíveis", "Sem correspondência direta"),
)
PROPOSAL_MONTH = "2026-11"  # Circular ANBIMA 2026/000033.
CAGR_WINDOWS = ((2015, 2018), (2018, 2023))
PARTIAL_YEARS = ("2022", "2023")


@dataclass
class Table:
    title: str
    headers: tuple
    formats: tuple
    rows: list
    chart: str = ""
    highlights: tuple = ()
    # Rótulo da linha e cabeçalho da coluna. Só os quadros de texto admitem variações.
    slide_cells: dict[tuple[str, str], str] = field(default_factory=dict)

    def __post_init__(self):
        if len(self.headers) != len(self.formats) or any(len(r) != len(self.headers) for r in self.rows):
            raise ValueError(f"Colunas inconsistentes em {self.title}.")
        if self.slide_cells:
            labels = [row[0] for row in self.rows]
            if self.chart or any(kind != "txt" for kind in self.formats) or any(
                labels.count(label) != 1 or self.headers.count(header) != 1 or header == self.headers[0]
                for label, header in self.slide_cells
            ):
                raise ValueError(f"Redação de célula inválida em {self.title}.")


@dataclass(frozen=True)
class SlideText:
    """Redação para projeção. Os valores vêm do mesmo recorte dos quadros."""

    title: str
    subtitle: str
    source: str
    notes: tuple[str, ...] = ()
    # Parágrafos de apoio cuja redação para o apresentador difere da tela.
    detail: dict[int, str] = field(default_factory=dict)
    # Chaves de requerimento (06) ou registro (07), nunca posições da tabela.
    issuers: dict[str, str] = field(default_factory=dict)


@dataclass
class Page:
    number: int
    source: str
    headline: str
    tables: list[Table]
    notes: tuple
    slide: SlideText
    links: tuple = ()
    detail: tuple = ()
    supporting: tuple = ()
    consulted: str = ""

    @property
    def title(self):
        return INDEX[self.number - 1]

    @property
    def sheet(self):
        return f"{self.number:02d} {SHEETS[self.number - 1]}"


_PLACES = {"n0": 0, "n1": 1, "n2": 2, "p0": 0, "pct": 1, "p2": 2, "delta": 1, "delta2": 2}
_SEPARATORS = str.maketrans(".,", ",.")


def _number_code(kind):
    decimal = "." + "0" * _PLACES[kind] if _PLACES[kind] else ""
    code = "#,##0" + decimal if kind.startswith("n") else "0" + decimal + "%"
    return f"+{code};-{code};{code}" if kind.startswith("delta") else code


NUM_FORMATS = {kind: _number_code(kind) for kind in _PLACES} | {"rank": '0"º"'}


def _display_value(v, kind):
    number = Decimal(str(v)) * (1 if kind.startswith("n") else 100)
    unit = Decimal(1).scaleb(-_PLACES[kind])
    return number.quantize(unit, rounding=ROUND_HALF_UP)


def precision(kind, values):
    """Aumenta a precisão do conjunto quando o décimo apaga uma diferença pequena."""
    finer = {"n1": "n2", "pct": "p2", "delta": "delta2"}.get(kind)
    if not finer:
        return kind
    seen = {}
    for v in values:
        if v is None or not isfinite(v):
            continue
        coarse, fine = _display_value(v, kind), _display_value(v, finer)
        if (not coarse and v != 0) or (abs(coarse) < 1 and seen.setdefault(coarse, fine) != fine):
            return finer
    return kind


def fmt(v, kind="n1"):
    """Formata somente a saída. Distingue ausência, zero e frações inferiores à escala."""
    if v is None or v == "":
        return ND
    if kind == "txt":
        return str(v)
    if not isfinite(v):
        return ND
    if kind == "rank":
        return fmt(v, "n0") + "º"
    rounded = _display_value(v, kind)
    suffix = "" if kind.startswith("n") else "%"
    prefix = "+" if kind.startswith("delta") and rounded > 0 else ""
    if not rounded:
        if v != 0:
            prefix = "< " if v > 0 else "> -"
            rounded = Decimal(1).scaleb(-_PLACES[kind])
        else:
            rounded = abs(rounded)
    return prefix + f"{rounded:,.{_PLACES[kind]}f}".translate(_SEPARATORS) + suffix


def chart_number_format(kind, values):
    """Rótulos e células nativas das séries não negativas usam a mesma precisão."""
    code = NUM_FORMATS[kind]
    small = next((v for v in values if v is not None and v > 0 and not _display_value(v, kind)), None)
    if small is None:
        return code
    scale = 1 if kind.startswith("n") else 100
    cutoff = Decimal(1).scaleb(-_PLACES[kind]) / (2 * scale)
    # Um espaço comum permite que o leitor quebre o sinal em outra linha.
    limit = fmt(small, kind).replace("< ", "<")
    return f'[>={cutoff:f}]{code};[>0]"{limit}";{code}'


def _partial(series):
    return " e ".join(r["label"] for r in series if r["label"] in PARTIAL_YEARS)


def scaled(n, divisor=1e9):
    return n / divisor if n is not None else None


def change(a, b, exponent=1):
    if a is None or b is None or b <= 0:
        return None
    return (a / b) ** exponent - 1


def _movement(rate):
    if rate is None:
        return "tem variação indisponível"
    if rate == 0:
        return "ficou estável"
    return f'{"cresceu" if rate > 0 else "caiu"} {fmt(abs(rate), "pct")}'


def _when(window):
    return ("no " if "sem/" in window else "em ") + window


def stock_label(comp):
    return comp[:4] if comp.endswith("-12") else period(comp, stock=True)


def _industry(d):
    pl = d["pl"]
    meta = d["meta"]
    last, prev = pl[-1], pl[-2]
    levels = {x["comp"]: x["pl"] for x in pl}
    rates = []
    for a, b in CAGR_WINDOWS:
        if f"{a}-12" in levels and f"{b}-12" in levels:
            rates.append((f"{a}–{b} · ao ano", change(levels[f"{b}-12"], levels[f"{a}-12"], 1/(b-a))))
    annual = " e ".join(label.split(" · ")[0] for label, _ in rates)
    rates.extend((stock_label(y["comp"]), change(y["pl"], x["pl"])) for x, y in zip(pl[-4:], pl[-3:]))
    headline = (f'O PL ex-FIC chegou a R$ {fmt(scaled(last["pl"]))} bi em {period(last["comp"], stock=True)}, '
                f'{fmt(change(last["pl"], prev["pl"]), "delta")} desde {period(prev["comp"], stock=True)}.')
    tables = [
        Table("Patrimônio líquido dos FIDCs · R$ bi", ("Data", "PL ex-FIC"), ("txt", "n1"),
              [(stock_label(r["comp"]), scaled(r["pl"])) for r in pl], "bar"),
        Table("Variação do PL", ("Período", "Variação"), ("txt", "delta"), rates, highlights=(len(rates)-1,)),
        Table("Marcos do período", ("Data", "Mudança"), ("txt", "txt"), [
            ("Jul/20", "A Lei 14.031 alterou as regras de liquidação dos arranjos de pagamento."),
            ("Ago/22", "A Lei 14.430 definiu regras gerais de securitização."),
            ("Dez/22", "A CVM publicou a Resolução 175 sobre fundos e classes."),
            ("Mai/25", "O Decreto 12.466 alterou o IOF sobre crédito. Houve revisões posteriores."),
        ], slide_cells={
            ("Mai/25", "Mudança"): "O Decreto 12.466 alterou o IOF sobre crédito, com revisões posteriores.",
        }),
    ]
    notes = (f'CVM · Tabela IV. Dos {fmt(meta["vehicles"], "n0")} CNPJs com PL, '
             f'{fmt(last["count"], "n0")} compõem a série ex-FIC. Cada ano fechado usa dezembro.',
             "O filtro retira fundos de cotas identificados pela denominação ou por evidência da carteira.")
    if meta["preliminary"]:
        notes += (f'{period(meta["preliminary"], stock=True)} está preliminar e fica fora dos gráficos.',)
    return Page(1, f'CVM · Informe mensal · {period(last["comp"], stock=True)}', headline, tables, notes,
                slide=SlideText(
                    f'O PL dos FIDCs ex-FIC chegou a R$ {fmt(scaled(last["pl"]))} bi em {period(last["comp"], stock=True)}',
                    f'O saldo {_movement(rates[-1][1])} desde {period(prev["comp"], stock=True)}',
                    f'Fontes: CVM, Informe Mensal de FIDCs, Tabela IV, {period(last["comp"], stock=True)}, e atos normativos citados.',
                    (f'A série inclui {fmt(last["count"], "n0")} dos {fmt(meta["vehicles"], "n0")} CNPJs com PL '
                     'e exclui os fundos de cotas identificados pela denominação ou pela composição da carteira.',
                     'Nos anos completos, considera-se o saldo de dezembro.' +
                     (f' As variações de {annual} correspondem às taxas de crescimento anual composto.' if annual else ''),
                     *notes[2:]),
                    detail={2: "As demais variações comparam cada saldo com o de dezembro do ano anterior.",
                            3: f'O painel da CVM gerado em {br_date(meta["base_created"])} cobre o histórico até '
                               f'{period(meta["base"], stock=True)}. Os meses seguintes usam os informes mensais disponíveis na data da consulta.'},
                ),
                links=(CVM, *LAWS),
                detail=(f'O PL total é de R$ {fmt(meta["raw_pl"]/1e9)} bi. A exclusão de FICs retira '
                        f'R$ {fmt((meta["raw_pl"]-last["pl"])/1e9)} bi para reduzir dupla contagem.',
                        f'{meta["possible_fic"]} veículos com R$ {fmt(meta["possible_fic_pl"]/1e9)} bi '
                        "em PL têm pelo menos metade da carteira em cotas de FIDC e nenhum crédito direto positivo "
                        "no histórico observado. Permanecem na série até confirmação.",
                        "As taxas de 2015–2018 e 2018–2023 são compostas. As demais comparam cada saldo com dezembro anterior.",
                        f'O histórico até {period(meta["base"], stock=True)} vem do painel da CVM gerado pelo estudo em {br_date(meta["base_created"])}. '
                        "Os meses seguintes usam os informes mensais disponíveis na data da consulta."))


def _credit(d):
    data = d["credit"]
    last = data[-1]
    total, fidc = "credit_total_brl", "fidc_receivables_brl"
    keys = ["loans_brl", "private_debt_brl", fidc, "other_securitization_brl", "external_debt_brl"]
    names = ("Empréstimos", "Títulos privados", "FIDCs", "Demais securitizações", "Dívida externa")
    now = period(last["competencia"], stock=True)
    growth = [(stock_label(y["competencia"]), change(y[total], x[total]), change(y[fidc], x[fidc]))
              for x, y in zip(data[-4:], data[-3:])]
    return Page(2, f"BCB e CVM · Último mês comum · {now}",
                f'A carteira de FIDCs variou {fmt(growth[-1][2], "delta")} no ano. '
                f'O crédito ampliado sem títulos públicos variou {fmt(growth[-1][1], "delta")}.',
                [Table("Crédito ampliado sem títulos públicos · R$ bi", ("Data", *names), ("txt",)+("n0",)*5,
                       [(stock_label(row["competencia"]), *(scaled(row[k]) for k in keys)) for row in data], "stack"),
                 Table("Saldos e variação desde dezembro anterior", ("Data", "Crédito ampliado · R$ bi", "Variação", "Carteira FIDCs · R$ bi", "Variação"),
                       ("txt", "n0", "delta", "n0", "delta"),
                       [(label, scaled(row[total]), rate, scaled(row[fidc]), rate_fidc)
                        for row, (label, rate, rate_fidc) in zip(data[-3:], growth)], highlights=(2,))],
                (f'Em {now}, os R$ {fmt(last["securitization_brl"]/1e9, "n0")} bi de securitização do BCB incluem '
                 f'R$ {fmt(last[fidc]/1e9, "n0")} bi de direitos creditórios na estimativa do estudo.',
                 "A parcela de FIDCs usa a carteira da Tabela I da CVM. O restante é a diferença para o saldo de securitização do BCB."),
                slide=SlideText(
                    f'A carteira dos FIDCs {_movement(growth[-1][2])} no ano até {now}',
                    f'No mesmo período, o crédito ampliado sem títulos públicos {_movement(growth[-1][1])}',
                    f'Fontes: BCB, séries SGS 28183 a 28192, e CVM, Informe Mensal de FIDCs, Tabela I. Último mês comum em {now}.',
                    (f'O BCB informou R$ {fmt(scaled(last["securitization_brl"]), "n0")} bi em securitizações, dos quais '
                     f'R$ {fmt(scaled(last[fidc]), "n0")} bi correspondem à estimativa de direitos creditórios dos FIDCs com base na Tabela I da CVM.',
                     'O saldo das demais securitizações corresponde à diferença entre os dois valores, sujeita a divergências de arredondamento na soma das parcelas.'),
                ),
                links=(SGS, CVM), detail=("O crédito ampliado abrange empréstimos, títulos e dívida externa do setor não financeiro. "
                         "O total exibido exclui títulos públicos. A diferença residual não identifica isoladamente CRI e CRA.",
                         "As séries SGS 28183 a 28192 estão em R$ milhões na origem. As somas podem diferir pelo arredondamento do BCB."),
                supporting=(Table("Conciliação dos saldos · R$ bi", ("Data", "Total sem títulos públicos", "Securitização", "Carteira FIDCs", "Demais"),
                                  ("txt",)+("n1",)*4, [(stock_label(r["competencia"]), scaled(r[total]),
                                      scaled(r["securitization_brl"]), scaled(r[fidc]), scaled(r["other_securitization_brl"])) for r in data]),))


def _market(d):
    rows, bridge = d["market"], d["comparison"]
    partial = _partial(rows)
    full = [row for row in rows if row["comp"].endswith("-12")]
    latest = rows[-1]
    current = latest["comp"]
    cols = [(full[-2], full[-1])]
    if not current.endswith("-12"):
        cols.append((rows[-2], latest))
    else:
        cols.insert(0, (full[-3], full[-2]))
    keys = ["FIDCs", "demais", *list(INSTRUMENTS.values())[1:]]
    table = [(k if k != "demais" else "Demais elegíveis", *(change(y[k], x[k]) for x, y in cols)) for k in keys]
    label = period(bridge["comp"])
    return Page(3, f'CVM · {period(current)}    /    ANBIMA · Boletim · {period(d["bulletin_comp"])}',
                f'Em {label}, a ANBIMA apurou R$ {fmt(bridge["bulletin"]/1e9)} bi encerrados em FIDCs. '
                f'As ofertas primárias da CVM somaram R$ {fmt(bridge["cvm"]/1e9)} bi registrados.',
                [Table("FIDCs · R$ bi por fonte", ("Período", "CVM · registrado", "ANBIMA · encerrado"),
                       ("txt", "n1", "n1"), [(r["label"], scaled(r["FIDCs"]), scaled(d["bulletin"].get(r["comp"])))
                       for r in rows if r["comp"].endswith("-12") or r is latest], "group"),
                 Table("CVM · Volume registrado em R$ bi", ("Período", "FIDCs", "Demais elegíveis"),
                       ("txt", "n1", "n1"), [(r["label"], scaled(r["FIDCs"]), scaled(r["demais"]))
                       for r in rows if r["comp"].endswith("-12") or r is latest], "group"),
                 Table("CVM · Variação sobre o mesmo período do ano anterior", ("Instrumento", *(y["label"] for x,y in cols)),
                       ("txt", "delta", "delta"), table, highlights=(0,))],
                ("CVM · Valor registrado das ofertas públicas primárias encerradas, no mês de encerramento.",
                 "ANBIMA · O Boletim informa o valor encerrado e pode incluir ofertas secundárias. As séries não se somam." +
                 (" A CVM tem cobertura parcial em 2023." if any(x["comp"] == "2023-12" for x in rows) else "")),
                slide=SlideText(
                    f'As ofertas primárias de FIDCs registraram R$ {fmt(scaled(bridge["cvm"]))} bi em {label}',
                    f'A ANBIMA apurou R$ {fmt(scaled(bridge["bulletin"]))} bi em ofertas encerradas de FIDCs no mesmo período',
                    f'Fontes: CVM, Ofertas de Distribuição, {period(current)}, e ANBIMA, Boletim de Mercado de Capitais, {label}.',
                    ('A série da CVM considera o valor registrado de cada oferta primária no mês de encerramento'
                     + (f', com cobertura parcial em {partial}.' if partial else '.'),
                     'O Boletim da ANBIMA pode incluir ofertas secundárias. Os valores das duas séries não devem ser somados.'),
                    detail={1: 'Cada coluna mantém a mesma fonte em todos os anos.',
                            2: 'O tíquete considera cada oferta na CVM. O ranking da ANBIMA mede o crédito atribuído aos coordenadores.'},
                ),
                links=(OFFER, BULLETIN),
                detail=("Demais elegíveis reúne debêntures simples, CRI, CRA, notas comerciais e promissórias, CPR-F, CDCA e outros certificados e títulos de securitização. "
                        "Ficam fora ações, outros fundos e debêntures conversíveis.",
                        "Em 2023 o histórico granular da CVM tem cobertura limitada. Cada coluna mantém a mesma fonte em todos os anos.",
                        "A aba Tíquetes usa as ofertas da CVM. O ranking da ANBIMA mede os créditos atribuídos aos coordenadores."),
                supporting=(Table("CVM · Base das variações em R$ bi", ("Data", *[r[0] for r in table]),
                                  ("txt",)+("n2",)*len(keys), [(r["label"], *(scaled(r[k]) for k in keys)) for r in rows]),))


def _tickets(d):
    data = d["tickets"]
    last = data[-1]
    recent = data[-3:]
    charts = []
    for key, title, denominator in [("counts", "Participação na quantidade de ofertas", "count"),
                                    ("amounts", "Participação no volume registrado", "total")]:
        charts.append(Table(title, ("R$ mi", *(x["label"] for x in recent)), ("txt",)+("p0",)*len(recent),
                            [(b, *(x[key][b]/x[denominator] for x in recent)) for b in BUCKETS], "group"))
    charts.append(Table("Tíquete e público das ofertas", ("Período", "Ofertas", "Média · R$ mi", "Mediana · R$ mi",
                         "PF na colocação*", "Público profissional**"), ("txt", "n0", "n1", "n1", "pct", "pct"),
                        [(x["label"] + ("¹" if x["label"] in PARTIAL_YEARS else ""), x["count"], x["mean"]/1e6,
                          x["median"]/1e6, x["pf"], x["professional"]) for x in data], highlights=(len(data)-1,)))
    big = BUCKETS[-1]
    return Page(4, f'CVM · Ofertas primárias encerradas · {last["label"]}',
                f'Ofertas a partir de R$ 500 mi foram {fmt(last["counts"][big]/last["count"], "pct")} do número de ofertas '
                f'e {fmt(last["amounts"][big]/last["total"], "pct")} do volume.',
                charts,
                ("* PF estima a participação de pessoas físicas pelo preço médio por cota. ** Profissional mede o público-alvo no valor registrado com informação.",
                 "Faixas em R$ milhões, com limite inferior incluído." + (" ¹ Amostra parcial da CVM." if data[0]["label"] in ("2022", "2023") else "")),
                slide=SlideText(
                    f'As ofertas de R$ {big.removeprefix("≥ ")} MM ou mais responderam por {fmt(last["amounts"][big]/last["total"], "pct")} do volume',
                    f'As ofertas nessa faixa corresponderam a {fmt(last["counts"][big]/last["count"], "pct")} '
                    f'da quantidade de ofertas de FIDCs em {last["label"]}',
                    f'Fonte: CVM, Ofertas de Distribuição, ofertas primárias de FIDCs encerradas em {last["label"]}.',
                    ('Cada faixa inclui o limite inferior.' + (' ¹ A amostra da CVM é parcial.' if _partial(data) else ''),
                     '* A participação estimada de pessoas físicas (PF) considera o preço médio por cota e a quantidade informada.',
                     '** A participação do público profissional considera o volume registrado das ofertas com público-alvo identificado.'),
                    detail={1: 'Os percentuais distinguem a participação das pessoas físicas na colocação do público-alvo da oferta. '
                               'Uma pessoa física também pode ser investidor profissional.'},
                ),
                links=(OFFER,), detail=("A estimativa usa quantidade informada × preço médio de registro e limita cada valor ao registrado. "
                         "A cobertura considera o volume registrado com dados utilizáveis. N/D indica ausência de informação.",
                         "Um investidor profissional pode ser pessoa física. Os percentuais medem dimensões diferentes."),
                supporting=(Table("Cobertura por volume registrado", ("Período", "Dados de PF", "Público-alvo", "Ofertas com limite aplicado"),
                                  ("txt", "pct", "pct", "n0"), [(x["label"], x["pf_coverage"], x["target_coverage"], x["capped"]) for x in data]),
                            Table("Quantidade e volume por faixa", ("Período", "Faixa · R$ mi", "Ofertas", "R$ mi"),
                                  ("txt","txt","n0","n1"), [(x["label"], b, x["counts"][b], x["amounts"][b]/1e6)
                                                          for x in recent for b in BUCKETS])))


def _ranking(d):
    r = d["ranking"]
    name = period(r["comp"])
    top = [x for x in r["peers"] if x["rank"] <= 8]
    leaders = [x for x in r["peers"] if x["rank"] <= 3]
    concentration = sum(x["share"] for x in leaders)
    subject = {1: "O maior coordenador concentra", 2: "Os dois maiores coordenadores concentram",
               3: "Os três maiores coordenadores concentram"}.get(
        len(leaders), "Os coordenadores nas três primeiras posições concentram")
    statement = (f'Os três primeiros lugares concentram {fmt(concentration, "pct")} da originação de FIDCs. '
                 f'A ANBIMA contabilizou {r["operations"]} operações no período.')
    comparison = r["comparison"] or {}
    totals = Table(f"FIDCs · Mesma janela de {name} · R$ bi",
                   ("CVM · Registro", "ANBIMA · Boletim", "ANBIMA · Originação", "ANBIMA · Distribuição"),
                   ("n2",)*4, [(scaled(comparison.get("cvm")), scaled(comparison.get("bulletin")),
                                scaled(r["origination"]), scaled(r["distribution"]))])
    products = Table("Renda fixa e híbridos · Valores em R$ bi",
                     ("Produto", "Operações", "Originação", "Distribuição", "Oper. 12m", "Orig. 12m", "Distr. 12m"),
                     ("txt", "n0", "n1", "n1", "n0", "n1", "n1"),
                     [(p["product"], p["operations_ytd"], scaled(p["market_volume_brl_ytd"]),
                       scaled(p["distribution_ytd"]), p["operations_ltm"], scaled(p["market_volume_brl_ltm"]),
                       scaled(p["distribution_ltm"])) for p in r["products"]], highlights=(1,))

    def peers(rows, title):
        return Table(title, ("Posição oficial", "Originação · R$ mi", "Participação", "Operações"),
                     ("rank", "n0", "pct", "n0"),
                     [(x["rank"], x["volume_brl"]/1e6, x["share"], x["operations"]) for x in rows])

    situations = Table("Como tratar uma emissão para o próprio grupo", ("Situação", "Originação", "Distribuição"),
                       ("txt",)*3, [
                           ("Emissão privada", "Fora do ranking", "Fora do ranking"),
                           ("Oferta pública com coordenador ligado", "Em regra, Tipo 3, separado de FIDC 1.3.1", "Só a parcela elegível colocada no mercado"),
                           ("Oferta pública com compra vinculada", "Depende do vínculo de quem coordena", "Em regra, exclui a compra vinculada*"),
                       ])
    return Page(5, f"ANBIMA · Renda fixa e híbridos · {name}", statement,
                [totals, products, peers(top, "FIDCs · Originação por coordenador")],
                ("* Originação mede o crédito pela estruturação e coordenação. Distribuição mede a parcela elegível colocada no mercado.",
                 "Emissões privadas ficam fora. Na oferta pública, a originação ligada vai, em regra, ao Tipo 3, separado do ranking de FIDCs.",
                 "Compra vinculada fica fora da distribuição, salvo a parcela do coordenador acima da própria garantia firme. A diferença entre totais não mede retenção."),
                slide=SlideText(
                    f'{subject} {fmt(concentration, "pct")} da originação de FIDCs',
                    f'A ANBIMA contabilizou {fmt(r["operations"], "n0")} operações de FIDCs em {name}',
                    f'Fontes: ANBIMA, Ranking de Renda Fixa e Híbridos (metodologia, itens 6 a 26) e Boletim. CVM, Ofertas de Distribuição. Dados de {name}.',
                    ('A originação atribui ao coordenador o crédito pela estruturação e coordenação da oferta, enquanto a distribuição considera a parcela elegível colocada no mercado.',
                     'O ranking exclui emissões privadas e, em regra, classifica a originação de empresas ligadas no Tipo 3. Uma mesma operação pode ser atribuída a vários coordenadores.',
                     'A distribuição exclui compras vinculadas, exceto a parcela alocada acima da garantia firme do próprio coordenador. A diferença entre originação e distribuição não permite aferir a retenção.'),
                    detail={
                        0: 'Para o mesmo período, a CVM informa o valor registrado das ofertas primárias encerradas e o Boletim da ANBIMA divulga o valor encerrado. '
                           'Os rankings de originação e distribuição consideram as operações elegíveis informadas e aceitas pela ANBIMA.',
                        1: 'Na originação, a garantia firme segue a proporção contratada. Em melhores esforços, vale a divisão da comissão de coordenação ou estruturação. '
                           'Como cada coordenador com crédito conta a operação, somar as quantidades por casa pode gerar dupla contagem.',
                    },
                ),
                links=(RANK, RULES, OFFER, BULLETIN),
                detail=("O valor registrado na CVM é o das ofertas primárias encerradas. O Boletim mede o valor encerrado. "
                        "O ranking considera as operações elegíveis informadas e aceitas pela ANBIMA. São quatro leituras da mesma janela.",
                        "Na originação, a garantia firme segue a proporção contratada. Em melhores esforços, vale a divisão da comissão de coordenação ou estruturação. "
                        "Cada coordenador com crédito conta a operação. Por isso, as quantidades por casa não se somam.",
                        "A regra de vínculo considera, entre outros casos, participação de pelo menos 10% do coordenador no emissor, ofertante, cedente ou originador, inclusive indireta ou comum. "
                        "Quando faltam cedente e originador no início da oferta de fundo, a ANBIMA verifica administrador e gestor. "
                        "Mesmo com outro coordenador, a regra geral é o Tipo 3, salvo decisão da ANBIMA. A retenção de ativos pelo cedente em securitização não simultânea também caracteriza vínculo.",
                        "Na distribuição, o item 9 exclui a parcela comprada por subscritor vinculado conforme o teste de 10%, inclusive em relação a participante do consórcio. "
                        "Em garantia firme, há exceção para o que o próprio coordenador alocar acima da garantia que prestou.",
                        "O Tipo 3 reúne as originações de empresas ligadas. A oferta pode entrar na distribuição pela parcela efetivamente colocada no mercado. "
                        "A compra em carteira própria exige conferir vínculo, garantia e alocação. "
                        "A diferença entre os totais tampouco mede retenção.",
                        "FIDCs fechados podem entrar com cotas seniores e subordinadas. FICs e fundos alimentadores ficam fora. "
                        "Integralizações parciais podem gerar créditos em meses diferentes. A posição segue a ordem oficial da ANBIMA, incluindo empates."),
                supporting=(peers(r["peers"], "Originação de FIDCs · Todas as posições"), situations))


def _offers(d, window):
    rows = d["offers"][window]
    selected = rows["rows"]
    amount = rows["total"]
    batch = (f'As {fmt(len(selected), "n0")} ofertas representaram' if len(selected) > 1
             else 'A oferta representou')
    requests = (f'nos {fmt(rows["count"], "n0")} requerimentos de FIDCs encerrados' if rows["count"] > 1
                else 'no único requerimento de FIDC encerrado')
    label = (f'As {len(selected)} ofertas somaram R$ {fmt(amount/1e9, "n2")} bi, '
             f'{fmt(amount/rows["universe"], "pct")} do volume registrado no período.')
    regimes = {"Garantia Firme de Colocação": "Garantia firme", "Misto": "Misto", "Melhores Esforços": "Melhores esforços"}
    return Page(6, f"CVM · Ofertas primárias encerradas · {window}", label,
                [Table("Ofertas por valor registrado",
                       ("#", "Requerimento", "Tipo ANBIMA", "Ativo citado*", "Encerramento", "R$ bi", "% do total", "Regime"),
                       ("n0", "txt", "txt", "txt", "txt", "n2", "pct", "txt"),
                       [(i, r["id"], r["type"], r["asset"], br_date(r["date"]), r["amount"]/1e9,
                         r["amount"]/rows["universe"], regimes.get(r["regime"], ND))
                        for i,r in enumerate(selected, 1)])],
                (f'O total considera {fmt(rows["count"], "n0")} requerimentos de FIDCs encerrados no período. Cada requerimento pode reunir várias séries.',
                 f'* O ativo citado vem da descrição da CVM. O tipo vem do cadastro da ANBIMA de {br_date(d["taxonomy_date"])}. N/D indica informação indisponível.'),
                slide=SlideText(
                    (f'As {fmt(len(selected), "n0")} maiores ofertas de FIDCs somaram' if len(selected) > 1 else
                     'A maior oferta de FIDCs somou') + f' R$ {fmt(scaled(amount))} bi {_when(window)}',
                    f'{batch} {fmt(amount/rows["universe"], "pct")} do volume registrado {requests} no período',
                    f'Fontes: CVM, Ofertas de Distribuição, {window}, e ANBIMA, cadastro Fundos 175 de {br_date(d["taxonomy_date"])}.',
                    ('O regime de colocação aplica-se à oferta integral, inclusive quando o requerimento reúne várias séries.',
                     '* A identificação do ativo considera a descrição da CVM, enquanto a classificação do FIDC segue o cadastro da ANBIMA. N/D indica informação indisponível.'),
                    issuers={r["id"]: d["issuers"][r["id"]] for r in selected},
                ),
                links=(OFFER, REGISTER), detail=(
                    "A ordenação considera o valor registrado por requerimento, com desempate pelo identificador. O mesmo fundo pode ter mais de uma oferta.",
                    "O ativo citado resume um termo do campo Ativos_alvo. A lista prioriza o recebível específico e usa CCB quando só há menção ao instrumento. "
                    "O regime de colocação é o da oferta inteira. A ANBIMA classifica o fundo pelo tipo e pelo foco de atuação.",
                ), supporting=(Table("Classificação da ANBIMA por requerimento da CVM",
                         ("Requerimento", "Tipo ANBIMA", "Foco ANBIMA"), ("txt",)*3,
                         [(r["id"], r["type"], r["focus"]) for r in selected]),))


def _registrations(d, window):
    regs = d["ranking"]["registrations"][window]
    fidcs = [r for r in regs if r["instrument"] == "FIDC"]
    count = len(fidcs)
    volume = scaled(sum(r["amount"] for r in fidcs))
    headline = (f'Os {count} registros de FIDCs somaram R$ {fmt(volume, "n2")} bi '
                f'entre os {len(regs)} maiores do período.') if count else f"Os {len(regs)} maiores registros do período não incluem FIDCs."
    numerals = ("Nenhum", "Um", "Dois", "Três", "Quatro", "Cinco", "Seis", "Sete", "Oito", "Nove", "Dez", "Onze", "Doze")
    subject = ("Um registro de FIDC somou" if count == 1 else f"{numerals[count]} registros de FIDCs somaram")
    scope = f'entre os {fmt(len(regs), "n0")} maiores em originação' if len(regs) > 1 else "em originação"
    title = (f'{subject} R$ {fmt(volume)} bi {scope}' if count else
             headline.rstrip(".") if len(regs) > 1 else "O maior registro de originação do período não é de FIDC")
    return Page(7, f"ANBIMA · Anexo de originação · {window}", headline,
                [Table("Maiores registros por volume de originação",
                       ("Registro CVM", "Instrumento", "Encerramento", "R$ mi", "Coordenadores", "Maior parcela", "% Tipo 3*"),
                       ("txt", "txt", "txt", "n0", "n0", "pct", "pct"),
                       [(r["id"], r["instrument"], br_date(r["date"]), r["amount"]/1e6,
                         r["coordinators"], r["largest"], r["linked"]) for r in regs],
                       highlights=tuple(i for i,r in enumerate(regs) if r["instrument"] == "FIDC"))],
                ("* A tabela inclui renda fixa, híbridos e originações de empresas ligadas (Tipo 3). A maior parcela é a fração atribuída a um único coordenador.",
                 "Uma oferta pode ter vários registros. A data indica o último encerramento do registro no período."),
                slide=SlideText(
                    title,
                    f'O ranking considera operações de renda fixa e híbridos {_when(window)}',
                    f'Fontes: ANBIMA, anexo de originação do Ranking de Renda Fixa e Híbridos, {window}, e CVM, Ofertas de Distribuição.',
                    ('* O Tipo 3 reúne originações de empresas ligadas. A coluna “Maior parcela” indica a maior participação individual de um coordenador em cada registro.',
                     'Uma oferta pode reunir vários registros, cuja data de referência corresponde ao último encerramento de cada registro no período.'),
                    issuers={r["id"]: d["issuers"].get(r["offer_id"], ND) for r in regs},
                ),
                links=(RANK, RULES, OFFER),
                detail=("A soma considera as parcelas de cada registro por emissor e classe. A contagem inclui coordenadores com crédito positivo de originação.",
                        "O cruzamento exige um único requerimento da CVM com o mesmo CNPJ do emissor, datas de registro e encerramento, instrumento compatível e valor suficiente. "
                        "N/D indica falta de correspondência segura. Somar o valor da oferta entre registros pode gerar dupla contagem."),
                supporting=(Table("Registro no anexo e requerimento da oferta na CVM · R$ mi",
                                 ("Registro", "Data de registro", "Originação", "% Tipo 3", "Requerimento", "Oferta na CVM"),
                                 ("txt","txt","n2","pct","txt","n2"),
                                 [(r["id"], br_date(r["registered"]) if r["registered"] else ND, scaled(r["amount"], 1e6),
                                   r["linked"], r["offer_id"], scaled(r["offer_amount"], 1e6)) for r in regs]),))


def br_date(iso):
    return date.fromisoformat(iso).strftime("%d/%m/%Y")


def _types(d):
    charts = []
    for section, titles in [("stocks", ("PL ex-FIC · R$ bi", "Participação no PL")),
                            ("issues", ("Emissões ex-FIC · R$ bi", "Participação nas emissões"))]:
        for percentage, title in enumerate(titles):
            series = d[section]
            chart_rows = [(x["label"], *(x["amounts"][k]/(x["total"] if percentage else 1e9) for k in TYPES))
                          for x in series]
            charts.append(Table(title, ("Data", *TYPES), ("txt",) + (("pct" if percentage else "n1"),)*len(TYPES),
                                chart_rows, "share" if percentage else "stack"))
    stock, issues = d["stocks"][-1], d["issues"][-1]
    current = stock["label"]
    photo = br_date(d["taxonomy_date"])
    partial = _partial(d["issues"])
    partial_note = f'tem cobertura parcial em {partial} e ' if partial else ''
    year = issues["comp"][:4]
    span = (f'considera, em {year}, as ofertas primárias encerradas em {issues["label"]}'
            if issues["label"] != year else f'considera as ofertas primárias encerradas em {year}')
    proposal = period(PROPOSAL_MONTH, stock=True)
    reference = "do mesmo mês" if stock["comp"] == PROPOSAL_MONTH else f"de {current}"
    foot = ("CVM · PL da Tabela IV e valor registrado das ofertas primárias encerradas, ambos ex-FIC. "
            f"Tipos do cadastro ANBIMA de {photo} aplicados por CNPJ aos períodos exibidos.",
            "Outros é um tipo publicado. Sem foco indica que só o tipo está disponível. N/D identifica falta de vínculo ou conflito."
            + (" A série de ofertas de 2023 é parcial." if any(x["comp"] == "2023-12" for x in d["issues"]) else ""),
            f'A ANBIMA propôs {len(NATURES)} naturezas de recebíveis em {proposal}. A Tabela II da CVM de {current} informa segmentos e saldos, sem essa classificação.')
    opening = Table("Abertura de Outros por foco da ANBIMA · R$ bi", ("Base", *FOCI, "Total de Outros", "N/D à parte"),
                    ("txt",)+("n2",)*6,
                    [(f"{label} · {r['label']}", *(scaled(r["others"][f]) for f in FOCI), scaled(r["amounts"]["Outros"]),
                      scaled(r["amounts"][ND])) for label, r in [("PL", stock), ("Emissões", issues)]])
    fields = d["evidence"]["fields"]
    detail = d["evidence"]["detail"]
    assets = Table(f"Carteira por segmento da Tabela II · {current} · R$ bi",
                   ("Segmento ou subitem", "Campo", "Em Outros", "Em N/D", "Total ex-FIC"), ("txt","txt","n2","n2","n2"),
                   [(key, "A a K" if code == "TAB_II_VL_CARTEIRA" else code.split("_")[2],
                     *(scaled(r["items"][key]["value"]) for r in detail))
                    for key, code in fields.items()], highlights=(len(fields)-1,))
    balances = detail[0]["items"]
    denominator = balances["Total da Tabela II"]["value"]
    finance = balances["Financeiro"]["value"]
    composition = "Os saldos da carteira na Tabela II têm base diferente do PL."
    if denominator and denominator > 0 and finance is not None:
        composition = (f'Nos fundos de Outros, o segmento financeiro representa {fmt(finance/denominator,"pct")} '
                       f'da carteira da Tabela II, ou R$ {fmt(finance/1e9)} bi de R$ {fmt(denominator/1e9)} bi.')
    evidence = Table("Focos de Outros · Cedentes na Tabela I e saldos na II · R$ bi",
                     ("Foco ANBIMA", "CNPJs", "PL", "Com ≥ 2 cedentes", "PL desse grupo", "Precatórios", "Ações judiciais"),
                     ("txt", "n0", "n2", "n0", "n2", "n2", "n2"),
                     [(r["focus"], r["vehicles"], scaled(r["pl"]), r["multi_cedent"], scaled(r["multi_pl"]),
                       scaled(r["public_debt"]), scaled(r["judicial"])) for r in d["evidence"]["by_focus"]])
    coverage = Table("Cobertura do cadastro por volume", ("Base", "Período", "R$ bi", "CNPJs ou ofertas", "Com tipo", "Cobertura"),
                     ("txt","txt","n2","n0","n0","pct"), [(label, r["label"], r["total"]/1e9, r["count"], r["covered"], r["coverage"])
                     for label, key in [("PL","stocks"),("Emissões","issues")] for r in d[key]])
    bridge = Table("Conciliação com as emissões registradas na CVM · R$ bi", ("Período", "CVM · Ofertas", "FICs identificados", "Emissões ex-FIC"),
                   ("txt","n2","n2","n2"), [(r["label"],r["gross"]/1e9,r["excluded"]/1e9,r["total"]/1e9) for r in d["issues"]])
    proposed = Table(f"As {len(NATURES)} naturezas propostas e os campos mais próximos na CVM",
                     ("Proposta da ANBIMA · versão resumida", "Tabela II · correspondência parcial"),
                     ("txt","txt"), list(NATURES))
    hist = Table("Outros por período · R$ bi", ("Base", "Período", *FOCI, "Total de Outros"),
                 ("txt","txt")+("n2",)*5, [(label, r["label"], *(scaled(r["others"][f]) for f in FOCI),
                 scaled(r["amounts"]["Outros"])) for label,key in [("PL","stocks"),("Emissões","issues")] for r in d[key]])
    return Page(8, f'CVM · {current}    /    ANBIMA · Cadastro de {photo}',
                f'O cadastro identifica {fmt(stock["coverage"],"pct")} do PL e {fmt(issues["coverage"],"pct")} '
                f'das emissões de {issues["label"]}. Outros soma R$ {fmt(stock["amounts"]["Outros"]/1e9)} bi em PL.',
                [*charts, opening], foot,
                slide=SlideText(
                    f'O cadastro da ANBIMA cobre {fmt(stock["coverage"], "pct")} do PL e {fmt(issues["coverage"], "pct")} das emissões ex-FIC',
                    f'Em {current}, o PL dos FIDCs classificados como “Outros” somava R$ {fmt(scaled(stock["amounts"]["Outros"]))} bi',
                    f'Fontes: CVM, Informe Mensal (Tabelas II e IV) e Ofertas de Distribuição. ANBIMA, Fundos 175 de {photo} e Circular 2026/000033.',
                    (f'A classificação por CNPJ aplica-se a todos os períodos. A série de emissões {partial_note}{span}.',
                     '“Outros” corresponde a um tipo de FIDC no cadastro da ANBIMA. A classificação “Sem foco” indica que apenas o tipo está disponível, enquanto N/D indica ausência de vínculo ou conflito cadastral.',
                     f'Em {proposal}, a ANBIMA propôs {len(NATURES)} naturezas de recebíveis. A Tabela II da CVM {reference} apresenta segmentos e saldos sem essa classificação.'),
                    detail={0: 'O cadastro distingue os tipos de FIDC e detalha “Outros” por foco. A Tabela II discrimina os saldos por segmento. '
                               'A substituição do histórico depende da comparação com a classificação definitiva por classe.',
                            1: 'A Circular ANBIMA 2026/000033 abriu a audiência pública até 18/12/2026. A minuta propôs, em regra, '
                               'o limite de 67% para identificar a natureza predominante, com verificação mensal sobre o PL do mês anterior '
                               'e revisão após três meses consecutivos de desenquadramento.'},
                ),
                links=(REGISTER, CVM, OFFER, CIRCULAR, DRAFT, SUPPLEMENT),
                detail=(
                    "Mantenha os quatro tipos do cadastro e abra Outros por foco. Consulte os saldos da Tabela II para identificar recebíveis. "
                    "Quando sair a classificação definitiva por classe, compare as duas séries antes de trocar o histórico.",
                    "Na consulta de 23/12/2026, a nova classificação ainda era uma proposta. A Circular ANBIMA 2026/000033 abriu a audiência até 18/12. "
                    "A minuta usa em geral 67% para identificar a natureza predominante. Prevê verificação mensal sobre o PL do mês anterior e revisão após três meses consecutivos de desenquadramento.",
                    "A proposta separa a natureza do crédito da concentração dos tomadores. Multirrecebíveis significa que há várias naturezas sem predominância. "
                    "Um fundo com vários cedentes e sacados pode ter só um tipo de crédito, como o consignado.",
                    "A minuta pede que o administrador divulgue a classificação no informativo mensal da classe. "
                    f'No arquivo aberto da CVM de {current}, a Tabela II traz segmentos e subitens, sem o novo tipo. No cadastro da CVM, {fmt(d["registry"]["missing"],"n0")} '
                    f'de {fmt(d["registry"]["total"],"n0")} classes estavam sem o campo de classificação ANBIMA preenchido.',
                    f'Entre {fmt(detail[0]["vehicles"],"n0")} CNPJs de Outros, a Tabela I mostra ao menos dois cedentes em '
                    f'{fmt(detail[0]["multi_cedent"],"n0")}. Esse dado isolado não identifica quantos sacados há. '
                    + composition + " O total soma os segmentos A a K. F2, F5, F8 e I1 são subitens. N/D em um saldo indica cobertura incompleta ou grupo vazio.",
                ),
                supporting=(assets, proposed, evidence, hist, coverage, bridge))


def _risk():
    return Page(9, "CVM · Roteiro de análise dos informes e documentos da oferta",
                "A revisão começa pela origem dos recebíveis, pela concentração dos pagamentos e pelas regras de cobrança.",
                [Table("Verificações por fator de risco", ("Risco", "O que verificar", "Como acompanhar"),
                       ("txt",)*3, [
                    ("Concentração", "Quanto da carteira depende dos maiores devedores e cedentes?",
                     "Calcular as participações separadamente e comparar com os limites do regulamento."),
                    ("Existência do crédito", "Os documentos comprovam a entrega e o valor devido?",
                     "Conferir uma amostra de contratos, comprovantes e registros de cessão."),
                    ("Atrasos e perdas", "Em que faixas de atraso a inadimplência aumentou?",
                     "Comparar safras de originação, provisões e recuperações no mesmo período."),
                    ("Fluxo de caixa", "As datas de recebimento cobrem as amortizações?",
                     "Testar atrasos na cobrança e comparar o caixa disponível com os vencimentos."),
                    ("Subordinação", "Quais classes absorvem primeiro as perdas?",
                     "Conferir a ordem de pagamentos e simular o efeito de perdas sobre cada classe."),
                ], slide_cells={
                    ("Fluxo de caixa", "O que verificar"): "Os recebimentos previstos até cada vencimento cobrem as amortizações?",
                })], ("Os informes agregados orientam a revisão. A confirmação de cada condição depende dos documentos do fundo.",),
                slide=SlideText(
                    'Critérios de análise de risco dos FIDCs',
                    'A análise considera a origem dos recebíveis, a cobrança, a concentração dos pagamentos, o calendário de amortizações e a ordem de absorção das perdas',
                    'Fontes: CVM, Informe Mensal de FIDCs, Suplemento G da Resolução CVM 175 e documentos das ofertas.',
                    ('Os informes agregados orientam a análise, e os documentos de cada fundo permitem confirmar as condições aplicáveis.',),
                ),
                links=(CVM, SUPPLEMENT, OFFER))


def _lessons():
    return Page(10, "Critérios de comparação entre CVM, BCB e ANBIMA",
                "A comparação depende da data de referência, da unidade de contagem e das regras de cada fonte.",
                [Table("Como interpretar os indicadores", ("Indicador", "O que a fonte mede", "Como comparar"),
                       ("txt",)*3, [
                    ("PL e carteira", "O PL desconta as obrigações do fundo. A carteira reúne os ativos informados.",
                     "Use a Tabela IV para o PL e a Tabela II para a composição por segmento."),
                    ("Emissões", "A CVM registra o valor da oferta. O Boletim da ANBIMA informa o valor encerrado.",
                     "Compare os mesmos meses e confira o conjunto de instrumentos de cada base."),
                    ("Ranking", "Originação mede o crédito de coordenação. Distribuição mede a colocação elegível.",
                     "Analise cada coluna separadamente e verifique as regras para empresas ligadas."),
                    ("Ofertas e séries", "Um requerimento da CVM pode reunir vários registros.",
                     "Confira os códigos antes de somar os valores de duas fontes."),
                    ("Tipos de FIDC", "Outros é uma categoria da ANBIMA. N/D identifica uma lacuna de classificação.",
                     "Acompanhe a cobertura e abra Outros por foco e segmento da carteira."),
                ], slide_cells={
                    ("PL e carteira", "O que a fonte mede"):
                        "A carteira reúne os ativos informados. O cálculo do PL desconta as obrigações do fundo.",
                    ("Emissões", "O que a fonte mede"):
                        "A CVM registra o valor da oferta, enquanto o Boletim da ANBIMA informa o valor encerrado.",
                    ("Ranking", "O que a fonte mede"):
                        "A originação indica o crédito atribuído aos coordenadores, e a distribuição mede a colocação elegível.",
                    ("Tipos de FIDC", "O que a fonte mede"):
                        "“Outros” é uma categoria da ANBIMA. N/D indica que a classificação está indisponível.",
                    ("PL e carteira", "Como comparar"):
                        "Consulte o PL na Tabela IV e a composição da carteira por segmento na Tabela II.",
                    ("Emissões", "Como comparar"):
                        "Compare os mesmos meses e confira quais instrumentos cada fonte inclui.",
                    ("Ranking", "Como comparar"):
                        "Compare originação e distribuição separadamente e confira as regras para empresas ligadas.",
                    ("Ofertas e séries", "Como comparar"):
                        "Confira os códigos de requerimento e de registro antes de somar os valores.",
                    ("Tipos de FIDC", "Como comparar"):
                        "Confira a cobertura e detalhe “Outros” por foco e segmento da carteira.",
                })], ("Cada indicador tem sua própria data de referência. O ano corrente inclui somente os meses disponíveis.",),
                slide=SlideText(
                    'Critérios de comparação entre CVM, BCB e ANBIMA',
                    'A comparação entre as séries depende do período de referência e da unidade de contagem adotada por cada fonte',
                    'Fontes: CVM, Informe Mensal e Ofertas de Distribuição. BCB, SGS. ANBIMA, Boletim, Ranking de Renda Fixa e Híbridos e Fundos 175.',
                    ('As datas de referência constam dos respectivos slides. As séries do ano corrente abrangem os meses disponíveis.',),
                ),
                links=(CVM, OFFER, SGS, RANK, RULES, REGISTER))


def build_pages(d: dict, *, offer_window=None, reg_window=None) -> list[Page]:
    validate(d)
    offers = d["offers"]
    selections = d["ranking"]["registrations"]
    pages = [_industry(d), _credit(d), _market(d), _tickets(d), _ranking(d),
             _offers(d, offer_window or next(iter(offers))),
             _registrations(d, reg_window or next(iter(selections))), _types(d), _risk(), _lessons()]
    if [p.number for p in pages] != list(range(1, len(INDEX)+1)):
        raise ValueError("Ordem editorial inválida.")
    for page in pages:
        page.consulted = br_date(d["as_of"])
    return pages
