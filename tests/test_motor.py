# -*- coding: utf-8 -*-
"""[MOT-1] A rota `GET /motor`, que alimenta a árvore de decisão ao vivo da aba Motor.

É LEITURA. O que estes testes travam: (1) a `etapa` de cada sinal sai do que o banco registra, e
o que não é deduzível vira `nao_escolhido`, nunca um palpite; (2) os parâmetros vêm da config da
conta, não do código; (3) o R de um trade é sobre o risco da abertura; (4) o funil e o desfecho
respeitam a janela; (5) a rota está atrás da senha, como as outras.
"""
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import api
import autotrader
import db
import exaustao
import signal_engine


@pytest.fixture
def cli(banco):
    return TestClient(api.app, client=("127.0.0.1", 5555))


def _sinal(c, status, conv=70.0, tipo="tendencia", ts=None, motivos="", desfecho=None, ativo="BTC/USDT"):
    ts = ts or str(pd.Timestamp.now() - pd.Timedelta(minutes=5))
    return c.execute(
        "INSERT INTO sinais(ts,ativo,tf,tipo,direcao,conviccao,motivos,preco,stop_sugerido,status,desfecho) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (ts, ativo, "15m", tipo, "LONG", conv, motivos, 100.0, 97.0, status, desfecho)).lastrowid


def _por_id(j):
    return {s["id"]: s for s in j["recentes"]}


def test_cada_sinal_sai_com_a_etapa_onde_parou(cli):
    db.set_config("auto_conviccao_min", "60")
    with db.conectar() as c:
        fila = _sinal(c, "novo")
        fluxo = _sinal(c, "rejeitado_fluxo")
        casc = _sinal(c, exaustao.BARRADO, tipo=exaustao.TIPO)
        pulado = _sinal(c, "pulado")
        fraco = _sinal(c, "expirado", conv=57)
        nd = _sinal(c, "expirado", motivos="ADX 30 | " + signal_engine.MOTIVO_FLUXO_ND)
        sem_causa = _sinal(c, "expirado", conv=80)
        aberta = _sinal(c, "confirmado")
        c.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,status,sinal_id) "
                  "VALUES('BTC/USDT','LONG',100,50,5,97,'aberta',?)", (aberta,))
        saiu = _sinal(c, "confirmado")
        c.execute("INSERT INTO trades(sinal_id,ativo,direcao,pnl_reais,motivo_saida,fechado_em,risco_abertura) "
                  "VALUES(?,'BTC/USDT','LONG',30,'trailing',?,10)", (saiu, str(pd.Timestamp.now())))
        ordem = _sinal(c, "confirmado")
        c.execute("INSERT INTO ordens(sinal_id,ativo,direcao,status) VALUES(?,'BTC/USDT','LONG','expirada')",
                  (ordem,))
    r = cli.get("/motor")
    assert r.status_code == 200
    s = _por_id(r.json())
    assert s[fila]["etapa"] == "fila"
    assert s[fluxo]["etapa"] == "fluxo"
    assert s[casc]["etapa"] == "cascata"
    assert s[pulado]["etapa"] == "outro_do_ativo"
    assert s[fraco]["etapa"] == "abaixo_do_bot"
    assert s[nd]["etapa"] == "fluxo_nd" and s[nd]["fluxo_nd"] is True
    # havia convicção e fluxo: o porquê (vaga, d1, teto) não é gravado, e a rota não inventa um
    assert s[sem_causa]["etapa"] == "nao_escolhido"
    assert s[aberta]["etapa"] == "posicao"
    assert s[saiu]["etapa"] == "saiu" and s[saiu]["trade_motivo"] == "trailing"
    assert s[saiu]["trade_r"] == 3.0                      # 30 sobre o risco da abertura (10)
    assert s[ordem]["etapa"] == "ordem_expirada"
    assert "motivos" not in s[fila]                       # texto longo não vai no poll


