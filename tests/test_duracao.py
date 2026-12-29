# -*- coding: utf-8 -*-
"""[G7] `grava_ciclos`: grava a duração de cada ciclo do worker e NÃO muda o que o ciclo faz. A
prova central roda o `api.worker()` de verdade com a chave desligada e ligada e exige o mesmo
banco, a mesma trava diária, as mesmas leituras de config e as mesmas batidas do watchdog.
"""
import contextlib
import os
import sqlite3
import time

import pytest

import api
import db
import duracao
import gravacao
import signal_engine
import simulador
from pesquisa import backtest_portfolio as bp

T0 = "2026-03-01 08:00:30"


@pytest.fixture(autouse=True)
def _limpo(monkeypatch):
    monkeypatch.setattr(duracao, "_ligado", False)


def _ligar_worker(monkeypatch, ciclos, batidas, varrer=lambda: None):
    """`api.worker()` sem pausa, parando depois de `ciclos`."""
    faltam = [ciclos]

    def dormir(_s):
        faltam[0] -= 1
        if not faltam[0]:
            api._worker_on["v"] = False

    monkeypatch.setitem(api._worker_on, "v", True)
    monkeypatch.setitem(api._scan_sched, "proximo", 0.0)
    monkeypatch.setitem(api._poda, "dia", None)
    monkeypatch.setattr(api.time, "sleep", dormir)
    monkeypatch.setattr(api, "_sd_notify", lambda msg: batidas.append(msg))
    monkeypatch.setattr(signal_engine, "scan", varrer)


def _linhas():
    assert gravacao.esperar()
    if not os.path.exists(gravacao.caminho()):
        return []
    with contextlib.closing(sqlite3.connect(gravacao.caminho())) as con:
        con.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in con.execute("SELECT * FROM ciclos ORDER BY id")]
        except sqlite3.OperationalError:
            return []


def _rodar(monkeypatch, chave):
    """Três ciclos com uma posição que bate o stop e perda que dispara a trava diária."""
    batidas, leituras = [], []
    cfg = {"grava_ciclos": chave, "auto_trade": "1", "limite_perda_dia": "0.001",
           "dx_ativo": "0"}
    with bp.Ambiente(T0, cfg=cfg, banca=10000.0) as amb, monkeypatch.context() as mp:
        mp.setattr(api, "pd", simulador.pd)
        amb.precos.mapa = {"C00/USDT": 90.0, "C01/USDT": 99.0}
        with db.conectar() as c:
            c.execute("INSERT INTO equity(ts,banca,equity_total) VALUES(?,10000,10000)", (T0,))
            for ativo, stop in (("C00/USDT", 95.0), ("C01/USDT", 50.0)):
                c.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,"
                          "stop,preco_atual,pnl,aberto_em,status) VALUES(?,'LONG',100,500,2,?,100,"
                          "0,?,'aberta')", (ativo, stop, T0))
        _ligar_worker(mp, 3, batidas)
        ler = db.get_config
        mp.setattr(db, "get_config", lambda: (leituras.append(1), ler())[1])
        erros = api._health["erros"]
        api.worker()
        with db.conectar() as c:
            foto = {n: [tuple(r) for r in c.execute(f"SELECT * FROM {n} ORDER BY rowid")]
                    for n in ("posicoes", "trades", "ordens", "banca", "equity", "sinais")}
            foto["config"] = dict(c.execute(
                "SELECT chave, valor FROM config WHERE chave != 'grava_ciclos'").fetchall())
        foto["erros"] = api._health["erros"] - erros
        return (foto, batidas, len(leituras)), _linhas(), os.path.exists(gravacao.caminho())


def test_nasce_desligada_e_esta_no_catalogo(banco):
    assert db.CONFIG_PADRAO["grava_ciclos"] == "0"
    assert api._validar_config("grava_ciclos", "1") == "1"


def test_ligada_e_desligada_fazem_o_mesmo_ciclo(monkeypatch):
    off, nada, arquivo = _rodar(monkeypatch, "0")
    on, linhas, _ = _rodar(monkeypatch, "1")
    assert off == on
    assert nada == [] and not arquivo
    foto, batidas, _ = on
    assert batidas == [b"WATCHDOG=1"] * 3 and foto["erros"] == 0
    assert len(foto["trades"]) >= 1 and foto["config"]["trava_dia_em"]   # o cenário tem o que medir

    assert len(linhas) == 3
    assert [x["varredura"] for x in linhas] == [1, 0, 0]
    primeira, segunda = linhas[0], linhas[1]
    assert primeira["varredura_ms"] is not None and segunda["varredura_ms"] is None
    assert primeira["poda_ms"] is not None and segunda["poda_ms"] is None
    for x in linhas:
        assert x["quebrou"] == 0 and x["erros"] == 0 and x["quebra_ms"] is None
        assert x["reconciliar_ms"] is None                              # papel não reconcilia
        for e in ("ordens", "marcacao", "cascata", "saidas", "dca", "auto", "equity"):
            assert x[f"{e}_ms"] >= 0, e
        assert x["disponivel_ms"] == x["inicio_ms"] + x["total_ms"]
        assert x["lido_ms"] >= x["inicio_ms"]
        assert abs(x["inicio_ms"] - time.time() * 1000) < 300_000          # UTC


