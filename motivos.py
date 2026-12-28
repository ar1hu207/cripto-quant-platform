# -*- coding: utf-8 -*-
"""[G2] Por que o auto-trader não abriu cada candidato. SÓ GRAVAÇÃO: nada aqui é lido por
regra nenhuma. Chave `grava_motivos`, desligada em `db.CONFIG_PADRAO`.

A causa: o motivo de um sinal não abrir só existia no resumo do último ciclo, na memória do
processo. O `sinais.status` guarda que ele expirou, e não se faltou vaga, se o diário vetou ou
se a margem acabou -- e isso não se reconstrói depois.

Tabela `candidatos`: uma linha por (sinal, motivo, filtro). O mesmo motivo repetido nos ciclos
seguintes só soma `n` e anda `ultima_ms`. O que abriu também ganha linha (o denominador).

  motivo  o que parou o candidato NAQUELE ciclo (lista fechada `MOTIVOS`).
  alcance até onde ele foi olhado (lista fechada `ALCANCES`):
            proprio       o motivo foi observado neste candidato
            so_fila       o ciclo parou por trava, vaga ou margem: dele só se olharam os filtros
                          da fila. Os portões do laço (rajada, diário, esticado, DVOL, tamanho,
                          tetos) NÃO foram avaliados, então `vaga` com `filtro` NULL não quer
                          dizer "perdeu só por vaga"
            nao_avaliado  o ciclo acabou na recusa de outro candidato, ou quebrou, antes dele
  filtro  com `so_fila`: o filtro da fila que o teria barrado de qualquer jeito.
  parada  com `nao_avaliado`: onde o ciclo acabou (um motivo da lista, ou `erro_no_ciclo`).
  fato_ms / disponivel_ms / primeira_ms / ultima_ms  UTC, em ms: a vela do sinal, quando o
          sinal ficou legível no banco, e a primeira e a última leitura com este motivo.
  vagas_* / posicoes / ordens  o estado das vagas na PRIMEIRA leitura com este motivo.

Garantias: falha aqui vai para o log e o ciclo segue; a escrita é uma transação própria, depois
de o ciclo decidir (inclusive quando ele quebra no meio), numa thread que o ciclo espera no máximo
`LIMITE_S`; nenhuma chamada de rede. Enquanto a escrita anterior não terminar, o ciclo seguinte
descarta a dele em vez de enfileirar.

Só vê o que o auto-trader lê (`sinais.status='novo'`): barrado por fluxo ou cascata já fica
gravado em `sinais`, e com `auto_trade` desligado nenhum candidato é avaliado.
"""
import sqlite3
import threading
import unicodedata

import pandas as pd

import db
from corretora import limpo, sp_para_ms
from logbot import log

# Lista FECHADA, a mesma em todas as contas. Item novo entra aqui e no teste.
MOTIVOS = (
    "abriu",                    # posição aberta, ou ordem colocada
    "dry_run",                  # conta em corretora: montada e não enviada
    # filtros da fila (`autotrader._filtro_fila`)
    "so_dx", "nota", "ativo_ocupado", "descanso", "idade", "fluxo_nd",
    "fora_do_lote",             # além dos sinais que o ciclo lê de uma vez
    # o ciclo parou antes da fila, ou no meio dela
    "trava_diaria", "vaga", "margem",
    "nao_avaliado",             # o ciclo acabou antes dele: ver `parada`
    # dentro do laço
    "mesmo_ativo", "rajada", "diario_contra", "diario_indisponivel", "diario_esticado", "dvol",
    "tamanho",                  # o sizing devolveu zero (piso ou teto de tamanho)
    # recusas e falhas de `simulador.executar` / `execucao.executar`
    "auto_desligado", "teto_risco", "teto_margem", "perda_total", "sem_reconciliacao",
    "trava_noite", "trava_chave", "geometria", "sinal_consumido", "sinal_inexistente",
    "sem_stop", "abaixo_minimo_corretora", "ordem_grande", "corretora_recusou",
    "stop_recusado", "cancelada_antes_do_envio", "ordem_ja_resolvida", "sem_preenchimento",
    "entrada_invalida", "caminho_do_papel",
    "recusa_nao_classificada",  # ValueError que a tabela abaixo não reconhece: ver `detalhe`
    "falha_ao_abrir",           # rede, corretora ou defeito: ver `detalhe`
)

ALCANCES = ("proprio", "so_fila", "nao_avaliado")
ERRO_NO_CICLO = "erro_no_ciclo"             # só em `parada`
# Paradas que valem para a fila inteira: quem fica para trás herda o motivo, como `so_fila`.
_GLOBAIS = ("vaga", "margem")

