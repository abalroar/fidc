# PowerPoint das carteiras

O botão de PowerPoint da aba Carteiras e o gerador de lote usam a mesma composição. Os gráficos são nativos e têm dados editáveis. As notas guardam fontes, valores originais e explicações dos tratamentos. O cálculo e a diagramação dispensam LLM, PowerPoint, navegador, token e ferramentas de desenvolvimento. O primeiro carregamento de informes e do CDI pode exigir acesso à internet.

## Gerar e conferir

Na raiz do repositório, em um ambiente Python com as dependências do projeto, rode os comandos abaixo. Troque o mês final e o nome ou ID da carteira conforme a consulta.

```bash
python -m pip install -r requirements.txt
python scripts/render_portfolio_decks.py --through 2026-11 --months 24 outputs/marajo "Fidc Marajo"
python scripts/check_portfolio_decks.py outputs/marajo
python scripts/render_portfolio_decks.py --through 2026-11 --months 12 --jobs 2 outputs/lote --all
python scripts/check_portfolio_decks.py outputs/lote --portfolios portfolios.json
```

- Abrir uma carteira ou exportar o PowerPoint mantém a data e os nomes do cadastro. A consulta pode exibir o nome histórico do informe. Só o editor grava alterações. Salvar os mesmos dados preserva a data anterior. No armazenamento local, a gravação só substitui o arquivo depois de concluir o JSON. Se a data da carteira mudou desde a abertura do editor ou se o GitHub acusar conflito nessa carteira, o aplicativo pede nova conferência.
- O cadastro padrão é `portfolios.json`. Para usar uma cópia local, passe `--portfolios CAMINHO` nos dois comandos do lote. Um nome repetido seleciona todos os homônimos. Um ID exato seleciona uma carteira. O sufixo do arquivo diferencia os homônimos.
- As janelas de 3, 6 e 9 meses mostram o intervalo selecionado. As de 12, 24 e 36 incluem, quando disponível, o mês adicional de comparação. O intervalo solicitado e o período disponível aparecem na capa e nas notas do último slide. A janela padrão termina no último mês fechado. Nas janelas móveis, o IME e a posição mensal usam o período de carga do cálculo. O recorte em tela delimita os meses dos gráficos e das tabelas. Uma competência sem informe continua ausente, inclusive quando é o mês de comparação. O parâmetro `--placement inline` coloca as tabelas depois de cada assunto.
- O padrão é um processo. Dimensione `--jobs` pela memória disponível. Uma carteira com cerca de cem fundos pode usar 2 GB. Para lotes sucessivos, use pastas distintas. A gravação por arquivo é atômica. O `manifest.json` relaciona ID, cobertura, avisos, nome e SHA-256 dos arquivos desta execução. Um erro individual deixa o lote seguir e o comando termina com código diferente de zero. Use o índice para evitar distribuir uma versão antiga que tenha sobrado na pasta.
- A conferência local reabre cada arquivo, verifica a proporção e os limites dos objetos e compara os pontos e as lacunas dos gráficos à planilha do próprio gráfico. Com `--portfolios`, exige todos os IDs do cadastro uma única vez. A revisão visual, a verificação da fonte financeira e a leitura das cláusulas são controles separados.
- As apresentações têm notas e planilhas incorporadas. Mantenha os arquivos de trabalho, o cadastro local e os caches fora do Git e confira o perímetro antes de compartilhar.

### Apresentação e conferência

O padrão usa Calibri para manter a mesma família em computadores sem as fontes licenciadas. Com Itau Display Pro, XBold e Light instaladas nas máquinas de apresentação, defina `FIDC_PPT_ITAU=1` antes de iniciar o Streamlit ou o lote. O PPTX referencia as fontes e não inclui os arquivos tipográficos.

O validador confere os meses, inclusive nos eixos de datas, os valores e as lacunas contra a planilha incorporada. Sinaliza gráficos inteiramente zerados e formatos que podem inserir um cifrão em percentuais. Uma série observada em zero pode acompanhar outras séries no mesmo gráfico. Uma página com histórico textual curto agrupa os indicadores em tabela quando os quadros do Snapshot já estão ocupados.

A capa aponta para o primeiro slide de cada seção. Os números do índice, os destaques, as notas e os rótulos com vírgula decimal, separador de milhar ou desigualdade são textos editáveis gerados no momento da exportação. Ao alterar a ordem dos slides ou os valores no Excel incorporado, confira esses textos ou gere o arquivo novamente.

