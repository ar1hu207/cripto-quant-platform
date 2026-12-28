"""[SC-1] Saída por cascata contra: fecha ANTES do stop a posição perdedora que está sendo varrida.

Pedido do dono em 11/12/2026, depois do flush da abertura de Nova York (11:30 SP): os shorts que o
bot abriu no fundo do pavio viram o repique liquidar os vendidos (o coletor do DX-1 gravou 2,2 M
USD de shorts liquidados no BTC entre 12:25 e 13:35, contra 0,28 M de longs). A pergunta dele: em
vez de um stop engessado, o bot perceber que o movimento contra é cascata de liquidação e reagir.
Duas decisões dele: a regra AGE na conta A (junto com o DX-1, sabendo que o placar da A passa a
misturar as duas), e a única reação permitida é SAIR antes do stop. Alargar o stop seria afrouxar
guarda de risco, e isso não entra.

O QUE JÁ SE SABIA, e por que isto é hipótese: toda saída dinâmica medida até hoje perdeu para a
engessada (autópsia de 07/09, T50/T51, T71, T79: fechar no clímax custou -0,37R por trade), porque
o bot vive das poucas que andam e a regra que reage a susto corta essas também. Por isso a regra
só olha posição PERDEDORA (preço do lado errado da entrada): a vencedora continua com o trailing.
A pista a favor é do T22 (sem voto): depois de cascata de ALTA o preço continuou subindo, e vender
contra ela foi o pior trade do teste. Liquidação não tem histórico, então o juiz é o ao vivo:
cada disparo fica em `saidas_cascata` com o preço do momento, e o desfecho se mede contra onde o
stop fixo teria fechado.

A REGRA (sc-v1, parâmetros fixos daqui; versão nova = nome novo), por posição aberta, no máximo
uma leitura por minuto, janela dos últimos JANELA_MIN minutos:
  1. A posição perde: o preço está do lado errado da entrada.
  2. O preço andou contra ela pelo menos MOVE_R (em R da abertura) desde o início da janela.
  3. E o combustível é do lado dela, por um dos dois:
     a) liquidações do lado da posição (vendidos, se ela é SHORT) >= LIQ_DOMINA x as do outro
        lado E >= LIQ_FRAC do volume negociado no futuro na janela; ou
     b) open interest caindo >= OI_QUEDA_PCT% na janela enquanto o preço anda contra: é o lado
        dela fechando (forçado ou no stop dos outros), que é o que empurra o preço.
  Os três juntos = cascata contra. Modo `ativo`: fecha a mercado, motivo `cascata-contra`.
  Modo `sombra`: só grava a primeira leitura que disparou, sem tocar na posição.

O coletor de liquidações fora do ar vira "não sei" (None): resta o open interest. Falha de rede
numa moeda custa a leitura daquela moeda, nunca o ciclo, e nunca a marcação de stop: isto roda
DEPOIS de `simulador.atualizar()`, com try por posição.
"""
import json
import time
import urllib.request

import db
import execucao
import liquidacoes
import simulador
from logbot import log

VERSAO = "sc-v1"
MODOS = ("off", "sombra", "ativo")
MOTIVO = "cascata-contra"

JANELA_MIN = 15          # a janela da leitura
MOVE_R = 0.5             # quanto o preço andou contra na janela, em R da abertura
LIQ_DOMINA = 3.0         # liquidação do lado da posição contra a do outro lado
LIQ_FRAC = 0.002         # ... e contra o volume negociado no futuro na janela (0,2%)
OI_QUEDA_PCT = 0.75      # queda do open interest na janela, em %
LEITURA_S = 60           # uma leitura por posição por minuto: são 2 chamadas de rede

FAPI_KLINES = "https://fapi.binance.com/fapi/v1/klines"
OI_HIST = "https://fapi.binance.com/futures/data/openInterestHist"

_ultima = {}             # pos_id -> time.time() da última leitura
estado = {"ts": None, "lidas": 0, "disparos": 0, "ultimo_erro": None}


def modo(cfg):
    m = str((cfg or {}).get("sc_modo", "off"))
    return m if m in MODOS else "off"


