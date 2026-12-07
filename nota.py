"""[NT-1] A nota do sinal: o modelo M2 do T25, ao vivo.

O que é. Uma nota de 0 a 1 para cada sinal de TENDÊNCIA: quanto o modelo acha que ele vai a
+2R antes de -1R em 48h (R = 3 x ATR do gráfico do sinal). É um gradient boosting de 300
árvores sobre 26 fatores do instante do sinal (`NOMES`), treinado de 2023-01 a 2026-09 nos
sinais de tendência dos 24 ativos (conv >= 60, ADX >= 25, >= 3 fatores; 15m, 30m e 1h). É a
única peça da pesquisa que passou fora da amostra E no lacrado (T25 e L25): o decil de cima
rendeu mais que o de baixo nas duas, e o resto do que se testou não passou.

Para que serve aqui. ORDENAR, nunca barrar (`autotrader`, chave `auto_nota_modo`): quando há
mais candidatos que vaga no mesmo ciclo, a vaga vai para a maior nota em vez da maior
convicção. Com vaga para todos, a nota não muda nada. Leia como ranking, não como
probabilidade: a calibração não foi testada, e em outubro de 2026 o decil de cima perdeu.

De onde vêm os dados. De FUTUROS (`mercado.ex_fut`), porque foi neles que o modelo treinou. O
sinal do bot nasce de velas de spot; a nota recalcula do perp tudo o que o T25 calculou do perp
(inclusive a convicção do fator `conv`). As métricas da Binance (OI, as duas razões long/short e
o fluxo taker) chegam pela API com o timestamp deslocado em relação ao arquivo diário que o
treino leu. Conferido em 06/12 contra o arquivo de BTC, ETH e SOL em três dias: OI e razões têm
rótulo = timestamp + 5 min (OI idêntico; as razões, arredondadas a 4 casas pela API), e o taker
tem rótulo = timestamp + 10 min (`ROTULO_MS`). Errar isso deslocaria todo fator de métricas em
uma vela de 5 min, e o modelo veria um mercado que não é o que ele aprendeu.

O que não faz. Não decide nada sozinha, não atrasa o sinal e não o derruba: qualquer falha
(rede, ativo sem perp, histórico curto) devolve None, o sinal grava NULL, e o auto-trader volta à
convicção no ciclo. A rede sai das velas e métricas de FUTUROS, com cache, e roda fora da
transação do `_gravar` (a mesma disciplina do [CD-1]).

O núcleo (`fatores` e `prever`) é puro e é o que a prova de paridade exercita contra as linhas
do T25 (`testes/NOTA-PR1-2026-12-06`, fora do repositório): mesmas velas e métricas da pesquisa
entram, os mesmos 26 números e a mesma nota saem.
"""
import json
import math
import os
import threading
import time

import numpy as np
import pandas as pd

import mercado
from indicadores import atr as _atr
from logbot import log
from scoring import preparar, pontuar

NOMES = ["conv", "adx", "rsi_or", "ema_gap", "rompeu", "vol_rel", "atr_pct", "ret24", "ret7d",
         "dist_favor", "dist_contra", "h4_favor", "btc1h", "btc24h", "z_sard", "z_bal", "z_dif",
         "doi1h", "doi24h", "taker", "fund_ult", "h_liq", "hora_sen", "hora_cos", "dia_sem",
         "domingo"]
TFS = ("15m", "30m", "1h")            # os gráficos em que o modelo treinou
CONV_MIN = 60                         # a convicção mínima do universo de treino (U1)
ARQ_MODELO = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modelos", "nota_m2.json")

M5, H, DIA = 300_000, 3_600_000, 86_400_000
TF_MS = {"5m": M5, "15m": 900_000, "30m": 1_800_000, "1h": H, "4h": 4 * H, "1d": DIA}
# rótulo da pesquisa = timestamp da API + isto (ver a docstring do módulo)
ROTULO_MS = {"oi": M5, "glob": M5, "top": M5, "taker": 2 * M5}
VELAS_TF = 1500                       # aquecimento: EMA50/ATR/ADX de Wilder convergem muito antes
VELAS_4H = 500
VELAS_1D = 60
RAZOES_DIAS = 30                      # a janela do z das razões; a API só guarda o último mês


# ------------------------------------------------------------------------------- o modelo
_modelo = None
_modelo_lock = threading.Lock()


