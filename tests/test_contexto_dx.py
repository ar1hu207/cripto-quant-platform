# -*- coding: utf-8 -*-
"""[G5] Contexto do sinal do decisor de exaustão (`contexto_dx.py`): parede, DVOL, idade e amplitude
do d1.

O que estes testes travam: desligada, as colunas saem NULL como antes; ligada, parede e DVOL saem
iguais às funções do sinal de tendência, só com o que está em cache (sem uma requisição sequer); sem cache
válido fica NULL; falha na conta não custa o sinal; e ligar a chave não muda o que abre nem o que
fecha, mesmo com o veto do DVOL armado.
"""
import time

import pytest

import alvos
import autotrader
import contexto_dx
import db
import dvol
import exaustao
import liquidacoes
import signal_engine
import simulador
import tendencia
import virada
from pesquisa import backtest_portfolio as bp

H4 = 4 * 3600 * 1000
ATIVO = "SOL/USDT"
SINAL = dict(ativo=ATIVO, tf="30m", tipo="exaustao", direcao="SHORT", conviccao=70,
             motivos="repique saturado", preco=100.0, stop_sugerido=103.0, adx=None, n_fatores=None,
             vela_ms=1_800_000, status="novo", rejeicao=None, dx='{"rsi": 20}')


@pytest.fixture(autouse=True)
def _cache_limpo():
    def limpar():
        signal_engine._velas_cache.clear()
        tendencia._cache.clear()
        contexto_dx._amp = None
    limpar()
    yield
    limpar()


