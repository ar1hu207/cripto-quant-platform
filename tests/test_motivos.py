# -*- coding: utf-8 -*-
"""[G2] `grava_motivos`: grava por que cada candidato não abriu, e NÃO muda decisão nenhuma.

A prova central é `_iguais`: o mesmo cenário com a chave desligada e ligada termina com os mesmos
sinais, posições, ordens, trades, banca e resumo do ciclo. Na conta em corretora, com as mesmas
chamadas à corretora.
"""
import sqlite3
import threading
import time

import pytest

import autotrader
import db
import execucao
import motivos
import simulador
import tendencia
from pesquisa import backtest_portfolio as bp
from tests.conftest import semear_sinal
from tests.test_live_execucao import conta, Falsa                       # noqa: F401

T0 = "2026-03-01 08:00:30"
TS = "2026-03-01 08:00:00"
TS_VELHO = "2026-03-01 07:00:00"
BASE = {"risco_por_trade": "0.01", "auto_conviccao_min": "60", "exigir_fluxo": "1"}
ATIVOS = [f"C{i:02d}/USDT" for i in range(12)]


def S(ativo, conv=80, direcao="LONG", ts=TS, tipo="tendencia", stop=None, motivos="x", dvol=None):
    return dict(ativo=ativo, conviccao=conv, direcao=direcao, ts=ts, tipo=tipo, motivos=motivos,
                stop=stop if stop is not None else (97.0 if direcao == "LONG" else 103.0), dvol=dvol)


def _semear(sinais):
    for s in sinais:
        s = dict(s)
        dvol = s.pop("dvol")
        sid = semear_sinal(**s)
        with db.conectar() as c:
            c.execute("UPDATE sinais SET dvol_pct=? WHERE id=?", (dvol, sid))


def _linhas():
    motivos.esperar()
    with db.conectar() as c:
        return [dict(r) for r in c.execute("SELECT * FROM candidatos ORDER BY id")]


def _estado(res):
    with db.conectar() as c:
        t = {n: [tuple(r) for r in c.execute(f"SELECT * FROM {n} ORDER BY rowid")]
             for n in ("sinais", "posicoes", "ordens", "trades", "banca")}
    return t, {k: v for k, v in res.items() if k != "ts"}


def _rodar(monkeypatch, chave, sinais, cfg=None, ciclos=1, preparar=None):
    with bp.Ambiente(T0, cfg=dict(BASE, grava_motivos=chave, **(cfg or {})), banca=10000.0) as amb:
        amb.precos.mapa = {a: 100.0 for a in ATIVOS}
        _semear(sinais)
        if preparar:
            preparar()
        for _ in range(ciclos):
            res = autotrader.auto_executar(None)
        return _estado(res), _linhas()


def _iguais(monkeypatch, sinais, **k):
    """Roda desligado e ligado, exige o mesmo resultado e devolve (motivo por ativo, linhas)."""
    off, nada = _rodar(monkeypatch, "0", sinais, **k)
    on, linhas = _rodar(monkeypatch, "1", sinais, **k)
    assert off == on
    assert nada == []
    return {x["ativo"]: x["motivo"] for x in linhas}, linhas


def test_nasce_desligada_e_esta_no_catalogo(banco):
    import api
    assert db.CONFIG_PADRAO["grava_motivos"] == "0"
    assert api._validar_config("grava_motivos", "1") == "1"


