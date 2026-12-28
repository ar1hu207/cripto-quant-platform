"""
Sprint 1 - Engine de Sinais. Varre as criptos AO VIVO (preço real Binance),
pontua a convicção de cada oportunidade (trend + ADX + rompimento + RSI + volume)
e grava os sinais no banco. Esses sinais alimentam a fila de "confirmar trade".

Rodar:  python signal_engine.py               (loop)
        python signal_engine.py --once        (uma varredura)
        python signal_engine.py --desfechos   ([Q-4] marca desfecho hipotético agora)
        python signal_engine.py --relatorio   ([Q-4] portão de fluxo: passou x rejeitado)
        python signal_engine.py --cronometro  ([F-13] cronometra um ciclo do worker, COM rede)
        python signal_engine.py --cronometro --repetir 2   (o 2o ciclo ja e o REGIME: [F-10])
"""
import statistics
import sys
import threading
import time
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass
import pandas as pd

import db
from logbot import log
import mercado
import alvos
import barrados
import dvol
import execucao
import exaustao
import liquidacoes
import nota
import tendencia
import termometro
import virada
from scoring import preparar, pontuar, pontuar_reversao

ex = mercado.ex_spot                # [memoria] o cliente do processo, nao uma copia (~110 MB cada)


# ---------------------------------------------------- [F-10] cache de velas ate o fechamento

_velas_cache = {}       # (ativo, tf) -> {"raw": [...], "ate_ms": instante em que a vela fecha}
_VELAS_MAX = 200        # teto de entradas; a grade viva usa 72 (24 ativos x 3 TFs)


def _velas(ativo, tf, limite):
    """Candles de `ativo`/`tf`, servidos do cache enquanto a vela em formacao nao fechar.

    ISTO NAO E UMA APROXIMACAO -- e uma igualdade, e o argumento e o que autoriza o cache a
    existir sem config para desliga-lo:

      * `analisa()` le o indice `i = len-2` (a ultima vela FECHADA) e, do `i+1`, **so o
        timestamp de abertura**. `avaliar_saida()` le `i` e `i-1`, tambem fechadas.
      * Todo indicador de `indicadores.py` e causal (EMA, ATR, ADX, RSI, Donchian, Bollinger
        sao janelas para tras), entao o valor em `i` nao depende de `i+1`.
      * Vela fechada e imutavel, e o timestamp de ABERTURA da vela em formacao e constante
        durante todo o periodo dela.

    Logo, dentro de um mesmo periodo de vela, refazer a requisicao devolve dados que produzem
    **exatamente o mesmo sinal**. O que a rede trazia de novo a cada 15 s era o OHLC da vela em
    formacao -- e nenhum dos dois consumidores olha para ele, de proposito (e o repaint).

    Quem PRECISA da vela em formacao e o `analise()` (a tela de analise le `df.iloc[-1]`), e por
    isso ele continua chamando `ex.fetch_ohlcv` direto. Nao e esquecimento: cachear ali
    congelaria o preco do painel.

    Serve fatia (`raw[-limite:]`) e nunca janela maior que a pedida: `avaliar_saida` calcula os
    indicadores sobre 120 velas, e entregar 200 mudaria o warmup e portanto o numero -- seria
    trocar "mesma resposta mais barata" por "resposta diferente", que e outro card.

    Falha de rede nao vira dado velho: a excecao sobe, exatamente como antes.
    """
    agora_ms = time.time() * 1000
    ent = _velas_cache.get((ativo, tf))
    if ent and agora_ms < ent["ate_ms"] and len(ent["raw"]) >= limite:
        return ent["raw"][-limite:]
    # pede pelo menos a maior janela ja pedida deste par: o scan quer 200 e o gestor de saida
    # 120, e guardar a menor faria o scan refazer a requisicao que o cache existe para poupar.
    pedir = max(limite, len(ent["raw"]) if ent else 0)
    raw = ex.fetch_ohlcv(ativo, timeframe=tf, limit=pedir)
    if raw:
        if len(_velas_cache) >= _VELAS_MAX:      # a grade e limitada (api.py capa em 60 pares),
            for k in [k for k, v in _velas_cache.items() if agora_ms >= v["ate_ms"]]:
                del _velas_cache[k]              # mas mudar `ativos` no painel troca as chaves
        _velas_cache[(ativo, tf)] = {
            "raw": raw, "ate_ms": raw[-1][0] + TF_MIN.get((tf or "").strip(), 15) * 60_000}
    return raw[-limite:] if len(raw) > limite else raw


