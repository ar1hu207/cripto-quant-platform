# -*- coding: utf-8 -*-
"""[NT-1] A nota do sinal (`nota.py`) e a chave `auto_nota_modo`.

A paridade completa (os 26 fatores contra as linhas do T25, com o dado bruto da pesquisa) roda
fora do repositorio, em `testes/NOTA-PR1-2026-12-06/paridade.py`, porque o dado da pesquisa nao
mora aqui. O que fica na suite: o modelo exportado preve o mesmo que o sklearn congelado, o
nucleo respeita o corte no tempo e o lado, a nota nunca derruba o sinal, e a chave so ORDENA.
"""
import json
import math
import os

import numpy as np
import pandas as pd
import pytest

import api
import autotrader
import db
import nota
import signal_engine
from pesquisa import backtest_portfolio as bp

AQUI = os.path.dirname(os.path.abspath(__file__))
_CALCULAR = nota.calcular        # a de verdade: o conftest troca por um duble a cada teste
M5, H, DIA = nota.M5, nota.H, nota.DIA


# ------------------------------------------------------------------------------- o modelo
def test_o_modelo_exportado_preve_o_mesmo_que_o_sklearn_congelado():
    """40 linhas do T25 (10 com fator ausente) e o `predict_proba` do sklearn 1.9.1 que o
    lacrado julgou. Igual a 1e-12: arredondamento, nao modelo diferente."""
    A = json.load(open(os.path.join(AQUI, "nota_amostra.json"), encoding="utf-8"))
    assert A["fatores"] == nota.NOMES
    for x, p in zip(A["x"], A["p"]):
        assert nota.prever([float("nan") if v is None else v for v in x]) == pytest.approx(p, abs=1e-12)


def test_o_modelo_recusa_fatores_em_outra_ordem(tmp_path, monkeypatch):
    M = json.load(open(nota.ARQ_MODELO, encoding="utf-8"))
    M["fatores"] = M["fatores"][::-1]
    arq = tmp_path / "m.json"
    arq.write_text(json.dumps(M), encoding="utf-8")
    monkeypatch.setattr(nota, "ARQ_MODELO", str(arq))
    monkeypatch.setattr(nota, "_modelo", None)
    with pytest.raises(ValueError):
        nota.modelo()
    monkeypatch.setattr(nota, "_modelo", None)


