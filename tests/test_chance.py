# -*- coding: utf-8 -*-
"""[PE-1] Motor de probabilidade (`chance.py`): o modelo exportado é o do sklearn, as leituras têm a
definição do treino, desligado nada muda, compra fica em sombra, o risco só encolhe, e a conta que
opera em corretora não o liga por caminho nenhum."""
import json
import math
import os

import pytest

import api
import autotrader
import chance
import db
import signal_engine
import simulador
import tendencia
from pesquisa import backtest_portfolio as bp
from tests.test_teste_d import _sobe

AQUI = os.path.dirname(os.path.abspath(__file__))
NAN = float("nan")


# ------------------------------------------------------------------------------- o modelo
def test_o_modelo_exportado_preve_o_mesmo_que_o_sklearn():
    """100 candidatos da base (20 com leitura ausente), 50 por lado."""
    am = json.load(open(os.path.join(AQUI, "chance_amostra.json"), encoding="utf-8"))
    assert {a["lado"] for a in am} == {"LONG", "SHORT"} and any(None in a["x"] for a in am)
    for a in am:
        *p, e = chance.prever([NAN if v is None else v for v in a["x"]], a["lado"])
        assert p == pytest.approx(a["p"], abs=1e-12) and e == pytest.approx(a["e"], abs=1e-12)


def test_modelo_com_leituras_em_outra_ordem_nao_carrega(tmp_path, monkeypatch):
    m = json.load(open(chance.ARQ, encoding="utf-8"))
    m["leituras"] = m["leituras"][::-1]
    (tmp_path / "m.json").write_text(json.dumps(m), encoding="utf-8")
    monkeypatch.setattr(chance, "ARQ", str(tmp_path / "m.json"))
    monkeypatch.setattr(chance, "_modelo", None)
    with pytest.raises(ValueError):
        chance.modelo()


# ------------------------------------------------------------------------------- as leituras
MERC = {"btc_lado": -1, "btc_rsi": 40.0, "btc_ret7": -3.0, "btc_ret1": -1.0, "amplitude": .25,
        "mediana_ret7": -4.0}


def _sinal(**k):
    s = {"tipo": "tendencia", "direcao": "SHORT", "conviccao": 70, "preco": 100.0, "stop_sugerido": 102.0,
         "parede_4h": 14.0, "primaria": "mista", "rsi_d1": 40.0, "ret7_d1": -5.0}
    s.update(k)
    return s


def test_o_vetor_segue_a_definicao_do_treino():
    v = dict(zip(chance.LEITURAS, chance.vetor(_sinal(), "1h", MERC)))
    assert (v["dx"], v["h1"], v["nota"], v["parede"]) == (0, 1, 70, 10)       # a parede satura em 10R
    assert v["stop_rel"] == pytest.approx(.02) and v["btc_lado"] == -1
    assert math.isnan(v["prim"]) and math.isnan(v["dvol_pct"])                # ausente não é zero
    assert dict(zip(chance.LEITURAS, chance.vetor(_sinal(primaria="baixa"), "30m", MERC)))["prim"] == -1


def test_a_nota_do_dx_entra_sem_os_pontos_de_liquidacao():
    p = {"rsi": 20, "fluxo": 10, "esticado": 10, "sardinha": 5, "oi": 0, "combustivel": 10}
    assert chance.nota_do_treino(_sinal(tipo="exaustao", conviccao=55, dx=json.dumps(p))) == 45


def _diario(monkeypatch, lado=-1, falham=()):
    def ctx(a, *_):
        if a in falham:
            raise RuntimeError("rede")
        return {"rsi": 40.0, "ret7": -5.0, "ret1": -1.0}

    def lado_(a, *_):
        ctx(a)
        return lado
    monkeypatch.setattr(tendencia, "contexto", ctx)
    monkeypatch.setattr(tendencia, "lado", lado_)


ATIVOS = [f"M{i}/USDT" for i in range(10)]


def test_o_retrato_do_mercado_exige_quase_todas_as_moedas(monkeypatch):
    _diario(monkeypatch, falham=ATIVOS[:2])
    assert chance.mercado_do_dia(ATIVOS)["amplitude"] == 0
    _diario(monkeypatch, falham=ATIVOS[:3])
    with pytest.raises(RuntimeError):
        chance.mercado_do_dia(ATIVOS)


