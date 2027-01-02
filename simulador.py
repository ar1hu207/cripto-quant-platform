"""
Sprint 2 - Motor de simulação. Transforma um sinal confirmado em posição simulada
no preço REAL ao vivo, com alavancagem, taxa, funding e LIQUIDAÇÃO. Persiste no banco.
Dinheiro fictício; preço de verdade.
"""
import contextvars
import json
import math
import threading
import time
from datetime import datetime

import pandas as pd

import db
import alertas
import push                         # [PUSH-1] notificacao nativa no celular (no-op sem chave)
import alvos                        # [TP-1] take profit por estrutura (suporte/resistência + Fibo)
import mercado                      # [F-11] `mercado.precos`: 1 request por LISTA de ativos
from logbot import log

ex = mercado.ex_spot                # [memoria] o cliente do processo, nao uma copia (~110 MB cada)
ex_fut = mercado.ex_fut             # funding (perp)

# [NOITE-1] O relógio de quem fecha. Fora da recuperação da lacuna é `pd.Timestamp.now()`, como
# sempre foi. Dentro dela é o minuto da vela que está sendo repassada: um stop que bateu às 23:14
# fecha com `fechado_em` 23:14, e é até 23:14 que o funding é cobrado -- e não às 07:36, quando o
# servidor voltou. É ContextVar e não global porque o fechamento manual da API roda em outra
# thread ao mesmo tempo: um global vazaria a hora da madrugada para o clique do operador.
_relogio = contextvars.ContextVar("relogio_simulador", default=None)


def _agora():
    v = _relogio.get()
    return v if v is not None else pd.Timestamp.now()
LIQ_BUFFER = 0.9   # liquida quando a perda chega a ~90% da margem (buffer de manutenção)
_abrir_lock = threading.Lock()   # serializa aberturas concorrentes (worker + API) — evita TOCTOU no teto

# Saúde da marcação, no mesmo padrão do signal_engine.ultimo_scan: sem isto, uma posição
# que deixou de ser marcada (rede caída) fica sem stop/trailing/liquidação em SILÊNCIO —
# o painel segue mostrando o último preço bom como se fosse o de agora.
ultima_marcacao = {"ts": None, "total": 0, "ok": 0, "falhas": 0, "ultimo_erro": None}

# [P2-10] Saúde da MEDIÇÃO de funding. Cumulativo de propósito — ao contrário de
# ultima_marcacao, que zera a cada ciclo: funding é medido uma vez por FECHAMENTO, não a
# cada ciclo. Um contador que zerasse esconderia exatamente o caso que motivou o card (o
# geo-bloqueio 451, em que TODO fechamento falha e o painel seguiria dizendo "0 erros").
funding_medicao = {"medidos": 0, "falhas": 0, "ultimo_erro": None, "ultimo_erro_ts": None}


_cfg_avisado = set()      # (chave, valor) já reclamados — evita um log por poll de 3s


def _cfg_float(cfg, chave, padrao):
    """Lê um float da config sem explodir. DEFESA EM PROFUNDIDADE do [P1-8]: a validação
    de verdade é na entrada (POST /config), mas lixo já gravado no banco antes dela — ou
    por um caminho que a contorne — não pode transformar guarda_risco() em ValueError e
    derrubar /estado e o ciclo do worker. Default do consumidor + aviso é degradação;
    exceção aqui é indisponibilidade total."""
    v = cfg.get(chave, padrao)
    try:
        return float(v)
    except (TypeError, ValueError):
        marca = (chave, str(v))
        if marca not in _cfg_avisado:
            if len(_cfg_avisado) > 200:
                _cfg_avisado.clear()
            _cfg_avisado.add(marca)
            log(f"config inválida: {chave}={v!r} — usando o padrão {padrao}", "error")
        return float(padrao)


def _funding_custo(ativo, aberto_em, fechado_em, direcao, nocional):
    """Funding pago (LONG) / recebido (SHORT) entre abertura e fechamento. Negativo = custo.
    LONG paga funding>0; SHORT recebe. Conta só os settlements no intervalo (8h).

    [P2-10] Devolve **None quando não foi possível MEDIR** — que não é a mesma coisa que
    medir zero. O `except: return 0.0` de antes fundia os dois casos e gravava a falha no
    banco como se fosse número: com o 451 em produção, todo trade saía com funding=0 e
    ninguém tinha como saber. Quem chama decide o que fazer com o None; o que não pode é
    o não-medido virar zero silencioso."""
    try:
        # str(pd.Timestamp.now()) é naive LOCAL; converte p/ UTC ms (= base dos ts da Binance)
        ini = int(pd.Timestamp(aberto_em).to_pydatetime().astimezone().timestamp() * 1000)
        fim = int(pd.Timestamp(fechado_em).to_pydatetime().astimezone().timestamp() * 1000)
        hist = ex_fut.fetch_funding_rate_history(ativo, since=ini, limit=500)
        soma = sum(h["fundingRate"] for h in hist if ini <= h["timestamp"] <= fim)
        d = 1 if direcao == "LONG" else -1
        funding_medicao["medidos"] += 1
        return -d * soma * nocional
    except Exception as e:
        funding_medicao["falhas"] += 1
        funding_medicao["ultimo_erro"] = f"{ativo}: {type(e).__name__}: {str(e)[:140]}"
        funding_medicao["ultimo_erro_ts"] = str(pd.Timestamp.now())
        log(f"funding falhou {ativo}: {type(e).__name__}: {e}", "warning")
        return None


def preco_ao_vivo(ativo):
    return float(ex.fetch_ticker(ativo)["last"])


# [F-11] Guardado no import para que `_precos_em_lote` saiba se ainda é ele que manda no preço.
_preco_ao_vivo_original = preco_ao_vivo


def _precos_em_lote(ativos):
    """[F-11] Preço de VÁRIOS ativos num request só. `{}` quando não dá — e aí quem chama cai
    no `preco_ao_vivo` por ativo, que é o comportamento de sempre.

    `mercado.precos` já existia, com batch (`fetch_tickers`, 1 request pela lista) e cache de
    5 s por ativo, e o caminho da marcação simplesmente não a usava: eram N `fetch_ticker`
    sequenciais para N posições, a cada 15 s, 24/7.

    **A checagem de identidade não é paranoia — é a paridade.** `preco_ao_vivo` é o ponto que
    `pesquisa/backtest_portfolio.py` substitui para alimentar o backtest com a barra do candle
    corrente (`Ambiente._trocar`), e esse backtest é de CARTEIRA: tem vários ativos abertos ao
    mesmo tempo, que é exatamente quando o lote valeria a pena. Sem esta guarda, `atualizar()`
    dentro de um backtest iria buscar o preço de mercado de HOJE para marcar uma posição de
    2024 — olhar o futuro, e pior, silenciosamente. A regra que fica: o lote é uma otimização
    DE `preco_ao_vivo`; quem trocou `preco_ao_vivo` trocou a fonte de preço, e o lote sai de
    cena. Vale igual para as fixtures de teste, que substituem a mesma função.

    A falha vira `{}` e não exceção porque o lote está FORA do try por posição do `atualizar()`
    ([P1-1]): uma cotação em lote que explodisse ali derrubaria a vigilância de stop/trailing/
    liquidação de todas as posições de uma vez — que é precisamente o que aquele invariante
    existe para impedir.
    """
    if preco_ao_vivo is not _preco_ao_vivo_original:   # fonte de preço trocada: o lote não manda
        return {}
    ativos = list(dict.fromkeys(a for a in ativos if a))
    if len(ativos) < 2:                                # 1 ativo: o lote não economiza request
        return {}
    try:
        return {a: float(p) for a, p in mercado.precos(ativos).items() if p}
    except Exception as e:                             # degrada para o caminho por posição
        log(f"[F-11] lote de precos falhou ({len(ativos)} ativos): {type(e).__name__}: {e}",
            "warning")
        return {}


def _preco_liquidacao(entrada, d, lev):
    """Movimento adverso que zera a margem ~= LIQ_BUFFER/lev. d=1 long, d=-1 short."""
    if not lev:
        return 0.0
    return entrada * (1 - d * (LIQ_BUFFER / lev))


def _liq_antes_do_stop(entrada, stop, alavancagem, d):
    """[P1-12] A liquidação alcança a entrada ANTES do stop? Devolve `(dist_stop, dist_liq)`
    em fração da entrada quando sim, e `None` quando a geometria é sadia — ou quando não há
    o que medir (sinal sem stop, stop na entrada, entrada/alavancagem degeneradas).

    Mede chamando `_preco_liquidacao` em vez de repetir `LIQ_BUFFER/lev`: o modelo de
    liquidação é UM, e uma cópia da fórmula aqui divergiria dele um dia. É o mesmo argumento
    que `autotrader._cap_geometrico` usa para ler o `LIQ_BUFFER` daqui em vez de escrever 0,9.

    `d` entra porque a liquidação é do lado da posição; a DISTÂNCIA é simétrica, então o
    resultado não depende dele — passá-lo é o que mantém a chamada honesta se o modelo
    deixar de ser simétrico um dia."""
    if not entrada or not stop or not alavancagem:
        return None
    dist_stop = abs(entrada - stop)
    dist_liq = abs(entrada - _preco_liquidacao(entrada, d, alavancagem))
    if dist_liq > dist_stop:                          # liquidação atrás do stop: geometria sadia
        return None
    return dist_stop / entrada, dist_liq / entrada


def _pnl(pos, preco_saida, cfg=None):
    """[F-12] `cfg` entra por parâmetro para que o LAÇO de marcação não reabra o banco.

    `db.get_config()` é uma conexão SQLite nova, um `PRAGMA journal_mode=WAL`, um SELECT da
    tabela inteira e um commit — por posição, a cada 15 s, para ler UM número (`taxa_por_lado`)
    que não muda dentro do ciclo. `atualizar()` já lê a config uma vez, pelo mesmo motivo que o
    `_trailing_cfg` existe: todas as posições de um ciclo marcadas sob a MESMA política.

    `None` continua abrindo o banco, e isso não é preguiça: `fechar()` é chamado de fora do
    ciclo (API, pânico, auto-trader) e ali a config de agora é a certa. A versão-sintoma seria
    memoizar `get_config()` num cache global de N segundos — barateava o mesmo laço e de quebra
    deixava o `POST /config` demorar para valer em TODO o resto do sistema, que é afrouxar uma
    garantia de config para pagar um problema de laço.
    """
    if not pos["entrada"] or not pos["alavancagem"]:            # guard divisão por zero
        return 0.0, 0.0, 0.0
    d = 1 if pos["direcao"] == "LONG" else -1
    move = d * (preco_saida / pos["entrada"] - 1)               # retorno do ATIVO a favor
    bruto = pos["valor_reais"] * pos["alavancagem"] * move      # P&L em R$ (alavancado)
    # [EX-1] Entrada e saida sao cobradas SEPARADAS. A saida e sempre `taxa_por_lado` (taker):
    # stop e trailing sao ordem a mercado por natureza -- quando o preco vira contra, nao da para
    # pendurar limite e torcer. A ENTRADA e a que pode ter sido maker, e quanto ela custou esta
    # gravado NA POSICAO (`taxa_entrada`), nao na config: as duas convivem enquanto posicoes
    # abertas a mercado ainda estao vivas, e cobrar a taxa de hoje sobre a entrada de ontem
    # inventaria lucro que nao houve. NULL = entrou a mercado.
    t_saida = _cfg_float(db.get_config() if cfg is None else cfg, "taxa_por_lado", 0.0005)
    try:
        t_entrada = pos["taxa_entrada"]
    except (KeyError, IndexError):
        t_entrada = None
    t_entrada = t_saida if t_entrada is None else float(t_entrada)
    taxa = (t_entrada + t_saida) * pos["valor_reais"] * pos["alavancagem"]
    pnl = bruto - taxa
    if pnl < -pos["valor_reais"]:                              # não perde mais que a margem
        pnl = -pos["valor_reais"]
    return pnl, taxa, move