def analisa(ativo, tf):
    """Avalia AMBAS as estratégias (tendência + reversão) pra um ativo/timeframe.
    Retorna LISTA de sinais candidatos (cada um com tipo e tf)."""
    raw = _velas(ativo, tf, 200)
    df = preparar(pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"]))
    i = len(df) - 2               # candle FECHADO (o último, -1, ainda está em formação = repaint)
    if i < 60:
        return []
    c = float(df["close"].iloc[i])
    # instante em que esse preço foi impresso = abertura do candle seguinte (o em formação).
    # [Q-4] ancora o desfecho hipotético aqui, e não na hora do scan: num sinal de 1h o scan
    # pode acontecer 59 min depois do fechamento, e o contrafactual começaria de um preço morto.
    vela_ms = int(df["timestamp"].iloc[i + 1])
    out = []
    for fn in (pontuar, pontuar_reversao):              # mesma pontuação do backtest + reversão
        p = fn(df, i)
        if p is None or p["conviccao"] == 0:
            continue
        stop = c * (1 - p["direcao"] * p["stop_dist"])
        out.append(dict(ativo=ativo, tf=tf, tipo=p["tipo"],
                        direcao="LONG" if p["direcao"] == 1 else "SHORT",
                        conviccao=p["conviccao"], motivos=p["motivos"],
                        preco=mercado.arred_preco(c), stop_sugerido=mercado.arred_preco(stop),
                        adx=p["adx"], n_fatores=p["n_fatores"], vela_ms=vela_ms))
    return out


# [P2-9] Marca do sinal que passou SEM a checagem de fluxo. O portao so roda se `book()`
# devolveu dados; quando nao devolve, a garantia deixa de existir e isso precisa ficar
# ESCRITO no sinal — e a unica coisa que o auto-trader consegue ler depois (ele nao ve o
# ciclo do scan). Constante em vez de literal solto porque `autotrader.py` a le.
MOTIVO_FLUXO_ND = "fluxo n/d"


def confirmado(s, ativo, cfg):
    """Portões de confirmação — DIFERENTES por estratégia.
    TENDÊNCIA: exige ADX alto + confluência + fluxo a favor.
    REVERSÃO: exige mercado LATERAL (ADX baixo); é contrarian (não exige fluxo).

    [G3] `s["barrado_por"]` diz qual corte barrou (nota, adx, fatores); só a gravação lê."""
    min_conv = float(cfg.get("min_conviccao", 55))
    if s["conviccao"] < min_conv:
        s["barrado_por"] = "nota"
        return False, f"convicção {s['conviccao']:.0f} < {min_conv:.0f}"

    if s.get("tipo") == "reversao":
        if str(cfg.get("reversao_ativa", "0")) not in ("1", "true", "True"):
            return False, "reversão desativada (não validada no backtest)"
        adx_max = float(cfg.get("adx_max_rev", 22))
        if s.get("adx", 0) > adx_max:            # reversão só faz sentido em range
            s["barrado_por"] = "adx"
            return False, f"mercado em tendência (ADX {s.get('adx', 0):.0f} > {adx_max:.0f}) — reversão arriscada"
        if s.get("n_fatores", 0) < 2:
            s["barrado_por"] = "fatores"
            return False, "confluência fraca"
        return True, "confirmado (reversão)"

    # tendência
    adx_min = float(cfg.get("adx_min", 25))
    min_fatores = int(float(cfg.get("min_fatores", 3)))
    if s.get("adx", 0) < adx_min:                # precisa de TENDÊNCIA
        s["barrado_por"] = "adx"
        return False, f"sem tendência (ADX {s.get('adx', 0):.0f} < {adx_min:.0f})"
    if s.get("n_fatores", 0) < min_fatores:
        s["barrado_por"] = "fatores"
        return False, f"só {s.get('n_fatores', 0)} confirmações (min {min_fatores})"
    if str(cfg.get("exigir_fluxo", "1")) in ("1", "true", "True"):
        bk = mercado.book(ativo)
        if bk:
            fc = bk["fluxo_comprador"]
            s["fluxo_comprador"] = fc        # [Q-4] medido: vale pros DOIS grupos, não só pro rejeitado
            if s["direcao"] == "LONG" and fc < 50:
                s["rejeitado_por"] = "fluxo"
                return False, f"fluxo contra o LONG ({fc:.0f}% comprador)"
            if s["direcao"] == "SHORT" and fc > 50:
                s["rejeitado_por"] = "fluxo"
                return False, f"fluxo contra o SHORT ({fc:.0f}% comprador)"
            s["motivos"] += f", fluxo {fc:.0f}% taker"
        else:
            # [P2-9] book indisponivel (rede, exchange fora, book vazio) = portao PULADO.
            # Decisao registrada na §4b do plano: opcao B — passa ANOTADO e medido, em vez de
            # rejeitar (fail-closed secaria a fila inteira numa instabilidade prolongada).
            # A degradacao vira dado em dois lugares: no sinal (motivos, que o auto-trader le)
            # e no contador do ciclo (ultimo_scan, que o /status publica).
            s["fluxo_indisponivel"] = True
            s["motivos"] += f", {MOTIVO_FLUXO_ND}"
            ultimo_scan["fluxo_indisponivel"] += 1
    return True, "confirmado"


# [F-14] sinal_id -> tf do sinal (string crua; "" = não achado). Memoizável sem invalidação
# porque o TF de um sinal é imutável: ele é gravado no INSERT do scan e nunca reescrito.
_tf_por_sinal = {}
_TF_SINAL_MAX = 500


def tf_da_posicao(pos, cfg):
    """[F-14] O timeframe em que a posição NASCEU — não o `timeframe` primário do painel.

    O scanner varre `timeframes` (hoje `5m,15m,1h`) e grava o TF em cada sinal, mas o gestor
    de saída lia sempre `cfg["timeframe"]` (15m). Uma posição aberta por sinal de 1 h era
    vigiada em velas de 15 min: RSI, EMA20/50 e "perdeu a EMA" passavam a significar outra
    coisa: o ruído de 15 min pedindo a saída de uma tese de 1 h, e a tendência de 1 h invisível
    justamente para quem precisava dela. A regra que fica: a saída olha o mesmo gráfico em que
    a entrada foi decidida.

    Sinal sem TF gravado (linha antiga, coluna NULL) e posição sem `sinal_id` (aberta à mão,
    pela rota da API) caem no `timeframe` da config — que é exatamente o que faziam antes.

    O memo guarda o fato imutável ("" = não achado) e NUNCA o default: resolver o default a
    cada chamada é o que faz uma troca de `timeframe` no painel valer na hora para as posições
    sem TF próprio, em vez de ficar congelada no valor de quando a posição foi vista primeiro.
    """
    padrao = (cfg.get("timeframe") or "15m").strip() or "15m"
    sid = pos.get("sinal_id")
    if not sid:
        return padrao
    if sid not in _tf_por_sinal:
        try:
            with db.conectar() as con:
                r = con.execute("SELECT tf FROM sinais WHERE id=?", (sid,)).fetchone()
        except Exception:
            return padrao                      # banco indisponível não vira TF errado gravado
        if len(_tf_por_sinal) >= _TF_SINAL_MAX:
            _tf_por_sinal.clear()              # teto simples: o mapa é derivável a qualquer hora
        _tf_por_sinal[sid] = ((r["tf"] or "").strip() if r else "")
    return _tf_por_sinal[sid] or padrao


def _verdade_cfg(v):
    return str(v).strip().lower() in ("1", "true", "sim", "on")


def _plano_do_bot(pos, cfg):
    """[RJ-1] O que o bot VAI fazer com esta posição, em R: (r_agora, texto, stop_em_R).

    Por que existe: o painel gritava "🟢 REALIZAR JÁ" a +5% de ROE (~0,33R na A) com qualquer
    cruzamento de EMA20 e o bot não realizava -- com o trailing ligado, quem fecha o vencedor é
    o trailing/TP, não o gestor de saída (`autotrader.auto_executar`, passo 1). O T39 mediu a
    ordem literal em 45 meses: R$10k → R$40, e 49% dos trades que ela fecha chegariam a +3R. O
    rótulo passa a dizer o que acontece de verdade, na unidade do stop.

    R = distância entrada→`stop_abertura` (imutável, a mesma do trailing em R). Sem ela (posição
    antiga, ou aberta à mão), r_agora é None e quem chama volta ao ROE."""
    d = 1 if pos.get("direcao") == "LONG" else -1
    e, sa = pos.get("entrada"), pos.get("stop_abertura")
    px = pos.get("preco_atual") or e
    r1 = abs(float(e) - float(sa)) if (e and sa) else 0.0
    if not r1 or not px:
        r_agora = stop_r = None
    else:
        r_agora = d * (float(px) - float(e)) / r1
        st = pos.get("stop")
        stop_r = d * (float(st) - float(e)) / r1 if st else None

    trail_on = _verdade_cfg(cfg.get("trailing_ativo", "1"))
    if (_verdade_cfg(cfg.get("auto_trade", "0")) and not trail_on
            and _verdade_cfg(cfg.get("auto_fechar_saida", "1"))):
        return r_agora, "o bot realiza neste ciclo", stop_r      # a única config em que ele fecha

    partes = []
    tp = alvos.cfg_tp(cfg)
    plano = alvos.ler(pos) if tp["on"] else None
    if plano:
        i, t = alvos.proximo(plano)
        niveis = plano.get("niveis", [])
        if t is not None:
            partes.append(f"TP{i + 1} em {t['r']:.1f}R")
            if plano.get("resto_livre"):
                partes.append("resto sem teto")          # [TP-2] o último alvo não é meta final
            elif i < len(niveis) - 1:
                partes.append(f"meta final {niveis[-1]['r']:.1f}R")
    if plano and tp["zero_caminho"] and stop_r is not None and stop_r < 0:      # [TP-6]
        partes.append(f"stop no 0x0 a {tp['zero_caminho'] * 100:.0f}% do caminho até o TP1")
    if trail_on and str(cfg.get("trailing_unidade", "R")).strip() == "R" and r_agora is not None:
        arma = float(cfg.get("trailing_arma_r", 3) or 3)
        if stop_r is not None and stop_r >= 0:
            partes.append(f"stop travado em {stop_r:+.1f}R")
        else:
            partes.append(f"trailing arma em {arma:g}R")
    elif trail_on:
        partes.append("trailing por preço")
    if not partes:
        partes.append("stop vigente")
    return r_agora, "o bot segura: " + " · ".join(partes), stop_r


def avaliar_saida(pos, cfg=None):
    """Gestor de saída ativa: olha cada posição ABERTA e sugere fechar quando
    (a) já tem lucro razoável E (b) a tendência está revertendo / o fluxo virou.
    Retorna dict com nível (forte/lucro/alvo/risco/ok), ação e ROE%. None se warmup."""
    cfg = cfg or db.get_config()
    ativo, direcao = pos["ativo"], pos["direcao"]
    valor = pos.get("valor_reais") or 1
    roe = (pos.get("pnl") or 0) / valor * 100
    alvo = float(cfg.get("alvo_roe", 5))
    tf = tf_da_posicao(pos, cfg)               # [F-14] o TF da ENTRADA, não o primário
    try:
        raw = _velas(ativo, tf, 120)
        df = preparar(pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"]))
    except Exception:
        return None
    i = len(df) - 2               # candle FECHADO (evita repaint no aviso de saída)
    rsi_n, rsi_p = df["rsi"].iloc[i], df["rsi"].iloc[i - 1]
    er, el = df["ema_r"].iloc[i], df["ema_l"].iloc[i]
    c, cp = df["close"].iloc[i], df["close"].iloc[i - 1]
    if pd.isna(rsi_n) or pd.isna(er) or pd.isna(el):
        return None

    sinais = []
    if direcao == "LONG":
        if rsi_p >= 68 and rsi_n < rsi_p:
            sinais.append("RSI revertendo do topo")
        if cp >= er and c < er:
            sinais.append("perdeu a EMA20")
        if er < el:
            sinais.append("tendência virou de baixa")
    else:  # SHORT
        if rsi_p <= 32 and rsi_n > rsi_p:
            sinais.append("RSI revertendo do fundo")
        if cp <= er and c > er:
            sinais.append("recuperou a EMA20")
        if er > el:
            sinais.append("tendência virou de alta")
    bk = mercado.book(ativo)
    if bk:
        fc = bk["fluxo_comprador"]
        if direcao == "LONG" and fc < 45:
            sinais.append(f"fluxo virou vendedor ({fc:.0f}%)")
        elif direcao == "SHORT" and fc > 55:
            sinais.append(f"fluxo virou comprador ({fc:.0f}%)")

    motivos = ", ".join(sinais)
    # [RJ-1] O NÍVEL não muda (o auto-fechar do autotrader e o botão do painel leem dele); muda
    # só o TEXTO, que antes mandava realizar a +5% de ROE e o bot não realizava. Ver _rotulo_saida.
    r_agora, plano, stop_r = _plano_do_bot(pos, cfg)
    ganho = f"{r_agora:+.1f}R" if r_agora is not None else f"{roe:+.1f}%"
    if roe >= alvo and sinais:
        nivel, acao = "forte", f"🔎 {ganho} e reversão no {tf} — {motivos} · {plano}"
    elif roe > 1 and sinais:
        nivel, acao = "lucro", f"💰 {ganho}, reversão começando no {tf} — {motivos} · {plano}"
    elif roe >= alvo:
        nivel, acao = "alvo", f"🎯 {ganho} · {plano}"
    elif sinais and roe < 0:
        stop = f" · stop em {stop_r:+.1f}R" if stop_r is not None else ""
        nivel, acao = "risco", f"⚠️ Reversão contra a posição ({ganho}) — {motivos}{stop}"
    else:
        nivel, acao = "ok", None
    return {"posicao_id": pos["id"], "ativo": ativo, "roe": round(roe, 2),
            "r": round(r_agora, 2) if r_agora is not None else None,
            "nivel": nivel, "acao": acao}


def analise(ativo, tf="15m", limite=200):
    """Candles + séries dos indicadores (EMA20/50, Bollinger) + snapshot (RSI/ADX/etc)
    + leitura em texto do cenário. Pro modo 'analisar sinal' da UI.

    [F-10] Unico consumidor de candle que NAO passa pelo `_velas`, e e deliberado: o snapshot
    le `df.iloc[-1]`, a vela em FORMACAO. E a tela onde o dono olha o preco de agora -- servir
    do cache congelaria o painel ate a vela fechar. Nao esta no ciclo do worker: roda por
    clique, nao a cada 15 s."""
    raw = ex.fetch_ohlcv(ativo, timeframe=tf, limit=limite)
    df = preparar(pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"]))

    def serie(col):
        return [{"time": int(t // 1000), "value": round(float(v), 8)}
                for t, v in zip(df["timestamp"], df[col]) if pd.notna(v)]

    r = df.iloc[-1]
    g = lambda v: round(float(v), 8) if pd.notna(v) else None
    snap = {"preco": g(r["close"]),
            "rsi": round(float(r["rsi"]), 1) if pd.notna(r["rsi"]) else None,
            "adx": round(float(r["adx"]), 1) if pd.notna(r["adx"]) else None,
            "ema20": g(r["ema_r"]), "ema50": g(r["ema_l"]),
            "bb_up": g(r["bb_up"]), "bb_mid": g(r["bb_mid"]), "bb_lo": g(r["bb_lo"])}
    tend = "alta" if (snap["ema20"] or 0) > (snap["ema50"] or 0) else "baixa"
    forte = (snap["adx"] or 0) >= 25
    if pd.notna(r["bb_up"]) and r["close"] >= r["bb_up"]:
        pos = "no TOPO da banda (sobrecomprado)"
    elif pd.notna(r["bb_lo"]) and r["close"] <= r["bb_lo"]:
        pos = "no FUNDO da banda (sobrevendido)"
    else:
        pos = "no meio do range"
    leitura = (f"Tendência de {tend} ({'forte' if forte else 'fraca'} — ADX {snap['adx']}). "
               f"Preço {pos}. RSI {snap['rsi']}.")
    return {"ema20": serie("ema_r"), "ema50": serie("ema_l"), "bb_up": serie("bb_up"),
            "bb_mid": serie("bb_mid"), "bb_lo": serie("bb_lo"), "snapshot": snap, "leitura": leitura}


# Saúde do último scan. Sem isto, uma falha total de rede/exchange fica invisível: o loop
# do worker completa "com sucesso" (o except de cada moeda engolia tudo num print) e o
# /status reporta 0 erros enquanto o bot está cego. Foi exatamente o que aconteceu quando
# a Binance devolveu 451 para o IP da VM.
ultimo_scan = {"ts": None, "total": 0, "ok": 0, "falhas": 0, "ultimo_erro": None,
               # [P2-9] quantos sinais do ciclo passaram sem a checagem de fluxo
               # (book indisponivel). Zero e a operacao normal; qualquer numero aqui
               # e portao anunciado que nao rodou. Aparece sozinho no /status: o
               # endpoint devolve este dicionario inteiro sob a chave "scan".
               "fluxo_indisponivel": 0,
               # [P2-15] `ultimo_erro` e do scan CORRENTE (zerado a cada varredura);
               # `ultimo_erro_historico` nunca e zerado. Sao a mesma string com dois
               # significados, e o bug era um campo so servindo aos dois: depois de uma
               # varredura 100% verde o /status seguia exibindo o erro de horas atras como
               # se fosse de agora. Separar e o que deixa limpar um sem perder o outro.
               "ultimo_erro_historico": None}


REJEITADO_FLUXO = "rejeitado_fluxo"      # [Q-4] status fora da fila: nenhuma consulta de
                                         # pendentes/auto-trader o lê (todas filtram status='novo')
HORIZONTE_H = 24                         # janela do desfecho hipotético
HORIZONTE_MS = HORIZONTE_H * 3600 * 1000
DESFECHOS_POR_SCAN = 6                   # teto de fetch extra por varredura (o scan já faz ~72)

# [P1-9] Janela de vida de um sinal, em VELAS do proprio timeframe. Um sinal de 5m e um de 4h
# nao envelhecem no mesmo relogio: fixar "60 min" trataria os dois igual. 4 velas e exatamente
# o horizonte que o front ja chama de "expirou — sinal antigo, reavalie" (statusEntrada, em
# web/index.html), entao o banco passa a concordar com o que o painel mostra em vez de
# contradize-lo. Nao vira config: acrescentar chave exigiria `db.CONFIG_PADRAO` e o catalogo do
# POST /config, que sao territorio de outro agente nesta onda.
JANELA_VELAS = 4
TF_MIN = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
          "1h": 60, "2h": 120, "4h": 240, "6h": 360, "12h": 720, "1d": 1440}


def janela_min(tf):
    """Janela do sinal em minutos. TF desconhecido cai no 15m (o `timeframe` padrao)."""
    return JANELA_VELAS * TF_MIN.get((tf or "").strip(), 15)


def _repetido(con, s, ativo, tf, status, ts):
    """Dedupe por ativo+tf+tipo DENTRO da própria linhagem de status, e DENTRO da janela.

    A fila e o log de rejeição não se enxergam: cada um compara com o último da SUA espécie.
    Sem essa separação, uma rejeição gravada viraria o "último sinal" de ativo+tf+tipo e
    mudaria quando a fila aceita um sinal novo — efeito colateral proibido pelo card ([Q-4]
    exige zero impacto na fila) e colisão direta com o dedupe do [P1-9].

    [P1-9] `ts >= corte` é o que separa "spam" de "condição que ainda está lá". O comparador é
    string porque `ts` é `str(pd.Timestamp)` (naive, São Paulo — CLAUDE.md §1) e o formato
    ISO ordena lexicograficamente; converter a coluna aqui só desligaria índice futuro.
    """
    lado = "= ?" if status == REJEITADO_FLUXO else "<> ?"
    corte = str(pd.Timestamp(ts) - pd.Timedelta(minutes=janela_min(tf)))
    ult = con.execute("SELECT direcao,conviccao FROM sinais WHERE ativo=? AND tf=? AND tipo=? "
                      f"AND IFNULL(status,'novo') {lado} AND ts >= ? ORDER BY id DESC LIMIT 1",
                      (ativo, tf, s["tipo"], REJEITADO_FLUXO, corte)).fetchone()
    # mudou de direção, convicção variou >=10, ou é o primeiro -> não é repetido
    return not (ult is None or ult["direcao"] != s["direcao"]
                or abs(s["conviccao"] - ult["conviccao"]) >= 10)


def _anotar_diario(s, ativo):
    """[CD-1] Anota no sinal o estado do DIÁRIO do ativo (`rsi_d1`, `ret7_d1`, `ret1_d1`). Não decide nada.

    Roda ANTES de abrir a conexão do `_gravar`, porque a primeira leitura do dia de cada ativo
    é uma requisição (`tendencia` guarda o resto do dia UTC): rede não fica dentro de
    transação. Falha de rede aqui NÃO pode custar o sinal -- é o contrário do filtro [TD-1],
    onde não saber o lado é motivo para não abrir. Uma anotação que derrubasse a varredura
    trocaria um dado de pesquisa pela fila inteira; sem ela o sinal sai com as duas colunas
    NULL, que é ausência de medição e não zero."""
    try:
        ctx = tendencia.contexto(ativo)
    except Exception as e:
        log(f"[CD-1] diário de {ativo} indisponível, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")
        return
    s["rsi_d1"], s["ret7_d1"], s["ret1_d1"] = ctx["rsi"], ctx["ret7"], ctx.get("ret1")


def _anotar_virada(s, ativo):
    """[VIR-B] Anota no sinal em que ponto da virada o DIÁRIO do ativo está (`fase_d1`) e, quando
    há tentativa de fundo viva, as marcas de exaustão da mínima dela (`marcas_d1`: as letras de
    `virada.MARCAS` presentes, "" quando nenhuma). Não decide nada.

    Roda logo DEPOIS do [CD-1] e lê o diário que ele acabou de buscar (`buscar=False`): esta
    anotação nunca gasta requisição nem espera timeout. Se o diário não veio para ele, não vem
    para ela, e as duas colunas saem NULL. Falha na conta também não custa o sinal.

    Existe porque a medição de 04/12 (VIRADA-FILTRO, fora do repo) achou que a VENDA do bot com
    tentativa de fundo forte viva (duas marcas ou mais) rendeu −0,104R em 2023-26 e −0,202R em
    2020-22, o único grupo de venda negativo nas duas janelas, com intervalo cruzando o zero: não
    passou como regra. O juiz que sobra é o registro ao vivo, e ele só julga o que foi gravado.

    A versão-sintoma, que não foi feita: barrar a venda (ou liberar a compra antes do d1) direto
    daqui. Liberar a compra não repete entre as janelas (+0,377R e −0,015R); barrar a venda é a
    chave que pode nascer DEPOIS, desligada, e ela leria estas colunas."""
    try:
        lt = virada.do_dia(ativo, buscar=False)
        if lt is None:
            return
        s["fase_d1"] = lt["fase"]
        if lt["marcas"] is not None:
            s["marcas_d1"] = "".join(lt["marcas"])
    except Exception as e:
        log(f"[VIR-B] virada de {ativo} não calculada, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")


def _anotar_mercado(s, ativo):
    """[MKT-1] Anota no sinal a leitura de mercado da aba Mercado (`termometro.py`): Fear & Greed,
    primária do BTC, funding de 30 dias do ativo e o z da sardinha e da baleia na hora antes do
    fechamento da vela. Não decide nada.

    Cada leitura cai sozinha: falha de uma não custa as outras, nem o sinal (sem ela a coluna sai
    NULL, que é ausência de medição). A rede aqui é a do dia (Fear & Greed de hora em hora, a
    primária e o funding uma vez por dia UTC por moeda) e a da sardinha (uma vez por hora por moeda,
    só quando há sinal): nada disso roda a cada ciclo.

    Existe porque estas leituras estão na tela do dono, e o histórico de quase todas já foi gasto
    (comprar o medo extremo, funding extremo, primária no corte de 07/12). A sardinha é a exceção:
    passou como filtro no T9, e o filtro é card próprio, que nasce desligado e é do dono. A
    versão-sintoma, não feita: ler qualquer destas colunas numa regra de entrada agora."""
    try:
        fg = termometro.fear_greed()
        s["fg"] = fg["valor"] if fg else None
    except Exception as e:
        log(f"[MKT-1] Fear & Greed indisponível, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")
    try:
        s["primaria"] = termometro.primaria_btc()["estado"]
    except Exception as e:
        log(f"[MKT-1] primária do BTC indisponível, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")
    try:
        s["funding30"] = termometro.funding30(ativo)
    except Exception as e:
        log(f"[MKT-1] funding de 30d de {ativo} indisponível, sinal sem anotação: "
            f"{type(e).__name__}: {str(e)[:100]}")
    z = termometro.z_posicao(ativo, ref_ms=s.get("vela_ms"))     # não levanta
    s["z_sardinha"], s["z_baleia"] = z["z_sardinha"], z["z_baleia"]


def _anotar_parede(s, ativo):
    """[SR-3] Anota no sinal a distância, em R, ao nível intacto do 4h mais próximo à frente
    (`alvos.parede_r`). Não decide nada.

    Mesma disciplina do [CD-1]: roda fora da transação do `_gravar` (as velas de 4h podem ser
    uma requisição -- `_velas` serve do cache até a vela em formação fechar, então é uma por
    ativo a cada 4 horas), e falha aqui NÃO custa o sinal: grava NULL e segue.

    Existe porque o T58 (19/11) achou, DEPOIS de olhar a tabela, que entrar com o nível intacto
    mais próximo a 2R ou mais rendeu pior nas duas janelas e nos dois lados. Corte achado
    olhando não vira regra; vira coluna, e o registro ao vivo julga."""
    try:
        raw4 = _velas(ativo, "4h", 310)
        s["parede_4h"] = alvos.parede_r(raw4, s["direcao"], s["preco"], s["stop_sugerido"],
                                         time.time() * 1000)
    except Exception as e:
        log(f"[SR-3] 4h de {ativo} indisponível, sinal sem parede: {type(e).__name__}: {str(e)[:100]}")


def _anotar_dvol(s):
    """[DV-1] Anota no sinal o percentil do DVOL de ontem (`dvol.contexto`). Não decide nada: só
    a chave `auto_dvol_corte` lê a coluna, e ela nasce desligada.

    Mesma disciplina do [CD-1]: fora da transação do `_gravar` (a primeira leitura do dia UTC é
    uma requisição à Deribit; o resto do dia sai do cache), e falha aqui NÃO custa o sinal --
    grava NULL e segue. Uma anotação que derrubasse a varredura trocaria um dado de pesquisa
    pela fila inteira."""
    try:
        s["dvol_pct"] = dvol.contexto()["pct"]
    except Exception as e:
        log(f"[DV-1] DVOL indisponível, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")


# [VR-1] Volume relativo da última hora. Os números são os do C4 medido no T72/T73 (30 dias de
# normal, mínimo de 20 dias de dado); mudá-los muda o que a coluna significa.
VOL_JANELA_DIAS = 30
VOL_MIN_HORAS = 20 * 24
_M5_MS, _H1_MS, _DIA_MS = 300_000, 3_600_000, 86_400_000


def volume_relativo(raw5, raw1h, agora_ms):
    """[VR-1] O C4 do T72: volume das 12 últimas velas de 5m FECHADAS dividido pela mediana do
    volume horário (velas de 1h inteiras dentro de [S − 30 dias, S), com S = abertura da primeira
    das 12). Puro, só com vela fechada até `agora_ms`. None = sem medição: menos de 12 velas,
    as 12 não contíguas (buraco), menos de 20 dias de horas, ou mediana zero. Nunca zero no lugar
    de ausência."""
    f5 = [v for v in raw5 if v[0] + _M5_MS <= agora_ms]
    if len(f5) < 12:
        return None
    ult = f5[-12:]
    S = ult[0][0]
    if ult[-1][0] - S != 11 * _M5_MS:
        return None
    num = sum(float(v[5]) for v in ult)
    ini = S - VOL_JANELA_DIAS * _DIA_MS
    horas = [float(v[5]) for v in raw1h if v[0] >= ini and v[0] + _H1_MS <= S]
    if len(horas) < VOL_MIN_HORAS:
        return None
    med = statistics.median(horas)
    return round(num / med, 4) if med > 0 else None


def _velas_volume(ativo):
    """[VR-1] As velas que a anotação de volume lê: 5m (as 12 da última hora + a em formação) e
    1h (31 dias e pouco). Função à parte para a suíte trocar só esta leitura (tests/conftest.py)."""
    return _velas(ativo, "5m", 14), _velas(ativo, "1h", 760)


def _anotar_volume(s, ativo):
    """[VR-1] Anota no sinal o volume da última hora contra o normal do ativo (`vol_rel`). Não
    decide nada.

    Existe por causa do T72/T73 (21/11): depois de uma queda forte (véspera ≤ −5%), o SHORT do bot
    numa hora de volume muito acima do normal rendeu −0,35/−0,40R nas duas janelas -- é vender a
    capitulação --, mas como guia de lado geral o volume não passou, e não sobrou histórico virgem
    para provar. O juiz que resta é o registro ao vivo, e ele só julga o que foi gravado.

    Mesma disciplina do [CD-1]: fora da transação do `_gravar` (as velas são no máximo duas
    requisições por ativo -- `_velas` serve do cache até a vela em formação fechar), e falha aqui
    NÃO custa o sinal: grava NULL e segue.

    A versão-sintoma, que não foi feita: um veto "não vende em volume alto depois de queda". Foi
    medido como pista, não como regra, e o dono pediu indicador que escolha lado, não veto."""
    try:
        raw5, raw1h = _velas_volume(ativo)
        s["vol_rel"] = volume_relativo(raw5, raw1h, time.time() * 1000)
    except Exception as e:
        log(f"[VR-1] volume de {ativo} indisponível, sinal sem anotação: {type(e).__name__}: {str(e)[:100]}")


# [AG-1] O "normal" de um ativo são os sinais ANTERIORES dele: até AGITACAO_JANELA velas de sinal
# do mesmo ativo+tf+tipo, e no mínimo AGITACAO_MIN. São os dois números com que a medida foi
# feita em 18/11 (mediana dos 200 sinais anteriores, mínimo de 30). Não são config de usuário:
# mudá-los muda o que `atr_rel` significa, e coluna gravada com outra janela não se compara com
# a de antes.
AGITACAO_JANELA = 200
AGITACAO_MIN = 30


def _dist_stop(preco, stop):
    """Distância relativa preço→stop de um sinal, ou None se não há geometria medível."""
    try:
        preco, stop = float(preco), float(stop)
    except (TypeError, ValueError):
        return None
    if preco <= 0 or stop <= 0 or preco == stop:
        return None
    return abs(preco - stop) / preco


def _agitacao(con, s, ativo, tf):
    """[AG-1] Quão agitado o ativo está contra o normal DELE, no instante do sinal.

    A distância do stop do sinal é `k x ATR / preço` (`scoring`: k = 3 na tendência, 2,5 na
    reversão), então a razão entre duas distâncias do mesmo tipo é a razão entre os ATR% -- e
    por isso a conta sai das colunas que `sinais` já tem, sem coluna de ATR e valendo desde o
    primeiro dia para o histórico que o banco já guarda. Devolve a distância deste sinal
    dividida pela mediana da distância nas velas de sinal anteriores do mesmo ativo+tf+tipo.

    Uma vela conta UMA vez: o mesmo candle costuma aparecer nas duas linhagens (fila e
    rejeitado por fluxo) e de novo quando a convicção varia, e contá-lo três vezes puxaria a
    mediana para ele. A vela do próprio sinal fica de fora pelo mesmo motivo -- senão a rejeição
    gravada um minuto antes entraria no "normal" do sinal que a sucede. Linha sem `vela_ms`
    (anterior ao [Q-4], ou gravada por teste) conta sozinha.

    None = não há normal ainda (menos de AGITACAO_MIN velas) ou o sinal não tem geometria. É
    ausência de medição, e quem lê a coluna trata como "sem bandeira", nunca como calmo."""
    dist = _dist_stop(s.get("preco"), s.get("stop_sugerido"))
    if dist is None:
        return None
    vela, vistas, dists = s.get("vela_ms"), set(), []
    for r in con.execute(
            "SELECT preco, stop_sugerido, vela_ms FROM sinais WHERE ativo=? AND tf=? AND tipo=? "
            "ORDER BY id DESC LIMIT ?", (ativo, tf, s["tipo"], 3 * AGITACAO_JANELA)):
        v = r["vela_ms"]
        if v is not None:
            if v == vela or v in vistas:
                continue
            vistas.add(v)
        d = _dist_stop(r["preco"], r["stop_sugerido"])
        if d is not None:
            dists.append(d)
            if len(dists) >= AGITACAO_JANELA:
                break
    if len(dists) < AGITACAO_MIN:
        return None
    return round(dist / statistics.median(dists), 4)


def _gravar(con, ts, s, ativo, tf, status, rejeicao):
    """INSERT único pros dois grupos — a mesma linha, o mesmo dedupe, só o status muda.
    É o que permite comparar os dois depois sem discutir se a amostragem foi diferente.

    [AG-1] A agitação é calculada AQUI, e não no scan como o [CD-1], por dois motivos: ela só lê
    o banco (não há rede para tirar de dentro da transação), e `pesquisa/backtest_portfolio`
    chama esta função direto -- anotando aqui, o backtest grava a mesma coluna que o vivo e a
    chave `auto_agitacao_corte` pode ser medida lá sem código novo. Antes do INSERT, para o
    sinal não entrar no próprio normal. Falha na conta não custa o sinal: grava NULL e segue."""
    try:
        atr_rel = _agitacao(con, s, ativo, tf)
    except Exception as e:
        log(f"[AG-1] agitação de {ativo} {tf} não calculada, sinal sem anotação: "
            f"{type(e).__name__}: {str(e)[:100]}")
        atr_rel = None
    con.execute("INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,stop_sugerido,"
                "status,vela_ms,fluxo_comprador,rejeicao,rsi_d1,ret7_d1,atr_rel,parede_4h,dvol_pct,ret1_d1,vol_rel,"
                "nota,fase_d1,marcas_d1,fg,primaria,funding30,z_sardinha,z_baleia,dx) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, ativo, tf, s["tipo"], s["direcao"], s["conviccao"], s["motivos"],
                 s["preco"], s["stop_sugerido"], status, s.get("vela_ms"),
                 s.get("fluxo_comprador"), rejeicao, s.get("rsi_d1"), s.get("ret7_d1"), atr_rel,
                 s.get("parede_4h"), s.get("dvol_pct"), s.get("ret1_d1"), s.get("vol_rel"),
                 s.get("nota"), s.get("fase_d1"), s.get("marcas_d1"), s.get("fg"), s.get("primaria"),
                 s.get("funding30"), s.get("z_sardinha"), s.get("z_baleia"), s.get("dx")))


def _desfecho(sinal, velas):
    """Desfecho HIPOTÉTICO de um sinal contra candle de 5m, na janela de 24h.

    Contrafactual declarado: stop = a distância do `stop_sugerido` (3xATR), alvo = a MESMA
    distância espelhada (1R). 1R simétrico porque sob passeio aleatório o acerto é 50% — é o
    nulo certo pra comparar dois grupos. Empate na mesma vela conta como STOP (5m não ordena
    o que aconteceu dentro dela; o viés fica no lado pessimista, igual pros dois grupos).
    Não é P&L: sem fill, sem taxa, sem funding, sem alavancagem.
    """
    ini = sinal["vela_ms"]
    velas = [v for v in velas if ini <= v[0] <= ini + HORIZONTE_MS]
    if len(velas) < 12:                     # menos de 1h de mercado: não dá pra marcar nada
        return None
    d = 1 if sinal["direcao"] == "LONG" else -1
    entrada = float(sinal["preco"])
    dist = abs(entrada - float(sinal["stop_sugerido"]))
    if entrada <= 0 or dist <= 0:
        return None
    stop, alvo = entrada - d * dist, entrada + d * dist
    saida = "aberto"
    for t, o, h, l, c, v in velas:
        bateu_stop = (l <= stop) if d == 1 else (h >= stop)
        bateu_alvo = (h >= alvo) if d == 1 else (l <= alvo)
        if bateu_stop:
            saida = "stop"
            break
        if bateu_alvo:
            saida = "alvo"
            break

    def fechamento(horas):
        ate = ini + horas * 3600 * 1000
        antes = [v for v in velas if v[0] <= ate]
        return round(float(antes[-1][4]), 8) if antes else None

    return {"desfecho": saida, "preco_1h": fechamento(1),
            "preco_4h": fechamento(4), "preco_24h": fechamento(24)}


def marcar_desfechos(limite=DESFECHOS_POR_SCAN, agora_ms=None):
    """[Q-4] Job leve do worker: marca o desfecho hipotético dos sinais já VENCIDOS.

    Roda sobre os DOIS grupos — quem passou e quem o fluxo rejeitou — com a mesma régua.
    Medir só o rejeitado não responderia nada: o grupo que passou virou trade com política de
    saída própria (auto-saida/trailing), e comparar isso com um contrafactual seria comparar
    duas coisas diferentes. Só pega sinal que já completou 24h de mercado: aí uma única
    chamada de candles resolve stop, alvo e os três horizontes de uma vez.
    """
    agora = agora_ms if agora_ms is not None else int(time.time() * 1000)
    with db.conectar() as con:
        pend = [dict(r) for r in con.execute(
            "SELECT id,ativo,direcao,preco,stop_sugerido,vela_ms FROM sinais "
            "WHERE desfecho IS NULL AND vela_ms IS NOT NULL AND vela_ms <= ? "
            "ORDER BY vela_ms LIMIT ?", (agora - HORIZONTE_MS, limite))]
    feitos = 0
    for r in pend:
        try:                                    # 289 velas de 5m = 24h05 a partir do sinal
            velas = ex.fetch_ohlcv(r["ativo"], timeframe="5m", since=int(r["vela_ms"]), limit=289)
        except Exception as e:
            log(f"desfecho falhou {r['ativo']} #{r['id']}: {type(e).__name__}: {e}", "error")
            continue
        d = _desfecho(r, velas)
        if not d:
            continue
        with db.conectar() as con:
            con.execute("UPDATE sinais SET desfecho=?,desfecho_ts=?,preco_1h=?,preco_4h=?,preco_24h=? "
                        "WHERE id=?", (d["desfecho"], str(pd.Timestamp.now()), d["preco_1h"],
                                       d["preco_4h"], d["preco_24h"], r["id"]))
        feitos += 1
    return feitos


def expirar_sinais(agora=None):
    """[P1-9] Fecha a outra ponta da janela: sinal 'novo' mais velho que ela vira 'expirado'.

    Sem isto, a janela do dedupe deixaria a fila DUPLICADA — o candidato novo entra, e o
    pendente de ontem continua lá, com preço e stop de ontem, disputando o mesmo ativo. O
    painel já desenhava "expirou — reavalie", mas só na tela: no banco o registro seguia
    'novo' para sempre, e `/estado.pendentes` e o pool do auto-trader são consultas ao banco,
    não à tela.

    Roda por TF porque a janela é por TF. `status='novo'` é o único alvo: 'confirmado',
    'pulado' e 'rejeitado_fluxo' são histórico, e reescrevê-los apagaria o que o [Q-4] mede.
    """
    agora = pd.Timestamp(agora) if agora is not None else pd.Timestamp.now()
    n = 0
    with db.conectar() as con:
        tfs = [r[0] for r in con.execute(
            "SELECT DISTINCT IFNULL(tf,'') FROM sinais WHERE status='novo'")]
        for tf in tfs:
            corte = str(agora - pd.Timedelta(minutes=janela_min(tf)))
            n += con.execute("UPDATE sinais SET status='expirado' WHERE status='novo' "
                             "AND IFNULL(tf,'')=? AND ts < ?", (tf, corte)).rowcount
    return n


_scan_lock = threading.Lock()


def scan():
    """Uma varredura por vez. O worker varre a cada 60 s e o `POST /scan` varre a pedido; os
    dois no mesmo instante passavam, cada um, pelo dedupe (`_repetido` lê, `_gravar` escreve,
    com rede no meio do laço) vendo a fila vazia, e gravavam o MESMO sinal duas vezes: dois
    'novo' do mesmo ativo disputando a fila, e o contador `ultimo_scan` pisado pelos dois. Quem
    chega em segundo espera e varre depois; aí o dedupe já enxerga o que o primeiro gravou.

    Lock de processo, e não transação: o que precisa de exclusão é o par ler-gravar inteiro, e
    há um só processo escrevendo neste banco (a conta B tem o dela)."""
    with _scan_lock:
        return _varrer()


def _varrer():
    cfg = db.get_config()
    ativos = [a.strip() for a in cfg["ativos"].split(",") if a.strip()]
    tfs = [t.strip() for t in cfg.get("timeframes", cfg.get("timeframe", "15m")).split(",") if t.strip()]
    ts = str(pd.Timestamp.now())
    # [P2-15] `ultimo_erro=None` entra aqui: o scan zera ts/total/ok/falhas mas nao zerava
    # o erro, e por isso o painel de saude nao distinguia problema atual de memoria.
    ultimo_scan.update(ts=ts, total=0, ok=0, falhas=0, fluxo_indisponivel=0,
                       ultimo_erro=None)                                   # zera a cada varredura
    try:
        # [P1-9] limpeza ANTES da varredura: o que for gravado agora nasce dentro da janela.
        # Job local e barato, mas segue a regra do `marcar_desfechos`: nunca derruba o scan.
        #
        # O comentário original dizia "o auto-trader roda logo depois, no mesmo ciclo" — e o
        # [P2-15] mudou isso na mesma onda: o scan passou a rodar DEPOIS do bloco do ciclo, e o
        # auto-trader agora lê a fila limpa no ciclo SEGUINTE (15s). Não há lacuna de
        # comportamento, e vale registrar por quê: o auto-trader já filtra por
        # `auto_freshness_min` (12 min), e a janela de expiração é maior que isso em todo TF em
        # uso (5m→20, 15m→60, 1h→240). Sinal expirável já era sinal não-fresco antes de chegar
        # aqui. Só num TF de 1m (janela 4 min < 12 min) os dois discordariam — e aí a discordância
        # já existiria de qualquer jeito, porque a expiração é periódica e não contínua.
        expirados = expirar_sinais(ts)
        if expirados:
            log(f"[P1-9] {expirados} sinal(is) 'novo' expirados (fora da janela)")
    except Exception as e:
        log(f"expirar_sinais falhou: {e}", "error")
    resultados, novos = [], 0
    barr = barrados.Registro(cfg)               # [G3] só grava; desligado não faz nada
    for a in ativos:
        for tf in tfs:                                   # alargamento: varre cada timeframe
            ultimo_scan["total"] += 1
            try:
                sigs = analisa(a, tf)                    # tendência + reversão
                ultimo_scan["ok"] += 1
            except Exception as e:
                ultimo_scan["falhas"] += 1
                ultimo_scan["ultimo_erro"] = f"{a} {tf}: {type(e).__name__}: {str(e)[:140]}"
                ultimo_scan["ultimo_erro_historico"] = f"{ts} {ultimo_scan['ultimo_erro']}"
                log(f"scan falhou {a} {tf}: {e}", "error")
                continue
            for s in sigs:
                resultados.append(s)
                ok, motivo_rej = confirmado(s, a, cfg)
                if not ok:
                    s["rejeicao"] = motivo_rej
                    barr.ver(s, motivo_rej)
                    if s.get("rejeitado_por") == "fluxo":
                        # [Q-4] a rejeição por fluxo é o único dado que valida o portão, e ela
                        # só existe agora: não há book/taker histórico pra reconstruir depois.
                        _anotar_diario(s, a)             # [CD-1] os DOIS grupos, como o fluxo
                        _anotar_virada(s, a)             # [VIR-B] idem, sobre o mesmo diário
                        _anotar_parede(s, a)             # [SR-3] idem
                        _anotar_dvol(s)                  # [DV-1] idem
                        _anotar_volume(s, a)             # [VR-1] idem
                        _anotar_mercado(s, a)            # [MKT-1] idem
                        nota.anotar(s)                   # [NT-1] idem
                        with db.conectar() as con:
                            if not _repetido(con, s, a, tf, REJEITADO_FLUXO, ts):
                                _gravar(con, ts, s, a, tf, REJEITADO_FLUXO, motivo_rej)
                    continue
                _anotar_diario(s, a)                     # [CD-1] anota; não filtra
                _anotar_virada(s, a)                     # [VIR-B] anota; não filtra
                _anotar_parede(s, a)                     # [SR-3] anota; não filtra
                _anotar_dvol(s)                          # [DV-1] anota; não filtra
                _anotar_volume(s, a)                     # [VR-1] anota; não filtra
                _anotar_mercado(s, a)                    # [MKT-1] anota; não filtra
                nota.anotar(s)                           # [NT-1] anota; não filtra
                with db.conectar() as con:
                    if not _repetido(con, s, a, tf, "novo", ts):
                        _gravar(con, ts, s, a, tf, "novo", None)
                        novos += 1
    # [G3] depois do laço: as anotações dos sinais gravados já encheram os caches que ele lê
    barr.gravar(ts, str(pd.Timestamp.now()), _velas_cache, _agitacao, volume_relativo,
                janela_min)
    novos += _varrer_exaustao(cfg, ativos, tfs, ts)
    try:
        marcar_desfechos()          # job leve do worker: nunca pode derrubar a varredura
    except Exception as e:
        log(f"marcar_desfechos falhou: {e}", "error")
    return resultados, novos


def _varrer_exaustao(cfg, ativos, tfs, ts):
    """[DX-1] O decisor de exaustão, depois da tendência e com os mesmos gráficos. Só com
    `dx_ativo` ligado; na conta que opera em corretora a chave só liga no servidor
    (`api._troca_motor`). Cada moeda tem o seu try: uma falha (rede, diário) custa só
    aquela moeda, como no laço de cima. O gatilho barrado por cascata é GRAVADO com status
    `barrado_liq`, que o auto-trader não lê: é o registro de quantas vezes a antimanipulação agiu,
    e o desfecho de 24 h dele diz se ela acertou."""
    if not _verdade(cfg.get("dx_ativo")):
        # [SC-1] A saída por cascata também lê o coletor: com ela ligada ele fica de pé mesmo
        # sem o decisor.
        if str(cfg.get("sc_modo", "off")) in ("sombra", "ativo"):
            liquidacoes.iniciar(ativos)
        else:
            liquidacoes.parar()
        return 0
    liquidacoes.iniciar(ativos)
    exaustao.pre_carregar(ativos, tfs)
    novos = 0
    for a in ativos:
        for tf in tfs:
            try:
                s = exaustao.analisa(a, tf)
            except Exception as e:
                log(f"[DX-1] decisor falhou {a} {tf}: {type(e).__name__}: {str(e)[:140]}")
                continue
            if s is None:
                continue
            _anotar_diario(s, a)
            _anotar_virada(s, a)
            _anotar_mercado(s, a)
            status = s.pop("status")
            with db.conectar() as con:
                if not _repetido(con, s, a, tf, status, ts):
                    _gravar(con, ts, s, a, tf, status, s.get("rejeicao"))
                    novos += status == "novo"
    return novos


def _verdade(v):
    return str(v) in ("1", "true", "True")


def run(once=False, intervalo=60):
    db.init_db()
    print("ENGINE DE SINAIS | varrendo ao vivo (preço real Binance)\n")
    while True:
        res, novos = scan()
        res.sort(key=lambda x: -x["conviccao"])
        print(f"[{pd.Timestamp.now().strftime('%H:%M:%S')}] {len(res)} ativos varridos | "
              f"{novos} sinais novos gravados")
        for s in res[:8]:
            print(f"   {s['ativo']:<10} {s.get('tf',''):<4} {s.get('tipo','')[:4]:<5} {s['direcao']:<6} "
                  f"conv {s['conviccao']:>3}  {s['motivos']}")
        if once:
            break
        time.sleep(intervalo)


def imprimir_relatorio_fluxo():
    """[Q-4] Imprime a comparação passou x rejeitado pelo portão de fluxo.
    Fica aqui como comando pra não depender de endpoint: `api.py` é território de outro
    agente nesta onda, e o número da pesquisa tem que ser obtenível sem subir a API."""
    r = db.relatorio_fluxo()
    print("PORTAO DE FLUXO — validacao prospectiva [Q-4]\n")
    print(f"{'grupo':<12}{'n':>5}{'alvo':>6}{'stop':>6}{'aberto':>8}{'win%':>8}"
          f"{'ret1h%':>9}{'ret4h%':>9}{'ret24h%':>9}{'fluxo%':>9}")
    for nome in ("passou", "rejeitado"):
        g = r[nome]
        f = lambda v: "-" if v is None else f"{v}"
        print(f"{nome:<12}{g['n']:>5}{g['alvo']:>6}{g['stop']:>6}{g['aberto']:>8}"
              f"{f(g['win']):>8}{f(g['ret_1h']):>9}{f(g['ret_4h']):>9}"
              f"{f(g['ret_24h']):>9}{f(g['fluxo_medio']):>9}")
    d = r["delta_win"]
    print(f"\ndelta win (passou - rejeitado): {'-' if d is None else f'{d:+.1f} p.p.'}"
          f"   z={r['z']}  p={r['p']}")
    print(f"veredito: {r['veredito']}")
    print(f"nota: {r['nota']}")
    return r


# ============================================================ [F-13] o cronometro do ciclo

class _Espiao:
    """Envelope de um cliente ccxt que CONTA as chamadas de rede sem mudar nenhuma.

    Delega tudo por `__getattr__` em vez de reimplementar a API do ccxt: o que interessa medir
    e o numero de IDAS A REDE, e uma lista branca que ficasse velha silenciaria justamente a
    chamada nova. Os metodos fora de `_REDE` passam intactos e nao sao contados -- `market()`,
    `milliseconds()` e afins nao saem da maquina.
    """
    _REDE = ("fetch_ohlcv", "fetch_ticker", "fetch_tickers", "fetch_order_book",
             "fetch_trades", "fetch_funding_rate", "fetch_funding_rates",
             "fetch_funding_rate_history")

    def __init__(self, alvo, contador):
        self._alvo, self._contador = alvo, contador

    def __getattr__(self, nome):
        attr = getattr(self._alvo, nome)
        if nome not in self._REDE:
            return attr

        def contando(*a, **k):
            self._contador[nome] = self._contador.get(nome, 0) + 1
            return attr(*a, **k)
        return contando


def _espioes(contador):
    """Troca os clientes ccxt dos tres modulos do ciclo por espioes. Devolve o restaurador.

    Sao cinco NOMES e, desde o [memoria] (2026-09-24), dois objetos: `signal_engine.ex` e
    `simulador.ex` apontam para `mercado.ex_spot`, e `simulador.ex_fut` para `mercado.ex_fut`.
    Cada modulo chama pelo SEU nome, e o espiao e posto por nome -- trocar so um deixaria de
    contar as chamadas feitas pelos outros, um numero MENOR que o real justamente na conta que
    existe para expor o excesso.
    """
    import simulador
    alvos = [(sys.modules[__name__], "ex"), (simulador, "ex"), (simulador, "ex_fut"),
             (mercado, "ex_spot"), (mercado, "ex_fut")]
    originais = [(m, n, getattr(m, n)) for m, n in alvos]
    for m, n, o in originais:
        setattr(m, n, _Espiao(o, contador))

    def restaurar():
        for m, n, o in originais:
            setattr(m, n, o)
    return restaurar


def _semear_posicoes(n):
    """n posicoes abertas nos primeiros n ativos da config, no preco de agora.

    Preco real (1 `fetch_tickers`, colhido FORA do cronometro) porque o objeto medido e o custo
    de marcar posicao viva: uma entrada inventada poderia cair do lado errado do stop e fechar a
    posicao no primeiro ciclo, e ai o cronometro mediria um ciclo que nao existe. Stop e
    alavancagem folgados (metade do preco, 2x) para que nada dispare durante a medicao.
    """
    ativos = [a.strip() for a in db.get_config()["ativos"].split(",") if a.strip()][:n]
    precos = mercado.precos(ativos)
    with db.conectar() as con:
        for a in ativos:
            p = precos.get(a)
            if not p:
                continue
            con.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,"
                        "stop,stop_abertura,risco_abertura,preco_atual,pnl,aberto_em,status,"
                        "conviccao) VALUES(?,'LONG',?,50,2,?,?,25,?,0,?,'aberta',70)",
                        (a, p, p * 0.5, p * 0.5, p, str(pd.Timestamp.now())))
    return ativos


def cronometrar(n_pos=5, com_scan=True):
    """[F-13] Cronometra UM ciclo do worker COM REDE, e conta as requisicoes de cada etapa.

        python signal_engine.py --cronometro                    (5 posicoes, com scan)
        python signal_engine.py --cronometro --pos 3 --sem-scan

    Por que com rede e nao com duble: a hipotese do F-13 e sobre TEMPO DE PAREDE, e o tempo de
    parede de um ciclo que so faz requisicao E o round-trip. Um duble mediria o custo do Python,
    que nao e o que estoura o ciclo. O preco disso e que o numero varia com a latencia de quem
    roda -- por isso o cronometro imprime tambem a CONTAGEM de requisicoes, que e determinista e
    esta travada em teste, e a mediana medida por requisicao, para o leitor refazer a conta na
    latencia dele.

    Banco TEMPORARIO (`db.DB` reapontado, restaurado no `finally`) e somente endpoints publicos
    de leitura da Binance: nao toca `trading.db`, nao manda ordem, nao le chave.

    Reproduz o corpo de `api.worker()` etapa por etapa em vez de chama-lo: o worker e um
    `while True` com `sleep`, e `api.py` nao e territorio deste card. `POLL_ATUALIZAR` e
    `INTERVALO_SCAN` sao IMPORTADOS de la, e nao recopiados, para que o teto contra o qual se
    compara nao vire uma segunda fonte da cadencia.
    """
    import os
    import tempfile
    import simulador
    from api import POLL_ATUALIZAR, INTERVALO_SCAN    # local: `api` importa este modulo

    original = db.DB
    db.DB = os.path.join(tempfile.mkdtemp(prefix="cronometro_"), "cronometro.db")
    contador = {}
    restaurar = _espioes(contador)
    try:
        db.init_db()
        ativos = _semear_posicoes(n_pos)
        contador.clear()          # a colheita de precos da semeadura NAO e do ciclo
        # ...e o CACHE dela tambem nao. `mercado._tickers` guarda 5 s por ativo, e a semeadura
        # acabou de cotar os mesmos ativos: sem esvaziar, o `atualizar()` medido comecaria
        # quente e mostraria 0 requisicoes. O worker nunca esta nesse estado -- o ciclo dele
        # e de 15 s para cima, entao a cotacao de um ciclo sempre venceu no seguinte. Medir
        # quente seria medir um regime que nao existe.
        mercado._tcache.clear()
        cfg = db.get_config()
        tfs = [t.strip() for t in cfg.get("timeframes", cfg["timeframe"]).split(",") if t.strip()]
        n_ativos = len([a for a in cfg["ativos"].split(",") if a.strip()])
        print("[F-13] CRONOMETRO DO CICLO DO WORKER")
        print("  ciclo do worker: %ss   scan a cada: %ss" % (POLL_ATUALIZAR, INTERVALO_SCAN))
        print("  posicoes abertas: %d   grade do scan: %d ativos x %d tf = %d pares\n"
              % (len(ativos), n_ativos, len(tfs), n_ativos * len(tfs)))

        etapas = []
        acum = {"t": 0.0}

        def etapa(nome, fn):
            antes = sum(contador.values())
            t = time.perf_counter()
            fn()
            dt = time.perf_counter() - t
            reqs = sum(contador.values()) - antes
            etapas.append((nome, dt, reqs))
            acum["t"] += dt
            print("  %-34s%8.2fs   %4d req" % (nome, dt, reqs))

        etapa("simulador.processar_ordens()", simulador.processar_ordens)
        etapa("simulador.atualizar()", simulador.atualizar)
        abertas = db.listar("posicoes", 50, "WHERE status='aberta'")
        etapa("avaliar_saida() x %d" % len(abertas), lambda: [avaliar_saida(p) for p in abertas])
        t_sem_scan, r_sem_scan = acum["t"], sum(r for _, _, r in etapas)
        if com_scan:
            etapa("signal_engine.scan()", scan)

        print()
        print("  CICLO SEM SCAN  %8.2fs   %4d req   (teto %ss) %s"
              % (t_sem_scan, r_sem_scan, POLL_ATUALIZAR,
                 "ESTOURA" if t_sem_scan > POLL_ATUALIZAR else "cabe"))
        if com_scan:
            print("  CICLO COM SCAN  %8.2fs   %4d req   (teto %ss) %s"
                  % (acum["t"], sum(contador.values()), POLL_ATUALIZAR,
                     "ESTOURA" if acum["t"] > POLL_ATUALIZAR else "cabe"))
        reqs = sum(contador.values())
        if reqs:
            print("\n  mediana por requisicao: %.0f ms (medida AQUI; na VM e outra -- "
                  "refaca a conta com a sua)" % (acum["t"] / reqs * 1000))
        print("  por metodo: " + ", ".join("%s=%d" % kv for kv in sorted(contador.items())))
        return {"etapas": etapas, "requisicoes": dict(contador),
                "s_sem_scan": t_sem_scan, "s_com_scan": acum["t"] if com_scan else None}
    finally:
        restaurar()
        db.DB = original


if __name__ == "__main__":
    if "--relatorio" in sys.argv:
        db.init_db()
        imprimir_relatorio_fluxo()
    elif "--desfechos" in sys.argv:
        db.init_db()
        print(f"{marcar_desfechos(limite=200)} desfechos marcados")
    elif "--cronometro" in sys.argv:
        n = int(sys.argv[sys.argv.index("--pos") + 1]) if "--pos" in sys.argv else 5
        # `--repetir 2` e o que mede o [F-10]: o primeiro ciclo enche o cache de velas, o
        # segundo e o REGIME -- e regime e o que o worker faz 5.760 vezes por dia.
        vezes = int(sys.argv[sys.argv.index("--repetir") + 1]) if "--repetir" in sys.argv else 1
        for _volta in range(vezes):
            if _volta:
                print()
            cronometrar(n_pos=n, com_scan="--sem-scan" not in sys.argv)
    else:
        run(once="--once" in sys.argv)
