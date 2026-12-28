# -*- coding: utf-8 -*-
"""[SC-1] A saída por cascata contra.

O que estes testes travam: (1) a regra, sem rede, nos dois lados: só dispara com a posição
perdendo, o preço andando >= 0,5R contra na janela e combustível do lado DELA (liquidação
dominante ou open interest caindo); liquidação do outro lado não dispara; (2) a vencedora nunca é
tocada (nem gasta rede); (3) `ativo` fecha a posição com motivo `cascata-contra` e grava o
disparo; `sombra` só grava, uma vez por posição, sem tocar no stop nem na posição; (4) `off` não
faz nada; (5) a conta que opera em corretora nunca roda isto, e o `POST /config` recusa ligar lá;
(6) o coletor de liquidações fica de pé com a saída ligada mesmo sem o decisor.
"""
import pytest

import api
import cascata
import db
import liquidacoes
import signal_engine
import simulador


def _pos(direcao="SHORT", entrada=100.0, stop=102.0, preco=101.0):
    return {"id": 1, "ativo": "SOL/USDT", "direcao": direcao, "entrada": entrada, "stop": stop,
            "stop_abertura": stop, "preco_atual": preco}


def _ex(preco_ini=100.2, qvol=1_000_000.0, liq=None, oi=None):
    return {"preco_ini": preco_ini, "qvol": qvol, "liq": liq, "oi_pct": oi}


# ------------------------------------------------------------------ a regra
def test_short_varrido_por_liquidacao_de_vendidos_dispara():
    # R = 2. O preço subiu de 100,2 para 101,4: 0,6R contra; vendidos liquidados 0,3% do volume.
    lei = cascata.avaliar(_pos(), 101.4, _ex(liq={"long": 100.0, "short": 3000.0}))
    assert lei["dispara"] and lei["mov_r"] == 0.6 and lei["r_atual"] == -0.7
    assert "liquidados do lado da posição" in lei["motivo"]


def test_liquidacao_do_outro_lado_nao_e_cascata_contra():
    lei = cascata.avaliar(_pos(), 101.4, _ex(liq={"long": 3000.0, "short": 100.0}))
    assert not lei["dispara"]


def test_liquidacao_pequena_ou_sem_dominancia_nao_dispara():
    assert not cascata.avaliar(_pos(), 101.4, _ex(liq={"long": 0.0, "short": 1000.0}))["dispara"]
    assert not cascata.avaliar(_pos(), 101.4, _ex(liq={"long": 1500.0, "short": 3000.0}))["dispara"]


def test_open_interest_caindo_dispara_sem_o_coletor():
    assert cascata.avaliar(_pos(), 101.4, _ex(liq=None, oi=-0.8))["dispara"]
    assert not cascata.avaliar(_pos(), 101.4, _ex(liq=None, oi=-0.5))["dispara"]


def test_movimento_curto_na_janela_nao_dispara():
    # 0,4R contra na janela: susto, não cascata
    lei = cascata.avaliar(_pos(), 101.0, _ex(preco_ini=100.2, liq={"long": 0.0, "short": 9000.0}))
    assert not lei["dispara"] and lei["mov_r"] == 0.4


def test_posicao_que_ganha_nunca_dispara():
    lei = cascata.avaliar(_pos(preco=99.0), 99.9, _ex(preco_ini=98.0, liq={"long": 0.0, "short": 9e6}))
    assert not lei["dispara"] and lei["motivo"] == "posição não perde"


def test_o_long_e_o_espelho():
    pos = _pos("LONG", entrada=100.0, stop=98.0)
    assert cascata.avaliar(pos, 98.6, _ex(preco_ini=99.8, liq={"long": 3000.0, "short": 0.0}))["dispara"]
    assert not cascata.avaliar(pos, 98.6, _ex(preco_ini=99.8, liq={"long": 0.0, "short": 3000.0}))["dispara"]


def test_o_r_vem_do_stop_da_abertura_e_nao_do_trailado():
    pos = dict(_pos(), stop=101.0)                  # trailing não move perdedora, mas se movesse
    lei = cascata.avaliar(pos, 101.4, _ex(liq={"long": 0.0, "short": 3000.0}))
    assert lei["mov_r"] == 0.6                      # 1,2 / 2 (abertura), e não 1,2 / 1


