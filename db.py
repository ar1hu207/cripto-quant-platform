"""
Sprint 0 - Camada de banco de dados (SQLite). Cria o esquema e helpers basicos.
Tabelas: sinais, posicoes, trades, equity, config, banca.
"""
import math
import os
import re
import sqlite3
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta

# caminho do banco: env DB_PATH (ex.: volume /data/trading.db no Railway) ou local
DB = os.environ.get("DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "trading.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sinais(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ativo TEXT, tf TEXT, tipo TEXT, direcao TEXT,
  conviccao REAL, motivos TEXT, preco REAL, stop_sugerido REAL,
  status TEXT DEFAULT 'novo',        -- novo|proposto|confirmado|pulado|rejeitado_fluxo
  -- [Q-4] validacao prospectiva do portao de fluxo. 'rejeitado_fluxo' NAO e fila: nenhuma
  -- consulta da fila/auto-trader o enxerga (todas filtram status='novo'). vela_ms e o instante
  -- EXATO em que o preco do sinal foi impresso (fechamento do candle usado) - e a ancora do
  -- contrafactual; sem ele o desfecho comecaria de um preco de ate 1 TF atras.
  vela_ms INTEGER, fluxo_comprador REAL, rejeicao TEXT,
  desfecho TEXT, desfecho_ts TEXT,   -- alvo|stop|aberto (24h sem tocar nenhum dos dois)
  preco_1h REAL, preco_4h REAL, preco_24h REAL,
  -- [CD-1] O estado do DIARIO do ativo no instante do sinal: RSI de 14 dias e retorno dos
  -- ultimos 7 dias fechados, em %. E anotacao -- nenhuma regra le estas colunas. Servem para
  -- cruzar depois com `desfecho` e com `trades` e responder, no registro ao vivo, se "esticado
  -- no diario" separa sinal bom de ruim. NULL = nao medido (rede, ou sinal anterior a coluna).
  rsi_d1 REAL, ret7_d1 REAL,
  -- [EST-2] Retorno do ULTIMO dia fechado (ontem, dia UTC), em %. NULL = nao medido.
  ret1_d1 REAL,
  -- [AG-1] Agitacao do ativo contra o normal DELE: distancia do stop deste sinal (3xATR/preco)
  -- dividida pela mediana da mesma distancia nos ate 200 sinais anteriores do mesmo
  -- ativo+tf+tipo (`signal_engine._agitacao`). 1,0 = normal; 1,5 = ATR 50% acima do normal.
  -- NULL = menos de 30 sinais anteriores (nao ha normal), ou sinal anterior a coluna. So a
  -- chave `auto_agitacao_corte` le esta coluna, e ela nasce desligada.
  atr_rel REAL,
  -- [SR-3] Distancia, em R do sinal, ao nivel INTACTO do 4h mais proximo a frente (resistencia
  -- acima do LONG, suporte abaixo do SHORT; `alvos.parede_r`). 99 = nenhum nivel intacto nos
  -- ultimos 50 dias. NULL = nao medido. Anotacao: nenhuma regra le esta coluna (T58, 19/11).
  parede_4h REAL,
  -- [DV-1] Percentil do DVOL (volatilidade implicita do BTC, Deribit) de ONTEM contra os 180
  -- dias anteriores (`dvol.contexto`), 0..1. O mesmo para todos os sinais do dia: e leitura do
  -- mercado, nao do ativo. NULL = Deribit fora do ar, ou sinal anterior a coluna. So a chave
  -- `auto_dvol_corte` le esta coluna, e ela nasce desligada.
  dvol_pct REAL,
  -- [VR-1] Volume da ultima hora (12 velas de 5m FECHADAS, spot) dividido pela mediana do volume
  -- horario dos 30 dias anteriores (`signal_engine.volume_relativo`): o C4 do T72/T73. 1,0 =
  -- hora normal; 10 = dez vezes o normal. NULL = nao medido. Anotacao: nenhuma regra le esta
  -- coluna. Existe para julgar ao vivo se vender em hora de volume explosivo depois de queda
  -- forte (sinais.ret1_d1) segue perdendo, como no historico.
  vol_rel REAL,
  -- [NT-1] Nota do modelo M2 do T25 (`nota.py`), 0..1: ranking de quem vai a +2R antes de -1R
  -- em 48h, calculado do PERP. So sinal de tendencia em 15m/30m/1h com conviccao >= 60 (o
  -- universo do treino). NULL = fora desse universo, ou a conta falhou. So a chave
  -- `auto_nota_modo` le esta coluna, e ela nasce desligada.
  nota REAL,
  -- [VIR-B] Em que ponto da virada o DIARIO do ativo esta no instante do sinal (`virada.fases`):
  -- queda | repique | fundo_mais_alto | rompeu com o diario em regime de baixa, e alta | recuo |
  -- topo_mais_baixo | perdeu em regime de alta. `marcas_d1` so existe com tentativa de fundo viva
  -- (repique, fundo_mais_alto, rompeu): as marcas de exaustao da minima dela, uma letra cada
  -- (V climax de volume, S varredura, D divergencia de RSI, T contagem de 9); '' = tentativa sem
  -- marca nenhuma, que e leitura e nao ausencia; duas letras ou mais = "forte". NULL = sem
  -- tentativa viva, nao medido, ou sinal anterior a coluna. Anotacao: nenhuma regra le estas
  -- colunas. Existem para julgar ao vivo se a venda com tentativa forte viva segue perdendo.
  fase_d1 TEXT, marcas_d1 TEXT,
  -- [MKT-1] A leitura de mercado no instante do sinal (`termometro.py`), a mesma da aba Mercado:
  -- `fg` Fear & Greed (0-100); `primaria` a tendencia primaria do BTC (alta | baixa | mista, media
  -- de 200 dias e inclinacao de 20); `funding30` funding medio POR DIA dos ultimos 30 dias do
  -- ativo, em %; `z_sardinha` z de 30 dias do long/short das CONTAS na hora antes do fechamento da
  -- vela (o F1 do T9); `z_baleia` o mesmo para as posicoes dos maiores menos a sardinha. NULL = nao
  -- medido. Anotacao: nenhuma regra le estas colunas. Existem para julgar ao vivo se alguma delas
  -- separa o sinal que paga, porque o historico de quase todas ja foi gasto.
  fg INTEGER, primaria TEXT, funding30 REAL, z_sardinha REAL, z_baleia REAL);

CREATE TABLE IF NOT EXISTS posicoes(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ativo TEXT, direcao TEXT, entrada REAL,
  valor_reais REAL, alavancagem REAL, stop REAL, preco_atual REAL, pnl REAL,
  aberto_em TEXT, status TEXT DEFAULT 'aberta', conviccao REAL, sinal_id INTEGER,
  -- [EX-1] Taxa que ESTA posicao pagou para ENTRAR, por lado. NULL = entrou a mercado e paga
  -- `taxa_por_lado` como sempre. Fica na POSICAO e nao na config porque as duas convivem: com
  -- `exec_modo=post_only` as ordens novas entram como maker enquanto posicoes antigas, abertas
  -- a mercado, ainda estao vivas. Cobrar a taxa de hoje sobre a entrada de ontem inventaria
  -- lucro que nao houve.
  taxa_entrada REAL,
  -- [F-1][N-13] As DUAS ancoras imutaveis da abertura. Existem porque `stop` NAO e imutavel:
  -- o trailing o reescreve a cada ciclo e o persiste (`simulador._marcar_uma`). Toda pergunta
  -- da forma "quanto eu arrisquei ao ENTRAR" respondida a partir de `stop` responde outra
  -- coisa -- "onde o stop estava agora" -- e o erro tem sinal fixo em cada trade, so que nao
  -- o MESMO sinal em todos: o trailing primeiro aproxima o stop da entrada (denominador menor,
  -- R-multiplo inflado) e depois o leva alem dela (denominador maior, R-multiplo deflacionado,
  -- ate o cap da margem -- e dali vem o maximo de R$177,55 medido em producao).
  --   `stop_abertura`  = o preco do stop no instante da abertura. E a GEOMETRIA: 1R em preco
  --                      e `abs(entrada - stop_abertura)`, e e dele que o trailing em R vive.
  --   `risco_abertura` = o risco-ate-o-stop em R$ no instante da abertura, ja capado pela
  --                      margem. E o DINHEIRO: e o denominador do R-multiplo.
  -- Sao duas colunas e nao uma porque respondem a duas perguntas, e as duas sao gravadas de
  -- uma vez so na abertura -- nenhuma das duas e recalculada depois de campo que se move.
  -- NULL = posicao aberta antes destas colunas existirem. NULL e ausencia de medicao, nao
  -- zero: quem le tem de distinguir os dois ([P2-10], [P2-36]).
  stop_abertura REAL, risco_abertura REAL);

-- [EX-1] Ordens post-only pendentes: o sinal vira uma ordem que DESCANSA no livro e so vira
-- posicao se o preco vier ate ela. Se nao vier ate `expira_em`, a ordem morre e o sinal MORRE
-- COM ELA -- nao vira ordem a mercado. Essa escolha nao e estilo: e a que o [CX-1] mediu, e o
-- [CX-3] mostrou que a alternativa (esperar e mandar a mercado) nao vale nada -- Sharpe 0,960
-- contra 0,955 do taker de hoje.
CREATE TABLE IF NOT EXISTS ordens(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sinal_id INTEGER, ativo TEXT, direcao TEXT,
  preco_ref REAL,        -- preco ao vivo no instante em que a ordem foi colocada (auditoria do offset)
  preco_limite REAL,     -- onde a ordem descansa
  valor_reais REAL, alavancagem REAL, stop REAL, conviccao REAL,
  criada_em TEXT, expira_em TEXT,
  status TEXT DEFAULT 'pendente',   -- pendente|preenchida|expirada|cancelada
  posicao_id INTEGER, resolvida_em TEXT, motivo TEXT);

CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, sinal_id INTEGER, ativo TEXT, direcao TEXT,
  entrada REAL, saida REAL, valor_reais REAL, alavancagem REAL, ret_pct REAL,
  pnl_reais REAL, taxa REAL, motivo_saida TEXT, aberto_em TEXT, fechado_em TEXT, conviccao REAL);

CREATE TABLE IF NOT EXISTS equity(ts TEXT, banca REAL, equity_total REAL);

CREATE TABLE IF NOT EXISTS config(chave TEXT PRIMARY KEY, valor TEXT);

-- [F-15][N-26] Auditoria de config. A pergunta que nasceu sem resposta na analise de
-- 2026-08-28 foi literal: "quando o `auto_trade` foi religado?". A tabela `config` guarda o
-- valor de AGORA e nada mais -- um UPSERT apaga o anterior sem deixar marca --, entao a
-- resposta nao estava dificil de achar: ela nao existia.
--
-- 🔴 E CONTINUA NAO EXISTINDO PARA O PASSADO, e isso nao se conserta aqui. Esta tabela vale
-- DAQUI PRA FRENTE. Nao ha de onde reconstruir o historico: nem o `plataforma.log` (10 MB x 5,
-- ja rotacionado) nem o banco guardam o valor antigo. Preencher a tabela com uma linha
-- inventada para a mudanca do `auto_trade` daria uma resposta -- e seria pior que a ausencia,
-- porque um registro vazio que PARECE completo transforma "nao sei" em "sei errado". O
-- `GET /config/auditoria` diz isso no proprio corpo da resposta, e nao so aqui.
--
-- `valor_antigo` NULL = a chave nao existia antes (primeira gravacao). NULL e ausencia, nao
-- string vazia: `trava_dia_em` VALE "" quando a trava esta solta, e os dois casos precisam
-- ser distinguiveis ([P2-10], [P2-36]).
--
-- So entra linha quando o valor MUDA de fato -- ver `_auditar_config`. Gravar tambem a
-- regravacao identica encheria a tabela do ruido do worker e enterraria a mudanca real no
-- meio dele, que e a unica coisa que esta tabela existe para achar.
CREATE TABLE IF NOT EXISTS config_auditoria(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT,               -- naive, hora de Sao Paulo (CLAUDE.md §1)
  chave TEXT,
  valor_antigo TEXT,     -- NULL = a chave nao existia
  valor_novo TEXT,
  origem TEXT);          -- quem gravou: rota, ou `modulo.py:linha` de quem chamou