def _get_json(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


# ------------------------------------------------------------------ a regra (pura)

def avaliar(pos, preco, extras):
    """A regra sobre UMA posição, sem rede. `extras`: `preco_ini` (preço no início da janela),
    `qvol` (USD negociado no futuro na janela), `liq` ({"long","short"} em USD, ou None =
    coletor fora), `oi_pct` (% do open interest na janela, ou None).
    Devolve o dicionário da leitura, com `dispara` True/False, ou None sem R mensurável."""
    d = 1 if pos["direcao"] == "LONG" else -1
    r = simulador._r_abertura(pos) or abs(float(pos["entrada"]) - float(pos["stop"] or 0))
    if not r > 0 or preco is None:
        return None
    entrada = float(pos["entrada"])
    r_atual = (preco - entrada) * d / r
    lei = {"versao": VERSAO, "preco": preco, "r_atual": round(r_atual, 3), "mov_r": None,
           "liq_nosso": None, "liq_outro": None, "qvol": extras.get("qvol"),
           "oi_pct": extras.get("oi_pct"), "combustivel": None, "dispara": False}
    if r_atual >= 0:
        lei["motivo"] = "posição não perde"
        return lei
    ini = extras.get("preco_ini")
    if ini is None:
        lei["motivo"] = "sem preço do início da janela"
        return lei
    mov = (ini - preco) * d / r                  # > 0 = o preço andou CONTRA a posição
    lei["mov_r"] = round(mov, 3)
    if mov < MOVE_R:
        lei["motivo"] = f"andou {mov:.2f}R contra em {JANELA_MIN} min"
        return lei
    nosso = "long" if d == 1 else "short"        # o lado da posição: é ele que a cascata varre
    outro = "short" if d == 1 else "long"
    liq, qvol, oi = extras.get("liq"), extras.get("qvol") or 0, extras.get("oi_pct")
    if liq is not None:
        lei["liq_nosso"], lei["liq_outro"] = round(liq[nosso], 2), round(liq[outro], 2)
    comb = None
    if liq is not None and qvol > 0 and liq[nosso] >= LIQ_DOMINA * liq[outro] \
            and liq[nosso] >= LIQ_FRAC * qvol:
        comb = (f"liquidados do lado da posição {liq[nosso] / qvol * 100:.2f}% do volume "
                f"({liq[nosso]:,.0f} x {liq[outro]:,.0f} USD)")
    elif oi is not None and oi <= -OI_QUEDA_PCT:
        comb = f"open interest {oi:+.2f}% em {JANELA_MIN} min"
    lei["combustivel"] = comb
    if comb is None:
        lei["motivo"] = f"andou {mov:.2f}R contra, sem cascata do lado da posição"
        return lei
    lei["dispara"] = True
    lei["motivo"] = f"cascata contra ({VERSAO}): andou {mov:.2f}R em {JANELA_MIN} min, {comb}"
    return lei


# ------------------------------------------------------------------ ao vivo

def _extras(ativo, agora_ms):
    """Rede: velas de 1 min do futuro (preço do início da janela e volume) e o open interest.
    Cada peça que falha vira None."""
    sim = liquidacoes.simbolo(ativo)
    ex = {"preco_ini": None, "qvol": None, "liq": None, "oi_pct": None}
    try:
        k = _get_json(f"{FAPI_KLINES}?symbol={sim}&interval=1m&limit={JANELA_MIN + 1}")
        if k:
            ex["preco_ini"] = float(k[0][1])                  # abertura da vela de 15 min atrás
            ex["qvol"] = sum(float(x[7]) for x in k)
    except Exception as e:
        log(f"[SC-1] velas de {ativo}: {type(e).__name__}: {str(e)[:100]}")
    try:
        n = JANELA_MIN // 5 + 1
        dados = _get_json(f"{OI_HIST}?symbol={sim}&period=5m&limit={n}")
        v = [float(x["sumOpenInterest"]) for x in dados if float(x.get("sumOpenInterest") or 0) > 0]
        if len(v) >= 2:
            ex["oi_pct"] = round((v[-1] / v[0] - 1) * 100, 3)
    except Exception as e:
        log(f"[SC-1] OI de {ativo}: {type(e).__name__}: {str(e)[:100]}")
    try:
        ex["liq"] = liquidacoes.soma(ativo, agora_ms - JANELA_MIN * 60_000, agora_ms)
    except Exception as e:
        log(f"[SC-1] liquidações de {ativo}: {e}")
    return ex


def _ja_gravou(con, pos_id):
    return con.execute("SELECT 1 FROM saidas_cascata WHERE pos_id=? LIMIT 1", (pos_id,)).fetchone()


def _gravar(con, pos, m, lei):
    con.execute(
        "INSERT INTO saidas_cascata(ts,pos_id,ativo,direcao,modo,versao,preco,r_atual,mov_r,"
        "liq_nosso,liq_outro,qvol,oi_pct,motivo) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (str(simulador._agora()), pos["id"], pos["ativo"], pos["direcao"], m, VERSAO, lei["preco"],
         lei["r_atual"], lei["mov_r"], lei["liq_nosso"], lei["liq_outro"], lei["qvol"],
         lei["oi_pct"], lei["motivo"]))


