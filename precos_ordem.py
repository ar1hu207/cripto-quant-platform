"""
[G4] Os preços que o bot TINHA na mão quando criou a ordem. Só gravação: nada aqui é lido por
regra nenhuma, e nada aqui vai à rede.

Cada lugar do bot que já recebe um preço deixa uma cópia na memória (`viu`, `viu_marks`). Na
criação da ordem, `foto` devolve a última cópia e a IDADE dela; o que nunca passou pelo processo
sai NULL. Último, compra e venda são do SPOT e vêm sempre da mesma leitura (ticker ou livro); o
mark é do perpétuo. A idade conta do instante em que o processo recebeu o dado.

A chave `grava_precos_ordem` liga a gravação; a cópia em memória existe sempre, porque não custa
I/O e sem ela a primeira ordem depois de ligar sairia vazia. Nada aqui levanta.
"""
import time

CHAVE = "grava_precos_ordem"
COLUNAS = "px_ultimo,px_bid,px_ask,px_idade_ms,px_mark,px_mark_idade_ms"
_VAZIO = (None,) * 6

_spot = {}          # ativo -> (monotonic, ultimo, compra, venda)
_mark = {}          # ativo -> (monotonic, mark)


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None          # 0 da corretora é "não há", não um preço


def viu(ativo, ultimo, compra=None, venda=None):
    """Uma leitura do spot. Os três saem dela; o que ela não trouxe fica vazio."""
    try:
        v = (_num(ultimo), _num(compra), _num(venda))
        if any(v):
            _spot[ativo] = (time.monotonic(), *v)
    except Exception:
        pass


def viu_marks(marks):
    """`{ativo: preço de marcação}`. Aceita o nome do perpétuo (`BTC/USDT:USDT`)."""
    try:
        for ativo, mark in marks.items():
            v = _num(mark)
            if v:
                _mark[str(ativo).split(":")[0]] = (time.monotonic(), v)
    except Exception:
        pass


def ligado(cfg):
    try:
        return str(cfg.get(CHAVE, "0")) in ("1", "true", "True")
    except Exception:
        return False


def foto(cfg, ativo):
    """Os seis valores de `COLUNAS`, na ordem. Chave desligada: seis vazios."""
    if not ligado(cfg):
        return _VAZIO
    try:
        agora = time.monotonic()
        s, m = _spot.get(ativo), _mark.get(ativo)
        spot = (*s[1:], int((agora - s[0]) * 1000)) if s else _VAZIO[:4]
        mark = (m[1], int((agora - m[0]) * 1000)) if m else _VAZIO[:2]
        return (*spot, *mark)
    except Exception:
        return _VAZIO
