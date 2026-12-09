"""[MKT-1] Leitura de mercado: medo, posicionamento e tendência por grau, para o dono e para o motor.

Cada leitura daqui serve a dois leitores. O dono a vê na aba Mercado (`GET /mercado`); o motor a
GRAVA em cada sinal (`sinais.fg`, `primaria`, `funding30`, `z_sardinha`, `z_baleia`), sem que regra
nenhuma a leia. É assim que uma leitura de tela vira evidência: depois de semanas de sinais
anotados, dá para medir ao vivo se ela separa o trade que paga do que não paga. O histórico já
está gasto para quase todas elas (ver cada função); o juiz que sobra é o registro ao vivo, e ele
só julga o que foi gravado.

O que é cada leitura, e o que já se mediu dela:

- `primaria_de`: a tendência primária do Pring (média de 200 dias e a inclinação dela em 20 dias),
  a definição EXATA do corte de 07/12 (`testes/PRIMARIA-2026-12-07/REGRA.md`, fora do repo). Lá,
  fundo forte em primária de BAIXA rendeu +0,18R a +0,54R nos três juízes, e em primária de alta
  −0,13R: o contrário do livro. Nada no motor olhava a primária.
- `virada_d1`: o preço que faz o filtro do diário [TD-1] virar de lado em até N dias, e em quantos
  dias ele vira se o preço parar onde está. É conta fechada das duas médias exponenciais, não
  previsão: responde "quanto falta" sem simular nada.
- `z_posicao`: a sardinha (razão long/short das CONTAS, `globalLongShortAccountRatio`) e a baleia
  (razão das POSIÇÕES dos maiores, `topLongShortPositionRatio` menos a sardinha), em z de 30 dias
  sobre o ponto de 1h. É a espec do T9 (`testes/T9/ESPEC-IMPLEMENTACAO.md`): "sardinha contra" o
  lado do sinal passou como filtro (aceitos +0,128R, diferença +0,127R [+0,030; +0,223]). Aqui é
  só anotação; o filtro é card próprio e decisão do dono.
- `funding30`: o funding médio por dia nos últimos 30 dias (`virada.funding30`). Funding de 30
  dias negativo é a melhor história de fundo da pesquisa de 02/12 (~6 episódios, sem voto).
- `fear_greed`: o índice da alternative.me. "Comprar o medo extremo" reprovou três vezes (T66);
  "não vender na euforia" é pista fraca. Leitura, e anotação.
- `curta`: o lado e o ADX do 30m/1h pela MESMA conta do motor (`scoring.pontuar` na vela fechada).
  Mostra quando o bot vai ficar parado com o diário dando lado (07-08/12: zero short numa queda,
  porque o ADX do 30m/1h não chegava a 25).

Tudo é público e grátis. O que é diário é buscado uma vez por dia UTC; a sardinha, uma vez por
hora por moeda e só quando alguém pede. Falha de rede devolve None (ausência de medição, nunca
zero) e nunca derruba quem chamou.
"""
import json
import math
import threading
import time
import urllib.request

import numpy as np
import pandas as pd

import mercado
import virada
from indicadores import ema
from logbot import log
from scoring import preparar, pontuar

DIA_MS = 86_400_000
HORA_MS = 3_600_000

# A primária (Pring, 40 semanas): os números do corte de 07/12, não config.
PRIM_SMA = 200
PRIM_INCL = 20
PRIM_MIN = 220

# O filtro do diário [TD-1] (`tendencia.lados`): EMA 20 × EMA 50 dos fechamentos diários.
EMA_R, EMA_L = 20, 50
VIRA_HORIZ = 10        # "a que preço o diário vira em até 10 dias"
VIRA_HORIZ2 = 30       # e em até 30
VIRA_MAX = 120         # "se parar aqui, vira em N dias": além disso é "não vira"

