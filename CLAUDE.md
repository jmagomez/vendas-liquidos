# CLAUDE.md — vendas-liquidos

Painel das vendas mensais de combustíveis líquidos da ANP. **ETL em Python**
(`scripts/`, `tests/`) + **painel em Vite/React/TypeScript** (`web/`), publicado
no GitHub Pages. Converse em **português do Brasil**.

A série tem 237 meses e 725 mil combinações de mês × agente × UF × mercado ×
produto. Ela roda sozinha duas vezes por mês e é lida como se fosse verdade:
**o pior desfecho possível aqui não é a rotina falhar, é ela publicar número
errado sem avisar ninguém.** Tudo abaixo existe por causa disso.

## Comandos

```bash
# ETL (raiz) — tudo offline, nada baixa da ANP
python -m pytest
ruff check .

python scripts/update_dashboard.py   # rodada REAL: baixa ~227 MB da ANP

# Painel
cd web
npm ci                               # ci, não install — ver "Dependências"
npm run typecheck && npm test && npm run build
```

## A rotina

`update-dashboard.yml` roda **dias 5, 20 e 28, 12:00 UTC** (9h de Brasília), e
também sob demanda. Três passadas de propósito: **a ANP não fecha o mês
anterior no dia 5** — ela fecha o mês M na segunda metade de M+1, medido no
histórico deste repositório (18/jul/2026 o arquivo não trazia junho; 30/jul já
trazia). A do dia 20 pega o mês quando a ANP publica cedo (em dez/2026 o arquivo
saiu no dia 17); a do dia 28 cobre quando ela atrasa; a do dia 5 recolhe
revisões e serve de rede.

**28 e não 30**: 29, 30 e 31 não existem em todo mês, e um cron nesses dias
simplesmente não dispara em fevereiro.

O resumo do e-mail sai de `scripts/resumo_email.py`, que escreve pares
`chave=valor` para o `$GITHUB_OUTPUT` (valor multilinha quebraria o formato).
**Pegadinha:** o workflow lê o secret `MAIL_PASSWORD_ANP`, não
`MAIL_PASSWORD`. Com o secret ausente a rotina roda e avisa, não falha.

| workflow | quando | escreve? |
|---|---|---|
| `update-dashboard.yml` | dias 5, 20 e 28 + manual | **sim** — commita `data.js` e `data/` |
| `painel.yml` | push em `web/**` + manual | **sim** — commita `painel/` pelo bot |
| `ci.yml` | push/PR | não — pytest e ruff |
| `painel-ci.yml` | push/PR em `web/**` e `data/**` | não — tsc, vitest, build |
| `diagnostico-zip.yml` | só manual | não — lê o zip da ANP e relata |
| `vendorizar.yml` | só manual | sim — gera `vendor/chart.umd.js` |

**Quando desconfiar da fonte, rode o `diagnostico-zip.yml` antes de mexer no
ETL.** Ele lista membros, cabeçalhos e faixa de meses sem tocar em nada, e tem
um passo final que falha se qualquer arquivo versionado mudou. Foi ele que
descobriu que o histórico da ANP tinha virado três membros.

## Arquivos gerados — nunca edite à mão

| | |
|---|---|
| `data.js` | carregador de 3 KB (já foi 13,9 MB de JSON) |
| `data/meta.json` | dimensões, marcas de qualidade, proveniência |
| `data/cubo.bin.gz` | 725 mil linhas, colunar, 2,1 MB |
| `data/cubo-mes-*.json` | marginais (mês × dimensão), 229 KB |
| `painel/` | bundle do Vite, commitado pelo `painel.yml` |
| `data/coleta.json` | estado da última rodada — **gravado inclusive quando ela falha** |

"Consertar" um valor no artefato é o erro mais caro que existe neste
repositório: o número volta errado na rodada seguinte e, no intervalo, ninguém
sabe que ele foi editado. Corrija o ETL e regere.

## Invariantes

1. **Quantidade é inteiro com `ESCALA = 10000`** (mil m³ com 4 casas). Ler sem
   dividir dá um número 10.000× maior, sem erro nenhum.
2. **O passo das linhas vem de `campos`, dentro do próprio arquivo**
   (`data_js.campos_de`). Arquivo sem a marca é o formato legado de 5 campos;
   assumir 6 soma as colunas erradas em silêncio.
3. **Mês em `parciais` sai de tudo**: média, acumulado, média móvel, variação
   a/a, ranking, HHI, manchete do e-mail. A referência pública é
   `ultimo_completo`.
