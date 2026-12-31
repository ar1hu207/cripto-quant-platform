# -*- coding: utf-8 -*-
"""[PQ-1] Parada de queda (`parada.py`): fecha tudo, desliga o robô e nada religa sozinho.

Papel com queda forçada (o critério do portão de entrada) e a conta em corretora contra a
corretora falsa da suíte do [LIVE-3]."""
import pytest

import autotrader
import db
import execucao
import parada
import simulador
from tests.conftest import semear_equity, semear_posicao, semear_sinal
from tests.test_live_execucao import Falsa, conta, _abrir, _trades   # noqa: F401 (fixture)


@pytest.fixture(autouse=True)
def _zera():
    parada._seguidas["n"] = 0
    parada._aviso_falha["mono"] = None


@pytest.fixture
def avisos(monkeypatch):
    v = []
    monkeypatch.setattr(parada.alertas, "enviar", v.append)
    return v


@pytest.fixture
def cli(banco, sem_rede):
    from fastapi.testclient import TestClient
    import api
    return TestClient(api.app, client=("127.0.0.1", 5555))


def _liga(limite="0.4", desde=""):
    db.set_configs({"parada_queda": limite, "parada_queda_desde": desde, "auto_trade": "1"}, "teste")


def _banca(v):
    with db.conectar() as c:
        c.execute("UPDATE banca SET atual=? WHERE id=1", (v,))


def _abertas():
    return db.listar("posicoes", -1, "WHERE status='aberta'")


def _dispara():
    """Conta de 1000 que foi a 2000 e está em 1190: 40,5% abaixo do pico."""
    _liga()
    semear_equity("2026-12-01 10:00:00", 2000.0)
    _banca(1190.0)
    assert parada.verificar() is None
    return parada.verificar()


def test_nasce_desligada_e_desligada_nao_grava_nada(banco):
    assert db.CONFIG_PADRAO["parada_queda"] == "0"
    semear_equity("2026-12-01 10:00:00", 9000.0)
    semear_posicao()
    for _ in range(3):
        assert parada.verificar() is None
    assert len(_abertas()) == 1 and parada.estado() is None
    with db.conectar() as c:
        assert c.execute("SELECT COUNT(*) FROM parada_pico").fetchone()[0] == 0


def test_papel_queda_forcada_fecha_tudo_e_desliga(banco, sem_rede, avisos):
    semear_posicao("BTC/USDT")
    semear_posicao("ETH/USDT", direcao="SHORT", stop=105.0)
    with db.conectar() as c:
        c.execute("INSERT INTO ordens(ativo,direcao,preco_limite,valor_reais,alavancagem,stop,status) "
                  "VALUES('SOL/USDT','LONG',99,50,2,95,'pendente')")
    assert _dispara() == "disparou"
    cfg = db.get_config()
    assert not _abertas() and cfg["auto_trade"] == "0"
    assert {t["motivo_saida"] for t in _trades()} == {"parada-queda"} and len(_trades()) == 2
    assert db.listar("ordens", 1)[0]["status"] == "cancelada"
    assert parada.marca(cfg)["fase"] == "fechada"
    assert len(avisos) >= 2 and "PARADA DE QUEDA" in avisos[0]


def test_o_resultado_aberto_conta_na_queda(banco, sem_rede):
    _liga()
    semear_posicao(valor_reais=600.0, pnl=-400.0)
    assert parada.verificar() is None                    # pico = 600: a curva começa aqui
    semear_equity("2026-12-01 10:00:00", 1000.0)         # o topo estava na curva
    assert parada.verificar() is None and parada.verificar() == "disparou"


def test_uma_leitura_isolada_nao_dispara(banco, sem_rede):
    _liga()
    semear_equity("2026-12-01 10:00:00", 1000.0)
    semear_posicao()
    for v in (500.0, 1000.0, 500.0, 1000.0):
        _banca(v)
        assert parada.verificar() is None
    assert len(_abertas()) == 1 and db.get_config()["auto_trade"] == "1"


def test_logo_acima_do_limite_nao_dispara(banco, sem_rede):
    _liga()
    semear_equity("2026-12-01 10:00:00", 1000.0)
    _banca(600.01)
    assert [parada.verificar() for _ in range(4)] == [None] * 4
    _banca(600.0)
    assert [parada.verificar() for _ in range(2)] == [None, "disparou"]


