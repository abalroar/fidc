# Atualização da indústria de FIDCs

## Atualização do setorial

A aba [Dados da Indústria](industry_setorial.md) e os seus dois downloads usam
`data/industry_study/setorial.json`. O comando
`python scripts/build_fidc_setorial.py` atualiza a aba a partir do último
histórico consolidado e dos arquivos oficiais necessários. O processo usa
os meses novos de informe, o cadastro, as ofertas, o SGS do BCB,
o Boletim, o ranking e o anexo da ANBIMA. A data do cadastro de tipos
continua vinculada à [planilha importada](fidc/industry-anbima-classification.md).

`python scripts/build_fidc_setorial.py --check-only` verifica os dados locais
e as exportações. Com `--offline`, a rotina reproduz a última coleta local
na data preservada. O controle das fontes e a trava desta execução ficam
em `.cache/industry-setorial`. A atualização curta mantém o histórico até
a competência-base. Uma retificação de período mais antigo depende da rotina integral.

## Reconstrução integral

`scripts/update_fidc_industry.py --apply` verifica as fontes, reconstrói as
tabelas e substitui a base local após as validações. O setorial é gerado no
diretório de preparação, com os arquivos congelados do mesmo ciclo, logo
depois do pacote de revisão. A promoção aguarda o sucesso das duas etapas.
`scripts/update_fidc_industry.py --check-only` consulta as fontes remotas
e mantém a base publicada intacta.

O inventário inclui todos os ZIPs mensais e anuais disponíveis de Informe
Mensal, cadastro de fundos/classes, histórico de prestadores e ofertas públicas.
Os arquivos incluem todos os veículos reportantes. A publicação ANBIMA de
renda fixa e seu anexo também participam da detecção de mudanças. HTTP
condicional evita downloads repetidos. O SHA-256 identifica retificações mesmo
quando a competência continua igual. A primeira consulta verifica os bytes
integrais. Um ZIP inválido preserva o cache anterior.

Os comparativos do estudo histórico usam `ComparisonCut` para selecionar o último mês com status
`completa` em `industry_competence_status.csv`. Para agosto de 2026, o intervalo
é janeiro a agosto, comparado com janeiro a agosto dos anos anteriores. O
calendário avança automaticamente, inclusive na mudança de ano e em fevereiro.
A competência preliminar permanece separada. Datas de documentos, snapshots
cadastrais ANBIMA e decisões históricas de classificação são preservadas. Se a
ANBIMA publicar depois da CVM, o estudo CVM avança e a comparação ANBIMA mantém
a janela da sua própria fonte, identificada no manifest e na apresentação.

O status `completa` identifica a competência consolidada do estudo, sujeita a
entregas tardias e retificações. Na última competência disponível, uma quantidade
de veículos ou um PL inferior a 85% do mês anterior mantém o mês preliminar.
A cobertura de cada tabela usa como denominador os veículos da Tabela IV após
os filtros de PL. Cobertura de 100% entre reportantes exige distinguir fundos
que ainda não apresentaram o informe.

Os agregados de estoque, contas e segmentos usam esse mesmo universo de PL.
Registros de outras tabelas sem PL aceito ficam identificados nos campos
`*_veiculos_fora_universo_pl` de `update_audit_monthly.csv`. Os movimentos da
Tabela X.4 sem Tabela IV continuam preservados em linhas `Sem Tab IV` no painel
granular, para reconciliar os fluxos sem atribuir estoque a esses registros.

A PDD da subaba Carteira é reconstruída pelos mesmos arquivos congelados, para
as competências efetivamente usadas pelas posições ativas e inativas. O join
usa CNPJ e competência, preserva zeros declarados e campos indisponíveis. A
precedência Classe/Fundo acompanha a base mensal.

O processo mantém um lock local, o estado em `.cache/industry-refresh/state.json`
e backups das versões substituídas de fontes. A automação reutiliza esse estado
e os caches do checkout principal em cada worktree, evitando reiniciar a
detecção de fontes a cada execução. A reconstrução ocorre em um
diretório privado. Os dados publicados são promovidos após a validação integral
do pacote, e o conjunto anterior permanece recuperável. Uma falha conserva o
staging para diagnóstico. Alterações concorrentes na base publicada impedem
a promoção. As fontes só recebem o status de publicadas após o sucesso.

A planilha de estilo vem do Excel canônico já validado e é congelada por hash.
O processo dispensa um arquivo específico da pasta Downloads. Os campos sem
evidência continuam `N/D`, e zeros reportados pela CVM continuam zero. Novos
fundos recebem lacunas documentais explícitas. Conflitos de perímetro ou de
curadoria interrompem a publicação para revisão.

A execução por agenda depende da configuração local existente. Os comandos
acima não agendam tarefas nem enviam alterações ao GitHub. A atualização
do site exige publicação separada e verificação dos dois downloads em uma
sessão nova do [Streamlit](https://tomaconta-fidcs.streamlit.app/).

Para reproduzir com diretórios próprios, estão disponíveis `--data-dir`,
`--raw-dir`, `--offers-dir`, `--cadastro-dir`, `--state` e `--input-workbook`.
Os caches brutos e os backups permanecem fora do Git. Para publicar uma
atualização do setorial, selecione apenas `data/industry_study/setorial.json`
e as alterações de código ou documentação pertinentes. Os arquivos Office
são gerados pelo aplicativo no momento da consulta. Os pacotes da reconstrução
integral ficam fora da publicação do setorial.