def test_na_conta_so_dx_a_tendencia_expirada_e_so_dx(cli):
    db.set_config("dx_exclusivo", "1")
    with db.conectar() as c:
        sid = _sinal(c, "expirado", conv=90)
    assert _por_id(cli.get("/motor").json())[sid]["etapa"] == "so_dx"


def test_os_parametros_sao_os_da_conta(cli):
    db.set_config("adx_min", "30")
    db.set_config("risco_por_trade", "0.01")
    j = cli.get("/motor").json()
    assert j["config"]["adx_min"] == "30" and j["config"]["risco_por_trade"] == "0.01"
    assert "ativos" not in j["config"] and j["n_ativos"] > 0
    assert set(j["nao_medido"]) >= {"g_conv", "g_adx", "g_fat"}


def test_funil_e_desfecho_respeitam_a_janela(cli):
    velho = str(pd.Timestamp.now() - pd.Timedelta(days=2))
    muito_velho = str(pd.Timestamp.now() - pd.Timedelta(days=30))
    with db.conectar() as c:
        _sinal(c, "novo")
        _sinal(c, "rejeitado_fluxo", ts=velho, desfecho="stop")
        _sinal(c, "confirmado", ts=velho, desfecho="alvo")
        _sinal(c, "confirmado", ts=muito_velho, desfecho="alvo")
    j = cli.get("/motor?horas=24").json()
    assert j["funil"] == {"tendencia": {"novo": 1}}
    assert j["desfecho"]["tendencia"] == {"barrado": {"stop": 1}, "passou": {"alvo": 1}}
    assert len(cli.get("/motor?horas=72").json()["recentes"]) == 3
    assert cli.get("/motor?horas=0").status_code == 422


def test_saidas_por_motivo_com_r_da_abertura(cli):
    agora = str(pd.Timestamp.now())
    with db.conectar() as c:
        for pnl, m, risco in ((-10, "stop", 10), (-5, "stop", None), (20, "trailing", 10)):
            c.execute("INSERT INTO trades(ativo,direcao,pnl_reais,motivo_saida,fechado_em,risco_abertura) "
                      "VALUES('ETH/USDT','SHORT',?,?,?,?)", (pnl, m, agora, risco))
    sd = {g["motivo"]: g for g in cli.get("/motor").json()["saidas"]}
    assert sd["stop"]["n"] == 2 and sd["stop"]["pnl"] == -15 and sd["stop"]["r_medio"] == -1.0
    assert sd["trailing"]["ganhos"] == 1 and sd["trailing"]["r_medio"] == 2.0


def test_agora_conta_ordem_pendente_como_vaga(cli):
    db.set_config("auto_max_posicoes", "3")
    with db.conectar() as c:
        c.execute("INSERT INTO ordens(ativo,direcao,status) VALUES('BTC/USDT','LONG','pendente')")
    ag = cli.get("/motor").json()["agora"]
    assert ag == {"posicoes": 0, "ordens": 1, "vagas": 3, "livres": 2, "trava_dia": False}


def test_a_rota_pede_senha(banco, monkeypatch):
    monkeypatch.setattr(api, "DASH_PASS", "s3nha")
    fora = TestClient(api.app, client=("203.0.113.9", 5555))
    assert fora.get("/motor").status_code == 401


def test_a_aba_motor_so_le():
    """A aba é leitura: um GET só, nenhum POST, e dinheiro na moeda da conta (nunca `R$` escrito à
    mão: na conta em corretora a moeda é USDT, CLAUDE.md §2)."""
    import os
    import re
    web = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "app")
    view = open(os.path.join(web, "views", "motor.js"), encoding="utf-8").read()
    arvore = open(os.path.join(web, "motor", "arvore.js"), encoding="utf-8").read()
    cena = open(os.path.join(web, "motor", "cena.js"), encoding="utf-8").read()
    assert re.findall(r"A\.api\(([^)]*)\)", view) == ["'/motor?horas=' + me.horas"]
    assert "method" not in view and "apiFetch" not in view
    for js in (view, arvore, cena):
        assert "R$" not in js.replace("R$ no papel", "")
