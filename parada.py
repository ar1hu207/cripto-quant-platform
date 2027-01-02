# -*- coding: utf-8 -*-
"""[PQ-1] Parada de queda: patrimônio X% abaixo do pico desliga o robô e FECHA tudo.

As travas que já existiam só impedem de abrir: a do dia (`simulador.guarda_risco`) e a de perda
total (`execucao.guarda_total`) deixam as posições abertas correrem até o stop de cada uma. Esta
é a que fecha. Nasce desligada (`parada_queda=0`) e, desligada, não lê nem grava nada.

Como dispara: a cada ciclo do worker, depois da marcação, o patrimônio (banca + resultado aberto)
é comparado com o maior já visto. Em `LEITURAS` ciclos seguidos abaixo do limite, a parada:
  1. grava `auto_trade=0` e a marca `parada_queda_em` na MESMA transação, sob o lock de abertura
     ([P1-7]: a fonte morre primeiro; ninguém abre depois dela, nem à mão, ver `_checar_tetos`);
  2. fecha tudo. Na corretora é o `execucao.panico`, com a varredura dele; no papel é o
     `simulador.fechar`, posição a posição;
  3. enquanto sobrar algo aberto a marca fica em `fechando`, e o ciclo seguinte tenta de novo.
     Vale também se o processo cair no meio: a marca está no banco.

Como solta: só no servidor, `python -m execucao parada LIBERAR`. O comando NÃO religa o robô, e o
pico recomeça do patrimônio daquele instante; com o pico velho ela dispararia de novo no ciclo
seguinte. Patrimônio que se recupera sozinho, virada do dia, reinício e painel não soltam.

O pico conta a partir de `parada_queda_desde` (31/12/2026, decisão do dono: a queda de dezembro não
entra na conta) ou do último LIBERAR, o que for mais novo. Vem da curva `equity` mais o que a
tabela `parada_pico` guardou: a poda da curva pode apagar o topo. A versão-sintoma que não foi feita: somar um "fecha
tudo" ao `guarda_total`. Ele conta da banca INICIAL, então quem dobrou a conta e devolveu metade
não perdeu nada para ele, e ele se solta por HTTP em conta de papel."""
import time

import pandas as pd

import alertas
import db
import execucao
import push
import simulador
from logbot import log

MOTIVO = "parada-queda"          # `trades.motivo_saida`
LEITURAS = 2                     # um ciclo isolado de preço torto não fecha a conta inteira
AVISO_REPETE_S = 1800.0
_seguidas = {"n": 0}
_aviso_falha = {"mono": None}


def limite(cfg):
    return simulador._cfg_float(cfg, "parada_queda", 0.0)


def marca(cfg):
    """A parada em vigor como dict, ou None. Texto que não se entende conta como parada em
    `fechando`: na dúvida a conta fica parada."""
    bruto = str(cfg.get("parada_queda_em") or "").strip()
    if not bruto:
        return None
    partes = (bruto.split("|") + ["", "", ""])[:4]
    return {"em": partes[0], "pico": partes[1], "equity": partes[2], "fase": partes[3] or "fechando"}


def _equity():
    """Banca + resultado aberto, do mesmo instante (o motivo do BEGIN está em `guarda_risco`)."""
    with db.conectar() as c:
        c.execute("BEGIN")
        banca = c.execute("SELECT atual FROM banca WHERE id=1").fetchone()["atual"]
        aberto = c.execute("SELECT COALESCE(SUM(pnl),0) FROM posicoes WHERE status='aberta'").fetchone()[0]
    return banca + (aberto or 0)


def _ler_pico(eq, cfg):
    """(pico, desde, guardado). O guardado só vale para o `desde` com que foi medido: mudou a
    data, ou houve um LIBERAR, o topo sai de novo da curva."""
    with db.conectar() as c:
        r = c.execute("SELECT pico, desde, liberada_em FROM parada_pico WHERE id=1").fetchone()
        desde = max(str(cfg.get("parada_queda_desde") or ""), (r["liberada_em"] or "") if r else "")
        guardado = r["pico"] if r and r["desde"] == desde else None
        curva = c.execute("SELECT MAX(equity_total) FROM equity WHERE ts>=?", (desde,)).fetchone()[0]
    return max(x for x in (guardado, curva, eq) if x is not None), desde, guardado


def _gravar_pico(pico, desde, liberada_em=None):
    with db.conectar() as c:
        c.execute("INSERT INTO parada_pico(id,pico,desde,liberada_em) VALUES(1,?,?,?) "
                  "ON CONFLICT(id) DO UPDATE SET pico=excluded.pico, desde=excluded.desde, "
                  "liberada_em=COALESCE(excluded.liberada_em, liberada_em)", (pico, desde, liberada_em))


