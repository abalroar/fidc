# Modelo Financeiro FIDC (Streamlit)

Aplicação Streamlit para rodar o modelo financeiro do FIDC com dados base em
`model_data.json` (sem depender de upload do `.xlsm`).

## Requisitos

- Python 3.10+
- Dependências listadas em `requirements.txt`

```bash
pip install -r requirements.txt
```

## Executar

```bash
streamlit run app.py
```

> Execute o comando na raiz do repositório (mesma pasta de `app.py`).

## PowerPoint das carteiras

O [guia de exportação](docs/portfolio_decks.md) descreve a ficha do fundo,
os critérios de rentabilidade e de atraso, os regulamentos e a conferência
dos arquivos. O exportador também funciona na linha de comando, sem LLM.

```bash
python scripts/render_portfolio_decks.py outputs/carteiras --all
python scripts/check_portfolio_decks.py outputs/carteiras --portfolios portfolios.json
```

## Custo financeiro do cedente

A subaba **Estimativas e Modelagem > Custo Financeiro do Cedente** roda o motor
de estimativa anual de despesa financeira dos FIDCs. O primeiro acesso mantém a
CloudWalk como preset padrão, mas o analista também pode escolher uma carteira
cadastrada ou informar até 20 CNPJs específicos:

- resolve cotas/emissões por CNPJ nos perfis regulatórios curados;
- aplica spreads CDI+ dos documentos e permite sobrescrever cada série apenas
  na simulação corrente;
- mantém os quatro overrides legados da CloudWalk em
  `config/cloudwalk_financial_cost_inputs.json`;
- busca o CDI pela infraestrutura B3 TaxaSwap PRE DU252, com opção de CDI
  manual na tela;
- usa cache IME local em `.cache/fundonet-ime` ou os pacotes versionáveis em
  `data/ime_cache/fundonet-ime` para PL, recebíveis e caixa/LFT, respeitando a
  data snapshot da simulação;
- exibe as três estimativas, o CDI+ implícito, detalhes por FIDC/cota,
  mensalização, premissas e download dos CSVs.

Entradas manuais de spread usam somente a chave exata `CNPJ|série`. Registros
com identidade de série ambígua são bloqueados para evitar dupla contagem. Se
faltarem série, tipo, volume ou cronograma, o produto sinaliza que o spread
isolado não basta para calcular.

O estudo técnico, as regras de precedência, os estados de cobertura e as
limitações estão em
[`docs/fidc/custo-financeiro-cedente-produto.md`](docs/fidc/custo-financeiro-cedente-produto.md).

O fluxo legado CloudWalk também pode ser rodado por CLI:

```bash
python scripts/run_cloudwalk_financial_cost.py --year 2026
```

Para informar spreads manuais, edite `config/cloudwalk_financial_cost_inputs.json`
em `spreads_cdi_plus_aa` usando a chave `CNPJ|classe`, por exemplo:

```json
{
  "spreads_cdi_plus_aa": {
    "54218673000141|1ª série sênior": 0.012
  }
}
```

## O que o app faz

- Carrega premissas, feriados, curvas e timeline do `model_data.json`.
- Permite ajustar premissas via inputs numéricos e sliders.
- Exibe KPIs, gráficos e tabela da timeline.
- Oferece exportação de resultados em CSV/Excel.

## Dados

O arquivo `model_data.json` contém os dados base extraídos do modelo original
(premissas, feriados, curva CDI/DU e amostra de validação).

## Dados da Indústria

A [aba do setorial de FIDCs](docs/industry_setorial.md) reúne dez abas. O PowerPoint
e o Excel seguem a mesma ordem e os períodos escolhidos no painel. O material
distingue PL, carteira, ofertas registradas, volume encerrado e créditos
atribuídos pelo ranking da ANBIMA. A oitava aba mantém a
[abertura de Outros e a cobertura dos tipos](docs/fidc/industry-anbima-classification.md).

```bash
python scripts/build_fidc_setorial.py
python scripts/build_fidc_setorial.py --check-only
```

O primeiro comando consulta as fontes da aba, valida os totais e gera
`data/industry_study/setorial.json`. O segundo verifica a edição local
e os dois formatos de exportação sem baixar dados. A aplicação usa o
arquivo validado e identifica as ofertas pelo registro público.

### Histórico e auditoria

A [reconstrução integral](docs/industry_automatic_update.md) inclui retificações
históricas, painéis compartilhados, o pacote de revisão e o setorial.
Use `python scripts/update_fidc_industry.py --check-only` para verificar as
fontes e `python scripts/update_fidc_industry.py --apply` para reconstruir
a base local quando houver mudanças. A rotina de auditoria histórica
`python scripts/build_fidc_industry_study.py --report` mantém o relatório
em `reports/fidc_industry_study.md`.

## Pipeline Fundos.NET (CVM)

Para automatizar download de **Informes Mensais Estruturados (FIDC)** via endpoint público do Fundos.NET:

```bash
python fundonet_fidc_pipeline.py \
  --cnpj-fundo 12345678000199 \
  --periodo-inicio Jan-25 \
  --periodo-fim Jan-26 \
  --output-dir saida_fundonet
```

Saídas geradas:
- `documentos_filtrados.csv`: metadados dos documentos encontrados.
- `informes_tidy.csv`: campos escalares dos XMLs no formato tidy.
- `estruturas_lista.csv`: estruturas repetitivas (cedentes, classes/séries etc.) em formato tidy.
- `informes_wide.xlsx`: workbook com abas `informes_campos`, `estruturas_lista`, `documentos` e `auditoria`.
- `audit_log.json`: trilha de auditoria da execução.

Observações:
- O script pagina automaticamente o endpoint `pesquisarGerenciadorDocumentosDados`.
- O download é feito por `downloadDocumento?id=...`.
- O filtro funcional usa o tipo FIDC + categoria/tipo oficiais do IME no Fundos.NET.
- O recorte temporal é por competência (`MM/AAAA`), não por data de entrega.