def test_duracao_de_cada_etapa_e_do_total(banco, sem_rede, monkeypatch):
    db.set_config("grava_ciclos", "1", "teste")
    dormir = time.sleep
    _ligar_worker(monkeypatch, 1, [], varrer=lambda: dormir(0.08))
    monkeypatch.setattr(simulador, "atualizar", lambda: dormir(0.05))
    api.worker()
    x, = _linhas()
    assert x["marcacao_ms"] >= 40 and x["varredura_ms"] >= 70
    assert x["total_ms"] >= x["marcacao_ms"] + x["varredura_ms"]


def test_ciclo_que_quebra(banco, sem_rede, monkeypatch):
    db.set_config("grava_ciclos", "1", "teste")
    batidas, n = [], [0]
    atualizar = simulador.atualizar

    def falhar_no_segundo():
        n[0] += 1
        if n[0] == 2:
            raise OSError("rede")
        atualizar()

    _ligar_worker(monkeypatch, 3, batidas)
    monkeypatch.setattr(simulador, "atualizar", falhar_no_segundo)
    api.worker()
    bom, ruim, depois = _linhas()
    assert (ruim["quebrou"], ruim["erros"]) == (1, 1)
    assert ruim["ordens_ms"] is not None and ruim["quebra_ms"] is not None
    assert ruim["marcacao_ms"] is None and ruim["equity_ms"] is None
    assert bom["quebrou"] == depois["quebrou"] == 0
    assert batidas == [b"WATCHDOG=1"] * 2                   # ciclo quebrado não alimenta


def test_quebra_antes_da_primeira_leitura_da_chave_nao_grava(banco, sem_rede, monkeypatch):
    db.set_config("grava_ciclos", "1", "teste")
    _ligar_worker(monkeypatch, 1, [])
    monkeypatch.setattr(simulador, "processar_ordens", lambda: 1 / 0)
    api.worker()
    assert _linhas() == []


def test_arquivo_travado_nao_segura_o_ciclo(banco, sem_rede, monkeypatch):
    db.set_config("grava_ciclos", "1", "teste")
    assert gravacao.enfileirar(duracao.TABELA, lambda con: None) and gravacao.esperar()
    batidas = []
    monkeypatch.setattr(gravacao, "ESPERA_S", 2.0)
    trava = sqlite3.connect(gravacao.caminho())
    trava.execute("BEGIN EXCLUSIVE")
    try:
        _ligar_worker(monkeypatch, 3, batidas)
        inicio = time.monotonic()
        api.worker()
        assert time.monotonic() - inicio < 1.5
        assert batidas == [b"WATCHDOG=1"] * 3
    finally:
        trava.rollback()
        trava.close()
    assert gravacao.esperar(10)


@pytest.mark.parametrize("onde", ["enfileirar", "_inserir"])
def test_excecao_na_gravacao_nao_para_o_worker(banco, sem_rede, monkeypatch, onde):
    db.set_config("grava_ciclos", "1", "teste")

    def explodir(*a, **k):
        raise RuntimeError("disco")

    monkeypatch.setattr(gravacao if onde == "enfileirar" else duracao, onde, explodir)
    batidas = []
    _ligar_worker(monkeypatch, 3, batidas)
    api.worker()
    assert batidas == [b"WATCHDOG=1"] * 3
    assert _linhas() == []


def test_retencao_apaga_o_velho_em_lotes(banco, monkeypatch):
    monkeypatch.setattr(duracao, "LOTE", 2)
    dia = 86_400_000
    agora = int(time.time() * 1000)
    linha = dict.fromkeys(duracao._COLUNAS)
    con = sqlite3.connect(gravacao.caminho())
    try:
        duracao.TABELA.preparar(con)
        for idade in (93, 92, 91, 89):
            con.execute(duracao._INSERT, dict(linha, inicio_ms=agora - idade * dia))

        def idades():
            return [round((agora - r[0]) / dia)
                    for r in con.execute("SELECT inicio_ms FROM ciclos ORDER BY id")]

        duracao._inserir(con, dict(linha, inicio_ms=agora))
        assert idades() == [91, 89, 0]                       # só o lote
        duracao._inserir(con, dict(linha, inicio_ms=agora))
        assert idades() == [89, 0, 0]                        # a de 89 dias fica
    finally:
        con.close()