4. **Fora de `cobertura.inicio_comparavel` a série não é comparável.** A fonte
   só traz diesel a partir de mar/2010, e diesel é metade do mercado. Somar
   2007-2009 com 2010+ mostra um mercado triplicando por artefato de cobertura.
5. **Nunca invente número.** Falta de dado é `n/d` ou o valor anterior
   preservado — nunca interpolação, projeção ou média "para preencher". Isso
   vale para o teor de anidro antes de out/2011, para a MM12 com menos de 12
   meses fechados e para qualquer célula vazia do cruzamento.
6. **Agregação existe só em Python.** O painel consome cubos e deriva
   indicadores de apresentação; reimplementar soma em TypeScript cria duas
   verdades que um dia divergem. **Este invariante vale para `web/`, e o
   `index.html` da raiz é a exceção que ainda não foi paga** — ver abaixo.
7. **Fusão de agente só pelo mapa versionado**, com motivo escrito
   (`scripts/aliases_agentes.json`). O HHI é quadrático na participação: um
   rótulo duplicado derruba o índice quase pela metade sem mudar um metro
   cúbico, e nenhuma trava de volume pega isso. Semelhança de nome **não** é
   evidência — ARAPETRO são duas pessoas jurídicas com a mesma marca.
8. **Escrita de artefato é atômica** (`tmp` + `os.replace`). Um runner
   interrompido no meio de um `write_text` deixa JSON inválido e, pior, a
   próxima rodada sem base de comparação.

## As nove travas

Em `update_dashboard.py`, `leitura.py`, `membros.py` e `cobertura.py`: encoding
detectado (não assumido), mojibake, cabeçalho conferido por nome, validação por
linha, mês da ponta não consolidado, regressão de meses/combinações/volume,
janela comparável por produto, rótulo do arquivo contra o conteúdo, e a
escolha de layout pelo número de colunas. Todas abortam **antes** de escrever.

Cada uma delas é levantada como `Trava(codigo, mensagem)`, e é esse `codigo`
que o e-mail de falha e o aviso do painel usam para **nomear** o que houve.
Antes de 12/2026 o e-mail era uma string fixa que listava as três travas de
integridade sem dizer qual disparou — ver "Estado da coleta" abaixo.

> **Trava que dispara é hipótese sobre a origem, não bug nosso.**
>
> Vá olhar o arquivo da ANP primeiro. **Não afrouxe limiar para a rotina
> passar.** O run #17 caiu em `achado 'MÃªs'` porque a ANP trocou o encoding
> para UTF-8; relaxar a conferência teria gravado `RaÃ­zen` ao lado de `Raízen`
> e destruído ranking e HHI em silêncio. Mudar um limiar exige, no PR: o trecho
> do arquivo da ANP que motivou, e um teste que falha antes e passa depois.
>
> O contrário também é verdade: o run #18 caiu por **falso positivo** meu —
> a trava de mojibake acusava qualquer `Ã`, que é letra legítima em
> `DISTRIBUIÇÃO` e `ATLÂNTICA`. Trava que acusa dado bom também é defeito.

## O que a ANP já fez, e o código já viu

