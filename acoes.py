# -*- coding: utf-8 -*-
"""[G6] O que o DONO fez à mão: hora, preço e motivo. SÓ GRAVAÇÃO: nada aqui é lido por regra
nenhuma. Chave `grava_acoes`, desligada em `db.CONFIG_PADRAO`.

A causa: o livro diz que a posição fechou como `manual`, e não quando o dono clicou, a que preço
a tela estava nem por quê; pular um sinal e levar o stop à entrada não deixam rastro datado. Isso
não se reconstrói depois.

Tabela `acoes_manuais`, no arquivo próprio de `gravacao.py` (não no `trading.db`), uma linha por
ação. Só entra o que veio por rota do painel (origem `painel`), por `deploy/r.sh config`
(`servidor`) ou pelo pânico da linha de comando (`linha_de_comando`), que são o dono no servidor:
o auto-trader, a reconciliação e o worker chamam o motor, não as rotas, e não passam por aqui.

  acao        lista fechada `ACOES`. `panico_fechar` é cada posição que o pânico fechou ou não.
  motivo      lista fechada `MOTIVOS`; opcional. Vem em `?motivo=` e nunca no corpo: corpo
              estranho não pode virar 422 num fechamento, e o backend antigo ignora a query.
  resultado   lista fechada `RESULTADOS`.
  preco       o que o banco tem, lido DEPOIS da ação pela thread de gravação (nenhuma chamada de
              rede). `preco_fonte` diz qual é: saida | entrada | limite | sinal | marcacao
              (a marcação do último ciclo). Vazio quando a ação não tem preço.
  fato_ms     quando o pedido chegou. disponivel_ms: quando a ação terminou. leitura_ms: quando o
              banco foi lido para o preço. UTC, em ms.

Garantias: falha aqui vai para o log e a ação devolve o que devolveria; nada roda antes dela além
de ler o relógio; a escrita só entra na fila de `gravacao`. Sem senha, token nem IP.
"""
import functools
import inspect
import pathlib
import sqlite3
import threading
import time

import pandas as pd

import db
import gravacao
from logbot import log

# Listas FECHADAS, iguais em todas as contas. O painel (`A.motivo` em web/app/comum.js) repete os
# códigos de MOTIVOS, e um teste compara as duas.
NAO_INFORMADO = "nao_informado"
MOTIVOS = ("realizar_lucro", "cortar_perda", "proteger", "mercado_virou", "concordo_sinal",
           "discordo_sinal", "reduzir_risco", "liberar_vaga", "parar", "ajuste_teste", "outro",
           NAO_INFORMADO)
ACOES = ("abrir", "pular", "fechar", "stop_entrada", "panico", "panico_fechar", "reset",
         "ligar_auto", "desligar_auto")
RESULTADOS = ("feito", "parcial", "sem_efeito", "recusado", "falhou")

COLUNAS = ("acao", "motivo", "resultado", "origem", "sinal_id", "posicao_id", "ordem_id",
           "trade_id", "ativo", "direcao", "preco", "preco_fonte", "fato_ms", "disponivel_ms",
           "leitura_ms")

TABELA = gravacao.Tabela(
    "acoes_manuais",
    "acao TEXT, motivo TEXT, resultado TEXT, origem TEXT, sinal_id INTEGER, posicao_id INTEGER, "
    "ordem_id INTEGER, trade_id INTEGER, ativo TEXT, direcao TEXT, preco REAL, preco_fonte TEXT, "
    "fato_ms INTEGER, disponivel_ms INTEGER, leitura_ms INTEGER",
    indices=(("fato_ms",),))

_LIGADO = ("1", "true", "True")
ESPERA_FIM_S = 2.0          # teto do que um processo que vai terminar espera pela própria linha


def manual(rota):
    """Decorador das rotas em que o dono age. `rota` é o nome da função em `api.py`.

    A função decorada devolve e levanta exatamente o que devolvia."""
    def decorar(fn):
        assinatura = inspect.signature(fn)

        @functools.wraps(fn)
        def envolvida(*a, **k):
            inicio = time.time()
            try:
                resposta = fn(*a, **k)
            except BaseException as e:
                _anotar(rota, assinatura, a, k, inicio, None, e)
                raise
            _anotar(rota, assinatura, a, k, inicio, resposta, None)
            return resposta

        return envolvida
    return decorar


