# -*- coding: utf-8 -*-
"""[G3] `grava_barrados`: grava o candidato barrado por nota, ADX ou fatores, e NÃO muda decisão
nenhuma. A prova central roda a varredura DE VERDADE e o auto-trader com a chave desligada e
ligada e exige o mesmo `trading.db`, o mesmo painel e os mesmos avisos.
"""
import contextlib
import sqlite3
import threading
import time

import pytest

import alertas
import api
import autotrader
import barrados
import db
import dvol
import gravacao
import mercado
import push
import signal_engine as se
import simulador
import tendencia
import termometro
from pesquisa import backtest_portfolio as bp

T0 = "2026-03-01 08:00:30"
VELA = 1772362800000                        # 08:00 SP = 11:00 UTC
ATIVOS = [f"C{i:02d}/USDT" for i in range(8)]
CFG = {"risco_por_trade": "0.01", "auto_conviccao_min": "60", "min_conviccao": "55",
       "adx_min": "25", "min_fatores": "3", "exigir_fluxo": "1", "reversao_ativa": "0",
       "ativos": ",".join(ATIVOS), "timeframes": "30m", "dx_ativo": "0"}


def C(conv=80, adx=30, n=4, direcao="LONG", tipo="tendencia", vela=VELA):
    return dict(tipo=tipo, direcao=direcao, conviccao=conv, adx=adx, n_fatores=n, motivos="x",
                preco=100.0, stop_sugerido=97.0 if direcao == "LONG" else 103.0, vela_ms=vela)


def CENARIO():
    """C00 e C05 passam; C01 nota, C02 ADX, C03 fatores, C04 fluxo (já é gravado em `sinais`),
    C06 reversão desligada."""
    return {"C00/USDT": C(90), "C01/USDT": C(40), "C02/USDT": C(adx=10), "C03/USDT": C(n=1),
            "C04/USDT": C(direcao="SHORT"), "C05/USDT": C(70), "C06/USDT": C(tipo="reversao")}


def _mundo(monkeypatch, cenario, avisos):
    for mod in (se, api):                       # o relógio simulado do Ambiente, aqui também
        monkeypatch.setattr(mod, "pd", simulador.pd)
    monkeypatch.setattr(se, "analisa", lambda a, tf: (
        [dict(cenario[a], ativo=a, tf=tf)] if a in cenario else []))
    monkeypatch.setattr(mercado, "book", lambda a: {"fluxo_comprador": 60.0})
    monkeypatch.setattr(se, "marcar_desfechos", lambda *a, **k: 0)
    monkeypatch.setattr(se.nota, "anotar", lambda s: None)
    monkeypatch.setattr(termometro, "z_posicao",
                        lambda *a, **k: {"z_sardinha": None, "z_baleia": None})
    for nome in ("fear_greed", "primaria_btc", "funding30"):
        monkeypatch.setattr(termometro, nome, lambda *a, **k: None)
    monkeypatch.setattr(se, "_velas", _sem_rede)
    for mod, nome in ((push, "avisar"), (push, "enviar_agora"), (alertas, "enviar")):
        monkeypatch.setattr(mod, nome, lambda *a, _n=nome, **k: avisos.append((_n, str(a), str(k))))


def _sem_rede(*a, **k):
    raise ConnectionError("suite: sem rede")


def _linhas():
    assert gravacao.esperar()
    try:
        con = sqlite3.connect(f"file:{gravacao.caminho()}?mode=ro", uri=True)
    except sqlite3.OperationalError:
        return []
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM sinais_barrados ORDER BY id")]
    except sqlite3.OperationalError:
        return []
    finally:
        con.close()


def _foto():
    with db.conectar() as c:
        t = {n: [tuple(r) for r in c.execute(f"SELECT * FROM {n} ORDER BY rowid")]
             for n in ("sinais", "posicoes", "ordens", "trades", "banca")}
        t["tabelas"] = [r[0] for r in c.execute("SELECT name FROM sqlite_master ORDER BY name")]
    return t


def _painel():
    m = api.motor(horas=24)
    return {"motor": (m["funil"], m["recentes"], m["desfecho"], m["agora"]),
            "sinais": api.pendentes(), "decisor": api.decisor()["placar"],
            "fluxo": db.relatorio_fluxo(), "metricas": db.metricas()}


def _rodar(monkeypatch, chave, cenario, cfg=None, semear=40):
    avisos = []
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados=chave, **(cfg or {})), banca=10000.0) as amb:
        amb.precos.mapa = {a: 100.0 for a in ATIVOS}
        _mundo(monkeypatch, cenario, avisos)
        with db.conectar() as c:                       # história: há um "normal" para o atr_rel
            for i in range(semear):
                se._gravar(c, "2026-02-01 00:00:00", C(vela=VELA - 10_000 - i), "C00/USDT", "30m",
                           "expirado", None)
        res1, novos1 = se.scan()
        auto = autotrader.auto_executar(None)
        res2, novos2 = se.scan()                       # o dedupe da fila não mudou
        foto = (_foto(), (len(res1), novos1, len(res2), novos2),
                {k: v for k, v in auto.items() if k != "ts"}, avisos, _painel())
        return foto, _linhas()


