"""[DX-1] Decisor de exaustão: entra A FAVOR do diário quando o movimento contrário satura.

Pedido do dono em 11/12/2026, com duas decisões dele: a direção é a do filtro do diário (d1), e a
conta A roda só este decisor (`motor_tendencia=0`), para a medição ficar limpa. As contas B, C e D
seguem com a estratégia de rompimento e servem de comparação no mesmo período.

O QUE JÁ SE SABIA (e por que o juiz é o ao vivo): o d1 é o lado que resistiu a todas as formas
"dinâmicas" testadas (T70, T94-T98). Comprar fundo CONTRA o d1 perdeu nas 4 medições (T89,
SATURAÇÃO, CORREÇÃO, VIRADA-2). O respiro A FAVOR do d1 é a única pista que sobrou (T96-T98, sem
voto: +0,12 a +0,21R contra a micro de 1-3 dias; IC cruza zero). O pullback por RSI(2) reprovou
(T84). Liquidação nunca entrou em regra porque não há histórico dela. Logo, este decisor é uma
hipótese declarada; os parâmetros abaixo são a versão 1, fixados ANTES de ver resultado, e não se
ajustam olhando o placar (CLAUDE.md: não maquie). Versão nova = nome novo.

A REGRA (vela FECHADA `i` do gráfico do sinal, 30m ou 1h; D = direção da entrada = lado do d1):
  1. Movimento contrário (o "repique" no d1 de baixa, a "queda" no de alta): nas velas i-6..i o
     extremo contra D andou pelo menos 1 ATR desde o fechamento de i-7, e esse extremo é recente
     (de i-3 em diante).
  2. Gatilho: a vela i fecha a favor de D, além do fechamento de i-1, e o taker de i já não está
     do lado do movimento contrário (comprador < 50% quando D é venda).
  3. Nota de saturação, 0-100, cinco peças de 20 (10 na metade do caminho):
     RSI       extremo do RSI(14) em i-6..i: >= 65 (D venda) / <= 35 (D compra); 10 em 58 / 42.
     fluxo     z da fatia taker do lado contrário nas 6 velas antes de i, contra as 100 anteriores:
               >= 1,5; 10 em 0,75.
     esticado  extremo além da EMA20, em ATR: >= 1,0; 10 em 0,3.
     sardinha  multidão do lado contrário (z de 30 dias do long/short das contas, `termometro`):
               >= 1,0; 10 em 0,5.
     OI        open interest crescendo durante o movimento contrário (gente atrasada entrando):
               >= +3%; 10 em +1,5%.
     +10 se as liquidações do lado contrário no movimento somam >= 0,5% do volume negociado nele
     e >= 2x as do outro lado (o repique queimou o combustível). Teto 100.
  4. Antimanipulação (BARRA, status `barrado_liq`): cascata NA direção da entrada na última meia
     hora. Liquidações do lado que a entrada empurra (comprados, quando D é venda) >= 1% do volume
     negociado nos últimos 30 min, OU open interest caindo >= 1,5% em 30 min com a vela de gatilho
     de corpo >= 1,5 ATR. É o "vender o fundo do pavio".
  5. Stop: extremo do movimento contrário + 0,3 ATR. Distância fora de 0,5-4 ATR = sem sinal.
  6. Entrada, alvo e trailing: os da conta (o auto-trader e o gestor de saída de sempre). O
     auto-trader só abre nota >= `auto_conviccao_min`; abaixo disso o gatilho fica gravado como
     sinal e ganha desfecho de 24 h igual aos outros, para o medidor.

Tudo que este módulo lê de rede tem falha tratada: sem sardinha, sem OI ou sem liquidação, a peça
vale 0 e o motivo diz "n/d". O decisor nunca abre por falta de dado e nunca derruba a varredura.
"""
import json
import math
import threading
import time
import urllib.request

import numpy as np
import pandas as pd

import liquidacoes
import mercado
import tendencia
import termometro
from indicadores import atr, ema, rsi
from logbot import log

