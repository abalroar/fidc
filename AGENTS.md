# Comandos para agentes

- **Testes:** `python -m pytest -q -n 4 --dist loadfile tests` (cerca de 2,5 min em 4 núcleos; em série, 7,4 min). O `-n`
  vem do `pytest-xdist`, que não está no `requirements.txt`: instale com `pip install pytest-xdist`. Durante a edição,
  rode só os arquivos de teste afetados. Uma suíte completa por vez na máquina: ela já ocupa os quatro núcleos.
- **Falhas:** o repositório não tem CI e alguns testes falham na `main` porque comparam com dados já atualizados. Antes
  de investigar uma falha, rode o mesmo teste na `main`.
- **Decks de carteira:** `python scripts/render_portfolio_decks.py --jobs 4 OUT_DIR --all`. Carregue a análise uma vez
  com `FETCH_ONLY=1 CACHE=<dir>` e reaproveite o `CACHE` ao comparar versões. A "Carteira 1" chega a 2 GB por processo.
- **Esperas:** no navegador, espere por um texto da tela (`until_text`), não por segundos fixos. Trabalho longo vai para
  segundo plano, sem laço de `sleep`.