def _risco_posicao(valor_reais, alavancagem, entrada, stop, direcao=None):
    """Risco-até-o-stop de uma posição (perda se o stop bater), capado pela margem —
    se a liquidação vem antes do stop, a perda real é a margem inteira.

    Com `direcao` (LONG/SHORT) é a PERDA possível: stop no zero a zero ou do lado do lucro
    devolve 0, porque se ele bater a posição fecha sem perda. É assim que os tetos somam o que
    está aberto (`guarda_risco`, `_checar_tetos`). Sem `direcao` é a distância, `abs()`: é o
    risco da ABERTURA (tamanho, `risco_inicial`, R), onde o stop está sempre do lado da perda.

    Por que o teto passa `direcao`: com `abs()` um stop que o trailing ou o TP já puseram no
    lucro contava como risco, e quanto mais a posição andava, mais "risco" ela ocupava. Em
    05/12 a D tinha risco real 0 e o teto via 706 contra 451: nenhuma entrada no dia."""
    valor_reais = valor_reais or 0
    if not stop or not entrada:                       # sem stop -> perda máxima = a margem
        return valor_reais
    if direcao in ("LONG", "SHORT"):
        perda = (entrada - stop) if direcao == "LONG" else (stop - entrada)
        if perda <= 0:                                # stop no zero a zero ou no lucro
            return 0.0
        sd = perda / entrada
    else:
        sd = abs(entrada - stop) / entrada
    return min(valor_reais * alavancagem * sd, valor_reais)


def guarda_risco():
    """Proteção de drawdown. (1) Trava diária: bloqueia novos trades se a perda do DIA
    (variação do equity vs INÍCIO DO DIA, ou o fechamento anterior: `trava_base`) bater o limite. (2) Teto de risco aberto: limita
    a soma do risco-até-o-stop das posições abertas. É o 'único alfa garantido'."""
    cfg = db.get_config()
    lim = _cfg_float(cfg, "limite_perda_dia", 0.05)
    lim_ab = _cfg_float(cfg, "risco_aberto_max", 0.10)
    hoje = str(pd.Timestamp.now().date())
    with db.conectar() as con:
        # UM retrato só. A banca era lida em outra conexão (`db.get_banca()`), antes desta: um
        # fechamento com lucro que caísse entre as duas leituras somava a banca VELHA ao unreal já
        # SEM a posição, o lucro sumia da conta, `pnl_dia` saía negativo e a trava (sticky até a
        # virada, com push) disparava sem perda nenhuma. O `/estado` chama isto a cada 3 s
        # enquanto o worker fecha. O BEGIN faz todos os SELECT abaixo lerem o mesmo instante.
        con.execute("BEGIN")
        banca = dict(con.execute("SELECT * FROM banca WHERE id=1").fetchone())
        unreal = con.execute("SELECT COALESCE(SUM(pnl),0) FROM posicoes WHERE status='aberta'").fetchone()[0] or 0
        margem = con.execute("SELECT COALESCE(SUM(valor_reais),0) FROM posicoes WHERE status='aberta'").fetchone()[0] or 0
        abertas = [dict(r) for r in con.execute("SELECT valor_reais,alavancagem,entrada,stop,direcao "
                                                 "FROM posicoes WHERE status='aberta'")]
        realizado = con.execute("SELECT COALESCE(SUM(pnl_reais),0) FROM trades "
                                "WHERE substr(fechado_em,1,10)=?", (hoje,)).fetchone()[0] or 0
        eqrow = con.execute("SELECT equity_total FROM equity WHERE substr(ts,1,10)=? "
                            "ORDER BY rowid ASC LIMIT 1", (hoje,)).fetchone()
        ant = None
        if str(cfg.get("trava_base", "abertura")).strip().lower() == "fechamento":
            ant = con.execute("SELECT equity_total FROM equity WHERE ts<? "
                              "ORDER BY ts DESC LIMIT 1", (hoje,)).fetchone()
    equity_atual = banca["atual"] + unreal
    equity_inicio = eqrow["equity_total"] if eqrow else equity_atual    # baseline do dia (vs início do dia)
    # [TB-1] `trava_base=fechamento`: a trava conta do último patrimônio gravado ANTES de hoje. Com
    # o servidor desligado à noite, a primeira leitura do dia já nasce com a perda da madrugada
    # dentro, e ela não contava para o limite. Vale o MAIOR dos dois, para a chave só apertar: numa
    # noite de lucro o fechamento é menor, e usá-lo deixaria perder mais do que hoje. O teto de
    # risco aberto (abaixo) segue na primeira leitura: com a base maior ele SUBIRIA.
    base = max(equity_inicio, ant["equity_total"]) if ant else equity_inicio
    pnl_dia = equity_atual - base
    limite_rs = base * lim
    risco_aberto = sum(_risco_posicao(p["valor_reais"], p["alavancagem"], p["entrada"], p["stop"], p["direcao"])
                       for p in abertas)
    teto_ab = equity_inicio * lim_ab if lim_ab > 0 else None            # <=0 => sem teto
    # trava STICKY: uma vez acionada no dia, fica travada até a virada (não destrava se o unreal recupera)
    # `pnl_dia < 0` só muda o caso `limite_perda_dia=0`, que o catálogo documenta como "trava no
    # primeiro centavo de PERDA": sem ele, `0 <= -0` travava o dia sem perda nenhuma, na primeira
    # leitura. Com limite > 0 a segunda condição já implica a primeira, e nada afrouxa.
    tripou = pnl_dia < 0 and pnl_dia <= -limite_rs
    trava_em = cfg.get("trava_dia_em", "")
    if tripou and trava_em != hoje:
        db.set_config("trava_dia_em", hoje)        # marca o dia (idempotente: só na 1a vez)
        trava_em = hoje
        # [PUSH-1] só aqui, na virada para travado: o `trava_em != hoje` acima já garante uma vez
        # por dia. O aviso vem DEPOIS de gravar a trava e `avisar` nunca levanta: não toca na guarda.
        push.avisar(*push.msg_trava(pnl_dia, limite_rs), "#apollo", f"trava-{hoje}",
                    tipo="trava")
    trava_dia = tripou or (trava_em == hoje)
    return {"pnl_dia": round(pnl_dia, 2), "realizado_hoje": round(realizado, 2),
            "limite_rs": round(limite_rs, 2), "limite_pct": round(lim * 100, 1),
            "trava_dia": trava_dia, "margem_aberta": round(margem, 2),
            "n_abertas": len(abertas),
            "risco_aberto_rs": round(risco_aberto, 2),
            "risco_aberto_max_rs": round(teto_ab, 2) if teto_ab is not None else None,
            "risco_aberto_pct": round(lim_ab * 100, 1),
            "teto_aberto": (teto_ab is not None) and (risco_aberto >= teto_ab)}


def _positivo(x):
    """Número finito e > 0. `x <= 0` sozinho deixa NaN passar (toda comparação com NaN é falsa),
    e a posição nascia com `valor_reais` NaN: os tetos não a viam e o `fechar()` não a fechava.
    Aqui, e não só na rota, porque `abrir()` e `colocar_ordem()` são os pontos por onde todo
    fluxo passa (manual, auto-trader, script)."""
    try:
        return math.isfinite(float(x)) and float(x) > 0
    except (TypeError, ValueError):
        return False


# Faixa de alavancagem que EXISTE: 1x é posição sem alavancagem e 125x é o máximo que a Binance
# Futures oferece em qualquer par. Não é política de risco (essa é a config do dono, que aperta
# bem antes: o catálogo limita `alavancagem_padrao` e `auto_lev_max` a 50x); é o limite físico,
# e mora aqui pelo mesmo motivo do [P1-12]: `abrir()` e `colocar_ordem()` são os únicos pontos
# por onde TODO fluxo passa. A geometria stop × liquidação sozinha não cobre isto: com stop a
# 0,05% da entrada ela deixa passar 1.800x, e 0,5x nem alavancagem é.
LEV_MIN, LEV_MAX = 1.0, 125.0


def _validar_entrada(valor_reais, alavancagem):
    """Os parâmetros que o chamador escolhe, validados no ponto por onde todo fluxo passa."""
    if not _positivo(valor_reais) or not _positivo(alavancagem):   # degenerada, ÷0, NaN
        raise ValueError("valor de entrada e alavancagem devem ser > 0")
    if not LEV_MIN <= float(alavancagem) <= LEV_MAX:
        raise ValueError(f"alavancagem {float(alavancagem):g}x fora da faixa que a corretora "
                         f"oferece ({LEV_MIN:g}x a {LEV_MAX:g}x)")


def _auto_ligado(con):
    r = con.execute("SELECT valor FROM config WHERE chave='auto_trade'").fetchone()
    return bool(r) and str(r["valor"]).strip().lower() in ("1", "true")


def _checar_tetos(con, g, valor_reais, risco_novo, exp_max, exige_auto=False):
    """Os tetos de uma entrada nova, para os DOIS caminhos (mercado e post-only). Levanta
    ValueError com o motivo; não devolve nada.

    Roda DENTRO do `_abrir_lock` e na transação do claim, e ANTES dele: recusa por teto não
    pode consumir o sinal (CLAUDE.md §2). Era o mesmo bloco escrito duas vezes, em `abrir()` e
    em `colocar_ordem()`; uma regra nova de teto tinha de ser lembrada nos dois, e a regra da
    banca abaixo é exatamente o tipo de coisa que entraria num só.

    [EX-1] Ordem pendente conta como se já fosse posição: doze ordens que enchem no mesmo
    minuto são doze posições, e um teto que só olha o que já abriu autoriza a exposição que
    ele mesmo proíbe.

    `exige_auto` é para quem abre EM NOME do bot: o `auto_trade` é relido aqui, dentro do lock,
    porque o `/panico` o desliga sob este mesmo lock. Sem a releitura, um ciclo do bot que já
    tinha lido `auto_trade=1` e estava na rede abria posição DEPOIS do pânico, e o pânico não
    volta para fechar o que nasceu depois dele.
    """
    # [PQ-1] Parada de queda em vigor: ninguém abre, nem o bot nem o dono pelo painel. Lido aqui,
    # sob o `_abrir_lock`, porque é sob ele que `parada.verificar` grava a marca.
    p = con.execute("SELECT valor FROM config WHERE chave='parada_queda_em'").fetchone()
    if p and str(p["valor"] or "").strip():
        raise ValueError("trava da parada de queda — a conta não abre até ser liberada no servidor")
    if exige_auto and not _auto_ligado(con):
        raise ValueError("auto-trader desligado durante o ciclo — entrada do bot cancelada")
    abertas = ([dict(r) for r in con.execute("SELECT valor_reais,alavancagem,entrada,stop,direcao "
                                             "FROM posicoes WHERE status='aberta'")]
               + _pendentes(con))
    banca_atual = con.execute("SELECT atual FROM banca WHERE id=1").fetchone()["atual"]
    if g["risco_aberto_max_rs"] is not None:              # teto de risco-até-o-stop (recalc dentro do lock)
        risco_ja = sum(_risco_posicao(p["valor_reais"], p["alavancagem"], p["entrada"], p["stop"],
                                      p["direcao"]) for p in abertas)
        if risco_ja + risco_novo > g["risco_aberto_max_rs"]:
            raise ValueError(f"teto de risco aberto — exposição passaria o limite "
                             f"(R${risco_ja:.2f} + R${risco_novo:.2f} > R${g['risco_aberto_max_rs']:.2f})")
    margem_ab = sum((p["valor_reais"] or 0) for p in abertas)
    if exp_max > 0 and margem_ab + valor_reais > banca_atual * exp_max:   # teto de MARGEM configurado
        raise ValueError(f"teto de margem — exposição (R${margem_ab + valor_reais:.2f}) passaria "
                         f"{exp_max * 100:.0f}% da banca (R${banca_atual * exp_max:.2f})")
    # `exposicao_max=0` desliga o teto de CONFIGURAÇÃO ("0 = sem teto"), não a aritmética: margem
    # é dinheiro que a conta tem de ter. Sem esta linha, com o teto desligado dava para abrir
    # R$5.000 de margem numa banca de R$1.000. Com o teto ligado (≤ 100%) ela nunca morde.
    if margem_ab + valor_reais > banca_atual:
        raise ValueError(f"teto de margem — a margem somada (R${margem_ab + valor_reais:.2f}) "
                         f"passaria a banca inteira (R${banca_atual:.2f})")