CREATE TABLE IF NOT EXISTS banca(id INTEGER PRIMARY KEY, nome TEXT, inicial REAL, atual REAL);

CREATE TABLE IF NOT EXISTS dca(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ativo TEXT, valor_aporte REAL, freq_dias REAL,
  unidades REAL DEFAULT 0, total_investido REAL DEFAULT 0, n_aportes INTEGER DEFAULT 0,
  ultimo_aporte TEXT, criado_em TEXT, status TEXT DEFAULT 'ativo');  -- acumulacao DCA (sem alavancagem)

-- [PUSH-1] Aparelhos inscritos para notificacao nativa (push.py). `endpoint` e o endereco que o
-- servico de push do aparelho deu (Apple/Google); p256dh e auth sao as chaves PUBLICAS com que se
-- cifra para ele. Nada aqui decifra mensagem nem da acesso ao painel: vazar esta tabela permite
-- no maximo mandar aviso falso para o aparelho, e so com a chave VAPID, que mora no .env.
CREATE TABLE IF NOT EXISTS push_inscricoes(
  endpoint TEXT PRIMARY KEY,
  p256dh TEXT NOT NULL,
  auth TEXT NOT NULL,
  ua TEXT,
  criado_em TEXT,        -- naive, hora de Sao Paulo (CLAUDE.md §1)
  ultimo_ok TEXT,
  falhas INTEGER DEFAULT 0);

-- [LIVE-2] Execucoes REAIS, como a corretora as lancou: uma linha por negocio (um envio pode
-- encher em varios). E a auditoria do que o livro afirma -- preco, taxa e lado de cada entrada
-- e de cada saida -- e a fonte do relatorio fiscal. So a conta com `corretora` != papel grava
-- aqui; no papel a tabela fica vazia. `id` e o id do negocio NA corretora, prefixado pelo
-- ambiente (`demo:123`), porque o demo e o real numeram por conta propria e um nao pode
-- esconder o outro. `posicao_id` NULL = negocio que o livro nao soube atribuir (posicao
-- adotada, fechamento feito pelo aplicativo).
CREATE TABLE IF NOT EXISTS fills(
  id TEXT PRIMARY KEY,
  corretora TEXT,        -- demo | binance
  ordem_id TEXT,         -- id da ordem na corretora
  ativo TEXT, lado TEXT, -- buy | sell
  qty REAL, preco REAL,
  taxa REAL, taxa_moeda TEXT,
  maker INTEGER,         -- 1 = descansou no livro (taxa de maker)
  pnl_realizado REAL,    -- o bruto que a corretora lancou no negocio (sem taxa)
  ts TEXT,               -- naive, hora de Sao Paulo (CLAUDE.md §1)
  posicao_id INTEGER,
  papel TEXT);           -- entrada | saida

-- [DX-1] Liquidacoes da Binance USDS-M, coletadas ao vivo (`liquidacoes.py`): a Binance nao
-- serve historico delas. Blocos de 5 min por simbolo e lado da POSICAO liquidada ('long' =
-- ordem forcada de venda). Subestima o volume (a Binance manda no maximo 1 evento por simbolo
-- por segundo): e medidor de intensidade. Sem poda: o que sair daqui nao se recupera.
CREATE TABLE IF NOT EXISTS liquidacoes(
  bloco_ms INTEGER, simbolo TEXT, lado TEXT, usd REAL, n INTEGER,
  PRIMARY KEY(bloco_ms, simbolo, lado));

-- [PQ-1] O maior patrimonio visto pela parada de queda. Tabela e nao config: o pico sobe muitas
-- vezes por dia, e cada subida viraria uma linha na `config_auditoria`. `desde` = a partir de
-- quando esse pico foi medido; `liberada_em` = o ultimo `parada LIBERAR`.
CREATE TABLE IF NOT EXISTS parada_pico(id INTEGER PRIMARY KEY, pico REAL, desde TEXT, liberada_em TEXT);

-- [SC-1] Cada disparo da saida por cascata contra (`cascata.py`), no modo `ativo` (a posicao foi
-- fechada) ou `sombra` (so a primeira leitura que disparou, sem tocar na posicao). E o registro
-- que mede a regra depois: o preco do disparo contra onde o stop fixo teria fechado.
CREATE TABLE IF NOT EXISTS saidas_cascata(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, pos_id INTEGER, ativo TEXT, direcao TEXT,
  modo TEXT, versao TEXT, preco REAL, r_atual REAL, mov_r REAL, liq_nosso REAL, liq_outro REAL,
  qvol REAL, oi_pct REAL, motivo TEXT);
