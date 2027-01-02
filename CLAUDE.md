# CLAUDE.md — cripto-quant-platform

Plataforma de **paper trading** de cripto: dinheiro fictício, preço real da Binance. Um worker
FastAPI varre o mercado 24/7, propõe trades, e um auto-trader opcional abre e fecha sozinho.
Projeto AI-first: o desenvolvimento é feito por sessões de agente, e este arquivo é o contrato
entre elas. Cada regra aqui nasceu de um erro real — as datas dizem quando doeu.

**➜ Para onde o projeto aponta: [`NORTE.md`](NORTE.md). Leia antes deste arquivo.** Este diz
*como* se trabalha aqui; o `NORTE.md` diz *para quê* — operar sozinho (day trade, swing e
carteira) e ser ferramenta de análise de mercado, com lucro como objetivo declarado. Se os dois
divergirem, o `NORTE.md` manda e este é que se conserta.

**O objetivo é lucro; a honestidade é como se chega nele.** O walk-forward + DSR já concluiu
que **não existe edge deployável no que está implementado**, e o M4 estendeu a conclusão às
quatro políticas de saída — inclusive à que o sistema executava ao vivo até 31/08 (`C
trailing` em % de preço: 5.342 trades OOS em 3 anos, Sharpe anualizado 0,645, **DSR = 0,060**,
`SEM EVIDÊNCIA DE EDGE`; ver `VEREDITO-M4.md` e `README.md`; o vivo roda trailing em R desde
então, `PLANO-V2` D-6). O auto-trader roda essa entrada ao vivo dentro de guardas, porque o
log de fill do post-only só existe assim (`PLANO-V2` D-2), com o perfil de risco que o dono
escolheu (`api.CONFIG_RACIONAL`, [F-20]) — e é ela que sai do ar quando entrar sinal com
evidência. **Não maquie o resultado ruim: não ajuste parâmetro até o backtest ficar
bonito.** O medido é o piso da busca, não a meta dela.

**Produção:** backend no contêiner `arthur` do dl380, usuário Linux `cripto`, desde 2026-11-02,
publicado por Tailscale Funnel (`arthur-dl380.taild8de53.ts.net`) · front no Vercel
(`cripto-quant-dashboard.vercel.app`) · banco SQLite `trading.db` **no dl380** — o local está vazio.
A VM Azure caiu com a assinatura (`SpendingLimitReached`) e guarda o histórico anterior a 02/11:
§5 e o `RUNBOOK-VM.md` descrevem essa VM, e o que mudou está no topo do runbook.
Como o sistema funciona por dentro, com `arquivo:linha`: **`ARQUITETURA.md`**.

---

## 0. O mapa e os comandos

Três eras, e a divisória decide qual arquivo você edita (`P2-16`). **raiz** (`*.py`) =
plataforma viva, o que roda na VM — e **não sai da raiz**, porque o `deploy/cripto-bot.service`
sobe `uvicorn api:app` com `WorkingDirectory` nela e o `deploy/atualizar.sh` compila `./*.py`
(glob de raiz, não recursivo). **`pesquisa/`** = a régua, pacote que roda por `-m` **da raiz**.
**`legado/`** = fases 1-2: nada ali é importado pela plataforma e **nada ali roda onde está**,
de propósito — não conserte esses imports (`legado/README.md`).

