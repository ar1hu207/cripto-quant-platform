# -*- coding: utf-8 -*-
"""[MKT-1] A leitura de mercado: as contas puras, o cache de rede, a anotação no sinal e `GET /mercado`.

É leitura: nenhuma regra lê nada disto. O que estes testes travam é (1) que cada conta é a da
medida que a justifica (a primária do corte de 07/12, o z do T9, o lado do filtro [TD-1]); (2)
que a rede segue a regra da espec do T9 e não volta a cada ciclo, nem depois de uma falha; (3) que
a anotação nunca custa o sinal; e (4) que a rota não cai por causa de uma moeda.
"""
import math
import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api
import db
import mercado
import signal_engine
import tendencia
import termometro as T
import virada
from indicadores import ema

DIA, HORA = T.DIA_MS, T.HORA_MS


# ------------------------------------------------------------------ primária
def test_primaria_alta_baixa_mista_e_sem_leitura():
    sobe = np.linspace(100, 300, 260)
    assert T.primaria_de(sobe)["estado"] == "alta"
    assert T.primaria_de(sobe[::-1])["estado"] == "baixa"
    # subiu o ano inteiro e despencou no fim: abaixo da média, que ainda sobe
    assert T.primaria_de(list(sobe) + [100.0])["estado"] == "mista"
    assert T.primaria_de(sobe[:219]) == {"estado": None, "sma200": None, "dist_pct": None, "incl_pct": None}


def test_primaria_e_a_conta_do_corte_de_07_12():
    c = pd.Series(np.linspace(100, 300, 260) + np.sin(np.arange(260)) * 7)
    p = T.primaria_de(c)
    sma = c.rolling(200).mean()
    assert p["sma200"] == pytest.approx(sma.iloc[-1])
    assert p["incl_pct"] == pytest.approx((sma.iloc[-1] / sma.iloc[-21] - 1) * 100, abs=0.01)
    assert p["dist_pct"] == pytest.approx((c.iloc[-1] / sma.iloc[-1] - 1) * 100, abs=0.01)


# ------------------------------------------------------------------ quanto falta para o diário virar
def _lado(serie):
    """O d1 de `tendencia.lados`, sobre uma série de fechamentos."""
    c = pd.Series(serie, dtype=float)
    er, el, cl = ema(c, 20).iloc[-1], ema(c, 50).iloc[-1], c.iloc[-1]
    return 1 if (er > el and cl > el) else (-1 if (er < el and cl < el) else 0)


def _vira_em(serie, p, lado, maximo=120):
    s = list(serie)
    for k in range(1, maximo + 1):
        s.append(p)
        if _lado(s) == lado:
            return k
    return None


QUEDA = list(np.linspace(200, 100, 120))
ALTA = list(np.linspace(100, 200, 120))


def test_o_lado_de_hoje_e_o_do_filtro():
    assert T.virada_d1(QUEDA)["lado"] == _lado(QUEDA) == -1
    assert T.virada_d1(ALTA)["lado"] == _lado(ALTA) == 1
    assert T.virada_d1(QUEDA[:49]) == {"lado": None}


def test_o_preco_de_virada_bate_com_a_simulacao_dia_a_dia():
    v = T.virada_d1(QUEDA)
    assert "venda" not in v
    p = v["compra"]["preco"]
    assert _vira_em(QUEDA, p * 1.001, 1, 10) is not None          # logo acima, vira em até 10 dias
    assert _vira_em(QUEDA, p * 0.999, 1, 10) is None              # logo abaixo, não
    p30 = v["compra"]["preco_30d"]
    assert p30 < p
    assert _vira_em(QUEDA, p30 * 1.001, 1, 30) is not None
    assert _vira_em(QUEDA, p30 * 0.999, 1, 30) is None
    assert v["compra"]["dist_pct"] == pytest.approx((p / QUEDA[-1] - 1) * 100, abs=0.01)


