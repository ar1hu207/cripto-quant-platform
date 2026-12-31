"""[PE-1] Motor de probabilidade: a chance de cada oportunidade e o valor esperado dela.

Pedido do dono em 31/12/2026: em vez de uma regra que decide sozinha, muitas leituras juntas virando
probabilidade, com compra e venda separadas, e o tamanho saindo do risco. Aqui os setups (rompimento
e DX-1) só PROPÕEM. Para cada proposta, um modelo por lado responde três chances em 48 h: +2R antes
de -1R, -1R antes, nenhum dos dois. O valor esperado é

    E = soma de chance x R líquido médio que o plano de saída rendeu em cada cenário

já com taxa e funding. `autotrader` abre só com E > 0, ordena por E e dimensiona por `peso`.

O que a medida disse (`testes/PE-1`, fora do repo; critérios escritos antes; 2023-01 a 2026-09, modelo
retreinado a cada trimestre só com o passado, 7h às 19h):
  * VENDA separa: E > 0 rendeu +0,150R [-0,012; +0,318] e E <= 0, -0,085R; diferença +0,235R
    [+0,063; +0,416].
  * COMPRA não separa: E > 0 rendeu -0,025R. Pela regra escrita antes, ela nasce em SOMBRA
    (`pe_compra=sombra`): a chance é gravada e nada abre.
  * De outubro a dezembro de 2026 o modelo NÃO confirmou (E > 0 pior que E <= 0 na venda), e a queda
    máxima da carteira foi 44% com os dois lados e 41% só vendendo, contra a meta de 25%. Não passou
    na régua inteira. É por isso que só roda em conta de papel; o juiz são os trades novos.

`pe-v1` é fixo: parâmetro novo é versão nova, com outro critério escrito antes. A versão-sintoma, que
não foi feita: somar condicionais ao gatilho até o histórico ficar bonito.

As leituras são as que o scan já anota no sinal; só o retrato do mercado (BTC e as outras moedas) é
montado aqui, do cache diário do `tendencia`. Falha em qualquer uma: E fica NULL e o motor não abre."""
import json
import math
import os
import statistics
import threading

import db
import simulador
import tendencia
from logbot import log

VERSAO = "pe-v1"
MODOS = ("off", "sombra", "ativo")
COMPRAS = ("sombra", "abre")
ARQ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "modelos", "chance_pe1.json")
LEITURAS = ["dx", "h1", "nota", "stop_rel", "rsi_d1", "ret7_d1", "ret1_d1", "dvol_pct", "vol_rel", "parede",
            "prim", "funding30", "z_sardinha", "z_baleia", "btc_lado", "btc_rsi", "btc_ret7", "btc_ret1",
            "amplitude", "mediana_ret7"]
TFS = ("30m", "1h")               # os gráficos em que o modelo treinou
NOTA_DX = 40                      # a nota mínima do treino (a de gravação do DX-1)
E_CHEIO = 0.15                    # E a partir do qual o risco é inteiro; abaixo, metade
TETO_LADO = 0.03                  # risco aberto somado de um mesmo lado, fração da banca
FREIO = ((0.20, 0.25), (0.10, 0.50))     # queda do pico -> fração do risco
MERCADO_MIN = 0.8                 # fração das moedas com diário lido para o retrato valer

_modelo = None
_lock = threading.Lock()


def modo(cfg):
    """O modo vigente. Só existe na conta de papel: na instância da corretora, ou com `corretora`
    fora do papel, é `off` mesmo que o banco diga outra coisa (a config já recusa; isto é o cinto)."""
    m = str((cfg or {}).get("pe_modo", "off") or "off").strip().lower()
    if m not in MODOS or m == "off":
        return "off"
    em_corretora = str(cfg.get("corretora") or "papel").strip().lower() != "papel"
    if em_corretora or os.environ.get("CORRETORA_HABILITADA") == "1":
        return "off"
    return m


def lado_abre(cfg, direcao):
    return str(direcao).upper() == "SHORT" or str(cfg.get("pe_compra", "sombra")) == "abre"


# ------------------------------------------------------------------------------- o modelo
def modelo():
    global _modelo
    with _lock:
        if _modelo is None:
            with open(ARQ, encoding="utf-8") as f:
                m = json.load(f)
            if m["leituras"] != LEITURAS or m["versao"] != VERSAO:
                raise ValueError("modelo de outra versão ou com leituras em outra ordem")
            for lado in m["lados"].values():
                lado["_arv"] = [tuple(a[k] for k in ("c", "f", "t", "m", "l", "r", "folha", "v"))
                                for a in lado["arvores"]]
            _modelo = m
    return _modelo


def prever(x, direcao):
    """`(p_alvo, p_stop, p_nada, E)`. Percorre as árvores como o sklearn: `x <= limiar` vai à
    esquerda, ausente vai para o lado que o treino aprendeu."""
    m = modelo()["lados"][str(direcao).upper()]
    s = list(m["base"])
    for c, f, t, falta, l, r, folha, v in m["_arv"]:
        no = 0
        while not folha[no]:
            a = x[f[no]]
            esq = bool(falta[no]) if a != a else a <= t[no]
            no = l[no] if esq else r[no]
        s[c] += v[no]
    topo = max(s)
    e = [math.exp(z - topo) for z in s]
    p = [z / sum(e) for z in e]
    return p[0], p[1], p[2], sum(a * b for a, b in zip(p, m["r_cenario"]))


# ------------------------------------------------------------------------------- as leituras
def _num(v):
    try:
        return float("nan") if v is None else float(v)
    except (TypeError, ValueError):
        return float("nan")