def modelo():
    """O M2 exportado do sklearn para JSON (`modelos/nota_m2.json`), carregado uma vez."""
    global _modelo
    with _modelo_lock:
        if _modelo is None:
            with open(ARQ_MODELO, encoding="utf-8") as f:
                M = json.load(f)
            if M["fatores"] != NOMES:
                raise ValueError("modelo com fatores em outra ordem: a nota sairia errada")
            M["_arv"] = [tuple(a[k] for k in ("f", "t", "m", "l", "r", "folha", "v"))
                         for a in M["arvores"]]
            _modelo = M
    return _modelo


def prever(x):
    """Nota de UM vetor de 26 fatores (NaN permitido). Percorre as árvores como o sklearn:
    `x <= limiar` vai à esquerda; ausente vai para o lado que o treino aprendeu."""
    M = modelo()
    s = M["base"]
    for f, t, m, l, r, folha, v in M["_arv"]:
        no = 0
        while not folha[no]:
            xv = x[f[no]]
            esq = (m[no] == 1) if xv != xv else (xv <= t[no])
            no = l[no] if esq else r[no]
        s += v[no]
    return 1.0 / (1.0 + math.exp(-s))


# ------------------------------------------------------------------------------- o núcleo
def _ate(t, v, X):
    """Valor do último item com instante <= X (NaN se não há)."""
    k = int(np.searchsorted(t, X, "right")) - 1
    return float(v[k]) if k >= 0 else float("nan")


def _antes(t, v, X, tol=None):
    """Valor do último item com instante < X (estrito), dentro de `tol` ms (NaN se não há)."""
    k = int(np.searchsorted(t, X, "left")) - 1
    if k < 0 or (tol is not None and X - t[k] > tol):
        return float("nan")
    return float(v[k])


def serie_atr1h(raw1h):
    """ATR 14 de Wilder no 1h, indexado pelo FECHAMENTO da vela; as 13 primeiras são NaN (T25)."""
    d = _df(raw1h)
    a = _atr(d, 14).values.astype(float)
    a[:13] = np.nan
    return d.t.values + H, a


def serie_dia(raw1d):
    """Máxima e mínima de 20 dias UTC completos, indexadas pelo fechamento do dia."""
    d = _df(raw1d)
    return d.t.values + DIA, d.high.rolling(20).max().values, d.low.rolling(20).min().values


def serie_h4(raw4h):
    """Lado da EMA 20 x 50 no 4h (+1/-1), indexado pelo fechamento da vela."""
    d = preparar(_df(raw4h))
    return d.t.values + 4 * H, np.where(d.ema_r.values > d.ema_l.values, 1.0, -1.0)


def serie_z(glob, top):
    """z de 30 dias do log das razões (sardinha = todas as contas; baleia = posição dos top
    traders) na série de 1h (rótulo no minuto 00), mínimo de 168 pontos, ddof 1 -- o T9/T24.
    `glob` e `top`: listas de (rótulo_ms, valor), já no rótulo da pesquisa."""
    a = pd.Series(dict(glob), dtype=float)
    b = pd.Series(dict(top), dtype=float)
    q = pd.concat([b.rename("b"), a.rename("s")], axis=1, join="inner").dropna()
    q = q[(q.b > 0) & (q.s > 0)].sort_index()
    q = q[q.index.values % H == 0]
    q.index = pd.to_datetime(q.index.values, unit="ms")
    out = {}
    for nome, x in (("z_sard", np.log(q.s)), ("z_bal", np.log(q.b)), ("z_dif", np.log(q.b) - np.log(q.s))):
        j = x.rolling("30D", min_periods=168)
        z = ((x - j.mean()) / j.std()).dropna()
        out[nome] = (z.index.values.astype("datetime64[ms]").astype(np.int64), z.values.astype(float))
    return out


def serie_pos(pares, log_=False):
    """(rótulos, valores) só com valores > 0, em ordem; `log_` devolve o log (o taker)."""
    p = sorted((t, v) for t, v in pares if v is not None and v == v and v > 0)
    t = np.array([x[0] for x in p], dtype=np.int64)
    v = np.array([x[1] for x in p], dtype=float)
    return t, (np.log(v) if log_ else v)