TIPO = "exaustao"
BARRADO = "barrado_liq"
VERSAO_REGRA = "dx-v1"

SPOT_KLINES = "https://api.binance.com/api/v3/klines"
OI_HIST = "https://fapi.binance.com/futures/data/openInterestHist"
TF_MS = {"5m": 300_000, "15m": 900_000, "30m": 1_800_000, "1h": 3_600_000, "4h": 14_400_000}

JANELA = 6            # velas do movimento contrário antes do gatilho
BASE_FLUXO = 100      # velas da referência do fluxo
MOVE_ATR = 1.0        # movimento contrário mínimo
RECENTE = 3           # o extremo tem de estar nas últimas RECENTE velas antes do gatilho (ou nele)
NOTA_GRAVA = 40       # abaixo disso o gatilho nem vira sinal (ruído no banco)
STOP_FOLGA_ATR = 0.3
STOP_MIN_ATR, STOP_MAX_ATR = 0.5, 4.0
CASCATA_LIQ_FRAC = 0.01
CASCATA_OI_PCT = -1.5
CASCATA_CORPO_ATR = 1.5
COMBUSTIVEL_FRAC = 0.005

_kl_cache = {}        # (ativo, tf) -> {"df": DataFrame, "ate_ms": fechamento da vela em formação}
_kl_lock = threading.Lock()
leituras = {}         # (ativo, tf) -> a última leitura, para o medidor (`GET /decisor`)


def _pts(x, cheio, meio):
    """20 se x >= cheio, 10 se x >= meio, 0 senão (None = 0)."""
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return 0
    return 20 if x >= cheio else (10 if x >= meio else 0)


# ------------------------------------------------------------------ dados

def _simbolo(ativo):
    return str(ativo).split(":")[0].replace("/", "").upper()


def _get_json(url, timeout=8):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.load(r)