def estado(cfg=None):
    """Para o `/status` e a linha de comando. Só lê. None = chave desligada e nada parado."""
    cfg = db.get_config() if cfg is None else cfg
    lim, m = limite(cfg), marca(cfg)
    if lim <= 0 and not m:
        return None
    eq = _equity()
    pico, desde, _ = _ler_pico(eq, cfg)
    return {"limite": lim, "pico": round(pico, 2), "pico_desde": desde or None,
            "equity": round(eq, 2), "queda": round(1 - eq / pico, 4) if pico > 0 else None,
            "dispara_em": round(pico * (1 - lim), 2) if lim > 0 else None, "parada": m}


def verificar(batida=None):
    """Um ciclo. Devolve None, "disparou" ou "fechando"."""
    cfg = db.get_config()
    m = marca(cfg)
    if m:
        _seguidas["n"] = 0
        if m["fase"] != "fechando":
            return None
        _fechar_tudo(m, cfg, batida)
        return "fechando"
    lim = limite(cfg)
    if lim <= 0:
        _seguidas["n"] = 0
        return None
    eq = _equity()
    pico, desde, guardado = _ler_pico(eq, cfg)
    if guardado is None or pico > guardado:
        _gravar_pico(pico, desde)
    if pico <= 0 or eq > pico * (1 - lim):
        _seguidas["n"] = 0
        return None
    _seguidas["n"] += 1
    if _seguidas["n"] < LEITURAS:
        log(f"[PQ-1] patrimônio {eq:.2f} está {1 - eq / pico:.1%} abaixo do pico {pico:.2f}: "
            "confirma no próximo ciclo", "warning")
        return None
    _seguidas["n"] = 0
    m = {"em": str(pd.Timestamp.now()), "pico": f"{pico:.2f}", "equity": f"{eq:.2f}", "fase": "fechando"}
    with simulador._abrir_lock:
        db.set_configs({"auto_trade": "0", "parada_queda_em": "|".join(m.values())}, "parada.verificar")
        if not execucao.real(cfg):              # na corretora quem cancela, LÁ, é o `execucao.panico`
            with db.conectar() as c:
                c.execute("UPDATE ordens SET status='cancelada', motivo=?, resolvida_em=? "
                          "WHERE status='pendente'", (MOTIVO, str(pd.Timestamp.now())))
    _avisar(f"PARADA DE QUEDA: patrimônio {eq:.2f}, {1 - eq / pico:.1%} abaixo do pico {pico:.2f}. "
            "Robô desligado, fechando todas as posições. Só volta por comando no servidor.")
    _fechar_tudo(m, cfg, batida)
    return "disparou"


def _fechar_tudo(m, cfg, batida):
    if execucao.real(cfg):
        falhas = execucao.panico(batida=batida, motivo=MOTIVO)["falhas"]
    else:
        falhas = []
        for p in db.listar("posicoes", -1, "WHERE status='aberta'"):
            if batida:
                batida()
            try:                                    # por posição: uma que falha não segura as outras
                simulador.fechar(p["id"], MOTIVO)
            except Exception as e:
                falhas.append({"ativo": p["ativo"], "erro": f"{type(e).__name__}: {str(e)[:120]}"})
    if not falhas and not db.listar("posicoes", 1, "WHERE status='aberta'"):
        db.set_config("parada_queda_em", "|".join([m["em"], m["pico"], m["equity"], "fechada"]),
                      "parada.verificar")
        _aviso_falha["mono"] = None
        _avisar("PARADA DE QUEDA: todas as posições fechadas. O robô segue desligado.")
        return
    texto = f"PARADA DE QUEDA: ainda há posição ou ordem aberta, tento de novo no próximo ciclo: {falhas}"
    agora = time.monotonic()
    if _aviso_falha["mono"] is None or agora - _aviso_falha["mono"] >= AVISO_REPETE_S:
        _aviso_falha["mono"] = agora
        _avisar(texto)
    else:
        log(texto, "error")


def _avisar(texto):
    """Log, Telegram e push. Aviso que falha não pode impedir o fechamento que vem depois dele."""
    log(texto, "error")
    for envia in (lambda: alertas.enviar(f"🛑 {texto}"),
                  lambda: push.avisar("Parada de queda 🛑", texto[:180], "#apollo", tipo="trava")):
        try:
            envia()
        except Exception as e:
            log(f"[PQ-1] aviso falhou: {type(e).__name__}: {e}", "warning")


def liberar():
    """Solta a parada. Só a linha de comando chama. Não religa o robô. Devolve o pico novo."""
    m = marca(db.get_config())
    if not m:
        raise ValueError("não há parada de queda em vigor")
    if m["fase"] == "fechando":
        raise ValueError("a parada ainda está fechando posições; confira o log e espere terminar")
    eq = _equity()
    agora = str(pd.Timestamp.now())
    _gravar_pico(eq, agora, liberada_em=agora)      # ANTES de soltar: o worker roda em outro processo
    db.set_config("parada_queda_em", "", "linha de comando: parada LIBERAR")
    log(f"[PQ-1] parada de queda liberada no servidor; pico recomeça em {eq:.2f}", "warning")
    return eq