Para conferir a aparência no ambiente de apresentação, abra os arquivos no PowerPoint, exporte um PDF por carteira com o mesmo nome do PPTX e use uma pasta separada para cada execução. A opção abaixo verifica a quantidade de páginas, o formato, o texto fora da página, os cifrões indevidos e possíveis sobreposições. Compara o texto de cada célula com o PDF, desconsiderando espaços e quebras de linha. Também sinaliza traçados que cruzam rótulos de gráficos de linha e tabelas que ultrapassam a borda do quadro. Exige PDFs com texto selecionável. A inspeção visual de cada página continua necessária para avaliar contraste, escalas e sentido das legendas.

```bash
python scripts/check_portfolio_decks.py outputs/lote --portfolios portfolios.json --pdfs outputs/provas
```

O destaque mensal usa a posição atual e a variação na precisão da tabela. Com carteira ex-360 zerada, o resumo informa que a taxa de atraso não se aplica. O asterisco nos acumulados usa as competências de cada série e de cada janela. As notas identificam a origem dos valores excluídos. A ficha individual indica quando o regulamento consultado é posterior ao mês do informe.

A opção **Adicionar síntese** mostra os extremos dos indicadores com pelo menos dois meses válidos e data o último valor de cada série. A comparação entre fundos usa apenas a última competência da carteira. Em caso de empate na precisão exibida, a tabela informa quantos meses ou fundos atingiram o valor. Se todos os fundos com base válida tiverem NPL zero, o texto informa a quantidade de fundos. As duas séries de PL podem dividir o cabeçalho quando o usuário escolhe as tabelas após os gráficos e as unidades e os meses são compatíveis. As linhas do informe de cotas mantêm a identificação da fonte.

### Reutilizar uma carga

```bash
python scripts/render_portfolio_decks.py --cache .cache/analises-lote --fetch-only outputs/consulta --all
python scripts/render_portfolio_decks.py --cache .cache/analises-lote outputs/revisao --all
```

O cálculo salva as cotas e amortizações necessárias para a conferência em um arquivo JSON comprimido por carteira e período. O exportador usa a mesma versão que gerou os retornos, mesmo quando a janela exibida é mais curta.

A opção `--cache` aceita um diretório local de confiança, separado da pasta de entrega, para uso exclusivo do operador. Contém objetos Python serializados. Não abra caches de terceiros. A chave considera o dia em São Paulo, a versão do Python, o ID, a composição e o período. Use `--refresh` para refazer a análise após alterações no cálculo ou nos dados do dia. As fontes mantêm seus próprios caches. A chave de análise não congela o CDI, os regulamentos ou os cadastros.

### CDI em uma consulta sem conexão

A carteira usa primeiro o fator diário publicado no Boletim Diário de Informações da B3 (campo `DailyFactor` do DI Over). O sistema salva apenas meses fechados completos em `.cache/b3-cdi/MediaCDI/bdi`. Uma nova consulta online atualiza meses retificados. A conferência contempla a integridade do arquivo e todas as datas úteis do mês. Se houver divergência em um dia da consulta, a aplicação descarta a cópia desse mês para evitar misturar versões.