def test_nasce_desligada_e_esta_no_catalogo(banco):
    assert db.CONFIG_PADRAO["grava_barrados"] == "0"
    assert api._validar_config("grava_barrados", "1") == "1"


def test_as_colunas_de_contexto_sao_as_de_sinais(banco):
    """Coluna de anotação nova em `sinais` obriga a decidir o que o barrado grava."""
    with db.conectar() as c:
        de_sinais = {r["name"] for r in c.execute("PRAGMA table_info(sinais)")}
    fora = {"id", "ts", "status", "desfecho", "desfecho_ts", "preco_1h", "preco_4h", "preco_24h"}
    assert de_sinais - fora <= set(barrados.NOMES)


def test_ligada_e_desligada_dao_o_mesmo_resultado(monkeypatch):
    desligada, nada = _rodar(monkeypatch, "0", CENARIO())
    ligada, linhas = _rodar(monkeypatch, "1", CENARIO())
    assert desligada == ligada
    assert nada == []
    assert {x["ativo"]: x["motivo"] for x in linhas} == {
        "C01/USDT": "nota", "C02/USDT": "adx", "C03/USDT": "fatores"}
    assert len(linhas) == 3                            # a segunda varredura não repetiu
    foto = ligada[0]
    assert foto["posicoes"] and len(foto["sinais"]) > 40      # o cenário abriu e gravou de fato
    assert "sinais_barrados" not in foto["tabelas"]
    assert ligada[3] == desligada[3]
    for x in linhas:
        assert x["ativo"] not in {p[1] for p in foto["posicoes"]}
        assert (x["fato_ms"], x["disponivel_ms"]) == (VELA, VELA + 30_000)
        assert x["lido_ms"] >= x["disponivel_ms"] and x["rejeicao"]
        assert x["nota"] is None and x["dx"] is None and x["fluxo_comprador"] is None


def test_barrado_nao_bloqueia_o_sinal_valido_seguinte(monkeypatch):
    cenario = {"C00/USDT": C(40)}
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0):
        _mundo(monkeypatch, cenario, [])
        se.scan()
        cenario["C00/USDT"] = C(58)                    # mesmo lado, nota a menos de 10... e passa
        _, novos = se.scan()
        assert novos == 1
        assert [x["motivo"] for x in _linhas()] == ["nota"]


def test_reversao_ligada_entra(monkeypatch):
    _, linhas = _rodar(monkeypatch, "1", {"C06/USDT": C(tipo="reversao", adx=30)},
                       cfg={"reversao_ativa": "1"})
    assert [(x["ativo"], x["motivo"]) for x in linhas] == [("C06/USDT", "adx")]


def test_resumo_pela_regra_do_dedupe(monkeypatch):
    cenario = {}
    passos = [(C(40, vela=VELA), 0),                    # 1ª
              (C(40, vela=VELA), 1),                    # mesma vela relida
              (C(45, vela=VELA + 1), 30),               # outra vela, nota a menos de 10
              (C(50, vela=VELA + 2), 60),               # 10 acima da gravada: grava
              (C(50, direcao="SHORT", vela=VELA + 3), 90),     # virou o lado: grava
              (C(50, direcao="SHORT", vela=VELA + 4), 240)]    # fora da janela (4 velas): grava
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0) as amb:
        _mundo(monkeypatch, cenario, [])
        for s, minutos in passos:
            amb.relogio.agora = bp.pd.Timestamp(T0) + bp.pd.Timedelta(minutes=minutos)
            cenario["C00/USDT"] = s
            se.scan()
            assert gravacao.esperar()
        assert [(x["conviccao"], x["direcao"]) for x in _linhas()] == [
            (40, "LONG"), (50, "LONG"), (50, "SHORT"), (50, "SHORT")]


def test_retencao(monkeypatch):
    cenario = {"C00/USDT": C(40)}
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0) as amb:
        _mundo(monkeypatch, cenario, [])
        se.scan()
        assert gravacao.esperar()
        amb.relogio.agora = bp.pd.Timestamp(T0) + bp.pd.Timedelta(days=barrados.RETENCAO_DIAS + 1)
        cenario["C00/USDT"] = C(40, vela=VELA + 1)
        se.scan()
        assert [x["vela_ms"] for x in _linhas()] == [VELA + 1]