def test_filtros_da_fila(monkeypatch):
    def ocupar():
        with db.conectar() as c:
            c.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,"
                      "preco_atual,pnl,aberto_em,status) VALUES('C01/USDT','LONG',100,50,2,97,100,0,?,"
                      "'aberta')", (TS_VELHO,))
            c.execute("INSERT INTO trades(ativo,fechado_em) VALUES('C02/USDT',?)", (TS,))

    sinais = [S("C00/USDT", conv=40), S("C01/USDT"), S("C02/USDT"), S("C03/USDT", ts=TS_VELHO),
              S("C04/USDT", motivos=autotrader.MOTIVO_FLUXO_ND), S("C05/USDT")]
    m, linhas = _iguais(monkeypatch, sinais, preparar=ocupar)
    assert m == {"C00/USDT": "nota", "C01/USDT": "ativo_ocupado", "C02/USDT": "descanso",
                 "C03/USDT": "idade", "C04/USDT": "fluxo_nd", "C05/USDT": "abriu"}
    abriu = [x for x in linhas if x["motivo"] == "abriu"][0]
    assert abriu["posicao_id"] and abriu["ordem_id"] is None
    assert (abriu["vagas_max"], abriu["posicoes"], abriu["ordens"]) == (5, 1, 0)
    assert abriu["vagas_livres"] == 4
    assert abriu["fato_ms"] == 1772362800000                 # 08:00 SP = 11:00 UTC
    assert abriu["disponivel_ms"] == abriu["fato_ms"]


def test_so_dx(monkeypatch):
    m, _ = _iguais(monkeypatch, [S("C00/USDT"), S("C01/USDT", tipo="exaustao")],
                   cfg={"dx_exclusivo": "1"})
    assert m == {"C00/USDT": "so_dx", "C01/USDT": "abriu"}


def test_vaga_no_meio_do_laco(monkeypatch):
    m, linhas = _iguais(monkeypatch, [S("C00/USDT", 90), S("C01/USDT", 80), S("C02/USDT", 70)],
                        cfg={"auto_max_posicoes": "1"})
    assert m == {"C00/USDT": "abriu", "C01/USDT": "vaga", "C02/USDT": "vaga"}
    assert [x["vagas_livres"] for x in linhas] == [1, 0, 0]
    assert [x["alcance"] for x in linhas] == ["proprio", "so_fila", "so_fila"]


@pytest.mark.parametrize("motivo,cfg,preparar", [
    ("vaga", {"auto_max_posicoes": "0"}, None),
    ("margem", {"exposicao_max": "0.0001"}, None),
    ("trava_diaria", {"limite_perda_dia": "0.05"},
     lambda: db.set_config("trava_dia_em", "2026-03-01", "teste")),
])
def test_ciclo_que_para_antes_da_fila(monkeypatch, motivo, cfg, preparar):
    m, linhas = _iguais(monkeypatch, [S("C00/USDT"), S("C01/USDT", conv=40)],
                        cfg=cfg, preparar=preparar)
    assert m == {"C00/USDT": motivo, "C01/USDT": motivo}
    assert {x["ativo"]: x["filtro"] for x in linhas} == {"C00/USDT": None, "C01/USDT": "nota"}
    assert {x["alcance"] for x in linhas} == {"so_fila"}


def test_portoes_do_laco(monkeypatch):
    monkeypatch.setattr(tendencia, "permite",
                        lambda a, d, modo: (_ for _ in ()).throw(OSError("rede")) if a == "C01/USDT"
                        else a != "C00/USDT")
    monkeypatch.setattr(tendencia, "contexto", lambda a: {"ret7": -20.0, "ret1": 0.0})
    sinais = [S("C00/USDT", 99), S("C01/USDT", 98), S("C02/USDT", 97, "SHORT"),
              S("C03/USDT", 96, dvol=0.95), S("C04/USDT", 95), S("C05/USDT", 94)]
    m, _ = _iguais(monkeypatch, sinais, cfg={
        "tendencia_filtro": "d1", "auto_esticado_modo": "veto", "auto_dvol_corte": "0.8",
        "auto_rajada_max": "1"})
    assert m == {"C00/USDT": "diario_contra", "C01/USDT": "diario_indisponivel",
                 "C02/USDT": "diario_esticado", "C03/USDT": "dvol", "C04/USDT": "abriu",
                 "C05/USDT": "rajada"}


def test_tamanho(monkeypatch):
    m, _ = _iguais(monkeypatch, [S("C00/USDT")], cfg={"risco_por_trade": "0.00001"})
    assert m == {"C00/USDT": "tamanho"}