def fatores(tab, i, dd, ctx):
    """Os 26 fatores do sinal da vela `i` de `tab` (velas do perp no gráfico do sinal, já com
    `preparar`), para o lado `dd` (+1 LONG, -1 SHORT). Só usa dado de antes do fechamento D.
    None se a vela ainda está no aquecimento (o T25 também não a teria).

    `ctx`: as séries de `contexto()` -- a1h, dia, h4, c5 (fechos de 5m do ativo), b5 (do
    BTC), z, oi, tk, fu -- todas com instantes em ms UTC."""
    p = pontuar(tab, i)
    if p is None:
        return None
    D = int(tab.t.iloc[i]) + ctx["tf_ms"]
    s = 1.0 if dd == p["direcao"] else -1.0
    cl = float(tab.close.iloc[i])
    atr = float(tab.atr.iloc[i])
    er, el = float(tab.ema_r.iloc[i]), float(tab.ema_l.iloc[i])
    r = float(tab.rsi.iloc[i])
    dch, dcl = float(tab.dch.iloc[i]), float(tab.dcl.iloc[i])
    vol = tab.volume.values
    A = _ate(*ctx["a1h"], D)
    F = {"conv": p["conviccao"] * s, "adx": float(tab.adx.iloc[i]),
         "rsi_or": r if dd == 1 else 100 - r, "ema_gap": dd * (er - el) / atr,
         "rompeu": float(cl >= dch if dd == 1 else cl <= dcl),
         "vol_rel": vol[i] / vol[max(0, i - 19):i + 1].mean(), "atr_pct": atr / cl * 100}
    F["ret24"] = dd * (cl - _ate(*ctx["c5"], D - 24 * H)) / A
    F["ret7d"] = dd * (cl - _ate(*ctx["c5"], D - 168 * H)) / A
    tD, mx, mn = ctx["dia"]
    mx, mn = _ate(tD, mx, D), _ate(tD, mn, D)
    F["dist_favor"] = ((mx - cl) if dd == 1 else (cl - mn)) / A
    F["dist_contra"] = ((cl - mn) if dd == 1 else (mx - cl)) / A
    F["h4_favor"] = dd * _ate(*ctx["h4"], D)
    b0 = _ate(*ctx["b5"], D)
    F["btc1h"] = dd * (b0 / _ate(*ctx["b5"], D - H) - 1) * 100
    F["btc24h"] = dd * (b0 / _ate(*ctx["b5"], D - 24 * H) - 1) * 100
    for nome in ("z_sard", "z_bal", "z_dif"):
        F[nome] = dd * _antes(*ctx["z"][nome], D, 2 * H)
    ot, ov = ctx["oi"]
    k = int(np.searchsorted(ot, D, "left")) - 1
    for nome, h in (("doi1h", 1), ("doi24h", 24)):
        F[nome] = float("nan")
        if k >= 0 and D - ot[k] <= 3 * M5:
            alvo = ot[k] - h * H
            j = int(np.searchsorted(ot, alvo))
            if j < len(ot) and ot[j] == alvo:
                F[nome] = ov[k] / ov[j] - 1
    F["taker"] = dd * _antes(*ctx["tk"], D, 3 * M5)
    F["fund_ult"] = dd * _antes(*ctx["fu"], D)
    q = pd.Timestamp(D, unit="ms")
    hf = q.hour + q.minute / 60
    F["h_liq"] = 8 - (hf % 8)
    F["hora_sen"], F["hora_cos"] = math.sin(2 * math.pi * hf / 24), math.cos(2 * math.pi * hf / 24)
    F["dia_sem"], F["domingo"] = float(q.dayofweek), float(q.dayofweek == 6)
    return [float(F[n]) for n in NOMES]


def _df(raw):
    return pd.DataFrame([v[:6] for v in raw], columns=["t", "open", "high", "low", "close", "volume"]).astype(
        {"t": np.int64, "open": float, "high": float, "low": float, "close": float, "volume": float})


def _fechadas(raw, tf, D):
    """Só as velas que já fecharam em D."""
    return [v for v in raw if v[0] + TF_MS[tf] <= D]


def tabela(raw_tf, tf, D):
    """(tab com `preparar`, índice da vela que fecha em D) ou (None, None) se ela não está lá."""
    raw = _fechadas(raw_tf, tf, D)
    if not raw or raw[-1][0] + TF_MS[tf] != D:
        return None, None
    tab = preparar(_df(raw))
    return tab, len(tab) - 1


# ------------------------------------------------------------------------------- a rede
_lock = threading.Lock()
_kl = {}            # (ativo, tf) -> (válido_até_ms, velas)
_f5 = {}            # (ativo, X) -> (t_fecho, close) da vizinhança de X no 5m
_met = {}           # (sym, rota) -> (buscado_em_ms, pares)
_raz = {}           # (sym, rota) -> {timestamp_api: valor} do period=1h
_notas = {}         # (ativo, tf, vela_ms, direcao) -> nota
_falhou = {}        # mesma chave -> não tentar de novo antes deste instante (ms)
_CAP = 2000