def test_contexto_vem_so_do_que_ja_esta_em_memoria(monkeypatch):
    dia = VELA // tendencia.DIA_MS
    raw_d1 = [[(dia - 200 + i) * tendencia.DIA_MS, 100, 101, 99, 100 + i * 0.1, 10]
              for i in range(200)]
    pedidos = []
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0):
        _mundo(monkeypatch, {"C00/USDT": C(40)}, [])
        for mod, nome in ((tendencia, "_velas_1d"), (dvol, "_baixar"), (termometro, "_velas"),
                          (termometro, "_hist_funding"), (termometro, "_fonte_fg"),
                          (termometro, "_baixar")):
            monkeypatch.setattr(mod, nome, lambda *a, _n=nome, **k: pedidos.append(_n))
        termometro.limpar()
        agora = VELA + 30_000
        monkeypatch.setattr(barrados.time, "time", lambda: agora / 1000)
        monkeypatch.setitem(tendencia._cache, "C00/USDT",
                            (dia, tendencia.lados(raw_d1, agora),
                             tendencia.contexto_de(raw_d1, agora), raw_d1))
        monkeypatch.setitem(dvol._cache, "btc", (dia, {"dvol": 50, "pct": 0.4}))
        monkeypatch.setitem(termometro._dcache, ("prim", "BTC/USDT"), (dia, {"estado": "alta"}))
        monkeypatch.setitem(termometro._dcache, ("f30", "C00/USDT"), (dia, 0.012))
        monkeypatch.setattr(termometro, "_fg",
                            {"v": {"valor": 33}, "t": time.monotonic(), "ok": True})
        se.scan()
        x = _linhas()[0]
    assert pedidos == []
    assert (x["dvol_pct"], x["primaria"], x["funding30"], x["fg"]) == (0.4, "alta", 0.012, 33)
    assert x["rsi_d1"] is not None and x["fase_d1"]
    assert x["parede_4h"] is None and x["vol_rel"] is None and x["z_sardinha"] is None
    assert x["atr_rel"] is None                         # sem história: vazio, nunca zero


def test_desfecho_se_calcula_fora_com_a_funcao_do_bot(monkeypatch):
    _, linhas = _rodar(monkeypatch, "1", {"C01/USDT": C(40)})
    velas = [[VELA + i * 300_000, 100, 104 if i == 5 else 100, 100, 100, 1] for i in range(20)]
    assert se._desfecho(linhas[0], velas)["desfecho"] == "alvo"
    assert linhas[0]["atr_rel"] is None
    _, com_historia = _rodar(monkeypatch, "1", {"C00/USDT": C(40)})
    assert com_historia[0]["atr_rel"] == 1.0


@contextlib.contextmanager
def _escrita_presa(monkeypatch):
    solta, presa = threading.Event(), threading.Event()
    original = barrados._inserir

    def lenta(con, linhas):
        original(con, linhas)
        presa.set()
        solta.wait(60)
    monkeypatch.setattr(barrados, "_inserir", lenta)
    try:
        yield presa
    finally:
        solta.set()
        assert gravacao.esperar()


def test_escrita_presa_nao_atrasa_abertura_nem_saida(monkeypatch):
    cenario = {"C00/USDT": C(90), "C01/USDT": C(40)}
    with _escrita_presa(monkeypatch) as presa:
        with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0) as amb:
            amb.precos.mapa = {a: 100.0 for a in ATIVOS}
            _mundo(monkeypatch, cenario, [])
            t = time.perf_counter()
            se.scan()
            assert presa.wait(5)
            assert autotrader.auto_executar(None)["abertos"]
            amb.precos.mapa["C00/USDT"] = 90.0          # bate o stop
            simulador.atualizar()
            assert time.perf_counter() - t < 10
            with db.conectar() as c:
                assert c.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 1


def test_arquivo_travado_so_perde_o_registro(monkeypatch):
    monkeypatch.setattr(gravacao, "ESPERA_S", 0.1)
    cenario = {"C00/USDT": C(40)}
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0):
        _mundo(monkeypatch, cenario, [])
        se.scan()
        assert gravacao.esperar()
        trava = sqlite3.connect(gravacao.caminho())
        trava.execute("BEGIN IMMEDIATE")
        try:
            cenario["C01/USDT"] = C(40)
            cenario["C02/USDT"] = C(90)
            _, novos = se.scan()                        # não levanta nem espera
            assert novos == 1
            assert gravacao.esperar()
        finally:
            trava.rollback()
            trava.close()
        assert [x["ativo"] for x in _linhas()] == ["C00/USDT"]


@pytest.mark.parametrize("onde", ["_anotar", "_inserir", "enfileirar", "_entregar"])
def test_excecao_na_gravacao_nao_derruba_a_varredura(monkeypatch, onde):
    def quebra(*a, **k):
        raise RuntimeError("quebrou")
    cenario = {"C00/USDT": C(90), "C01/USDT": C(40)}
    with bp.Ambiente(T0, cfg=dict(CFG, grava_barrados="1"), banca=10000.0):
        _mundo(monkeypatch, cenario, [])
        if onde == "enfileirar":
            monkeypatch.setattr(gravacao, "enfileirar", quebra)
        elif onde == "_entregar":
            monkeypatch.setattr(barrados.Registro, "_entregar", quebra)
        else:
            monkeypatch.setattr(barrados, onde, quebra)
        _, novos = se.scan()
        assert novos == 1
        assert gravacao.esperar()
