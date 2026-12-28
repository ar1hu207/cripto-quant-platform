# -*- coding: utf-8 -*-
"""Gravações de pesquisa num arquivo SQLite PRÓPRIO, ao lado do `trading.db` e nunca dentro dele.

A causa: escrita em thread no `trading.db` presa num disco lento segura a trava do banco, e
acima de 30 s o `simulador.fechar()` falha com "database is locked". Em arquivo separado não há
trava em comum com o caminho do dinheiro.

Uso (um módulo por item, este arquivo é comum):

    TABELA = gravacao.Tabela("nome", "coluna TIPO, ...", indices=(("coluna",),))
    gravacao.enfileirar(TABELA, lambda con: con.execute("INSERT ..."))

`enfileirar` nunca espera e nunca levanta: põe o trabalho numa fila com limite, que uma thread
escreve, cada trabalho numa transação. Fila cheia descarta e conta no log. Arquivo, tabela e
colunas que faltem são criados na primeira escrita, então quem não enfileira nada não cria nada.

O que se perde, de propósito: trabalho descartado, trabalho que falhou e o que ainda estava na
fila quando o processo saiu.
"""
import os
import queue
import sqlite3
import threading

import db
from logbot import log

LIMITE_FILA = 40                # ~10 min de ciclos de 15 s com o disco parado
ESPERA_S = 5.0                  # trava do próprio arquivo (uma cópia de backup, por exemplo)

descartados = 0                 # desde o início do processo
_fila = queue.Queue(maxsize=LIMITE_FILA)
_thread = None
_partida = threading.Lock()


class Tabela:
    """`colunas` é o miolo do CREATE TABLE, sem a chave `id`, que é criada aqui. Coluna nova
    entra no fim: arquivo antigo a ganha por ALTER TABLE."""

    def __init__(self, nome, colunas, indices=()):
        self.nome = nome
        self.colunas = [tuple(c.split()) for c in colunas.split(",")]
        self.indices = indices

    def preparar(self, con):
        defs = ", ".join(f"{n} {t}" for n, t in self.colunas)
        con.execute(f"CREATE TABLE IF NOT EXISTS {self.nome}("
                    f"id INTEGER PRIMARY KEY AUTOINCREMENT, {defs})")
        existentes = {r[1] for r in con.execute(f"PRAGMA table_info({self.nome})")}
        for n, t in self.colunas:
            if n not in existentes:
                con.execute(f"ALTER TABLE {self.nome} ADD COLUMN {n} {t}")
        for cols in self.indices:
            con.execute(f"CREATE INDEX IF NOT EXISTS idx_{self.nome}_{'_'.join(cols)} "
                        f"ON {self.nome}({', '.join(cols)})")


def caminho():
    """`gravacao-trading.db` ao lado do `trading.db` desta conta. O prefixo vem primeiro de
    propósito: `trading-*.db` é o que a rotação do `deploy/backup_banco.py` apaga."""
    pasta, nome = os.path.split(os.path.abspath(db.DB))
    return os.path.join(pasta, "gravacao-" + nome)


def enfileirar(tabela, trabalho):
    """`trabalho(con)` roda na thread de escrita. Devolve False se foi descartado."""
    global descartados, _thread
    try:
        with _partida:
            if _thread is None or not _thread.is_alive():
                _thread = threading.Thread(target=_escrever, name="gravacao", daemon=True)
                _thread.start()
        _fila.put_nowait((caminho(), tabela, trabalho))       # o banco é o de agora
        return True
    except queue.Full:
        descartados += 1
        log(f"[gravacao] fila cheia ({LIMITE_FILA}): {tabela.nome} descartado "
            f"({descartados} desde o início)", "error")
    except Exception as e:
        log(f"[gravacao] {tabela.nome} não enfileirado: {type(e).__name__}: {str(e)[:120]}",
            "error")
    return False


def esperar(segundos=5.0):
    """Espera a fila esvaziar; True se esvaziou. Para testes e ferramentas; o ciclo não usa."""
    with _fila.all_tasks_done:
        return _fila.all_tasks_done.wait_for(lambda: not _fila.unfinished_tasks, segundos)


def _escrever():
    while True:
        destino, tabela, trabalho = _fila.get()
        try:
            _gravar(destino, tabela, trabalho)
        except Exception as e:
            log(f"[gravacao] {tabela.nome} não gravado: {type(e).__name__}: {str(e)[:120]}",
                "error")
        finally:
            _fila.task_done()


def _gravar(destino, tabela, trabalho):
    con = sqlite3.connect(destino, timeout=ESPERA_S)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        with con:
            tabela.preparar(con)
            trabalho(con)
    finally:
        con.close()