def verificar(cfg=None, agora=None):
    """Um passe sobre as posições abertas. Devolve a lista de eventos (pos_id, ação).

    [R-DX] Na conta que opera em corretora o `simulador.fechar` vira ordem a mercado de verdade
    (`execucao.fechar`: fecha, e só depois cancela o stop de lá). Por isso ela só decide com a
    marcação deste ciclo em dia: quando a leitura de preço falha, `execucao.atualizar` devolve sem
    exceção e o `preco_atual` fica o de antes (de manhã, o da véspera), que comparado com velas
    frescas inventaria um movimento e fecharia uma posição boa. Sem preço, quem protege é o stop."""
    cfg = db.get_config() if cfg is None else cfg
    m = modo(cfg)
    if m == "off":
        return []
    if execucao.real(cfg) and simulador.ultima_marcacao.get("falhas"):
        return []
    agora = time.time() if agora is None else agora
    with db.conectar() as con:
        abertas = [dict(r) for r in con.execute("SELECT * FROM posicoes WHERE status='aberta'")]
    vivas = {p["id"] for p in abertas}
    for pid in [k for k in _ultima if k not in vivas]:
        _ultima.pop(pid, None)
    eventos = []
    estado["ts"] = agora
    for pos in abertas:
        try:
            if agora - _ultima.get(pos["id"], 0) < LEITURA_S:
                continue
            preco = pos.get("preco_atual")
            if preco is None:
                continue
            # A posição que não perde não gasta rede: a regra a recusaria de qualquer jeito.
            d = 1 if pos["direcao"] == "LONG" else -1
            if (float(preco) - float(pos["entrada"])) * d >= 0:
                continue
            _ultima[pos["id"]] = agora
            lei = avaliar(pos, float(preco), _extras(pos["ativo"], agora * 1000))
            estado["lidas"] += 1
            if not lei or not lei["dispara"]:
                continue
            estado["disparos"] += 1
            with db.conectar() as con:
                # Um registro por posição. Em `ativo` ele só se repetiria se o fechamento falhasse
                # na corretora: aí se tenta fechar de novo, sem contar outro disparo.
                ja = _ja_gravou(con, pos["id"])
                if ja and m == "sombra":
                    continue
                if not ja:
                    _gravar(con, pos, m, lei)
            log(f"[SC-1] {pos['ativo']} #{pos['id']} {pos['direcao']}: {lei['motivo']} "
                f"({'FECHANDO' if m == 'ativo' else 'sombra'})")
            if m == "ativo":
                simulador.fechar(pos["id"], MOTIVO)
                eventos.append((pos["id"], "CASCATA"))
            else:
                eventos.append((pos["id"], "SOMBRA"))
        except Exception as e:
            estado["ultimo_erro"] = f"{pos.get('ativo')}: {type(e).__name__}: {str(e)[:140]}"
            log(f"[SC-1] {pos.get('ativo')} #{pos.get('id')}: {type(e).__name__}: {e}", "error")
    return eventos
