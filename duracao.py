# -*- coding: utf-8 -*-
"""[G7] Quanto dura cada ciclo do worker, com e sem varredura. SÓ GRAVAÇÃO: nada aqui é lido
por regra nenhuma. Chave `grava_ciclos`, desligada em `db.CONFIG_PADRAO`.

A causa: a duração do ciclo não ficava em lugar nenhum, e ela é o tempo que o stop e a
liquidação levam para ser conferidos de novo.

Uma linha por ciclo na tabela `ciclos` do arquivo próprio de `gravacao.py`. Tempos em ms
inteiros, do relógio monotônico. Etapa que não rodou sai NULL; 0 é etapa que rodou em menos
de meio ms. `total_ms` não inclui a pausa entre ciclos.

A etapa é o que passou desde a marca anterior. No ciclo que quebra, as etapas que terminaram
ficam e `quebra_ms` leva o pedaço até a exceção; o que vinha depois sai NULL. `erros` é quanto o
contador de erros do worker andou no ciclo (pega também a etapa que falha sozinha e não quebra).

Horas em UTC, ms: `inicio_ms` o começo do ciclo (o fato), `disponivel_ms` o começo mais a
duração, `lido_ms` a montagem da linha.

A chave é a que o próprio ciclo já leu: este módulo não lê o `trading.db`. Ciclo que quebra
antes dessa leitura usa a do anterior; antes da primeira do processo, não grava.

RETENÇÃO de `RETENCAO_DIAS`, limpa na mesma escrita, no máximo `LOTE` linhas por vez.

Garantias: `gravar` não levanta nem espera; a escrita é só enfileirada.
"""
import time

import gravacao
from logbot import log

RETENCAO_DIAS = 90
LOTE = 200                          # apagadas por escrita; entra uma linha, então alcança

ETAPAS = ("reconciliar", "ordens", "marcacao", "cascata", "saidas", "dca", "auto", "equity",
          "varredura", "poda")
_COLUNAS = (("inicio_ms", "disponivel_ms", "lido_ms", "total_ms", "varredura", "quebrou",
             "erros") + tuple(f"{e}_ms" for e in ETAPAS) + ("quebra_ms",))
TABELA = gravacao.Tabela("ciclos", ", ".join(f"{c} INTEGER" for c in _COLUNAS))
_INSERT = (f"INSERT INTO ciclos({','.join(_COLUNAS)}) "
           f"VALUES({','.join(':' + c for c in _COLUNAS)})")

_ligado = False                     # a última chave que o ciclo leu


class Medidor:
    """Um por ciclo. Mede sempre (ler o relógio não tem efeito) e só no fim decide se grava."""

    def __init__(self, erros):
        self.inicio_ms = int(time.time() * 1000)
        self.t0 = self.t = time.monotonic()
        self.erros = erros
        self.quebrou = False
        self.ms = {}

    def marca(self, etapa):
        agora = time.monotonic()
        self.ms[etapa] = round((agora - self.t) * 1000)
        self.t = agora

    def config(self, cfg):
        global _ligado
        _ligado = str(cfg.get("grava_ciclos", "0")) in ("1", "true", "True")

    def quebra(self):
        self.quebrou = True
        self.marca("quebra")

    def gravar(self, erros):
        if not _ligado:
            return
        try:
            total = round((time.monotonic() - self.t0) * 1000)
            x = dict.fromkeys(_COLUNAS)
            x.update({f"{e}_ms": v for e, v in self.ms.items()})
            x.update(inicio_ms=self.inicio_ms, disponivel_ms=self.inicio_ms + total,
                     lido_ms=int(time.time() * 1000), total_ms=total,
                     varredura=int("varredura" in self.ms), quebrou=int(self.quebrou),
                     erros=erros - self.erros)
            gravacao.enfileirar(TABELA, lambda con: _inserir(con, x))
        except Exception as e:      # está fora do try do worker: levantar mataria a thread
            log(f"[G7] ciclo não gravado: {type(e).__name__}: {str(e)[:120]}", "error")


def _inserir(con, x):
    # só as `LOTE` mais antigas pela chave: sem índice e sem varrer a tabela
    con.execute("DELETE FROM ciclos WHERE id IN (SELECT id FROM (SELECT id, inicio_ms FROM ciclos "
                "ORDER BY id LIMIT ?) WHERE inicio_ms < ?)",
                (LOTE, x["inicio_ms"] - RETENCAO_DIAS * 86_400_000))
    con.execute(_INSERT, x)
