# Incluir ou atualizar o regulamento de um fundo

Nenhum passo usa modelo de linguagem. Uma pessoa lê os trechos, escreve respostas curtas e o script confere se cada número e nome está no trecho citado antes de publicar. Rode os comandos na raiz do repositório, com o ambiente Python do projeto.

1. **Veja o que falta.** Compara a versão lida com a mais recente no Fundos.NET e grava `data/regulation_versions.json`, que alimenta a linha "Regulamento" do PowerPoint.

   ```bash
   python scripts/check_regulation_versions.py            # todas as carteiras registradas
   python scripts/check_regulation_versions.py <cnpj>     # um fundo
   ```

2. **Baixe os documentos do fundo.** O fundo precisa estar em uma carteira registrada.

   ```bash
   python scripts/refresh_documentary_corpus.py --only-cnpj <cnpj> --network --resume --acquisition-pass current
   ```

3. **Gere o dossiê e o arquivo de respostas.** O dossiê traz os trechos numerados (`c1`, `c2`…), com documento, página e cláusula. O arquivo de respostas traz uma linha por pergunta, os trechos de cada uma e a resposta publicada hoje, quando existe.

   ```bash
   python scripts/documentary_facts_tool.py dossier <cnpj> > dossie.txt
   python scripts/documentary_facts_tool.py template <cnpj> > respostas.txt
   ```

4. **Preencha `respostas.txt`.** O formato é `campo: resposta | trechos | observação`.

   ```text
   sub_senior: 20% do PL | c12
   reserve: Não prevista | c30
   collateral: —
   ```

   Escreva `Não prevista` quando o regulamento não prevê, `n/d` quando o texto não permite concluir e `—` quando a pergunta não se aplica. Respostas curtas cabem na célula do slide. Para um trecho que o dossiê não trouxe, use `python scripts/documentary_facts_tool.py search <cnpj> "termo"` e cite o texto exato.

5. **Valide e publique.**

   ```bash
   python scripts/documentary_facts_tool.py compile <cnpj> respostas.txt --reader "Nome de quem leu"
   ```

   O script lista o que falta corrigir e só grava `data/documentary_facts/<cnpj>.json` quando não há pendência. A página Documentos e o PowerPoint passam a usar o arquivo novo sem outra alteração.