# A sardinha do T9: os números medidos, não config (a espec explica por quê).
Z_JANELA_MS = 30 * DIA_MS
Z_MIN = 168            # pontos de 1h exigidos na janela
Z_VELHO_MS = 2 * HORA_MS
Z_ATRASO_MS = 5 * 60_000   # o ponto de hh:00 sai até alguns minutos depois
FAPI = "https://fapi.binance.com/futures/data/"
SARDINHA = "globalLongShortAccountRatio"
BALEIA = "topLongShortPositionRatio"

FALHA_TTL_S = 300      # depois de uma falha de rede, a mesma leitura só é tentada de novo em 5 min:
                       # com a Binance fora, cada sinal esperaria o timeout de novo
FG_TTL_S = 3600        # o índice muda uma vez por dia
FG_FALHA_TTL_S = 60


# ------------------------------------------------------------------ funções puras

def primaria_de(close):
    """`{"estado", "sma200", "dist_pct", "incl_pct"}` do último fechamento. `estado`: "alta"
    (acima da média e ela subindo), "baixa" (abaixo e ela caindo), "mista" (o resto) e None com
    menos de 220 fechamentos, que é ausência de leitura."""
    c = pd.Series(np.asarray(close, dtype=float))
    if len(c) < PRIM_MIN:
        return {"estado": None, "sma200": None, "dist_pct": None, "incl_pct": None}
    sma = c.rolling(PRIM_SMA).mean()
    s, s0, p = float(sma.iloc[-1]), float(sma.iloc[-1 - PRIM_INCL]), float(c.iloc[-1])
    incl = s / s0 - 1
    estado = "alta" if (p > s and incl > 0) else ("baixa" if (p < s and incl < 0) else "mista")
    return {"estado": estado, "sma200": round(s, 8), "dist_pct": round((p / s - 1) * 100, 2),
            "incl_pct": round(incl * 100, 2)}


def _limiar(er0, el0, k):
    """O preço constante acima (ou abaixo) do qual a EMA20 passa a EMA50 em `k` dias.

    Com o preço parado em p por k dias, cada EMA anda para p na razão (1 − α)^k:
    ema_k = p + (ema_0 − p)·(1 − α)^k. Então er_k > el_k ⇔ p·(b − a) > el_0·b − er_0·a, com
    a = (1 − α20)^k < b = (1 − α50)^k. E fechar acima da EMA50 ⇔ p > el_0, para todo k."""
    a = (1 - 2 / (EMA_R + 1)) ** k
    b = (1 - 2 / (EMA_L + 1)) ** k
    return (el0 * b - er0 * a) / (b - a)


def virada_d1(close, horiz=VIRA_HORIZ, maximo=VIRA_MAX):
    """Quanto falta para o filtro do diário mudar de lado.

    `lado` é o d1 de hoje (+1 só compra, −1 só venda, 0 nenhum, como `tendencia.lados`). Para cada
    lado que o filtro NÃO dá hoje, `compra`/`venda` traz `preco` (o preço que, mantido, faz o
    filtro dar aquele lado em até `horiz` dias: acima dele para a compra, abaixo para a venda),
    `dist_pct` (quanto o preço precisa andar até lá), `preco_30d` (o mesmo em até 30 dias) e
    `dias_parado` (em quantos dias o filtro
    vira se o preço ficar onde está; None = não vira em `maximo` dias).

    É conta fechada, não previsão: o preço não fica parado, e a conta só diz onde fica a linha."""
    c = pd.Series(np.asarray(close, dtype=float))
    if len(c) < EMA_L:
        return {"lado": None}
    er0, el0, p0 = float(ema(c, EMA_R).iloc[-1]), float(ema(c, EMA_L).iloc[-1]), float(c.iloc[-1])
    lado = 1 if (er0 > el0 and p0 > el0) else (-1 if (er0 < el0 and p0 < el0) else 0)
    out = {"lado": lado, "close": p0, "ema20": round(er0, 8), "ema50": round(el0, 8)}

    def vira(p, k, d):
        lim = _limiar(er0, el0, k)
        return (p > el0 and p > lim) if d == 1 else (p < el0 and p < lim)

    for d, nome in ((1, "compra"), (-1, "venda")):
        if lado == d:
            continue
        def linha(h):
            lims = [_limiar(er0, el0, k) for k in range(1, h + 1)]
            return min(max(el0, x) for x in lims) if d == 1 else max(min(el0, x) for x in lims)
        preco = linha(horiz)
        dias = next((k for k in range(1, maximo + 1) if vira(p0, k, d)), None)
        out[nome] = {"preco": round(preco, 8), "dist_pct": round((preco / p0 - 1) * 100, 2),
                     "preco_30d": round(linha(max(horiz, VIRA_HORIZ2)), 8), "dias_parado": dias}
    return out