@pytest.mark.parametrize("muda,tf,cfg,mede", [
    ({}, "1h", {"pe_modo": "sombra"}, True),
    ({}, "1h", {}, False),                                        # desligado: nem calcula
    ({}, "15m", {"pe_modo": "ativo"}, False),                     # gráfico que o treino não viu
    ({"tipo": "reversao"}, "1h", {"pe_modo": "ativo"}, False),
    ({"direcao": "LONG", "stop_sugerido": 98.0}, "1h", {"pe_modo": "ativo"}, False),   # contra o diário
    ({"rsi_d1": None}, "1h", {"pe_modo": "ativo"}, False),
])
def test_so_mede_o_que_o_treino_viu(monkeypatch, muda, tf, cfg, mede):
    _diario(monkeypatch)
    s = _sinal(**muda)
    chance.anotar(s, "M0/USDT", tf, cfg, ATIVOS)
    assert ("pe_e" in s) is mede


def test_falha_na_conta_nao_custa_o_sinal(monkeypatch):
    _diario(monkeypatch)
    monkeypatch.setattr(chance, "prever", lambda *a: 1 / 0)
    s = _sinal()
    chance.anotar(s, "M0/USDT", "1h", {"pe_modo": "ativo"}, ATIVOS)
    assert "pe_e" not in s


def test_o_sinal_gravado_leva_a_chance(banco):
    s = dict(_sinal(motivos="x"), pe_e=.2, pe_alvo=.4, pe_stop=.5, pe_versao="pe-v1", dx="{}")
    with db.conectar() as c:
        signal_engine._gravar(c, "2026-12-31 10:00:00", s, "SOL/USDT", "1h", "novo", None)
        r = dict(c.execute("SELECT * FROM sinais").fetchone())
    assert (r["pe_e"], r["pe_alvo"], r["pe_stop"], r["pe_versao"], r["dx"]) == (.2, .4, .5, "pe-v1", "{}")


# ------------------------------------------------------------------------------- o auto-trader
def _rodar(sinais, trades=(), **cfg):
    """sinais: (ativo, direção, convicção, E). Devolve as posições abertas e o resumo do ciclo."""
    base = {"risco_por_trade": "0.01", "auto_max_posicoes": "8", "risco_aberto_max": "0.05",
            "exposicao_max": "1", "auto_max_valor_frac": "1", "pe_modo": "ativo", "limite_perda_dia": "0.5"}
    with bp.Ambiente("2026-03-01 08:00:30", cfg=dict(base, **cfg), banca=10000.0) as amb:
        amb.precos.mapa = {s[0]: 100.0 for s in sinais}
        with db.conectar() as c:
            for p in trades:
                c.execute("INSERT INTO trades(ativo,pnl_reais,fechado_em) VALUES('X',?,'2026-02-01 10:00')",
                          (p,))
            for ativo, d, conv, e in sinais:
                c.execute("INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,stop_sugerido,"
                          "status,pe_e,pe_alvo,pe_stop,pe_versao) VALUES('2026-03-01 08:00:00',?,'1h',"
                          "'tendencia',?,?,'x',100,?,'novo',?,.4,.5,'pe-v1')",
                          (ativo, d, conv, 103 if d == "SHORT" else 97, e))
        res = autotrader.auto_executar(None)
        with db.conectar() as c:
            pos = [dict(r) for r in c.execute("SELECT * FROM posicoes ORDER BY id")]
    return pos, res


def _risco(p):
    return simulador._risco_posicao(p["valor_reais"], p["alavancagem"], 100.0,
                                    103.0 if p["direcao"] == "SHORT" else 97.0, p["direcao"])


@pytest.fixture
def favor(monkeypatch):
    monkeypatch.setattr(tendencia, "permite", lambda *a, **k: True)


def test_desligado_o_ciclo_e_o_de_sempre(banco, favor):
    s = [("A/USDT", "SHORT", 90, -.5), ("B/USDT", "SHORT", 70, .5)]
    assert db.CONFIG_PADRAO["pe_modo"] == "off" and db.CONFIG_PADRAO["pe_compra"] == "sombra"
    for m in ("off", "sombra"):
        pos, res = _rodar(s, pe_modo=m)
        assert [p["ativo"] for p in pos] == ["A/USDT", "B/USDT"] and "pe" not in res


def test_ligado_manda_o_valor_esperado_e_nao_a_conviccao(banco, favor):
    pos, _ = _rodar([("A/USDT", "SHORT", 95, -.1), ("B/USDT", "SHORT", 56, .3), ("C/USDT", "SHORT", 90, .1),
                     ("D/USDT", "SHORT", 90, None)])
    assert [p["ativo"] for p in pos] == ["B/USDT", "C/USDT"]
    assert _risco(pos[1]) == pytest.approx(_risco(pos[0]) / 2, rel=.05)       # E abaixo de 0,15: metade