def _anotar(rota, assinatura, a, k, inicio, resposta, erro):
    try:
        args = assinatura.bind(*a, **k).arguments
        registrar(rota, args, inicio, resposta, erro)
    except Exception as e:                          # gravação nunca muda a resposta da ação
        log(f"[G6] ação manual não gravada ({rota}): {type(e).__name__}: {str(e)[:120]}", "error")


def _ms(segundos):
    """Relógio da máquina -> ms UTC."""
    return int(segundos * 1000)


def registrar(rota, args, inicio, resposta, erro, origem="painel"):
    """Entrega a ação à fila de `gravacao`. Desligada, não faz nada."""
    if str(db.get_config().get("grava_acoes", "0")) not in _LIGADO:
        return False
    req, corpo = args.get("req"), args.get("body")
    motivo = str(args.get("motivo") or "").strip()
    linha = dict.fromkeys(COLUNAS)
    linha.update(motivo=motivo if motivo in MOTIVOS else NAO_INFORMADO, origem=origem,
                 fato_ms=_ms(inicio), disponivel_ms=_ms(time.time()))
    if rota in ("auto", "config"):                  # só conta quando mexe em ligar e desligar
        if not isinstance(corpo, dict) or "auto_trade" not in corpo:
            return False
        acao = "ligar_auto" if _ligou(corpo["auto_trade"]) else "desligar_auto"
    else:
        acao = rota
    r = resposta if isinstance(resposta, dict) else {}
    linha.update(acao=acao, resultado=_resultado(acao, r, erro))
    if acao == "abrir":
        linha.update(sinal_id=req.sinal_id, posicao_id=r.get("posicao_id"),
                     ordem_id=r.get("ordem_id"))
    elif acao == "pular":
        linha["sinal_id"] = req.id
    elif acao in ("fechar", "stop_entrada"):
        linha["posicao_id"] = req.id
    origem_db, desde = db.DB, str(pd.Timestamp.now() - pd.Timedelta(seconds=time.time() - inicio))
    return gravacao.enfileirar(
        TABELA, lambda con: _gravar(con, origem_db, linha, r, desde))


def _ligou(valor):
    """O que o bot aplicou, pela conversão do próprio catálogo (`on`, `sim` e `TRUE` ligam). Valor
    que o catálogo recusa não ligou nada."""
    import api                                  # `api` importa este módulo: só aqui dentro
    try:
        return api._validar_config("auto_trade", valor) == "1"
    except ValueError:
        return False


def registrar_antes_de_sair(rota, args, inicio, resposta, erro, origem):
    """`registrar` para processo que termina em seguida (linha de comando). Tudo, inclusive ler a
    config e escrever, roda numa thread à parte, e quem chama espera no máximo `ESPERA_FIM_S`.
    Nunca levanta; o que não coube no prazo se perde."""
    fim = time.monotonic() + ESPERA_FIM_S

    def gravar():
        try:
            if (registrar(rota, args, inicio, resposta, erro, origem)
                    and not gravacao.esperar(max(0.0, fim - time.monotonic()))):
                log(f"[G6] ação manual não confirmada no arquivo em {ESPERA_FIM_S}s ({rota})",
                    "error")
        except Exception as e:
            log(f"[G6] ação manual não gravada ({rota}): {type(e).__name__}: {str(e)[:120]}",
                "error")

    try:
        t = threading.Thread(target=gravar, name="gravacao-fim", daemon=True)
        t.start()
        t.join(max(0.0, fim - time.monotonic()))
    except Exception as e:
        log(f"[G6] ação manual não gravada ({rota}): {type(e).__name__}: {str(e)[:120]}", "error")


def _resultado(acao, r, erro):
    if erro is not None:
        # HTTPException é recusa escrita na rota (422, 409, 400); o resto é falha de verdade
        return "recusado" if getattr(erro, "status_code", 500) < 500 else "falhou"
    if acao == "panico":
        if r.get("nada"):                       # linha de comando em conta de papel
            return "sem_efeito"
        if r.get("falhas"):
            return "parcial" if r.get("fechadas") else "falhou"
        return "feito"
    if r.get("ok") is False:
        return "recusado"
    if (acao == "fechar" and r.get("pnl") is None) or (acao == "stop_entrada"
                                                       and r.get("mudou") is False):
        return "sem_efeito"
    return "feito"


# ---------- daqui para baixo roda na thread de gravação ----------

def _um(banco, sql, *args):
    linha = banco.execute(sql, args).fetchone()
    return dict(linha) if linha else {}