def _sym(ativo):
    """'BTC/USDT' -> 'BTCUSDT' (o id do perp nas rotas cruas da Binance)."""
    return ativo.split(":")[0].replace("/", "")


def _klines(ativo, tf, limite):
    """Velas do perp, servidas do cache até a vela em formação fechar (como `signal_engine._velas`)."""
    agora = time.time() * 1000
    e = _kl.get((ativo, tf))
    if e and agora < e[0] and len(e[1]) >= limite:
        return e[1]
    raw = [v[:6] for v in mercado.ex_fut.fetch_ohlcv(ativo, timeframe=tf, limit=limite)]
    if raw:
        if len(_kl) > _CAP:
            _kl.clear()
        _kl[(ativo, tf)] = (raw[-1][0] + TF_MS[tf], raw)
    return raw


def _fechos5(ativo, instantes):
    """Fechos de 5m do perp em volta de cada instante (as 3 velas que fecham até ele): é o que
    `_ate` precisa para achar o fecho em X, sem baixar 7 dias de 5m."""
    ts, cs = [], []
    for X in instantes:
        e = _f5.get((ativo, X))
        if e is None:
            raw = mercado.ex_fut.fetch_ohlcv(ativo, timeframe="5m", since=int(X - 3 * M5), limit=4)
            e = [(v[0] + M5, float(v[4])) for v in raw if v[0] + M5 <= X]
            if len(_f5) > _CAP:
                _f5.clear()
            _f5[(ativo, X)] = e
        for t, c in e:
            ts.append(t)
            cs.append(c)
    o = np.argsort(ts, kind="stable")
    t = np.array(ts, dtype=np.int64)[o]
    c = np.array(cs, dtype=float)[o]
    return t, c


_CAMPO = {"oi": ("fapiDataGetOpenInterestHist", "sumOpenInterest"),
          "glob": ("fapiDataGetGlobalLongShortAccountRatio", "longShortRatio"),
          "top": ("fapiDataGetTopLongShortPositionRatio", "longShortRatio"),
          "taker": ("fapiDataGetTakerlongshortRatio", "buySellRatio")}


def _pagina(sym, rota, desde=None, periodo="5m"):
    """500 leituras. Sem `desde`, as últimas; com ele, as 500 a partir dele -- e aí vai o
    `endTime` junto, porque a API ignora o `startTime` sozinho e devolve as últimas."""
    metodo, campo = _CAMPO[rota]
    params = {"symbol": sym, "period": periodo, "limit": 500}
    if desde is not None:
        params.update(startTime=int(desde), endTime=int(desde) + 500 * TF_MS[periodo] - 1)
    return [(int(x["timestamp"]), float(x[campo])) for x in getattr(mercado.ex_fut, metodo)(params)]


def _recentes(sym, rota):
    """As últimas 500 leituras de 5m (41 h), com cache de 60 s; já no rótulo da pesquisa."""
    agora = time.time() * 1000
    e = _met.get((sym, rota))
    if e is None or agora - e[0] > 60_000:
        e = (agora, _pagina(sym, rota))
        _met[(sym, rota)] = e
    return [(t + ROTULO_MS[rota], v) for t, v in e[1]]


def _razao(sym, rota):
    """30 dias de uma razão long/short para o z, em duas partes (6 pedidos por ativo na primeira
    vez, contra 36 se fosse tudo em 5m -- com 5 contas no mesmo IP, 36 passaria do limite de
    1000 pedidos/5 min dessas rotas, e ban de IP na fapi trava também as ordens da conta R):

      * as últimas 41 h EXATAS, do 5m (`_recentes`): o valor do fim da janela, que é o que mais
        pesa no z, sai igual ao do treino;
      * antes disso, o ponto do `period=1h` (create_time no minuto 00) no papel do rótulo da
        mesma hora, que no treino era o create_time 5 min antes. Só mexe na média e no desvio.

    Medido contra as 320 linhas da paridade: z até 0,04 de diferença, nota idêntica em 319 (a
    outra, 0,004), correlação de postos 1,0000. A API recusa `startTime` com mais de 30 dias."""
    agora = int(time.time() * 1000)
    h = _raz.setdefault((sym, rota), {})
    if not h or max(h) < agora - 6 * H:                     # o 1h só importa antes das 41 h
        desde = (max(h) + 1) if h else agora - RAZOES_DIAS * DIA + 60_000
        while desde <= agora:
            for t, v in _pagina(sym, rota, desde, "1h"):
                h[t] = v
            desde += 500 * H
        corte = agora - (RAZOES_DIAS + 1) * DIA
        for t in [t for t in h if t < corte]:
            del h[t]
    rec = _recentes(sym, rota)
    ini = min(t for t, _ in rec) if rec else agora
    return [(t, v) for t, v in h.items() if t % H == 0 and t < ini] + rec