def test_se_parar_aqui_bate_com_a_simulacao_e_nao_vira_abaixo_da_ema50():
    v = T.virada_d1(QUEDA)
    assert v["compra"]["dias_parado"] is None and _vira_em(QUEDA, QUEDA[-1], 1) is None
    # repique forte: o último fechamento já acima da EMA50, médias ainda cruzadas para baixo
    serie = QUEDA + [150.0]
    v = T.virada_d1(serie)
    assert v["lado"] == 0
    assert v["compra"]["dias_parado"] == _vira_em(serie, 150.0, 1)
    assert v["venda"]["dias_parado"] == _vira_em(serie, 150.0, -1)


def test_o_espelho_na_alta():
    v = T.virada_d1(ALTA)
    p = v["venda"]["preco"]
    assert _vira_em(ALTA, p * 0.999, -1, 10) is not None
    assert _vira_em(ALTA, p * 1.001, -1, 10) is None


# ------------------------------------------------------------------ o z da sardinha (T9)
def _pontos(n, ini=0, seed=1):
    rng = np.random.default_rng(seed)
    return {ini + i * HORA: float(v) for i, v in enumerate(rng.normal(0, 1, n).cumsum() * 0.01)}


def test_z_bate_com_o_rolling_de_30_dias_do_pandas():
    pts = _pontos(800)
    s = pd.Series(pts)
    s.index = pd.to_datetime(s.index, unit="ms")
    ref = pd.Series(s.values, index=s.index)
    esperado = (ref - ref.rolling("30D", min_periods=168).mean()) / ref.rolling("30D", min_periods=168).std()
    for i in (167, 300, 799):
        t = list(pts)[i]
        assert T.z_de(pts, t + 1) == pytest.approx(esperado.iloc[i], abs=1e-3)


def test_z_usa_o_rotulo_estritamente_antes_e_recusa_o_velho_e_o_curto():
    pts = _pontos(400)
    ult = max(pts)
    assert T.z_de(pts, ult) == T.z_de(pts, ult - 1)                # o rótulo igual não entra
    assert T.z_de(pts, ult + 1) != T.z_de(pts, ult)
    assert T.z_de(pts, ult + 2 * HORA) is not None
    assert T.z_de(pts, ult + 2 * HORA + 1) is None                 # mais de 2 h: velho
    curto = _pontos(167)
    assert T.z_de(curto, max(curto) + 1) is None
    assert T.z_de(_pontos(168), max(_pontos(168)) + 1) is not None
    assert T.z_de({}, 10) is None


def test_baleia_e_top_menos_sardinha_nos_rotulos_comuns():
    assert T.baleia_de({1: 0.1, 2: 0.2}, {2: 0.5, 3: 0.9}) == {2: pytest.approx(0.3)}


def test_a_serie_segue_a_regra_de_rede_do_t9(monkeypatch):
    agora = 1_800_000_000_000 // HORA * HORA
    pedidos = []

    def baixar(endpoint, simbolo, limit, end_ms=None):
        pedidos.append((endpoint, simbolo, limit, end_ms))
        fim = agora - HORA if end_ms is None else end_ms - (end_ms % HORA)
        n = min(limit, 3) if limit == 3 else limit
        k = 0.01 if endpoint == T.SARDINHA else 0.03       # séries diferentes: a baleia não fica zero
        return {fim - i * HORA: k * i + 0.001 * (i % 7) for i in range(n)}
    monkeypatch.setattr(T, "_baixar", baixar)
    z = T.z_posicao("BTC/USDT", agora_ms=agora)
    assert z["z_sardinha"] is not None and z["z_baleia"] is not None
    # carga inicial: duas páginas de 500 por endpoint, a segunda por endTime, nunca startTime
    assert [p[2] for p in pedidos] == [500, 500, 500, 500]
    assert pedidos[0][1] == "BTCUSDT" and pedidos[0][3] is None and pedidos[1][3] is not None
    pedidos.clear()
    # o último rótulo é o de uma hora atrás; o de agora só sai uns minutos depois da hora cheia
    T.z_posicao("BTC/USDT", agora_ms=agora + 4 * 60_000)         # ainda não saiu: zero pedidos
    assert pedidos == []
    T.z_posicao("BTC/USDT", agora_ms=agora + 5 * 60_000)         # saiu: 3 pontos por endpoint
    assert [(p[0], p[2]) for p in pedidos] == [(T.SARDINHA, 3), (T.BALEIA, 3)]