def _gravar(con, origem_db, linha, r, desde):
    try:                                    # sem o preço a ação ainda vale: a linha entra
        banco = sqlite3.connect(pathlib.Path(origem_db).resolve().as_uri() + "?mode=ro",
                                uri=True, timeout=gravacao.ESPERA_S)
        banco.row_factory = sqlite3.Row
        try:
            linha["leitura_ms"] = _ms(time.time())
            _completar(banco, linha, r)
            extras = _do_panico(banco, con, linha, r, desde) if linha["acao"] == "panico" else []
        finally:
            banco.close()
    except Exception as e:
        log(f"[G6] ação gravada sem preço: {type(e).__name__}: {str(e)[:120]}", "error")
        extras = []
    for x in [linha] + extras:
        con.execute(f"INSERT INTO {TABELA.nome}({','.join(COLUNAS)}) "
                    f"VALUES({','.join(':' + c for c in COLUNAS)})", x)


def _completar(banco, x, r):
    """Ativo, direção e preço, do que o `trading.db` já tem."""
    acao = x["acao"]
    if acao == "abrir" and x["posicao_id"] is not None:
        p = _um(banco, "SELECT * FROM posicoes WHERE id=?", x["posicao_id"])
        _preco(x, p, "entrada", "entrada")
    elif acao == "abrir" and x["ordem_id"] is not None:
        o = _um(banco, "SELECT * FROM ordens WHERE id=?", x["ordem_id"])
        _preco(x, o, "preco_limite", "limite")
    elif acao in ("abrir", "pular"):
        s = _um(banco, "SELECT * FROM sinais WHERE id=?", x["sinal_id"])
        _preco(x, s, "preco", "sinal")
    elif acao in ("fechar", "stop_entrada"):
        p = _um(banco, "SELECT * FROM posicoes WHERE id=?", x["posicao_id"])
        t = {}
        if acao == "fechar" and x["resultado"] == "feito" and p:
            t = _um(banco, "SELECT * FROM trades WHERE ativo=? AND aberto_em=? AND "
                           "motivo_saida='manual' ORDER BY id DESC LIMIT 1",
                    p["ativo"], p["aberto_em"])
        x["sinal_id"] = p.get("sinal_id")
        if t:
            x["trade_id"] = t["id"]
            _preco(x, t, "saida", "saida")
        else:
            _preco(x, p, "preco_atual", "marcacao")


def _preco(x, linha, coluna, fonte):
    if not linha:
        return
    x["ativo"], x["direcao"] = linha.get("ativo"), linha.get("direcao")
    if linha.get(coluna) is not None:
        x["preco"], x["preco_fonte"] = linha[coluna], fonte


def _do_panico(banco, con, pai, r, desde):
    """Uma linha `panico_fechar` por posição: as que viraram trade, as que falharam e as que a
    varredura fechou fora do livro. A margem de 1 min cobre o relógio da corretora, e o
    `trade_id` já gravado impede que um segundo pânico repita o primeiro."""
    corte = str(pd.Timestamp(desde) - pd.Timedelta(minutes=1))
    base = dict(dict.fromkeys(COLUNAS), acao="panico_fechar",
                **{c: pai[c] for c in ("motivo", "origem", "fato_ms", "disponivel_ms",
                                       "leitura_ms")})
    extras = []
    for t in banco.execute("SELECT * FROM trades WHERE motivo_saida='panico' AND fechado_em>=? "
                           "ORDER BY id", (corte,)).fetchall():
        t = dict(t)
        if con.execute(f"SELECT 1 FROM {TABELA.nome} WHERE acao='panico_fechar' AND trade_id=? "
                       "AND ativo=? AND fato_ms>?",
                       (t["id"], t["ativo"], pai["fato_ms"] - 120_000)).fetchone():
            continue
        p = _um(banco, "SELECT id FROM posicoes WHERE ativo=? AND aberto_em=?",
                t["ativo"], t["aberto_em"])
        x = dict(base, resultado="feito", trade_id=t["id"], sinal_id=t.get("sinal_id"),
                 posicao_id=p.get("id"))
        _preco(x, t, "saida", "saida")
        extras.append(x)
    for f in r.get("falhas") or []:
        x = dict(base, resultado="falhou", posicao_id=f.get("id"), ordem_id=f.get("ordem"),
                 ativo=f.get("ativo"))
        if f.get("id") is not None:
            _preco(x, _um(banco, "SELECT * FROM posicoes WHERE id=?", f["id"]),
                   "preco_atual", "marcacao")
        extras.append(x)
    for v in r.get("varridas") or []:
        extras.append(dict(base, resultado="feito", ativo=v.get("ativo"),
                           direcao=v.get("direcao")))
    return extras
