# Dados da Indústria

O painel abre com os saldos de PL e direitos creditórios e os volumes de ofertas da CVM e da ANBIMA. Os cartões mostram a data de cada saldo e o último intervalo comum dos dois fluxos. As dez abas seguem a ordem do PowerPoint e do Excel.

| Página | Seção | Fonte e unidade de análise |
| --- | --- | --- |
| 01 | Evolução da indústria | CVM, patrimônio líquido dos FIDCs ex-FIC e variação por período |
| 02 | Crédito ampliado e carteira dos FIDCs | BCB e CVM, saldos de crédito e direitos creditórios |
| 03 | Emissões de renda fixa | CVM e Boletim ANBIMA, volume por instrumento |
| 04 | Emissões por tíquete | CVM, quantidade e valor por requerimento, público-alvo e colocação estimada para pessoas físicas |
| 05 | Ranking ANBIMA | Totais por produto e participação dos coordenadores por posição |
| 06 | As 15 maiores ofertas de FIDCs | CVM, requerimento, ativo citado e regime de colocação. ANBIMA, tipo e foco |
| 07 | Maiores operações de renda fixa e híbridos | ANBIMA, registro de originação e correspondência com a oferta na CVM |
| 08 | Saldo e tipos de FIDCs | CVM, PL e emissões ex-FIC. ANBIMA, tipos e abertura de Outros |
| 09 | Riscos e mitigantes | Perguntas para a análise dos informes e documentos das ofertas |
| 10 | Lições aprendidas | Critérios para comparar as três fontes |

As abas **Maiores ofertas** e **Originação** guardam seus períodos separadamente. Os dois arquivos respeitam as escolhas ao navegar entre os temas. As barras do painel e do PowerPoint usam a mesma escala de cinzas neutros, com destaque em laranja. O Excel reúne as tabelas, as bases dos gráficos e os links de origem. O PowerPoint contém gráficos nativos com dados editáveis, tabelas e critérios nas notas.

A página carrega somente `data/industry_study/setorial.json`. O formato v3 admite os dados numéricos, as datas, os códigos públicos, as categorias previstas, os resumos de verificação e um índice de denominações dos emissores selecionados. A validação recusa campos adicionais e alterações no índice ou nos vínculos que divirjam do resumo calculado na coleta. Os arquivos são gerados em memória.

### Emissores no PowerPoint

