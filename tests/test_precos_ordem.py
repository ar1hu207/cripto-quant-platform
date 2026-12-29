"""[G4] Os preços na ordem. O que se prova: desligada não grava nada; ligada não muda decisão
nenhuma; ligada grava só o que o processo já tinha, com a idade, sem pedido novo de rede; o
gatilho vai para o negócio da condicional que disparou e para nenhum outro."""
import pytest

import corretora as C
import db
import execucao
import mercado
import precos_ordem
import simulador
from tests.conftest import semear_sinal
from tests.test_live_execucao import Falsa, _abrir, _com_plano, _ordens, _pos, _trades, conta  # noqa: F401

PX = precos_ordem.COLUNAS.split(",")


@pytest.fixture(autouse=True)
def _memoria_limpa():
    precos_ordem._spot.clear()
    precos_ordem._mark.clear()
    yield
    precos_ordem._spot.clear()
    precos_ordem._mark.clear()


class _Spot:
    """O ccxt do spot: só o `fetch_ticker`. Conta os pedidos."""
    def __init__(self):
        self.pedidos = 0

    def fetch_ticker(self, ativo):
        self.pedidos += 1
        return {"last": 100.0, "bid": 99.9, "ask": 100.1}


@pytest.fixture
def papel(banco, monkeypatch):
    original = simulador._preco_ao_vivo_original
    spot = _Spot()
    monkeypatch.setattr(simulador, "ex", spot)
    monkeypatch.setattr(simulador, "preco_ao_vivo", original)
    db.set_config("exec_modo", "post_only")
    return spot


def _linhas(sql):
    with db.conectar() as c:
        return [dict(r) for r in c.execute(sql)]


def _roda(spot):
    """Coloca, enche e fecha. Devolve o que a decisão produziu, sem horas nem preços observados."""
    sid = semear_sinal()
    tipo, oid = simulador.executar(sid, 50.0, 2)
    ordem = _linhas("SELECT * FROM ordens")[0]
    spot.fetch_ticker = lambda a: {"last": 99.0, "bid": 98.9, "ask": 99.1}
    simulador.processar_ordens()
    pos = _linhas("SELECT * FROM posicoes")[0]
    simulador.fechar(pos["id"], "manual")
    trade = _linhas("SELECT * FROM trades")[0]
    fora = {"criada_em", "expira_em", "resolvida_em", "aberto_em", "fechado_em", *PX}
    limpa = lambda d: {k: v for k, v in d.items() if k not in fora}
    return tipo, limpa(ordem), limpa(pos), limpa(trade), db.get_banca()["atual"]


def test_desligada_por_padrao_e_colunas_vazias(papel):
    assert db.get_config()["grava_precos_ordem"] == "0"
    _roda(papel)
    assert [_ordens()[0][c] for c in PX] == [None] * 6


def test_ligada_e_desligada_fazem_o_mesmo_trade(banco, sem_rede, monkeypatch, tmp_path):
    saidas = []
    original = simulador._preco_ao_vivo_original
    for chave in ("0", "1"):
        db.DB = str(tmp_path / f"{chave}.db")
        db.init_db()
        db.set_config("exec_modo", "post_only")
        db.set_config("grava_precos_ordem", chave)
        spot = _Spot()
        monkeypatch.setattr(simulador, "ex", spot)
        monkeypatch.setattr(simulador, "preco_ao_vivo", original)
        saidas.append((_roda(spot), spot.pedidos))
    assert saidas[0] == saidas[1]                      # inclusive o número de pedidos à rede


def test_ligada_grava_o_ticker_que_ja_veio_e_o_mark_visto(papel):
    db.set_config("grava_precos_ordem", "1")
    precos_ordem.viu_marks({"BTC/USDT:USDT": 100.05})
    simulador.executar(semear_sinal(), 50.0, 2)
    o = _ordens()[0]
    assert (o["px_ultimo"], o["px_bid"], o["px_ask"]) == (100.0, 99.9, 100.1)
    assert o["px_mark"] == 100.05
    assert 0 <= o["px_idade_ms"] < 5000 and 0 <= o["px_mark_idade_ms"] < 5000
    assert papel.pedidos == 1                          # o mesmo que já dava o preço da ordem


def test_o_que_nao_foi_visto_fica_vazio(banco, sem_rede):
    db.set_config("exec_modo", "post_only")
    db.set_config("grava_precos_ordem", "1")
    simulador.executar(semear_sinal(), 50.0, 2)
    assert [_ordens()[0][c] for c in PX] == [None] * 6


def test_dado_ruim_na_memoria_nao_impede_a_ordem(banco, sem_rede):
    db.set_config("exec_modo", "post_only")
    db.set_config("grava_precos_ordem", "1")
    precos_ordem._spot["BTC/USDT"] = "lixo"
    tipo, _ = simulador.executar(semear_sinal(), 50.0, 2)
    assert tipo == "ordem" and _ordens()[0]["px_ultimo"] is None
    precos_ordem.viu("BTC/USDT", "x", None, 0)
    precos_ordem.viu_marks(None)