def _em_corretora(cfg):
    """[LIVE-3] Esta conta executa numa corretora (config `corretora` diferente de `papel`)?
    Lido da config que quem chama JÁ leu: os pontos de despacho não abrem o banco de novo."""
    return str(cfg.get("corretora") or "papel").strip().lower() != "papel"


def _so_papel(cfg, quem):
    """[LIVE-3] `abrir()` e `colocar_ordem()` são o caminho do PAPEL: a posição nasce do preço
    que este processo viu, sem ordem em lugar nenhum. Numa conta de corretora isso é uma linha
    no livro para uma posição que não existe lá, contando em teto e em trava. A entrada dela é
    `executar()`, que despacha para `execucao.executar`. Recusa aqui, e não na rota, pelo motivo
    do [P1-12]: é o ponto por onde todo fluxo passa, e antes do claim, então não consome o sinal."""
    if _em_corretora(cfg):
        raise ValueError(f"conta em corretora — `{quem}()` é o caminho do papel; a entrada é "
                         "por `executar()`")


def abrir(sinal_id, valor_reais, alavancagem, exige_auto=False):
    _validar_entrada(valor_reais, alavancagem)
    g = guarda_risco()
    if g["trava_dia"]:                                    # defesa: não abre com trava diária ativa
        raise ValueError("trava diária ativa — limite de perda do dia atingido")
    with db.conectar() as con:                            # leitura do sinal (sem lock de escrita / rede)
        sig = con.execute("SELECT * FROM sinais WHERE id=?", (sinal_id,)).fetchone()
    if not sig:
        raise ValueError("sinal não encontrado")
    if sig["status"] != "novo":                           # pré-check barato: recusa antes de gastar rede.
        raise ValueError(f"sinal já {sig['status']} — não pode virar posição de novo")
    preco = preco_ao_vivo(sig["ativo"])                   # rede FORA do lock
    d = 1 if sig["direcao"] == "LONG" else -1
    # stop recomposto a partir da ENTRADA ao vivo, mantendo a distância relativa do sinal —
    # evita abrir já-em-stop e mantém o risco coerente com o que foi dimensionado.
    stop_rel = (abs(sig["preco"] - sig["stop_sugerido"]) / sig["preco"]
                if sig["preco"] and sig["stop_sugerido"] else 0.0)
    stop = mercado.arred_preco(preco * (1 - d * stop_rel)) if stop_rel else sig["stop_sugerido"]
    # [P1-12] Geometria stop x liquidação, AQUI e não na rota. O cap do [P1-11] mora em
    # `autotrader._alavancagem`, e o `grep` mostrou que só o auto-trader passa por ele: o
    # `POST /confirmar` recebe a alavancagem do CLIENTE e a repassa. Guarda que se contorna
    # com um `curl` não é guarda — a lição da bandeira `PERMITIR_SEM_SENHA` (CLAUDE.md §2).
    # `abrir()` é o único ponto por onde os DOIS fluxos passam, então é aqui que a recusa
    # não tem como ser contornada por rota nova, cliente novo ou script.
    #
    # Levanta ANTES do claim, pela mesma razão que os tetos: recusa por geometria não é
    # defeito do sinal, e consumi-lo tiraria da fila um sinal que volta a ser confirmável
    # assim que a alavancagem pedida couber.
    #
    # Recusa, e não cap silencioso: capar 20x para 14x abriria uma posição que o operador
    # não pediu, com margem dimensionada para outra alavancagem, e sem ninguém saber. O
    # auto-trader capa porque é ele quem escolhe a lev; quem digitou o número merece um não.
    deg = _liq_antes_do_stop(preco, stop, alavancagem, d)
    if deg:
        sd, ld = deg
        raise ValueError(f"geometria degenerada — a {alavancagem:g}x a liquidação fica a "
                         f"{ld * 100:.2f}% da entrada e o stop a {sd * 100:.2f}%: o stop é "
                         f"inalcançável e a perda seria a margem inteira. Com este stop a "
                         f"alavancagem tem de ficar abaixo de {LIQ_BUFFER / sd:.1f}x.")
    cfg = db.get_config()
    _so_papel(cfg, "abrir")
    exp_max = _cfg_float(cfg, "exposicao_max", 0.5)
    # [F-1] O risco-até-o-stop DESTA abertura, medido uma vez, aqui, sobre `preco` e `stop` —
    # os dois valores que a posição vai nascer tendo. O mesmo número serve ao teto agregado e
    # à coluna `risco_abertura`: são a mesma grandeza, e computá-la duas vezes seria abrir a
    # porta para elas divergirem no dia em que `_risco_posicao` mudar.
    risco_ab = _risco_posicao(valor_reais, alavancagem, preco, stop)
    with _abrir_lock:                                     # serializa aberturas (worker + API) — sem TOCTOU no teto
        with db.conectar() as con:
            _checar_tetos(con, g, valor_reais, risco_ab, exp_max, exige_auto)
            # CLAIM ATÔMICO do sinal, na mesma transação da inserção e antes dela: quem
            # ganhar o UPDATE (rowcount 1) abre a posição; o segundo pedido vê rowcount 0 e
            # é recusado. O pré-check lá em cima é conveniência — a exclusão mútua é AQUI.
            # Mesmo padrão de rowcount que fechar() usa para não fechar duas vezes.
            if con.execute("UPDATE sinais SET status='confirmado' "
                           "WHERE id=? AND status='novo'", (sinal_id,)).rowcount != 1:
                raise ValueError("sinal já confirmado, pulado ou expirado")
            con.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,"
                        "preco_atual,pnl,aberto_em,status,conviccao,sinal_id,"
                        "stop_abertura,risco_abertura) "
                        "VALUES(?,?,?,?,?,?,?,0,?, 'aberta',?,?,?,?)",
                        (sig["ativo"], sig["direcao"], preco, valor_reais, alavancagem,
                         stop, preco, str(pd.Timestamp.now()), sig["conviccao"], sig["id"],
                         stop, round(risco_ab, 4)))
            pid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    ativo, direcao = sig["ativo"], sig["direcao"]
    log(f"ABRIU #{pid} {direcao} {ativo} @ {preco} | R${valor_reais} {alavancagem}x")
    alertas.enviar(f"🟢 Abriu {direcao} {ativo}\nR$ {valor_reais} @ {alavancagem}x · entrada {preco}")
    push.avisar(*push.msg_abriu(direcao, ativo, valor_reais, alavancagem, preco),
                f"#pos/{pid}", f"pos-{pid}", tipo="entrada")
    return pid


def _pendentes(con):
    """[EX-1] Ordens pendentes no formato de posicao, para os tetos as somarem sem saber a
    diferenca. `preco_limite` faz as vezes de `entrada` porque e onde a posicao vai nascer."""
    return [{"valor_reais": r["valor_reais"], "alavancagem": r["alavancagem"],
             "entrada": r["preco_limite"], "stop": r["stop"], "direcao": r["direcao"]}
            for r in con.execute("SELECT valor_reais,alavancagem,preco_limite,stop,direcao "
                                 "FROM ordens WHERE status='pendente'")]


def colocar_ordem(sinal_id, valor_reais, alavancagem, exige_auto=False):
    """[EX-1] O caminho post-only: o sinal vira uma ordem que DESCANSA, nao uma posicao.

    Roda as MESMAS guardas do `abrir()`, na mesma ordem, com uma diferenca: a entrada avaliada
    e o `preco_limite`, nao o preco ao vivo -- e o preco onde a posicao vai nascer se nascer.
    Avaliar geometria e risco sobre o preco de agora seria dimensionar sobre um preco que, por
    construcao, nao e o que vai ser pago.

    O sinal e reivindicado AQUI, na criacao da ordem, e nao no preenchimento. Sem isso o mesmo
    sinal viraria duas ordens, e o claim atomico do [P1-6] deixaria de valer justamente onde
    passou a existir uma janela de espera. Ordem que expira NAO devolve o sinal: e o que o
    [CX-1] mediu, e o [CX-3] mostrou que a alternativa -- esperar e mandar a mercado -- nao
    paga (Sharpe 0,960 contra 0,955 do taker de hoje).
    """
    _validar_entrada(valor_reais, alavancagem)
    g = guarda_risco()
    if g["trava_dia"]:
        raise ValueError("trava diaria ativa - limite de perda do dia atingido")
    with db.conectar() as con:
        sig = con.execute("SELECT * FROM sinais WHERE id=?", (sinal_id,)).fetchone()
    if not sig:
        raise ValueError("sinal nao encontrado")
    if sig["status"] != "novo":
        raise ValueError("sinal ja %s - nao pode virar ordem de novo" % sig["status"])
    cfg = db.get_config()
    _so_papel(cfg, "colocar_ordem")
    off = _cfg_float(cfg, "exec_maker_off", 0.0010)
    ttl = _cfg_float(cfg, "exec_ordem_ttl_s", 3600.0)
    preco = preco_ao_vivo(sig["ativo"])                        # rede FORA do lock
    d = 1 if sig["direcao"] == "LONG" else -1
    limite = mercado.arred_preco(preco * (1 - d * off), 8)     # descansa do NOSSO lado do livro
    stop_rel = (abs(sig["preco"] - sig["stop_sugerido"]) / sig["preco"]
                if sig["preco"] and sig["stop_sugerido"] else 0.0)
    stop = mercado.arred_preco(limite * (1 - d * stop_rel)) if stop_rel else sig["stop_sugerido"]
    deg = _liq_antes_do_stop(limite, stop, alavancagem, d)     # [P1-12], sobre o preco do fill
    if deg:
        sd, ld = deg
        raise ValueError("geometria degenerada - a %gx a liquidacao fica a %.2f%% da entrada e o "
                         "stop a %.2f%%" % (alavancagem, ld * 100, sd * 100))
    exp_max = _cfg_float(cfg, "exposicao_max", 0.5)
    agora = pd.Timestamp.now()
    r_novo = _risco_posicao(valor_reais, alavancagem, limite, stop)   # sobre o preco do FILL
    with _abrir_lock:
        with db.conectar() as con:
            _checar_tetos(con, g, valor_reais, r_novo, exp_max, exige_auto)
            if con.execute("UPDATE sinais SET status='confirmado' "
                           "WHERE id=? AND status='novo'", (sinal_id,)).rowcount != 1:
                raise ValueError("sinal ja confirmado, pulado ou expirado")
            con.execute("INSERT INTO ordens(sinal_id,ativo,direcao,preco_ref,preco_limite,"
                        "valor_reais,alavancagem,stop,conviccao,criada_em,expira_em,status) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?,'pendente')",
                        (sig["id"], sig["ativo"], sig["direcao"], preco, limite, valor_reais,
                         alavancagem, stop, sig["conviccao"], str(agora),
                         str(agora + pd.Timedelta(seconds=ttl))))
            oid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
    log("ORDEM #%s %s %s limite %s (ref %s) | R$%s %sx - expira em %.0fs"
        % (oid, sig["direcao"], sig["ativo"], limite, preco, valor_reais, alavancagem, ttl))
    return oid


def _encheu(direcao, limite, preco):
    """A ordem post-only encheu? LONG so enche em preco <= limite; SHORT em preco >= limite."""
    return preco <= limite if direcao == "LONG" else preco >= limite


