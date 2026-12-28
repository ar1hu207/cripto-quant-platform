# -*- coding: utf-8 -*-
"""[DX-1] O decisor de exaustão e o coletor de liquidações.

O que estes testes travam: (1) a regra sobre velas sintéticas, nos dois lados, sem rede; (2) a
antimanipulação barra a entrada quando há cascata NA direção dela, por liquidação ou por open
interest, e não barra quando a cascata é a do movimento contrário; (3) o coletor soma por bloco
de 5 min e diz "não sei" (None) quando não está de pé; (4) a varredura só roda o decisor com a
chave ligada e nunca na conta que opera em corretora; (5) `dx_exclusivo` deixa a fila só com o
decisor; (6) a rota do medidor monta o placar desde que a chave foi ligada.
"""
import json
import time

import numpy as np
import pandas as pd
import pytest

import api
import autotrader
import db
import exaustao
import liquidacoes
import signal_engine
from pesquisa import backtest_portfolio as bp

N = 180
TF = 1_800_000


def _velas(rally=6, passo=0.6, gatilho=-0.8, compra_rally=0.75, compra_gatilho=0.3, seed=0):
    """Mercado parado em ~100 (ATR ~1) e, nas `rally` velas antes da vela de gatilho, um repique
    de `passo` por vela com o taker comprando `compra_rally` do volume. A vela de gatilho (a
    penúltima, a última FECHADA) anda `gatilho` com o taker comprando `compra_gatilho`."""
    rng = np.random.default_rng(seed)
    closes = list(100 + rng.normal(0, 0.4, N - rally - 2))
    compra = list(np.clip(0.5 + rng.normal(0, 0.03, len(closes)), 0, 1))
    for _ in range(rally):
        closes.append(closes[-1] + passo)
        compra.append(compra_rally)
    closes.append(closes[-1] + gatilho)
    compra.append(compra_gatilho)
    closes.append(closes[-1])                     # a vela em formação
    compra.append(0.5)
    linhas = []
    for k, c in enumerate(closes):
        o = closes[k - 1] if k else c
        hi, lo = max(o, c) + 0.3, min(o, c) - 0.3
        linhas.append([k * TF, o, hi, lo, c, 1000.0, 1000.0 * c, 1000.0 * compra[k]])
    return pd.DataFrame(linhas, columns=["timestamp", "open", "high", "low", "close", "volume",
                                         "qvol", "taker_buy"])


def _espelho(df):
    """O mesmo mercado de cabeça para baixo: repique vira queda, comprador vira vendedor."""
    e = df.copy()
    e["open"], e["close"] = 200 - df["open"], 200 - df["close"]
    e["high"], e["low"] = 200 - df["low"], 200 - df["high"]
    e["taker_buy"] = df["volume"] - df["taker_buy"]
    return e


SEM = {"z_sardinha": None, "oi_janela": None, "oi_30": None, "liq_janela": None, "liq_30": None,
       "qvol_janela": 1e6, "qvol_30": 1e5}


# ------------------------------------------------------------------ a regra
def test_repique_saturado_no_diario_de_baixa_vira_venda_com_stop_acima_do_topo():
    df = exaustao.preparar(_velas())
    i = len(df) - 2
    r = exaustao.avaliar(df, i, -1, SEM)
    assert r is not None and r["barrado"] is None
    p = r["pecas"]
    assert (p["rsi"], p["fluxo"], p["esticado"]) == (20, 20, 20)
    assert (p["sardinha"], p["oi"], p["combustivel"]) == (0, 0, 0)     # sem dado = 0, nunca chute
    assert r["nota"] == 60
    topo = float(df["high"].iloc[i - exaustao.JANELA:i + 1].max())
    assert r["stop"] > topo > r["preco"]


def test_o_espelho_vira_compra_com_a_mesma_nota():
    df = exaustao.preparar(_espelho(_velas()))
    i = len(df) - 2
    r = exaustao.avaliar(df, i, 1, SEM)
    assert r is not None and r["nota"] == 60 and r["stop"] < r["preco"]


