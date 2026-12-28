# -*- coding: utf-8 -*-
"""[G3] O candidato que a varredura barra por nota, ADX ou número de fatores. SÓ GRAVAÇÃO: nada
aqui é lido por regra nenhuma. Chave `grava_barrados`, desligada em `db.CONFIG_PADRAO`.

A causa: esse candidato não deixava rastro, e sem ele não há como medir se o corte barra o
sinal certo.

Vai para a tabela `sinais_barrados`, no arquivo próprio de `gravacao.py`, e NÃO para `sinais`.
Lá ele bloquearia sinal válido no dedupe (`signal_engine._repetido`), apareceria na aba Motor,
contaria como "passou" no placar do portão de fluxo e mudaria o `atr_rel`, inclusive na versão
anterior do código, que não conhece marca nenhuma: nenhum `status` esconde a linha.

RESUMO, pela regra do dedupe e olhando só esta tabela: o mesmo ativo+gráfico+tipo, dentro da
janela do gráfico, só grava de novo se mudar o lado ou a nota em 10 ou mais.

RETENÇÃO de `RETENCAO_DIAS`: o teto (uma linha por moeda, gráfico e vela, o caso de a nota
oscilar sempre) passa de 200 MB por ano por conta. Quem quiser a série inteira copia antes.

CONTEXTO: as colunas de anotação de `sinais`, lidas SÓ do que o processo já tem em memória.
Este módulo não faz pedido de rede nenhum; o que não está guardado sai NULL (nunca zero).
`nota`, `dx` e `fluxo_comprador` saem sempre NULL: os dois primeiros pedem rede ou são de outro
decisor, e o book não chega a ser lido (nota, ADX e fatores barram antes).

DESFECHO: não é calculado no servidor (seria um pedido de velas por linha). A linha guarda o
que `signal_engine._desfecho` lê (`direcao`, `preco`, `stop_sugerido`, `vela_ms`).

Horas em UTC, ms: `fato_ms` o fecho da vela do sinal, `disponivel_ms` o início da varredura que
o viu (nunca antes do fecho), `lido_ms` a leitura.

Garantias: falha aqui vai para o log e a varredura segue; a escrita é só enfileirada.
"""
import time

import db
import dvol
import gravacao
import tendencia
import termometro
import virada
import alvos
from corretora import sp_para_ms
from logbot import log

MOTIVOS = ("nota", "adx", "fatores")        # lista FECHADA, a mesma em todas as contas
RETENCAO_DIAS = 300                         # teto guardado: ~170 MB por conta

# as de `sinais` (menos `ts`, `status` e o desfecho), mais `adx`, `n_fatores`, `motivo` e as horas
_COLUNAS = (
    "ativo TEXT", "tf TEXT", "tipo TEXT", "direcao TEXT", "conviccao REAL", "motivos TEXT",
    "preco REAL", "stop_sugerido REAL", "vela_ms INTEGER", "adx REAL", "n_fatores INTEGER",
    "motivo TEXT", "rejeicao TEXT", "fluxo_comprador REAL", "rsi_d1 REAL", "ret7_d1 REAL",
    "ret1_d1 REAL", "atr_rel REAL", "parede_4h REAL", "dvol_pct REAL", "vol_rel REAL",
    "nota REAL", "fase_d1 TEXT", "marcas_d1 TEXT", "fg INTEGER", "primaria TEXT",
    "funding30 REAL", "z_sardinha REAL", "z_baleia REAL", "dx TEXT", "fato_ms INTEGER",
    "disponivel_ms INTEGER", "lido_ms INTEGER")
NOMES = tuple(c.split()[0] for c in _COLUNAS)
TABELA = gravacao.Tabela("sinais_barrados", ", ".join(_COLUNAS),
                         indices=(("ativo", "tf", "tipo"), ("lido_ms",)))

# (arquivo, ativo, tf, tipo) -> (vela, lado, nota) já entregue. A varredura de 60 s relê a mesma
# vela fechada dezenas de vezes; sem isto cada releitura iria à fila para o resumo descartar.
_vistos = {}
_VISTOS_MAX = 500


def _verdade(v):
    return str(v) in ("1", "true", "True")