| Módulo | Papel |
|---|---|
| `api.py` | FastAPI (31 rotas) + worker em thread no `lifespan` + auth por middleware + catálogo do `POST /config` |
| `db.py` | SQLite: 7 tabelas, `CONFIG_PADRAO`, índices, retenção da equity, `metricas()` |
| `simulador.py` | abrir/fechar, P&L com taxa e funding, liquidação, trailing e **`guarda_risco()`** |
| `signal_engine.py` | varredura, portões de confirmação, dedupe/expiração, gestor de saída |
| `scoring.py` | pontuação de convicção — **compartilhada com a pesquisa: é a paridade**, não duplique |
| `indicadores.py` | EMA, ATR, ADX, RSI, Donchian, Bollinger — também compartilhado |
| `virada.py` | **[VIR]** radar de virada do diário: fase do fundo/topo e exaustão na mínima. **Leitura, não regra**: anota o sinal (`fase_d1`, `marcas_d1`) e serve o `GET /radar`; compartilhado com a pesquisa, como o `scoring.py` |
| `mercado.py` | book, fluxo taker, funding, sentimento (1 request por lista, cache de 5s por ativo) |
| `termometro.py` | **[MKT-1]** leitura de mercado da aba Mercado (`GET /mercado`): primária do BTC, quanto falta para o diário virar, sardinha × baleia (z do T9), funding de 30 dias, Fear & Greed, o 30m/1h pela conta do motor. **Leitura, não regra**: anota o sinal (`fg`, `primaria`, `funding30`, `z_sardinha`, `z_baleia`) |
| `autotrader.py` | modo automático (config `auto_trade`, desligado por padrão) |
| `simulador.executar` | **[EX-1] ponto único de entrada**: despacha por `exec_modo`. `abrir()` (mercado) segue intacto ao lado |
| `corretora.py` | **[LIVE-1]** adapter da Binance USDⓈ-M (demo e real): ids nossos, teto por ordem, `dry_run`, recusa chave que saca |
| `execucao.py` | **[LIVE-3]** a conta que opera em corretora: entrada com stop LÁ, reconciliação, pânico. No papel nenhuma linha roda |
| `chance.py` | **[PE-1]** motor de probabilidade: chance e valor esperado por sinal, um modelo por lado. Só papel (conta E); desligado por padrão |
| `parada.py` | **[PQ-1]** parada de queda: fecha tudo a X% do pico. Nasce desligada |
| `dca.py` | acumulação periódica, sem alavancagem, banca conceitualmente separada |
| `alertas.py` | Telegram **opcional**: sem token na config é no-op |
| `push.py` | notificação nativa no celular (Web Push, `[PUSH-1]`): sem `VAPID_*` no `.env` é no-op; envia em thread própria, nunca no caminho do dinheiro |
| `logbot.py` | `from logbot import log` → grava em **`plataforma.log`** (10 MB × 5, teto no código) |
| `pesquisa/validacao.py` | walk-forward + DSR + bootstrap — a régua que barra ideia ruim |

```bash
pip install -r requirements.txt && uvicorn api:app --port 8000  # local; painel em :8000
pip install -r requirements-dev.txt
python -m pytest                    # ~810 testes (3-5 min) — rode antes de mergear; o CI roda também
python -m pytest -m "not lento"     # laço rápido, sem a prova de 1 ano de curva de equity
python -m pesquisa.validacao        # a régua (da RAIZ; `python pesquisa/validacao.py` NÃO roda)
python -c "import api"              # smoke da plataforma
cripto-deploy                       # deploy na VM; rollback: bash deploy/atualizar.sh <sha>
```
Logs da VM: `journalctl -u cripto-bot -n 50 --no-pager`, por `az vm run-command` (§5).

## 1. Convenções que não se deduzem do código

- **Timestamps naive em hora de São Paulo** (`pd.Timestamp.now()`, sem fuso). Não converta, não
  "conserte" para UTC — o banco inteiro está assim e comparações mistas quebram em silêncio.
- **Config vive no banco** (`db.CONFIG_PADRAO` + tabela `config`), validada por catálogo no
  `POST /config` — `risco_por_trade`, `alavancagem_padrao`, `limite_perda_dia`, `auto_trade` e
  o resto. Código de plataforma lê do banco, **nunca constante literal no módulo**.
  O antigo `config.py` (dataclass) reivindicava o mesmo posto com valores diferentes; o `P2-16`
  o mandou para `legado/config.py` e tirou a reivindicação. **Não existe segunda fonte.**
- **Nunca `cp` do `trading.db` vivo** — o bot escreve a cada ciclo. Cópia íntegra é
  `sqlite3 trading.db ".backup '...'"`, sempre seguida de `PRAGMA integrity_check`.