def test_sem_gatilho_nao_ha_sinal():
    """O repique ainda subindo, ou a vela vermelha com o taker ainda comprando: espera."""
    df = exaustao.preparar(_velas(gatilho=+0.5))
    assert exaustao.avaliar(df, len(df) - 2, -1, SEM) is None
    df = exaustao.preparar(_velas(compra_gatilho=0.6))
    assert exaustao.avaliar(df, len(df) - 2, -1, SEM) is None


def test_sem_movimento_contrario_nao_ha_sinal():
    df = exaustao.preparar(_velas(passo=0.05))
    assert exaustao.avaliar(df, len(df) - 2, -1, SEM) is None


def test_o_lado_errado_do_diario_nao_dispara():
    """Repique no diário de ALTA não é entrada de compra: o decisor nunca compra o topo."""
    df = exaustao.preparar(_velas())
    assert exaustao.avaliar(df, len(df) - 2, 1, SEM) is None


def test_sardinha_oi_e_combustivel_somam_ate_o_teto():
    df = exaustao.preparar(_velas())
    ex = dict(SEM, z_sardinha=1.4, oi_janela=4.0, liq_janela={"short": 20000.0, "long": 1000.0})
    r = exaustao.avaliar(df, len(df) - 2, -1, ex)
    assert (r["pecas"]["sardinha"], r["pecas"]["oi"], r["pecas"]["combustivel"]) == (20, 20, 10)
    assert r["nota"] == 100
    # sardinha do lado da entrada (vendida, num repique) não conta
    r = exaustao.avaliar(df, len(df) - 2, -1, dict(SEM, z_sardinha=-1.4))
    assert r["pecas"]["sardinha"] == 0


# ------------------------------------------------------------------ a antimanipulação
def test_cascata_de_comprados_liquidados_barra_a_venda():
    df = exaustao.preparar(_velas())
    ex = dict(SEM, liq_30={"long": 2000.0, "short": 0.0}, qvol_30=100000.0)     # 2% do volume
    r = exaustao.avaliar(df, len(df) - 2, -1, ex)
    assert r["barrado"] and "cascata" in r["barrado"]


def test_cascata_do_movimento_contrario_nao_barra():
    """Vendidos liquidados num repique é o combustível dele acabando, não motivo para esperar."""
    df = exaustao.preparar(_velas())
    ex = dict(SEM, liq_30={"long": 0.0, "short": 5000.0}, qvol_30=100000.0)
    assert exaustao.avaliar(df, len(df) - 2, -1, ex)["barrado"] is None


def test_open_interest_desabando_com_vela_grande_barra():
    df = exaustao.preparar(_velas(gatilho=-2.5))
    i = len(df) - 2
    assert exaustao.avaliar(df, i, -1, dict(SEM, oi_30=-2.0))["barrado"].startswith("cascata: open interest")
    assert exaustao.avaliar(df, i, -1, dict(SEM, oi_30=-0.5))["barrado"] is None
    df = exaustao.preparar(_velas(gatilho=-0.8))           # vela pequena: OI caindo sozinho não barra
    assert exaustao.avaliar(df, len(df) - 2, -1, dict(SEM, oi_30=-2.0))["barrado"] is None


def test_analisa_nao_vai_a_rede_sem_lado_e_grava_a_leitura(monkeypatch):
    monkeypatch.setattr(exaustao.tendencia, "lado", lambda a, m, t=None: 0)

    def nao(*a, **k):
        raise AssertionError("sem lado no diário não se busca vela")
    monkeypatch.setattr(exaustao, "klines", nao)
    assert exaustao.analisa("BTC/USDT", "30m") is None
    assert exaustao.leituras[("BTC/USDT", "30m")]["motivo"] == "diário sem lado"


def test_analisa_monta_o_sinal_no_formato_do_motor(monkeypatch):
    monkeypatch.setattr(exaustao.tendencia, "lado", lambda a, m, t=None: -1)
    monkeypatch.setattr(exaustao, "klines", lambda a, tf, limite=180, agora_ms=None: _velas())
    monkeypatch.setattr(exaustao, "oi_variacao", lambda a, m, agora_ms=None: None)
    s = exaustao.analisa("BTC/USDT", "30m")
    assert s["tipo"] == "exaustao" and s["direcao"] == "SHORT" and s["status"] == "novo"
    assert s["conviccao"] == 60 and s["stop_sugerido"] > s["preco"]
    assert json.loads(s["dx"])["rsi"] == 20
    assert "n/d" in s["motivos"]                         # sardinha, OI e liquidação sem dado