# ------------------------------------------------------------------ ao vivo
def _abrir(direcao="SHORT", preco=101.4):
    with db.conectar() as c:
        return c.execute(
            "INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,stop_abertura,"
            "risco_abertura,preco_atual,pnl,aberto_em,status) VALUES('SOL/USDT',?,100,100,2,102,102,"
            "4,?,0,'2026-12-11 12:03:00','aberta')", (direcao, preco)).lastrowid


@pytest.fixture
def rede(monkeypatch):
    chamadas = []

    def extras(ativo, agora_ms):
        chamadas.append(ativo)
        return _ex(liq={"long": 0.0, "short": 3000.0})
    monkeypatch.setattr(cascata, "_extras", extras)
    monkeypatch.setattr(cascata, "_ultima", {})
    monkeypatch.setattr(simulador, "preco_ao_vivo", lambda a: 101.4)
    monkeypatch.setattr(simulador, "_funding_custo", lambda *a, **k: None)
    return chamadas


def test_off_nao_faz_nada(banco, rede):
    _abrir()
    assert db.CONFIG_PADRAO["sc_modo"] == "off"
    assert cascata.verificar() == [] and rede == []


def test_ativo_fecha_com_o_motivo_e_grava_o_disparo(banco, rede):
    db.set_config("sc_modo", "ativo")
    pid = _abrir()
    assert cascata.verificar() == [(pid, "CASCATA")]
    with db.conectar() as c:
        assert c.execute("SELECT status FROM posicoes WHERE id=?", (pid,)).fetchone()[0] == "fechada"
        assert c.execute("SELECT motivo_saida FROM trades").fetchone()[0] == "cascata-contra"
        g = c.execute("SELECT modo, versao, mov_r FROM saidas_cascata").fetchone()
        assert tuple(g) == ("ativo", "sc-v1", 0.6)


def test_sombra_grava_uma_vez_e_nao_toca_na_posicao(banco, rede, monkeypatch):
    db.set_config("sc_modo", "sombra")
    pid = _abrir()
    assert cascata.verificar(agora=1000.0) == [(pid, "SOMBRA")]
    assert cascata.verificar(agora=1030.0) == []                 # dentro do minuto: nem lê
    assert cascata.verificar(agora=1100.0) == []                 # leu de novo, não grava de novo
    assert len(rede) == 2
    with db.conectar() as c:
        assert c.execute("SELECT status, stop FROM posicoes WHERE id=?", (pid,)).fetchone()[:] == ("aberta", 102)
        assert c.execute("SELECT COUNT(*) FROM saidas_cascata").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 0


def test_a_vencedora_nao_gasta_rede(banco, rede):
    db.set_config("sc_modo", "ativo")
    _abrir(preco=99.0)
    assert cascata.verificar() == [] and rede == []


def test_o_painel_da_conta_do_dinheiro_so_desliga_a_saida(banco, monkeypatch):
    from fastapi.testclient import TestClient
    cli = TestClient(api.app, client=("127.0.0.1", 5555))
    monkeypatch.setenv("CORRETORA_HABILITADA", "1")
    for m in ("ativo", "sombra"):
        r = cli.post("/config", json={"sc_modo": m})
        assert r.status_code == 422 and "deploy/r.sh config sc_modo=" in str(r.json())
    api.config_local({"sc_modo": "ativo"})                           # no servidor, liga
    assert db.get_config()["sc_modo"] == "ativo"
    assert cli.post("/config", json={"sc_modo": "ativo"}).status_code == 200    # reenvio: não muda nada
    assert cli.post("/config", json={"sc_modo": "off"}).status_code == 200
    monkeypatch.delenv("CORRETORA_HABILITADA")
    assert cli.post("/config", json={"sc_modo": "ativo"}).status_code == 200
    assert cli.post("/config", json={"sc_modo": "alargar"}).status_code == 422


def test_o_coletor_sobe_com_a_saida_ligada_sem_o_decisor(banco, monkeypatch):
    ch = []
    monkeypatch.setattr(signal_engine, "analisa", lambda a, tf: [])
    monkeypatch.setattr(signal_engine, "marcar_desfechos", lambda *a, **k: None)
    monkeypatch.setattr(liquidacoes, "iniciar", lambda ativos: ch.append("iniciar"))
    monkeypatch.setattr(liquidacoes, "parar", lambda: ch.append("parar"))
    db.set_config("ativos", "SOL/USDT")
    db.set_config("timeframes", "30m")
    signal_engine.scan()
    db.set_config("sc_modo", "sombra")
    signal_engine.scan()
    assert ch == ["parar", "iniciar"]