def _hoje(ent, agora_ms):
    """O valor de um cache `(dia UTC, valor, ...)` se for o de hoje, senão None."""
    return ent[1] if ent and ent[0] == int(agora_ms // tendencia.DIA_MS) else None


def _diario(x, c):
    raw = tendencia.diario(x["ativo"], c["agora_ms"], buscar=False)
    if raw is None:
        return
    ctx = tendencia.contexto_de(raw, c["agora_ms"])
    x["rsi_d1"], x["ret7_d1"], x["ret1_d1"] = ctx["rsi"], ctx["ret7"], ctx.get("ret1")
    lt = virada.do_dia(x["ativo"], c["agora_ms"], buscar=False)
    if lt:
        x["fase_d1"] = lt["fase"]
        if lt["marcas"] is not None:
            x["marcas_d1"] = "".join(lt["marcas"])


def _guardadas(c, ativo, tf):
    """As velas em cache de `signal_engine._velas`, só se a vela em formação não fechou."""
    ent = c["velas"].get((ativo, tf))
    return ent["raw"] if ent and c["agora_ms"] < ent["ate_ms"] else None


def _parede(x, c):
    raw = _guardadas(c, x["ativo"], "4h")
    if raw:
        x["parede_4h"] = alvos.parede_r(raw[-310:], x["direcao"], x["preco"], x["stop_sugerido"],
                                        c["agora_ms"])


def _volume(x, c):
    r5, r1h = _guardadas(c, x["ativo"], "5m"), _guardadas(c, x["ativo"], "1h")
    if r5 and r1h:
        x["vol_rel"] = c["volume"](r5, r1h, c["agora_ms"])


def _mercado(x, c):
    ent = dvol._cache.get("btc")
    d = _hoje(ent, c["agora_ms"])
    x["dvol_pct"] = d["pct"] if d else None
    fg = termometro._fg
    if fg["ok"] and fg["v"] and time.monotonic() - fg["t"] <= termometro.FG_TTL_S:
        x["fg"] = fg["v"]["valor"]
    prim = _hoje(termometro._dcache.get(("prim", "BTC/USDT")), c["agora_ms"])
    x["primaria"] = prim["estado"] if prim else None
    x["funding30"] = _hoje(termometro._dcache.get(("f30", x["ativo"])), c["agora_ms"])
    sim = termometro._simbolo(x["ativo"])
    with termometro._zlock:
        sard = dict(termometro._zcache.get((sim, termometro.SARDINHA)) or {})
        top = dict(termometro._zcache.get((sim, termometro.BALEIA)) or {})
    if sard:
        x["z_sardinha"] = termometro.z_de(sard, x["vela_ms"])
        x["z_baleia"] = termometro.z_de(termometro.baleia_de(sard, top), x["vela_ms"])


def _agitacao(x, c):
    """Só leitura de `sinais` no `trading.db`: a mesma conta do sinal normal."""
    with db.conectar() as con:
        x["atr_rel"] = c["agitacao"](con, x, x["ativo"], x["tf"])


def _anotar(x, c):
    for nome, fn in (("diário", _diario), ("parede", _parede), ("volume", _volume),
                     ("mercado", _mercado), ("agitação", _agitacao)):
        try:                                    # cada leitura cai sozinha
            fn(x, c)
        except Exception as e:
            log(f"[G3] {nome} de {x['ativo']} sem anotação: {type(e).__name__}: {str(e)[:100]}")


class Registro:
    """O que UMA varredura barrou. Desligado, todo método volta na primeira linha."""

    def __init__(self, cfg):
        self.ligado = _verdade(cfg.get("grava_barrados", "0"))
        self.reversao = _verdade(cfg.get("reversao_ativa", "0"))
        self.candidatos = []

    def ver(self, s, rejeicao):
        """Guarda o candidato se quem o barrou foi nota, ADX ou fatores. A reversão desligada
        não entra: ali o que barra é a chave, e nenhum corte a deixaria abrir."""
        if (self.ligado and s.get("barrado_por") in MOTIVOS
                and (self.reversao or s.get("tipo") != "reversao")):
            self.candidatos.append((s, rejeicao))

    def gravar(self, ts, lido, velas, agitacao, volume, janela_min):
        """Entrega a varredura à fila de `gravacao`, um trabalho só. `ts` é o início da varredura
        e `lido` o agora, no formato do banco; `velas`, `agitacao`, `volume` e `janela_min` são
        os de `signal_engine` (que importa este módulo)."""
        if not self.candidatos:
            return
        try:
            c = {"velas": velas, "agitacao": agitacao, "volume": volume,
                 "agora_ms": time.time() * 1000}     # a idade dos caches é a do relógio deles
            self._entregar(ts, lido, c, janela_min)
        except Exception as e:                  # gravação nunca derruba a varredura
            log(f"[G3] barrados não gravados: {type(e).__name__}: {str(e)[:120]}", "error")

    def _entregar(self, ts, lido, c, janela_min):
        destino, inicio = gravacao.caminho(), sp_para_ms(ts)
        linhas, chaves = [], {}
        for s, rejeicao in self.candidatos:
            chave = (destino, s["ativo"], s["tf"], s["tipo"])
            valor = (s.get("vela_ms"), s["direcao"], s["conviccao"])
            if _vistos.get(chave) == valor:
                continue
            x = dict.fromkeys(NOMES)
            x.update({k: v for k, v in s.items() if k in x})
            x.update(motivo=s["barrado_por"], rejeicao=rejeicao, fato_ms=x["vela_ms"],
                     disponivel_ms=max(inicio, x["vela_ms"] or inicio),
                     lido_ms=sp_para_ms(lido))
            _anotar(x, c)
            linhas.append((x, janela_min(s["tf"]) * 60_000))
            chaves[chave] = valor
        if linhas and gravacao.enfileirar(TABELA, lambda con: _inserir(con, linhas)):
            if len(_vistos) >= _VISTOS_MAX:
                _vistos.clear()
            _vistos.update(chaves)


_INSERT = (f"INSERT INTO sinais_barrados({','.join(NOMES)}) "
           f"VALUES({','.join(':' + n for n in NOMES)})")


def _inserir(con, linhas):
    corte = linhas[-1][0]["lido_ms"] - RETENCAO_DIAS * tendencia.DIA_MS
    con.execute("DELETE FROM sinais_barrados WHERE lido_ms < ?", (corte,))
    for x, janela_ms in linhas:
        ult = con.execute(
            "SELECT direcao, conviccao FROM sinais_barrados WHERE ativo=? AND tf=? AND tipo=? "
            "AND lido_ms >= ? ORDER BY id DESC LIMIT 1",
            (x["ativo"], x["tf"], x["tipo"], x["lido_ms"] - janela_ms)).fetchone()
        if ult is None or ult[0] != x["direcao"] or abs(x["conviccao"] - ult[1]) >= 10:
            con.execute(_INSERT, x)