def processar_ordens():
    """[EX-1] Um ciclo do worker sobre as ordens pendentes: enche, ou expira.

    O try/except e POR ORDEM, nunca em volta do `for` -- e a licao do [P1-1], e aqui ela morde
    igual: uma moeda cuja cotacao falha nao pode impedir as outras ordens de encher nem de
    expirar.
    """
    with db.conectar() as con:
        pend = [dict(r) for r in con.execute("SELECT * FROM ordens WHERE status='pendente'")]
    if not pend:
        return {"vistas": 0, "preenchidas": 0, "expiradas": 0, "falhas": 0}
    # [LIVE-3] Ordem com `corretora` está descansando LÁ, e quem diz se ela encheu é a corretora.
    # O laço abaixo a encheria pelo preço que este processo viu: posição no livro sem posição na
    # conta. Decide pela LINHA, não pela config: é o que vale para a ordem que já existe.
    if any(o.get("corretora") for o in pend):
        import execucao
        return execucao.processar_ordens()
    taxa_maker = _cfg_float(db.get_config(), "taxa_maker", 0.0002)
    agora = pd.Timestamp.now()
    res = {"vistas": len(pend), "preenchidas": 0, "expiradas": 0, "falhas": 0}
    for o in pend:
        try:
            if o["expira_em"] and agora >= pd.Timestamp(o["expira_em"]):
                _resolver(o["id"], "expirada", "ttl")          # o sinal NAO volta: ver colocar_ordem
                res["expiradas"] += 1
                continue
            preco = preco_ao_vivo(o["ativo"])
            if not _encheu(o["direcao"], o["preco_limite"], preco):
                continue
            # A trava diaria e re-checada NO FILL, e nao so na criacao: a ordem espera, e o dia
            # pode ter estourado o limite de perda enquanto ela esperava. Deixar encher aqui
            # seria a trava diaria valendo so para quem entra a mercado.
            if guarda_risco()["trava_dia"]:
                _resolver(o["id"], "cancelada", "trava diaria ativa no preenchimento")
                res["expiradas"] += 1
                continue
            pid = _abrir_da_ordem(o, taxa_maker)
            res["preenchidas"] += 1
            log("ORDEM #%s PREENCHIDA -> posicao #%s @ %s (preco %s) - taxa de entrada %.3f%%"
                % (o["id"], pid, o["preco_limite"], preco, taxa_maker * 100))
        except Exception as e:
            res["falhas"] += 1
            log("ordem #%s falhou: %s" % (o["id"], e), "error")
    return res


def _resolver(oid, status, motivo):
    with db.conectar() as con:
        con.execute("UPDATE ordens SET status=?, motivo=?, resolvida_em=? "
                    "WHERE id=? AND status='pendente'",
                    (status, motivo, str(pd.Timestamp.now()), oid))


def _abrir_da_ordem(o, taxa_maker):
    """Materializa a posicao de uma ordem que encheu. A entrada e o `preco_limite`, nao o preco
    de agora: post-only significa que o preco foi NOSSO. Sem slippage, de proposito -- quem poe
    o preco nao paga travessia de spread. O rowcount no UPDATE da ordem e o que impede duas
    posicoes nascerem da mesma ordem se dois ciclos se cruzarem."""
    with _abrir_lock:
        with db.conectar() as con:
            if con.execute("UPDATE ordens SET status='preenchida', resolvida_em=? "
                           "WHERE id=? AND status='pendente'",
                           (str(pd.Timestamp.now()), o["id"])).rowcount != 1:
                raise ValueError("ordem ja resolvida")
            # [F-1] As mesmas duas âncoras do `abrir()`, sobre o preço que ESTA posição pagou
            # — `preco_limite`, não o preço de agora. Dimensionar a âncora sobre o preço de
            # mercado no instante do fill gravaria um risco que a posição não correu, e o
            # caminho post-only é justamente o que separa os dois preços no tempo.
            risco_ab = _risco_posicao(o["valor_reais"], o["alavancagem"],
                                      o["preco_limite"], o["stop"])
            con.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,"
                        "preco_atual,pnl,aberto_em,status,conviccao,sinal_id,taxa_entrada,"
                        "stop_abertura,risco_abertura) "
                        "VALUES(?,?,?,?,?,?,?,0,?,'aberta',?,?,?,?,?)",
                        (o["ativo"], o["direcao"], o["preco_limite"], o["valor_reais"],
                         o["alavancagem"], o["stop"], o["preco_limite"],
                         str(pd.Timestamp.now()), o["conviccao"], o["sinal_id"], taxa_maker,
                         o["stop"], round(risco_ab, 4)))
            pid = con.execute("SELECT last_insert_rowid()").fetchone()[0]
            con.execute("UPDATE ordens SET posicao_id=? WHERE id=?", (pid, o["id"]))
    alertas.enviar("Ordem preenchida %s %s - R$ %s @ %sx - entrada %s"
                   % (o["direcao"], o["ativo"], o["valor_reais"], o["alavancagem"],
                      o["preco_limite"]))
    push.avisar(*push.msg_ordem(o["direcao"], o["ativo"], o["valor_reais"], o["alavancagem"],
                                o["preco_limite"]), f"#pos/{pid}", f"pos-{pid}", tipo="entrada")
    return pid


def executar(sinal_id, valor_reais, alavancagem, exige_auto=False):
    """[EX-1] PONTO UNICO de entrada: despacha pelo `exec_modo` da config.

    Devolve `("posicao", id)` ou `("ordem", id)`. O `abrir()` continua existindo intacto e
    continua sendo o caminho a mercado -- nao virou wrapper, porque e ele que as provas do M1 e
    a suite exercitam, e trocar o significado dele por baixo seria mexer no risco pela porta
    dos fundos.

    `exige_auto=True` e de quem abre EM NOME do bot (`autotrader.auto_executar`): a entrada so
    acontece se `auto_trade` ainda estiver ligado no instante do claim (ver `_checar_tetos`).
    O fluxo manual nao passa a bandeira: o dono confirma sinal com o bot desligado.
    """
    cfg = db.get_config()
    if _em_corretora(cfg):                      # [LIVE-3] a ordem vai para a corretora
        import execucao
        return execucao.executar(sinal_id, valor_reais, alavancagem, exige_auto)
    if str(cfg.get("exec_modo", "mercado")) == "post_only":
        return "ordem", colocar_ordem(sinal_id, valor_reais, alavancagem, exige_auto)
    return "posicao", abrir(sinal_id, valor_reais, alavancagem, exige_auto)


_MUDOU = object()


def fechar(pos_id, motivo, preco_saida=None):
    """Fecha a posição INTEIRA que estiver aberta no momento da escrita.

    Entre a leitura da posição e o UPDATE há rede (preço e funding). Se nesse meio o worker
    realizar um TP parcial (`fechar_parcial` reduz `valor_reais` e credita a parcela), o UPDATE
    antigo -- só `status='aberta'` -- passava e creditava a margem LIDA, a inteira: a banca
    recebia a parcela duas vezes. Agora o UPDATE exige o `valor_reais` lido, o mesmo padrão do
    `fechar_parcial`; se mudou, relê e fecha o que sobrou. Recusar em vez de reler faria o
    clique do operador sumir em silêncio justamente quando o mercado está andando."""
    for _ in range(3):
        r = _fechar_uma(pos_id, motivo, preco_saida)
        if r is not _MUDOU:
            return r
    raise ValueError("a posição mudou três vezes durante o fechamento; tente de novo")


def _lancado(real, pnl, taxa, funding):
    """[LIVE-3] Troca os três números do MODELO pelos que a corretora lançou, e devolve também
    as cinco colunas que só o trade de corretora preenche (no papel, NULL).

    O modelo não é jogado fora: vai para `pnl_modelo`, `taxa_modelo` e `funding_modelo`, na
    mesma linha. A diferença entre as duas colunas é a medição "o papel prevê a conta?", trade
    a trade, sem precisar de uma segunda instância rodando ao lado."""
    if real is None:
        return pnl, taxa, funding, (None, None, None, None, None)
    extra = (real["corretora"], real["qty"], round(pnl, 6), round(taxa, 6),
             round(funding, 4) if funding is not None else None)
    return real["pnl"], real["taxa"], real["funding"], extra


def _fechar_uma(pos_id, motivo, preco_saida, real=None):
    with db.conectar() as con:                                 # lê a posição (transação curta de leitura)
        row = con.execute("SELECT * FROM posicoes WHERE id=? AND status='aberta'", (pos_id,)).fetchone()
    if not row:
        return None
    pos = dict(row)
    # [LIVE-3] Posição que está NA corretora não fecha por decisão do livro: fecha LÁ, e o livro
    # copia o que executou. `real` é essa cópia chegando (`execucao._lancar_saida`), com o P&L,
    # a taxa e o funding lançados. Sem ele, quem chamou QUER fechar (rota, pânico, auto-saída) e
    # o pedido segue para a corretora. Gravar a saída aqui pelo preço que o processo viu seria
    # o livro dizendo "fechei" com a posição aberta na conta.
    if pos.get("corretora") and real is None:
        import execucao
        return execucao.fechar(pos, motivo)
    if preco_saida is None:
        preco_saida = preco_ao_vivo(pos["ativo"])              # rede FORA do lock de escrita
    pnl, taxa, move = _pnl(pos, preco_saida)                   # liquidação usa o preço de liq (coerente c/ LIQ_BUFFER)
    fechado_em = str(_agora()) if real is None else real["fechado_em"]
    nocional = pos["valor_reais"] * pos["alavancagem"]
    funding = _funding_custo(pos["ativo"], pos["aberto_em"], fechado_em, pos["direcao"], nocional)
    if funding is not None:
        pnl += funding                                         # funding entra no P&L realizado
        if pnl < -pos["valor_reais"]:                          # re-cap: nunca perde mais que a margem
            pnl = -pos["valor_reais"]
    pnl, taxa, funding, extra = _lancado(real, pnl, taxa, funding)
    # funding None = NÃO MEDIDO. O P&L segue sem ele (não dá pra cobrar o que não se mediu),
    # mas a coluna grava NULL, não 0.0: o portão do M2 exige número medido ou AUSENTE
    # declarado. Zero seria a pesquisa lendo "este trade não pagou carry" — que é falso.
    # [F-1] `risco_inicial` é LEGADO e fica exatamente como estava: lê `pos["stop"]`, que o
    # trailing reescreveu, e por isso grava "risco no stop da SAÍDA" sob um nome que promete
    # "da entrada". Não se conserta o significado dele porque as 62 linhas já em produção
    # significam o que significam — reescrever a coluna coalharia duas séries com o mesmo
    # nome, que é pior que o defeito ([P2-40]). A versão-sintoma que NÃO se fez aqui era
    # arredondar este número para o teto matemático: o valor pararia de ofender a vista
    # (R$177,55 contra um teto de R$49,86) e continuaria medindo a coisa errada.
    #
    # `risco_abertura` é o conserto, e ele é uma CÓPIA — o número foi decidido no `abrir()` /
    # `_abrir_da_ordem()` e aqui não se recalcula nada. Recalcular é o defeito: toda conta
    # feita neste ponto tem `pos["stop"]` como única geometria disponível, e `pos["stop"]` se
    # move. NULL quando a posição nasceu antes da coluna existir — ausência de medição não é
    # zero, e não se deriva de `risco_inicial` para "ficar completo".
    risco_ini = _risco_posicao(pos["valor_reais"], pos["alavancagem"], pos["entrada"], pos["stop"])
    risco_ab = pos.get("risco_abertura")
    with db.conectar() as con:                                 # transação de escrita curta
        cur = con.execute("UPDATE posicoes SET status='fechada', preco_atual=?, pnl=? "
                          "WHERE id=? AND status='aberta' AND valor_reais=?",
                          (preco_saida, pnl, pos_id, pos["valor_reais"]))
        if cur.rowcount != 1:                                  # outra thread fechou primeiro — não duplica
            if con.execute("SELECT 1 FROM posicoes WHERE id=? AND status='aberta'",
                           (pos_id,)).fetchone():
                return _MUDOU                                  # TP parcial no meio: relê e fecha o resto
            return None
        # [P2-40] DUAS colunas de retorno, e a distinção é o conserto.
        #
        # `ret_pct` sempre foi `move * lev * 100` — o retorno BRUTO, sem taxa e sem funding —
        # enquanto `pnl_reais`, no mesmo INSERT, tem os dois. Quem lesse "ret_pct" como "o
        # retorno do trade" lia um número que ninguém recebeu, e o erro tinha sinal FIXO:
        # sempre para o lado bom. É a mesma doença que o [P2-18] curou no preço de fill
        # (gatilho ≠ execução), sobrevivendo numa outra coluna.
        #
        # A correção NÃO é trocar o significado de `ret_pct`: as 47 linhas já gravadas em
        # produção significam exatamente "ROE bruto", e reescrevê-las transformaria a série
        # em duas séries coladas com o mesmo nome — pior que o defeito. Sobrecarregar a
        # coluna também não: é o oposto do que o [P2-10] fez ao dar coluna PRÓPRIA ao
        # funding em vez de embuti-lo, justamente para a medição ficar explícita.
        #
        # Então `ret_pct` fica sendo o bruto, com o nome do que é, e `ret_pct_liq` passa a
        # gravar o que o operador recebe: `pnl / margem`. Vem do `pnl` já calculado, e não
        # de uma segunda fórmula — duas contas para a mesma grandeza divergem um dia. E é
        # exatamente derivável para o histórico (`pnl_reais / valor_reais`), então o
        # backfill do `prova_p2_40` não inventa dado: recupera o que já estava lá.
        ret_liq = (pnl / pos["valor_reais"] * 100) if pos["valor_reais"] else None
        con.execute("INSERT INTO trades(ativo,direcao,entrada,saida,valor_reais,alavancagem,"
                    "ret_pct,ret_pct_liq,pnl_reais,taxa,motivo_saida,aberto_em,fechado_em,"
                    "conviccao,sinal_id,stop,risco_inicial,funding,risco_abertura,"
                    "corretora,qty,pnl_modelo,taxa_modelo,funding_modelo) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pos["ativo"], pos["direcao"], pos["entrada"], preco_saida, pos["valor_reais"],
                     pos["alavancagem"], move * pos["alavancagem"] * 100,
                     round(ret_liq, 6) if ret_liq is not None else None,
                     pnl, taxa, motivo,
                     pos["aberto_em"], fechado_em, pos["conviccao"], pos["sinal_id"],
                     pos["stop"], round(risco_ini, 4),
                     round(funding, 4) if funding is not None else None,
                     round(risco_ab, 4) if risco_ab is not None else None, *extra))
        banca = con.execute("SELECT atual FROM banca WHERE id=1").fetchone()["atual"]
        con.execute("UPDATE banca SET atual=? WHERE id=1", (banca + pnl,))
        if real is not None:                                   # os negócios, na MESMA transação
            real["apos"](con)
    emoji = "💥" if motivo == "liquidacao" else ("🔴" if pnl < 0 else "🟢")
    f_txt = f"{funding:+.2f}" if funding is not None else "n/d"    # n/d != 0.00, no log também
    moeda = "R$" if real is None else "US$"                       # [LIVE-3] a conta em corretora é em USDT
    log(f"FECHOU #{pos_id} {pos['direcao']} {pos['ativo']} | {motivo} | P&L {moeda} {pnl:+.2f} (funding {f_txt})")
    alertas.enviar(f"{emoji} Fechou {pos['direcao']} {pos['ativo']} ({motivo})\nP&L: {moeda} {pnl:+.2f}")
    push.avisar(*push.msg_fechou(pos["direcao"], pos["ativo"], pnl, motivo),
                "#diario", f"pos-{pos_id}", tipo="fechou")
    return pnl