- **Dinheiro é fictício, preço é real — e isso é o estágio, não o destino** (`NORTE.md`). Não
  relaxa nada: o histórico de pesquisa é perda real se corromper, e o painel é o mesmo que um
  dia encosta em dinheiro de verdade. Escreva cada guarda como se já encostasse.

## 2. Invariantes — nunca relaxar sem decisão humana registrada

Cards com a label `toca-risco` não fecham sem humano assinando; auditor automático roda os
portões e **para** (§9.8 do plano). O que está em produção hoje:

- **Trava diária** (sticky): compara o equity de agora com o do **início do dia** — não com o
  P&L realizado. Dia pode fechar com trades positivos e a trava disparada (22/08: +34,68
  realizados, trava por −80,34 de equity). Não solta no mesmo dia, solta na virada. Limpar
  `trava_dia_em` à mão = relaxar invariante. Com `trava_base=fechamento` (`[TB-1]`, nasce
  `abertura`) a base é o último equity de antes de hoje, se maior: só aperta.
- **Claim atômico do sinal** (`P1-6`): `UPDATE ... WHERE status='novo'` com rowcount na mesma
  transação do INSERT. Os tetos de risco e margem levantam **antes** do claim, de propósito —
  recusa por teto não pode consumir o sinal. Não inverta essa ordem.
- **Marcação por posição** (`P1-1`): o try/except do ciclo é **por posição**, nunca em volta do
  `for`. Em volta do `for` "funciona" e deixa toda posição após a primeira falha sem stop.
- **Parada de queda** (`[PQ-1]`, `parada.py`; chave `parada_queda`, nasce 0): é a única trava que
  FECHA posição. Em vigor, nada abre (nem à mão), e só solta com `python -m execucao parada LIBERAR`
  no servidor, que não religa o robô. Nenhuma rota HTTP a solta, nem o `/reset`. Não crie atalho.
- **Pânico mata a fonte primeiro** (`P1-7`): `/panico` grava `auto_trade=0` **antes** de fechar.
- **[EX-1] Execução post-only — três regras que não se afrouxam.** A feature nasce desligada
  (`exec_modo=mercado`); ligada, o sinal vira uma **ordem que descansa** em vez de posição.
  1. **Ordem pendente conta nos tetos** (`simulador._pendentes`), nos DOIS caminhos — inclusive
     ao abrir a mercado. Doze ordens que enchem no mesmo minuto são doze posições, e um teto que
     só olha o que já abriu autoriza a exposição que ele mesmo proíbe.
  2. **O sinal é reivindicado na CRIAÇÃO da ordem, não no preenchimento.** Sem isso o claim
     atômico do `P1-6` deixa de valer justamente onde passou a existir uma janela de espera.
  3. **Ordem que expira não devolve o sinal.** É a execução que o `[CX-1]` mediu; o `[CX-3]`
     mostrou que a alternativa — esperar e mandar a mercado — não vale nada (Sharpe 0,960 contra
     0,955 do taker de hoje), porque **o ganho é a taxa, não o preço**.

  E a taxa: **maker só na perna de ENTRADA**, gravada em `posicoes.taxa_entrada`. A saída é
  sempre `taxa_por_lado` (taker), porque stop e trailing são ordem a mercado por natureza
  (`[CX-4]`). Cobrar maker nos dois lados inventa lucro que não houve; cobrar a taxa de hoje
  sobre a entrada de ontem também.