"""

# Fonte UNICA da verdade dos parametros do sistema. [P2-16]
#
# Nao e enfeite: ate 2026-08-22 o repositorio tinha DOIS arquivos reivindicando esta frase.
# O outro era o `config.py` da raiz (dataclass do trilho legado das fases 1-2), e os valores
# discordavam -- risco por trade 3% aqui contra 0,5% la, alavancagem 10x aqui contra 1x la.
# Uma sessao de agente sem memoria do projeto tinha chance concreta de editar o errado. O
# [P2-16] mandou aquele arquivo para `legado/config.py` e tirou a frase de la; a partir daqui
# ela existe num lugar so, este.
#
# O que "fonte unica" significa na pratica: este dicionario e o DEFAULT, e o valor vigente
# mora na tabela `config` do banco (`get_config`/`set_config`), alterado pelo `POST /config`,
# que valida chave e faixa por catalogo antes de gravar [P1-8]. Codigo de plataforma le
# config do banco -- nunca constante literal espalhada pelo modulo.
CONFIG_PADRAO = {
    "risco_por_trade": "0.03",          # [Q-3] DIVERGE da base (0,5-2%) — racional em PERFIS_RISCO
    "alavancagem_padrao": "10",         # [Q-3] DIVERGE da base (≤2x) — racional em PERFIS_RISCO
    "timeframe": "15m",                        # TF primário (gráfico + gestor de saída)
    "timeframes": "5m,15m,1h",                 # TFs que o scanner varre (alargamento)
    "ativos": ("BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT,ADA/USDT,DOGE/USDT,AVAX/USDT,"
               "LINK/USDT,LTC/USDT,DOT/USDT,TRX/USDT,ATOM/USDT,NEAR/USDT,UNI/USDT,AAVE/USDT,"
               "APT/USDT,ARB/USDT,OP/USDT,INJ/USDT,FIL/USDT,SUI/USDT,ETC/USDT,BCH/USDT"),
    "limite_perda_dia": "0.05",
    # [TB-1] De onde a trava diaria conta: `abertura` = a primeira leitura do dia; `fechamento` = o
    # ultimo patrimonio gravado antes de hoje, se for maior que ela.
    "trava_base": "abertura",
    "taxa_por_lado": "0.0005",       # TAKER, o que se paga hoje entrando e saindo a mercado
    # [EX-1] Execucao post-only. `exec_modo` nasce em "mercado" -- o comportamento de hoje, byte
    # por byte -- porque ligar execucao nova sozinha e mudar como o dinheiro entra sem ninguem
    # pedir. Ver VEREDITO-CX1/CX3/CX4 para o que cada numero destes vale medido.
    "exec_modo": "mercado",          # "mercado" (hoje) | "post_only" (ordem limite que descansa)
    "taxa_maker": "0.0002",          # taxa de MAKER por lado, cobrada so na perna de ENTRADA
    "exec_maker_off": "0.0010",      # quao abaixo do preco a ordem descansa (0,10%); [CX-1]: 0,05%-0,20% deu igual
    "exec_ordem_ttl_s": "3600",      # quanto tempo a ordem espera antes de expirar (1h = o candle que o [CX-1] mediu)
    "min_conviccao": "55",     # convicção mínima (confluência geral) — era 20-35, ruído
    "adx_min": "25",           # exige TENDÊNCIA (ADX) — não opera mercado choppy
    "min_fatores": "3",        # exige >=3 confirmações (ADX/rompimento/RSI/volume)
    "exigir_fluxo": "1",       # exige order flow (taker) concordando (só tendência)
    "adx_max_rev": "22",       # ADX MÁXIMO pra reversão (só opera mercado lateral)
    "reversao_ativa": "0",     # reversão DESLIGADA ao vivo (não validou no backtest)
    "risco_aberto_max": "0.10",  # teto da soma do risco-até-o-stop das posições abertas (fração da banca; <=0 = sem teto)
                                 # [Q-3] É ESTE que manda sobre `auto_max_posicoes` — ver PERFIS_RISCO
    "exposicao_max": "0.5",      # teto da MARGEM total aberta (soma de valor_reais) como fração da banca (<=0 = sem teto)
    "trava_dia_em": "",          # data em que a trava diária acionou (sticky: não destrava no mesmo dia)
    "alvo_roe": "5",           # ROE% que conta como "bom lucro" pro gestor de saída
    "auto_trade": "0",            # AUTO-TRADER: 1=liga o bot que abre/fecha sozinho (experimento)
    "auto_conviccao_min": "60",   # convicção mínima pro bot operar (mais exigente que a fila manual)
    "auto_max_posicoes": "5",     # máx. de posições abertas simultâneas pelo bot
    "auto_max_valor_frac": "0.25",  # teto do tamanho de UM trade (fração da banca)
    "auto_fechar_saida": "1",     # bot fecha sozinho em reversão com lucro (gestor de saída)
    "auto_freshness_min": "12",   # só opera sinais com até N minutos (price/stop envelhecem)
    "auto_cooldown_min": "30",    # após fechar um ativo, não reabre por N minutos (evita churn)
    # [RAJ-1] Teto de RAJADA: no máximo N entradas do MESMO lado dentro da janela. Nasce
    # desligado (0) e NÃO foi medido: é hipótese tirada de 17/11 (quatro SHORTs em 14 minutos na
    # mínima da manhã, três stops, trava do dia antes das 9h). Não é o teto por direção que o
    # T12 reprovou -- aquele conta posição aberta, este conta ritmo de entrada. Ver
    # `autotrader.auto_executar`. Ligar é decisão do dono, e o lugar é uma conta de teste.
    "auto_rajada_max": "0",          # 0 = desligado | N = máx. de entradas por lado na janela
    "auto_rajada_janela_min": "30",  # a janela, em minutos (> auto_freshness_min, de propósito)
    # [AG-2] Tamanho menor no ativo AGITADO acima do normal dele. Nasce desligado (corte 0).
    # Ligado, o sinal de tendência com `sinais.atr_rel` >= corte abre com `risco_por_trade` x
    # `auto_agitacao_frac`; o resto do trade (stop, alavancagem, tetos) não muda. Medido em
    # 18/11 nos trades da regra de produção: o terço mais agitado rendeu −0,14R por trade em
    # 2023-26 e −0,11R em 2020-22, contra +0,23R e +0,06R do terço calmo; o corte desse terço
    # foi 1,18. Ressalvas no racional do `GET /catalogo`: 2026 inverteu, e é a mesma família do
    # medidor M1. Só reduz -- a fração não passa de 1. Ligar é decisão do dono.
    "auto_agitacao_corte": "0",      # 0 = desligado | 1.18 = o corte medido (terço de cima)
    "auto_agitacao_frac": "0.5",     # fração do risco no sinal agitado (0,5 = meio tamanho)
    # [EST-1] SHORT de tendência com o diário do ativo já caído: 7 dias fechados <= corte.
    # Nasce desligado. Medido em 19/11 (T54): −0,34R/trade em 2023-26 e −0,40R em 2020-22, mas
    # os mesmos SHORTs fizeram +20,7R ao vivo na conta A em novembro. Ver `autotrader._esticado`.
    "auto_esticado_modo": "off",     # off | meio (metade do risco) | veto (não vende)
    "auto_esticado_ret7": "-10",     # o corte, em % dos últimos 7 dias fechados
    # [EST-2] Os degraus de cima, que só valem com `auto_esticado_modo` ligado: VETO quando os
    # 7 dias passam de `auto_esticado_veto7`, ou quando o ativo caiu `auto_esticado_ret1` ou
    # mais ONTEM. Nascem desligados (0). Medido em 21/11 (T54b/T54c). Ver `autotrader._esticado`.
    "auto_esticado_veto7": "0",      # 0 = desligado | -15 = o corte da T54c
    "auto_esticado_ret1": "0",       # 0 = desligado | -5 = o corte da T54c
    # [DV-2] Não abrir com a volatilidade implícita do BTC (DVOL) de ontem no percentil >= corte
    # dos 180 dias anteriores (`sinais.dvol_pct`, [DV-1]). Nasce desligado. Medido em 19/11 (T61,
    # T63): +0,54R/trade na descoberta, +0,25R na reserva, e a carteira melhora. Ver
    # `autotrader._dvol_alto`. Ligar é decisão do dono, e o lugar é uma conta de teste.
    "auto_dvol_corte": "0",          # 0 = desligado | 0.8 = o corte medido
    # [NT-1] Quem fica com a vaga quando há mais candidatos que vagas no ciclo: a maior
    # convicção (off, como sempre foi) ou a maior nota do modelo M2 do T25 (`sinais.nota`).
    # Não barra nada: com vaga para todos, a chave não muda nenhuma entrada. Ver `nota.py`.
    "auto_nota_modo": "off",         # off | ordenar
    # [N-10] Nasce "fixo" desde 2026-08-29, e o motivo e MEDICAO, nao prudencia. O [Q-13]
    # testou a premissa da escala em 2.945 sinais de tendencia com desfecho marcado: os que
    # bateram no STOP tinham conviccao MAIOR (67,10 contra 66,47 dos que bateram no alvo), e o
    # win% por faixa faz 63 -> 38 -> 45 -> 50 -> 47, que e serrilha e nao escada. A faixa
    # 80-90, que a escala premiava com ~12x, e a PIOR das cinco.
    #
    # O que isso torna caro: a escala mapeia 60 -> `auto_lev_min` e 99 -> `auto_lev_max`, ou
    # seja 20 pontos de um score que medimos nao prever acerto viravam 5,5x mais dinheiro em
    # risco. Isso nao e agressividade -- e alavancagem espalhada sobre ruido, e o dinheiro
    # espalhado ali e o que falta quando aparecer a oportunidade que MERECE 20x (NORTE.md,
    # PLANO-V2 Parte 0). Desligar aqui e REALOCAR risco, nao reduzi-lo.
    #
    # O modo "conviccao" continua inteiro no `autotrader._alavancagem`, dormindo. Apagar o
    # mecanismo seria destruir a peca que a meta do dono precisa: o `N-10b` esta encarregado de
    # construir um medidor que passe no teste do [Q-13] (win% monotonico por faixa, em amostra
    # FORA da usada para construi-lo), e no dia em que passar a escala volta com fundamento --
    # ligada por config, sem re-implementar nada.
    "auto_lev_modo": "fixo",      # "conviccao"=alavancagem ∝ convicção (até o teto) | "fixo"=alavancagem_padrao
                                  # | "risco"=[LEV-1] risco_por_trade / (stop x margem por slot), ver autotrader._lev_por_risco
    "auto_lev_margem_frac": "0",  # [LEV-1] margem por trade (fração da banca); 0 = exposicao_max / auto_max_posicoes
    "auto_lev_min": "2",          # alavancagem na convicção mínima
    "auto_lev_max": "20",         # TETO de alavancagem (na convicção máxima)
                                  # [Q-3] DIVERGE da base, e encosta no ponto de virada da
                                  # aproximação de liquidação (ARQUITETURA.md §10a)
    "trailing_ativo": "1",        # trailing stop: deixa o lucro correr, trava o ganho (sobe o stop atrás do preço)
    # [N-13] A UNIDADE do trailing, e por que ela virou config em vez de um numero trocado.
    #
    # Ate aqui o trailing morava em espaco-PRECO (`trailing_dist=0.02`) enquanto o stop mora em
    # ATR (3xATR). Duas unidades para a mesma geometria, e a conta que isso produz e ruim de
    # duas maneiras opostas ao mesmo tempo:
    #   - o gatilho vira ROE quando multiplicado pela alavancagem: 2% de preco sao 4% de ROE a
    #     2x e 40% a 20x. O trailing DESARMA justamente onde a aposta e maior;
    #   - e em unidade de risco ele e arbitrario: com stop curto 2% de preco sao 3R ou mais
    #     (arma tarde demais); com stop largo sao meio R (arma cedo demais). O mesmo numero
    #     significa coisas diferentes a cada trade.
    # A medicao: 19 dos 20 trades que foram de lucro a prejuizo NUNCA armaram o trailing
    # (INVESTIGACAO-MOTOR-2026-08-24 §8). E a cauda direita e exatamente o que a meta do dono
    # pede -- destrui-la por erro de unidade e o oposto de aproveitar oportunidade.
    #
    # "R" poe o trailing na MESMA unidade do stop: 1R = a distancia entrada->stop DA ABERTURA
    # (`posicoes.stop_abertura`, imutavel). E a mesma correcao de unidade que a pesquisa ja
    # havia adotado do seu lado -- `be_em_R` e `trailing_k_atr` em `pesquisa/backtest_plataforma`
    # ja sao medidos em R e em ATR, e o `preco` fixo era o que sobrava do lado vivo.
    #
    # Nao existe unidade "atr" aqui, e a ausencia e decisao: o stop de entrada JA e 3xATR
    # (`signal_engine`), entao 1R ~= 3 ATR por construcao. Uma unidade "atr" seria um multiplo
    # constante de uma que ja temos, e custaria guardar o ATR da entrada na posicao -- dado que
    # hoje nao existe -- para nao ganhar informacao nenhuma.
    #
    # "preco" continua inteiro, com o default historico intacto, e nao e enfeite: e o que as
    # posicoes abertas ANTES destas colunas continuam usando (sem `stop_abertura` nao ha R
    # medivel, e inventar um seria o defeito do F-1 nascendo de novo noutra funcao).
    "trailing_unidade": "R",      # "R" = multiplo do risco-ate-o-stop da ABERTURA | "preco" = fração do preço
    # [paridade 3R] 3R/3R desde 2026-09-09, decisao do dono sobre a autopsia da saida (5.147
    # sinais: +0,101R/sinal em 7 de 8 recortes). Arma em +3R com o stop no zero-a-zero exato.
    "trailing_arma_r": "3",       # [unidade=R] lucro, em R, que ARMA o trailing (arma=dist => stop vai ao zero-a-zero)
    "trailing_dist_r": "3",       # [unidade=R] distância, em R, que o stop mantém atrás do pico
    "trailing_dist": "0.02",      # [unidade=preco] distância do trailing (2% atrás do pico) — ativa quando o lucro passa disso
    # [TP-1] Take profit por ESTRUTURA (suporte/resistência + Fibonacci), saída em parcelas.
    # Nasce DESLIGADO: ligar é decisão do dono, pelo POST /config. Ver `alvos.py`.
    "tp_ativo": "0",              # 1 = realiza nos alvos TP1/TP2/TP3
    "tp_n": "3",                  # quantos alvos por posição
    "tp_fracoes": "0.34,0.33,0.33",  # fração da posição ORIGINAL em cada TP (o último leva o resto)
    "tp_min_r": "2",              # alvo mais perto permitido, em R (T49: realizar abaixo de 2R custa)
    "tp_max_r": "12",             # alvo mais longe considerado, em R
    "tp_forca_min": "2",          # força mínima da zona (pivô 4h=2, pivô 1h=1, Fibo=1) p/ ter prioridade
    "tp_fallback_r": "2,4,6",     # sem estrutura suficiente, alvos em múltiplos de R
    # [TP-2] 1 = as frações valem como escritas e o que sobra depois do último TP fica SEM
    # alvo, por conta do trailing (T50/T51: TP2 e TP3 são teto, e o teto custa a cauda).
    # 0 = o último TP leva tudo o que restou, como no TP-1. Nasce desligado.
    "tp_resto_livre": "0",
    # [SR-2] 1 = os alvos só usam pivôs que o mercado ainda não atravessou (nenhum fechamento
    # posterior além). T58: 73% dos pivôs que os alvos usavam já estavam rompidos. Nasce
    # desligado; o replay do T64 decide se liga nas contas com TP. Ver `alvos.pivos_intactos`.
    "tp_so_intactos": "0",
    # [TP-3] 1 = bateu o TP1, o stop do que sobra vai para o preço de entrada (0x0). Decisão do
    # dono em 19/11, contra o T51 (ver `simulador._stop_na_entrada_apos_tp1`). Nasce desligado.
    "tp_stop_entrada": "0",
    # [TP-6] 1 = o stop vai para a entrada ANTES do TP1, quando o preço já andou `_frac` do caminho
    # entre a entrada e o TP1. Pedido do dono em 16/12. O T101 mediu que não aumenta o lucro em
    # ponto nenhum do caminho; 80% é onde custa quase nada (−0,012R por trade). Nasce desligado.
    "tp_zero_caminho": "0",
    "tp_zero_caminho_frac": "0.8",
    # [NOITE-1] 1 = na volta de uma lacuna (o servidor desliga 19:00-07:36), repassa as velas de
    # 1 min do período pela marcação de sempre, como se stop, TP e trailing fossem ordens
    # descansando na corretora. Ver `simulador.recuperar_lacuna`. Nasce desligado: muda o
    # resultado das três contas, e ligar deve ser nas três juntas, por decisão do dono.
    "recupera_lacuna": "0",
    "recupera_lacuna_min": "3",      # lacuna mínima, em minutos, para a recuperação agir
    # [TD-1] Só entra a favor da tendência do DIÁRIO do próprio ativo (T38). Nasce desligado;
    # a conta B liga. d1 = EMA20 e close do lado certo da EMA50; d2 = só o cruzamento.
    "tendencia_filtro": "off",    # off | d1 | d2 -- ver tendencia.py
    # [DX-1] Decisor de exaustao (`exaustao.py`): entra a favor do diario quando o movimento
    # contrario satura, com o coletor de liquidacoes ligado junto. Pedido do dono em 11/12 para a
    # conta A. Nasce desligado nas cinco; `dx_exclusivo` faz o auto-trader abrir SO o decisor (a
    # tendencia segue gravando sinais, para o desfecho de 24 h continuar medindo as duas).
    "dx_ativo": "0",
    "dx_exclusivo": "0",
    # [SC-1] Saida por cascata contra (`cascata.py`): fecha ANTES do stop a posicao perdedora que
    # esta sendo varrida por liquidacao do lado dela. off | sombra | ativo. Nasce off nas cinco;
    # o dono pediu `ativo` na conta A em 11/12. Na conta em corretora so liga no servidor.
    "sc_modo": "off",
    # [PE-1] Motor de probabilidade (`chance.py`): off | sombra (so grava a chance) | ativo (o
    # auto-trader abre pelo valor esperado). `pe_compra`: sombra | abre. So em conta de papel.
    "pe_modo": "off",
    "pe_compra": "sombra",
    # [LIVE-2] Onde as ordens sao EXECUTADAS. Nasce "papel": o comportamento de sempre, e nada
    # muda ate o dono trocar. "demo" = Binance Demo Trading (ordens de verdade, dinheiro
    # ficticio); "binance" = dinheiro real. Fora do papel o livro (este banco) passa a ser a
    # COPIA e a corretora a verdade -- ver `execucao.py`. A troca so e aceita na instancia que
    # sobe com `CORRETORA_HABILITADA=1` no ambiente (`deploy/cripto-bot-r.service`), com o livro
    # sem posicao nem ordem aberta: as contas de papel nao viram reais por um POST perdido.
    "corretora": "papel",                # papel | demo | binance
    "corretora_dry_run": "0",            # 1 = monta a ordem inteira, registra e NAO envia
    "corretora_nocional_max": "300",     # teto de nocional POR ORDEM, em USDT (ultima linha)
    # Quanto da conta da corretora e do bot. A banca do livro nasce em min(saldo, banca_alocada):
    # o demo (5.000 USDT ficticios) se comporta como a conta de US$200, e um deposito para outro
    # fim nao vira risco sem decisao.
    "banca_alocada": "200",
    # Teto de perda TOTAL, em USDT, contado da banca inicial do livro. Batido, desliga o
    # `auto_trade` e recusa entrada ate o dono subir o teto. A trava diaria protege o dia; esta
    # protege a conta. 0 = desligado (so e aceito assim fora do modo `binance`).
    "perda_total_max": "0",
    "trava_total_em": "",                # estado: quando a trava total disparou e com que teto
    # [PQ-1] Parada de queda (`parada.py`): fracao abaixo do pico em que a conta desliga o robo e
    # FECHA tudo. 0 = desligada. `parada_queda_em` e estado; quem solta e so a linha de comando.
    "parada_queda": "0",
    "parada_queda_desde": "2026-12-31",  # o pico conta desta data em diante; vazio = a curva toda
    "parada_queda_em": "",               # estado: "ts|pico|patrimonio|fechando ou fechada"
    "corretora_ns": "",                  # estado: prefixo dos ids de ordem deste banco
    # Posicao que existe na corretora e nao no livro e ADOTADA, e ganha um stop a esta distancia
    # do preco de entrada (fracao). Nao ha sinal de onde tirar o stop dela.
    "corretora_stop_adocao": "0.03",
    # O trailing so reenvia o stop a corretora quando ele anda pelo menos isto, em R. Cada
    # movimento sao duas chamadas (coloca o novo, cancela o antigo); a 15 s por ciclo, mover a
    # cada centavo gastaria o limite de ordens sem proteger nada a mais.
    "corretora_trailing_passo_r": "0.1",
    # Modo noite: o servidor desliga ~20h e volta ~8h. Dentro da janela o bot nao abre, cancela
    # as entradas pendentes e entrega o trailing a corretora (TRAILING_STOP_MARKET nativo, em %).
    "noite_ativo": "0",
    "noite_inicio": "19:00",             # hora de Sao Paulo
    "noite_fim": "07:00",
    "telegram_token": "",
    "telegram_chat_id": "",
}


# ---------- [Q-3] os dois perfis de risco, e por que existem DOIS ----------
#
# A `BASE-CONHECIMENTO-TRADING.md` -- o cerebro de referencia do projeto, escrito com as
# nossas proprias medicoes -- contradiz quatro numeros do `CONFIG_PADRAO` acima. A tabela da
# linha 178-182 poe 0,5-1% como conservador e chama >3% de "territorio de ruina"; a §5.4
# (linha 281) mede que "a 10x a mesma estrategia vira ruina"; a §6.1 (linha 313) diz que o
# unico perfil que sobreviveu foi "trend-following SEM alavancagem"; a §6.4 (linha 336) poe
# o teto em "1/4 a 1/2 Kelly, nunca acima".
#
# O que estava vivo contradizia tudo isso -- e a contradicao NAO era o defeito. O defeito era
# nao estar escrito em lugar nenhum que ela e deliberada. A escolha e do dono, com o motivo
# dele: a meta e o bot preparado para a semana de ganho grande (`PLANO-V2` Parte 0, 29/08).
# Escolher o agressivo e defensavel. Escolher sem escrever que se escolheu e o que o [Q-3]
# fecha. [F-20] Ate 2026-09-24 este paragrafo dizia que a agressividade existia para ACELERAR
# um experimento de ver o "no edge" acontecer -- a direcao antiga, desautorizada em 26/08
# (`NORTE.md`). Os numeros nao mudaram; o porque sim (`api.CONFIG_RACIONAL`).
#
# Por isso sao DOIS perfis e nao um numero novo:
#
#   `experimento`  = EXATAMENTE o que esta vivo hoje. Nao e uma proposta -- e o retrato do
#                    default, e o teste `test_o_perfil_experimento_e_o_default_vivo` trava a
#                    igualdade, para que um perfil "atualizado" nao vire uma segunda fonte da
#                    verdade ao lado do CONFIG_PADRAO (o erro que o [P2-16] ja pagou uma vez).
#   `conservador`  = o alinhado a base: 1% por trade, alavancagem <=2x, teto agregado coerente.
#
# Trocar o perfil ATIVO e assinatura do dono, nao de agente: mexe em `risco_por_trade`,
# `alavancagem_padrao` e `auto_lev_max` com `auto_trade` ligado e posicao aberta. O que o
# codigo entrega e o mecanismo reversivel (`POST /perfil`) e o racional escrito
# (`api.CONFIG_RACIONAL`); a decisao continua humana.
#
# A TENSAO DOS 15%, que o card manda parar de ser implicita: 5 slots x 3% = 15% agregado,
# contra `risco_aberto_max` = 10%. Quem manda e o teto, e isso e medivel, nao opiniao --
# `simulador.abrir` recusa quando `risco_ab + r_novo > teto` (simulador.py:185), entao com 3%
# por trade a QUARTA posicao e recusada e `auto_max_posicoes=5` nunca chega a valer. No perfil
# `experimento` esse parametro e config MORTA. No `conservador` ele volta a valer, e de
# proposito: 5 x 1% = 5% = `risco_aberto_max`, ou seja, os cinco slots cabem exatamente
# dentro do teto agregado. Os dois numeros passam a dizer a mesma coisa em vez de um anular
# o outro em silencio. Provado em `tests/test_config.py`.
#
# Valores em STRING, como o CONFIG_PADRAO: e o que a tabela `config` guarda, e o que o
# catalogo do `POST /config` valida. Perfil nao tem via expressa para o banco.
# [N-10][P-3b] `auto_lev_modo` entra no `experimento` e NAO no `conservador`, e a assimetria
# e decisao, nao esquecimento.
#
# No `experimento` ela fecha uma mentira de rotulo que o proprio [N-10] deixou medida em
# `tests/test_sizing.py`: com o modo fora do perfil, um sistema rodando `auto_lev_modo=conviccao`
# -- ou seja, 2x a 20x escalados por um score que o [Q-13] mediu NAO prever acerto -- continuava
# sendo rotulado 'experimento' pelo painel. O perfil e o retrato do que esta vivo, e um retrato
# que nao mostra o dial de alavancagem mostra outro sistema.
#
# No `conservador` ela seria AFROUXAMENTO, e por isso nao entra: sob aquele perfil
# `auto_lev_min=1` e `auto_lev_max=2`, entao o modo "conviccao" entrega 1x na conviccao minima
# enquanto "fixo" entrega `alavancagem_padrao`=2x SEMPRE. Declarar "fixo" ali subiria o piso de
# alavancagem de 1x para 2x justamente no perfil alinhado a base -- a mesma base cuja §6.1 diz
# que o unico regime que sobreviveu foi "trend-following SEM alavancagem". Apertar guarda pode;
# afrouxar e do dono (CLAUDE.md §2), e nao e isto que o card pediu.
#
# O preco da assimetria fica dito: sob `conservador` o rotulo continua sem enxergar o modo. E um
# buraco LIMITADO -- la os dois modos vivem dentro do mesmo teto de 2x --, e continua medido em
# `tests/test_config.py` em vez de resolvido por conta propria.
PERFIS_RISCO = {
    "experimento": {
        "risco_por_trade": "0.03",
        "risco_aberto_max": "0.10",
        "alavancagem_padrao": "10",
        "auto_lev_modo": "fixo",
        "auto_lev_min": "2",
        "auto_lev_max": "20",
        "auto_max_posicoes": "5",
    },
    "conservador": {
        "risco_por_trade": "0.01",
        "risco_aberto_max": "0.05",
        "alavancagem_padrao": "2",
        "auto_lev_min": "1",
        "auto_lev_max": "2",
        "auto_max_posicoes": "5",
    },
}


def _igual_cfg(a, b):
    """Dois valores de config sao o mesmo? Numerico quando os dois sao numero, textual senao.

    Nao e purismo: o `_validar_config` do `POST /config` normaliza float por `str(float(x))`,
    entao gravar `alavancagem_padrao=2` devolve `"2.0"` ao banco enquanto o perfil aqui diz
    `"2"`. Comparando string, aplicar um perfil e perguntar qual esta ativo dariam respostas
    diferentes na mesma transacao -- o mostrador acusaria "personalizado" logo apos aplicar.
    """
    if a is None or b is None:
        return a == b
    try:
        return float(str(a).replace(",", ".")) == float(str(b).replace(",", "."))
    except ValueError:
        return str(a) == str(b)


def perfil_ativo(cfg=None):
    """Qual perfil de risco esta vigente: 'experimento', 'conservador' ou 'personalizado'.

    DERIVADO da config, nunca guardado. Uma chave `perfil_risco` no banco seria uma segunda
    fonte da verdade sobre o mesmo fato: bastaria um `POST /config` mexendo em
    `risco_por_trade` sozinho para o rotulo passar a mentir, e um rotulo de risco que mente e
    pior que rotulo nenhum. 'personalizado' e resposta legitima e frequente -- ela diz
    exatamente o que aconteceu: alguem ajustou a mao.
    """
    cfg = get_config() if cfg is None else cfg
    for nome, vals in PERFIS_RISCO.items():
        if all(_igual_cfg(cfg.get(k), v) for k, v in vals.items()):
            return nome
    return "personalizado"


@contextmanager
def conectar():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")     # leituras concorrentes + 1 escritor (menos 'database is locked')
    con.execute("PRAGMA busy_timeout=30000")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def _migrar(c):
    """Adiciona colunas novas a tabelas que já existiam (dev)."""
    faltantes = {"sinais": [("tf", "TEXT"), ("tipo", "TEXT"),
                            ("vela_ms", "INTEGER"), ("fluxo_comprador", "REAL"), ("rejeicao", "TEXT"),
                            ("desfecho", "TEXT"), ("desfecho_ts", "TEXT"),
                            ("preco_1h", "REAL"), ("preco_4h", "REAL"), ("preco_24h", "REAL"),
                            ("rsi_d1", "REAL"), ("ret7_d1", "REAL"),    # [CD-1] contexto do diario
                            ("ret1_d1", "REAL"),                        # [EST-2] queda de ontem
                            ("atr_rel", "REAL"),                        # [AG-1] agitacao vs normal
                            ("parede_4h", "REAL"),                      # [SR-3] nivel do 4h a frente
                            ("dvol_pct", "REAL"),                       # [DV-1] DVOL de ontem
                            ("vol_rel", "REAL"),                        # [VR-1] volume da hora
                            ("nota", "REAL"),                          # [NT-1] nota do M2
                            ("fase_d1", "TEXT"), ("marcas_d1", "TEXT"),   # [VIR-B] virada do diario
                            ("fg", "INTEGER"), ("primaria", "TEXT"),      # [MKT-1] leitura de
                            ("funding30", "REAL"), ("z_sardinha", "REAL"),  # mercado
                            ("z_baleia", "REAL"),
                            ("dx", "TEXT"),
                            # [PE-1] valor esperado em R e as chances de alvo e de stop
                            ("pe_e", "REAL"), ("pe_alvo", "REAL"), ("pe_stop", "REAL"),
                            ("pe_versao", "TEXT")],                              # [DX-1] pecas do decisor, JSON
                 "posicoes": [("conviccao", "REAL"), ("sinal_id", "INTEGER"),
                              ("taxa_entrada", "REAL"),
                              ("stop_abertura", "REAL"), ("risco_abertura", "REAL"),
                              ("tps", "TEXT"),    # [TP-1] plano de take profit, JSON (alvos.calcular)
                              # [LIVE-2] A posicao NA CORRETORA. Tudo NULL no papel, e NULL e
                              # "nao ha ordem nenhuma em lugar nenhum", nao zero.
                              ("corretora", "TEXT"),      # demo | binance
                              ("qty", "REAL"),            # quantidade aberta la, na moeda base
                              ("qty_inicial", "REAL"),    # a da abertura: as fracoes de TP saem dela
                              ("client_oid", "TEXT"), ("ordem_ext_id", "TEXT"),   # a entrada
                              ("stop_ext_id", "TEXT"), ("stop_coid", "TEXT"),     # o stop vivo
                              ("stop_seq", "INTEGER"),    # contador: cada stop movido tem id novo
                              ("funding_pago", "REAL"),   # funding ja lancado em parciais
                              ("noite", "TEXT")],         # trailing nativo da noite, JSON
                 # [LIVE-2] A ordem de entrada NA CORRETORA. `tipo` distingue a que descansa
                 # (limite) da que foi a mercado: na conta real toda entrada passa por esta
                 # tabela ANTES de ir a rede, para existir registro da intencao se o processo
                 # cair entre o envio e a resposta.
                 "ordens": [("corretora", "TEXT"), ("tipo", "TEXT"), ("qty", "REAL"),
                            ("qty_preenchida", "REAL"), ("client_oid", "TEXT"),
                            ("ordem_ext_id", "TEXT"), ("stop_ext_id", "TEXT"),
                            ("stop_coid", "TEXT"), ("stop_rel", "REAL")],
                 "trades": [("conviccao", "REAL"), ("stop", "REAL"),
                            ("risco_inicial", "REAL"), ("funding", "REAL"),
                            ("ret_pct_liq", "REAL"),
                            # [F-1] a copia do `posicoes.risco_abertura` no fechamento. Coluna
                            # NOVA, e nao um conserto do `risco_inicial`: as 62 linhas ja
                            # gravadas significam "risco no stop da SAIDA", e reescrever o
                            # significado delas coalharia duas series com o mesmo nome -- que
                            # e pior que o defeito, e e a licao do [P2-40].
                            ("risco_abertura", "REAL"),
                            # [LIVE-2] Na conta real `pnl_reais`, `taxa` e `funding` sao o que a
                            # corretora LANCOU. O que o modelo do papel teria dito para o mesmo
                            # trade vai nestas tres: a diferenca entre as duas series e a
                            # medicao que a conta real existe para fazer. NULL no papel.
                            ("corretora", "TEXT"), ("qty", "REAL"),
                            ("pnl_modelo", "REAL"), ("taxa_modelo", "REAL"),
                            ("funding_modelo", "REAL")],
                 # [PUSH-2] o que cada aparelho quer receber (JSON, push.PREFS_PADRAO) e quando
                 # saiu o ultimo resumo periodico dele. NULL = padrao: tudo na hora, sem resumo,
                 # que e o comportamento de quem se inscreveu antes destas colunas existirem.
                 "push_inscricoes": [("prefs", "TEXT"), ("ultimo_resumo", "TEXT")]}
    for tabela, novas in faltantes.items():
        existentes = {r["name"] for r in c.execute(f"PRAGMA table_info({tabela})")}
        for nome, tipo in novas:
            if nome not in existentes:
                c.execute(f"ALTER TABLE {tabela} ADD COLUMN {nome} {tipo}")


# [P2-11] Indices. Ficam FORA do SCHEMA e rodam DEPOIS do _migrar de proposito: indice
# sobre coluna que o _migrar acabou de acrescentar nao existiria se o CREATE viesse antes.
# `IF NOT EXISTS` nao e estilo, e o requisito: isto roda a cada init_db (todo start do
# worker) contra o banco de PRODUCAO, que ja tem dados e que o autor da migracao nao ve.
#
# `idx_equity_dia` e indice de EXPRESSAO, e existe porque a consulta que mais dói --
# `WHERE substr(ts,1,10)=?`, o baseline do dia da trava diaria em `simulador.guarda_risco`
# -- e rodada a cada poll de 3s e nenhum indice sobre a coluna crua a serve: `substr` sobre
# a coluna esconde a coluna do planejador. Ou muda a consulta (range) ou muda o indice
# (expressao); a consulta mora em `simulador.py`, que nao e territorio deste card, entao
# aqui vai o indice. Medido em banco sintetico de 1 ano: 255 ms -> 0 ms.
INDICES = [
    "CREATE INDEX IF NOT EXISTS idx_equity_ts ON equity(ts)",
    "CREATE INDEX IF NOT EXISTS idx_equity_dia ON equity(substr(ts,1,10))",
    "CREATE INDEX IF NOT EXISTS idx_trades_fechado ON trades(fechado_em)",
    # [EX-1] O worker varre ordens pendentes a cada ciclo (15s). Sem indice isso e full scan
    # sobre uma tabela que so cresce -- e ela cresce mais rapido que `posicoes`, porque ordem
    # expirada tambem fica.
    "CREATE INDEX IF NOT EXISTS idx_ordens_status ON ordens(status)",
    # [F-15] A consulta que a auditoria existe para servir e "o que aconteceu com ESTA chave",
    # e ela e sempre a ultima mudanca primeiro. `(chave, id DESC)` serve as duas metades com um
    # indice so: o filtro e a ordem. Sem ele, "quando o auto_trade mudou" e full scan sobre uma
    # tabela append-only -- pequena hoje, e que so cresce.
    "CREATE INDEX IF NOT EXISTS idx_cfg_aud_chave ON config_auditoria(chave, id DESC)",
    # [AG-1] `signal_engine._agitacao` le, a cada sinal gravado, os ultimos sinais do mesmo
    # ativo+tf+tipo. Sem indice isso e uma varredura de `sinais` de tras para frente por INSERT:
    # ~3 ms com 20 mil linhas, irrelevante ao vivo (~130 sinais por dia) e quadratico no
    # `pesquisa/backtest_portfolio`, que grava dezenas de milhares numa rodada (medido: 20 mil
    # sinais em 64 s sem o indice). O rowid fecha a chave do indice, entao o `ORDER BY id DESC`
    # sai dele sem ordenar. O dedupe do `_repetido` filtra pelas mesmas tres colunas e passa a
    # usa-lo tambem.
    "CREATE INDEX IF NOT EXISTS idx_sinais_par ON sinais(ativo, tf, tipo)",
    # [LIVE-2] `execucao._fills_novos` pergunta, a cada saida e a cada divergencia, quais
    # negocios do ativo o livro ja lancou. Sem indice e full scan numa tabela que so cresce.
    "CREATE INDEX IF NOT EXISTS idx_fills_ativo ON fills(ativo, corretora)",
]


def init_db():
    with conectar() as c:
        c.executescript(SCHEMA)
        _migrar(c)
        for sql in INDICES:
            c.execute(sql)
        if c.execute("SELECT COUNT(*) FROM banca").fetchone()[0] == 0:
            c.execute("INSERT INTO banca(id,nome,inicial,atual) VALUES(1,'principal',1000,1000)")
        for k, v in CONFIG_PADRAO.items():
            c.execute("INSERT OR IGNORE INTO config(chave,valor) VALUES(?,?)", (k, v))


# ---------- helpers ----------
def get_config():
    with conectar() as c:
        return {r["chave"]: r["valor"] for r in c.execute("SELECT * FROM config")}


def _origem_do_chamador(salto=2):
    """`modulo.py:linha` de quem chamou o `set_config`, para quando ninguem passou `origem`.

    Existe porque a alternativa era gravar "?" -- e uma auditoria cheia de origem anonima
    responde "alguem mudou" para a pergunta "quem mudou", que e meia resposta se passando por
    uma inteira. Com isto, um escritor que ESQUECEU de se identificar ainda aparece
    identificavel, e um escritor NOVO nasce auditado sem que ninguem se lembre dele.

    `sys._getframe` e nao `traceback`: o segundo formata a pilha inteira para devolver uma
    linha. Aqui o custo nem apareceria (config muda aos punhados por dia), mas o barato tambem
    e o mais simples de ler.
    """
    try:
        f = sys._getframe(salto)
        return f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno}"
    except Exception:                       # pragma: no cover - _getframe e CPython
        return "?"


def _auditar_config(c, chave, valor_novo, origem):
    """[F-15] Grava a linha de auditoria SE o valor mudou. Devolve True quando gravou.

    Recebe a conexao ABERTA de proposito: a auditoria e o UPSERT tem de cair na MESMA
    transacao. Em duas transacoes existe o instante em que o valor novo ja vale e a linha que
    o explica ainda nao existe -- e e exatamente o instante de um crash que produziria a
    mudanca sem registro, que e o defeito que este card fecha.

    Le o valor antigo daqui de dentro pelo mesmo motivo: lido fora, ele pode ser de antes de
    uma gravacao concorrente, e a auditoria registraria uma transicao que nao aconteceu.

    So grava quando o valor MUDA. Nao e economia de espaco -- e legibilidade: `set_config`
    tambem e chamado com o valor que ja esta la (o `POST /perfil` reaplica o perfil inteiro,
    o painel reenvia o formulario todo), e uma tabela onde a maioria das linhas nao e mudanca
    obriga quem procura a mudanca a filtra-las na mao. Regravacao identica nao e evento.

    E "identica" pelo `_igual_cfg`, isto e NUMERICA quando os dois lados sao numero -- pela
    mesma razao que o `perfil_ativo` ja precisava dele. O `_validar_config` normaliza float por
    `str(float(x))`, entao aplicar o perfil `experimento` num banco recem-criado reescreve
    `risco_aberto_max` de "0.10" para "0.1" e `alavancagem_padrao` de "10" para "10.0". Em
    comparacao textual, cada aplicacao de perfil inventaria linhas de auditoria de RISCO que
    nao mudaram risco nenhum -- ruido com cara de sinal, na tabela que existe para achar o
    sinal. O que se audita e a mudanca de VALOR, nao a de representacao.
    """
    linha = c.execute("SELECT valor FROM config WHERE chave=?", (chave,)).fetchone()
    antigo = linha["valor"] if linha else None
    if antigo is not None and _igual_cfg(antigo, valor_novo):
        return False
    c.execute("INSERT INTO config_auditoria(ts,chave,valor_antigo,valor_novo,origem) "
              "VALUES(?,?,?,?,?)",
              (str(datetime.now()), chave, antigo, valor_novo, origem))    # naive, SP (§1)
    return True


def set_config(chave, valor, origem=None):
    """Grava UMA chave de config, com auditoria [F-15].

    `origem` e opcional para nao obrigar cada chamador a se declarar -- quem nao declara e
    identificado pelo frame (`_origem_do_chamador`). Rota que sabe o proprio nome passa uma
    string melhor ("POST /panico" diz mais que "api.py:914")."""
    valor = str(valor)
    origem = origem or _origem_do_chamador()
    with conectar() as c:
        _auditar_config(c, chave, valor, origem)
        c.execute("INSERT INTO config(chave,valor) VALUES(?,?) "
                  "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (chave, valor))


def set_configs(pares, origem=None):
    """Grava VÁRIAS chaves numa transação só, cada uma com a sua linha de auditoria.

    As rotas validam o lote tudo-ou-nada e gravavam chave a chave, cada `set_config` na sua
    transação: uma falha no meio (banco travado, restart) ou um ciclo do worker lendo entre duas
    gravações encontrava um perfil HÍBRIDO, com o risco de um perfil e a alavancagem de outro.
    Aqui ou entram todas, ou nenhuma."""
    origem = origem or _origem_do_chamador()
    with conectar() as c:
        for chave, valor in pares.items():
            valor = str(valor)
            _auditar_config(c, chave, valor, origem)
            c.execute("INSERT INTO config(chave,valor) VALUES(?,?) "
                      "ON CONFLICT(chave) DO UPDATE SET valor=excluded.valor", (chave, valor))


def auditoria_config(limite=100, chave=None):
    """[F-15] As mudancas de config, da mais recente para a mais antiga."""
    q = "SELECT * FROM config_auditoria"
    p = ()
    if chave:
        q += " WHERE chave=?"
        p = (chave,)
    q += " ORDER BY id DESC LIMIT ?"
    with conectar() as c:
        return [dict(r) for r in c.execute(q, p + (int(limite),))]


def get_banca():
    with conectar() as c:
        return dict(c.execute("SELECT * FROM banca WHERE id=1").fetchone())


def listar(tabela, limite=50, where=""):
    with conectar() as c:
        q = f"SELECT * FROM {tabela} {where} ORDER BY rowid DESC LIMIT ?"  # rowid serve p/ toda tabela
        return [dict(r) for r in c.execute(q, (limite,))]


# ---------- [P2-11] retencao e leitura da curva de equity ----------
# O worker grava um snapshot a cada 15s: 5.760 linhas/dia, ~2,1 milhoes/ano, e nada
# apagava nem compactava. Duas consequencias, e as duas moram aqui:
#   1. a tabela cresce sem limite e toda leitura de `metricas()` cresce junto;
#   2. o painel lia as ULTIMAS 500 linhas, ou seja 125 minutos -- o "grafico da banca"
#      mostrava ~2h de historia, que e a unica leitura que ele NAO deveria dar.
# A poda resolve as duas: reduz a RESOLUCAO do passado em vez de CORTAR o passado, entao
# a curva longa continua inteira e a tabela para de crescer.
EQUITY_H_CHEIA = 48        # ultimas 48h: resolucao cheia (15s), que e o zoom operacional
EQUITY_D_5MIN = 90         # ate 90 dias: 1 ponto a cada 5 min; alem disso, 1 ponto por hora

# Baldes por fatiamento de STRING, nao por strftime: o ts e naive em hora de Sao Paulo
# (CLAUDE.md §1) e vem de `str(pd.Timestamp.now())`, que ora traz microssegundos ora nao.
# strftime teria de parsear isso; substr nao parseia nada e nunca inventa fuso.
_BALDE_5MIN = "substr(ts,1,14) || (CAST(substr(ts,15,2) AS INTEGER)/5)"   # 'AAAA-MM-DD HH:' + bloco
_BALDE_HORA = "substr(ts,1,13)"                                          # 'AAAA-MM-DD HH'


def podar_equity(agora=None):
    """Aplica a retencao a tabela `equity`. Idempotente e convergente: rodar duas vezes
    seguidas nao quebra e a segunda nao remove nada -- o que sobra ja e um ponto por balde.

    Guarda o MAIOR rowid de cada balde (o ponto mais recente dele), nunca o primeiro: o
    ultimo ponto de cada janela e o que o grafico e o max-drawdown leem como o valor
    daquele instante. E a janela cheia de 48h protege, por construcao, o primeiro ponto do
    dia corrente -- que e o baseline da trava diaria em `guarda_risco`. Podar isso seria
    afrouxar invariante de risco (CLAUDE.md §2) por efeito colateral de faxina.
    """
    agora = agora if agora is not None else datetime.now()          # naive, hora de SP (§1)
    if isinstance(agora, str):
        agora = datetime.fromisoformat(agora)
    corte_cheia = str(agora - timedelta(hours=EQUITY_H_CHEIA))
    corte_hora = str(agora - timedelta(days=EQUITY_D_5MIN))
    with conectar() as c:
        antes = c.execute("SELECT COUNT(*) FROM equity").fetchone()[0]
        # faixa do meio (48h .. 90d) -> 1 ponto/5min
        c.execute(f"DELETE FROM equity WHERE ts >= ? AND ts < ? AND rowid NOT IN "
                  f"(SELECT MAX(rowid) FROM equity WHERE ts >= ? AND ts < ? GROUP BY {_BALDE_5MIN})",
                  (corte_hora, corte_cheia, corte_hora, corte_cheia))
        # cauda longa (> 90d) -> 1 ponto/hora
        c.execute(f"DELETE FROM equity WHERE ts < ? AND rowid NOT IN "
                  f"(SELECT MAX(rowid) FROM equity WHERE ts < ? GROUP BY {_BALDE_HORA})",
                  (corte_hora, corte_hora))
        depois = c.execute("SELECT COUNT(*) FROM equity").fetchone()[0]
    return {"antes": antes, "depois": depois, "removidas": antes - depois,
            "corte_cheia": corte_cheia, "corte_hora": corte_hora}


def serie_equity(max_linhas=50000):
    """Curva de equity INTEIRA (nao uma janela), em ordem cronologica, so com as colunas
    que o grafico usa.

    `max_linhas` nao e janela, e teto de RAM: quanto o servidor materializa por requisicao.
    Com a poda a tabela fica em ~43k linhas apos um ano (medido), entao na operacao normal
    ele nunca morde; ele existe para o unico intervalo em que a poda ainda nao rodou --
    primeiro start contra um banco antigo, quando a tabela ainda tem os 2,1 milhoes.

    E quando morde, ele RAREIA, nao CORTA pelo fim: cortar seria reintroduzir exatamente a
    janela enganosa que este card fecha. O balde e faixa de ROWID (nao contagem de linhas)
    porque o rowid avanca ~1 a cada 15s mesmo depois de podas, entao faixa de rowid e faixa
    de TEMPO -- que e o eixo do grafico. O ultimo balde contem MAX(rowid), logo o ponto mais
    recente esta sempre na serie.
    """
    with conectar() as c:
        n, r0, r1 = c.execute("SELECT COUNT(*), MIN(rowid), MAX(rowid) FROM equity").fetchone()
        if not n:
            return []
        if n <= max_linhas:
            q, p = "SELECT ts,banca,equity_total FROM equity ORDER BY rowid", ()
        else:
            q = ("SELECT ts,banca,equity_total FROM equity WHERE rowid IN "
                 "(SELECT MAX(rowid) FROM equity GROUP BY (rowid - ?) * ? / ?) ORDER BY rowid")
            p = (r0, max_linhas, r1 - r0 + 1)
        return [dict(r) for r in c.execute(q, p)]


def _estat_r(rmults):
    """Expectância e SQN de uma lista de R-múltiplos. Devolve (0, 0) para lista vazia.

    [F-2] Vira função porque passaram a existir DUAS séries de R (o denominador legado e o
    `risco_abertura`) e a conta é a mesma nas duas. Duas cópias da fórmula divergiriam um dia,
    e divergiriam em silêncio — as duas continuariam devolvendo um número plausível."""
    if not rmults:
        return 0, 0
    mr = sum(rmults) / len(rmults)
    sr = math.sqrt(sum((r - mr) ** 2 for r in rmults) / len(rmults))
    return round(mr, 3), (round(mr / sr * math.sqrt(min(len(rmults), 100)), 2) if sr > 0 else 0)


def metricas():
    """Estatísticas pra tunar: win rate, profit factor, e win rate POR convicção."""
    with conectar() as c:
        trades = [dict(r) for r in c.execute("SELECT * FROM trades")]
        bi = c.execute("SELECT inicial FROM banca WHERE id=1").fetchone()
        eq = [r["equity_total"] for r in c.execute("SELECT equity_total FROM equity ORDER BY rowid")]
        eq_diario = [r["e"] for r in c.execute(
            "SELECT MAX(rowid) mr, equity_total e FROM equity GROUP BY substr(ts,1,10) ORDER BY mr")]
    banca_ini = bi["inicial"] if bi else 1000
    base = {"n_trades": 0, "n_sem_pnl": 0, "win_rate": 0, "pnl_total": 0, "taxa_total": 0,
            "profit_factor": 0, "ganho_medio": 0, "perda_media": 0, "por_conviccao": [],
            "sqn": 0, "sortino": 0, "sharpe": 0, "max_drawdown": 0, "max_drawdown_pct": 0,
            "max_dd_mtm_pct": 0, "calmar": 0, "expectancia": 0, "expectancia_r": 0, "sqn_r": 0,
            "expectancia_r_ab": 0, "sqn_r_ab": 0, "n_r_ab": 0}
    if not trades:
        return base
    # [P2-36] `pnl_reais` NULL é MEDIÇÃO AUSENTE, e ausente não é zero.
    #
    # A decisão: **trade sem `pnl_reais` sai de toda conta de P&L, e a saída é PUBLICADA**
    # em `n_sem_pnl`. Não é a outra opção — contá-lo como zero —, e a diferença não é
    # cosmética: um zero falso entra em `pnls` como um trade que empatou, e daí ele achata o
    # desvio padrão (`sqn`, `sortino`), dilui a `expectancia` e puxa a `perda_media` para
    # perto de zero. Todos os erros vão para o MESMO lado: o resultado parece melhor e menos
    # volátil do que o medido. Numa casa cujo produto é o "sem edge" honesto (README, veredito
    # DSR=0,004), a aproximação que embeleza é a proibida.
    #
    # É o padrão que o [P2-10] fixou quando `trades.funding` passou a aceitar NULL: gravar a
    # ausência em vez de um zero falso. Aqui só se completa a outra ponta — quem LÊ a coluna
    # também tem de distinguir ausente de zero.
    #
    # `0.0` continua sendo medição: um trade que empatou é perda (`test_trade_zerado_conta_
    # como_perda`). Por isso o filtro é `is not None`, e não o `or 0`, que confunde os dois.
    #
    # `n_trades` continua contando TODAS as linhas — trade não some da contagem por não ter
    # sido medido; some das razões, e `n_sem_pnl` diz quantos. As razões abaixo são "sobre os
    # medidos", que é a única leitura defensável.
    medidos = [t for t in trades if t["pnl_reais"] is not None]
    n_sem_pnl = len(trades) - len(medidos)
    if not medidos:                                    # banco só de ausências: nada a razoar
        return {**base, "n_trades": len(trades), "n_sem_pnl": n_sem_pnl}
    wins = [t for t in medidos if t["pnl_reais"] > 0]
    perdas = [t for t in medidos if t["pnl_reais"] <= 0]
    soma_g = sum(t["pnl_reais"] for t in wins)
    soma_p = -sum(t["pnl_reais"] for t in perdas)
    faixas = [("80-100", 80, 101), ("60-80", 60, 80), ("40-60", 40, 60), ("0-40", 0, 40)]
    por_conv = []
    for nome, lo, hi in faixas:
        grp = [t for t in medidos if lo <= (t.get("conviccao") or 0) < hi]
        if grp:
            gw = sum(1 for t in grp if t["pnl_reais"] > 0)
            por_conv.append({"faixa": nome, "n": len(grp), "win_rate": round(gw / len(grp) * 100, 1),
                             "pnl": round(sum(t["pnl_reais"] for t in grp), 2)})
    # --- métricas avançadas (Van Tharp / risco) ---
    pnls = [t["pnl_reais"] for t in sorted(medidos, key=lambda t: t.get("fechado_em") or "")]
    nn = len(pnls)
    media = sum(pnls) / nn
    std = math.sqrt(sum((p - media) ** 2 for p in pnls) / nn)
    cap = math.sqrt(min(nn, 100))                                          # Van Tharp: cap o fator em sqrt(min(n,100))
    sqn = round(media / std * cap, 2) if std > 0 else 0
    neg = [p for p in pnls if p < 0]
    ddv = math.sqrt(sum(p * p for p in neg) / nn) if neg else 0            # downside deviation
    sortino = round(media / ddv * cap, 2) if ddv > 0 else 0
    # R-múltiplos (só trades com risco gravado — pnl / risco-até-o-stop; isola QUALIDADE do tamanho)
    #
    # [F-2] DUAS séries, e a distinção é a entrega do card. O denominador antigo
    # (`risco_inicial`) é lido de `pos["stop"]` no `fechar()`, e `pos["stop"]` é reescrito pelo
    # trailing a cada ciclo: quanto melhor o trade correu, MAIOR o risco que ele parece ter
    # corrido. O viés não é aleatório — ele encolhe o R-múltiplo dos vencedores e deixa o dos
    # perdedores intacto, então `expectancia_r` e `sqn_r` saem enviesados para PARECER
    # melhores. Provado em produção: `risco_inicial` máximo de R$177,55 contra um teto
    # matemático de R$49,86, com casos de `risco ≈ pnl` (177,55 contra 174,81).
    #
    # `risco_abertura` é o denominador que não se move — gravado no `abrir()`/`_abrir_da_ordem()`
    # e apenas COPIADO no fechamento. É ele que restabelece a paridade com o backtest, que fixa
    # `pos["risco"] = abs(e - stop0)` na entrada (`pesquisa/backtest_plataforma.py:307`): sem
    # isso o R-múltiplo do vivo e o do backtest não são a mesma grandeza [F-3].
    #
    # Trade antigo NÃO entra na série nova: `risco_abertura` NULL é medição AUSENTE, e derivá-la
    # de `risco_inicial` seria fabricar o número que o card existe para desconfiar. `n_r_ab` diz
    # quantos trades sustentam a série honesta — hoje zero, e isso é informação, não falha.
    #
    # A série velha FICA, com os mesmos nomes, pelo motivo do [P2-40]: `expectancia_r` já é
    # consumida (`web/index.html`, `pesquisa/backtest_portfolio.py`) e trocar o significado dela
    # por baixo é o que aquele card recusou fazer com `ret_pct`. Aposentá-la é o passo seguinte,
    # e está declarado no relatório do card — não é esquecimento.
    rmults = [t["pnl_reais"] / t["risco_inicial"] for t in medidos if t.get("risco_inicial")]
    rmults_ab = [t["pnl_reais"] / t["risco_abertura"] for t in medidos if t.get("risco_abertura")]
    expectancia_r, sqn_r = _estat_r(rmults)
    expectancia_r_ab, sqn_r_ab = _estat_r(rmults_ab)
    # max drawdown da curva REALIZADA (banca_ini + cumsum) — base do Calmar
    cum = peak = banca_ini
    maxdd = maxdd_pct = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        maxdd = max(maxdd, peak - cum)
        maxdd_pct = max(maxdd_pct, (peak - cum) / peak * 100 if peak else 0)   # maior %, independente do abs
    calmar = round(sum(pnls) / maxdd, 2) if maxdd > 0 else 0
    # max drawdown MARK-TO-MARKET (curva de equity real, inclui flutuação de posições abertas)
    dd_mtm = 0.0
    if eq:
        pk = eq[0]
        for v in eq:
            pk = max(pk, v)
            dd_mtm = max(dd_mtm, (pk - v) / pk * 100 if pk else 0)
    # Sharpe (retornos DIÁRIOS da curva de equity, anualizado) — por-período, não por-trade
    sharpe = 0
    if len(eq_diario) >= 3:
        rets = [eq_diario[i] / eq_diario[i - 1] - 1 for i in range(1, len(eq_diario)) if eq_diario[i - 1]]
        if rets:
            m = sum(rets) / len(rets)
            sd = math.sqrt(sum((r - m) ** 2 for r in rets) / len(rets))
            sharpe = round(m / sd * math.sqrt(365), 2) if sd > 0 else 0
    return {
        "n_trades": len(trades),
        "n_sem_pnl": n_sem_pnl,                        # [P2-36] quantos ficaram FORA das razões
        "win_rate": round(len(wins) / len(medidos) * 100, 1),
        "pnl_total": round(sum(t["pnl_reais"] for t in medidos), 2),
        "taxa_total": round(sum(t["taxa"] or 0 for t in trades), 2),
        "profit_factor": round(min(soma_g / soma_p, 999), 2) if soma_p > 0 else 999,
        "ganho_medio": round(soma_g / len(wins), 2) if wins else 0,
        "perda_media": round(-soma_p / len(perdas), 2) if perdas else 0,
        "por_conviccao": por_conv,
        "expectancia": round(media, 2), "expectancia_r": expectancia_r,
        "sqn": sqn, "sqn_r": sqn_r, "sortino": sortino, "sharpe": sharpe,
        # [F-2] a série sobre o denominador que NÃO se move. `n_r_ab` é publicado junto de
        # propósito: expectância-R de 3 trades e de 300 são o mesmo número com confianças
        # incomparáveis, e quem lê o painel não tem outra forma de saber.
        "expectancia_r_ab": expectancia_r_ab, "sqn_r_ab": sqn_r_ab, "n_r_ab": len(rmults_ab),
        "max_drawdown": round(maxdd, 2), "max_drawdown_pct": round(maxdd_pct, 1),
        "max_dd_mtm_pct": round(dd_mtm, 1), "calmar": calmar,
    }


# ---------- [Q-4] validação prospectiva do portão de fluxo ----------
# O portão `exigir_fluxo` só existe ao vivo: não há book/taker histórico, então ele é
# ininvalidável olhando pra trás. A saída é medir pra frente — gravar a rejeição e marcar,
# nos DOIS grupos, o mesmo desfecho hipotético (candle, não fill). Se o rejeitado performa
# igual ou melhor, o portão é ruído; se performa pior, o portão tem valor.

def _erfc_p(z):
    """p-valor bicaudal da normal padrão, sem scipy (a plataforma não tem)."""
    return round(math.erfc(abs(z) / math.sqrt(2)), 4)


def _resumo_grupo(linhas):
    """n, contagem por desfecho, win hipotético e retorno médio por horizonte."""
    n = len(linhas)
    r = {"n": n, "alvo": 0, "stop": 0, "aberto": 0, "win": None,
         "n_resolvido": 0, "ret_1h": None, "ret_4h": None, "ret_24h": None, "fluxo_medio": None}
    if not n:
        return r
    for l in linhas:
        r[l["desfecho"]] = r.get(l["desfecho"], 0) + 1
    r["n_resolvido"] = r["alvo"] + r["stop"]
    if r["n_resolvido"]:
        r["win"] = round(r["alvo"] / r["n_resolvido"] * 100, 1)
    for h in ("1h", "4h", "24h"):
        # retorno assinado pela DIREÇÃO do sinal: um SHORT que caiu é retorno positivo
        rets = [(1 if l["direcao"] == "LONG" else -1) * (l["preco_" + h] / l["preco"] - 1) * 100
                for l in linhas if l.get("preco_" + h) and l.get("preco")]
        if rets:
            r["ret_" + h] = round(sum(rets) / len(rets), 3)
    fl = [l["fluxo_comprador"] for l in linhas if l.get("fluxo_comprador") is not None]
    if fl:
        r["fluxo_medio"] = round(sum(fl) / len(fl), 1)
    return r


def relatorio_fluxo(min_amostra=100):
    """Compara o desfecho hipotético dos sinais de TENDÊNCIA que o portão de fluxo deixou
    passar contra os que ele rejeitou.

    Só entram sinais de `tipo='tendencia'` — a reversão nem chega ao portão (é contrarian,
    `signal_engine.confirmado`), e misturá-la compararia populações diferentes.
    Só entram sinais com desfecho marcado: sem desfecho não há o que comparar.

    NÃO é P&L. É comparação de SINAL: o mesmo contrafactual (stop = a distância do
    `stop_sugerido`, alvo = a mesma distância espelhada = 1R) medido em candle de 5m, sem
    fill, sem taxa e sem funding — nos dois grupos, com a mesma régua.
    """
    with conectar() as c:
        linhas = [dict(r) for r in c.execute(
            "SELECT status,direcao,preco,preco_1h,preco_4h,preco_24h,desfecho,fluxo_comprador "
            "FROM sinais WHERE desfecho IS NOT NULL AND tipo='tendencia'")]
    passou = _resumo_grupo([l for l in linhas if l["status"] != "rejeitado_fluxo"])
    rejeit = _resumo_grupo([l for l in linhas if l["status"] == "rejeitado_fluxo"])

    delta = z = p = None
    if passou["win"] is not None and rejeit["win"] is not None:
        delta = round(passou["win"] - rejeit["win"], 1)
        # teste z de duas proporções sobre os resolvidos (alvo/stop) — só pra dizer se o
        # delta sobrevive ao ruído amostral. Não corrige dependência entre sinais da mesma
        # moeda/hora: é um piso de exigência, não um selo de significância.
        n1, n2 = passou["n_resolvido"], rejeit["n_resolvido"]
        p1, p2 = passou["alvo"] / n1, rejeit["alvo"] / n2
        pool = (passou["alvo"] + rejeit["alvo"]) / (n1 + n2)
        ep = math.sqrt(pool * (1 - pool) * (1 / n1 + 1 / n2))     # erro padrao da diferenca
        if ep > 0:
            z = round((p1 - p2) / ep, 2)
            p = _erfc_p(z)

    if min(passou["n"], rejeit["n"]) < min_amostra:
        veredito = (f"amostra insuficiente ({passou['n']} passaram / {rejeit['n']} rejeitados; "
                    f"o card pede >={min_amostra} de cada) — nao concluir nada ainda")
    elif delta is None:
        veredito = "sem desfechos resolvidos (todos 'aberto') — contrafactual nao discrimina"
    elif p is not None and p > 0.05:
        veredito = (f"delta {delta:+.1f} p.p. nao se distingue de ruido (p={p}) — "
                    "o portao ainda nao mostrou valor")
    elif delta > 0:
        veredito = f"o portao TEM valor: quem passou acerta {delta:+.1f} p.p. a mais (p={p})"
    else:
        veredito = f"o portao e RUIDO ou pior: quem passou acerta {delta:+.1f} p.p. (p={p})"

    return {"passou": passou, "rejeitado": rejeit, "delta_win": delta, "z": z, "p": p,
            "min_amostra": min_amostra, "veredito": veredito,
            "nota": "comparacao de SINAL (candle, 1R espelhado), nao de P&L; empate na mesma vela conta stop"}



# ---------- [P2-11] prova de regressao ----------
# Escrita aqui, dentro do modulo, e nao num script solto, porque prova que nao esta no
# repositorio nao e reexecutavel: a onda 1 rodou provas otimas que ninguem conseguiu
# repetir. Roda contra banco TEMPORARIO e sem rede.
#
#     python db.py prova          # 18 asseracoes; exit 1 se qualquer uma falhar
#
# As consultas de `guarda_risco` aparecem aqui como STRING LITERAL de proposito: elas
# moram em `simulador.py`, que nao e territorio deste card. Copia-las e o unico jeito de
# provar o plano de consulta delas sem editar aquele arquivo -- e se alguem mudar a
# consulta la sem mudar a copia aqui, a prova deixa de valer; e para isso que este
# comentario existe.
Q_GUARDA_EQUITY = "SELECT equity_total FROM equity WHERE substr(ts,1,10)=? ORDER BY rowid ASC LIMIT 1"
Q_GUARDA_RANGE = "SELECT equity_total FROM equity WHERE ts >= ? AND ts < ? ORDER BY rowid ASC LIMIT 1"
Q_GUARDA_TRADES = "SELECT COALESCE(SUM(pnl_reais),0) FROM trades WHERE substr(fechado_em,1,10)=?"
Q_METRICAS_DIA = "SELECT MAX(rowid) mr, equity_total e FROM equity GROUP BY substr(ts,1,10) ORDER BY mr"
Q_METRICAS_EQ = "SELECT equity_total FROM equity ORDER BY rowid"


def _plano(c, q, p=()):
    """EXPLAIN QUERY PLAN em uma linha - a unica coisa que prova uso de indice."""
    return " | ".join(r["detail"] for r in c.execute("EXPLAIN QUERY PLAN " + q, p))


def _prova_p2_11(dias=365):
    global DB
    import sys, tempfile, time
    DB = os.path.join(tempfile.mkdtemp(), "prova_p2_11.db")     # nunca toca no de producao
    ok = fail = 0

    def check(nome, cond, detalhe=""):
        nonlocal ok, fail
        print(("  PASSA  " if cond else "  FALHA  ") + nome + ("" if cond else "  <- " + str(detalhe)))
        if cond:
            ok += 1
        else:
            fail += 1

    def indices():
        with conectar() as c:
            return sorted(r["name"] for r in c.execute(
                "SELECT name FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'"))

    # ---------- idempotencia da migracao: PROVADA rodando duas vezes, nao afirmada
    init_db()
    ix1 = indices()
    init_db()                                   # 2a rodada no MESMO banco, ja com esquema
    ix2 = indices()
    # [A-1] A expectativa era a LISTA LITERAL de tres nomes, e ela envelheceu calada: o [EX-1]
    # acrescentou `idx_ordens_status` ao `INDICES` e ninguem veio aqui. A prova passou a falhar
    # na `main`, e como `tests/test_provas_existentes.py` a roda por subprocesso, a suite
    # INTEIRA ficava vermelha por um numero desatualizado -- o pior tipo de vermelho, o que
    # ensina a ignorar o vermelho.
    #
    # O conserto nao e trocar 3 por 4: seria a mesma linha esperando envelhecer de novo. A
    # expectativa passa a ser DERIVADA do `INDICES`, que e a declaracao, e a pergunta que a
    # prova faz muda para a que importa -- "tudo que foi DECLARADO foi de fato CRIADO no
    # banco?". Essa e a que pega migracao que nao rodou, e ela nao envelhece.
    #
    # E a derivacao sozinha seria tautologica (apagar um indice do `INDICES` continuaria
    # passando), entao o piso fica explicito em `ESPERADOS`: os indices de que o sistema
    # DEPENDE, com o motivo de cada um. Some um deles e a prova quebra. A lista cresce por
    # decisao de quem acrescenta indice; ela nunca precisa ser corrigida por quem so o declarou.
    declarados = sorted(re.findall(r"CREATE INDEX IF NOT EXISTS (\w+)", " ".join(INDICES)))
    ESPERADOS = [
        "idx_cfg_aud_chave",    # [F-15] "quando esta chave mudou": filtro + ordem num indice so
        "idx_equity_dia",       # baseline do dia da trava diaria (indice de EXPRESSAO)
        "idx_equity_ts",        # janelas da poda e da curva de equity
        "idx_ordens_status",    # [EX-1] varredura de ordens pendentes a cada ciclo de 15s
        "idx_trades_fechado",   # cooldown do auto-trader e metricas por dia
    ]
    check("init_db roda 2x sem quebrar e sem duplicar indice",
          ix1 == ix2 and len(ix1) == len(declarados), str(ix1) + " vs " + str(ix2))
    check("todo indice DECLARADO em INDICES foi criado no banco", ix1 == declarados,
          str(ix1) + " vs declarados " + str(declarados))
    check("e nenhum indice de que o sistema depende sumiu",
          all(nome in ix1 for nome in ESPERADOS), str(ix1))

    # ---------- dado sintetico de 1 ano: 1 snapshot a cada 15s, como o worker grava
    agora = datetime(2026, 8, 22, 12, 0, 0)     # instante FIXO: prova nao depende do relogio
    ini = agora - timedelta(days=dias)
    n = dias * 24 * 3600 // 15
    print("  ... gerando %d linhas de equity (%d dias a cada 15s)" % (n, dias))
    t0 = time.time()
    with conectar() as c:
        c.execute("PRAGMA synchronous=OFF")     # so na prova: o banco e descartavel
        c.executemany("INSERT INTO equity(ts,banca,equity_total) VALUES(?,?,?)",
                      ((str(ini + timedelta(seconds=15 * i)), 1000.0, 1000.0 + i * 0.001)
                       for i in range(n)))
    print("      %.1fs" % (time.time() - t0))

    dia_hoje = str(agora.date())
    with conectar() as c:
        antes_ultimo = c.execute("SELECT MAX(ts) FROM equity").fetchone()[0]
        antes_dias = c.execute("SELECT COUNT(DISTINCT substr(ts,1,10)) FROM equity").fetchone()[0]
        antes_1o_hoje = c.execute(Q_GUARDA_EQUITY, (dia_hoje,)).fetchone()[0]

    # ---------- planos de consulta (o antes/depois completo esta no relatorio do card)
    with conectar() as c:
        planos = [("guarda_risco/equity  ", _plano(c, Q_GUARDA_EQUITY, (dia_hoje,))),
                  ("guarda_risco/equity R", _plano(c, Q_GUARDA_RANGE, (dia_hoje, dia_hoje + "z"))),
                  ("guarda_risco/trades  ", _plano(c, Q_GUARDA_TRADES, (dia_hoje,))),
                  ("metricas/eq_diario   ", _plano(c, Q_METRICAS_DIA)),
                  ("metricas/curva equity", _plano(c, Q_METRICAS_EQ))]
    for nome, pl in planos:
        print("      " + nome + " : " + pl)
    for nome, pl in planos[:2] + planos[3:4]:
        check("EXPLAIN " + nome.strip() + " usa indice", "INDEX" in pl, pl)

    # ---------- a poda: a contagem estabiliza, e ela e CONVERGENTE
    t0 = time.time()
    r1 = podar_equity(agora)
    print("  ... poda 1: %.1fs %s" % (time.time() - t0, r1))
    t0 = time.time()
    r2 = podar_equity(agora)
    print("  ... poda 2: %.1fs %s" % (time.time() - t0, r2))
    # 48h a 15s  +  (90d - 48h) a 5min  +  o que passou de 90d a 1h
    esperado = (EQUITY_H_CHEIA * 240
                + max(0, min(dias * 24, EQUITY_D_5MIN * 24) - EQUITY_H_CHEIA) * 12
                + max(0, dias - EQUITY_D_5MIN) * 24)
    check("poda estabiliza a contagem no esperado (+-2%)",
          abs(r1["depois"] - esperado) <= esperado * 0.02,
          "%d vs esperado ~%d" % (r1["depois"], esperado))
    check("poda e convergente: a 2a rodada nao remove nada", r2["removidas"] == 0, str(r2))
    check("poda e idempotente: mesma contagem nas duas rodadas", r1["depois"] == r2["depois"])

    with conectar() as c:
        depois_ultimo = c.execute("SELECT MAX(ts) FROM equity").fetchone()[0]
        depois_dias = c.execute("SELECT COUNT(DISTINCT substr(ts,1,10)) FROM equity").fetchone()[0]
        depois_1o_hoje = c.execute(Q_GUARDA_EQUITY, (dia_hoje,)).fetchone()[0]
        n_48h = c.execute("SELECT COUNT(*) FROM equity WHERE ts >= ?",
                          (str(agora - timedelta(hours=EQUITY_H_CHEIA)),)).fetchone()[0]
        n_meio = c.execute("SELECT COUNT(*) FROM equity WHERE ts >= ? AND ts < ?",
                           (str(agora - timedelta(days=EQUITY_D_5MIN)),
                            str(agora - timedelta(hours=EQUITY_H_CHEIA)))).fetchone()[0]
    check("poda preserva o ponto mais recente", depois_ultimo == antes_ultimo,
          str(antes_ultimo) + " -> " + str(depois_ultimo))
    check("poda preserva o baseline da trava diaria (1o ponto de hoje)",
          depois_1o_hoje == antes_1o_hoje, str(antes_1o_hoje) + " -> " + str(depois_1o_hoje))
    check("poda nao perde nenhum DIA (metricas/eq_diario intacta)", depois_dias == antes_dias,
          "%d -> %d" % (antes_dias, depois_dias))
    check("as 48h recentes mantem resolucao cheia (15s)", n_48h == EQUITY_H_CHEIA * 240,
          "%d != %d" % (n_48h, EQUITY_H_CHEIA * 240))
    check("a faixa do meio cai para ~1 ponto/5min",
          abs(n_meio - (EQUITY_D_5MIN * 24 - EQUITY_H_CHEIA) * 12) <= 2, str(n_meio))

    # ---------- /estado passa a ver a historia inteira, nao ~2h
    def span_h(serie):
        return (datetime.fromisoformat(serie[-1]["ts"])
                - datetime.fromisoformat(serie[0]["ts"])).total_seconds() / 3600

    t0 = time.time()
    serie = serie_equity()
    ms = (time.time() - t0) * 1000
    print("  ... serie_equity(): %d pontos em %.1f ms" % (len(serie), ms))
    check("serie_equity cobre a historia inteira, nao ~2h", span_h(serie) > (dias - 2) * 24,
          "%.1f h" % span_h(serie))
    check("serie_equity termina no ponto mais recente", serie[-1]["ts"] == depois_ultimo)
    curta = serie_equity(max_linhas=500)
    check("serie_equity respeita o teto de RAM", len(curta) <= 500, str(len(curta)))
    check("serie_equity rareada ainda termina no ponto mais recente",
          curta[-1]["ts"] == depois_ultimo, str(curta[-1]["ts"]))
    check("serie_equity rareada RAREIA, nao CORTA a historia", span_h(curta) > (dias - 2) * 24,
          "%.1f h" % span_h(curta))

    print("\n  %d passaram, %d falharam" % (ok, fail))
    return 1 if fail else 0


if __name__ == "__main__":
    import sys
    try:                                   # console do Windows em cp1252 mutila o acento
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    if len(sys.argv) > 1 and sys.argv[1] == "prova":
        sys.exit(_prova_p2_11())
    init_db()
    with conectar() as c:
        tabelas = [r["name"] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print("Banco criado em:", DB)
    print("Tabelas:", tabelas)
    print("Banca:", get_banca())
    print("Config:", get_config())