def atualizar():
    """Marca posições abertas no preço ao vivo; fecha em stop/trailing ou liquidação.
    Trailing stop: quando a posição entra em lucro, o stop SOBE atrás do preço (nunca desce) —
    deixa o lucro correr e trava o ganho. Inverte a assimetria: ganha grande, perde pequeno."""
    cfg = db.get_config()
    trail = _trailing_cfg(cfg)
    tp = alvos.cfg_tp(cfg)                                  # [TP-1] mesma política p/ o ciclo todo
    # [LIVE-3] Na conta de corretora o stop, o alvo e a liquidação são ordens LÁ: este laço não
    # fecha nada por preço, e a recuperação da lacuna não se aplica (a corretora não desligou).
    if _em_corretora(cfg):
        import execucao
        return execucao.atualizar(cfg, trail, tp)
    eventos = []
    # [NOITE-1] Antes do preço de agora, o que aconteceu enquanto ninguém olhava. Try próprio e
    # ANTES da leitura das abertas: a recuperação fecha posições, e uma falha nela não pode
    # tirar a marcação ao vivo do ciclo -- ela é o que protege a posição a partir de agora.
    try:
        eventos += recuperar_lacuna(cfg, trail, tp)
    except Exception as e:
        recuperacao["ultimo_erro"] = f"{type(e).__name__}: {str(e)[:140]}"
        log(f"[NOITE-1] recuperação da lacuna falhou: {type(e).__name__}: {e}", "error")
    with db.conectar() as con:
        abertas = [dict(r) for r in con.execute("SELECT * FROM posicoes WHERE status='aberta'")]
    ultima_marcacao.update(ts=str(pd.Timestamp.now()), total=len(abertas), ok=0, falhas=0,
                           ultimo_erro=None)     # zera a cada ciclo: erro velho não vira alarme eterno
    # [F-11] Uma cotação para TODAS as posições, antes do laço. Fora do try por posição de
    # propósito, e sem try próprio aqui: `_precos_em_lote` já devolve {} em qualquer falha, e
    # {} significa "cada posição busca o preço dela", que é o comportamento anterior inteiro.
    precos = _precos_em_lote([p["ativo"] for p in abertas])
    for pos in abertas:
        # try POR POSIÇÃO, não em volta do for: uma moeda que falha não pode tirar as OUTRAS
        # posições da vigilância de stop/trailing/liquidação, nem derrubar o resto do ciclo.
        try:
            _marcar_uma(pos, trail, eventos, cfg, precos, tp)
            ultima_marcacao["ok"] += 1
        except Exception as e:
            ultima_marcacao["falhas"] += 1
            ultima_marcacao["ultimo_erro"] = f"{pos['ativo']}: {type(e).__name__}: {str(e)[:140]}"
            log(f"atualizar falhou {pos['ativo']}: {e}", "error")
            continue
    return eventos


# ---------------------------------------------------------------------------
# [NOITE-1] Recuperação da lacuna: o que o mercado fez enquanto o worker não olhava.
#
# O servidor do paper desliga todo dia das 19:00 às 07:36. Nessas 12,6 h stop, TP e trailing não
# existem: não são ordens na corretora, são este processo olhando o preço a cada 15 s. Na volta,
# a marcação via só o preço das 07:36. Um stop furado de madrugada fechava no preço da manhã, ou
# não fechava nunca, se o preço tivesse voltado. Um TP tocado e devolvido se perdia (BCH, 14/11,
# ~R$134). O trailing não andava. E o dono fechava a cesta na mão antes das 19h: 6 dos 10
# cliques com lucro de novembro foram a menos de 70 min do desligamento (T71).
#
# A causa não é o horário do servidor: é o paper não ter ordem DESCANSANDO em lugar nenhum. Na
# corretora, stop e alvo ficam no livro e executam sem nós. A correção faz o paper se comportar
# assim: na volta, busca as velas de 1 minuto da lacuna e passa cada uma pela MESMA marcação do
# ciclo ao vivo (`_marcar_uma`). Trailing, liquidação, gap, TP em parcelas, resto livre e stop
# na entrada são as funções de sempre, não uma segunda implementação que um dia diverge.
#
# Dentro de cada vela a ordem é abertura -> extremo CONTRA -> extremo A FAVOR. A vela de 1 min
# não diz se o preço foi primeiro à máxima ou à mínima, e quando o mesmo minuto tem os dois a
# proteção decide primeiro: é a mesma ordem do `_marcar_uma` (stop antes de TP) e do replay do
# T50, que reproduziu os trades reais com correlação 0,97-0,99.
#
# Fill de uma ordem que descansava: o extremo contra é LIMITADO ao stop (ou à liquidação, o que
# vier antes). Passar a mínima da vela inteira faria o `_fill_stop` executar no fundo do pavio,
# um preço em que nenhuma ordem stop executa. A abertura não é limitada: se a vela já abriu além
# do stop, foi gap, e o fill é a abertura (o `-gap` do [P2-18] continua marcando isso).
#
# A versão-sintoma que NÃO se fez: fechar ou travar tudo às 18:45, que é o que o dono fazia na
# mão. O T71 mediu: fechar às 18:45 quem tem >= 2R dá -0,19R por posição [-0,38; -0,02]; travar
# a 0,5R dá -0,08R. Isso trata o medo da noite cortando o lucro, e deixaria o paper diferente do
# que a corretora faria com as mesmas ordens.
# ---------------------------------------------------------------------------
recuperacao = {"ts": None, "desde": None, "lacuna_min": None, "posicoes": 0, "velas": 0,
               "marcacoes": 0, "fechadas": 0, "falhas": 0, "ultimo_erro": None, "cortada": False}
_marcado_ate = {"ts": None}      # naive local: até onde as posições já foram olhadas
_PAGINAS_MAX = 10                # 10 x 1000 velas de 1 min ~ 7 dias de lacuna
_ORCAMENTO_S = 120.0             # o watchdog do systemd mata o serviço em 300 s sem ciclo


def _ms(ts):
    """Timestamp naive LOCAL -> UTC ms. A mesma conversão do `_funding_custo`."""
    return int(pd.Timestamp(ts).to_pydatetime().astimezone().timestamp() * 1000)


def _local(ms):
    """UTC ms (abertura da vela da Binance) -> Timestamp naive LOCAL, o formato do banco."""
    return pd.Timestamp(datetime.fromtimestamp(ms / 1000))


def _velas_1m(ativo, desde_ms, ate_ms):
    """Velas de 1 min FECHADAS em [desde_ms, ate_ms), da mesma fonte do preço ao vivo (`ex`)."""
    out, since = {}, int(desde_ms)
    for _ in range(_PAGINAS_MAX):
        lote = ex.fetch_ohlcv(ativo, timeframe="1m", since=since, limit=1000)
        if not lote:
            break
        for v in lote:
            if v[0] >= desde_ms and v[0] + 60_000 <= ate_ms:   # só vela que já fechou
                out[v[0]] = v
        ultimo = lote[-1][0]
        if len(lote) < 1000 or ultimo + 60_000 >= ate_ms:
            break
        since = ultimo + 60_000
    return [out[k] for k in sorted(out)]


_velas_1m_original = _velas_1m


def _ultima_marcacao_gravada():
    """O último instante em que um ciclo terminou: a última linha de equity. None = banco novo."""
    with db.conectar() as con:
        r = con.execute("SELECT ts FROM equity ORDER BY rowid DESC LIMIT 1").fetchone()
    return pd.Timestamp(str(r["ts"])) if r and r["ts"] else None


def _ainda_aberta(pos_id):
    with db.conectar() as con:
        return con.execute("SELECT 1 FROM posicoes WHERE id=? AND status='aberta'",
                           (pos_id,)).fetchone() is not None


def _vela_mexe(pos, preco, d, trail, tp):
    """Este preço pode mudar alguma coisa na posição? Só então vale a marcação (e a escrita).

    Sem o filtro, 750 velas x 3 pontos x 5 posições seriam ~11 mil escritas no banco a cada
    volta do servidor. Com ele, só os minutos em que o stop, a liquidação, um alvo ou o trailing
    estão em jogo. O filtro só PULA: quem decide continua sendo o `_marcar_uma`."""
    liq = _preco_liquidacao(pos["entrada"], d, pos["alavancagem"])
    s = pos["stop"]
    if (d == 1 and preco <= liq) or (d == -1 and preco >= liq):
        return True
    if s and ((d == 1 and preco <= s) or (d == -1 and preco >= s)):
        return True
    novo = _trailing_novo_stop(pos, preco, d, trail)
    if novo is not None and (not s or (d == 1 and novo > s) or (d == -1 and novo < s)):
        return True
    if tp and tp.get("on"):
        plano = alvos.ler(pos)
        if plano:
            _, t = alvos.proximo(plano)
            if t is not None and alvos.bateu(pos["direcao"], preco, t["preco"]):
                return True
            if (alvos.no_caminho(pos, preco, plano, tp.get("zero_caminho"))         # [TP-6]
                    and (not s or (float(pos["entrada"]) - s) * d > 0)):
                return True
    return False