def mercado_do_dia(ativos):
    """BTC e o conjunto das moedas no diário fechado de ontem. Sai do cache do `tendencia` (uma
    requisição por moeda por dia UTC, que o filtro d1 já faz). Levanta se faltar moeda demais:
    amplitude medida em meia dúzia delas é outra leitura."""
    lados, rets = [], []
    for a in ativos:
        try:
            l, c = tendencia.lado(a, "d1"), tendencia.contexto(a)
        except Exception:
            continue
        if l is None:
            continue
        lados.append(l)
        if c["ret7"] is not None:
            rets.append(c["ret7"])
    if not ativos or len(lados) < MERCADO_MIN * len(ativos) or not rets:
        raise RuntimeError(f"diário de só {len(lados)} de {len(ativos)} moedas")
    b, c = tendencia.lado("BTC/USDT", "d1"), tendencia.contexto("BTC/USDT")
    return {"btc_lado": b, "btc_rsi": c["rsi"], "btc_ret7": c["ret7"], "btc_ret1": c["ret1"],
            "amplitude": sum(l == 1 for l in lados) / len(lados), "mediana_ret7": statistics.median(rets)}


def nota_do_treino(s):
    """A nota como o treino a viu: a do DX-1 sem os 10 pontos de liquidação, que não têm histórico."""
    n = _num(s.get("conviccao"))
    if s.get("tipo") == "exaustao" and s.get("dx"):
        p = json.loads(s["dx"]) if isinstance(s["dx"], str) else s["dx"]
        n = min(n, sum(_num(p.get(k) or 0) for k in ("rsi", "fluxo", "esticado", "sardinha", "oi")))
    return n


def vetor(s, tf, merc):
    parede = _num(s.get("parede_4h"))
    d = {"dx": float(s["tipo"] == "exaustao"), "h1": float(tf == "1h"), "nota": nota_do_treino(s),
         "stop_rel": abs(float(s["preco"]) - float(s["stop_sugerido"])) / float(s["preco"]),
         "parede": min(parede, 10.0) if parede == parede else parede,
         "prim": {"alta": 1.0, "baixa": -1.0}.get(s.get("primaria"), float("nan"))}
    for k in ("rsi_d1", "ret7_d1", "ret1_d1", "dvol_pct", "vol_rel", "funding30", "z_sardinha", "z_baleia"):
        d[k] = _num(s.get(k))
    d.update({k: _num(v) for k, v in merc.items()})
    return [d[k] for k in LEITURAS]


def anotar(s, ativo, tf, cfg, ativos):
    """Grava no sinal `pe_e`, `pe_alvo`, `pe_stop` e `pe_versao`. Não levanta e não custa o sinal: sem
    chance calculada as colunas saem NULL, e o motor ligado não abre o que não mediu.

    Fica sem medida o que o treino não viu: gráfico fora de `TFS`, reversão, DX-1 de nota baixa e
    sinal que não está a favor do diário."""
    if modo(cfg) == "off" or tf not in TFS or s.get("tipo") not in ("tendencia", "exaustao"):
        return
    try:
        d = 1 if str(s["direcao"]).upper() == "LONG" else -1
        if tendencia.lado(ativo, "d1") != d:
            return
        if s["tipo"] == "exaustao" and not nota_do_treino(s) >= NOTA_DX:
            return
        # O diário é a base do modelo: sem ele não há medida, em vez de uma chance de meia leitura.
        if s.get("rsi_d1") is None or s.get("ret7_d1") is None or not s.get("stop_sugerido"):
            return
        a, st, _, e = prever(vetor(s, tf, mercado_do_dia(ativos)), s["direcao"])
        s.update(pe_e=round(e, 4), pe_alvo=round(a, 4), pe_stop=round(st, 4), pe_versao=VERSAO)
    except Exception as ex:
        log(f"[PE-1] chance de {ativo} {tf} não calculada: {type(ex).__name__}: {str(ex)[:120]}")


# ------------------------------------------------------------------------------- o risco
def queda_da_banca():
    """Quanto a banca realizada está abaixo do pico, de 0 a 1. O caminho é refeito dos `trades` (não da
    `equity`, que é podada e oscila com o lucro aberto)."""
    with db.conectar() as con:
        atual = float(con.execute("SELECT atual FROM banca WHERE id=1").fetchone()["atual"])
        pnls = [float(r["pnl_reais"] or 0) for r in con.execute(
            "SELECT pnl_reais FROM trades ORDER BY fechado_em, id")]
    saldo = pico = atual - sum(pnls)
    for p in pnls:
        saldo += p
        pico = max(pico, saldo)
    return max(0.0, 1 - atual / pico) if pico > 0 else 1.0


def freio(queda):
    for corte, f in FREIO:
        if queda >= corte:
            return f
    return 1.0


def peso(e):
    return 1.0 if e >= E_CHEIO else 0.5


def risco_por_lado(abertas):
    """Risco comprometido em cada lado, pelo que cada entrada arriscou ao ABRIR. Pelo stop de agora, a
    posição que já foi ao 0x0 sairia da conta e o lado encheria de novo com a mesma aposta."""
    r = {"LONG": 0.0, "SHORT": 0.0}
    for p in abertas:
        v = p.get("risco_abertura")
        if v is None:
            v = simulador._risco_posicao(p["valor_reais"], p["alavancagem"],
                                         p.get("entrada") or p.get("preco_limite"), p["stop"])
        lado = str(p["direcao"]).upper()
        r[lado] = r.get(lado, 0.0) + float(v or 0)
    return r