def test_compra_em_sombra_nao_abre_ate_a_chave_liberar(banco, favor):
    s = [("A/USDT", "LONG", 90, .5)]
    assert _rodar(s)[0] == []
    assert len(_rodar(s, pe_compra="abre")[0]) == 1


def test_o_risco_de_um_lado_tem_teto_e_o_outro_lado_ainda_entra(banco, favor):
    s = [(f"S{i}/USDT", "SHORT", 90, .5 - i / 100) for i in range(5)] + [("L/USDT", "LONG", 90, .2)]
    pos, res = _rodar(s, pe_compra="abre")
    vendas = [p for p in pos if p["direcao"] == "SHORT"]
    assert sum(map(_risco, vendas)) <= 300.01 and 2 <= len(vendas) <= 3
    assert [p["ativo"] for p in pos if p["direcao"] == "LONG"] == ["L/USDT"]
    assert res["pe"]["teto_lado"]


def test_o_freio_encolhe_o_risco_na_queda_da_banca(banco, favor):
    s = [("A/USDT", "SHORT", 90, .5)]
    cheio = _risco(_rodar(s)[0][0])
    # banca atual 10.000 depois de perder 1.500 (13% abaixo do pico) e 3.000 (23%)
    assert _risco(_rodar(s, [500, -1500])[0][0]) == pytest.approx(cheio / 2, rel=.05)
    assert _risco(_rodar(s, [500, -3000])[0][0]) == pytest.approx(cheio / 4, rel=.05)
    assert [chance.freio(q) for q in (0, .0999, .10, .20, .9)] == [1, 1, .5, .25, .25]


def test_posicao_no_zero_a_zero_segue_contando_no_lado():
    p = {"direcao": "SHORT", "risco_abertura": 100.0, "valor_reais": 1, "alavancagem": 1, "entrada": 100,
         "stop": 100}
    ordem = {"direcao": "SHORT", "valor_reais": 1000.0, "alavancagem": 2, "preco_limite": 100, "stop": 103}
    r = chance.risco_por_lado([p, ordem])
    assert r["LONG"] == 0 and r["SHORT"] == pytest.approx(
        100 + simulador._risco_posicao(1000.0, 2, 100, 103))


# ------------------------------------------------------------------------------- só papel
def test_na_conta_de_corretora_nao_existe(banco, monkeypatch):
    assert chance.modo({"pe_modo": "ativo", "corretora": "binance"}) == "off"
    monkeypatch.setenv("CORRETORA_HABILITADA", "1")
    assert chance.modo({"pe_modo": "ativo", "corretora": "papel"}) == "off"
    from fastapi.testclient import TestClient
    r = TestClient(api.app, client=("127.0.0.1", 5555)).post("/config", json={"pe_modo": "ativo"})
    assert r.status_code == 422 and "conta de papel" in str(r.json())
    with pytest.raises(Exception):
        api.config_local({"pe_modo": "ativo"})
    assert db.get_config()["pe_modo"] == "off"


def test_em_papel_liga_pelo_painel_e_valor_errado_e_recusado(banco):
    from fastapi.testclient import TestClient
    cli = TestClient(api.app, client=("127.0.0.1", 5555))
    assert cli.post("/config", json={"pe_modo": "ativo", "pe_compra": "abre"}).status_code == 200
    assert cli.post("/config", json={"pe_modo": "ligado"}).status_code == 422


# ------------------------------------------------------------------------------- a conta E
def test_a_conta_E_tem_pasta_porta_e_conta_proprias(monkeypatch, tmp_path):
    with open(os.path.join(os.path.dirname(AQUI), "deploy", "cripto-bot-e.service"), encoding="utf-8") as f:
        ex, = [x for x in f.read().splitlines() if x.startswith("ExecStart=")]
    assert " CONTA=E " in ex and "--port 8005" in ex and "--host 127.0.0.1" in ex
    assert ex.count("/home/cripto/cripto-bot-e/") == 2
    for outra in ("cripto-bot-b", "cripto-bot-c", "cripto-bot-d", "8004", "CORRETORA"):
        assert outra not in ex
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / ".conta").write_text("D\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="pasta da conta D"):
        _sobe(monkeypatch, tmp_path, "E", tmp_path / "d")
    assert api._url_teste("E").endswith(":8005")