O slide 06 usa o campo `Nome_Emissor` do requerimento em `oferta_resolucao_160.csv` da [CVM](https://dados.cvm.gov.br/dataset/oferta-distrib). Vale o nome da oferta, inclusive se o cadastro posterior do fundo ou da classe já tiver outra denominação. A rotina abrevia expressões como “Fundo de Investimento em Direitos Creditórios” e preserva os identificadores de cada operação.

O slide 07 parte do registro do anexo de originação da ANBIMA. O arquivo da CVM contém o número do requerimento. O vínculo exige um único requerimento primário encerrado com o mesmo CNPJ de emissor, as mesmas datas de registro e de último encerramento e um instrumento compatível. O valor registrado precisa cobrir a originação do registro. Um requerimento pode corresponder a mais de um registro. Cada linha conserva o valor do próprio registro.

O índice é construído depois de ordenar e selecionar as operações. A associação acrescenta uma coluna ao PowerPoint e mantém as chaves, a ordem e os valores da tela e do Excel. Se faltar uma identificação segura, a célula mostra N/D e o log indica o código e o período da pendência. Campos de coordenador, cedente, gestor e administrador não participam da identificação.

### Precisão da apresentação

O gerador conserva as medidas originais nos cálculos e nos dados editáveis dos gráficos. Os valores em bilhões usam uma casa decimal nos comparativos, duas por oferta e nenhuma nos grandes agregados de crédito. Tíquetes em milhões usam uma casa, e os valores individuais em milhões usam números inteiros. Participações e variações usam uma casa decimal. A rotina aumenta a precisão do conjunto para distinguir frações pequenas e usa um limite explícito quando o arredondamento ocultaria um valor positivo. O zero indica um valor efetivamente nulo. N/D indica indisponibilidade.

## Qual medida usar

**Tamanho do mercado de emissões.** Comece pelo [Boletim de Mercado de Capitais da ANBIMA](https://data.anbima.com.br/publicacoes/boletim-de-mercado-de-capitais). A série de valor encerrado pode incluir operações secundárias. Na [CVM](https://dados.cvm.gov.br/dataset/oferta-distrib), a aba usa o valor registrado das ofertas públicas primárias encerradas com valor positivo, pelo mês de encerramento. Um requerimento pode abranger várias séries. Esse valor pode diferir do efetivamente colocado. O histórico granular de 2022 e 2023 é parcial.

**Tíquete.** Cada oferta pertence a uma única faixa. O limite inferior é inclusivo. Os percentuais da página 04 usam o número de requerimentos ou o volume registrado da janela. A estimativa para pessoas físicas multiplica quantidades pelo preço médio registrado. A rotina limita o valor de cada parcela ao registrado e exclui quantidades incompatíveis ou sem denominador válido. O público profissional mede o público-alvo no volume com identificação. O Excel informa a cobertura. As duas proporções podem se sobrepor.

**Posição dos bancos.** O [ranking da ANBIMA](https://data.anbima.com.br/publicacoes/ranking-de-renda-fixa-e-hibridos) atribui volumes às instituições participantes. A originação considera o contrato de garantia firme ou a comissão de coordenação e estruturação em melhores esforços. A distribuição considera a parcela elegível colocada no mercado. Uma operação pode contar para mais de um coordenador. A ordem e os empates seguem a planilha oficial. Na página 05, cada fonte ocupa uma coluna para a mesma janela do ranking. Janela ainda indisponível aparece como N/D.

| Situação | Originação | Distribuição |
| --- | --- | --- |
| Emissão privada | Fora | Fora |
| Oferta pública com coordenador ligado | Em regra, Tipo 3, separado do ranking FIDC 1.3.1 | A parte efetivamente colocada no mercado pode entrar |
| Oferta pública com compra por subscritor vinculado | Depende dos vínculos de quem origina | Em regra, sai a parcela vinculada. Há exceção para a alocação do coordenador que ultrapassa a garantia firme que ele prestou |

Os itens 8 e 9 da [metodologia do ranking](https://data-strapi.prd.anbima.com.br/uploads/Metodologia_RF_Hib_2026_2_b892ba3858.pdf#page=4) estabelecem testes de vínculo distintos, com referência de 10% de participação societária. Na origem, examina-se a relação do coordenador com as partes, inclusive cedente e originador. Na distribuição, verifica-se a relação do subscritor, inclusive com participante do consórcio. O item 10 trata de securitização não simultânea. Os itens 13 e 14 tratam da colocação a mercado e dos consórcios com coordenador ligado. O anexo de perguntas e respostas esclarece o tratamento de fundos, inclusive a exclusão de FICs e fundos alimentadores. Para apurar o que o banco reteve, consulte a alocação efetiva e a sua posição.

**Maiores operações.** A página 06 ordena requerimentos por valor registrado. O ativo citado vem do campo de texto da oferta, que pode ser insuficiente para identificar o originador. O regime é da oferta. A página 07 agrega originação do anexo por registro, CNPJ e classe, incluindo o Tipo 3, identificado separadamente. A maior parcela é a fração de originação atribuída ao coordenador com mais crédito no registro. O vínculo com a oferta exige correspondência única na CVM por CNPJ, datas, instrumento e valor compatível. O valor de uma oferta pode aparecer associado a várias séries.

**Estoque.** A página 01 usa PL da Tabela IV do informe da CVM, com exclusão dos FICs identificados por denominação ou evidência de carteira já validada. Candidatos adicionais ficam quantificados nos detalhes. A página 02 usa a carteira de direitos creditórios da Tabela I, com e sem aquisição substancial de riscos e benefícios. O saldo de demais securitizações é a diferença entre a série de securitização do BCB e a carteira de FIDCs estimada pelo estudo. Essa diferença não é uma medição direta de CRI e CRA. A página 08 mostra a [tipologia, a cobertura e a abertura de Outros](fidc/industry-anbima-classification.md).

## Atualização

```bash
python scripts/build_fidc_setorial.py
python scripts/build_fidc_setorial.py --check-only
python scripts/build_fidc_setorial.py --offline --output .cache/industry-setorial/replay.json
```

A primeira execução consulta as fontes e grava `data/industry_study/setorial.json` por substituição atômica após validar as contas e reabrir os dois formatos em cada combinação de períodos. A conferência inclui a largura das células dos emissores e dos códigos. A segunda execução verifica a edição local sem rede. A terceira reprocessa a última coleta local com a data original. Os caminhos e as respostas auxiliares ficam em `.cache/industry-setorial`.

O histórico até a competência consolidada do painel usa `vehicle_monthly.csv.gz`. A atualização curta examina os meses posteriores em sequência. Para saldo e tipo, exige as Tabelas I, II e IV, a mesma cobertura por CNPJ e o critério de completude da indústria. Uma competência com menos de 85% dos veículos ou do PL do mês anterior fica preliminar. Retificações anteriores à base histórica exigem a [reconstrução integral](industry_automatic_update.md). O Boletim, o ranking e o BCB mantêm suas próprias datas de referência. As ofertas encerradas têm como limite o último mês civil fechado na data da consulta. O início do ano pode ter apenas o acumulado do novo exercício disponível no anexo.

A versão do cadastro de tipos é independente. A [importação da planilha ANBIMA](fidc/industry-anbima-classification.md) só precisa ocorrer quando houver uma nova edição. O programa recusa retrocesso de competência, registros duplicados, divergências de totais e tabelas essenciais ausentes.