def test_pre_carregar_baixa_todos_os_pares_em_paralelo_e_engole_a_falha(monkeypatch):
    vistos = []

    def kl(a, tf, limite=180, agora_ms=None):
        vistos.append((a, tf))
        time.sleep(0.2)
        if a == "X/USDT":
            raise ConnectionError("fora")
        return _velas()
    monkeypatch.setattr(exaustao, "klines", kl)
    t = time.monotonic()
    ok = exaustao.pre_carregar(["A/USDT", "B/USDT", "C/USDT", "X/USDT"], ["30m", "1h"])
    assert ok == 6 and len(vistos) == 8
    assert time.monotonic() - t < 1.0                 # 8 x 0,2 s em série seriam 1,6 s


# ------------------------------------------------------------------ o coletor
def test_interpretar_le_o_lado_da_posicao_liquidada():
    msg = {"e": "forceOrder", "E": 1000, "o": {"s": "BTCUSDT", "S": "SELL", "q": "0.5", "p": "50000",
                                                "ap": "49900", "z": "0.5", "T": 999}}
    assert liquidacoes.interpretar(msg) == ("BTCUSDT", "long", 0.5 * 49900, 999)
    msg["o"]["S"] = "BUY"
    assert liquidacoes.interpretar(msg)[1] == "short"
    assert liquidacoes.interpretar({"o": {"S": "X"}}) is None
    assert liquidacoes.interpretar("lixo") is None


def test_o_canal_e_o_de_mercado_da_binance():
    """No caminho antigo (`/ws`) a Binance aceita a conexão e não manda nada: o coletor ficaria
    "conectado" e mudo, e o decisor leria liquidação como n/d para sempre."""
    assert liquidacoes.URL == "wss://fstream.binance.com/market/ws/!forceOrder@arr"


def test_soma_por_bloco_e_diz_nao_sei_quando_o_coletor_esta_fora(banco, monkeypatch):
    monkeypatch.setattr(liquidacoes, "_acum", {})
    monkeypatch.setattr(liquidacoes, "_simbolos", {"BTCUSDT"})
    monkeypatch.setattr(liquidacoes, "_estado", dict(liquidacoes._estado, ligado=False, ultima_msg=None))
    agora = int(time.time() * 1000)
    assert liquidacoes.soma("BTC/USDT", agora - 3_600_000) is None
    liquidacoes._estado.update(ligado=True, ultima_msg=time.time())
    liquidacoes.registrar("BTCUSDT", "long", 1000.0, agora - 60_000)
    liquidacoes.registrar("ETHUSDT", "long", 5000.0, agora - 60_000)        # fora da lista
    liquidacoes.registrar("BTCUSDT", "short", 300.0, agora - 60_000)
    assert liquidacoes.soma("BTC/USDT", agora - 600_000) == {"long": 1000.0, "short": 300.0}
    liquidacoes.gravar()
    liquidacoes.registrar("BTCUSDT", "long", 500.0, agora - 60_000)         # mesmo bloco, soma
    liquidacoes.gravar()
    assert liquidacoes.soma("BTC/USDT", agora - 600_000) == {"long": 1500.0, "short": 300.0}


def test_bloco_antigo_fica_no_banco_e_nao_entra_na_janela(banco, monkeypatch):
    """A Binance não serve histórico de liquidação: bloco apagado não volta. A gravação (com lote e
    vazia, as duas passavam pela poda de 14 dias) mantém o antigo, e a leitura do decisor segue
    vendo só a janela pedida."""
    monkeypatch.setattr(liquidacoes, "_acum", {})
    monkeypatch.setattr(liquidacoes, "_simbolos", {"BTCUSDT"})
    monkeypatch.setattr(liquidacoes, "_estado",
                        dict(liquidacoes._estado, ligado=True, ultima_msg=time.time()))
    agora = int(time.time() * 1000)
    for dias in (15, 400):
        liquidacoes.registrar("BTCUSDT", "long", float(dias), agora - dias * 86_400_000)
    assert liquidacoes.gravar() == 2
    liquidacoes.registrar("BTCUSDT", "long", 1000.0, agora - 60_000)
    assert liquidacoes.gravar() == 1
    assert liquidacoes.gravar() == 0
    with db.conectar() as c:
        usd = [r["usd"] for r in c.execute("SELECT usd FROM liquidacoes ORDER BY bloco_ms")]
    assert usd == [400.0, 15.0, 1000.0]
    assert liquidacoes.soma("BTC/USDT", agora - 600_000) == {"long": 1000.0, "short": 0.0}


