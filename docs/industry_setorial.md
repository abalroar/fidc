# Dados da Indústria

O Streamlit, o Excel e o PowerPoint usam os mesmos dez quadros, na mesma ordem.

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

O seletor permite ir direto à página desejada. **Anterior** e **Próxima** percorrem as dez páginas. As escolhas de período nas páginas 06 e 07 permanecem nos dois arquivos, mesmo ao mudar de página. O Excel reúne as tabelas, as bases dos gráficos e os links de origem. O PowerPoint contém gráficos nativos com dados editáveis, tabelas e critérios nas notas.

A página carrega somente `data/industry_study/setorial.json`. O formato admite números, datas, códigos públicos, categorias previstas e resumos de verificação. Campos adicionais e texto livre interrompem a validação antes de a página liberar os downloads. Os arquivos são gerados em memória. Os códigos de requerimento e de registro permitem a conferência nas fontes públicas.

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

A primeira execução consulta as fontes e, após validar as contas e reabrir os dois formatos de exportação, grava `data/industry_study/setorial.json` por substituição atômica. A segunda verifica a edição local, sem rede. A terceira reprocessa a última coleta local, com a data original. Os caminhos e as respostas auxiliares ficam em `.cache/industry-setorial`. O JSON distribuível contém agregados, operações públicas, datas e resumos de verificação das fontes.

O histórico até a competência consolidada do painel usa `vehicle_monthly.csv.gz`. A atualização curta examina os meses posteriores em sequência. Para saldo e tipo, exige as Tabelas I, II e IV, a mesma cobertura por CNPJ e o critério de completude da indústria. Uma competência com menos de 85% dos veículos ou do PL do mês anterior fica preliminar. Retificações anteriores à base histórica exigem a [reconstrução integral](industry_automatic_update.md). O Boletim, o ranking e o BCB mantêm suas próprias datas de referência. As ofertas encerradas têm como limite o último mês civil fechado na data da consulta. O início do ano pode ter apenas o acumulado do novo exercício disponível no anexo.

A versão do cadastro de tipos é independente. A [importação da planilha ANBIMA](fidc/industry-anbima-classification.md) só precisa ocorrer quando houver uma nova edição. O programa recusa retrocesso de competência, registros duplicados, divergências de totais e tabelas essenciais ausentes.
