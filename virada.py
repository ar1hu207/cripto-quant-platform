"""[VIR-A] Radar de virada: em que ponto da virada do diário cada moeda está.

O filtro `d1` (`tendencia.py`) só libera a compra em mediana 18 a 20 dias depois do fundo, com a
moeda 24% a 31% acima dele (FILTRO-RAPIDO de 01/12 e VIRADA-ESTRUTURA de 02/12, fora do repo). O
que existe entre o fundo e essa confirmação não tinha nome no código: este módulo dá o nome.

É LEITURA, não regra. Nada aqui lê config, grava banco ou decide trade. As funções são PURAS,
menos a última (`do_dia`, [VIR-B]), que é a leitura ao vivo: ela pega o diário que o `tendencia`
já guardou e é lida por dois lugares do motor, a anotação do sinal (`sinais.fase_d1` e
`sinais.marcas_d1`) e a rota `GET /radar` do painel. Nenhum dos dois decide trade. Existe primeiro
para a pesquisa: o backtest importa ESTAS funções, para que o que for medido seja o que roda (o
mesmo motivo de `scoring.py` ser compartilhado). Se alguma leitura virar regra, nasce desligada e
com card `toca-risco`.

O que já se sabe da leitura, para ninguém tomá-la por sinal (medido em 02/12, descritivo):
  * comprar no `repique` e segurar até o d1 confirmar EMPATA: +0,054R [−0,188; +0,306] em 2023-26
    (n 1.135) e +0,082R [−0,247; +0,473] em 2020-22 (n 552). Metade confirma, metade toma o stop;
  * o espelho (vender o `recuo` antes de o d1 virar venda) é negativo em toda célula medida;
  * `rompeu` (fundo mais alto + rompimento do topo do repique) chega DEPOIS do d1 em 39% a 47% das
    viradas: não é confirmação antecipada.

As peças:
  * `zigzag`: pivôs do diário, causais. Um topo só existe quando o FECHAMENTO fica `m × ATR(14)`
    abaixo da máxima da perna; um fundo, no espelho. É o do teste de 02/12, sem mudança;
  * `fases`: duas máquinas pequenas sobre esses pivôs, uma procurando a virada para cima e outra
    para baixo. O d1 só escolhe qual das duas a moeda mostra;
  * `amplitude`: impulso de Zweig na lista de moedas (leitura do MERCADO, não da moeda);
  * `funding30`: taxa média de funding por dia nos últimos 30 dias.

Só vela FECHADA entra, como no `tendencia.py`: a do dia corrente repinta.
"""
import time

import numpy as np
import pandas as pd

from indicadores import atr, ema, rsi

DIA_MS = 86_400_000
ATR_N = 14
M_REPIQUE = 1.5         # o repique confirma a 1,5 × ATR da mínima. Foi o mais rápido dos três medidos
MIN_VELAS = 50          # o aquecimento do d1 (EMA50), igual ao do tendencia.py
EMA_R, EMA_L = 20, 50   # o d1

# Amplitude: os números de Zweig, os mesmos da regra A de 02/12.
AMP_SPAN = 10           # média exponencial da fração de moedas em alta
AMP_JANELA = 10         # dias em que a média precisa ter estado do outro lado
AMP_MIN_MOEDAS = 8      # abaixo disso a fração não é leitura de mercado
AMP_ALTA, AMP_FRACA = 0.615, 0.40
AMP_BAIXA, AMP_FORTE = 0.385, 0.60

FUND_DIAS = 30

# Exaustão na mínima da perna: os números do pré-registro da VIRADA-1 (04/12), sem mudança.
EX_JANELA = 20          # dias de referência do volume e da mínima antiga
EX_VOL_MULT = 3.0       # V: volume do dia da mínima >= 3 × a média dos 20 dias anteriores
EX_IDADE = 3            # S: a mínima antiga que foi varrida tem pelo menos 3 dias
EX_VOLTA = 3            # S: dias para um fechamento voltar acima dela
EX_DIV_DIAS = 60        # D: distância máxima até o fundo anterior
EX_CONTAGEM = 9         # T: dias seguidos fechando abaixo do fechamento de 4 dias antes
EX_CONT_FOLGA = 3       # T: a contagem pode ter fechado até 3 dias antes da mínima
RSI_N = 14
MARCAS = ("V", "S", "D", "T")