def _funding(sym):
    agora = time.time() * 1000
    e = _met.get((sym, "fu"))
    if e is None or agora - e[0] > 60_000:
        r = mercado.ex_fut.fapiPublicGetFundingRate({"symbol": sym, "limit": 20})
        e = (agora, [(int(x["fundingTime"]), float(x["fundingRate"])) for x in r])
        _met[(sym, "fu")] = e
    p = sorted(e[1])
    return np.array([x[0] for x in p], dtype=np.int64), np.array([x[1] for x in p], dtype=float)


def contexto(ativo, D):
    """Tudo o que `fatores` lê além da tabela do gráfico, buscado na Binance de futuros."""
    sym = _sym(ativo)
    ctx = {"a1h": serie_atr1h(_fechadas(_klines(ativo, "1h", VELAS_TF), "1h", D)),
           "dia": serie_dia(_fechadas(_klines(ativo, "1d", VELAS_1D), "1d", D)),
           "h4": serie_h4(_fechadas(_klines(ativo, "4h", VELAS_4H), "4h", D)),
           "c5": _fechos5(ativo, (D - 24 * H, D - 168 * H)),
           "b5": _fechos5("BTC/USDT", (D, D - H, D - 24 * H)),
           "z": serie_z(_razao(sym, "glob"), _razao(sym, "top")),
           "oi": serie_pos(_recentes(sym, "oi")),
           "tk": serie_pos(_recentes(sym, "taker"), log_=True),
           "fu": _funding(sym)}
    return ctx


def calcular(ativo, tf, direcao, vela_ms):
    """A nota de um sinal (0..1, 4 casas), ou None. Rede e conta; sem cache (ver `anotar`)."""
    D = int(vela_ms)
    tab, i = tabela(_klines(ativo, tf, VELAS_TF), tf, D)
    if tab is None:
        return None
    ctx = contexto(ativo, D)
    ctx["tf_ms"] = TF_MS[tf]
    x = fatores(tab, i, 1 if direcao == "LONG" else -1, ctx)
    return None if x is None else round(prever(x), 4)


def elegivel(s):
    """Só o que o modelo conhece: tendência, nos gráficos do treino, com a convicção do treino."""
    return (s.get("tipo") == "tendencia" and (s.get("tf") or "").strip() in TFS
            and (s.get("conviccao") or 0) >= CONV_MIN and s.get("vela_ms") is not None
            and s.get("direcao") in ("LONG", "SHORT"))


def anotar(s):
    """Grava `s['nota']`. Não decide nada e nunca levanta: o sinal segue sem nota se der errado.

    O scan repete o mesmo sinal a cada minuto até a vela seguinte fechar, então a nota fica em
    cache pela vela: a conta e a rede acontecem uma vez por sinal. Falha espera 5 minutos antes
    de tentar de novo, para uma API fora do ar não virar uma rajada de pedidos por ciclo."""
    if not elegivel(s):
        return
    chave = (s["ativo"], s["tf"].strip(), int(s["vela_ms"]), s["direcao"])
    with _lock:
        if chave in _notas:
            s["nota"] = _notas[chave]
            return
        if time.time() * 1000 < _falhou.get(chave, 0):
            return
    try:
        # por nome: a chave do cache e (ativo, tf, vela, lado), e a funcao e (ativo, tf, lado, vela)
        n = calcular(ativo=chave[0], tf=chave[1], direcao=chave[3], vela_ms=chave[2])
    except Exception as e:
        with _lock:
            _falhou[chave] = time.time() * 1000 + 5 * 60_000
        log(f"[NT-1] nota de {chave[0]} {chave[1]} não calculada, sinal sem nota: "
            f"{type(e).__name__}: {str(e)[:120]}")
        return
    with _lock:
        if len(_notas) > _CAP:
            _notas.clear()
            _falhou.clear()
        _notas[chave] = n
    if n is not None:
        s["nota"] = n
