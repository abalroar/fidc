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

   Regras que o script cobra:

   - Cada resposta tem até 90 caracteres e não copia oito palavras seguidas do regulamento. A linha `leitura:` tem até 140 e só usa números que estão nas respostas.
   - Escreva `Não prevista` quando o regulamento não prevê, `n/d` quando o texto não permite concluir e `—` quando a pergunta não se aplica. Nos três casos, ponha o motivo depois da última barra. Se havia resposta publicada e ela vira `n/d`, acrescente `| why=motivo`.
   - Fundo sem regulamento público fica sem arquivo. Não preencha por suposição.
   - `sub_senior` e `sub_mezz` pedem a base da conta: `basis=mez+jr/PL`, `basis=jr/PL` ou `basis=PL/sr` (PL sobre cotas sênior).

   Para um trecho que o dossiê não trouxe, use `python scripts/documentary_facts_tool.py search <cnpj> "termo"` e cite o texto exato em uma linha própria. O trecho guardado começa ali e segue por cerca de 1.100 caracteres; se o número está mais adiante, faça outra citação.

   ```text
   q1: D1 "deverá corresponder a, no mínimo, 60%"
   sub_senior: 60% · (mez.+jr.)/PL | q1 | basis=mez+jr/PL
   ```

5. **Valide e publique.**

   ```bash
   python scripts/documentary_facts_tool.py compile <cnpj> respostas.txt --reader "Nome de quem leu"
   ```

   O script lista o que falta corrigir e só grava `data/documentary_facts/<cnpj>.json` quando não há pendência. A página Documentos e o PowerPoint passam a usar o arquivo novo sem outra alteração.

## Quando sai uma versão nova

Faça os passos 1 e 2 e, no lugar do dossiê, compare a versão nova com a lida:

```bash
python scripts/documentary_facts_tool.py update <cnpj> --out respostas.txt > relatorio.txt
```

O arquivo de respostas já vem preenchido onde o trecho não mudou. Onde mudou, a resposta antiga vem comentada:

- Se ela continua valendo, apague o `#` e a linha vazia do mesmo campo.
- Se não vale mais, escreva a nova na linha vazia, com o trecho.

O relatório mostra, para cada mudança, o texto de antes e o de agora. No fim, lista o que a versão nova acrescentou. Leia essa lista: uma regra nova não aparece nas respostas antigas. Confira também se a linha `leitura:` ainda descreve o fundo. Depois rode o `compile` do passo 5.

Uma ata ou alteração de poucas páginas costuma ser registrada no mesmo dia do regulamento completo. O script traz as duas. Responda pelo texto completo e use a ata só para o que ela acrescenta, como as condições de uma série nova.