def z_de(pontos, ref_ms):
    """z do ponto de 1h usado no instante `ref_ms`: o último rótulo ESTRITAMENTE antes dele,
    contra os rótulos de (R − 30 dias, R], desvio amostral. None com rótulo a mais de 2 h de
    `ref_ms` (z velho não passa por fresco) ou com menos de 168 pontos na janela."""
    antes = [t for t in pontos if t < ref_ms]
    if not antes:
        return None
    r = max(antes)
    if ref_ms - r > Z_VELHO_MS:
        return None
    jan = [pontos[t] for t in pontos if r - Z_JANELA_MS < t <= r]
    if len(jan) < Z_MIN:
        return None
    x = np.asarray(jan, dtype=float)
    dp = float(x.std(ddof=1))
    if not dp or dp != dp:
        return None
    return round((pontos[r] - float(x.mean())) / dp, 3)


def baleia_de(sardinha, top):
    """`log(top) − log(sardinha)` por rótulo, nos rótulos que as duas séries têm."""
    return {t: top[t] - sardinha[t] for t in sardinha.keys() & top.keys()}


# ------------------------------------------------------------------ ao vivo: as portas de rede
# Toda requisição deste módulo passa por uma destas quatro funções: é por elas que a suíte corta a
# rede (`tests/conftest.py`) e que cada teste põe o próprio dublê.

def _velas(ativo, tf, limit):
    return mercado.ex_spot.fetch_ohlcv(ativo, timeframe=tf, limit=limit)


def _hist_funding(ativo, since_ms):
    return mercado.ex_fut.fetch_funding_rate_history(ativo, since=int(since_ms), limit=1000)


def _fonte_fg():
    return mercado.fear_greed()


# ------------------------------------------------------------------ ao vivo: sardinha e baleia

_zcache = {}           # (símbolo, endpoint) -> {rótulo_ms: log(razão)}
_zfalha = {}           # símbolo -> monotonic da última falha
_zlock = threading.Lock()


def _simbolo(ativo):
    return ativo.split(":")[0].replace("/", "")


def _baixar(endpoint, simbolo, limit, end_ms=None):
    """`{rótulo_ms: log(razão)}` de um endpoint de `/futures/data`. Ponto com razão ≤ 0 ou não
    numérica é descartado (o T9 fez igual). Levanta em falha de rede."""
    url = f"{FAPI}{endpoint}?symbol={simbolo}&period=1h&limit={int(limit)}"
    if end_ms is not None:
        url += f"&endTime={int(end_ms)}"
    with urllib.request.urlopen(url, timeout=8) as r:
        dados = json.load(r)
    out = {}
    for d in dados if isinstance(dados, list) else []:
        try:
            v = float(d["longShortRatio"])
            t = int(d["timestamp"])
        except (KeyError, TypeError, ValueError):
            continue
        if v > 0:
            out[t] = math.log(v)
    return out


def _serie(ativo, endpoint, agora_ms):
    """A série de 30 dias em cache, atualizada pela regra da espec do T9: carga inicial em duas
    páginas de 500 (nunca `startTime`: a API recusa mais de 30 dias), depois uma chamada de 3
    pontos quando o próximo rótulo de 1h já deve ter saído, e zero chamadas fora disso."""
    chave = (_simbolo(ativo), endpoint)
    with _zlock:
        pts = dict(_zcache.get(chave) or {})
    if not pts:
        pts = _baixar(endpoint, chave[0], 500)
        if pts:
            pts.update(_baixar(endpoint, chave[0], 500, end_ms=min(pts) - 1))
    elif agora_ms >= max(pts) + HORA_MS + Z_ATRASO_MS:
        pts.update(_baixar(endpoint, chave[0], 3))
    corte = agora_ms - Z_JANELA_MS - 2 * DIA_MS
    pts = {t: v for t, v in pts.items() if t > corte}
    with _zlock:
        _zcache[chave] = pts
    return pts