def test_o_pico_sobrevive_a_poda_da_curva(banco, sem_rede):
    _liga()
    semear_equity("2026-12-01 10:00:00", 2000.0)
    parada.verificar()
    with db.conectar() as c:
        c.execute("DELETE FROM equity")
    assert parada.estado()["pico"] == 2000.0


def test_o_pico_so_conta_da_data_em_diante(banco, sem_rede):
    assert db.CONFIG_PADRAO["parada_queda_desde"] == "2026-12-31"        # decisão do dono
    _liga(desde="2026-12-31")
    semear_equity("2026-12-16 13:34:59", 2347.0)                         # o topo de dezembro
    semear_equity("2026-12-31 07:37:16", 1200.0)
    assert [parada.verificar() for _ in range(3)] == [None] * 3
    assert parada.estado()["pico"] == 1200.0
    db.set_config("parada_queda_desde", "", "teste")                     # a curva toda
    assert parada.estado()["pico"] == 2347.0
    assert [parada.verificar() for _ in range(2)] == [None, "disparou"]


def test_nada_religa_sozinho(banco, sem_rede):
    assert _dispara() == "disparou"
    _banca(5000.0)                                       # recuperou muito acima do pico
    for _ in range(4):
        parada.verificar()
    db.init_db()                                         # reinício do serviço
    assert parada.marca(db.get_config()) and db.get_config()["auto_trade"] == "0"
    # nem com o auto_trade ligado por fora do catálogo, nem à mão, nem post-only
    db.set_config("auto_trade", "1", "teste")
    db.set_config("tendencia_filtro", "off", "teste")
    semear_sinal()
    assert not autotrader.auto_executar([])["abertos"]
    with pytest.raises(ValueError, match="parada de queda"):
        simulador.abrir(semear_sinal(ativo="ETH/USDT"), 50.0, 2)
    with pytest.raises(ValueError, match="parada de queda"):
        simulador.colocar_ordem(semear_sinal(ativo="SOL/USDT"), 50.0, 2)
    assert not _abertas()
    assert all(s["status"] == "novo" for s in db.listar("sinais", 10))   # recusa não consome


def test_pelo_painel_nao_solta(cli):
    assert _dispara() == "disparou"
    antes = parada.marca(db.get_config())
    for rota, corpo in (("/auto", {"auto_trade": 1}), ("/config", {"auto_trade": 1}),
                        ("/config", {"parada_queda": 0}), ("/config", {"parada_queda": 0.9}),
                        ("/config", {"parada_queda_desde": "2027-01-01"}),
                        ("/config", {"parada_queda_em": ""})):
        assert cli.post(rota, json=corpo).status_code == 422, (rota, corpo)
    assert cli.post("/reset", json={"confirmar": "RESET"}).status_code == 409
    assert parada.marca(db.get_config()) == antes and db.get_config()["auto_trade"] == "0"
    assert cli.post("/config", json={"risco_por_trade": 0.005}).status_code == 200   # o resto segue
    assert cli.get("/status").json()["parada_queda"]["parada"]["fase"] == "fechada"


def test_so_o_comando_no_servidor_solta_e_nao_religa(banco, sem_rede, capsys):
    assert execucao._cli(["parada", "LIBERAR"]) == 1     # nada a liberar
    assert _dispara() == "disparou"
    assert execucao._cli(["config", "auto_trade=1"]) == 1   # antes de liberar, nem no servidor
    assert execucao._cli(["parada"]) == 0
    assert "fechada" in capsys.readouterr().out
    assert execucao._cli(["parada", "LIBERAR"]) == 0
    assert db.get_config()["parada_queda_em"] == "" and db.get_config()["auto_trade"] == "0"
    # o pico recomeçou: a curva velha (2000) não dispara de novo
    assert parada.estado()["pico"] == 1190.0
    assert [parada.verificar() for _ in range(3)] == [None] * 3
    assert execucao._cli(["config", "auto_trade=1"]) == 0
    simulador.abrir(semear_sinal(), 50.0, 2)
    assert len(_abertas()) == 1


def test_a_que_falha_nao_segura_as_outras_e_o_proximo_ciclo_termina(banco, sem_rede, monkeypatch, avisos):
    ruim, bom = semear_posicao("BTC/USDT"), semear_posicao("ETH/USDT")
    real = simulador.fechar

    def falha(pid, motivo, preco_saida=None):
        if pid == ruim:
            raise ConnectionError("sem preço")
        return real(pid, motivo, preco_saida)
    monkeypatch.setattr(simulador, "fechar", falha)
    _dispara()
    assert [p["id"] for p in _abertas()] == [ruim]
    assert parada.marca(db.get_config())["fase"] == "fechando"
    with pytest.raises(ValueError, match="fechando"):
        parada.liberar()
    n = len(avisos)
    parada.verificar()
    assert len(avisos) == n                              # não repete o aviso a cada 15 s
    monkeypatch.setattr(simulador, "fechar", real)
    parada.verificar()
    assert not _abertas() and parada.marca(db.get_config())["fase"] == "fechada"