def _repassar_vela(pos, vela, trail, eventos, cfg, tp):
    """Uma vela de 1 min pela marcação de sempre. True = a posição fechou nela."""
    ms, o, h, l = vela[0], float(vela[1]), float(vela[2]), float(vela[3])
    d = 1 if pos["direcao"] == "LONG" else -1
    token = _relogio.set(_local(ms))
    try:
        for ponto in ("abertura", "contra", "favor"):
            if ponto == "abertura":
                preco = o
            elif ponto == "contra":
                liq = _preco_liquidacao(pos["entrada"], d, pos["alavancagem"])
                s = pos["stop"] or (-math.inf if d == 1 else math.inf)
                piso = max(s, liq) if d == 1 else min(s, liq)       # o que o preço encontra primeiro
                preco = max(l, piso) if d == 1 else min(h, piso)
            else:
                preco = h if d == 1 else l
            if not _vela_mexe(pos, preco, d, trail, tp):
                continue
            recuperacao["marcacoes"] += 1
            _marcar_uma(pos, trail, eventos, cfg, {pos["ativo"]: preco}, tp)
            if not _ainda_aberta(pos["id"]):
                return True
        return False
    finally:
        _relogio.reset(token)


def recuperar_lacuna(cfg, trail, tp):
    """[NOITE-1] Repassa as velas de 1 min da lacuna nas posições abertas. Devolve os eventos.

    Lacuna = tempo desde o último ciclo (a última linha de equity na volta do processo; o início
    do ciclo anterior depois disso). Abaixo de `recupera_lacuna_min` não faz nada: é o ciclo
    normal.

    Só posições. As ordens post-only ficam de fora, declarado: com validade de 1 h e o scan
    parado à noite, nenhuma das 26 ordens expiradas de novembro (A, B, C) expirou na volta do
    servidor.

    Posição sem plano de TP gravado não realiza alvo na recuperação: o plano seria calculado
    agora, com velas de depois da lacuna, e alvo escolhido olhando o futuro é lucro inventado.
    Stop, liquidação e trailing valem para ela normalmente."""
    agora = pd.Timestamp.now()
    desde = _marcado_ate["ts"]
    if desde is None:
        desde = _ultima_marcacao_gravada()
    _marcado_ate["ts"] = agora              # este ciclo olha daqui em diante, ligado ou não
    if str(cfg.get("recupera_lacuna", "0")) not in ("1", "true", "True") or desde is None:
        return []
    # Quem trocou a fonte de preço (o backtest de carteira, as fixtures) e não trocou a de velas
    # está num mundo em que as velas reais de agora são o futuro: a recuperação sai de cena,
    # pela mesma regra do `_precos_em_lote`.
    if preco_ao_vivo is not _preco_ao_vivo_original and _velas_1m is _velas_1m_original:
        return []
    lacuna_min = (agora - desde).total_seconds() / 60
    if lacuna_min < _cfg_float(cfg, "recupera_lacuna_min", 3.0):
        return []
    with db.conectar() as con:
        abertas = [dict(r) for r in con.execute("SELECT * FROM posicoes WHERE status='aberta'")]
    recuperacao.update(ts=str(agora), desde=str(desde), lacuna_min=round(lacuna_min, 1),
                       posicoes=len(abertas), velas=0, marcacoes=0, fechadas=0, falhas=0,
                       ultimo_erro=None, cortada=False)
    eventos, ate_ms, t0 = [], _ms(agora), time.monotonic()
    for pos in abertas:
        # try POR POSIÇÃO ([P1-1]): uma moeda sem velas não tira as outras da recuperação.
        try:
            if time.monotonic() - t0 > _ORCAMENTO_S:
                recuperacao["cortada"] = True
                log(f"[NOITE-1] orçamento de {_ORCAMENTO_S:.0f}s estourado: as posições restantes "
                    "seguem só pela marcação ao vivo", "warning")
                break
            aberto = pd.Timestamp(pos["aberto_em"])
            # Posição aberta durante a lacuna começa na vela SEGUINTE à da entrada: a vela da
            # entrada tem preço de antes de ela existir.
            ini = desde.floor("min") if aberto <= desde else aberto.floor("min") + pd.Timedelta(minutes=1)
            velas = _velas_1m(pos["ativo"], _ms(ini), ate_ms)
            recuperacao["velas"] += len(velas)
            tp_pos = tp if pos.get("tps") else None
            for v in velas:
                if _repassar_vela(pos, v, trail, eventos, cfg, tp_pos):
                    recuperacao["fechadas"] += 1
                    break
        except Exception as e:
            recuperacao["falhas"] += 1
            recuperacao["ultimo_erro"] = f"{pos['ativo']}: {type(e).__name__}: {str(e)[:140]}"
            log(f"[NOITE-1] recuperação falhou {pos['ativo']} #{pos['id']}: {e}", "error")
    log(f"[NOITE-1] lacuna de {lacuna_min:.0f} min desde {str(desde)[:19]}: {len(abertas)} posições, "
        f"{recuperacao['velas']} velas, {recuperacao['marcacoes']} marcações, "
        f"{recuperacao['fechadas']} fechadas, {len(eventos)} eventos")
    return eventos


def _trailing_cfg(cfg):
    """[N-13] A política de trailing da config, já resolvida em números.

    Lida uma vez por ciclo em `atualizar()`, e não por posição: são leituras de config a menos,
    e — o que importa mais — todas as posições de um mesmo ciclo passam a ser marcadas sob a
    MESMA política. Reler a config dentro do `for` deixaria metade das posições sob uma regra e
    metade sob outra no ciclo em que alguém mexesse no painel."""
    return {"on": str(cfg.get("trailing_ativo", "1")) in ("1", "true", "True"),
            "unidade": str(cfg.get("trailing_unidade", "R")).strip(),
            "arma_r": _cfg_float(cfg, "trailing_arma_r", 3.0),     # = db.CONFIG_PADRAO
            "dist_r": _cfg_float(cfg, "trailing_dist_r", 3.0),
            "dist_preco": _cfg_float(cfg, "trailing_dist", 0.02)}


def _r_abertura(pos):
    """[N-13] 1R em PREÇO: a distância entrada→stop **da abertura**, lida de `stop_abertura`.

    Sai da coluna imutável e nunca de `pos["stop"]`. Medir o R a partir do stop vigente seria o
    defeito do [F-1] renascendo dentro do próprio conserto: o trailing move o stop, o R
    encolheria a cada ciclo, e o gatilho "1R" passaria a significar um lucro menor a cada
    passada — um trailing que se persegue e trava o vencedor cedo demais.

    0.0 = não há R mensurável (posição aberta antes da coluna existir, ou sinal sem stop). Quem
    chama trata isso como ausência, não como zero."""
    try:
        sa = pos["stop_abertura"]
    except (KeyError, IndexError):                # posição montada à mão, sem SELECT *
        return 0.0
    if not sa or not pos["entrada"]:
        return 0.0
    return abs(float(pos["entrada"]) - float(sa))


def _trailing_novo_stop(pos, preco, d, trail):
    """[N-13] O stop que o trailing propõe, ou None enquanto ele não armou.

    Duas unidades, e a escolha é da config (`trailing_unidade`):

    **"R"** põe gatilho e distância na MESMA unidade do stop — 1R = `_r_abertura`. É o conserto
    do F-19: em espaço-preço o gatilho vira ROE quando multiplicado pela alavancagem (2% de
    preço são 4% de ROE a 2x e 40% a 20x), então o trailing desarmava justamente onde a aposta
    era maior; e em unidade de risco os mesmos 2% valem 3R num stop curto e meio R num stop
    largo. Em R o gatilho significa a mesma coisa em todo trade, qualquer que seja o ativo, a
    volatilidade ou a alavancagem — que é a razão de o `be_em_R` da pesquisa já ser medido assim
    (`pesquisa/backtest_plataforma`).

    **"preco"** é o comportamento histórico, preservado expressão por expressão
    (`entrada*(1±td)` e `preco*(1∓td)`, não uma reescrita algebricamente equivalente — igualdade
    em ponto flutuante não sobrevive a "equivalente"). Ele também é o caminho das posições SEM
    `stop_abertura`: elas nasceram sob esta política e continuam sob ela. Escolher um R para
    elas exigiria adivinhar o stop de entrada a partir do stop de agora, que é exatamente a
    adivinhação que este card veio remover."""
    if not (trail["on"] and pos["stop"] and pos["entrada"]):
        return None
    r = _r_abertura(pos)
    if trail["unidade"] == "R" and r:
        if d == 1 and preco >= pos["entrada"] + trail["arma_r"] * r:
            return preco - trail["dist_r"] * r
        if d == -1 and preco <= pos["entrada"] - trail["arma_r"] * r:
            return preco + trail["dist_r"] * r
        return None
    td = trail["dist_preco"]
    if d == 1 and preco >= pos["entrada"] * (1 + td):
        return preco * (1 - td)
    if d == -1 and preco <= pos["entrada"] * (1 - td):
        return preco * (1 + td)
    return None


def _marcar_uma(pos, trail, eventos, cfg=None, precos=None, tp=None):
    """Marca UMA posição no preço ao vivo. Extraído do for de atualizar() para que o
    try/except tenha a granularidade de uma posição — os `continue` viram `return`.

    [F-12] `cfg` desce de `atualizar()` já lido, e segue para o `_pnl` — mesma razão do
    `trail`: leitura de banco a menos, e a mesma política para todas as posições do ciclo.

    [F-11] `precos` é o lote já colhido do ciclo. Ausente ou sem este ativo, o preço vem do
    `preco_ao_vivo` de sempre — o fallback é por POSIÇÃO, dentro do try dela, então uma moeda
    que o lote não trouxe não tira as outras da vigilância."""
    preco = (precos or {}).get(pos["ativo"])
    if preco is None:
        preco = preco_ao_vivo(pos["ativo"])
    d = 1 if pos["direcao"] == "LONG" else -1
    stop_lido = pos["stop"]
    # trailing: só sobe o stop (LONG) / só desce (SHORT). O `novo` só é aceito se andar a favor —
    # a catraca não muda de unidade, e um stop que anda para trás é um stop que o mercado escolhe.
    novo = _trailing_novo_stop(pos, preco, d, trail)
    if novo is not None and ((d == 1 and novo > pos["stop"]) or (d == -1 and novo < pos["stop"])):
        pos["stop"] = mercado.arred_preco(novo, 8)
    liq = _preco_liquidacao(pos["entrada"], d, pos["alavancagem"])
    hit_liq = (d == 1 and preco <= liq) or (d == -1 and preco >= liq)
    hit_stop = pos["stop"] and ((d == 1 and preco <= pos["stop"]) or (d == -1 and preco >= pos["stop"]))
    if hit_liq and hit_stop:                                # empate: o mais perto da entrada bate 1o (= backtest)
        if abs(pos["entrada"] - pos["stop"]) <= abs(pos["entrada"] - liq):
            return _fecha_stop(pos, eventos, preco, liq)
        fechar(pos["id"], "liquidacao", liq); eventos.append((pos["id"], "LIQUIDADO")); return
    if hit_liq:
        fechar(pos["id"], "liquidacao", liq); eventos.append((pos["id"], "LIQUIDADO")); return
    if hit_stop:
        return _fecha_stop(pos, eventos, preco, liq)
    # [TP-1] Take profit DEPOIS de stop e liquidação: se o mesmo poll vê os dois, a proteção
    # decide primeiro. Try PRÓPRIO, pelo mesmo motivo do try por posição do [P1-1]: uma falha ao
    # buscar velas para calcular os alvos não pode tirar ESTA posição da vigilância de stop --
    # o UPDATE do stop trailado logo abaixo tem que acontecer de qualquer jeito.
    if tp and tp["on"]:
        try:
            if _checar_tps(pos, preco, tp, cfg, eventos):
                return                                      # o último TP fechou a posição
        except Exception as e:
            log(f"TP falhou {pos['ativo']} #{pos['id']}: {type(e).__name__}: {str(e)[:140]}", "error")
    pnl, _, _ = _pnl(pos, preco, cfg)
    # Persiste o stop trailado (sobe entre ciclos), mas só por cima do stop que ESTE ciclo leu.
    # Entre a leitura e aqui há rede, e o dono pode ter levado o stop ao 0x0 nesse meio
    # (`stop_na_entrada`): gravar o valor em memória devolveria o stop antigo em silêncio.
    with db.conectar() as con:
        con.execute("UPDATE posicoes SET preco_atual=?, pnl=?, "
                    "stop=CASE WHEN stop IS ? THEN ? ELSE stop END WHERE id=? AND status='aberta'",
                    (preco, pnl, stop_lido, pos["stop"], pos["id"]))