def klines(ativo, tf, limite=180, agora_ms=None):
    """Velas do spot COM o volume taker (o ccxt descarta esse campo). Cache até a vela em
    formação fechar, pelo mesmo argumento do `signal_engine._velas`: o decisor só lê velas
    fechadas. Levanta em falha de rede."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms
    with _kl_lock:
        ent = _kl_cache.get((ativo, tf))
    if ent and agora_ms < ent["ate_ms"] and len(ent["df"]) >= limite:
        return ent["df"]
    dados = _get_json(f"{SPOT_KLINES}?symbol={_simbolo(ativo)}&interval={tf}&limit={int(limite)}")
    df = pd.DataFrame([[int(k[0]), float(k[1]), float(k[2]), float(k[3]), float(k[4]), float(k[5]),
                        float(k[7]), float(k[9])] for k in dados],
                      columns=["timestamp", "open", "high", "low", "close", "volume", "qvol", "taker_buy"])
    if len(df):
        with _kl_lock:
            _kl_cache[(ativo, tf)] = {"df": df, "ate_ms": int(df["timestamp"].iloc[-1]) + TF_MS.get(tf, 3_600_000)}
    return df


PARALELO = 8


def pre_carregar(ativos, tfs, agora_ms=None):
    """Baixa as velas de todos os pares em paralelo, antes do laço do decisor. A varredura roda no
    mesmo fio do ciclo que marca stop e trailing; baixando uma por vez, a virada da hora (26
    moedas x 2 gráficos) segurava o ciclo da conta A por mais de um minuto (medido em 11/12: 49 s
    contra 29 s da B na virada das 12:30, 3 min no primeiro ciclo). Falha de um par não sobe: o
    laço tenta de novo aquele par e registra a falha dele, como antes."""
    from concurrent.futures import ThreadPoolExecutor

    def um(par):
        try:
            klines(par[0], par[1], agora_ms=agora_ms)
            return True
        except Exception:
            return False
    pares = [(a, tf) for a in ativos for tf in tfs]
    with ThreadPoolExecutor(PARALELO) as pool:
        return sum(pool.map(um, pares))


def oi_variacao(ativo, minutos, agora_ms=None):
    """Variação % do open interest (em contratos, não em valor: o preço não entra) nos últimos
    `minutos`, de pontos de 5 min. None em falha ou sem pontos."""
    n = max(2, int(minutos // 5) + 1)
    try:
        dados = _get_json(f"{OI_HIST}?symbol={_simbolo(ativo)}&period=5m&limit={min(n, 500)}")
        v = [float(d["sumOpenInterest"]) for d in dados if float(d.get("sumOpenInterest") or 0) > 0]
    except Exception as e:
        log(f"[DX-1] OI de {ativo} indisponível: {type(e).__name__}: {str(e)[:100]}")
        return None
    if len(v) < 2:
        return None
    return (v[-1] / v[0] - 1) * 100


def preparar(df):
    df = df.copy()
    df["ema_r"] = ema(df["close"], 20)
    df["atr"] = atr(df, 14)
    df["rsi"] = rsi(df["close"], 14)
    return df


# ------------------------------------------------------------------ a regra (pura)

def contra_frac(df, d):
    """Fração do volume de cada vela feita pelo taker do lado CONTRÁRIO à entrada `d`."""
    buy = (df["taker_buy"] / df["volume"].replace(0, np.nan)).clip(0, 1)
    return buy if d == -1 else 1 - buy


def setup(df, i, d):
    """O movimento contrário: `(ok, extremo, idx_extremo, motivo)`."""
    if i < JANELA + 1 + BASE_FLUXO:
        return False, None, None, "velas insuficientes"
    a = float(df["atr"].iloc[i])
    if not a > 0:
        return False, None, None, "ATR n/d"
    trecho = df.iloc[i - JANELA:i + 1]
    ref = float(df["close"].iloc[i - JANELA - 1])
    if d == -1:
        k = int(trecho["high"].values.argmax()); ext = float(trecho["high"].iloc[k])
        mov = (ext - ref) / a
    else:
        k = int(trecho["low"].values.argmin()); ext = float(trecho["low"].iloc[k])
        mov = (ref - ext) / a
    idx = i - JANELA + k
    if mov < MOVE_ATR:
        return False, ext, idx, f"movimento contrário {mov:.1f} ATR"
    if idx < i - RECENTE:
        return False, ext, idx, "extremo velho"
    return True, ext, idx, f"movimento contrário {mov:.1f} ATR"


def gatilho(df, i, d):
    o, c, c1 = (float(df[x].iloc[j]) for x, j in (("open", i), ("close", i), ("close", i - 1)))
    cf = float(contra_frac(df, d).iloc[i])
    vira = (c < o and c < c1) if d == -1 else (c > o and c > c1)
    return bool(vira and not (cf >= 0.5)), cf


def nota_local(df, i, d, ext):
    """As três peças que só dependem das velas: RSI, fluxo e esticado."""
    a = float(df["atr"].iloc[i])
    r = df["rsi"].iloc[i - JANELA:i + 1]
    p_rsi = _pts(float(r.max()), 65, 58) if d == -1 else _pts(-float(r.min()), -35, -42)
    cf = contra_frac(df, d)
    vol = df["volume"]
    s6 = (cf * vol).rolling(JANELA).sum() / vol.rolling(JANELA).sum()
    base = s6.iloc[i - JANELA - BASE_FLUXO:i - JANELA]
    dp = float(base.std())
    z = (float(s6.iloc[i - 1]) - float(base.mean())) / dp if dp > 0 else None
    p_fluxo = _pts(z, 1.5, 0.75)
    e20 = float(df["ema_r"].iloc[i])
    est = ((ext - e20) if d == -1 else (e20 - ext)) / a
    p_est = _pts(est, 1.0, 0.3)
    return {"rsi": p_rsi, "fluxo": p_fluxo, "esticado": p_est,
            "rsi_ext": round(float(r.max() if d == -1 else r.min()), 1),
            "fluxo_z": None if z is None else round(z, 2), "esticado_atr": round(est, 2)}


def avaliar(df, i, d, extras):
    """A regra inteira sobre a vela fechada `i`, sem rede. `extras`: `z_sardinha`, `oi_janela`
    (% do OI no movimento), `oi_30` (% nos últimos 30 min), `liq_janela` e `liq_30`
    ({"long","short"} em USD, ou None = coletor fora), `qvol_janela`, `qvol_30` (USD negociado).
    Devolve None se não há setup+gatilho; senão o dicionário com nota, stop, barrado e peças."""
    ok, ext, idx, mot = setup(df, i, d)
    if not ok:
        return None
    vira, cf = gatilho(df, i, d)
    if not vira:
        return None
    a = float(df["atr"].iloc[i]); c = float(df["close"].iloc[i])
    stop = ext + STOP_FOLGA_ATR * a if d == -1 else ext - STOP_FOLGA_ATR * a
    dist_atr = abs(stop - c) / a
    if not (STOP_MIN_ATR <= dist_atr <= STOP_MAX_ATR) or (stop - c) * -d <= 0:
        return None
    p = nota_local(df, i, d, ext)
    zs = extras.get("z_sardinha")
    p["sardinha"] = _pts(None if zs is None else zs * -d, 1.0, 0.5)
    p["z_sardinha"] = zs
    oi_j = extras.get("oi_janela")
    p["oi"] = _pts(oi_j, 3.0, 1.5)
    p["oi_janela_pct"] = None if oi_j is None else round(oi_j, 2)
    lado_contra = "short" if d == -1 else "long"     # quem o movimento contrário liquida
    lado_entrada = "long" if d == -1 else "short"    # quem a entrada empurra para a liquidação
    lj, qj = extras.get("liq_janela"), extras.get("qvol_janela") or 0
    p["combustivel"] = 0
    if lj is not None and qj > 0 and lj[lado_contra] >= COMBUSTIVEL_FRAC * qj \
            and lj[lado_contra] >= 2 * lj[lado_entrada]:
        p["combustivel"] = 10
    nota = min(100, p["rsi"] + p["fluxo"] + p["esticado"] + p["sardinha"] + p["oi"] + p["combustivel"])
    barrado = None
    l30, q30 = extras.get("liq_30"), extras.get("qvol_30") or 0
    if l30 is not None and q30 > 0 and l30[lado_entrada] >= CASCATA_LIQ_FRAC * q30:
        barrado = (f"cascata: {l30[lado_entrada] / q30 * 100:.1f}% do volume de 30 min em "
                   f"{'comprados' if d == -1 else 'vendidos'} liquidados")
    corpo = abs(c - float(df["open"].iloc[i])) / a
    oi30 = extras.get("oi_30")
    if barrado is None and oi30 is not None and oi30 <= CASCATA_OI_PCT and corpo >= CASCATA_CORPO_ATR:
        barrado = f"cascata: open interest {oi30:+.1f}% em 30 min com vela de {corpo:.1f} ATR"
    p.update(liq_ok=lj is not None, mov=mot, contra_gatilho=round(cf, 3), stop_atr=round(dist_atr, 2))
    return {"nota": int(nota), "stop": stop, "preco": c, "barrado": barrado, "pecas": p,
            "idx_extremo": idx}


def motivos(r, d):
    p = r["pecas"]
    lado = "repique" if d == -1 else "queda"
    partes = [f"{lado} saturado ({VERSAO_REGRA})", p["mov"],
              f"RSI {p['rsi_ext']:.0f} ({p['rsi']})",
              f"fluxo z {p['fluxo_z'] if p['fluxo_z'] is not None else 'n/d'} ({p['fluxo']})",
              f"esticado {p['esticado_atr']:.1f} ATR ({p['esticado']})",
              f"sardinha z {p['z_sardinha'] if p['z_sardinha'] is not None else 'n/d'} ({p['sardinha']})",
              f"OI {p['oi_janela_pct'] if p['oi_janela_pct'] is not None else 'n/d'}% ({p['oi']})"]
    partes.append(f"liq {'+10 combustível' if p['combustivel'] else ('ok' if p['liq_ok'] else 'n/d')}")
    return ", ".join(partes)


# ------------------------------------------------------------------ ao vivo

def analisa(ativo, tf, agora_ms=None):
    """O decisor numa moeda/gráfico. Devolve o sinal (dict no formato do `signal_engine`, com
    `status` = 'novo' ou BARRADO) ou None. Guarda a leitura em `leituras` mesmo sem sinal.
    Levanta só em falha das velas; o resto vira "n/d"."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms
    lado = tendencia.lado(ativo, "d1", agora_ms)
    lado = None if lado is None else int(lado)
    lei = {"ativo": ativo, "tf": tf, "lado_d1": lado, "ts_ms": int(agora_ms), "setup": False,
           "gatilho": False, "pre_nota": None, "motivo": None}
    leituras[(ativo, tf)] = lei
    if lado not in (1, -1):
        lei["motivo"] = "diário sem lado"
        return None
    d = int(lado)
    df = preparar(klines(ativo, tf))
    i = len(df) - 2                              # a última vela FECHADA
    ok, ext, _idx, mot = setup(df, i, d)
    lei["motivo"] = mot
    if ext is not None and i >= JANELA + 1 + BASE_FLUXO:
        pl = nota_local(df, i, d, ext)
        lei["pre_nota"] = pl["rsi"] + pl["fluxo"] + pl["esticado"]
        lei["pecas"] = pl
    lei["setup"] = ok
    if not ok:
        return None
    vira, _ = gatilho(df, i, d)
    lei["gatilho"] = vira
    if not vira:
        lei["motivo"] = mot + "; esperando o gatilho"
        return None
    vela_ms = int(df["timestamp"].iloc[i + 1])
    tfm = TF_MS.get(tf, 3_600_000)
    extras = {"z_sardinha": None, "oi_janela": None, "oi_30": None, "liq_janela": None, "liq_30": None}
    try:
        extras["z_sardinha"] = termometro.z_posicao(ativo, ref_ms=vela_ms, agora_ms=agora_ms).get("z_sardinha")
    except Exception as e:
        log(f"[DX-1] sardinha de {ativo}: {e}")
    extras["oi_janela"] = oi_variacao(ativo, max(30, JANELA * tfm / 60000))
    extras["oi_30"] = oi_variacao(ativo, 30)
    ini_janela = int(df["timestamp"].iloc[i - JANELA])
    extras["qvol_janela"] = float(df["qvol"].iloc[i - JANELA:i + 1].sum())
    n30 = max(1, int(round(1_800_000 / tfm)))
    extras["qvol_30"] = float(df["qvol"].iloc[i - n30 + 1:i + 1].sum())
    try:
        extras["liq_janela"] = liquidacoes.soma(ativo, ini_janela, vela_ms)
        extras["liq_30"] = liquidacoes.soma(ativo, vela_ms - 1_800_000, vela_ms)
    except Exception as e:
        log(f"[DX-1] liquidações de {ativo}: {e}")
    r = avaliar(df, i, d, extras)
    if r is None:
        lei["motivo"] = "stop fora da faixa"
        return None
    lei.update(nota=r["nota"], barrado=r["barrado"], motivo=r["barrado"] or f"gatilho com nota {r['nota']}")
    if r["nota"] < NOTA_GRAVA:
        return None
    s = {"ativo": ativo, "tf": tf, "tipo": TIPO, "direcao": "LONG" if d == 1 else "SHORT",
         "conviccao": r["nota"], "motivos": motivos(r, d), "preco": mercado.arred_preco(r["preco"]),
         "stop_sugerido": mercado.arred_preco(r["stop"]),
         "adx": None, "n_fatores": None, "vela_ms": vela_ms,
         "status": BARRADO if r["barrado"] else "novo", "rejeicao": r["barrado"],
         "dx": json.dumps({k: v for k, v in r["pecas"].items()}, ensure_ascii=False, default=float)}
    return s