def test_margem_no_meio_do_laco(monkeypatch):
    m, _ = _iguais(monkeypatch, [S("C00/USDT", 90), S("C01/USDT", 80)],
                   cfg={"exposicao_max": "0.0035"})
    assert m == {"C00/USDT": "abriu", "C01/USDT": "margem"}


def test_mesmo_ativo(monkeypatch):
    m, linhas = _iguais(monkeypatch, [S("C00/USDT", 90), S("C00/USDT", 80)])
    assert sorted(x["motivo"] for x in linhas) == ["abriu", "mesmo_ativo"]


def test_recusa_de_teto_e_o_resto_da_fila(monkeypatch):
    m, linhas = _iguais(monkeypatch, [S("C00/USDT", 90), S("C01/USDT", 80)],
                        cfg={"risco_aberto_max": "0.001"})
    assert m == {"C00/USDT": "teto_risco", "C01/USDT": "nao_avaliado"}
    primeiro, segundo = linhas
    assert "teto de risco" in primeiro["detalhe"] and primeiro["alcance"] == "proprio"
    assert (segundo["alcance"], segundo["parada"]) == ("nao_avaliado", "teto_risco")


def test_post_only_grava_a_ordem(monkeypatch):
    m, linhas = _iguais(monkeypatch, [S("C00/USDT")], cfg={"exec_modo": "post_only"})
    assert m == {"C00/USDT": "abriu"}
    assert linhas[0]["ordem_id"] and linhas[0]["posicao_id"] is None


def test_falha_de_rede_na_abertura(monkeypatch):
    m, linhas = _iguais(monkeypatch, [S("Z99/USDT")])        # sem preço no dublê: RuntimeError
    assert m == {"Z99/USDT": "falha_ao_abrir"}
    assert linhas[0]["detalhe"].startswith("RuntimeError")


def test_motivo_repetido_soma_e_motivo_novo_abre_linha(monkeypatch):
    with bp.Ambiente(T0, cfg=dict(BASE, grava_motivos="1"), banca=10000.0) as amb:
        amb.precos.mapa = {a: 100.0 for a in ATIVOS}
        _semear([S("C00/USDT", conv=80)])
        db.set_config("auto_max_posicoes", "0")
        for _ in range(3):
            autotrader.auto_executar(None)
        assert [(x["motivo"], x["n"]) for x in _linhas()] == [("vaga", 3)]
        db.set_config("auto_max_posicoes", "5")
        db.set_config("auto_conviccao_min", "90")
        autotrader.auto_executar(None)
        autotrader.auto_executar(None)
        linhas = _linhas()
        assert [(x["motivo"], x["n"]) for x in linhas] == [("vaga", 3), ("nota", 2)]
        assert linhas[0]["primeira_ms"] <= linhas[0]["ultima_ms"] <= linhas[1]["primeira_ms"]


def test_banco_travado_nao_derruba_nem_segura_o_ciclo(banco):
    reg = motivos.Registro(dict(db.get_config(), grava_motivos="1"))
    reg.marcar({"id": 1, "ativo": "X", "ts": TS}, "nota")
    trava = sqlite3.connect(db.DB)
    trava.execute("BEGIN IMMEDIATE")
    try:
        t = time.monotonic()
        reg.gravar()                                          # não levanta
        assert time.monotonic() - t < 3
    finally:
        trava.rollback()
        trava.close()
    assert _linhas() == []


@pytest.mark.parametrize("onde", ["_marcar", "_gravar", "_vagas", "_parar"])
def test_excecao_no_registro_nao_muda_o_ciclo(monkeypatch, onde):
    def quebra(*a, **k):
        raise RuntimeError("defeito")
    cfg = {"auto_max_posicoes": "0"} if onde == "_parar" else None
    off, _ = _rodar(monkeypatch, "0", [S("C00/USDT")], cfg=cfg)
    monkeypatch.setattr(motivos.Registro, onde, quebra)
    on, _ = _rodar(monkeypatch, "1", [S("C00/USDT")], cfg=cfg)
    assert off == on