def _plano_tps(pos, tp):
    """[TP-1] O plano de TPs da posição: o gravado, ou calculado agora (uma vez na vida dela).

    Devolve (plano, novo). `novo=True` quer dizer que os alvos não existiam até este ciclo --
    e um alvo que o preço já passou ANTES de existir não "encheu" no preço do alvo: ninguém
    tinha ordem lá. Quem chama usa isso para decidir o fill (ver `_checar_tps`)."""
    plano = alvos.ler(pos)
    if plano is not None:
        return plano, False
    raw1 = ex.fetch_ohlcv(pos["ativo"], timeframe="1h", limit=500)
    raw4 = ex.fetch_ohlcv(pos["ativo"], timeframe="4h", limit=300)
    plano = alvos.calcular(pos, raw1, raw4, tp)
    txt = json.dumps(plano)
    with db.conectar() as con:                              # só grava se ninguém gravou antes
        con.execute("UPDATE posicoes SET tps=? WHERE id=? AND status='aberta' AND tps IS NULL",
                    (txt, pos["id"]))
    pos["tps"] = txt
    resumo = " | ".join(f"TP{i + 1} {t['preco']:.6g} ({t['r']:.1f}R, {t['fonte']})"
                        for i, t in enumerate(plano["niveis"]))
    log(f"TPs #{pos['id']} {pos['direcao']} {pos['ativo']}: {resumo or 'nenhum'}")
    return plano, True


def _checar_tps(pos, preco, tp, cfg, eventos):
    """[TP-1] Realiza nos alvos. True = a posição foi fechada inteira (o último TP).

    **Fração do ORIGINAL, não do que sobrou**: TP1 de 34% são 34% do tamanho com que a posição
    abriu. A conversão para "fração do que está aberto agora" é feita aqui, e o ÚLTIMO alvo leva
    tudo o que restou -- sem isso o arredondamento deixaria uma posição de R$0,01 viva.

    **Fill**: um TP que existia antes de o preço chegar é ordem limite descansando, e enche no
    preço DELA, nunca melhor (um gap a favor não vira lucro extra no papel). Um TP que o preço
    já tinha passado quando o plano nasceu -- as posições abertas antes desta regra -- realiza a
    MERCADO, no preço de agora: é o que o operador faria ao ligar a regra.

    **O stop só se mexe aqui com `tp_stop_entrada`** (ver `_stop_na_entrada_apos_tp1`) ou com
    `tp_zero_caminho` (`_stop_na_entrada_no_caminho`). Sem as chaves, nada muda: o T17 mediu
    que a escada de stop (subir o stop a cada TP) é o que matou a cauda, e quem cuida do stop do
    que sobra é o trailing.

    **[TP-2] Resto livre.** Num plano com `resto_livre`, o último alvo realiza só a fração
    DELE, e o que sobra fica aberto sem alvo: sai pelo trailing ou pelo stop, onde o movimento
    acabar. É o plano que decide, não a config do ciclo -- ver `alvos.calcular`. Se as frações
    somarem a posição inteira, a conta abaixo dá 1 e o último alvo fecha tudo como antes."""
    plano, novo = _plano_tps(pos, tp)
    niveis = plano.get("niveis", [])
    while True:
        i, t = alvos.proximo(plano)
        if t is None or not alvos.bateu(pos["direcao"], preco, t["preco"]):
            _stop_na_entrada_apos_tp1(pos, plano, tp)
            _stop_na_entrada_no_caminho(pos, preco, plano, tp)
            return False
        ultimo = i == len(niveis) - 1
        leva_tudo = ultimo and not plano.get("resto_livre")
        fill = preco if novo else t["preco"]
        frac = 1.0 if leva_tudo else min(1.0, t["frac"] * plano["valor_inicial"] / pos["valor_reais"])
        t["feito"] = True
        t["fill"] = fill
        t["em"] = str(_agora())
        motivo = f"tp{i + 1}"
        if frac >= 0.999:
            fechar(pos["id"], motivo, fill)
            eventos.append((pos["id"], motivo))
            return True
        resto = fechar_parcial(pos, frac, motivo, fill, plano, cfg)
        if resto is None:                                   # outra thread mexeu na posição
            return False
        eventos.append((pos["id"], motivo))
        # o `pos` em memória acompanha o que o `fechar_parcial` gravou. Sem o risco aqui, um
        # SEGUNDO TP no mesmo ciclo partia do risco de abertura original e gravava risco a mais
        # no trade e na posição (soma de 60,30 para uma posição que nasceu com 45,00).
        if pos.get("risco_abertura") is not None:
            pos["risco_abertura"] = pos["risco_abertura"] * (1 - frac)
        pos["valor_reais"] = resto
        pos["tps"] = json.dumps(plano)


def _stop_na_entrada_apos_tp1(pos, plano, tp):
    """[TP-3] Com `tp_stop_entrada`, o TP1 feito leva o stop do que sobra para o preço de entrada.

    Decisão do dono (19/11), contra a medição: o T51 deu banca mediana 2.773 com a regra contra
    3.970 sem ela, e o replay dos trades reais de novembro troca de sinal entre 2,0R (+314) e o
    TP1 (−397). Ele escolheu a regra porque tira as posições que vão a +2R e voltam ao stop
    cheio (seis em novembro, ~R$600). Nasce desligada para não entrar sozinha nas contas B e C.

    Vale por estado, não por evento: olha se o TP1 do plano está `feito`, então também alcança
    a posição que bateu o TP1 antes da chave ser ligada. É catraca, igual ao trailing: só move o
    stop se a entrada estiver a favor do stop de agora, e nunca o puxa de volta de um trailing
    que já passou da entrada. Daqui em diante quem sobe o stop continua sendo o trailing.

    O stop vai no preço EXATO da entrada. Fechar nele custa a taxa dos dois lados, então "0x0"
    é uma perda pequena e não zero; é o mesmo ponto em que o trailing 3R/3R arma hoje.
    O `UPDATE` do fim de `_marcar_uma` persiste o stop novo."""
    if not tp.get("stop_entrada"):
        return
    niveis = plano.get("niveis") or []
    if not (niveis and niveis[0].get("feito")):
        return
    _stop_para_a_entrada(pos)


def _stop_para_a_entrada(pos):
    """A catraca das duas regras de 0x0: põe o stop no preço exato da entrada, só se isso aperta.
    True = mudou (em memória; quem grava é o UPDATE do fim de `_marcar_uma`)."""
    e = float(pos["entrada"])
    d = 1 if pos["direcao"] == "LONG" else -1
    s = pos["stop"]
    if not s or (d == 1 and e > s) or (d == -1 and e < s):
        pos["stop"] = e
        return True
    return False


def _stop_na_entrada_no_caminho(pos, preco, plano, tp):
    """[TP-6] Com `tp_zero_caminho`, o stop vai para a entrada ANTES do TP1, quando o preço já andou
    a fração pedida do caminho até ele (80% de fábrica).

    Pedido do dono em 16/12, depois de o ETH e o ZEC devolverem o lucro aberto. É um seguro, não um
    ganho: o T101 mediu 38.699 entradas e o trade que andou, voltou à entrada e segue vivo vale o
    mesmo que um trade novo, então o 0x0 custa em qualquer ponto; aos 80% custa −0,012R.

    Vale por estado, como a do TP1: ligar a chave com a posição já além do ponto move o stop no
    ciclo seguinte. O risco da posição sai do teto, então abre vaga para outra entrada."""
    if alvos.no_caminho(pos, preco, plano, tp.get("zero_caminho")) and _stop_para_a_entrada(pos):
        log(f"#{pos['id']} {pos['ativo']}: {tp['zero_caminho']:.0%} do caminho até o TP1, "
            f"stop na entrada ({pos['stop']:.6g})")


def stop_na_entrada(pos_id):
    """[TP-5] O dono leva, a mão, o stop de UMA posição para o preço de entrada (o "0x0").

    É o `_stop_na_entrada_apos_tp1` sem esperar o TP1, e decidido por posição. Só aperta: se o
    stop já está na entrada ou além dela (trailing), nada muda. E só com a posição no lucro: do
    outro lado da entrada o stop nasceria atravessado, e "proteger" viraria fechar a mercado.

    Devolve {"stop", "mudou"}; recusa é ValueError, com o motivo que o dono lê. Na conta em
    corretora quem troca a ordem é o `execucao`, e o livro só grava o que ela aceitou."""
    with db.conectar() as con:
        row = con.execute("SELECT * FROM posicoes WHERE id=? AND status='aberta'", (pos_id,)).fetchone()
    if not row:
        raise ValueError("a posição não está mais aberta")
    pos = dict(row)
    if pos.get("corretora"):
        import execucao
        return execucao.stop_na_entrada(pos)
    e, d = float(pos["entrada"]), (1 if pos["direcao"] == "LONG" else -1)
    if pos["stop"] and (e - float(pos["stop"])) * d <= 0:
        return {"stop": float(pos["stop"]), "mudou": False}
    recusa_stop_na_entrada(preco_ao_vivo(pos["ativo"]), e, d)
    with db.conectar() as con:                              # catraca também na escrita: o worker pode ter trailado
        n = con.execute("UPDATE posicoes SET stop=? WHERE id=? AND status='aberta' "
                        "AND (stop IS NULL OR (? - stop) * ? > 0)", (e, pos_id, e, d)).rowcount
        row = con.execute("SELECT stop FROM posicoes WHERE id=? AND status='aberta'", (pos_id,)).fetchone()
    if not row:
        raise ValueError("a posição fechou antes de o stop mudar")
    log(f"#{pos_id} {pos['ativo']}: stop levado à entrada pelo dono ({pos['stop']} -> {row['stop']})")
    return {"stop": float(row["stop"]), "mudou": bool(n)}


def recusa_stop_na_entrada(preco, entrada, d):
    """ValueError se o preço não está do lado do lucro: o stop na entrada dispararia na hora."""
    if not (float(preco) - entrada) * d > 0:
        raise ValueError(f"o preço ({float(preco):.6g}) não está no lucro em relação à entrada "
                         f"({entrada:.6g}): o stop ali fecharia a posição na hora. O stop não mudou.")