def test_aviso_que_falha_nao_impede_o_fechamento(banco, sem_rede, monkeypatch):
    def cai(*a, **k):
        raise RuntimeError("telegram fora")
    monkeypatch.setattr(parada.alertas, "enviar", cai)
    monkeypatch.setattr(parada.push, "avisar", cai)
    semear_posicao()
    monkeypatch.setattr(simulador.alertas, "enviar", lambda m: None)
    monkeypatch.setattr(simulador.push, "avisar", lambda *a, **k: None)
    # `simulador` e `parada` usam o MESMO módulo de aviso: aqui só a parada enxerga a falha
    monkeypatch.setattr(parada, "alertas", type("A", (), {"enviar": staticmethod(cai)}))
    monkeypatch.setattr(parada, "push", type("P", (), {"avisar": staticmethod(cai)}))
    assert _dispara() == "disparou" and not _abertas()


def test_marca_ilegivel_mantem_parada(banco):
    db.set_config("parada_queda_em", "lixo", "teste")
    assert parada.marca(db.get_config())["fase"] == "fechando"


def test_reset_sem_parada_apaga_o_pico(cli):
    _liga()
    semear_equity("2026-12-01 10:00:00", 1500.0)
    parada.verificar()
    assert cli.post("/reset", json={"confirmar": "RESET"}).status_code == 200
    assert parada.estado()["pico"] == 1000.0


# ---------------------------------------------------------------- a conta em corretora

def test_corretora_fecha_la_cancela_ordens_e_bate_o_watchdog(conta):   # noqa: F811
    _abrir(conta)
    db.set_config("exec_modo", "post_only", "teste")
    simulador.executar(semear_sinal(ativo="ETH/USDT"), 50.0, 2)
    _liga()
    semear_equity("2026-12-01 10:00:00", 2000.0)
    batidas = []
    parada.verificar()
    assert parada.verificar(batida=lambda: batidas.append(1)) == "disparou"
    assert not conta.pos and not conta.abertas() and batidas
    assert _trades()[0]["motivo_saida"] == "parada-queda"
    assert parada.marca(db.get_config())["fase"] == "fechada"
    with pytest.raises(ValueError, match="parada de queda"):
        simulador.executar(semear_sinal(ativo="SOL/USDT"), 50.0, 2)
    assert not conta.pos and not conta.abertas()


def test_corretora_fora_do_ar_tenta_de_novo_e_o_stop_fica(conta):     # noqa: F811
    _abrir(conta)
    _liga()
    semear_equity("2026-12-01 10:00:00", 2000.0)
    conta.falhar["fechar_mercado"] = execucao.C.ErroCorretora("binance fora")
    parada.verificar()
    parada.verificar()
    assert conta.pos and conta.abertas("STOP_MARKET")
    assert parada.marca(db.get_config())["fase"] == "fechando"
    assert db.get_config()["auto_trade"] == "0"
    conta.falhar.clear()
    parada.verificar()
    assert not conta.pos and parada.marca(db.get_config())["fase"] == "fechada"


def test_na_conta_do_dinheiro_o_painel_so_aperta(cli, monkeypatch):
    monkeypatch.setattr(execucao, "habilitada", lambda: True)
    assert cli.post("/config", json={"parada_queda": 0.4}).status_code == 200    # ligar aperta
    assert cli.post("/config", json={"parada_queda": 0.3}).status_code == 200
    assert cli.post("/config", json={"parada_queda": 0.5}).status_code == 422
    assert cli.post("/config", json={"parada_queda": 0}).status_code == 422      # 0 = sem parada
    assert cli.post("/config", json={"parada_queda_desde": "2027-06-01"}).status_code == 422
    assert float(db.get_config()["parada_queda"]) == 0.3


def test_o_worker_roda_a_parada_depois_da_marcacao_e_antes_do_robo():
    import inspect
    import api
    s = inspect.getsource(api.worker)
    assert s.index("simulador.atualizar()") < s.index("parada.verificar(") < s.index("autotrader.auto_executar(")