# Trecho da mensagem (minúscula, sem acento) -> motivo. A ORDEM importa: a recusa da corretora
# carrega o texto dela dentro, que pode dizer "teto".
_RECUSAS = (
    ("ordem recusada pela corretora", "corretora_recusou"),
    ("ordem nao enviada", "stop_recusado"),
    ("ordem cancelada", "stop_recusado"),
    ("antes do envio", "cancelada_antes_do_envio"),
    ("auto-trader desligado", "auto_desligado"),
    ("teto de risco", "teto_risco"),
    ("teto de margem", "teto_margem"),
    ("teto de perda total", "perda_total"),
    ("trava diaria", "trava_diaria"),
    ("sem reconciliacao", "sem_reconciliacao"),
    ("trava da noite", "trava_noite"),
    ("trava da chave", "trava_chave"),
    ("geometria degenerada", "geometria"),
    ("sinal ja", "sinal_consumido"),
    ("sinal nao encontrado", "sinal_inexistente"),
    ("sinal sem stop", "sem_stop"),
    ("abaixo do minimo", "abaixo_minimo_corretora"),
    ("ordem grande demais", "ordem_grande"),
    ("ja existe posicao ou ordem", "ativo_ocupado"),
    ("ordem ja resolvida", "ordem_ja_resolvida"),
    ("ordem sem preenchimento", "sem_preenchimento"),
    ("o stop", "stop_recusado"),
    ("valor de entrada e alavancagem", "entrada_invalida"),
    ("fora da faixa", "entrada_invalida"),
    ("conta em corretora", "caminho_do_papel"),
)

ESPERA_S = 0.2                  # banco travado: a escrita desiste
LIMITE_S = 0.5                  # o máximo que o ciclo espera pela escrita (disco lento)
_escritor = None                # a thread da última escrita


def esperar(segundos=5.0):
    """Espera a escrita em curso acabar. Para testes e ferramentas; o ciclo não usa."""
    if _escritor is not None:
        _escritor.join(segundos)


def de_excecao(e):
    """O motivo da lista para uma exceção que saiu de `executar`."""
    if not isinstance(e, ValueError):
        return "falha_ao_abrir"
    t = unicodedata.normalize("NFKD", str(e)).encode("ascii", "ignore").decode().lower()
    return next((m for trecho, m in _RECUSAS if trecho in t), "recusa_nao_classificada")


def _texto(e):
    """O texto da exceção sem URL assinada nem IP (`corretora.limpo`), curto."""
    nome = "" if isinstance(e, ValueError) else f"{type(e).__name__}: "
    return (nome + limpo(e))[:200]


def _utc(ts):
    try:
        return sp_para_ms(ts) if ts else None
    except (ValueError, TypeError):
        return None