def fechar_parcial(pos, frac, motivo, preco_saida, plano, cfg=None, real=None):
    """[TP-1] Fecha a fração `frac` (do que está ABERTO) da posição e grava um trade dela.

    O pedaço fechado vira uma linha em `trades` com o próprio `valor_reais` -- então P&L, taxa,
    funding e retorno do pedaço saem das MESMAS funções do fechamento inteiro, sem fórmula
    nova. A posição continua aberta com a margem e o risco de abertura reduzidos na mesma
    proporção: quem lê o risco dela depois (tetos, `guarda_risco`) vê o que de fato está em jogo.

    Concorrência: o UPDATE exige o `valor_reais` lido. Se o worker e a API fecharem pedaços ao
    mesmo tempo, só um passa -- o mesmo padrão de rowcount do `fechar()`. Devolve a margem que
    sobrou, ou None se não fechou nada."""
    # `frac` chega do plano de TP, e o plano sai de texto de config (`tp_fracoes`). Fração
    # negativa passava: `v_fecha` negativo AUMENTAVA a margem da posição e o cap de perda do
    # `_pnl` (`pnl < -valor_reais`) virava crédito na banca. 0 fecha nada e 1 é fechar tudo, que
    # é serviço do `fechar()`. A comparação encadeada também recusa NaN.
    if not 0 < frac < 1:
        raise ValueError(f"fração de fechamento parcial inválida: {frac!r} (precisa estar entre 0 e 1)")
    v_ant = float(pos["valor_reais"])
    v_fecha = v_ant * frac
    v_resto = v_ant - v_fecha
    parte = dict(pos)
    parte["valor_reais"] = v_fecha
    pnl, taxa, move = _pnl(parte, preco_saida, cfg)
    fechado_em = str(_agora()) if real is None else real["fechado_em"]
    funding = _funding_custo(pos["ativo"], pos["aberto_em"], fechado_em, pos["direcao"],
                             v_fecha * pos["alavancagem"])
    if funding is not None:
        pnl += funding
        if pnl < -v_fecha:
            pnl = -v_fecha
    pnl, taxa, funding, extra = _lancado(real, pnl, taxa, funding)    # [LIVE-3] ver `_fechar_uma`
    risco_ab = pos.get("risco_abertura")
    risco_ini = _risco_posicao(v_fecha, pos["alavancagem"], pos["entrada"], pos["stop"])
    ret_liq = (pnl / v_fecha * 100) if v_fecha else None
    with db.conectar() as con:
        cur = con.execute(
            "UPDATE posicoes SET valor_reais=?, risco_abertura=?, tps=? "
            "WHERE id=? AND status='aberta' AND valor_reais=?",
            (v_resto, (risco_ab * (1 - frac)) if risco_ab is not None else None,
             json.dumps(plano), pos["id"], v_ant))
        if cur.rowcount != 1:
            return None
        con.execute("INSERT INTO trades(ativo,direcao,entrada,saida,valor_reais,alavancagem,"
                    "ret_pct,ret_pct_liq,pnl_reais,taxa,motivo_saida,aberto_em,fechado_em,"
                    "conviccao,sinal_id,stop,risco_inicial,funding,risco_abertura,"
                    "corretora,qty,pnl_modelo,taxa_modelo,funding_modelo) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (pos["ativo"], pos["direcao"], pos["entrada"], preco_saida, v_fecha,
                     pos["alavancagem"], move * pos["alavancagem"] * 100,
                     round(ret_liq, 6) if ret_liq is not None else None,
                     pnl, taxa, motivo, pos["aberto_em"], fechado_em, pos["conviccao"],
                     pos["sinal_id"], pos["stop"], round(risco_ini, 4),
                     round(funding, 4) if funding is not None else None,
                     round(risco_ab * frac, 4) if risco_ab is not None else None, *extra))
        banca = con.execute("SELECT atual FROM banca WHERE id=1").fetchone()["atual"]
        con.execute("UPDATE banca SET atual=? WHERE id=1", (banca + pnl,))
        if real is not None:
            real["apos"](con)
    log(f"PARCIAL #{pos['id']} {pos['direcao']} {pos['ativo']} | {motivo} {frac:.0%} @ "
        f"{preco_saida:.6g} | P&L {'R$' if real is None else 'US$'} {pnl:+.2f}")
    alertas.enviar(f"🎯 {motivo.upper()} {pos['direcao']} {pos['ativo']}\n"
                   f"P&L parcial: {'R$' if real is None else 'US$'} {pnl:+.2f}")
    push.avisar(*push.msg_parcial(pos["direcao"], pos["ativo"], pnl, motivo, frac),
                f"#pos/{pos['id']}", f"pos-{pos['id']}", tipo="parcial")
    return v_resto


def _fill_stop(stop, preco_atual, liq, d):
    """[P2-18] Preço de execução de um stop-market, e não o preço do gatilho.

    A causa do viés não é o stop estar errado — é confundir GATILHO com FILL. Entre dois
    polls do worker passam 15s, e em cripto o preço rompe o stop e segue: na corretora o
    stop-market dispara no gatilho e executa no book, que num gap está pior. Fechar no
    `stop` grava um preço em que ninguém foi executado, e o erro é sempre para o mesmo
    lado — perda menor e trailing melhor do que o real.

    Por isso o fill é o **pior** entre o stop e o preço observado, e não o stop:
    LONG executa no mais baixo dos dois, SHORT no mais alto.

    **Piso na liquidação, e ele não afrouxa nada.** Passado o preço de liquidação a
    posição não existe mais na corretora — a exchange tomou a margem no caminho, e não
    há fill pior que esse (é o mesmo argumento do card para manter a liquidação como
    está). Sem o piso, o empate stop×liquidação de `_marcar_uma` gravaria execução num
    preço em que a posição já tinha sido liquidada: o paper ficaria pessimista ALÉM do
    real, que é a mesma doença com o sinal trocado. A forma `min(stop, max(...))` é
    deliberada — o piso só encurta o gap, nunca melhora o fill para além do `stop` de
    hoje, então o resultado é sempre ≤ o atual. Aperta, nunca solta.
    """
    if d == 1:                                              # LONG: pior = mais baixo
        return min(stop, max(preco_atual, liq)) if liq else min(stop, preco_atual)
    return max(stop, min(preco_atual, liq)) if liq else max(stop, preco_atual)


def _fecha_stop(pos, eventos, preco_atual, liq):
    """Fecha por stop, distinguindo no journal: 'trailing' (stop já em lucro) vs 'stop' (perda).

    [P2-18] O sufixo `-gap` marca o fechamento em que o fill saiu pior que o gatilho. Não é
    enfeite de log: `motivo_saida` é coluna de `trades`, então medir depois quanto o gap
    custou vira uma query, sem instrumentação nova. Sem a marca, o gap fica indistinguível
    de um stop que executou no preço."""
    d = 1 if pos["direcao"] == "LONG" else -1
    em_lucro = (d == 1 and pos["stop"] >= pos["entrada"]) or (d == -1 and pos["stop"] <= pos["entrada"])
    motivo = "trailing" if em_lucro else "stop"
    fill = _fill_stop(pos["stop"], preco_atual, liq, d)
    if fill != pos["stop"]:
        motivo += "-gap"
    fechar(pos["id"], motivo, fill)
    eventos.append((pos["id"], motivo))


# ---------------------------------------------------------------------------
def _prova_funding():
    """Prova de regressão do [P2-10]: sinal do funding (LONG paga × SHORT recebe), janela
    de settlements, e — o que o card existe para consertar — falha de medição que NÃO vira
    zero. Sem rede e sem banco de produção.

        python simulador.py

    Mora dentro do módulo, e não num arquivo próprio, por uma razão de processo, não de
    desenho: a onda 1 do M2 fechou o território T-EXEC em simulador.py + validacao.py, e
    criar prova_funding.py reprovaria no portão de fronteira (§9.4/P2) mesmo com o código
    certo. Quando o P2-6 (pytest) abrir, isto é o ponto de partida para migrar."""
    global ex_fut
    import os, tempfile
    falhas = []

    def check(nome, cond, detalhe=""):
        print(("  PASSA  " if cond else "  FALHA  ") + nome + ("" if cond else f"  <- {detalhe}"))
        if not cond:
            falhas.append(nome)

    def ms(txt):   # mesma conversão naive-local -> UTC ms que _funding_custo faz
        return int(pd.Timestamp(txt).to_pydatetime().astimezone().timestamp() * 1000)

    class ExFake:
        def __init__(self, hist):
            self.hist = hist

        def fetch_funding_rate_history(self, ativo, since=None, limit=None):
            return self.hist

    class ExJanela:
        """1 settlement logo depois do início da janela — independe da data de hoje."""
        def fetch_funding_rate_history(self, ativo, since=None, limit=None):
            return [{"timestamp": since + 1, "fundingRate": 0.0001}]

    class ExQuebrado:
        def fetch_funding_rate_history(self, *a, **k):
            raise RuntimeError("HTTP 451 — servico indisponivel por restricao geografica")

    original, db_original = ex_fut, db.DB
    ab, fe, nocional = "2026-08-22 00:00:00", "2026-08-22 23:59:59", 1000.0
    try:
        # --- sinal e janela: 3 settlements DENTRO da janela + 1 fora (não pode contar)
        ex_fut = ExFake([{"timestamp": ms("2026-08-22 04:00:00"), "fundingRate": 0.0001},
                         {"timestamp": ms("2026-08-22 12:00:00"), "fundingRate": 0.0001},
                         {"timestamp": ms("2026-08-22 20:00:00"), "fundingRate": 0.0001},
                         {"timestamp": ms("2026-08-23 04:00:00"), "fundingRate": 0.0001}])
        f_long = _funding_custo("BTC/USDT", ab, fe, "LONG", nocional)
        f_short = _funding_custo("BTC/USDT", ab, fe, "SHORT", nocional)
        check("LONG paga funding>0 (custo, negativo)", f_long is not None and f_long < 0, repr(f_long))
        check("SHORT recebe funding>0 (crédito, positivo)", f_short is not None and f_short > 0, repr(f_short))
        check("LONG e SHORT são simétricos", abs(f_long + f_short) < 1e-12, f"{f_long} vs {f_short}")
        check("conta só os settlements DENTRO da janela", abs(f_long - (-0.30)) < 1e-9,
              f"{f_long} — com o 4o settlement (fora da janela) daria -0.40")

        # --- medir zero continua sendo zero: history vazio é MEDIÇÃO, não falha
        ex_fut = ExFake([])
        antes = dict(funding_medicao)
        z = _funding_custo("BTC/USDT", ab, fe, "LONG", nocional)
        check("history vazio = medição de zero, devolve 0.0", z == 0.0, repr(z))
        check("medição de zero não conta como falha", funding_medicao["falhas"] == antes["falhas"])

        # --- o card: falha de rede NÃO É ZERO
        ex_fut = ExQuebrado()
        antes = dict(funding_medicao)
        r = _funding_custo("BTC/USDT", ab, fe, "LONG", nocional)
        check("falha de medição devolve None, não 0.0", r is None, repr(r))
        check("falha incrementa o contador de falhas",
              funding_medicao["falhas"] == antes["falhas"] + 1, str(funding_medicao))
        check("falha registra o motivo (não só o fato)",
              "451" in (funding_medicao["ultimo_erro"] or ""), repr(funding_medicao["ultimo_erro"]))

        # --- persistência: é aqui que o zero falso entrava no histórico de pesquisa
        db.DB = os.path.join(tempfile.mkdtemp(), "prova_funding.db")   # nunca o banco real
        db.init_db()

        def _fecha_com(ex, direcao="LONG"):
            global ex_fut
            with db.conectar() as c:
                c.execute("INSERT INTO posicoes(ativo,direcao,entrada,valor_reais,alavancagem,stop,"
                          "preco_atual,pnl,aberto_em,status) VALUES('BTC/USDT',?,100,50,2,95,100,0,?,'aberta')",
                          (direcao, str(pd.Timestamp.now() - pd.Timedelta(hours=9))))
                pid = c.execute("SELECT last_insert_rowid()").fetchone()[0]
            ex_fut = ex
            fechar(pid, "prova", 101.0)                                # preço explícito: sem rede
            with db.conectar() as c:
                return c.execute("SELECT funding FROM trades WHERE id=(SELECT MAX(id) FROM trades)").fetchone()[0]

        nao_medido = _fecha_com(ExQuebrado())
        check("funding não medido grava NULL (ausente, não zero)", nao_medido is None, repr(nao_medido))
        medido = _fecha_com(ExJanela())      # 1 settlement × 0,0001 × (50×2) = 0,01 pago
        check("funding medido grava o valor com o sinal certo (LONG paga)",
              medido is not None and abs(medido - (-0.01)) < 1e-9, repr(medido))
    finally:
        ex_fut, db.DB = original, db_original      # nada do teste sobrevive à função
    print(f"\n  {len(falhas)} falharam")
    return 1 if falhas else 0


if __name__ == "__main__":
    import sys
    try:                                   # console do Windows em cp1252 mutila o acento
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(_prova_funding())