- **trocou o encoding** do CSV sem avisar (run #17);
- **encurtou o arquivo** de 116 para 33 meses, movendo o resto para membros
  históricos do mesmo zip (run #19) — daí `membros.py`;
- **publica um arquivo cujo nome mente**: `Historico_2007_a_2017.csv` termina
  em 2016-12. Por isso 2017 é herdado do artefato anterior e **não é mais
  reproduzível a partir do zip de hoje**;
- **aceita o coletor identificado**: desde 02/01/2027 ele leva o nome do projeto, e
  o zip de 22 MB veio inteiro (diagnóstico #5). Se ela recusar, não imite navegador;
- **derruba a conexão** por minutos a fio (runs #24 e #25) — daí o orçamento de
  25 min no retry;
- **lista o mês corrente** assim que o primeiro agente declara: em 2026-09-05,
  agosto apareceu com 0,6% de um mês normal;
- **acrescentou cabeçalho ao membro histórico** 2007–2017, mantendo as mesmas
  11 colunas na mesma ordem (run #27, 05/12/2026). Até então o layout era
  escolhido por *tem cabeçalho?*, e o membro caiu no ramo do layout novo: a
  trava acusou "11 colunas, esperado >= 12" e segurou a rodada. A trava
  acertou; o critério é que estava errado. Hoje o layout é decidido pelo
  **número de colunas**, e quando o membro de 11 vem com cabeçalho os nomes
  são conferidos contra `membros.CABECALHO_11_ESPERADO`.

Nenhuma dessas foi anunciada. Assuma que a próxima também não será.

## 2017 chegou — e veio em litros

Em 05/11/2026 a ANP republicou o `Liquidos_Vendas_Historico_2007_a_2017.csv`
com **2017 incluído**: de 710.832 para 803.263 linhas, 132 meses, 2007-01 a
2017-12, sem buracos. Com os outros dois membros o zip cobre **238 meses
contínuos**. A lacuna interior que obrigava a herdar 2017 do artefato anterior
deixou de existir, e `herdados` voltou a ser vazio.

**As linhas de 2017 vêm em LITROS**, com ponto como separador de milhar,
enquanto todo o resto da série vem em mil m³. O fator foi **medido**, não
deduzido:

| | |
|---|---|
| soma de 2017 na fonte, lida como inteiro pt-BR | 115.953.619.100 |
| total de 2017 já publicado no `data.js` | 115.953,6 mil m³ |
| **razão** | **1.000.000,0** |

Um milhão, não mil. Como 1 mil m³ = 1.000 m³ = 1.000.000 L, a unidade é o
litro; se fosse m³ a razão seria 1.000 e o painel passaria a exibir 2017 mil
vezes maior que a série inteira. Os outros 19 anos dão razão 1,0. Depois da
correção, 2017 reconstruído da fonte deu **115.953,6211** contra **115.953,6**
herdado — 0,00% de diferença, o que também prova que são o mesmo dado.

`scripts/inspecionar_zip.py` imprime essa conferência ano a ano, contra o zip
real. É o jeito de refazer a medida quando a ANP mudar de novo.

**A conversão é por NOTAÇÃO do campo, nunca por ano** (ver
`update_dashboard.quantidade_em_mil_m3`):

| forma | onde aparece | significado |
|---|---|---|
| `1,981765` | 2007-2016, 2018-2026 | mil m³ |
| `5` (inteiro puro) | 2007-2016, ~200 por ano | mil m³ |
| `15.625` (um ponto) | 2017, 74.480 linhas | **litros** |
| `15.625.000` (dois ou mais) | 2017, 17.951 linhas | **litros** |

A separação é limpa: em 2017 todo campo tem ponto e nenhum tem vírgula; nos
outros anos nenhum campo tem ponto. Amarrar a regra ao ano 2017 quebraria na
primeira vez que a ANP republicasse 2018 do mesmo jeito.

**Por que isso quase virou número errado em silêncio.** Só os 17.951 campos
com dois pontos levantavam `ValueError`. Os outros 74.480 — os de um ponto —
eram **aceitos**: `float("15.625")` devolve 15,625 em vez de 15.625, um erro
de mil vezes sem exceção nenhuma. Quem tivesse afrouxado a tolerância de
descarte para "destravar a rotina" teria publicado 81% de 2017 errado. A trava
de layout é o que impediu isso; não a afrouxe.
## Estado da coleta: `data/coleta.json`

Toda rodada grava este arquivo, **inclusive quando falha**. Ele existe porque
entre 05/11 e 05/12 de 2026 a rotina caiu quatro vezes por duas causas
diferentes e nada no repositório registrava isso: o `data.js` ficava intacto,
o que está certo, e o painel seguia anunciando outubro como se fosse o mês
corrente, o que não está.

| campo | para quê |
|---|---|
| `estado` | `ok`, `degradado` ou `falha` |
| `nivel` | `ok`, `aviso` ou `erro` — é o que o workflow usa para decidir o e-mail |
| `codigo` | qual trava: `layout_csv`, `regressao_de_meses`, `mes_fechado_encolheu`, `mojibake`, `zip_reorganizado`, `endereco_recusado`, `fonte_indisponivel`, `erro_nao_classificado` (lista completa em `coleta.TITULOS`) |
| `detalhe` | a mensagem que a trava produziu, sem reescrita |
| `ultimo_sucesso` / `ultimo_mes_publicado` | de quando é o número que está na tela |
| `falhas_seguidas` | a contagem que faz o aviso virar erro |
| `data_js_tocado` | afirmação, não hipótese |

**A escada de severidade é assimétrica, de propósito.** Fonte indisponível
escala por insistência: a 1ª e a 2ª rodadas são `aviso` e o job termina
**verde**, da 3ª em diante é `erro`. Trava de integridade é `erro` na
primeira — esperar não conserta layout que mudou. Erro **não classificado**
também é erro na primeira: `coleta.CODIGOS_QUE_ESCALAM` é lista de inclusão
porque, na primeira versão, a regra "tudo que não é integridade escala" fazia
um bug novo terminar o job verde, tratado como oscilação de rede.

**Resposta ruim não é ausência de resposta.** Em `baixar`, zip que chegou sem
membro de vendas vira `zip_reorganizado` na hora, e HTTP 401, 403, 404 ou 410 em
todas as tentativas vira `endereco_recusado`. Até 01/2027 os dois saíam como
`fonte_indisponivel`: aviso verde por duas rodadas, ou seja, um mês calado.

Ao criar uma trava nova, levante `update_dashboard.Trava("codigo", msg)` e
acrescente o código em `coleta.TITULOS` e a ação correspondente em
`resumo_falha.ACOES`. Sem isso ela cai em `erro_nao_classificado`, que
funciona mas manda a pessoa ler o log.

## Painel

`web/src/` é plano de propósito, não tem camada de framework: `dados.ts`
(carga), `financeiro.ts` (série, MM12, a/a, HHI), `setor.ts` (ciclo Otto em
base energética, CR4), `cruzamento.ts` (cubo completo + CSV), `App.tsx` e dois
componentes sob demanda.

- **O boot carrega 229 KB de cubos marginais.** O cubo completo (2,1 MB) só
  entra quando o usuário pede cruzamento ou concentração por UF. Não mova isso
  para o caminho crítico.
- **Indicador financeiro nasce em `financeiro.ts` ou `setor.ts`, com teste.**
  Não calcule dentro do componente.
- **`web/src/artefato.test.ts` é o canário**: lê o `data/` versionado e
  reconcilia a soma do cubo completo, mês a mês, com os quatro marginais. É o
  que pega o Python que escreve e o TypeScript que lê discordando sobre largura
  de coluna, ordem de campo ou escala — divergência que passa nos dois lados
  isoladamente e só apareceria como número errado na tela.
- Toda leitura de concentração repete na tela que **agente regulado ≠ grupo
  econômico** (o HHI publicado é piso) e que a UF é a de **destino declarado**.

## O painel antigo (`index.html`)

São 1.087 linhas de JavaScript à mão, servidas na **raiz** do GitHub Pages; o
painel novo fica em `/painel/`. Os dois leem o mesmo `data/` — uma fonte, não
duas.

**Ele reimplementa a regra de mês não consolidado em JavaScript.** Hoje essa
regra existe em dois lugares, Python e JS, e é o tipo de duplicação que um dia
diverge em silêncio: o invariante 6 descreve para onde o repositório vai, não
onde ele está. Mudou a regra em `update_dashboard.py`? Confira o `index.html`
também, ou aposente-o.

Ele carrega o Chart.js de `vendor/chart.umd.js` e só então tenta o CDN — o
painel é aberto de dentro de rede corporativa, onde CDN costuma estar
bloqueado, e antes disso um CDN inacessível devolvia página em branco sem uma
linha de erro. Abrir o arquivo direto do disco não funciona: o navegador
bloqueia o `data.js` por `file://`, e a página diz isso em vez de ficar branca.

## Workflows

| arquivo | o que faz | quando roda | escreve no repo |
|---|---|---|---|
| `ci.yml` | lint e testes do ETL | push, pull request | não (`contents: read`) |
| `painel-ci.yml` | typecheck, testes e build do `web/` | push em `web/`, `data/` ou nele mesmo | não (`contents: read`) |
| `painel.yml` | constrói o Vite e publica em `painel/` | push em `web/`; manual | **sim** |
| `update-dashboard.yml` | baixa o zip da ANP, reconstrói o painel e commita | `0 12 5 * *`, `0 12 20 * *` e `0 12 28 * *` (09h BRT dos dias 5, 20 e 28); manual | **sim** |
| `diagnostico-zip.yml` | inspeciona o zip da ANP sem escrever nada | só `workflow_dispatch` | não (`contents: read`) |
| `vendorizar.yml` | fixa o Chart.js em `vendor/` | só `workflow_dispatch` | **sim** |
| `sincronizar-convencoes.yml` | traz o `CONVENCOES-COMUNS.md` canônico | `17 8 * * 1`; manual | **sim** (via PR) |

As três passadas mensais do `update-dashboard.yml` não são redundância, e a
escolha dos dias foi medida no histórico deste repositório: em 18/jul/2026 o
arquivo da ANP ainda não trazia junho, e em 30/jul/2026 junho já estava
completo. A ANP fecha o mês M na segunda metade de M+1, então a rodada do dia
20 adianta o mês quando a publicação sai cedo (dia 17 em dez/2026), a do dia 28
cobre o atraso, e a do dia 5 recolhe revisões.
É 28 e não 30 porque 29, 30 e 31 não existem em todo mês — cron nesses dias
não dispara em fevereiro.

O `update-dashboard.yml` tem `concurrency: update-dashboard`: cron e disparo
manual ao mesmo tempo commitariam um por cima do outro.

## Convenções

- **Comentário e identificador em português sem acento** (ASCII); **mensagem de
  erro e texto de tela com acento**. `cabecalho` na variável, "cabeçalho da ANP
  não confere" no `raise`.
- **Nome de teste descreve o comportamento, em português**:
  `test_mes_antigo_encolhendo_nao_sobrescreve`. O docstring diz **por que o
  teste existe**, de preferência citando o incidente.
- **Constante de regra de negócio em maiúscula, no topo do módulo, com o
  comentário do porquê daquele número** — `FATOR_PARCIAL = 0.60`,
  `QUEDA_MAX_MES_FECHADO = 0.10`, `MAX_MESES_HERDADOS = 12`, `ORCAMENTO`. Número
  mágico no meio da função é a forma mais fácil de um limiar virar folclore.
- Python **3.12** (o CI usa 3.12; `datetime.UTC` exige 3.11+). Ruff com
  `line-length 100` e `select = ["E", "F", "I", "UP", "B"]`, em `pyproject.toml`.

## Dependências

`npm ci`, nunca `npm install`: falha quando o lock e o `package.json`
discordam, em vez de consertar em silêncio e testar uma árvore que não é a
versionada. O dependabot vigia `pip`, `github-actions` e o `npm` de `/web`.

**Os cinco bumps de `/web` são um só.** `@vitejs/plugin-react@6` exige
`vite@^8` como peer: mesclar os PRs do Dependabot um a um (#42 vite, #43
typescript, #44 vitest, #45 @types/node, #46 plugin-react) quebra o grafo de
peers no meio do caminho. Eles entram juntos ou não entram.

**O que a migração para TypeScript 7 exige, medido e não suposto.** Com
`typescript@7.0.2` o `tsc -b` reprova o que hoje passa, em dois pontos — e
nenhum deles é código de negócio:

- `TS2591` nos imports `node:fs`, `node:path` e `node:url` de
  `src/artefato.test.ts`: o compilador deixa de assumir os tipos de Node sem
  que o `tsconfig.json` os declare;
- `TS2882` no `import './estilo.css'` de `src/main.tsx`: import de efeito
  colateral em CSS passa a precisar da declaração do cliente do Vite.

Os dois se resolvem com `types: ["node", "vite/client"]` no `tsconfig.json` e
um `src/vite-env.d.ts` com a referência do Vite — ambos já aplicados, e ambos
**inofensivos no toolchain atual** (conferido: com vite 6 e TS 5.7, typecheck,
40 testes e build seguem verdes).

**O `vite@8` troca o Rollup pelo Rolldown**, e o Rolldown falha ao resolver
`react-is` (peer transitivo do recharts) se a árvore estiver incompleta — foi
o que aconteceu ao instalar com `--legacy-peer-deps`. Com a árvore correta, o
build passa (416 módulos, 719 kB).

**Atenção ao npm do runner:** o `npm 10.9.9` que vem com o Node 22 **quebra**
ao resolver o grafo de peers do `vitest@5`
(`TypeError: Cannot read properties of null (reading 'edgesOut')`, no
arborist). O lock dos cinco bumps precisa ser gerado com npm 11+, senão o
`npm ci` do `painel-ci.yml` não tem o que instalar.

## Fluxo de trabalho

- **Mudança entra por pull request**, com CI verde (`ci.yml` roda pytest e
  ruff; `painel-ci.yml` roda tsc, vitest e build). Não commite direto na `main`.
- **Arquivos em `.github/workflows/` não podem ser escritos pelo GitHub App**
  usado aqui (falta o escopo `workflow`): edite pelo editor web do GitHub.
- Teste novo explica **por que existe**, de preferência citando o incidente que
  o motivou. A suíte deste repositório é um registro de falhas reais, não um
  exercício de cobertura.

## Convenções comuns a todos os pipelines

@CONVENCOES-COMUNS.md

Esse arquivo é uma cópia sincronizada de
https://github.com/jmagomez/convencoes-claude. Não edite a cópia daqui: a
próxima sincronização a sobrescreve sem avisar. Mude a fonte, e o workflow
"Sincronizar convenções" traz a mudança de volta.