class Registro:
    """O que UM ciclo do auto-trader viu. Desligado, todo método volta na primeira linha."""

    def __init__(self, cfg):
        self.ligado = str(cfg.get("grava_motivos", "0")) in ("1", "true", "True")
        self.linhas = {}                    # sinal_id -> linha; o primeiro motivo do ciclo vale
        self.fila = []                      # os sinais que o ciclo leu, para dar conta de todos
        self.posicoes = self.ordens = self.vagas_max = None
        if not self.ligado:
            return
        self._seguro(self._vagas, cfg)

    def _seguro(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except Exception as e:              # gravação nunca derruba o ciclo
            log(f"[G2] motivo não gravado: {type(e).__name__}: {str(e)[:120]}", "error")

    def _vagas(self, cfg):
        self.caminho = db.DB                # a escrita roda em outra thread: o banco é o de agora
        self.agora_ms = sp_para_ms(pd.Timestamp.now())
        self.vagas_max = int(float(cfg.get("auto_max_posicoes", 5)))
        with db.conectar() as con:
            self.posicoes = con.execute("SELECT COUNT(*) FROM posicoes WHERE status='aberta'").fetchone()[0]
            self.ordens = con.execute("SELECT COUNT(*) FROM ordens WHERE status='pendente'").fetchone()[0]

    def marcar(self, s, motivo, livres=None, filtro=None, detalhe=None, erro=None,
               tipo=None, ident=None, alcance="proprio", parada=None):
        if self.ligado:
            self._seguro(self._marcar, s, motivo, livres, filtro, detalhe, erro, tipo, ident,
                         alcance, parada)

    def _marcar(self, s, motivo, livres, filtro, detalhe, erro, tipo, ident, alcance, parada):
        if s["id"] in self.linhas:
            return
        if erro is not None:
            motivo, detalhe = de_excecao(erro), _texto(erro)
        visto = _utc(s.get("ts"))
        vela = s.get("vela_ms")
        self.linhas[s["id"]] = {
            "sinal_id": s["id"], "ativo": s.get("ativo"), "tf": s.get("tf"),
            "tipo": s.get("tipo"), "direcao": s.get("direcao"),
            "motivo": motivo, "alcance": alcance, "filtro": filtro, "parada": parada,
            "detalhe": detalhe,
            "fato_ms": vela if vela is not None else visto,
            # o `ts` do sinal é o início da varredura e pode vir antes do fecho da vela
            "disponivel_ms": max(visto, vela) if visto and vela else visto,
            "vagas_max": self.vagas_max,
            "vagas_livres": livres,
            "posicoes": self.posicoes, "ordens": self.ordens,
            "posicao_id": ident if tipo == "posicao" else None,
            "ordem_id": ident if tipo == "ordem" else None}

    def parar(self, motivo, filtro_da_fila):
        """O ciclo saiu antes da fila: todo sinal 'novo' ganha `motivo`, e o `filtro` que ele
        levaria. `filtro_da_fila` é uma fábrica, para a leitura do cooldown só existir ligada."""
        if self.ligado:
            self._seguro(self._parar, motivo, filtro_da_fila)

    def _parar(self, motivo, filtro_da_fila):
        filtro = filtro_da_fila()
        livres = max(self.vagas_max - self.posicoes - self.ordens, 0)
        with db.conectar() as con:
            novos = [dict(r) for r in con.execute("SELECT * FROM sinais WHERE status='novo'")]
        for s in novos:
            self.marcar(s, motivo, livres, filtro=filtro(s), alcance="so_fila")

    def na_fila(self, sinais):
        self.fila = sinais

    def fora_do_lote(self, lidos, livres):
        if self.ligado:
            self._seguro(self._fora_do_lote, lidos, livres)

    def _fora_do_lote(self, lidos, livres):
        ids = {s["id"] for s in lidos}
        with db.conectar() as con:
            for r in con.execute("SELECT * FROM sinais WHERE status='novo' AND id<?", (min(ids),)):
                self.marcar(dict(r), "fora_do_lote", livres)

    def resto(self, parada, vistos, livres):
        """Quem o laço não chegou a olhar, porque parou em `parada`."""
        if not self.ligado or parada is None:
            return
        for s in self.fila:
            if s["ativo"] in vistos:
                self.marcar(s, "mesmo_ativo", livres)
            elif parada in _GLOBAIS:
                self.marcar(s, parada, livres, alcance="so_fila")
            else:                           # a recusa foi de outro: este não foi avaliado
                self.marcar(s, "nao_avaliado", livres, alcance="nao_avaliado", parada=parada)

    def quebrou(self, erro):
        """O ciclo levantou no meio: o que já foi marcado vale, o resto fica sem avaliação."""
        if self.ligado:
            self._seguro(self._quebrou, erro)

    def _quebrou(self, erro):
        texto = _texto(erro)
        for s in self.fila:
            self.marcar(s, "nao_avaliado", detalhe=texto, alcance="nao_avaliado",
                        parada=ERRO_NO_CICLO)

    def gravar(self):
        """Escreve numa thread e espera no máximo `LIMITE_S`: disco lento não segura o ciclo."""
        if self.ligado and self.linhas:
            self._seguro(self._despachar)

    def _despachar(self):
        global _escritor
        if _escritor is not None and _escritor.is_alive():
            log("[G2] escrita anterior ainda em curso: motivos deste ciclo descartados", "error")
            return
        _escritor = threading.Thread(target=self._seguro, args=(self._gravar,),
                                     name="g2-motivos", daemon=True)
        _escritor.start()
        _escritor.join(LIMITE_S)

    def _gravar(self):
        linhas = list(self.linhas.values())
        con = sqlite3.connect(self.caminho, timeout=ESPERA_S)
        try:
            # Sem fsync nem checkpoint nesta conexão, para a trava de escrita durar pouco: quem
            # segue esperando por ela são as escritas do ciclo. O WAL não corrompe assim; numa
            # queda de energia somem só as últimas linhas daqui.
            con.execute("PRAGMA synchronous=NORMAL")
            con.execute("PRAGMA wal_autocheckpoint=0")
            with con:                       # uma transação por ciclo, só desta tabela
                for x in linhas:
                    x["agora"] = self.agora_ms
                    if con.execute("UPDATE candidatos SET n=n+1, ultima_ms=:agora WHERE "
                                   "sinal_id=:sinal_id AND motivo=:motivo AND filtro IS :filtro "
                                   "AND alcance=:alcance AND parada IS :parada", x).rowcount:
                        continue
                    con.execute(
                        "INSERT INTO candidatos(sinal_id,ativo,tf,tipo,direcao,motivo,alcance,"
                        "filtro,parada,detalhe,n,fato_ms,disponivel_ms,primeira_ms,ultima_ms,"
                        "vagas_max,vagas_livres,posicoes,ordens,posicao_id,ordem_id) VALUES("
                        ":sinal_id,:ativo,:tf,:tipo,:direcao,:motivo,:alcance,:filtro,:parada,"
                        ":detalhe,1,:fato_ms,:disponivel_ms,:agora,:agora,:vagas_max,"
                        ":vagas_livres,:posicoes,:ordens,:posicao_id,:ordem_id)", x)
        finally:
            con.close()
