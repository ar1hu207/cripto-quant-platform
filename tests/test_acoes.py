# -*- coding: utf-8 -*-
"""[G6] `grava_acoes`: grava o que o dono fez à mão, e NÃO muda ação nenhuma."""
import os
import re
import sqlite3
import threading
import time

import pytest
from fastapi.testclient import TestClient

import acoes
import api
import autotrader
import db
import execucao
import gravacao
import simulador
from tests.conftest import semear_sinal
from tests.test_live_execucao import conta, Falsa                       # noqa: F401

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _cli():
    return TestClient(api.app, client=("127.0.0.1", 50000))


def _linhas():
    assert gravacao.esperar()
    if not os.path.exists(gravacao.caminho()):
        return []
    con = sqlite3.connect(gravacao.caminho())
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute("SELECT * FROM acoes_manuais ORDER BY id")]
    finally:
        con.close()


def _ligar():
    db.set_config("grava_acoes", "1", "teste")


def _post(cli, caminho, corpo=None):
    r = cli.post(caminho, json={} if corpo is None else corpo)
    return r.status_code, r.json()


def _roteiro(cli, motivo="?motivo=realizar_lucro"):
    """Todas as ações manuais, na ordem, e o que cada uma respondeu."""
    a, b, c = (semear_sinal(x) for x in ("BTC/USDT", "ETH/USDT", "SOL/USDT"))
    resp = [_post(cli, "/confirmar" + motivo, {"sinal_id": a, "valor_reais": 50, "alavancagem": 2}),
            _post(cli, "/confirmar", {"sinal_id": c, "valor_reais": 50, "alavancagem": 2}),
            _post(cli, "/pular?motivo=discordo_sinal", {"id": b}),
            _post(cli, "/pular", {"id": b}),                              # já saiu da fila
            _post(cli, "/stop-entrada", {"id": 1}),                       # sem lucro: recusa
            _post(cli, "/fechar" + motivo, {"id": 1}),
            _post(cli, "/fechar", {"id": 1}),                             # já fechada
            _post(cli, "/auto", {"auto_trade": "1"}),
            _post(cli, "/auto", {"auto_conviccao_min": "70"}),            # não é ligar/desligar
            _post(cli, "/config", {"auto_trade": "0"}),
            _post(cli, "/panico?motivo=mercado_virou"),
            _post(cli, "/reset", {"confirmar": "nao"}),                   # 400
            _post(cli, "/reset", {"confirmar": "RESET"})]
    for _, r in resp:
        r.pop("grava_acoes", None)          # o /config devolve a própria chave
    return resp


def _livro():
    fora = {"aberto_em", "fechado_em", "ts", "criada_em", "resolvida_em", "desfecho_ts"}
    with db.conectar() as c:
        return {t: [{k: v for k, v in dict(r).items() if k not in fora}
                    for r in c.execute(f"SELECT * FROM {t} ORDER BY rowid")]
                for t in ("sinais", "posicoes", "ordens", "trades", "banca")}


def test_nasce_desligada_e_esta_no_catalogo(banco):
    assert db.CONFIG_PADRAO["grava_acoes"] == "0"
    assert api._validar_config("grava_acoes", "1") == "1"
    assert api.CONFIG_RACIONAL["grava_acoes"]


def test_desligada_nao_cria_o_arquivo(banco, sem_rede):
    cli = _cli()
    _roteiro(cli)
    assert gravacao.esperar()
    assert not os.path.exists(gravacao.caminho())


def test_mesmas_respostas_e_mesmo_livro_ligada_ou_desligada(tmp_path, sem_rede):
    original, rodadas = db.DB, []
    try:
        for chave in ("0", "1"):
            db.DB = str(tmp_path / f"t{chave}.db")
            db.init_db()
            db.set_config("grava_acoes", chave, "teste")
            rodadas.append((_roteiro(_cli()), _livro()))
            assert gravacao.esperar()
    finally:
        db.DB = original
    assert rodadas[0] == rodadas[1]