@pytest.mark.parametrize("erro_em", ["C01/USDT", "C00/USDT"])
def test_ciclo_que_quebra_no_meio_ainda_grava(monkeypatch, erro_em):
    original = autotrader._alavancagem

    def quebra(cfg, conv, stop_dist=None, ativo=None):
        if ativo == erro_em:
            raise RuntimeError("defeito")
        return original(cfg, conv, stop_dist, ativo)
    monkeypatch.setattr(autotrader, "_alavancagem", quebra)
    estados = []
    for chave in ("0", "1"):
        with bp.Ambiente(T0, cfg=dict(BASE, grava_motivos=chave), banca=10000.0) as amb:
            amb.precos.mapa = {a: 100.0 for a in ATIVOS}
            _semear([S("C00/USDT", 90), S("C01/USDT", 80), S("C02/USDT", 40)])
            with pytest.raises(RuntimeError, match="defeito"):    # o erro continua subindo
                autotrader.auto_executar(None)
            estados.append(_estado({})[0])
            linhas = _linhas()
    assert estados[0] == estados[1]
    m = {x["ativo"]: (x["motivo"], x["parada"]) for x in linhas}
    sem = ("nao_avaliado", motivos.ERRO_NO_CICLO)
    assert m["C02/USDT"] == ("nota", None)
    assert m["C01/USDT"] == sem
    assert m["C00/USDT"] == (("abriu", None) if erro_em == "C01/USDT" else sem)


def test_escrita_lenta_nao_segura_o_ciclo(monkeypatch):
    solta = threading.Event()
    original = motivos.Registro._gravar

    def lenta(self):
        solta.wait(30)
        original(self)
    monkeypatch.setattr(motivos.Registro, "_gravar", lenta)
    monkeypatch.setattr(motivos, "LIMITE_S", 0.2)
    with bp.Ambiente(T0, cfg=dict(BASE, grava_motivos="1"), banca=10000.0) as amb:
        amb.precos.mapa = {a: 100.0 for a in ATIVOS}
        _semear([S("C00/USDT")])
        try:
            t = time.monotonic()
            res = autotrader.auto_executar(None)
            assert time.monotonic() - t < 5                   # a escrita segue presa
            assert motivos._escritor.is_alive()
            assert [a["ativo"] for a in res["abertos"]] == ["C00/USDT"]
            primeira = motivos._escritor
            _semear([S("C01/USDT")])
            autotrader.auto_executar(None)                    # descarta, não enfileira
            assert motivos._escritor is primeira
        finally:
            solta.set()
        assert [(x["ativo"], x["motivo"]) for x in _linhas()] == [("C00/USDT", "abriu")]


def test_listas_fechadas(monkeypatch):
    linhas = []
    for cfg in ({}, {"auto_max_posicoes": "0"}, {"risco_aberto_max": "0.001"}):
        linhas += _rodar(monkeypatch, "1", [S("C00/USDT"), S("C01/USDT")], cfg=cfg)[1]
    assert {x["alcance"] for x in linhas} == set(motivos.ALCANCES)
    assert {x["motivo"] for x in linhas} <= set(motivos.MOTIVOS)
    assert {x["parada"] for x in linhas} <= set(motivos.MOTIVOS) | {None, motivos.ERRO_NO_CICLO}


def test_banco_antigo_ganha_a_tabela(banco):
    with db.conectar() as c:
        c.execute("DROP TABLE candidatos")
        c.execute("DELETE FROM config WHERE chave='grava_motivos'")
    db.init_db()
    assert _linhas() == []
    assert db.get_config()["grava_motivos"] == "0"