FASES_FUNDO = ("queda", "repique", "fundo_mais_alto", "rompeu")
FASES_TOPO = ("alta", "recuo", "topo_mais_baixo", "perdeu")


def diario(raw, agora_ms):
    """Velas diárias cruas (`[abertura_ms, o, h, l, c, v]`, o formato do ccxt) -> DataFrame só com
    as FECHADAS (abertura + 1 dia já passou), na ordem do tempo."""
    fech = sorted((v for v in raw if v[0] + DIA_MS <= agora_ms), key=lambda v: v[0])
    df = pd.DataFrame([[float(x) for x in v[1:6]] for v in fech],
                      columns=["open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime([v[0] for v in fech], unit="ms")
    return df


def lado_d1(close):
    """O d1 do `tendencia.lados`, dia a dia: +1 (só compra), −1 (só venda), 0 (nenhum lado) e NaN
    no aquecimento. O valor do dia i é o que `lados` devolve com as velas fechadas até i."""
    c = pd.Series(np.asarray(close, dtype=float))
    er, el = ema(c, EMA_R), ema(c, EMA_L)
    s = np.where((er > el) & (c > el), 1.0, np.where((er < el) & (c < el), -1.0, 0.0))
    s[:MIN_VELAS - 1] = np.nan
    return s


def zigzag(df, m=M_REPIQUE):
    """Pivôs confirmados, na ordem: `[(i, tipo, nivel, i_extremo)]`.

    `tipo` +1 = FUNDO confirmado no dia `i` (o fechamento ficou `m × ATR` acima da mínima da
    perna); −1 = TOPO confirmado (fechamento `m × ATR` abaixo da máxima). `nivel` é a mínima ou a
    máxima da perna e `i_extremo` o dia em que ela aconteceu.

    Causal: o que sai até o dia `i` não muda com os dias seguintes. A perna inicial é suposta de
    alta, então o primeiro pivô de uma série que começa caindo é um topo de mentira; ele some da
    conta em poucos pivôs (ver o teste da janela de 500 velas)."""
    H, L, C = (df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    n = len(df)
    if n <= ATR_N:
        return []
    A = atr(df, ATR_N).to_numpy(dtype=float)
    out = []
    perna, hi, i_hi = 1, float(H[:ATR_N].max()), int(H[:ATR_N].argmax())
    lo, i_lo = np.nan, -1
    for i in range(ATR_N, n):
        if perna == 1:
            if H[i] > hi:
                hi, i_hi = H[i], i
            if C[i] <= hi - m * A[i]:
                out.append((i, -1, float(hi), i_hi))
                perna, lo, i_lo = -1, L[i], i
        else:
            if L[i] < lo:
                lo, i_lo = L[i], i
            if C[i] >= lo + m * A[i]:
                out.append((i, 1, float(lo), i_lo))
                perna, hi, i_hi = 1, H[i], i
    return out


def tentativas(df, m=M_REPIQUE):
    """Os dias em que nasce uma tentativa: pivô confirmado com o d1 ainda fora daquele lado.

    +1 é a TENTATIVA DE FUNDO (fundo confirmado, d1 fora da compra): a unidade que a pesquisa mede.
    −1 é o topo candidato. Mesmo formato do `zigzag`; o `nivel` é o stop da tentativa."""
    d1 = lado_d1(df["close"])
    return [p for p in zigzag(df, m) if d1[p[0]] == d1[p[0]] and d1[p[0]] != p[1]]


def fases(df, m=M_REPIQUE):
    """Uma linha por dia fechado: `d1`, `regime`, `fase`, `stop`, `ref`, `i_stop`, `ev`, `nivel`.

    Duas máquinas correm o tempo todo sobre os pivôs do `zigzag`:

      virada para CIMA   queda -> repique -> fundo_mais_alto -> rompeu
        repique          um fundo foi confirmado; `stop` = a mínima dele
        fundo_mais_alto  o topo do repique foi confirmado e o fundo seguinte ficou ACIMA do anterior
        rompeu           fechamento acima do topo do repique (`ref`)
        volta a `queda`  quando a mínima do dia toca o `stop`: a tentativa falhou

      virada para BAIXO  alta -> recuo -> topo_mais_baixo -> perdeu     (o espelho)

    `regime` é o último lado não nulo do d1: −1 mostra a máquina de cima, +1 a de baixo. Com o d1
    em zero (nenhum lado) o regime anterior continua valendo, porque é justamente nesse trecho que
    a virada está em aberto. `fase` é None no aquecimento e enquanto o d1 nunca teve lado.

    `ev`/`nivel` repetem o pivô confirmado no dia (0 quando não há), para quem precisa do evento."""
    H, L, C = (df[k].to_numpy(dtype=float) for k in ("high", "low", "close"))
    n = len(df)
    d1 = lado_d1(C)
    piv = {p[0]: p for p in zigzag(df, m)}
    fase = np.full(n, None, dtype=object)
    regime, ev = np.zeros(n), np.zeros(n)
    stop, ref, nivel = (np.full(n, np.nan) for _ in range(3))
    i_stop = np.full(n, -1)
    nan = float("nan")
    ef, sf, rf, kf = "queda", nan, nan, -1      # máquina da virada para cima
    et, st, rt, kt = "alta", nan, nan, -1       # máquina da virada para baixo
    reg = 0
    for i in range(n):
        # 1) a tentativa viva morre quando o preço toca o stop. Vem ANTES do pivô do dia: um dia
        #    que fura a mínima e fecha longe dela mata a tentativa velha e abre uma nova.
        if ef != "queda" and L[i] <= sf:
            ef, sf, rf, kf = "queda", nan, nan, -1
        if et != "alta" and H[i] >= st:
            et, st, rt, kt = "alta", nan, nan, -1
        p = piv.get(i)
        if p is not None:
            _, tipo, niv, k = p
            ev[i], nivel[i] = tipo, niv
            if tipo == 1:                                   # fundo confirmado
                if ef == "queda":
                    ef, rf = "repique", nan
                elif ef == "repique":
                    ef = "fundo_mais_alto"
                sf, kf = niv, k
                if et != "alta":
                    rt = niv                                # o fundo do recuo
            else:                                           # topo confirmado
                if et == "alta":
                    et, rt = "recuo", nan
                elif et == "recuo":
                    et = "topo_mais_baixo"
                st, kt = niv, k
                if ef != "queda":
                    rf = niv                                # o topo do repique
        if ef == "fundo_mais_alto" and rf == rf and C[i] > rf:
            ef = "rompeu"
        if et == "topo_mais_baixo" and rt == rt and C[i] < rt:
            et = "perdeu"
        if d1[i] == 1 or d1[i] == -1:
            reg = int(d1[i])
        regime[i] = reg
        if reg == -1:
            fase[i], stop[i], ref[i], i_stop[i] = ef, sf, rf, kf
        elif reg == 1:
            fase[i], stop[i], ref[i], i_stop[i] = et, st, rt, kt
    return pd.DataFrame({"d1": d1, "regime": regime, "fase": fase, "stop": stop, "ref": ref,
                         "i_stop": i_stop, "ev": ev, "nivel": nivel}, index=df.index)


def fase_de(raw, agora_ms, m=M_REPIQUE):
    """A leitura de HOJE de uma moeda, das velas diárias cruas. `fase` None = sem leitura (menos
    de 50 velas fechadas ou d1 que nunca teve lado): ausência de medição, não "queda".

    `dist_stop_pct` é quanto o último fechamento está do stop da tentativa viva, em % do preço;
    `dias_extremo` é há quantos dias fechados aconteceu a mínima (ou máxima) que serve de stop."""
    vazio = {"fase": None, "regime": 0, "d1": None, "stop": None, "ref": None,
             "dist_stop_pct": None, "dias_extremo": None, "close": None}
    df = diario(raw, agora_ms)
    if len(df) < MIN_VELAS:
        return vazio
    u = fases(df, m).iloc[-1]
    c = float(df["close"].iloc[-1])
    # `isinstance`, não `is None`: conforme a versão do pandas a coluna de texto devolve o vazio
    # como None ou como NaN, e NaN passaria por uma fase.
    fase = u.fase if isinstance(u.fase, str) else None
    out = dict(vazio, fase=fase, regime=int(u.regime), close=c,
               d1=None if u.d1 != u.d1 else int(u.d1))
    if fase is not None and u.stop == u.stop and c > 0:
        out["stop"] = float(u.stop)
        out["dist_stop_pct"] = round(abs(c - float(u.stop)) / c * 100, 2)
        out["dias_extremo"] = int(len(df) - 1 - u.i_stop)
        out["ref"] = None if u.ref != u.ref else float(u.ref)
    return out


def amplitude(closes):
    """Impulso de amplitude (Zweig) numa tabela dia × moeda de fechamentos diários FECHADOS.

    `r` = fração das moedas que fecharam em alta (precisa de 8 com dado), `z` = média exponencial
    de 10 dias de `r`. Impulso de ALTA no dia em que `z` passa de 0,615 tendo estado abaixo de 0,40
    em algum dos 10 dias anteriores; de BAIXA no espelho. `lado` é o do último impulso e vale para
    o mercado inteiro. Colunas: `n`, `r`, `z`, `impulso` (só nos dias de impulso), `lado`.

    Medido só como filtro dos trades do bot (02/12): +0,228R em 2023-26 e −0,159R em 2020-22.
    Pista de uma janela, não regra."""
    ok = closes.notna() & closes.shift(1).notna()
    n = ok.sum(axis=1)
    r = ((closes > closes.shift(1)) & ok).sum(axis=1) / n.where(n >= AMP_MIN_MOEDAS)
    z = r.ewm(span=AMP_SPAN, adjust=False).mean()
    mn = z.shift(1).rolling(AMP_JANELA).min()
    mx = z.shift(1).rolling(AMP_JANELA).max()
    imp = pd.Series(np.where((z > AMP_ALTA) & (mn < AMP_FRACA), 1.0,
                             np.where((z < AMP_BAIXA) & (mx > AMP_FORTE), -1.0, np.nan)), index=z.index)
    return pd.DataFrame({"n": n, "r": r, "z": z, "impulso": imp, "lado": imp.ffill()})


def amplitude_de(mapa_raw, agora_ms):
    """A leitura de HOJE do mercado, de `{ativo: velas diárias cruas}`. `lado` None enquanto não
    houve impulso; `z` None sem 8 moedas com dado."""
    cols = {a: diario(raw, agora_ms)["close"] for a, raw in mapa_raw.items()}
    cols = {a: s for a, s in cols.items() if len(s)}
    if not cols:
        return {"z": None, "lado": None, "n": 0}
    u = amplitude(pd.DataFrame(cols).sort_index()).iloc[-1]
    return {"z": None if u.z != u.z else round(float(u.z), 4),
            "lado": None if u.lado != u.lado else int(u.lado), "n": int(u.n)}


def funding30(registros, agora_ms, dias=FUND_DIAS):
    """Taxa média de funding POR DIA nos últimos `dias` dias, de `[(ts_ms, taxa)]`. Negativa = o
    vendido paga o comprado, a leitura de "todo mundo vendido" em escala de semanas.

    A janela é de TEMPO, não de 90 registros: o intervalo do funding muda entre contratos (8h, 4h,
    1h), e 90 registros de um contrato de 4h seriam 15 dias. Com intervalo de 8h as duas contas
    são a mesma. Registro depois de `agora_ms` não entra. None quando a história não cobre a
    janela inteira: moeda recém-listada não tem leitura, e zero seria uma leitura."""
    ini = agora_ms - dias * DIA_MS
    regs = [(t, float(x)) for t, x in registros if t <= agora_ms]
    if not regs or min(t for t, _ in regs) > ini:
        return None
    jan = [x for t, x in regs if t > ini]
    if not jan:
        return None
    return sum(jan) / dias


# ------------------------------------------------------------------ exaustão no fundo

def volume_usdt(df):
    """Volume do dia em moeda de cotação. A pesquisa mediu com o volume em USDT do perp
    (`volume_usdt`); o diário do spot que o motor lê só traz o volume na moeda-base, e aí vale
    volume × fechamento. As duas contas concordam em quase todo dia (paridade conferida fora do
    repo: `testes/VIRADA-1/paridade_modulo.py`)."""
    if "volume_usdt" in df:
        return df["volume_usdt"].to_numpy(dtype=float)
    return (df["volume"] * df["close"]).to_numpy(dtype=float)


def fundos_com_marcas(df, m=M_REPIQUE):
    """Todo fundo confirmado pelo `zigzag`, com as marcas de exaustão da mínima da perna:
    `[(i, nivel, e, marcas)]`. `i` é o dia da confirmação, `e` o dia da mínima, `marcas` a tupla
    das letras presentes, na ordem de `MARCAS`. `marcas` é None quando `e` < 20: sem história
    para medir, que é ausência de leitura e não "sem exaustão".

      V  clímax de volume: o volume do dia `e` é >= 3 × a média dos 20 dias anteriores
      S  varredura: a mínima de `e` perde a menor mínima de `e-20` a `e-3` e algum fechamento de
         `e` até `min(e+3, i)` volta acima dela
      D  divergência: há um fundo anterior do zigzag a até 60 dias com mínima MAIOR e RSI(14) MENOR
      T  contagem de 9: nove dias seguidos fechando abaixo do fechamento de 4 dias antes,
         completados entre `e-3` e `e`

    Medido na VIRADA-1 (04/12, perp + funding, 24 moedas, tentativa de fundo com o d1 fora da
    compra; descoberta, as duas janelas já vistas): com alguma marca +0,146R (2023-26, n 827) e
    +0,276R (2020-22, n 374); sem nenhuma −0,086R (n 343) e −0,190R (n 164). A diferença, +0,306R
    [+0,111; +0,504], é positiva nos 7 anos e fica acima de 200 placebos. NÃO passou no critério:
    o R com a marca, somado, tem IC 90% [−0,016; +0,395]. Contado depois de ver a saída: uma marca
    só fica em zero (+0,034 e +0,009); duas, +0,375 (n 279) e +0,554 (n 123).

    Tudo aqui usa só o que existe no fechamento do dia `i`: é causal como o `zigzag`."""
    L, C = (df[k].to_numpy(dtype=float) for k in ("low", "close"))
    V = volume_usdt(df)
    r = rsi(pd.Series(C), RSI_N).to_numpy(dtype=float)
    cont = np.zeros(len(C), dtype=int)
    for k in range(4, len(C)):
        cont[k] = cont[k - 1] + 1 if C[k] < C[k - 4] else 0
    out, antes = [], []
    for (i, tipo, nivel, e) in zigzag(df, m):
        if tipo != 1:
            continue
        marcas = None
        if e >= EX_JANELA:
            ref = L[e - EX_JANELA:e - EX_IDADE + 1].min()
            tem = {"V": V[e] >= EX_VOL_MULT * V[e - EX_JANELA:e].mean(),
                   "S": L[e] < ref and bool((C[e:min(e + EX_VOLTA, i) + 1] > ref).any()),
                   "D": any(e - e0 <= EX_DIV_DIAS and L[e] < L[e0] and r[e] > r[e0] for e0 in antes),
                   "T": bool((cont[max(e - EX_CONT_FOLGA, 0):e + 1] >= EX_CONTAGEM).any())}
            marcas = tuple(k for k in MARCAS if tem[k])
        out.append((i, float(nivel), e, marcas))
        antes.append(e)
    return out


def forca_de(marcas):
    """O nome da leitura: "forte" (duas marcas ou mais), "fraca" (uma), "sem" (nenhuma) e None
    sem leitura. O corte em duas veio DEPOIS de ver a saída da VIRADA-1: é rótulo, não regra."""
    if marcas is None:
        return None
    return "forte" if len(marcas) >= 2 else ("fraca" if len(marcas) == 1 else "sem")


def leitura(df, m=M_REPIQUE):
    """`fases` com a exaustão da tentativa de fundo VIVA em cada dia: acrescenta `marcas` (tupla
    ou None), `n_marcas` (NaN sem leitura) e `i_conf` (o dia em que aquele fundo foi confirmado;
    −1 quando não há tentativa viva). Só nas fases `repique`, `fundo_mais_alto` e `rompeu`: fora
    delas não há tentativa de fundo para qualificar. A tentativa viva é a do fundo mais recente
    (é a mínima dele que serve de stop); num `fundo_mais_alto` isso é o fundo que NÃO renovou a
    mínima, e por construção ele quase nunca tem marca."""
    f = fases(df, m)
    por_e = {e: (i, marcas) for (i, _, e, marcas) in fundos_com_marcas(df, m)}
    marcas = np.full(len(f), None, dtype=object)
    n = np.full(len(f), np.nan)
    i_conf = np.full(len(f), -1)
    viva = f.fase.isin(FASES_FUNDO[1:]).to_numpy()
    for k in np.where(viva)[0]:
        achou = por_e.get(int(f.i_stop.iloc[k]))
        if achou is None:
            continue
        i_conf[k] = achou[0]
        if achou[1] is not None:
            marcas[k], n[k] = achou[1], len(achou[1])
    return f.assign(marcas=marcas, n_marcas=n, i_conf=i_conf)


def leitura_de(raw, agora_ms, m=M_REPIQUE):
    """A leitura de HOJE de uma moeda, das velas diárias cruas: tudo do `fase_de` mais, quando há
    tentativa de fundo viva, `marcas` (lista), `n_marcas`, `forca`, `dias_confirmacao` (há quantos
    dias fechados o fundo foi confirmado), `entrada` (o fechamento daquele dia, que é o preço que
    a pesquisa mediu) e `var_entrada_pct` (quanto o preço já andou desde então)."""
    out = dict(fase_de(raw, agora_ms, m), marcas=None, n_marcas=None, forca=None,
               dias_confirmacao=None, entrada=None, var_entrada_pct=None)
    if out["fase"] not in FASES_FUNDO[1:]:
        return out
    df = diario(raw, agora_ms)
    u = leitura(df, m).iloc[-1]
    if u.i_conf < 0:
        return out
    ent = float(df["close"].iloc[int(u.i_conf)])
    out.update(dias_confirmacao=int(len(df) - 1 - u.i_conf), entrada=ent,
               var_entrada_pct=round((out["close"] / ent - 1) * 100, 2) if ent > 0 else None)
    if isinstance(u.marcas, tuple):
        out.update(marcas=list(u.marcas), n_marcas=len(u.marcas), forca=forca_de(u.marcas))
    return out


# ------------------------------------------------------------------ ao vivo

_cache = {}     # ativo -> (as velas cruas lidas, a leitura delas)


def do_dia(ativo, agora_ms=None, buscar=True):
    """[VIR-B] A `leitura_de` de HOJE de `ativo`, sobre o diário que o `tendencia` guarda para o
    filtro [TD-1]: o mesmo dado, a mesma requisição por ativo por dia UTC. Levanta em falha de
    rede, como o `tendencia`: quem chama decide o que fazer com a ausência.

    `buscar=False` não vai à rede: devolve None se o diário de hoje ainda não foi lido.

    A conta é refeita só quando o `tendencia` troca as velas (virada do dia UTC, ou cache dele
    limpo): a memória daqui é presa ao OBJETO das velas, não a um relógio próprio, para nunca
    haver duas idades do mesmo diário no processo.

    O `import` é tardio de propósito: o `tendencia` puxa o cliente da corretora, e as funções
    puras acima precisam continuar importáveis por quem só tem velas em disco (a pesquisa)."""
    import tendencia
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms
    raw = tendencia.diario(ativo, agora_ms, buscar=buscar)
    if raw is None:
        return None
    ent = _cache.get(ativo)
    if not ent or ent[0] is not raw:
        ent = (raw, leitura_de(raw, agora_ms))
        _cache[ativo] = ent
    return ent[1]
