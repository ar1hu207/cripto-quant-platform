# -*- coding: utf-8 -*-
"""[VIR-B] O radar de virada ao vivo: a leitura do dia, a anotação no sinal e a rota `GET /radar`.

É leitura: nenhuma regra lê nada disto. O que estes testes travam é (1) que a leitura usa o MESMO
diário do filtro [TD-1], sem requisição a mais; (2) que a anotação nunca vai à rede e nunca custa
o sinal; (3) que "tentativa sem marca" ('') não se confunde com "sem leitura" (NULL); e (4) que a
rota não cai por causa de uma moeda nem segura o pedido com a corretora fora do ar.
"""
import sqlite3
import time

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api
import db
import signal_engine
import tendencia
import virada

DIA = virada.DIA_MS

QUEDA = list(np.linspace(200, 100, 81))
# os mesmos caminhos de tests/test_virada.py: repique com varredura e contagem de 9 no dia 81,
# fundo mais alto (sem marca nenhuma) no dia 87
REPIQUE = QUEDA + [104, 108, 112]
MAIS_ALTO = QUEDA + [104, 108, 112, 109, 106, 104, 108]


def _raw(closes):
    """Velas diárias no formato do ccxt; a última FECHOU na virada do dia UTC de hoje."""
    fim = (int(time.time() * 1000) // DIA) * DIA
    ini = fim - len(closes) * DIA
    return [[ini + i * DIA, c, c + 1.0, c - 1.0, c, 1.0] for i, c in enumerate(closes)]


@pytest.fixture(autouse=True)
def _limpa(monkeypatch):
    tendencia._cache.clear()
    virada._cache.clear()
    monkeypatch.setattr(api, "_radar", {"chave": None, "v": None, "t": None})
    yield
    tendencia._cache.clear()
    virada._cache.clear()


def _diarios(monkeypatch, por_ativo):
    """Troca a leitura do diário: `por_ativo[ativo]` são os fechamentos, ou uma exceção."""
    chamadas = []

    def velas(ativo):
        chamadas.append(ativo)
        v = por_ativo[ativo]
        if isinstance(v, Exception):
            raise v
        return _raw(v)
    monkeypatch.setattr(tendencia, "_velas_1d", velas)
    return chamadas


# ------------------------------------------------------------------ a leitura do dia
def test_a_leitura_usa_o_diario_do_filtro_sem_requisicao_a_mais(monkeypatch):
    chamadas = _diarios(monkeypatch, {"BTC/USDT": REPIQUE})
    for _ in range(3):
        assert tendencia.permite("BTC/USDT", "SHORT", "d1")
        assert tendencia.contexto("BTC/USDT")["rsi"] is not None
        lt = virada.do_dia("BTC/USDT")
        assert (lt["fase"], lt["marcas"], lt["forca"]) == ("repique", ["S", "T"], "forte")
    assert chamadas == ["BTC/USDT"]
    assert tendencia.diario("BTC/USDT") is tendencia.diario("BTC/USDT")


def test_sem_buscar_nao_vai_a_rede(monkeypatch):
    chamadas = _diarios(monkeypatch, {"BTC/USDT": REPIQUE})
    assert tendencia.diario("BTC/USDT", buscar=False) is None
    assert virada.do_dia("BTC/USDT", buscar=False) is None
    assert chamadas == []
    tendencia.contexto("BTC/USDT")                      # o [CD-1] leu o diário
    assert virada.do_dia("BTC/USDT", buscar=False)["fase"] == "repique"
    assert chamadas == ["BTC/USDT"]


def test_diario_de_ontem_no_cache_nao_vale_como_o_de_hoje(monkeypatch):
    _diarios(monkeypatch, {"BTC/USDT": REPIQUE})
    agora = time.time() * 1000
    tendencia.contexto("BTC/USDT", agora)
    assert tendencia.diario("BTC/USDT", agora + DIA, buscar=False) is None


def test_a_conta_e_refeita_quando_o_tendencia_troca_as_velas(monkeypatch):
    por_ativo = {"BTC/USDT": REPIQUE}
    _diarios(monkeypatch, por_ativo)
    contas = []
    original = virada.leitura_de
    monkeypatch.setattr(virada, "leitura_de", lambda raw, ms: contas.append(1) or original(raw, ms))
    assert virada.do_dia("BTC/USDT")["fase"] == "repique"
    assert virada.do_dia("BTC/USDT")["fase"] == "repique"
    assert len(contas) == 1                             # mesmas velas, uma conta
    por_ativo["BTC/USDT"] = MAIS_ALTO
    tendencia._cache.clear()                            # a virada do dia, vista daqui
    assert virada.do_dia("BTC/USDT")["fase"] == "fundo_mais_alto"
    assert len(contas) == 2


def test_falha_de_rede_sobe_para_quem_chama():
    with pytest.raises(ConnectionError):                # o diário falha por padrão na suíte
        virada.do_dia("BTC/USDT")


# ------------------------------------------------------------------ no scan
SINAL = dict(ativo="BTC/USDT", tf="15m", tipo="tendencia", direcao="SHORT", conviccao=80,
             motivos="x", preco=100.0, stop_sugerido=103.0, adx=30, n_fatores=4, vela_ms=1)


def _scan(monkeypatch, confirmado=lambda s, a, cfg: (True, "confirmado")):
    db.set_config("ativos", "BTC/USDT")
    db.set_config("timeframes", "15m")
    monkeypatch.setattr(signal_engine, "analisa", lambda a, tf: [dict(SINAL)])
    monkeypatch.setattr(signal_engine, "confirmado", confirmado)
    monkeypatch.setattr(signal_engine, "marcar_desfechos", lambda *a, **k: 0)
    signal_engine.scan()
    with db.conectar() as c:
        return [tuple(r) for r in c.execute("SELECT status, fase_d1, marcas_d1 FROM sinais")]


def test_o_scan_grava_a_fase_e_as_marcas_com_uma_requisicao_so(banco, monkeypatch):
    chamadas = _diarios(monkeypatch, {"BTC/USDT": REPIQUE})
    assert _scan(monkeypatch) == [("novo", "repique", "ST")]
    assert chamadas == ["BTC/USDT"]                     # a do [CD-1]; a virada não pediu outra


def test_tentativa_sem_marca_e_vazio_e_nao_null(banco, monkeypatch):
    """'' é leitura (a tentativa que a VIRADA-1 mediu perdendo); NULL é não ter o que medir."""
    _diarios(monkeypatch, {"BTC/USDT": MAIS_ALTO})
    assert _scan(monkeypatch) == [("novo", "fundo_mais_alto", "")]


def test_sem_tentativa_viva_a_fase_sai_e_as_marcas_nao(banco, monkeypatch):
    _diarios(monkeypatch, {"BTC/USDT": QUEDA})
    assert _scan(monkeypatch) == [("novo", "queda", None)]


def test_diario_fora_do_ar_nao_custa_o_sinal_nem_segunda_tentativa(banco, monkeypatch):
    chamadas = _diarios(monkeypatch, {"BTC/USDT": ConnectionError("fora")})
    assert _scan(monkeypatch) == [("novo", None, None)]
    assert chamadas == ["BTC/USDT"]                     # só a tentativa do [CD-1]


def test_conta_que_quebra_nao_custa_o_sinal(banco, monkeypatch):
    _diarios(monkeypatch, {"BTC/USDT": REPIQUE})

    def quebra(raw, ms):
        raise ValueError("conta quebrada")
    monkeypatch.setattr(virada, "leitura_de", quebra)
    assert _scan(monkeypatch) == [("novo", None, None)]


def test_o_rejeitado_por_fluxo_tambem_e_anotado(banco, monkeypatch):
    _diarios(monkeypatch, {"BTC/USDT": REPIQUE})

    def rejeita(s, a, cfg):
        s["rejeitado_por"] = "fluxo"
        return False, "fluxo contra o SHORT"
    assert _scan(monkeypatch, rejeita) == [(signal_engine.REJEITADO_FLUXO, "repique", "ST")]


def test_quem_grava_sem_anotar_grava_null(banco):
    with db.conectar() as con:
        signal_engine._gravar(con, "2026-03-01 12:00:00", dict(SINAL), "BTC/USDT", "15m", "novo", None)
        assert tuple(con.execute("SELECT fase_d1, marcas_d1 FROM sinais").fetchone()) == (None, None)


def test_banco_que_ja_existia_ganha_as_colunas(tmp_path):
    caminho = str(tmp_path / "antigo.db")
    con = sqlite3.connect(caminho)
    con.execute("CREATE TABLE sinais(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, ativo TEXT, "
                "direcao TEXT, conviccao REAL, motivos TEXT, preco REAL, stop_sugerido REAL, "
                "status TEXT DEFAULT 'novo')")
    con.execute("INSERT INTO sinais(ts,ativo,direcao) VALUES('2026-11-01 10:00:00','BTC/USDT','SHORT')")
    con.commit()
    con.close()
    original = db.DB
    db.DB = caminho
    try:
        db.init_db()
        with db.conectar() as c:
            colunas = {r["name"] for r in c.execute("PRAGMA table_info(sinais)")}
            velho = tuple(c.execute("SELECT fase_d1, marcas_d1 FROM sinais").fetchone())
    finally:
        db.DB = original
    assert {"fase_d1", "marcas_d1"} <= colunas and velho == (None, None)


# ------------------------------------------------------------------ a rota
def _cliente():
    return TestClient(api.app, client=("127.0.0.1", 5555))


def test_radar_devolve_a_leitura_de_cada_moeda(banco, monkeypatch):
    db.set_config("ativos", "BTC/USDT,ETH/USDT,SOL/USDT")
    _diarios(monkeypatch, {"BTC/USDT": REPIQUE, "ETH/USDT": MAIS_ALTO, "SOL/USDT": QUEDA})
    r = _cliente().get("/radar")
    assert r.status_code == 200
    v = r.json()
    hoje = pd.Timestamp((int(time.time() * 1000) // DIA - 1) * DIA, unit="ms")
    assert v["dia_fechado"] == str(hoje.date()) and v["falhas"] == []
    assert v["amplitude"] == {"z": None, "lado": None, "n": 3}        # 3 moedas não são mercado
    por = {x["ativo"]: x for x in v["ativos"]}
    assert list(por) == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    btc = por["BTC/USDT"]
    assert (btc["fase"], btc["d1"], btc["marcas"], btc["forca"]) == ("repique", -1, ["S", "T"], "forte")
    assert (btc["stop"], btc["entrada"], btc["dias_confirmacao"]) == (99.0, 104.0, 2)
    assert btc["var_entrada_pct"] == round((112 / 104 - 1) * 100, 2)
    assert (por["ETH/USDT"]["fase"], por["ETH/USDT"]["marcas"], por["ETH/USDT"]["forca"]) == \
        ("fundo_mais_alto", [], "sem")
    assert (por["SOL/USDT"]["fase"], por["SOL/USDT"]["marcas"], por["SOL/USDT"]["stop"]) == \
        ("queda", None, None)


def test_radar_reusa_a_resposta_no_mesmo_dia(banco, monkeypatch):
    db.set_config("ativos", "BTC/USDT,ETH/USDT")
    chamadas = _diarios(monkeypatch, {"BTC/USDT": REPIQUE, "ETH/USDT": MAIS_ALTO})
    c = _cliente()
    assert c.get("/radar").json() == c.get("/radar").json()
    assert chamadas == ["BTC/USDT", "ETH/USDT"]
    tendencia._cache.clear()                            # nem o diário é relido: a resposta é a guardada
    c.get("/radar")
    assert chamadas == ["BTC/USDT", "ETH/USDT"]
    db.set_config("ativos", "BTC/USDT")                 # lista nova = leitura nova
    assert [x["ativo"] for x in c.get("/radar").json()["ativos"]] == ["BTC/USDT"]


def test_uma_moeda_sem_diario_nao_derruba_as_outras(banco, monkeypatch):
    db.set_config("ativos", "BTC/USDT,ETH/USDT,SOL/USDT")
    chamadas = _diarios(monkeypatch, {"BTC/USDT": REPIQUE, "ETH/USDT": ConnectionError("fora"),
                                      "SOL/USDT": QUEDA})
    c = _cliente()
    v = c.get("/radar").json()
    assert [x["ativo"] for x in v["ativos"]] == ["BTC/USDT", "SOL/USDT"] and v["falhas"] == ["ETH/USDT"]
    c.get("/radar")                                     # dentro do prazo, não insiste
    assert chamadas == ["BTC/USDT", "ETH/USDT", "SOL/USDT"]
    api._radar["t"] = time.monotonic() - api.RADAR_FALHA_TTL_S - 1
    c.get("/radar")                                     # vencido o prazo, tenta SÓ a que faltou
    assert chamadas == ["BTC/USDT", "ETH/USDT", "SOL/USDT", "ETH/USDT"]


def test_corretora_fora_do_ar_nao_espera_o_timeout_de_cada_moeda(banco, monkeypatch):
    lista = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"]
    db.set_config("ativos", ",".join(lista))
    chamadas = _diarios(monkeypatch, {a: ConnectionError("fora") for a in lista})
    r = _cliente().get("/radar")
    assert r.status_code == 200
    assert r.json() == {"dia_fechado": r.json()["dia_fechado"], "ativos": [], "falhas": lista,
                        "amplitude": {"z": None, "lado": None, "n": 0}}
    assert chamadas == lista[:api.RADAR_DESISTE]


def test_o_estado_nao_carrega_o_radar(banco, monkeypatch, sem_rede):
    """O `/estado` é o payload do poll de 3 s: o radar tem rota própria e não entra nele."""
    _diarios(monkeypatch, {"BTC/USDT": REPIQUE})
    e = _cliente().get("/estado").json()
    assert "radar" not in e and "virada" not in e