@pytest.mark.parametrize("texto,motivo", [
    ("teto de risco aberto — x", "teto_risco"), ("teto de margem — x", "teto_margem"),
    ("teto de perda total atingido — x", "perda_total"),
    ("trava diaria ativa - limite", "trava_diaria"), ("trava diária ativa", "trava_diaria"),
    ("trava da corretora — sem reconciliação recente", "sem_reconciliacao"),
    ("trava da noite — x", "trava_noite"), ("trava da chave — x", "trava_chave"),
    ("auto-trader desligado durante o ciclo", "auto_desligado"),
    ("geometria degenerada - a 20x", "geometria"),
    ("sinal ja confirmado, pulado ou expirado", "sinal_consumido"),
    ("sinal não encontrado", "sinal_inexistente"), ("sinal sem stop — x", "sem_stop"),
    ("abaixo do mínimo da corretora — x", "abaixo_minimo_corretora"),
    ("ordem grande demais — x", "ordem_grande"),
    ("já existe posição ou ordem em X", "ativo_ocupado"),
    ("ordem recusada pela corretora — teto por ordem", "corretora_recusou"),
    ("ordem não enviada — a corretora não aceitou o stop", "stop_recusado"),
    ("ordem cancelada — a corretora recusou o stop", "stop_recusado"),
    ("ordem #3 cancelada antes do envio (panico)", "cancelada_antes_do_envio"),
    ("ordem já resolvida", "ordem_ja_resolvida"), ("ordem sem preenchimento", "sem_preenchimento"),
    ("valor de entrada e alavancagem devem ser > 0", "entrada_invalida"),
    ("alavancagem 200x fora da faixa", "entrada_invalida"),
    ("conta em corretora — `abrir()`", "caminho_do_papel"),
    ("algo novo", "recusa_nao_classificada"),
])
def test_classificacao_das_recusas(texto, motivo):
    assert motivos.de_excecao(ValueError(texto)) == motivo
    assert motivo in motivos.MOTIVOS


def test_todo_motivo_usado_esta_na_lista():
    assert all(m in motivos.MOTIVOS for _, m in motivos._RECUSAS)
    assert motivos.de_excecao(KeyError("x")) == "falha_ao_abrir"


# ---------- conta em corretora ------------------------------------------------------------

@pytest.mark.parametrize("cfg", [{}, {"exec_modo": "post_only"}, {"corretora_dry_run": "1"},
                                 {"corretora_nocional_max": "100"}])
def test_corretora_mesmas_chamadas_ligado_ou_desligado(conta, tmp_path, cfg):    # noqa: F811
    def cenario(chave, falsa):
        db.DB = str(tmp_path / f"r{chave}.db")
        db.init_db()
        for k, v in dict(cfg, corretora="demo", tp_ativo="0", grava_motivos=chave,
                         auto_trade="1", corretora_ns="abc123",
                         corretora_nocional_max=cfg.get("corretora_nocional_max", "5000")).items():
            db.set_config(k, v, "teste")
        falsa.dry_run = cfg.get("corretora_dry_run") == "1"
        execucao.usar(falsa)
        execucao._recusas.clear()
        execucao._reconciliado["mono"] = None
        execucao.reconciliar()
        semear_sinal("BTC/USDT", conviccao=90)
        semear_sinal("ETH/USDT", conviccao=30)
        res = autotrader.auto_executar(None)
        com = [(o["client_oid"], o["tipo"], o["qty"], o["status"]) for o in falsa.ordens.values()]
        abertos = [(a["ativo"], a["valor"], a["lev"], a["tipo"]) for a in res["abertos"]]
        return falsa.chamadas, com, abertos, _linhas()

    original = db.DB
    try:
        off, on = cenario("0", Falsa()), cenario("1", Falsa())
    finally:
        db.DB = original
    assert off[:3] == on[:3]
    grande = "corretora_nocional_max" in cfg                  # recusada antes de ir à corretora
    assert bool(off[2]) != grande                             # fora isso, o cenário abriu
    assert off[3] == []
    esperado = ("dry_run" if "corretora_dry_run" in cfg else
                "ordem_grande" if grande else "abriu")
    assert {x["ativo"]: x["motivo"] for x in on[3]} == {"BTC/USDT": esperado, "ETH/USDT": "nota"}


def test_alem_do_lote_lido(monkeypatch):
    sinais = [S("C00/USDT", conv=10) for _ in range(83)]
    _, linhas = _iguais(monkeypatch, sinais)
    por_motivo = [x["motivo"] for x in linhas]
    assert (por_motivo.count("nota"), por_motivo.count("fora_do_lote")) == (80, 3)
