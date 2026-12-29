"""
Dados de mercado: sentimento (Fear & Greed + breadth) e "smart money" (funding
rate = multidão posicionada + zonas de liquidez = topos/fundos onde stops/liquidações
se acumulam). Tudo de fonte pública/grátis.

Honestidade: mapa de liquidação REAL (Coinglass/Hyblock) exige dados pagos. Aqui é
um PROXY: funding mostra a multidão, e os swing highs/lows mostram onde a liquidez
(stops) provavelmente está — pra onde o preço costuma ser "puxado".
"""
import json
import threading
import time
import urllib.request

import ccxt

import db
import precos_ordem

# [memoria] Os DOIS clientes ccxt do processo inteiro. `simulador` e `signal_engine` apontam para
# estes em vez de instanciar os seus: cada `ccxt.binance` carrega a tabela de mercados inteira da
# Binance (4.650 mercados, spot + perp + futuro) e ela custa ~110 MB de RSS por copia -- medido em
# 2026-09-24. Eram tres copias do spot e duas do perp num processo de ~470 MB numa VM de 892 MiB.
# Este `ex_spot` ja era compartilhado entre o worker e as rotas da API; compartilhar com os outros
# dois modulos nao cria concorrencia nova. Os testes continuam trocando `simulador.ex` e
# `signal_engine.ex` por NOME de modulo (monkeypatch), o que segue valendo.
ex_spot = ccxt.binance({"enableRateLimit": True})
ex_fut = ccxt.binanceusdm({"enableRateLimit": True})
_cache = {"sent": None, "sent_t": 0.0}
_tcache = {}                                   # ativo -> (ts, ticker cru do ccxt); guarda so o que esta fresco
_tlock = threading.Lock()                      # o worker e as rotas da API mexem no `_tcache`


def arred_preco(x, casas=6):
    """Arredonda um preço sem destruir moeda de preço baixo.

    Stop e limite eram `round(x, 6)`: seis casas DECIMAIS. Para BTC isso sobra; para uma moeda
    a 0,00001234 sobram dois algarismos, e o stop de 5% virava 2,76%. Abaixo de 1e-6 o stop do
    LONG arredondava para ACIMA da entrada e a posição fechava no ciclo seguinte pagando taxa.
    A lista padrão de 24 ativos não tem moeda assim, mas o `POST /config` aceita qualquer par.

    De 1 para cima fica exatamente como era (`casas` decimais). Abaixo de 1 valem oito
    algarismos SIGNIFICATIVOS, que é mais do que o tick de qualquer par da Binance."""
    x = float(x)
    return round(x, casas) if abs(x) >= 1 else float(f"{x:.8g}")


def par_listado(ativo):
    """O par existe na corretora? `None` quando ainda não dá para saber.

    O ccxt só conhece a tabela de mercados depois do primeiro contato com a rede
    (`load_markets`, que qualquer `fetch_*` dispara). Antes disso a resposta honesta é "não
    sei", e quem chama decide: recusar aí trocaria um par ruim por função nenhuma quando a
    rede cai."""
    mk = getattr(ex_spot, "markets", None)
    return (ativo in mk) if mk else None


def _buscar_tickers(faltam):
    """Um `fetch_tickers` pelo lote, SEM os pares que a corretora não lista.

    O ccxt recusa o lote INTEIRO se um símbolo não existe (`BadSymbol`), e a recusa virava
    `{}`: um plano de DCA criado com um par inexistente zerava o valor de TODOS os planos no
    painel (P&L −100% em cada um), e um ativo ruim no `/precos` apagava os outros da resposta.
    Tirar o desconhecido antes de pedir devolve ao erro o tamanho dele: um par ausente."""
    conhecidos = [a for a in faltam if par_listado(a) is not False]
    if not conhecidos:
        return {}
    try:
        lote = ex_spot.fetch_tickers(conhecidos) or {}
        for a, t in lote.items():                              # [G4] copia em memoria
            if isinstance(t, dict):                            # par ruim não leva o lote junto
                precos_ordem.viu(a, t.get("last"), t.get("bid"), t.get("ask"))
        return lote
    except Exception:
        return {}                              # falhou: quem chama vê o ativo AUSENTE, nunca um zero