# ------------------------------------------------------------------ a varredura
SINAL = dict(ativo="SOL/USDT", tf="30m", tipo="exaustao", direcao="SHORT", conviccao=70,
             motivos="repique saturado", preco=100.0, stop_sugerido=103.0, adx=None, n_fatores=None,
             vela_ms=1_800_000, status="novo", rejeicao=None, dx='{"rsi": 20}')


def _varrer(monkeypatch, cfg, sinal=SINAL):
    for k, v in cfg.items():
        db.set_config(k, v)
    chamadas = []
    monkeypatch.setattr(signal_engine, "analisa", lambda a, tf: [])
    monkeypatch.setattr(signal_engine, "marcar_desfechos", lambda *a, **k: None)
    monkeypatch.setattr(liquidacoes, "iniciar", lambda ativos: chamadas.append("iniciar"))
    monkeypatch.setattr(liquidacoes, "parar", lambda: chamadas.append("parar"))

    def analisa(a, tf):
        chamadas.append((a, tf))
        return dict(sinal, ativo=a, tf=tf)
    monkeypatch.setattr(exaustao, "analisa", analisa)
    monkeypatch.setattr(exaustao, "pre_carregar", lambda ativos, tfs: chamadas.append("pre"))
    signal_engine.scan()
    with db.conectar() as c:
        linhas = [dict(r) for r in c.execute("SELECT tipo,status,rejeicao,dx FROM sinais")]
    return chamadas, linhas


def test_desligado_o_decisor_nao_roda_e_o_coletor_para(banco, monkeypatch):
    ch, linhas = _varrer(monkeypatch, {"ativos": "SOL/USDT", "timeframes": "30m"})
    assert ch == ["parar"] and linhas == []


def test_ligado_grava_o_sinal_do_decisor_com_as_pecas(banco, monkeypatch):
    ch, linhas = _varrer(monkeypatch, {"ativos": "SOL/USDT", "timeframes": "30m", "dx_ativo": "1"})
    assert ch == ["iniciar", "pre", ("SOL/USDT", "30m")]
    assert linhas == [{"tipo": "exaustao", "status": "novo", "rejeicao": None, "dx": '{"rsi": 20}'}]


def test_o_barrado_e_gravado_fora_da_fila(banco, monkeypatch):
    s = dict(SINAL, status=exaustao.BARRADO, rejeicao="cascata: 2,0% do volume")
    _, linhas = _varrer(monkeypatch, {"ativos": "SOL/USDT", "timeframes": "30m", "dx_ativo": "1"}, s)
    assert [(x["status"], x["rejeicao"]) for x in linhas] == [("barrado_liq", "cascata: 2,0% do volume")]


def test_na_conta_que_opera_em_corretora_a_chave_decide(banco, monkeypatch):
    monkeypatch.setenv("CORRETORA_HABILITADA", "1")
    ch, linhas = _varrer(monkeypatch, {"ativos": "SOL/USDT", "timeframes": "30m"})
    assert ch == ["parar"] and linhas == []
    ch, linhas = _varrer(monkeypatch, {"dx_ativo": "1"})
    assert ch == ["iniciar", "pre", ("SOL/USDT", "30m")] and linhas[0]["status"] == "novo"