def _raw4(agora_ms, n=320):
    """Velas de 4h com um suporte intacto abaixo de 100."""
    ini = (int(agora_ms // H4) - n + 1) * H4
    return [[ini + k * H4, 101.0, 102.0, 95.0 if k == n - 40 else 100.5, 101.0, 1.0]
            for k in range(n)]


def _aquecer(pct=0.97):
    agora = time.time() * 1000
    raw = _raw4(agora)
    signal_engine._velas_cache[(ATIVO, "4h")] = {"raw": raw, "ate_ms": raw[-1][0] + H4}
    dvol._cache["btc"] = (int(agora // dvol.DIA_MS), {"dvol": 60.0, "pct": pct})
    return raw


def _diarios(closes):
    """Velas diárias cruas cujo último fechamento é o de ontem."""
    hoje = int(time.time() * 1000 // virada.DIA_MS)
    return [[(hoje - len(closes) + i) * virada.DIA_MS, c, c + 1, c - 1, c, 1.0]
            for i, c in enumerate(closes)]


def _aquecer_d1(moedas, closes):
    dia = int(time.time() * 1000 // virada.DIA_MS)
    for a in moedas:
        tendencia._cache[a] = (dia, {"d1": -1, "d2": -1}, {"rsi": None, "ret7": None, "ret1": None},
                               _diarios(closes))


def _sem_rede(monkeypatch):
    """Devolve a lista do que tentou ir à rede."""
    foi = []

    class _Ex:
        def fetch_ohlcv(self, *a, **k):
            foi.append(a)
            raise ConnectionError("sem rede")

    monkeypatch.setattr(signal_engine, "ex", _Ex())
    monkeypatch.setattr(dvol, "_baixar", lambda agora: foi.append("dvol") or [])
    return foi


def _varrer(monkeypatch, ligada):
    db.set_config("ativos", ATIVO)
    db.set_config("timeframes", "30m")
    db.set_config("dx_ativo", "1")
    if ligada:
        db.set_config("grava_contexto_dx", "1")
    monkeypatch.setattr(signal_engine, "analisa", lambda a, tf: [])
    monkeypatch.setattr(signal_engine, "marcar_desfechos", lambda *a, **k: None)
    monkeypatch.setattr(liquidacoes, "iniciar", lambda ativos: None)
    monkeypatch.setattr(exaustao, "analisa", lambda a, tf: dict(SINAL))
    monkeypatch.setattr(exaustao, "pre_carregar", lambda ativos, tfs: None)
    signal_engine.scan()
    with db.conectar() as c:
        return [dict(r) for r in c.execute("SELECT status, dx, parede_4h, dvol_pct, d1_idade, "
                                           "d1_idade_piso, d1_amp_z, d1_amp_lado, d1_amp_n FROM sinais")]


VAZIO = dict(parede_4h=None, dvol_pct=None, d1_idade=None, d1_idade_piso=None, d1_amp_z=None,
             d1_amp_lado=None, d1_amp_n=None)


def test_nasce_desligada_e_as_colunas_ficam_vazias_como_antes(banco, monkeypatch):
    import api
    assert db.CONFIG_PADRAO["grava_contexto_dx"] == "0"
    assert api.CONFIG_CATALOGO["grava_contexto_dx"] == ("bool",)
    assert "DESLIGADA" in api.CONFIG_RACIONAL["grava_contexto_dx"]
    _aquecer()
    _aquecer_d1([ATIVO], [200 - i for i in range(200)])
    assert _varrer(monkeypatch, False) == [dict(VAZIO, status="novo", dx='{"rsi": 20}')]


def test_ligada_grava_a_mesma_conta_da_tendencia_sem_rede(banco, monkeypatch):
    raw = _aquecer()
    foi = _sem_rede(monkeypatch)
    esperada = alvos.parede_r(raw[-310:], "SHORT", 100.0, 103.0, time.time() * 1000)
    assert esperada is not None and esperada != alvos.PAREDE_NENHUM
    l = _varrer(monkeypatch, True)[0]
    assert (l["parede_4h"], l["dvol_pct"]) == (esperada, 0.97)
    assert foi == []
    # e o sinal de tendência, pelo caminho dele, dá o mesmo número
    s = dict(SINAL, tipo="tendencia")
    signal_engine._anotar_parede(s, ATIVO)
    signal_engine._anotar_dvol(s)
    assert (s["parede_4h"], s["dvol_pct"]) == (esperada, 0.97)


@pytest.mark.parametrize("caso", ["frio", "vencido", "curto"])
def test_sem_cache_valido_fica_null_e_nao_vai_a_rede(banco, monkeypatch, caso):
    foi = _sem_rede(monkeypatch)
    agora = time.time() * 1000
    if caso != "frio":
        raw = _raw4(agora)
        ate = agora - 1 if caso == "vencido" else raw[-1][0] + H4
        signal_engine._velas_cache[(ATIVO, "4h")] = {"raw": raw if caso == "vencido" else raw[-100:],
                                                     "ate_ms": ate}
        dvol._cache["btc"] = (int(agora // dvol.DIA_MS) - 1, {"dvol": 60.0, "pct": 0.5})   # de ontem
    l = _varrer(monkeypatch, True)[0]
    assert l == dict(VAZIO, status="novo", dx='{"rsi": 20}')
    assert foi == []


def test_falha_na_conta_nao_custa_o_sinal(banco, monkeypatch):
    _aquecer()

    def quebra(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(alvos, "parede_r", quebra)
    monkeypatch.setattr(dvol, "em_cache", quebra)
    monkeypatch.setattr(virada, "lado_d1", quebra)
    monkeypatch.setattr(virada, "amplitude_de", quebra)
    _aquecer_d1([ATIVO], [200 - i for i in range(200)])
    assert _varrer(monkeypatch, True) == [dict(VAZIO, status="novo", dx='{"rsi": 20}')]


def test_idade_exata_piso_neutro_e_aquecimento():
    agora = time.time() * 1000
    # alta longa e depois queda: o d1 virou venda no meio da janela, e a idade é exata
    closes = [100 + i for i in range(120)] + [219 - 3 * i for i in range(1, 61)]
    s = virada.lado_d1(closes)
    n = next(k for k in range(1, len(s)) if s[-1 - k] != -1)
    assert s[-1] == -1 and contexto_dx.idade_d1(_diarios(closes), agora) == (n, 0)
    # queda do começo ao fim: a sequência bate no primeiro dia definido, é piso
    queda = [500 - i for i in range(200)]
    assert contexto_dx.idade_d1(_diarios(queda), agora) == (200 - virada.MIN_VELAS + 1, 1)
    # sem lado hoje, e sem aquecimento
    assert contexto_dx.idade_d1(_diarios([100.0] * 200), agora) == (None, None)
    assert contexto_dx.idade_d1(_diarios(queda[:40]), agora) == (None, None)


def test_amplitude_so_do_cache_com_o_n_e_refeita_quando_o_cache_cresce(banco, monkeypatch):
    moedas = [f"M{i}/USDT" for i in range(10)]
    agora = time.time() * 1000
    queda = [500 - i for i in range(200)]
    assert contexto_dx.amplitude(moedas, agora) is None
    _aquecer_d1(moedas[:3], queda)
    assert contexto_dx.amplitude(moedas, agora) == {"z": None, "lado": None, "n": 3}
    _aquecer_d1(moedas, queda)                                    # o cache completou depois
    u = contexto_dx.amplitude(moedas, agora)
    assert u == virada.amplitude_de({a: _diarios(queda) for a in moedas}, agora)
    assert u["n"] == 10 and u["z"] == 0.0


def test_ligada_grava_idade_e_amplitude_no_sinal(banco, monkeypatch):
    foi = _sem_rede(monkeypatch)
    _aquecer_d1([ATIVO], [500 - i for i in range(200)])
    l = _varrer(monkeypatch, True)[0]
    assert (l["d1_idade"], l["d1_idade_piso"]) == (151, 1)
    assert (l["d1_amp_z"], l["d1_amp_lado"], l["d1_amp_n"]) == (None, None, 1)
    assert foi == []


def test_o_painel_nao_recebe_coluna_vazia(banco):
    import api
    with db.conectar() as c:
        c.execute("INSERT INTO sinais(ts,ativo,status) VALUES('2026-01-01 00:00:00','A','novo')")
        c.execute("INSERT INTO sinais(ts,ativo,status,d1_idade) VALUES('2026-01-01 00:00:00','B','novo',7)")
    b, a = api.pendentes()
    assert not set(a) & api._COLUNAS_G5 and b["d1_idade"] == 7


def _abre_e_fecha(monkeypatch, ligada):
    """Varre, deixa o auto-trader abrir com o veto do DVOL armado, leva o preço ao stop e marca."""
    cfg = {"risco_por_trade": "0.01", "auto_trade": "1", "auto_dvol_corte": "0.5",
           "ativos": ATIVO, "timeframes": "30m", "dx_ativo": "1",
           "grava_contexto_dx": "1" if ligada else "0"}
    with bp.Ambiente("2026-03-01 08:00:30", cfg=cfg, banca=10000.0) as amb:
        amb.precos.mapa = {ATIVO: 100.0}
        _aquecer()
        _aquecer_d1([ATIVO], [500 - i for i in range(200)])
        with monkeypatch.context() as m:
            m.setattr(liquidacoes, "iniciar", lambda ativos: None)
            m.setattr(exaustao, "analisa", lambda a, tf: dict(SINAL))
            m.setattr(exaustao, "pre_carregar", lambda ativos, tfs: None)
            signal_engine._varrer_exaustao(db.get_config(), [ATIVO], ["30m"],
                                           "2026-03-01 08:00:00")
        res = autotrader.auto_executar(None)
        abertos = [(a["ativo"], a["direcao"], a["valor"], a["lev"]) for a in res["abertos"]]
        amb.precos.mapa = {ATIVO: 110.0}
        simulador.atualizar()
        with db.conectar() as c:
            pct, idade = tuple(c.execute("SELECT dvol_pct, d1_idade FROM sinais").fetchone())
            trades = [tuple(r) for r in c.execute(
                "SELECT ativo,direcao,motivo_saida,valor_reais,pnl_reais FROM trades")]
    return (pct, idade), abertos, trades


def test_ligar_a_chave_nao_muda_o_que_abre_nem_o_que_fecha(banco, monkeypatch):
    p0, ab0, tr0 = _abre_e_fecha(monkeypatch, False)
    p1, ab1, tr1 = _abre_e_fecha(monkeypatch, True)
    assert p0 == (None, None) and p1 == (0.97, 151)          # o DVOL está acima do corte armado
    assert ab0 == ab1 and len(ab0) == 1
    assert tr0 == tr1 and len(tr0) == 1