def z_posicao(ativo, ref_ms=None, agora_ms=None):
    """`{"z_sardinha", "z_baleia"}` no instante `ref_ms` (no sinal: o fechamento da vela dele,
    como o T9 mediu). Cada campo None quando não há leitura; falha de rede vira None nos dois,
    com log, e nunca levanta: quem chama é a varredura e a rota do painel."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms
    ref_ms = agora_ms if ref_ms is None else ref_ms
    nada = {"z_sardinha": None, "z_baleia": None}
    sim = _simbolo(ativo)
    with _zlock:
        f = _zfalha.get(sim)
    if f is not None and time.monotonic() - f < FALHA_TTL_S:
        return nada
    try:
        sard = _serie(ativo, SARDINHA, agora_ms)
        top = _serie(ativo, BALEIA, agora_ms)
    except Exception as e:
        with _zlock:
            _zfalha[sim] = time.monotonic()
        log(f"[MKT-1] sardinha de {ativo} indisponível: {type(e).__name__}: {str(e)[:100]}")
        return nada
    return {"z_sardinha": z_de(sard, ref_ms), "z_baleia": z_de(baleia_de(sard, top), ref_ms)}


# ------------------------------------------------------------------ ao vivo: o que é diário

_dcache = {}           # chave -> (dia UTC, valor)
_dfalha = {}           # chave -> (monotonic da falha, a exceção)
_dlock = threading.Lock()


def _do_dia(chave, agora_ms, fn):
    """`fn()` uma vez por dia UTC por `chave`. Falha levanta e NÃO fica no cache do dia; fica só
    `FALHA_TTL_S`, levantando a mesma exceção sem ir à rede de novo."""
    dia = int(agora_ms // DIA_MS)
    with _dlock:
        ent = _dcache.get(chave)
        f = _dfalha.get(chave)
    if ent and ent[0] == dia:
        return ent[1]
    if f is not None and time.monotonic() - f[0] < FALHA_TTL_S:
        raise f[1]
    try:
        v = fn()
    except Exception as e:
        with _dlock:
            _dfalha[chave] = (time.monotonic(), e)
        raise
    with _dlock:
        _dcache[chave] = (dia, v)
    return v


def funding30(ativo, agora_ms=None):
    """Funding médio POR DIA dos últimos 30 dias, em % (negativo = o vendido paga o comprado).
    Uma requisição por moeda por dia UTC. None sem história que cubra a janela; levanta em falha
    de rede (quem chama decide)."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms

    def buscar():
        hist = _hist_funding(ativo, agora_ms - 32 * DIA_MS)
        regs = [(int(h["timestamp"]), float(h["fundingRate"])) for h in hist
                if h.get("timestamp") is not None and h.get("fundingRate") is not None]
        v = virada.funding30(regs, agora_ms)
        return None if v is None else round(v * 100, 5)
    return _do_dia(("f30", ativo), agora_ms, buscar)