def test_o_painel_da_conta_do_dinheiro_nao_troca_o_motor(banco, monkeypatch):
    from fastapi.testclient import TestClient
    cli = TestClient(api.app, client=("127.0.0.1", 5555))
    monkeypatch.setenv("CORRETORA_HABILITADA", "1")
    assert cli.post("/config", json={"dx_ativo": "1"}).status_code == 422
    assert cli.post("/config", json={"dx_exclusivo": "1"}).status_code == 200      # só restringe
    api.config_local({"dx_ativo": "1"})                              # no servidor, liga
    assert cli.post("/config", json={"dx_ativo": "1"}).status_code == 200          # reenvio
    # soltar o exclusivo devolve o rompimento ao dinheiro; o lote inteiro cai junto
    r = cli.post("/config", json={"dx_exclusivo": "0", "auto_nota_modo": "off"})
    assert r.status_code == 422 and "dx_exclusivo" in str(r.json())
    assert db.get_config()["dx_exclusivo"] == "1"
    assert cli.post("/config", json={"dx_ativo": "0"}).status_code == 200          # parar pode
    monkeypatch.delenv("CORRETORA_HABILITADA")
    assert cli.post("/config", json={"dx_ativo": "1", "dx_exclusivo": "0"}).status_code == 200


# ------------------------------------------------------------------ a fila do auto-trader
def _rodar(**cfg):
    with bp.Ambiente("2026-03-01 08:00:30", cfg=dict({"risco_por_trade": "0.01",
                                                       "auto_max_posicoes": "1"}, **cfg),
                     banca=10000.0) as amb:
        amb.precos.mapa = {"ATOM/USDT": 100.0, "ETC/USDT": 100.0}
        for ativo, conv, tipo in (("ATOM/USDT", 90, "tendencia"), ("ETC/USDT", 70, "exaustao")):
            with db.conectar() as c:
                c.execute("INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,"
                          "stop_sugerido,status) VALUES('2026-03-01 08:00:00',?,'1h',?,'LONG',?,"
                          "'x',100,97,'novo')", (ativo, tipo, conv))
        res = autotrader.auto_executar(None)
    return [a["ativo"] for a in res["abertos"]]


def test_exclusivo_a_vaga_vai_so_para_o_decisor(banco):
    assert db.CONFIG_PADRAO["dx_exclusivo"] == "0" and db.CONFIG_PADRAO["dx_ativo"] == "0"
    assert _rodar() == ["ATOM/USDT"]
    assert _rodar(dx_exclusivo="1") == ["ETC/USDT"]


# ------------------------------------------------------------------ o medidor
def test_a_rota_do_medidor_conta_desde_que_ligou(banco):
    from fastapi.testclient import TestClient
    cli = TestClient(api.app, client=("127.0.0.1", 5555))
    vazio = cli.get("/decisor").json()
    assert vazio["ligado"] is False and vazio["desde"] is None and vazio["placar"]["exaustao"]["n"] == 0
    assert cli.post("/config", json={"dx_ativo": "1"}).status_code == 200
    depois = str(pd.Timestamp.now() + pd.Timedelta(minutes=1))
    with db.conectar() as c:
        for tipo, pnl in (("exaustao", 30.0), ("tendencia", -10.0)):
            sid = c.execute("INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,"
                            "stop_sugerido,status,desfecho) VALUES(?, 'SOL/USDT','30m',?,'SHORT',70,'x',"
                            "100,103,'confirmado','alvo')", (depois, tipo)).lastrowid
            c.execute("INSERT INTO trades(sinal_id,ativo,direcao,pnl_reais,fechado_em,risco_abertura) "
                      "VALUES(?,'SOL/USDT','SHORT',?,?,10)", (sid, pnl, depois))
    j = cli.get("/decisor").json()
    assert j["ligado"] is True and j["desde"] is not None
    assert j["placar"]["exaustao"] == {"n": 1, "ganhos": 1, "pnl": 30.0, "r_soma": 3.0, "r_medio": 3.0}
    assert j["placar"]["todos"]["n"] == 2 and j["placar"]["todos"]["r_soma"] == 2.0
    assert j["hipotetico"] == {"liberado": {"alvo": 1}}
    assert [g["dx"] for g in j["gatilhos"]] == [None]
    # o painel pede o placar de B, C e D no mesmo período
    assert cli.get("/decisor", params={"desde": "2099-01-01"}).json()["placar"]["todos"]["n"] == 0