- **[LIVE] Conta em corretora — quatro regras, e o papel não muda.** A config `corretora`
  nasce `papel`; `demo`/`binance` só na conta R (`CORRETORA_HABILITADA=1` no `ExecStart` dela).
  Desde o `[LIVE-14]` a R roda como `cripto-r`, com checkout e venv de root em `/opt/cripto-r` e
  estado (chave inclusive) em `/var/lib/cripto-r`: nada que ela executa ou lê é gravável pelo
  `cripto` das outras três. Não aponte a R para código, venv ou arquivo de `/home/cripto`. Ligar isso é do dono, pela escada do `RUNBOOK-VM.md` §0.1. Fora do papel (`ARQUITETURA.md` §12):
  1. **A corretora é a verdade, o banco é a cópia.** O ciclo começa por `execucao.reconciliar()`
     e sem reconciliação recente a conta não abre. O livro nunca fecha posição de corretora por
     preço: ele lança o negócio que a fechou.
  2. **Nunca posição sem stop NA corretora.** Stop novo entra antes de o antigo sair; se não
     entra, a posição é fechada. Não troque por "tenta de novo no próximo ciclo".
  3. **Toda ordem tem id nosso, com o prefixo do banco.** Rede falhou = buscar pelo id, nunca
     reenviar. Um id nunca é usado duas vezes. Só ordem com o nosso prefixo é cancelada como órfã.
  4. **A intenção é gravada antes da rede**: toda entrada nasce `pendente` em `ordens`.

  **Na conta R, em qualquer modo, a senha do painel só aperta.** Os limites do dinheiro
  (`api.LIMITES_DINHEIRO`: teto por ordem, banca, perda total, risco, exposição, alavancagem)
  não sobem por HTTP nem em papel ou demo (era o atalho: voltar a papel, subir, entrar de novo),
  o canal de alerta não muda por HTTP, e o envio de verdade (`corretora_dry_run=0`) não liga por
  HTTP: tudo isso é `deploy/r.sh config` no servidor, como `cripto-r`. Trocar de corretora exige `auto_trade=0`. Não abra exceção "só para o painel".

  `abrir()` e `colocar_ordem()` recusam nessa conta. `trava_total_em` e `corretora_ns` são
  estado, fora do catálogo de propósito. O `/reset` recusa nela. `corretora_dry_run` **não é
  modo seguro com posição aberta**: nele nada é enviado, nem fechamento, nem pânico (o `POST
  /config` recusa ligá-lo assim). Quantidade que sai de subtração passa por `execucao._lote`
  antes de virar ordem ou de ir para o livro. O DCA é simulação e não roda nessa conta
  (`dca._so_no_papel`). No painel, moeda e marca (vermelha no dinheiro real) saem do `config.corretora`
  do `/estado` (`APX.modo()`), nunca da aba: tela nova não escreve `R$` à mão, usa `fmt.brl`/`money` (HTML) ou `brlT`/`moneyT` (texto puro).
  Essa conta é LIDA em real com o dólar embaixo (`[BRL-1]`); banco, ordem e formulário seguem em USDT.
- **Sem `DASH_PASS` o backend recusa acesso externo, e não há bandeira para desligar isso.**
  Existiu uma (`PERMITIR_SEM_SENHA`) e foi ela que deixou `/reset`, `/panico`, `/config` e
  `/auto` abertos na internet: a guarda só protege se não houver como desligá-la.
- **O `web/` não carrega script de terceiro.** Chart.js e Lightweight-Charts estão
  **commitadas** em `web/vendor/`, carregadas por caminho relativo. A credencial do painel vive
  no `localStorage`, e script de CDN no mesmo documento a lê — não troque `vendor/` por CDN
  "para atualizar a versão". Confere em um segundo: `grep -rn "src=['\"]http" web/` é vazio.
  Única exceção, declarada no HTML: a stylesheet do Google Fonts, que não executa JS.
- **A franquia de saída da Azure é 15 GB/mês, e ela molda o `/estado`.** Com o painel em poll
  de 3s, o tamanho da resposta é decisão de arquitetura: a curva de equity sozinha era 72% do
  payload (51 KB de 71 KB) antes do `_amostrar` (`api.py:539-541`). Quem engorda o `/estado`
  gasta franquia continuamente — pague com amostragem, ou com outra rota.

Apertar guarda pode. Afrouxar, só o dono.

## 3. Git e commits