Se a consulta falhar ou vier incompleta, as datas faltantes usam a cópia local conferida e, na falta dela, os arquivos diários MediaCDI. Para converter a taxa anual do MediaCDI, o sistema usa 252 dias úteis e arredonda o fator diário a oito casas, conforme a [metodologia da B3](https://www.b3.com.br/pt_br/market-data-e-indices/indices/indices-de-segmentos-e-setoriais/di/metodologia-de-calculo-do-indice-di/). O campo `Average` do boletim pode divergir da taxa que originou o fator oficial. Sem todas as datas necessárias, a comparação com CDI fica indisponível. Para trabalhar offline, consulte os períodos antes de desconectar. Os informes do fundo e o cadastro também precisam estar disponíveis.

## Critérios de leitura

| Situação | Tratamento no PowerPoint |
| --- | --- |
| NPL e provisão | O indicador ex-360 exclui o saldo vencido há mais de 360 dias da carteira e do vencido. A provisão ex-360 tem piso zero. Carteira igual a zero indica N/A. Com base negativa, a taxa fica N/D e o saldo consta nas notas. |
| Escala da cobertura | O limite visual de 1.000% só se aplica a um ou dois picos que somam até um terço das observações, se nenhum valor do restante da série estiver entre 880% (exclusive) e 1.000%. A escala também pode se ajustar a picos isolados pela dispersão dos demais meses. As colunas mantêm a escala completa se a maior das observações regulares alcançar um terço do pico. Em caso de corte, o gráfico usa hachuras e identifica o teto e o pico em texto. A planilha conserva os valores integrais. |
| Atrasos esporádicos | Em uma série de vencidos com pelo menos sete observações, uma ou duas taxas positivas entre zeros podem virar texto com o mês e a taxa. A composição dos vencidos indica o último mês com distribuição observada. Se houver só duas observações iguais, o resumo identifica os dois meses. Nas faixas de 1–90 e 91–360 dias, se houver pelo menos seis totais conhecidos e o maior superar dez vezes o segundo maior positivo, a tabela mensal informa as duas faixas e a soma antes do arredondamento. Um componente ausente impede a soma. |
| Cobertura | N/A para denominador zero. Com denominador positivo, a provisão menor que o saldo vencido há mais de 360 dias impede a apuração da cobertura (N/D), inclusive quando a base é residual. N/R indica uma razão calculada com saldo positivo inferior a R$ 1 ou a 0,005% da base de referência. O teste usa saldos ou razões sem arredondamento. Valores residuais ficam identificados no apêndice e as razões calculadas permanecem nas notas. |
| PL por classe | Diferença superior a 1% do PL oficial, respeitado o piso de R$ 0,01, ou subordinação fora de 0% a 100% interrompe a exibição da composição e da subordinação naquela competência. O PL oficial permanece. Os dados originais ficam destacados no apêndice. O denominador da composição é a soma das classes. Na última competência, diferenças dentro da tolerância que apareçam com duas casas percentuais são indicadas em reais e em percentual do PL. Quando há só uma ou duas competências válidas, a tabela traz a diferença em reais e as notas registram o percentual. |
| Escalas e rótulos | Vencidos e provisão usam gráficos separados se um pico for pelo menos oito vezes o outro. Picos de razões acima do limite visual ficam identificados em texto. Os rótulos priorizam pontas, extremos e mudanças. Se a última observação antecede o fim do eixo mensal, o título do quadro indica até que mês há dados. |
| Gráficos por fundo | Cada quadro destaca a última posição disponível e o respectivo mês. Se todos os valores do PL forem inferiores a R$ 1 MM em módulo, a série pode usar R$ mil ou R$ no gráfico e na planilha. Uma competência ausente permanece em branco. As razões em escala comum mantêm o mesmo limite, com a faixa numérica em texto quando a linha parece plana. |
| Participação por classe | A composição mensal aparece em tabelas editáveis quando há espaço para todos os meses. Uma linha de percentual quase constante também pode ser apresentada em tabela para distinguir diferenças pequenas. |
| Identificação das linhas | Quando resta uma linha de atraso, provisão ou migração, o título informa qual série está no gráfico. Se o arredondamento esconder variações, a nota indica a faixa observada. Um ponto isolado traz o mês. Nos gráficos por fundo, a nota passa para o topo se couber sem deslocar as ressalvas. A escala comum continua considerando todos os fundos. |
| Base do atraso | As páginas principais e o apêndice usam só a carteira ex-360. O NPL acima de 90 dias sobre o PL fica em uma linha do apêndice. |
| Classe única | Quando uma só classe tem saldo no mês, a subordinação aparece como "classe única", sem variação e sem folga contratual. |
| Folga contratual | A folga só é calculada quando o informe traz as mesmas camadas da regra. O campo `basis` do parâmetro identifica essas camadas. Se o percentual divergir do texto por extenso, a ficha usa `limit_conflict: true` e omite `value`. A posição observada continua disponível, sem calcular a folga nem usar o limite na mediana dos pares. Um mínimo com carência de fim não identificado não gera folga negativa. Sem carteira no informe, a alocação aparece como "sem carteira no informe". |
| Documental | O quadro separa a regra, a observação do informe e a diferença para a referência numérica em linhas quando há espaço. Nas demais comparações, os dados ficam na mesma célula. O teste contratual pode ter outra base, carência ou periodicidade. Medianas dos pares, prestadores, taxas e demais cláusulas ficam nas notas e na página Documentos do app. Em cestas, um termo localizado em menos da metade dos fundos sai da tabela, exceto a subordinação. |
| Emissões | Até oito emissões de um fundo aparecem em tabela. Uma só emissão vira uma linha. Nas cestas, a página documental traz a contagem e o volume, e a tabela fica nas notas. A Estrutura não repete emissões nem ofertas. A base do volume distingue montante aprovado, limite, oferta e distribuição conforme o documento. Volumes com bases diferentes aparecem separados. Ofertas secundárias ficam fora das datas e somas de novas emissões. |
| Referências | Não há slide de referências. A ressalva aparece junto do número, e o registro completo fecha as notas do último slide. |
| Cestas com mais de 12 fundos | O anexo por fundo traz o mínimo da sênior ao lado da subordinação. Os demais termos ficam nas notas. |
| Safras acima de 100% | O slide informa a base da safra e a mediana das demais. Com mais de três safras nessa condição, informa a contagem. |
| Texto do Snapshot | O histórico curto de atraso e safras pode ocupar uma linha ou uma tabela junto aos indicadores. Quando falta espaço, a página Atraso e provisão reúne o histórico. |
| Séries sem retorno acumulado | Nas cestas, duas ou mais séries consecutivas do mesmo fundo e classe, todas em N/D*, ocupam uma linha. Nas tabelas longas do apêndice, o mínimo é três. A data de corte fica no rótulo quando é a mesma. A lista individual, com a data de cada série, permanece nas notas. Qualquer valor observado impede o agrupamento daquela série. |
| Vencidos numa só faixa | Quando mais da metade dos meses tem todo o saldo vencido numa só faixa, os gráficos mostram o total de vencidos e a PDD sobre a carteira bruta. |
| Informe sem direitos creditórios | Se a carteira é zero no último mês e na maioria do período, e os valores mobiliários passam de metade do PL, o Snapshot e a Estrutura mostram os valores mobiliários. |
| Apêndice | Linhas com zero em todos os meses saem das tabelas e são listadas na primeira página ou nas notas. Meses ausentes entre duas observações permanecem na sequência com N/D. A comparação de linhas repetidas usa os valores antes do arredondamento e exige que todas as observações da linha retirada estejam na linha mantida. Para saldos pequenos, a unidade pode passar de R$ MM para R$ mil ou R$ em toda a tabela, inclusive nas continuações. |
| Migração e safras | Roll rates sempre inferiores a 0,05% em módulo viram texto com o maior valor observado. O saldo a vencer positivo inferior a R$ 1 ou a 0,005% da carteira bruta do mês do atraso (migração) ou de origem (safra) indica uma base residual. A taxa é identificada por N/R e o cálculo original fica nas notas. As safras são aproximações por faixa e competência. O saldo a vencer em até 30 dias no mês-base é o denominador de M1 a M6. Células vazias são meses que ainda não ocorreram. O tom mais escuro marca as maiores taxas de cada coluna. A página principal traz só o roll de 61 a 90 dias. |
| Safras zeradas | Meses finais com taxa zero em todas as safras saem da matriz e são citados no título. Se restar só M1, as taxas viram um gráfico de colunas. Uma ou duas taxas positivas entre zeros viram uma frase. Uma célula sem valor mantém a matriz completa. |
| Carteira ausente no mês | A carteira do mês fica N/D quando cai abaixo de 70% dos dois meses vizinhos, o PL se mantém em pelo menos 90% e o saldo volta no mês seguinte acima de 1,5 vez as aquisições informadas. Os indicadores que usam essa base ficam N/D, inclusive as variações e safras dependentes. O consolidado perde o mês só quando a falta supera 0,5% da carteira da cesta. Os valores informados ficam no slide ou nas notas. |
| Direitos creditórios sobre o PL | A razão usa o saldo líquido de provisão. Razões acima de 140% trazem a indicação de que o ativo inclui a parcela coberta por passivos do fundo. |
| Inconsistência nas faixas | A auditoria avalia saldos, concentração anômala e continuidade mensal. As métricas afetadas ficam indisponíveis no fundo e no consolidado, inclusive defasagens e safras dependentes. As demais competências seguem visíveis. |
| Retorno por série | Diferenças de maiúsculas e minúsculas ou de posição na lista do informe preservam o histórico se a chave for a mesma e não houver registros simultâneos. Compara retorno informado, variação da cota e amortizações identificadas. Quando a cota e o PL são zero em dois fechamentos consecutivos e não há amortização identificada, mantém o retorno informado nas notas e mostra N/D. Prefere o pagamento por cota. Quando só há o total, usa o PL anterior como aproximação. Meses contraditórios invalidam o acumulado correspondente. Se a diferença após as amortizações exceder o maior entre 1 p.p. e 1% do retorno, o mês pode ser mantido como informado. O acumulado e o spread que dependem dele ficam indisponíveis. A composição aritmética fica nas notas. Valores de origem ficam nas notas. Um asterisco marca o acumulado afetado. |
| Séries sem retorno | Com três ou mais séries excluídas por falta de conciliação, a tabela mostra só as que têm acumulado e a nota de topo informa a contagem. As notas trazem os nomes. |
| Continuidade de série | Se a mesma chave reaparece após 12 meses consecutivos com PL de outras classes e sem PL positivo ou retorno dessa chave, o acumulado usa apenas o trecho recente. Uma série pode mudar de número. Exige-se, no mesmo fundo e classe, que pelo menos duas quantidades distintas e únicas apareçam sob outras identificações em meses consecutivos, com valor unitário compatível (até 20% de diferença). Se o mesmo número tiver uma divergência superior a 1 p.p. ou 1% do retorno, o que for maior, após considerar amortizações, o acumulado que atravessa a mudança fica N/D. A nota identifica a hipótese e o valor informado. Nenhum saldo é transferido entre séries. |
| Apêndice de rentabilidade | Se o resumo de CDI e spread ficar sozinho e houver espaço, a última tabela mensal acompanha o resumo na mesma página. As linhas e os meses permanecem na ordem do informe. |
| CDI e spread | Cada série usa os meses do seu acumulado. Na coluna “No ano”, retornos de anos anteriores à data-base trazem o ano de cálculo ao lado do percentual. Mesmo numa janela visual curta, a verificação considera as cotas e amortizações anteriores. O fim da janela exibida limita os retornos, o CDI e a maturação observável de cada safra. Janelas parciais mostram o número de meses. Estimativas de spread de menos de três meses ou com intervalos ficam nas notas. Em cestas extensas, a mediana mensal por classe pode mudar de composição. A mediana de 12 meses usa apenas janelas completas até a data de corte. |

Os limiares orientam a apresentação e a triagem. Os limites contratuais dependem do regulamento e da definição de cada indicador. Os tratamentos de apresentação preservam as bases originais.

## Atualizar os dados complementares

A consulta usa o [cadastro da CVM](https://dados.cvm.gov.br/dataset/fi-cad), o [informe de FIDC](https://dados.cvm.gov.br/dataset/fidc-doc-inf_mensal), o [informe de FIAGRO](https://dados.cvm.gov.br/dataset/fiagro-doc-inf_mensal) e as [ofertas públicas](https://dados.cvm.gov.br/dataset/oferta-distrib). O [foco ANBIMA](fidc/industry-anbima-classification.md) exige correspondência pelo CNPJ da classe e leva a data da classificação.

```bash
python scripts/update_portfolio_supplements.py --from-month 2025-07 --through 2026-11 --offers --network
python scripts/check_regulation_versions.py
```

O primeiro comando grava o cadastro, os saldos mensais de FIAGRO e, com `--offers`, as ofertas primárias encerradas da Resolução CVM 160 em `data/portfolio_supplements.json`. A atualização mantém os meses anteriores dos CNPJs selecionados. Use o cadastro completo ao atualizar a base compartilhada. Para trabalhar sobre um recorte, use `--output OUTRO_ARQUIVO`. Para reprocessar ZIPs locais da CVM, substitua `--network` por `--directory PASTA`. Confira os cortes, os totais, as situações cadastrais e os hashes antes de incorporar o arquivo.

As ofertas mostram o volume registrado. As notas informam que o registro não mede a captação. A captação efetiva e a remuneração por série exigem evidência específica. Registros com encerramento anterior ao registro ficam fora da soma. Os fundos em liquidação ou cancelados têm situação datada. Uma apresentação exclusivamente documental exige evidência de encerramento antes da operação em `data/portfolio_closures.json`.

O histórico de FIAGRO segue a classe e usa como denominador os ativos com prazo de vencimento informado. O valor acima de 90 dias inclui saldos com mais de 360 dias. Uma migração de FIDC para FIAGRO mantém os dois períodos em quadros separados. A montagem não soma as duas bases.

O segundo comando confere a listagem do Fundos.NET. A [revisão dos regulamentos](documentary_diligence.md#regulamentos-na-ficha-e-na-aba-documentos) distingue a matriz aprovada da leitura dirigida de cláusulas de uma versão mais recente. Uma atualização da listagem exige nova verificação dos trechos antes de reutilizar os parâmetros.