def test_sardinha_fora_do_ar_nao_levanta_nem_tenta_de_novo_logo(monkeypatch):
    pedidos = []

    def cai(*a, **k):
        pedidos.append(1)
        raise ConnectionError("fora")
    monkeypatch.setattr(T, "_baixar", cai)
    assert T.z_posicao("BTC/USDT") == {"z_sardinha": None, "z_baleia": None}
    assert T.z_posicao("BTC/USDT") == {"z_sardinha": None, "z_baleia": None}
    assert len(pedidos) == 1


def test_razao_invalida_e_descartada(monkeypatch):
    class R:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return (b'[{"longShortRatio":"2","timestamp":1},{"longShortRatio":"0","timestamp":2},'
                    b'{"longShortRatio":"","timestamp":3},{"timestamp":4}]')
    monkeypatch.undo()                                    # a porta de verdade, com o urlopen dublado
    monkeypatch.setattr(T.urllib.request, "urlopen", lambda url, timeout: R())
    assert T._baixar(T.SARDINHA, "BTCUSDT", 500) == {1: pytest.approx(math.log(2))}


# ------------------------------------------------------------------ o que é diário
def test_funding30_um_pedido_por_dia_e_em_porcento_por_dia(monkeypatch):
    agora = 1_800_000_000_000
    pedidos = []

    def hist(ativo, since_ms):
        pedidos.append(ativo)
        return [{"timestamp": int(agora - k * 8 * HORA), "fundingRate": -0.0003} for k in range(100)]
    monkeypatch.setattr(T, "_hist_funding", hist)
    assert T.funding30("BTC/USDT", agora) == pytest.approx(-0.09)     # 3 × −0,03% ao dia
    assert T.funding30("BTC/USDT", agora + HORA) == pytest.approx(-0.09)
    assert pedidos == ["BTC/USDT"]
    T.funding30("BTC/USDT", agora + DIA)
    assert pedidos == ["BTC/USDT", "BTC/USDT"]


def test_funding30_sem_historia_da_janela_e_none(monkeypatch):
    agora = 1_800_000_000_000
    monkeypatch.setattr(T, "_hist_funding", lambda a, s: [{"timestamp": agora - DIA, "fundingRate": 0.001}])
    assert T.funding30("NOVA/USDT", agora) is None


def test_falha_do_dia_levanta_e_nao_volta_a_rede_por_5_min(monkeypatch):
    pedidos = []

    def cai(*a):
        pedidos.append(1)
        raise ConnectionError("fora")
    monkeypatch.setattr(T, "_hist_funding", cai)
    for _ in range(2):
        with pytest.raises(ConnectionError):
            T.funding30("BTC/USDT")
    assert len(pedidos) == 1


def test_fear_greed_uma_vez_por_hora(monkeypatch):
    chamadas = []
    monkeypatch.setattr(T, "_fonte_fg", lambda: chamadas.append(1) or {"valor": 5, "label": "Extreme Fear"})
    assert T.fear_greed()["valor"] == 5
    assert T.fear_greed()["valor"] == 5
    assert len(chamadas) == 1


# ------------------------------------------------------------------ o gráfico do sinal
def test_curta_e_a_conta_do_motor_na_vela_fechada(monkeypatch):
    n = 200
    c = list(np.linspace(100, 80, n))
    raw = [[i * 1800_000, x, x + 0.5, x - 0.5, x, 10.0] for i, x in enumerate(c)]
    monkeypatch.setattr(T, "_velas", lambda a, tf, limit: raw)
    r = T.curta("BTC/USDT", "30m", 25)
    from scoring import preparar, pontuar
    df = preparar(pd.DataFrame(raw, columns=["timestamp", "open", "high", "low", "close", "volume"]))
    p = pontuar(df, n - 2)
    assert (r["lado"], r["adx"], r["conviccao"]) == (p["direcao"], p["adx"], p["conviccao"])
    assert r["pronto"] == (p["adx"] >= 25)
    assert T.curta("BTC/USDT", "30m", 1000)["pronto"] is False