def primaria_btc(agora_ms=None):
    """A primária do MERCADO (o BTC, a leitura principal no Dow e no Pring), do diário FECHADO.
    Uma requisição por dia UTC; levanta em falha de rede."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms

    def buscar():
        raw = _velas("BTC/USDT", "1d", 400)
        return primaria_de(virada.diario(raw, agora_ms)["close"])
    return _do_dia(("prim", "BTC/USDT"), agora_ms, buscar)


_fg = {"v": None, "t": 0.0, "ok": False}


def fear_greed():
    """`{"valor", "label"}` ou None. Cache de 1 h (1 min depois de uma falha)."""
    ttl = FG_TTL_S if _fg["ok"] else FG_FALHA_TTL_S
    if time.monotonic() - _fg["t"] > ttl or _fg["t"] == 0.0:
        v = _fonte_fg()
        _fg.update(v=v, t=time.monotonic(), ok=v is not None)
    return _fg["v"]


# ------------------------------------------------------------------ ao vivo: o 30m/1h

def curta(ativo, tf, adx_min):
    """O gráfico do sinal pela conta do motor (`scoring.pontuar` na última vela FECHADA): `lado`
    (+1/−1 pelas médias), `adx`, `conviccao`, `pronto` (ADX ≥ o portão `adx_min` da config) e
    `rompeu` (fechou além da máxima/mínima de 20 velas do lado dele). None sem leitura."""
    raw = _velas(ativo, tf, 200)
    df = preparar(pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"]))
    i = len(df) - 2
    if i < 60:
        return None
    p = pontuar(df, i)
    if p is None:
        return None
    m = p["motivos"]
    return {"lado": int(p["direcao"]), "adx": float(p["adx"]), "conviccao": int(p["conviccao"]),
            "pronto": bool(p["adx"] >= adx_min), "rompeu": "rompeu a" in m}


# ------------------------------------------------------------------ a frase do topo

def _sinal(x, casas=1):
    return ("+" if x > 0 else "") + f"{x:.{casas}f}".replace(".", ",")


def resumo(fg, prim, d1, btc, sard_btc, f30_med, curta_n, dvol=None, amp=None, tfs=None):
    """A frase do topo da tela, em pedaços. Só entra o que tem leitura; cada pedaço é descrição do
    número, nunca recomendação."""
    out = []
    if fg:
        out.append(f"{fg['label']} ({fg['valor']})")
    if prim and prim.get("estado"):
        out.append(f"primária do BTC de {prim['estado']} ({_sinal(prim['dist_pct'])}% da média de 200d)")
    lado_d1 = None
    if d1 and sum(d1.values()):
        out.append(f"diário: {d1.get('venda', 0)} em venda, {d1.get('compra', 0)} em compra, "
                   f"{d1.get('nenhum', 0)} sem lado")
        if d1.get("venda", 0) > d1.get("compra", 0):
            lado_d1 = "venda"
        elif d1.get("compra", 0) > d1.get("venda", 0):
            lado_d1 = "compra"
    if btc and btc.get("fase") in ("repique", "fundo_mais_alto", "rompeu"):
        forca = {"forte": "forte", "fraca": "fraco", "sem": "sem marca"}.get(btc.get("forca"), "")
        txt = f"BTC em {btc['fase'].replace('_', ' ')}"
        if forca:
            txt += f" {forca}"
        if btc.get("dist_stop_pct") is not None:
            txt += f", fundo {_sinal(btc['dist_stop_pct']).lstrip('+')}% abaixo"
        out.append(txt)
    if amp and amp.get("lado") is not None:
        out.append("amplitude: último impulso de " + ("alta" if amp["lado"] > 0 else "baixa"))
    if sard_btc is not None:
        out.append("sardinhas " + ("mais compradas" if sard_btc > 0 else "mais vendidas")
                   + f" que o normal (z {_sinal(sard_btc, 2)})")
    if f30_med is not None:
        out.append("funding de 30d " + ("negativo" if f30_med < 0 else "positivo"))
    if dvol and dvol.get("pct") is not None:
        out.append(f"DVOL no percentil {round(dvol['pct'] * 100)} de 180d")
    if curta_n and lado_d1:
        n = curta_n[f"{lado_d1}_prontos"]
        nome = "/".join(tfs) if tfs else "gráfico do sinal"
        out.append(f"{nome}: {n} de {curta_n['total']} gráficos do lado da {lado_d1} com ADX no portão")
    return out


def limpar():
    """Zera os caches do módulo (a suíte chama entre um teste e outro)."""
    with _zlock:
        _zcache.clear()
        _zfalha.clear()
    with _dlock:
        _dcache.clear()
        _dfalha.clear()
    _fg.update(v=None, t=0.0, ok=False)