def test_cada_acao_vira_uma_linha_com_preco_e_motivo(banco, sem_rede):
    _ligar()
    resp = _roteiro(_cli())
    assert resp[0][1]["ok"] and resp[5][1]["ok"]
    linhas = _linhas()
    assert [(x["acao"], x["resultado"], x["motivo"]) for x in linhas] == [
        ("abrir", "feito", "realizar_lucro"), ("abrir", "feito", "nao_informado"),
        ("pular", "feito", "discordo_sinal"), ("pular", "recusado", "nao_informado"),
        ("stop_entrada", "recusado", "nao_informado"), ("fechar", "feito", "realizar_lucro"),
        ("fechar", "sem_efeito", "nao_informado"), ("ligar_auto", "feito", "nao_informado"),
        ("desligar_auto", "feito", "nao_informado"), ("panico", "feito", "mercado_virou"),
        ("panico_fechar", "feito", "mercado_virou"), ("reset", "recusado", "nao_informado"),
        ("reset", "feito", "nao_informado")]
    for x in linhas:
        assert x["acao"] in acoes.ACOES and x["resultado"] in acoes.RESULTADOS
        assert x["motivo"] in acoes.MOTIVOS and x["origem"] == "painel"
        assert x["fato_ms"] <= x["disponivel_ms"] <= x["leitura_ms"]
        assert abs(x["fato_ms"] - time.time() * 1000) < 120_000          # UTC
    abrir, pular, fechar, fecha_panico = linhas[0], linhas[2], linhas[5], linhas[10]
    assert (abrir["ativo"], abrir["preco"], abrir["preco_fonte"]) == ("BTC/USDT", 100.0, "entrada")
    assert (pular["ativo"], pular["preco"], pular["preco_fonte"]) == ("ETH/USDT", 100.0, "sinal")
    assert (fechar["posicao_id"], fechar["preco"], fechar["preco_fonte"]) == (1, 100.0, "saida")
    assert fechar["trade_id"]
    assert (fecha_panico["ativo"], fecha_panico["posicao_id"]) == ("SOL/USDT", 2)
    assert fecha_panico["preco_fonte"] == "saida"
    assert linhas[9]["preco"] is None and linhas[7]["preco"] is None      # vazio, nunca zero


def test_stop_na_entrada_grava_a_marcacao(banco, sem_rede):
    _ligar()
    cli = _cli()
    s = semear_sinal()
    _post(cli, "/confirmar", {"sinal_id": s, "valor_reais": 50, "alavancagem": 2})
    sem_rede(110.0)
    with db.conectar() as c:
        c.execute("UPDATE posicoes SET preco_atual=110")
    assert _post(cli, "/stop-entrada?motivo=proteger", {"id": 1})[1]["mudou"]
    x = _linhas()[-1]
    assert (x["acao"], x["resultado"], x["motivo"], x["preco"], x["preco_fonte"]) == (
        "stop_entrada", "feito", "proteger", 110.0, "marcacao")


def test_segundo_panico_nao_repete_a_posicao(banco, sem_rede):
    _ligar()
    cli = _cli()
    _post(cli, "/confirmar", {"sinal_id": semear_sinal(), "valor_reais": 50, "alavancagem": 2})
    _post(cli, "/panico")
    _post(cli, "/panico")
    assert [x["acao"] for x in _linhas()] == ["abrir", "panico", "panico_fechar", "panico"]


@pytest.mark.parametrize("caminho", ["/panico?motivo=coisa+nova", "/panico?motivo="])
def test_motivo_desconhecido_nunca_barra(banco, sem_rede, caminho):
    _ligar()
    assert _post(_cli(), caminho)[0] == 200
    assert _linhas()[0]["motivo"] == "nao_informado"


def test_panico_continua_aceitando_qualquer_corpo(banco, sem_rede):
    """`curl -X POST` sem corpo (o `panico.sh`) e corpo que não é JSON."""
    _ligar()
    cli = _cli()
    assert cli.post("/panico").status_code == 200
    assert cli.post("/panico", content=b"{quebrado").status_code == 200


def test_robo_e_motor_nao_contam_como_manual(banco, sem_rede):
    _ligar()
    db.set_config("auto_trade", "1", "teste")
    semear_sinal(conviccao=95)
    assert autotrader.auto_executar(None)["abertos"]
    simulador.fechar(1, "auto-saida")
    assert _linhas() == []