# ------------------------------------------------------------------ a frase
def test_resumo_so_descreve_o_que_tem_leitura():
    assert T.resumo(None, None, None, None, None, None, None) == []
    r = T.resumo({"valor": 5, "label": "Extreme Fear"}, {"estado": "baixa", "dist_pct": -32.84},
                 {"compra": 0, "venda": 24, "nenhum": 0},
                 {"fase": "repique", "forca": "fraca", "dist_stop_pct": 13.72}, -3.63, -0.004,
                 {"total": 48, "venda_prontos": 7, "compra_prontos": 20}, dvol={"pct": 0.978},
                 amp={"lado": 1}, tfs=["30m", "1h"])
    assert r == ["Extreme Fear (5)", "primária do BTC de baixa (-32,8% da média de 200d)",
                 "diário: 24 em venda, 0 em compra, 0 sem lado", "BTC em repique fraco, fundo 13,7% abaixo",
                 "amplitude: último impulso de alta", "sardinhas mais vendidas que o normal (z -3,63)",
                 "funding de 30d negativo", "DVOL no percentil 98 de 180d",
                 "30m/1h: 7 de 48 gráficos do lado da venda com ADX no portão"]


# ------------------------------------------------------------------ no scan
SINAL = dict(ativo="BTC/USDT", tf="15m", tipo="tendencia", direcao="SHORT", conviccao=80,
             motivos="x", preco=100.0, stop_sugerido=103.0, adx=30, n_fatores=4, vela_ms=1)
COLS = "status, fg, primaria, funding30, z_sardinha, z_baleia"


def _scan(monkeypatch, confirmado=lambda s, a, cfg: (True, "confirmado")):
    db.set_config("ativos", "BTC/USDT")
    db.set_config("timeframes", "15m")
    monkeypatch.setattr(signal_engine, "analisa", lambda a, tf: [dict(SINAL)])
    monkeypatch.setattr(signal_engine, "confirmado", confirmado)
    monkeypatch.setattr(signal_engine, "marcar_desfechos", lambda *a, **k: 0)
    signal_engine.scan()
    with db.conectar() as c:
        return [tuple(r) for r in c.execute(f"SELECT {COLS} FROM sinais")]


def _leituras(monkeypatch, z_pedidos=None):
    monkeypatch.setattr(T, "_fonte_fg", lambda: {"valor": 5, "label": "Extreme Fear"})
    monkeypatch.setattr(T, "_velas", lambda a, tf, limit: [[i * DIA, x, x, x, x, 1.0] for i, x in
                                                            enumerate(np.linspace(300, 100, 260))])
    # registros a 4 h, 12 h, 20 h...: nenhum cai na borda dos 30 dias, onde entraria ou não
    # conforme o milissegundo entre o dublê e a conta
    monkeypatch.setattr(T, "_hist_funding", lambda a, s: [{"timestamp": int(time.time() * 1000 - (k * 8 + 4) * HORA),
                                                           "fundingRate": -0.0003} for k in range(100)])

    def z(ativo, ref_ms=None, agora_ms=None):
        if z_pedidos is not None:
            z_pedidos.append(ref_ms)
        return {"z_sardinha": -1.5, "z_baleia": 0.7}
    monkeypatch.setattr(T, "z_posicao", z)


def test_o_scan_grava_a_leitura_de_mercado(banco, monkeypatch):
    refs = []
    _leituras(monkeypatch, refs)
    assert _scan(monkeypatch) == [("novo", 5, "baixa", pytest.approx(-0.09), -1.5, 0.7)]
    assert refs == [1]                                   # o z da hora antes do fechamento da vela


