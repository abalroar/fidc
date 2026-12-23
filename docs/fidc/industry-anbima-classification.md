# Tipos de FIDC e abertura de Outros

A página 08 do [setorial](../industry_setorial.md) mostra o PL e as emissões ex-FIC em reais e em participação. A recomendação é manter os tipos e os focos do cadastro ANBIMA, medir a cobertura a cada atualização e usar a Tabela II da CVM para entender os recebíveis. A exposição a um segmento não determina o tipo cadastral de toda a classe.

## O que entra nos gráficos

1. O PL vem da Tabela IV do [Informe Mensal de FIDCs](https://dados.cvm.gov.br/dataset/fidc-doc-inf_mensal). As emissões usam o valor registrado das [ofertas primárias encerradas](https://dados.cvm.gov.br/dataset/oferta-distrib).
2. O cadastro [Fundos 175 da ANBIMA](https://data.anbima.com.br/datasets/fundos-175-caracteristicas-publico/detalhes) identifica a classe por CNPJ. Na ausência dessa chave, o CNPJ do fundo só vale quando identifica uma classe única. Registros ativos têm precedência sobre os encerrados da mesma classe. Conflitos no mesmo nível ficam sem classificação.
3. A mesma edição do cadastro é aplicada aos períodos exibidos. Essa comparação mantém a regra de enquadramento constante. O tipo pode ter mudado durante a vida do fundo. O cadastro da data de referência não reconstitui essas mudanças.
4. Os quatro tipos são Fomento Mercantil, Agro, Indústria e Comércio (um único tipo), Financeiro e Outros. A série mantém N/D no denominador e mostra a cobertura por CNPJs ou ofertas e por valor. A classificação pelo nome comercial, por histórico manual de porte ou por setor presumido foi retirada.
5. A lista de FICs identificados por nome ou evidência de carteira reduz a dupla contagem do estoque. Para emissões, vale o nome da oferta ou o último informe conhecido até o mês de encerramento. A conciliação mostra quanto foi retirado do volume bruto da página 03.

## Como interpretar Outros

| Situação | Tratamento |
| --- | --- |
| Tipo Outros com foco publicado | Poder Público, Multicarteira Outros ou Recuperação |
| Tipo Outros sem foco publicado | Sem foco, dentro de Outros |
| Sem correspondência segura ou com conflito | N/D, fora de Outros |
| Duas ou mais identificações de cedente na Tabela I | Evidência de mais de um cedente. O dado isolado não permite contar sacados |
| Saldo da Tabela II | Composição da carteira declarada nos segmentos A a K. Os subitens já fazem parte dos segmentos |
| Histórico por foco | A mesma edição do cadastro ANBIMA vale para todos os períodos de estoque e emissões |

A página mostra quantos CNPJs de cada foco têm pelo menos dois cedentes identificados e qual o respectivo PL. Essa medida é independente da classificação de Multicarteira. Os saldos dos segmentos da Tabela II complementam a abertura por foco sem alterar a categoria do fundo.

## Proposta de 2026

A [Circular ANBIMA 2026/000033](https://www.anbima.com.br/pt_br/autorregular/circulares/integra/circular/proposta-de-nova-classificacao-para-fidcs-entra-em-audiencia-publica/numero/2026-000033.htm) abriu consulta em 18/11/2026, com contribuições até 18/12. Na consulta de 23/12/2026, identificamos a [minuta](https://www.anbima.com.br/data/files/22/04/28/35/2FEE1A103AD8EA1A692BA2A8/Compare%20-%20Regras%20e%20Procedimentos%20do%20Codigo%20de%20AGRT.pdf#page=210) e não localizamos a publicação de uma regra definitiva comum à ANBIMA e à CVM.

A proposta classifica a natureza econômica predominante dos recebíveis em quinze modalidades e detalha a concentração e o perfil dos tomadores. Em geral, usa 67% para a natureza predominante. Uma classe com muitos cedentes e devedores pode financiar uma única natureza de crédito. Multirrecebíveis aplica-se à diversificação entre naturezas sem predominância.

As quinze naturezas e os campos mais próximos da CVM estão no detalhe da página 08 e na folha **08 Tipos**. A correspondência é parcial. A minuta trata do informativo mensal da classe disponibilizado pelo administrador. O [Suplemento G da Resolução CVM 175](https://conteudo.cvm.gov.br/export/sites/cvm/legislacao/resolucoes/anexos/100/resol175consolid_Suplementos.pdf#page=31) trata do informe regulatório. O arquivo aberto de novembro de 2026 contém saldos por segmento e subitem. No cadastro de classes da CVM, 5.535 das 5.553 linhas de FIDCs estavam sem classificação ANBIMA e as 18 preenchidas tinham rótulos de outras categorias.

Quando houver versão definitiva e dados por classe, gere as duas classificações na mesma competência. Compare os saldos migrados de Outros, os casos sem correspondência e as mudanças efetivas de tipo. Preserve a data inicial da nova série e a definição anterior.

## Atualização do cadastro

A edição de [29/12/2025](https://data-strapi.prd.anbima.com.br/uploads/fundos_175_caracteristicas_publico_29_12_bf94e071bd.xlsx) é estática. Um novo anexo exige a data de publicação e a URL oficial. A rotina reconhece a edição de 2025 pelo SHA-256. Para importar uma edição posterior, use as informações do anexo correspondente.

```bash
python scripts/build_fidc_industry_anbima_classification.py \
  --source-xlsx "$PLANILHA_ANBIMA" \
  --published-date "$DATA_PUBLICACAO_ANBIMA" \
  --attachment-url "$URL_ANEXO_ANBIMA"
python scripts/build_fidc_setorial.py
python scripts/build_fidc_setorial.py --check-only
```

O parâmetro de data usa o formato AAAA-MM-DD. O importador produz `industry_anbima_classification.csv.gz` e `industry_anbima_classification_manifest.json` em `data/industry_study/`. Registra data, origem, hashes, conflitos e cobertura do painel de referência. O setorial recalcula a cobertura ex-FIC para o PL e para as ofertas em cada janela. Uma nova nomenclatura no cadastro ou um campo ANBIMA novo na Tabela II interrompe a geração para revisão de compatibilidade.
