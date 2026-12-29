"""[G5] Contexto do sinal do decisor de exaustão. Só gravação: nenhuma regra, tamanho, alvo ou tela
lê o que sai daqui (o veto do DVOL, `autotrader._dvol_alto`, só olha sinal de tendência).

  parede_4h, dvol_pct   as colunas que o sinal de tendência já grava e o do DX não gravava.
  d1_idade              há quantos dias FECHADOS seguidos o diário da moeda está no lado de hoje
                        (`virada.lado_d1`, o mesmo d1 do filtro). NULL sem lado (0) ou sem história.
  d1_idade_piso         1 = a sequência vai até o primeiro dia com d1 definido da janela de velas:
                        `d1_idade` é um mínimo, não a idade. 0 = idade exata.
  d1_amp_z, d1_amp_lado impulso de amplitude do mercado (`virada.amplitude_de`) sobre as moedas da
                        lista com o diário de hoje em cache. z NULL com menos de 8 moedas.
  d1_amp_n              quantas moedas entraram na conta do último dia: cache incompleto muda o valor.

**Sem rede.** O decisor roda no mesmo fio que marca stop e trailing, e uma requisição a mais ali
atrasa o ciclo. Por isso cada coluna sai do que o processo JÁ buscou (as velas de 4h e o DVOL que
a anotação da tendência deixou em cache); sem cache válido fica NULL, que é ausência de medição e
não zero. A conta é a mesma (`alvos.parede_r`, `dvol.percentil_de`).

A versão-sintoma, que não foi feita: chamar `signal_engine._anotar_parede` e `_anotar_dvol` no
sinal do DX. Dá a coluna cheia e põe duas requisições por moeda no caminho do sinal.
"""
import time

import alvos
import dvol
import tendencia
import virada
from logbot import log

_amp = None      # ((dia UTC, moedas com o diário em cache), leitura): a conta só refaz se mudar


def idade_d1(raw, agora_ms):
    """`(idade, piso)` do d1 das velas diárias cruas, só com vela fechada. `(None, None)` sem lado
    hoje (zona neutra) ou sem as velas do aquecimento."""
    s = virada.lado_d1(virada.diario(raw, agora_ms)["close"])
    if not len(s) or s[-1] not in (1.0, -1.0):
        return None, None
    n = 1
    while n < len(s) and s[-1 - n] == s[-1]:
        n += 1
    return n, int(len(s) - n <= virada.MIN_VELAS - 1)


def amplitude(ativos, agora_ms):
    """`virada.amplitude_de` sobre as moedas de `ativos` cujo diário de hoje já está em cache, ou
    None sem nenhuma. Nunca vai à rede."""
    global _amp
    crus = {a: tendencia.diario(a, agora_ms, buscar=False) for a in ativos}
    crus = {a: r for a, r in crus.items() if r is not None}
    if not crus:
        return None
    chave = (int(agora_ms // virada.DIA_MS), tuple(sorted(crus)))
    if not _amp or _amp[0] != chave:
        _amp = (chave, virada.amplitude_de(crus, agora_ms))
    return _amp[1]


def anotar(cfg, s, ativo, entrada_4h, ativos):
    """Preenche `s` se `grava_contexto_dx` estiver ligada. `entrada_4h` é a entrada do cache de
    velas do `signal_engine` para (ativo, "4h"), ou None; `ativos`, a lista da varredura. Nunca
    levanta: cada leitura cai sozinha."""
    if str(cfg.get("grava_contexto_dx")) not in ("1", "true", "True"):
        return
    agora_ms = time.time() * 1000
    try:
        # As mesmas condições com que o `_velas` serve do cache: vela em formação ainda aberta e
        # pelo menos as 310 que a anotação da tendência pede.
        if entrada_4h and agora_ms < entrada_4h["ate_ms"] and len(entrada_4h["raw"]) >= 310:
            s["parede_4h"] = alvos.parede_r(entrada_4h["raw"][-310:], s["direcao"], s["preco"],
                                            s["stop_sugerido"], agora_ms)
    except Exception as e:
        log(f"[G5] parede de {ativo} não calculada: {type(e).__name__}: {str(e)[:100]}")
    try:
        d = dvol.em_cache(agora_ms)
        if d:
            s["dvol_pct"] = d["pct"]
    except Exception as e:
        log(f"[G5] DVOL em cache ilegível: {type(e).__name__}: {str(e)[:100]}")
    try:
        raw = tendencia.diario(ativo, agora_ms, buscar=False)
        if raw is not None:
            s["d1_idade"], s["d1_idade_piso"] = idade_d1(raw, agora_ms)
    except Exception as e:
        log(f"[G5] idade do d1 de {ativo} não calculada: {type(e).__name__}: {str(e)[:100]}")
    try:
        u = amplitude(ativos, agora_ms)
        if u:
            s["d1_amp_z"], s["d1_amp_lado"], s["d1_amp_n"] = u["z"], u["lado"], u["n"]
    except Exception as e:
        log(f"[G5] amplitude do d1 não calculada: {type(e).__name__}: {str(e)[:100]}")