@pytest.mark.parametrize("onde", ["registrar", "enfileirar", "gravar", "ler_o_banco"])
def test_falha_da_gravacao_nao_muda_a_resposta(banco, sem_rede, monkeypatch, onde):
    def explode(*a, **k):
        raise RuntimeError("quebrou")
    _ligar()
    cli = _cli()
    _post(cli, "/confirmar", {"sinal_id": semear_sinal(), "valor_reais": 50, "alavancagem": 2})
    assert gravacao.esperar()
    alvo = {"registrar": (acoes, "registrar"), "enfileirar": (gravacao, "enfileirar"),
            "gravar": (acoes, "_gravar"), "ler_o_banco": (acoes, "_completar")}[onde]
    monkeypatch.setattr(*alvo, explode)
    st, r = _post(cli, "/fechar", {"id": 1})
    assert st == 200 and r["ok"] and r["pnl"] is not None
    linhas = _linhas()
    if onde == "ler_o_banco":                                   # sem preço, mas a ação fica
        assert linhas[-1]["acao"] == "fechar" and linhas[-1]["preco"] is None


def test_erro_da_rota_continua_subindo(banco, sem_rede, monkeypatch):
    _ligar()

    def explode(*a, **k):
        raise RuntimeError("rede")
    monkeypatch.setattr(simulador, "fechar", explode)
    with pytest.raises(RuntimeError):
        api.fechar(api.IdReq(id=1))
    assert _linhas()[0]["resultado"] == "falhou"


def test_escrita_presa_nao_atrasa_a_acao(banco, sem_rede, monkeypatch):
    _ligar()
    cli = _cli()
    _post(cli, "/confirmar", {"sinal_id": semear_sinal(), "valor_reais": 50, "alavancagem": 2})
    assert gravacao.esperar()
    solta, original = threading.Event(), acoes._gravar

    def lenta(*a):
        original(*a)
        solta.wait(60)                      # a transação do arquivo de gravação fica aberta
    monkeypatch.setattr(acoes, "_gravar", lenta)
    try:
        inicio = time.monotonic()
        for _ in range(gravacao.LIMITE_FILA + 5):               # fila cheia: descarta, não espera
            _post(cli, "/pular", {"id": 999})
        st, r = _post(cli, "/panico")
        assert st == 200 and r["fechadas"] == 1
        assert time.monotonic() - inicio < 20
    finally:
        solta.set()
        assert gravacao.esperar(30)


def test_config_no_servidor_grava_com_origem(banco):
    _ligar()
    api.config_local({"auto_trade": "1"})
    x = _linhas()[0]
    assert (x["acao"], x["origem"], x["resultado"]) == ("ligar_auto", "servidor", "feito")


def test_auto_trade_so_muda_por_rota_que_grava():
    """Perfil não mexe no auto: se um dia mexer, `POST /perfil` precisa entrar na gravação."""
    for nome, p in db.PERFIS_RISCO.items():
        assert "auto_trade" not in p, nome