def test_o_rejeitado_por_fluxo_tambem_e_anotado(banco, monkeypatch):
    _leituras(monkeypatch)

    def rejeita(s, a, cfg):
        s["rejeitado_por"] = "fluxo"
        return False, "fluxo contra"
    assert _scan(monkeypatch, rejeita)[0][:3] == (signal_engine.REJEITADO_FLUXO, 5, "baixa")


def test_rede_fora_nao_custa_o_sinal(banco, monkeypatch):
    # o conftest deixa as quatro portas de rede do termômetro falhando
    assert _scan(monkeypatch) == [("novo", None, None, None, None, None)]


def test_banco_que_ja_existia_ganha_as_colunas(tmp_path):
    import sqlite3
    caminho = str(tmp_path / "antigo.db")
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE sinais(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ativo TEXT, "
                "direcao TEXT, conviccao REAL, motivos TEXT, preco REAL, stop_sugerido REAL, "
                "status TEXT DEFAULT 'novo')")
    con.commit()
    con.close()
    original = db.DB
    db.DB = caminho
    try:
        db.init_db()
        with db.conectar() as c:
            colunas = {r["name"] for r in c.execute("PRAGMA table_info(sinais)")}
    finally:
        db.DB = original
    assert {"fg", "primaria", "funding30", "z_sardinha", "z_baleia"} <= colunas


# ------------------------------------------------------------------ a rota
def _cliente():
    return TestClient(api.app, client=("127.0.0.1", 5555))


@pytest.fixture
def rota(banco, monkeypatch):
    monkeypatch.setattr(api, "_mercado", {"chave": None, "v": None, "t": None})
    tendencia._cache.clear()
    virada._cache.clear()
    db.set_config("ativos", "BTC/USDT,ETH/USDT")
    db.set_config("timeframes", "30m,1h")
    queda = list(np.linspace(200, 100, 81)) + [104, 108, 112]
    fim = (int(time.time() * 1000) // DIA) * DIA

    def diario(ativo):
        if ativo == "ETH/USDT":
            raise ConnectionError("sem diário")
        return [[fim - (len(queda) - i) * DIA, c, c + 1.0, c - 1.0, c, 1.0] for i, c in enumerate(queda)]
    monkeypatch.setattr(tendencia, "_velas_1d", diario)
    _leituras(monkeypatch)
    monkeypatch.setattr(mercado, "funding_ranking", lambda: [{"ativo": "BTC/USDT", "funding_pct": -0.03,
                                                              "anual": -32.9, "settl_dia": 3}])
    monkeypatch.setattr(mercado, "_tickers", lambda a: {"BTC/USDT": {"percentage": 4.5}})
    yield
    tendencia._cache.clear()
    virada._cache.clear()


def test_a_rota_devolve_o_mercado_e_cada_moeda(rota):
    v = _cliente().get("/mercado").json()
    m = v["mercado"]
    assert m["fear_greed"]["valor"] == 5 and m["primaria_btc"]["estado"] == "baixa"
    assert m["d1"] == {"compra": 0, "venda": 1, "nenhum": 0} and m["timeframes"] == ["30m", "1h"]
    btc, eth = v["ativos"]
    assert btc["virada_d1"]["lado"] == -1 and btc["fase"]["fase"] == "repique"
    assert btc["z_sardinha"] == -1.5 and btc["squeeze"] is True and btc["var24"] == 4.5
    assert set(btc["curta"]) == {"30m", "1h"}
    assert "diario" in eth["sem"] and eth["squeeze"] is False         # uma moeda não derruba a outra
    assert v["resumo"][0] == "Extreme Fear (5)"


def test_a_rota_reusa_a_resposta(rota, monkeypatch):
    c = _cliente()
    a = c.get("/mercado").json()
    monkeypatch.setattr(T, "_fonte_fg", lambda: pytest.fail("foi à rede de novo"))
    assert c.get("/mercado").json() == a


def test_o_estado_nao_carrega_a_leitura_de_mercado(rota, sem_rede):
    e = _cliente().get("/estado").json()
    assert "termometro" not in e and "mercado" not in e