def test_o_lote_o_livro_e_o_funding_alimentam_a_memoria(monkeypatch):
    monkeypatch.setattr(mercado, "par_listado", lambda a: True)
    monkeypatch.setattr(mercado.ex_spot, "fetch_tickers",
                        lambda a: {"BTC/USDT": {"last": 1.0, "bid": 0.9, "ask": 1.1}})
    mercado._buscar_tickers(["BTC/USDT"])
    assert precos_ordem._spot["BTC/USDT"][1:] == (1.0, 0.9, 1.1)

    monkeypatch.setattr(mercado.ex_spot, "fetch_order_book",
                        lambda a, n: {"bids": [[2.0, 1]], "asks": [[2.2, 1]]})
    monkeypatch.setattr(mercado.ex_spot, "fetch_trades",
                        lambda a, limit: [{"price": 2.1, "amount": 1, "side": "buy"}])
    mercado.book("BTC/USDT")
    assert precos_ordem._spot["BTC/USDT"][1:] == (2.1, 2.0, 2.2)

    monkeypatch.setattr(mercado.ex_fut, "fetch_funding_rate",
                        lambda a: {"fundingRate": 0.0001, "markPrice": 2.15})
    mercado.funding("BTC/USDT")
    assert precos_ordem._mark["BTC/USDT"][1] == 2.15


def test_um_ticker_vazio_nao_derruba_o_lote(monkeypatch):
    """Como na `main`: o par que veio `None` fica ausente, e os outros seguem."""
    monkeypatch.setattr(mercado, "_tcache", {})
    monkeypatch.setattr(mercado, "par_listado", lambda a: True)
    monkeypatch.setattr(mercado.ex_spot, "fetch_tickers",
                        lambda a: {"BTC/USDT": {"last": 1.0}, "ETH/USDT": None, "SOL/USDT": {"last": 3.0}})
    assert mercado.precos(["BTC/USDT", "ETH/USDT", "SOL/USDT"]) == {"BTC/USDT": 1.0, "SOL/USDT": 3.0}
    assert set(precos_ordem._spot) == {"BTC/USDT", "SOL/USDT"}


def test_banco_antigo_ganha_as_colunas(banco):
    with db.conectar() as c:
        for col in PX:
            c.execute(f"ALTER TABLE ordens DROP COLUMN {col}")
        c.execute("ALTER TABLE fills DROP COLUMN gatilho")
    db.init_db()
    with db.conectar() as c:
        assert set(PX) <= {r["name"] for r in c.execute("PRAGMA table_info(ordens)")}
        assert "gatilho" in {r["name"] for r in c.execute("PRAGMA table_info(fills)")}


# ------------------------------------------------------------------------------ em corretora

class Filha(Falsa):
    """A corretora falsa, informando na condicional o id da ordem que ela gerou, como a Binance."""
    def disparar(self, ordem_id, preco=None):
        antes = self.seq
        super().disparar(ordem_id, preco)
        self.ordens[ordem_id]["ordem_filha"] = str(1000 + antes + 1)


@pytest.fixture
def com_filha(conta):
    conta.__class__ = Filha
    return conta


def _fills():
    return _linhas("SELECT * FROM fills ORDER BY ts, id")


def test_na_corretora_a_ordem_guarda_o_mark_sem_pedido_novo(conta):
    db.set_config("grava_precos_ordem", "1")
    precos_ordem.viu("BTC/USDT", 100.0, 99.9, 100.1)
    antes = conta.chamadas.count("marks")
    _abrir(conta)
    o = _ordens()[0]
    assert o["px_mark"] == 100.0 and o["px_bid"] == 99.9
    assert conta.chamadas.count("marks") == antes + 1          # o que o `executar` já fazia


@pytest.mark.parametrize("chave,esperado", [("1", 95.0), ("0", None)])
def test_stop_disparado_grava_o_gatilho_junto_do_fill(com_filha, chave, esperado):
    db.set_config("grava_precos_ordem", chave)
    pid, _ = _abrir(com_filha)
    com_filha.disparar(_pos(pid)["stop_ext_id"], 94.5)
    execucao.reconciliar()
    entrada, saida = _fills()
    assert (entrada["papel"], entrada["gatilho"]) == ("entrada", None)
    assert (saida["preco"], saida["gatilho"]) == (94.5, esperado)
    t = _trades()[0]                                   # o mesmo trade com a chave ligada ou não
    assert t["motivo_saida"] == "stop-gap"
    assert t["pnl_reais"] == pytest.approx(-5.5 - 100 * Falsa.TAKER - 94.5 * Falsa.TAKER)


def test_tp_e_stop_cada_negocio_com_o_seu_gatilho(com_filha):
    db.set_config("grava_precos_ordem", "1")
    pid, _ = _abrir(com_filha)
    _com_plano(pid, [(110.0, 2.0, 0.5), (120.0, 4.0, 0.5)])
    simulador.atualizar()
    tp1 = min(com_filha.abertas("TAKE_PROFIT_MARKET"), key=lambda o: o["gatilho"])
    com_filha.disparar(tp1["id"], 110.2)
    com_filha.disparar(_pos(pid)["stop_ext_id"], 94.5)
    execucao.reconciliar()
    saidas = [(f["preco"], f["gatilho"]) for f in _fills() if f["papel"] == "saida"]
    assert sorted(saidas) == [(94.5, 95.0), (110.2, 110.0)]


def test_sem_o_id_da_filha_o_gatilho_fica_vazio(conta):
    db.set_config("grava_precos_ordem", "1")
    pid, _ = _abrir(conta)
    conta.disparar(_pos(pid)["stop_ext_id"], 94.5)
    execucao.reconciliar()
    assert [f["gatilho"] for f in _fills()] == [None, None]
    assert _pos(pid)["status"] == "fechada"


def test_a_ordem_condicional_traz_o_id_da_filha():
    cru = {"info": {"algoId": 1, "algoStatus": "TRIGGERED", "actualOrderId": "77"}}
    assert C.normalizar_ordem(cru)["ordem_filha"] == "77"
    assert C.normalizar_ordem({"info": {"algoId": 1, "actualOrderId": ""}})["ordem_filha"] is None