- **Identidade:** `ar1hu207 <88159256+ar1hu207@users.noreply.github.com>` (já no `.git/config`,
  vale nas worktrees). O e-mail pessoal sobe mas fica `NAO ATRIBUIDO`, e há **duas** contas gh
  nesta máquina — o noreply acima é só da `ar1hu207`.
- **A mensagem de commit registra o raciocínio:** a causa (não o sintoma), por que a correção
  ataca a causa, e **como seria a versão-sintoma que você não fez**. É o que permite auditar por
  diff em vez de acreditar em relato. Commit sem isso é reprovado (§9.5).
- **Um commit por card**, diff estreito: não reformate nem "aproveite para arrumar" o que está
  perto — cada linha a mais é conflito que outro resolve sem saber sua intenção.
- ⚠️ **A `main` local fica velha** (27 commits atrás em 22/08) e push de worktree nunca a
  adianta. Antes de criar worktree: `git fetch origin main:main`, e
  `rev-list --count main..origin/main` = 0.

## 4. Trello (quadro "Trading Bot")

- **Chave canônica de um card é o shortLink** (`trello.com/c/XXXX`), **nunca** o `[P2-n]` do
  título: a numeração colidiu duas vezes num só dia (21-22/08), o shortLink não muda. Fluxo novo
  nasce com prefixo próprio (quant = `Q-`); `P2-` é sequência compartilhada e duas sessões
  numerando em paralelo colidem sempre. **Worker não cria, não renumera, não renomeia card**:
  pede, e a matriz cria — alocação de número tem um escritor só (§9.6b).
- Listas = **estado** (Triagem → Priorizado → Fazendo → Validando → Feito → Bloqueado); marcos =
  **labels**. Worker move Triagem→Fazendo (é o lock); **só o auditor tira de Fazendo**, inclusive
  para devolver (§9.6).
- Card fechado = commit + critério de aceite **rodado, com a saída colada** no card. Efeito
  observável em produção passa por 🔍 Validando antes de ✅ Feito.

## 5. Produção: deploy, acesso e backup

Versão completa: `RUNBOOK-VM.md`. Topologia e o porquê: `ARQUITETURA.md` §8.

- **A VM É repositório git desde 2026-08-22** (`P2-3`), por deploy key SSH read-only. O
  repositório é **público**: a chave não protege leitura, protege o *push* (`RUNBOOK-VM.md` §5.0).
  Deploy é `cripto-deploy`, que aborta em cada portão (árvore suja, backup falho, `py_compile`)
  e **não religa o `auto_trade`** — religar sozinho seria o script decidindo por você que está
  tudo bem. `/health` devolve o commit rodando; rollback é `bash deploy/atualizar.sh <sha>`.
  **Commit na `main` ainda não significa código rodando**: o deploy é ato deliberado.
- **Nunca deploye copiando arquivo de uma árvore Windows.** Foi assim no M1 e os quatro `.py`
  chegaram em CRLF: rodam igual, mas o md5 deixa de bater justamente nos arquivos que o deploy
  toca (o `.gitattributes` normaliza em checkout, não em `tar`). O caminho é `git checkout`.
- **SSH está fechado** desde 2026-09-24: a regra `ssh` do NSG ficou em `Deny` (o IP que ela
  liberava não era mais o do dono). Não reabra (§8) — use `az vm run-command invoke ...
  --scripts @arquivo.sh`. Três armadilhas:
  aspas aninhadas em script inline quebram no meio (**sempre `@arquivo`**); a saída trunca em
  4.095 chars; uma execução por vez (`Conflict` se sobrepor).
- **Backup diário**: cron 03:17 → Azure Blob, de **dentro para fora**. O SAS em
  `/etc/cripto-bot-backup.sas` é write-only e **expira em 2027-08-22** — rotacione antes.
- **Front publica sozinho**: merge na `main` → Vercel. Para `web/`, o merge **é** a publicação.

## 6. Trabalho paralelo entre sessões

Regras completas em `PLANO-EXECUCAO-2026-08-20.md` (§3, §4, §9) e `ORQUESTRACAO-ORCA.md`:

- **A unidade de despacho é o território de arquivo, não o card** — `api.py` é citado por 10
  cards; um agente por card seria colisão garantida. Worktree por território, base `origin/main`
  explícita, SHA no card; nunca branche do HEAD do checkout compartilhado.
- **Matriz despacha e integra; worker coda e para.** Worker não faz push, não mergeia, não toca
  no Trello, não acessa a VM. O briefing **transcreve** o plano, nunca acrescenta — território
  que só existe no briefing é inauditável (§9.2).
- **Paralelismo é dentro do marco, nunca entre marcos** (§9.2). E território particiona
  *arquivo*: esquema de banco, numeração e produção seguem compartilhados — serialize (§9.2b).
- **Colheita é git, não relato:** `git diff --name-only <SHA-base>...<branch>` cruzado com a
  lista de territórios **do plano** (§4 dele, não desta página). Arquivo fora do território
  reprova mesmo com código bom.
- **Antes de mergear, `python -m pytest`** (§0). Ela exige que o repositório seja um **checkout
  git** (a prova do `/health` roda `git rev-parse`) — audite com `git worktree add --detach`,
  nunca com cópia. E `prova_m1.py`, `test_sim.py` e `test_auth.py` **não saem da raiz**: é por
  caminho que a suíte os chama.
- **`xfail(strict=True)` aqui é card em aberto, não teste quebrado** (hoje:
  `tests/test_metricas.py`, defeito latente do `P2-36`). Quando o card fechar ele vira XPASS e
  **quebra a suíte** de propósito, obrigando a promover o teste. Não o "limpe" — vá ao card.

## 7. Verificação: o padrão desta casa

"Validado" sem comando rodado não conta. O que fecha card é **saída literal colada**. Não
confie em relato de agente (nem no seu de ontem): leia o diff, rode o comando, confira o hash.
Exemplos do padrão: front verificado por hash do HTML em produção vs `main`; backup por sha256
VM vs local; deploy por md5 antes/depois + journal + equity nova.

## 8. Fronteiras do classificador de permissões — não insista

Bloqueado por design, e pedir ao dono é o caminho: editar `settings.json` de permissões ·
alterar regra de NSG · `az role assignment create` (a assinatura Students recusa mesmo Owner) ·
lançar `nohup claude -p` sem regra de allow. Todas são a mesma família: **agente ampliando o
próprio alcance**. Uma sessão queimou seis tentativas nisso em 22/08; vá direto à alternativa.

## 9. Mapa de documentos

| Doc | Para quê |
|---|---|
| `ARQUITETURA.md` | **como funciona por dentro**: fluxo do worker, esquema, topologia, decisões com o porquê |
| `README.md` | o que o projeto é, o veredito de pesquisa, rodar/testar/validar |
| `PLANO-EXECUCAO-2026-08-20.md` | **o plano vivo**: marcos, territórios, ondas, portões (§9) |
| `ORQUESTRACAO-ORCA.md` | despachar sessões (Orca + fallback manual) e operar o Trello pela API |
| `RUNBOOK-VM.md` | **operar a VM**: acesso, transferências, deploy, backup, diagnóstico (§5 completo) |
| `deploy/cripto-bot-r.service` · `deploy/panico.sh` | **a conta R** (a que opera em corretora): instalação, a ordem de ligar, pânico sem painel |
| `legado/README.md` · `pesquisa/__init__.py` | o que cada território é, e por que ele é assim |
| `DESIGN.md` | direção visual do front: Apollux, direção Pulse, 12 paletas (o CMC night de antes vive no histórico do git: o `web/classico.html` saiu em 2026-11-28) |
| `STATUS-SISTEMA-*.md`, `INVESTIGACAO-*.md`, `AUDITORIA-*.md`, `PLANO-SPRINTS.md`, `PLANO-DEV-*.md` | **histórico datado**: origem dos cards e a fase de construção. É aqui que mora o que não é regra |
| `DEPLOY-AZURE.md` | roteiro de provisionamento (⚠️ descreve SSH; ver §5 acima) |