def _tickers(ativos):
    """Tickers crus de vários ativos: 1 request (fetch_tickers) pelo que venceu, cache
    de 5s POR ATIVO. É o único ponto do módulo que fala com o ccxt por lista de ativo —
    cache por consumidor, chaveado pela lista pedida, faz listas diferentes se
    invalidarem entre si e a janela de 5s nunca acertar.

    O cache é lido pelo worker e pelas rotas da API, em threads diferentes. A faxina dos
    vencidos era `del` sobre uma lista calculada antes: duas threads calculavam a mesma lista e
    a segunda levantava `KeyError` (500 no `/precos`, DCA zerado no `/estado`). O lock cobre só
    o dicionário; a rede fica FORA dele, para uma cotação lenta de uma rota não segurar a
    marcação de stop do worker."""
    agora = time.time()
    with _tlock:
        for a in [k for k, (t, _) in _tcache.items() if agora - t >= 5]:
            _tcache.pop(a, None)               # vencido sai: estar no cache já significa estar fresco
        faltam = [a for a in ativos if a not in _tcache]
    if faltam:
        novos = _buscar_tickers(faltam)
        with _tlock:
            for a in faltam:
                _tcache[a] = (agora, novos.get(a))  # o que não voltou entra como None: a ausência
                                                    # também é cacheada, senão um símbolo que a
                                                    # corretora não lista refaz o request sempre
    with _tlock:
        achados = {a: _tcache.get(a) for a in ativos}
    return {a: ent[1] for a, ent in achados.items() if ent and ent[1]}


def precos(ativos):
    """Preço ao vivo (last) de vários ativos num request só (fetch_tickers). Cache 5s."""
    return {a: t["last"] for a, t in _tickers(ativos).items()}


def _rotulo_fg(valor):
    """O rótulo do Fear & Greed, derivado do NÚMERO (faixas próximas das da alternative.me; na
    borda entre duas faixas o rótulo pode diferir do dela por um ponto).

    Era o `value_classification` da resposta, repassado como veio. É texto de terceiro, e o
    painel clássico o escrevia em `innerHTML` sem escape: quem controlasse a resposta daquela
    API punha HTML na página onde mora a credencial do painel, a cada 60 s e sem clique. O
    número já chega como `int`; o texto passa a ser nosso."""
    if valor < 25:
        return "Extreme Fear"
    if valor < 46:
        return "Fear"
    if valor < 55:
        return "Neutral"
    if valor < 76:
        return "Greed"
    return "Extreme Greed"


def fear_greed():
    try:
        with urllib.request.urlopen("https://api.alternative.me/fng/?limit=1", timeout=6) as r:
            d = json.load(r)["data"][0]
        valor = max(0, min(100, int(d["value"])))
        return {"valor": valor, "label": _rotulo_fg(valor)}
    except Exception:
        return None


def breadth():
    ativos = [a.strip() for a in db.get_config()["ativos"].split(",") if a.strip()]
    tk = _tickers(ativos)                  # 1 request pelos 24, nao 24 sequenciais
    up = tot = 0
    soma = 0.0
    for a in ativos:
        p = (tk.get(a) or {}).get("percentage")
        if p is None:                      # nao veio na resposta, ou par sem estatistica de 24h:
            continue                       # leitura AUSENTE, nao zero - fica fora de tot
        tot += 1                           # daqui pra baixo o ativo entra nos tres contadores ou em nenhum
        soma += p
        up += 1 if p > 0 else 0
    if not tot:
        return None
    return {"pct_subindo": round(up / tot * 100), "variacao_media": round(soma / tot, 2), "n": tot}


def sentimento():
    if _cache["sent"] is None or time.time() - _cache["sent_t"] > 60:
        _cache["sent"] = {"fear_greed": fear_greed(), "breadth": breadth()}
        _cache["sent_t"] = time.time()
    return _cache["sent"]


def funding(ativo):
    try:
        fr = ex_fut.fetch_funding_rate(ativo)
        precos_ordem.viu_marks({ativo: fr.get("markPrice")})   # [G4] o mark vem na mesma resposta
        return round(fr["fundingRate"] * 100, 4)   # em %
    except Exception:
        return None


_fcache = {"r": [], "t": 0.0}


def _settlements_dia(info):
    """Quantos settlements de funding por dia (8h=3, 4h=6). Lê o intervalo do ccxt; fallback 3."""
    iv = (info or {}).get("interval")                       # ex '8h', '4h' (ccxt unified)
    try:
        h = int(str(iv).rstrip("hH"))
        return (24 / h) if h else 3
    except Exception:
        return 3