@pytest.mark.parametrize("cfg_extra", [{}, {"corretora_dry_run": "1"}])
def test_corretora_mesmas_chamadas_ligada_ou_desligada(conta, tmp_path, cfg_extra):  # noqa: F811
    def cenario(chave, falsa):
        db.DB = str(tmp_path / f"r{chave}.db")
        db.init_db()
        for k, v in dict(corretora="demo", tp_ativo="0", grava_acoes=chave, corretora_ns="abc123",
                         corretora_nocional_max="5000").items():
            db.set_config(k, v, "teste")
        execucao.usar(falsa)
        execucao._recusas.clear()
        execucao._reconciliado["mono"] = None
        execucao.reconciliar()
        cli = _cli()
        r = [_post(cli, "/confirmar", {"sinal_id": semear_sinal(s), "valor_reais": 50,
                                       "alavancagem": 2}) for s in ("BTC/USDT", "ETH/USDT")]
        falsa.dry_run = cfg_extra.get("corretora_dry_run") == "1"
        r.append(_post(cli, "/fechar?motivo=cortar_perda", {"id": 1}))
        r.append(_post(cli, "/panico"))
        linhas = _linhas()
        return r, falsa.chamadas, linhas

    original = db.DB
    try:
        off, on = cenario("0", Falsa()), cenario("1", Falsa())
    finally:
        db.DB = original
    assert off[1] == on[1]
    assert [x[0] for x in off[0]] == [x[0] for x in on[0]]
    assert [x[1].get("ok") for x in off[0]] == [x[1].get("ok") for x in on[0]]
    assert off[2] == []
    acoes_ = [(x["acao"], x["resultado"]) for x in on[2]]
    if cfg_extra:                                       # dry_run: nada fecha, e a linha diz
        assert ("fechar", "recusado") in acoes_
        assert any(a == "panico_fechar" and r == "falhou" for a, r in acoes_)
    else:
        assert ("fechar", "feito") in acoes_
        fecha = [x for x in on[2] if x["acao"] == "panico_fechar"]
        assert [x["ativo"] for x in fecha] == ["ETH/USDT"] and fecha[0]["preco"]


def test_painel_usa_os_mesmos_codigos():
    with open(os.path.join(RAIZ, "web", "app", "comum.js"), encoding="utf-8") as f:
        bloco = re.search(r"A\.motivo = \{.*?campo: function", f.read(), re.S).group(0)
    nomes = re.findall(r"(\w+): '", bloco.split("por: {")[0])
    assert sorted(nomes) == sorted(set(acoes.MOTIVOS) - {acoes.NAO_INFORMADO})
    listas = re.findall(r"(\w+): \[([^\]]*)\]", bloco.split("por: {")[1])
    assert listas
    for acao, itens in listas:
        assert acao in acoes.ACOES, acao
        assert set(re.findall(r"'(\w+)'", itens)) <= set(acoes.MOTIVOS), acao


@pytest.mark.parametrize("problema", [None, "quebra", "trava"])
def test_panico_pela_linha_de_comando_e_gravado(conta, monkeypatch, problema):  # noqa: F811
    """O caminho direto do `deploy/panico.sh`. Lê o arquivo SEM esperar a fila: o processo sai
    logo em seguida, então a linha tem de estar lá quando `_cli` volta."""
    for k, v in dict(corretora="demo", tp_ativo="0", grava_acoes="1", corretora_ns="abc123",
                     corretora_nocional_max="5000").items():
        db.set_config(k, v, "teste")
    execucao.usar(Falsa())
    execucao._recusas.clear()
    execucao._reconciliado["mono"] = None
    execucao.reconciliar()
    _post(_cli(), "/confirmar", {"sinal_id": semear_sinal(), "valor_reais": 50, "alavancagem": 2})
    assert gravacao.esperar()

    solta, original = threading.Event(), acoes._gravar

    def lenta(*a):
        if problema == "quebra":
            raise RuntimeError("quebrou")
        if problema == "trava":
            solta.wait(60)
        time.sleep(0.3)
        original(*a)
    monkeypatch.setattr(acoes, "_gravar", lenta)
    try:
        inicio = time.monotonic()
        assert execucao._cli(["panico"]) == 0
        assert time.monotonic() - inicio < 10
        if problema is None:
            con = sqlite3.connect(gravacao.caminho())
            linhas = con.execute("SELECT acao, resultado, origem, ativo FROM acoes_manuais "
                                 "WHERE acao LIKE 'panico%' ORDER BY id").fetchall()
            con.close()
            assert linhas == [("panico", "feito", "linha_de_comando", None),
                              ("panico_fechar", "feito", "linha_de_comando", "BTC/USDT")]
    finally:
        solta.set()
        assert gravacao.esperar(30)


@pytest.mark.parametrize("valor", ["on", "sim", "yes", "TRUE", " 1 "])
def test_ligar_e_classificado_pelo_valor_aplicado(banco, sem_rede, valor):
    _ligar()
    assert _post(_cli(), "/auto", {"auto_trade": valor})[0] == 200
    assert db.get_config()["auto_trade"] == "1"
    assert [x["acao"] for x in _linhas()] == ["ligar_auto"]