# ------------------------------------------------------------------------------- o núcleo
T0 = int(pd.Timestamp("2026-03-02 00:00").value // 10**6)       # segunda-feira, 00:00 UTC
TF = "1h"


def _velas(n, tf_ms, t_fim, base=100.0, passo=0.3, seed=1):
    """n velas que terminam em `t_fim` (fechamento da ultima), em alta com ruido."""
    rng = np.random.default_rng(seed)
    c = base + passo * np.arange(n) + rng.normal(0, 0.4, n)
    t0 = t_fim - n * tf_ms
    return [[t0 + k * tf_ms, c[k] - 0.1, c[k] + 0.6, c[k] - 0.6, c[k], 50 + 30 * rng.random()] for k in range(n)]


def _cenario():
    """Tabela do grafico com o sinal na vela que fecha em D, e um contexto montado a mao."""
    D = T0 + 14 * H
    tab, i = nota.tabela(_velas(300, H, D), TF, D)
    grade = np.arange(D - 3 * DIA, D + H, M5, dtype=np.int64)          # rotulos de 5 em 5 min
    ctx = {"tf_ms": H,
           "a1h": (np.array([D - H, D], dtype=np.int64), np.array([1.5, 2.0])),
           "dia": (np.array([D - DIA + 10 * H], dtype=np.int64), np.array([250.0]), np.array([90.0])),
           "h4": (np.array([D - 4 * H, D], dtype=np.int64), np.array([-1.0, 1.0])),
           "c5": (np.array([D - 168 * H, D - 24 * H], dtype=np.int64), np.array([150.0, 180.0])),
           "b5": (np.array([D - 24 * H, D - H, D], dtype=np.int64), np.array([50_000.0, 52_000.0, 52_520.0])),
           "z": {k: (np.array([D - 2 * H, D - H, D], dtype=np.int64), np.array([v, v + 0.1, 9.0]))
                 for k, v in (("z_sard", 0.5), ("z_bal", -0.4), ("z_dif", -0.9))},
           "oi": (grade, 1000.0 + (grade - grade[0]) / M5),
           "tk": (grade, np.log(np.where(grade < D, 1.2, 5.0))),
           "fu": (np.array([D - 16 * H, D - 8 * H, D], dtype=np.int64), np.array([0.0001, -0.0003, 0.9]))}
    return D, tab, i, ctx


def _F(dd, ctx=None):
    D, tab, i, c = _cenario()
    return D, tab, i, dict(zip(nota.NOMES, nota.fatores(tab, i, dd, ctx or c)))


def test_tabela_exige_a_vela_que_fecha_em_D():
    D, _, _, _ = _cenario()
    raw = _velas(300, H, D)
    assert nota.tabela(raw, TF, D)[1] == 299
    assert nota.tabela(raw[:-1], TF, D) == (None, None)                    # a vela do sinal falta
    assert nota.tabela(raw, TF, D - H)[1] == 298                           # a de D ainda nao fechou


def test_nada_do_instante_D_em_diante_entra():
    """O ultimo ponto de z, OI, taker e funding esta em D com valor absurdo (9, salto, 5,0, 0,9):
    o corte e estrito, como no T25, e nenhum deles aparece."""
    D, tab, i, F = _F(1)
    assert F["z_sard"] == pytest.approx(0.6)                               # o de D-1h, nao o de D
    assert F["fund_ult"] == pytest.approx(-0.0003)
    assert F["taker"] == pytest.approx(math.log(1.2))
    L = D - M5                                                              # ultimo rotulo de OI < D
    oi = lambda t: 1000.0 + (t - (D - 3 * DIA)) / M5                        # noqa: E731
    assert F["doi1h"] == pytest.approx(oi(L) / oi(L - H) - 1)
    assert F["doi24h"] == pytest.approx(oi(L) / oi(L - 24 * H) - 1)


def test_o_lado_vira_o_que_e_orientado_e_so_isso():
    _, tab, i, L = _F(1)
    _, _, _, S = _F(-1)
    for n in ("conv", "ema_gap", "ret24", "ret7d", "h4_favor", "btc1h", "btc24h", "z_sard",
              "z_bal", "z_dif", "taker", "fund_ult"):
        assert S[n] == pytest.approx(-L[n]), n
    for n in ("adx", "vol_rel", "atr_pct", "doi1h", "doi24h", "h_liq", "hora_sen", "hora_cos",
              "dia_sem", "domingo"):
        assert S[n] == pytest.approx(L[n]), n
    assert S["rsi_or"] == pytest.approx(100 - L["rsi_or"])
    assert (S["dist_favor"], S["dist_contra"]) == pytest.approx((L["dist_contra"], L["dist_favor"]))


def test_as_contas_de_preco_usam_o_atr_do_1h_e_o_btc():
    D, tab, i, F = _F(1)
    cl = float(tab.close.iloc[i])
    assert F["ret24"] == pytest.approx((cl - 180.0) / 2.0)
    assert F["ret7d"] == pytest.approx((cl - 150.0) / 2.0)
    assert F["dist_favor"] == pytest.approx((250.0 - cl) / 2.0)
    assert F["btc1h"] == pytest.approx(1.0)
    assert F["btc24h"] == pytest.approx(5.04)
    assert F["h4_favor"] == 1.0
    assert F["atr_pct"] == pytest.approx(tab.atr.iloc[i] / cl * 100)


def test_o_relogio_e_utc_e_a_hora_da_liquidacao():
    D, _, _, F = _F(1)
    assert pd.Timestamp(D, unit="ms") == pd.Timestamp("2026-03-02 14:00")    # segunda, 14h UTC
    assert F["h_liq"] == pytest.approx(2.0)                                   # 16h UTC liquida
    assert F["dia_sem"] == 0.0 and F["domingo"] == 0.0
    assert F["hora_sen"] == pytest.approx(math.sin(2 * math.pi * 14 / 24))


def test_metrica_velha_vira_ausente_e_nao_valor_antigo():
    """Tolerancias do T25: z ate 2h, OI e taker ate 15 min. Mais velho que isso e NaN (o modelo
    tem caminho proprio para ausente), nunca o ultimo valor que sobrou."""
    D, tab, i, ctx = _cenario()
    ctx = dict(ctx)
    velho = np.array([D - 3 * H], dtype=np.int64)
    ctx["z"] = {k: (velho, np.array([1.0])) for k in ctx["z"]}
    ctx["tk"] = (np.array([D - 16 * 60_000], dtype=np.int64), np.array([0.1]))
    ctx["oi"] = (np.array([D - 24 * H - 16 * 60_000, D - H - 16 * 60_000, D - 16 * 60_000], dtype=np.int64),
                 np.array([1.0, 1.0, 1.0]))
    F = dict(zip(nota.NOMES, nota.fatores(tab, i, 1, ctx)))
    for n in ("z_sard", "z_bal", "z_dif", "taker", "doi1h", "doi24h"):
        assert math.isnan(F[n]), n
    assert 0 < nota.prever(list(F.values())) < 1


def test_rotulo_das_metricas_da_api():
    """Conferido em 06/12 contra o arquivo diario que o treino leu (BTC, ETH, SOL; 3 dias): OI e
    razoes = timestamp + 5 min; taker = timestamp + 10 min. Mudar isto desloca todo fator de
    metricas em uma vela."""
    assert nota.ROTULO_MS == {"oi": 5 * 60_000, "glob": 5 * 60_000, "top": 5 * 60_000, "taker": 10 * 60_000}


def test_z_das_razoes_usa_o_minuto_00_e_168_pontos():
    t = np.arange(0, 200 * H, M5, dtype=np.int64) + T0
    rng = np.random.default_rng(3)
    glob = list(zip(t, np.exp(rng.normal(0, 0.1, len(t)))))
    top = list(zip(t, np.exp(rng.normal(0, 0.1, len(t)))))
    z = nota.serie_z(glob, top)
    zt, zv = z["z_sard"]
    assert (zt % H == 0).all()
    assert zt[0] == T0 + 167 * H                                     # o 168o ponto horario
    x = pd.Series(np.log([v for tt, v in glob if tt % H == 0]))
    assert zv[-1] == pytest.approx((x.iloc[-1] - x.mean()) / x.std())


# ------------------------------------------------------------------------------- anotar
def _s(**k):
    s = dict(ativo="SOL/USDT", tf="1h", tipo="tendencia", direcao="LONG", conviccao=70, vela_ms=T0)
    s.update(k)
    return s


@pytest.mark.parametrize("fora", [dict(tipo="reversao"), dict(tf="4h"), dict(tf="5m"), dict(conviccao=59),
                                  dict(vela_ms=None)])
def test_so_o_universo_do_treino_ganha_nota(monkeypatch, fora):
    def nao_chame(*a):
        raise AssertionError("fora do universo do treino nao vai a rede")
    monkeypatch.setattr(nota, "calcular", nao_chame)
    s = _s(**fora)
    nota.anotar(s)
    assert "nota" not in s


def test_a_nota_e_calculada_uma_vez_por_vela(monkeypatch):
    chamadas = []

    def falso(ativo, tf, direcao, vela_ms):          # a assinatura da `calcular` de verdade
        chamadas.append((ativo, tf, direcao, vela_ms))
        return 0.4321
    monkeypatch.setattr(nota, "calcular", falso)
    for _ in range(3):
        s = _s()
        nota.anotar(s)
        assert s["nota"] == 0.4321
    assert chamadas == [("SOL/USDT", "1h", "LONG", T0)]


def test_anotar_chama_a_calcular_de_verdade_com_os_argumentos_no_lugar(monkeypatch):
    """07/12: o deploy da PR #66 passou o instante da vela no lugar do lado (`int('LONG')`), e
    toda nota saiu NULL. O duble antigo aceitava qualquer ordem. Aqui roda a `calcular` real, com
    a rede trocada por uma vela que nao fecha em D: ela tem de devolver None sem levantar."""
    monkeypatch.setattr(nota, "calcular", _CALCULAR)
    pedidos = []

    def velas(ativo, tf, limite):
        pedidos.append((ativo, tf))
        return []
    monkeypatch.setattr(nota, "_klines", velas)
    s = _s()
    nota.anotar(s)
    assert pedidos == [("SOL/USDT", "1h")] and "nota" not in s
    assert not nota._falhou, "a conta levantou: argumento fora do lugar"


def test_falha_nao_derruba_o_sinal_e_espera_antes_de_tentar_de_novo(monkeypatch):
    chamadas = []

    def cai(*a, **kw):
        chamadas.append(kw)
        raise TimeoutError("fapi")
    monkeypatch.setattr(nota, "calcular", cai)
    for _ in range(3):
        s = _s()
        nota.anotar(s)
        assert "nota" not in s
    assert len(chamadas) == 1


def test_o_scan_grava_a_nota_no_sinal(banco):
    s = dict(ativo="SOL/USDT", tf="1h", tipo="tendencia", direcao="LONG", conviccao=70,
             motivos="x", preco=100.0, stop_sugerido=97.0, vela_ms=T0, nota=0.3712)
    with db.conectar() as con:
        signal_engine._gravar(con, "2026-03-02 11:00:05", s, "SOL/USDT", "1h", "novo", None)
        s2 = dict(s, ativo="ETH/USDT")
        del s2["nota"]
        signal_engine._gravar(con, "2026-03-02 11:00:05", s2, "ETH/USDT", "1h", "novo", None)
        notas = {r[0]: r[1] for r in con.execute("SELECT ativo, nota FROM sinais")}
    assert notas == {"SOL/USDT": 0.3712, "ETH/USDT": None}


# ------------------------------------------------------------------------------- a chave
ATIVOS = ("ATOM/USDT", "ETC/USDT", "BTC/USDT")
BASE = {"risco_por_trade": "0.01", "auto_max_posicoes": "1"}


def _rodar(sinais, **cfg):
    """Um ciclo com UMA vaga. `sinais` = [(ativo, conviccao, tipo, nota)]: quem abre e quem a
    ordem escolheu."""
    with bp.Ambiente("2026-03-01 08:00:30", cfg=dict(BASE, **cfg), banca=10000.0) as amb:
        amb.precos.mapa = {a: 100.0 for a in ATIVOS}
        for ativo, conv, tipo, n in sinais:
            with db.conectar() as c:
                c.execute("INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,"
                          "stop_sugerido,status,nota) VALUES('2026-03-01 08:00:00',?,'1h',?,'LONG',?,"
                          "'x',100,97,'novo',?)", (ativo, tipo, conv, n))
        res = autotrader.auto_executar(None)
    return res, [a["ativo"] for a in res["abertos"]]


NOTAS = [("ATOM/USDT", 90, "tendencia", 0.21), ("ETC/USDT", 70, "tendencia", 0.44)]


def test_nasce_desligada_e_a_vaga_vai_para_a_conviccao(banco):
    assert db.CONFIG_PADRAO["auto_nota_modo"] == "off"
    res, ab = _rodar(NOTAS)
    assert ab == ["ATOM/USDT"] and res["ordem"] == "conviccao"


def test_ordenar_da_a_vaga_para_a_maior_nota(banco):
    res, ab = _rodar(NOTAS, auto_nota_modo="ordenar")
    assert ab == ["ETC/USDT"] and res["ordem"] == "nota"


def test_com_vaga_para_todos_a_chave_nao_muda_quem_entra(banco):
    _, off = _rodar(NOTAS, auto_max_posicoes="5")
    _, on = _rodar(NOTAS, auto_max_posicoes="5", auto_nota_modo="ordenar")
    assert sorted(off) == sorted(on) == ["ATOM/USDT", "ETC/USDT"]


@pytest.mark.parametrize("sem", [("BTC/USDT", 80, "reversao", None), ("BTC/USDT", 80, "tendencia", None)])
def test_candidato_sem_nota_volta_o_ciclo_para_a_conviccao(banco, sem):
    res, ab = _rodar(NOTAS + [sem], auto_nota_modo="ordenar")
    assert ab == ["ATOM/USDT"] and res["ordem"].startswith("conviccao")


def test_o_catalogo_aceita_off_e_ordenar_e_tem_racional():
    assert api.CONFIG_CATALOGO["auto_nota_modo"] == ("enum", ("off", "ordenar"))
    assert "NÃO barra" in api.CONFIG_RACIONAL["auto_nota_modo"]