def funding_ranking(thr_anual=15.0):
    """Funding de todas as moedas, anualizado (settlement POR MOEDA × 365) + flag 'gordo'
    (>=thr_anual%/ano). Gatilho do carry: quando engorda, há prêmio. Cache 60s."""
    if time.time() - _fcache["t"] < 60 and _fcache["r"]:
        return _fcache["r"]
    ativos = [a.strip() for a in db.get_config()["ativos"].split(",") if a.strip()]
    try:
        todos = ex_fut.fetch_funding_rates(ativos)         # 1 request pra todos
        precos_ordem.viu_marks({a: (i or {}).get("markPrice") for a, i in todos.items()})   # [G4]
    except Exception:
        todos = {}
    out = []
    for a in ativos:
        info = todos.get(a) or {}
        fr = info.get("fundingRate")
        if fr is None:
            f = funding(a)                                  # fallback por moeda
            fr = f / 100 if f is not None else None
        if fr is None:
            continue
        sett = _settlements_dia(info)                       # 8h=3/dia, 4h=6/dia (corrige o ×3 fixo)
        anual = round(fr * sett * 365 * 100, 1)
        out.append({"ativo": a, "funding_pct": round(fr * 100, 4), "settl_dia": round(sett, 1),
                    "anual": anual, "gordo": anual >= thr_anual})
    out.sort(key=lambda x: -x["anual"])
    _fcache.update(r=out, t=time.time())
    return out


def zonas_liquidez(ativo, tf="1h", limite=200, k=5):
    raw = ex_spot.fetch_ohlcv(ativo, timeframe=tf, limit=limite)
    highs = [c[2] for c in raw]
    lows = [c[3] for c in raw]
    preco = raw[-1][4]
    topos, fundos = [], []
    for i in range(k, len(raw) - k):
        if highs[i] == max(highs[i - k:i + k + 1]):
            topos.append(round(highs[i], 6))
        if lows[i] == min(lows[i - k:i + k + 1]):
            fundos.append(round(lows[i], 6))
    acima = sorted(set(t for t in topos if t > preco))[:3]              # liquidez acima
    abaixo = sorted(set(f for f in fundos if f < preco), reverse=True)[:3]  # liquidez abaixo
    return {"preco": preco, "liquidez_acima": acima, "liquidez_abaixo": abaixo}


def smartmoney(ativo):
    f = funding(ativo)
    leitura = None
    if f is not None:
        if f > 0.01:
            leitura = "🔴 longs lotados (funding alto) → risco de squeeze pra BAIXO (liquidar longs)"
        elif f < -0.01:
            leitura = "🟢 shorts lotados (funding negativo) → risco de squeeze pra CIMA (liquidar shorts)"
        else:
            leitura = "⚪ funding neutro — sem multidão clara"
    return {"funding_pct": f, "leitura_funding": leitura, **zonas_liquidez(ativo)}


def book(ativo, prof=0.01):
    """Lê o order book + trades recentes: pressão compra/venda, paredes (dinheiro
    grande), e split dinheiro grande vs pequeno. Tudo de dados públicos."""
    try:
        ob = ex_spot.fetch_order_book(ativo, 100)
        trades = ex_spot.fetch_trades(ativo, limit=200)
    except Exception:
        return None
    bids, asks = ob["bids"], ob["asks"]
    if not bids or not asks:
        return None
    mid = (bids[0][0] + asks[0][0]) / 2
    precos_ordem.viu(ativo, trades[-1].get("price") if trades else None, bids[0][0], asks[0][0])  # [G4]
    bid_val = sum(p * q for p, q in bids if p >= mid * (1 - prof))   # $ de compra perto do preço
    ask_val = sum(p * q for p, q in asks if p <= mid * (1 + prof))   # $ de venda perto do preço
    tot = (bid_val + ask_val) or 1
    pb = max(bids[:50], key=lambda x: x[0] * x[1])                   # maior parede de compra
    pa = max(asks[:50], key=lambda x: x[0] * x[1])                   # maior parede de venda

    comprou = sum(t["amount"] * t["price"] for t in trades if t["side"] == "buy")
    vendeu = sum(t["amount"] * t["price"] for t in trades if t["side"] == "sell")
    vals = sorted(t["amount"] * t["price"] for t in trades)
    lim = vals[int(len(vals) * 0.9)] if vals else 0                  # top 10% = "dinheiro grande"
    gb = sum(t["amount"] * t["price"] for t in trades if t["amount"] * t["price"] >= lim and t["side"] == "buy")
    gs = sum(t["amount"] * t["price"] for t in trades if t["amount"] * t["price"] >= lim and t["side"] == "sell")
    return {
        "mid": round(mid, 6),
        "pressao_compra": round(bid_val / tot * 100, 1),            # % do book do lado comprador
        "parede_compra": {"preco": round(pb[0], 6), "valor": round(pb[0] * pb[1])},
        "parede_venda": {"preco": round(pa[0], 6), "valor": round(pa[0] * pa[1])},
        "fluxo_comprador": round(comprou / ((comprou + vendeu) or 1) * 100, 1),  # % taker comprando
        "grande_compra": round(gb), "grande_venda": round(gs),
        "lado_grande": "COMPRA" if gb > gs else ("VENDA" if gs > gb else "neutro"),
    }
