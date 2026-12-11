"""[DX-1] Coletor das liquidações da Binance USDⓈ-M, ao vivo.

Por que existe: o decisor de exaustão (`exaustao.py`) não pode entrar NA DIREÇÃO de uma cascata
de liquidação em curso. Vender logo depois que os comprados foram liquidados é vender o fundo do
pavio (o short de BTC de 10/12, 13:00, entrou 0,3% acima da mínima do dia). E a cascata CONTRA
o movimento que ele quer desfazer (vendidos liquidados num repique) é sinal de que o repique
queimou o combustível. A Binance não serve histórico de liquidação (o `allForceOrders` saiu da
API), então o dado só existe daqui para frente, coletado por este módulo.

Fonte: o canal público `!forceOrder@arr` (todas as moedas, sem chave). A Binance manda no máximo
um evento por símbolo a cada 1.000 ms (o maior), então a soma SUBESTIMA o volume liquidado: é um
medidor de intensidade, não de contabilidade. O decisor compara o valor com o volume negociado no
mesmo período, e essa razão é o que ele lê.

Grava em `liquidacoes` blocos de 5 minutos por símbolo e por lado da POSIÇÃO liquidada ('long' =
ordem forçada de venda). Só os símbolos da lista de ativos da conta, para não encher o disco
(a cota do contêiner é dividida com a pesquisa, ver RUNBOOK). Retenção de 14 dias.

Nunca fica no caminho do dinheiro: roda em thread própria, só sobe com `dx_ativo` ligado, e
quando falha (sem a biblioteca, sem rede) o decisor lê "sem dado" e segue só com o open interest.
"""
import json
import threading
import time

import db
from logbot import log

# A Binance separou os canais de futuros por família: o de mercado (liquidação inclusive) mora em
# `/market/ws`. No caminho antigo `/ws` a conexão abre e fica MUDA, sem erro nenhum: medido no
# dl380 em 11/12/2026, 90 s com 0 mensagens em `/ws` (nem `btcusdt@aggTrade`) e 38 em `/market/ws`.
URL = "wss://fstream.binance.com/market/ws/!forceOrder@arr"
BLOCO_MS = 5 * 60 * 1000
RETENCAO_DIAS = 14
GRAVA_S = 60                     # de quanto em quanto tempo o acumulado vai para o banco
SEM_DADO_S = 15 * 60             # sem mensagem há mais que isso = coletor fora do ar

_lock = threading.Lock()
_acum = {}                       # (bloco_ms, simbolo, lado) -> [usd, n]
_estado = {"ligado": False, "conectado": False, "ultima_msg": None, "msgs": 0, "erro": None,
           "desde": None}
_simbolos = set()
_thread = None
_ws = None                        # a conexão viva, para `parar()` fechar


def simbolo(ativo):
    return str(ativo).split(":")[0].replace("/", "").upper()


def interpretar(msg):
    """Um evento do canal -> (simbolo, lado_da_posicao, usd, t_ms), ou None.

    `S` é o lado da ORDEM forçada: SELL fecha um comprado (lado 'long'), BUY fecha um vendido.
    O valor é o acumulado preenchido (`z`) vezes o preço médio (`ap`); sem preenchimento, a
    quantidade original (`q`) vezes o preço (`p`)."""
    try:
        o = msg.get("o") if isinstance(msg, dict) else None
        if not o:
            return None
        lado = {"SELL": "long", "BUY": "short"}.get(str(o.get("S")).upper())
        if lado is None:
            return None
        qtd = float(o.get("z") or 0) or float(o.get("q") or 0)
        preco = float(o.get("ap") or 0) or float(o.get("p") or 0)
        usd = qtd * preco
        t = int(o.get("T") or msg.get("E") or 0)
        if usd <= 0 or t <= 0:
            return None
        return str(o.get("s")).upper(), lado, usd, t
    except (TypeError, ValueError, AttributeError):
        return None


def registrar(sim, lado, usd, t_ms):
    """Soma o evento no bloco de 5 min. Ignora símbolo fora da lista (se a lista existir)."""
    if _simbolos and sim not in _simbolos:
        return
    chave = (int(t_ms // BLOCO_MS) * BLOCO_MS, sim, lado)
    with _lock:
        a = _acum.setdefault(chave, [0.0, 0])
        a[0] += usd
        a[1] += 1


def gravar(agora_ms=None):
    """Descarrega o acumulado no banco (soma ao que já houver no bloco) e poda o antigo."""
    agora_ms = time.time() * 1000 if agora_ms is None else agora_ms
    with _lock:
        lote = [(k[0], k[1], k[2], v[0], v[1]) for k, v in _acum.items()]
        _acum.clear()
    with db.conectar() as con:
        if lote:
            con.executemany(
                "INSERT INTO liquidacoes(bloco_ms,simbolo,lado,usd,n) VALUES(?,?,?,?,?) "
                "ON CONFLICT(bloco_ms,simbolo,lado) DO UPDATE SET usd=usd+excluded.usd, n=n+excluded.n",
                lote)
        con.execute("DELETE FROM liquidacoes WHERE bloco_ms < ?",
                    (int(agora_ms - RETENCAO_DIAS * 86400 * 1000),))
    return len(lote)


def soma(ativo, desde_ms, ate_ms=None):
    """`{"long": usd, "short": usd}` liquidado no ativo entre `desde_ms` e `ate_ms` (blocos de
    5 min que começam dentro da janela, mais o que ainda está na memória). None se o coletor
    não está de pé: quem lê distingue "zero liquidação" de "não sei"."""
    if not saudavel():
        return None
    ate_ms = time.time() * 1000 if ate_ms is None else ate_ms
    sim = simbolo(ativo)
    out = {"long": 0.0, "short": 0.0}
    ini = int(desde_ms // BLOCO_MS) * BLOCO_MS
    with db.conectar() as con:
        for r in con.execute("SELECT lado, SUM(usd) AS u FROM liquidacoes WHERE simbolo=? AND "
                             "bloco_ms>=? AND bloco_ms<=? GROUP BY lado", (sim, ini, int(ate_ms))):
            if r["lado"] in out:
                out[r["lado"]] += float(r["u"] or 0)
    with _lock:
        for (b, s, lado), v in _acum.items():
            if s == sim and ini <= b <= ate_ms and lado in out:
                out[lado] += v[0]
    return out


def saudavel(agora=None):
    agora = time.time() if agora is None else agora
    u = _estado["ultima_msg"]
    return bool(_estado["ligado"] and u is not None and agora - u < SEM_DADO_S)


def estado():
    e = dict(_estado)
    e["saudavel"] = saudavel()
    e["simbolos"] = len(_simbolos)
    return e


def _ao_receber(_ws, texto):
    try:
        dado = json.loads(texto)
    except ValueError:
        return
    for m in dado if isinstance(dado, list) else [dado]:
        r = interpretar(m)
        if r:
            registrar(*r)
    _estado["ultima_msg"] = time.time()
    _estado["msgs"] += 1


def _laco():
    try:
        import websocket                 # websocket-client; ausente = coletor não sobe
    except ImportError as e:
        _estado["erro"] = f"biblioteca websocket-client ausente: {e}"
        log(f"[DX-1] liquidações: {_estado['erro']}", "error")
        return
    ultimo_grava = time.time()

    def ao_abrir(_ws):
        _estado["conectado"] = True
        _estado["erro"] = None
        log("[DX-1] liquidações: conectado ao canal da Binance")

    def ao_fechar(_ws, *_a):
        _estado["conectado"] = False

    def ao_erro(_ws, e):
        _estado["erro"] = f"{type(e).__name__}: {str(e)[:140]}"

    def ao_msg(ws, texto):
        nonlocal ultimo_grava
        _ao_receber(ws, texto)
        if time.time() - ultimo_grava >= GRAVA_S:
            ultimo_grava = time.time()
            try:
                gravar()
            except Exception as e:                       # disco/banco: perde o bloco, não o bot
                log(f"[DX-1] liquidações: gravar falhou: {e}", "error")

    global _ws
    while _estado["ligado"]:
        try:
            _ws = websocket.WebSocketApp(URL, on_open=ao_abrir, on_message=ao_msg,
                                         on_error=ao_erro, on_close=ao_fechar)
            _ws.run_forever(ping_interval=60, ping_timeout=20)
        except Exception as e:
            _estado["erro"] = f"{type(e).__name__}: {str(e)[:140]}"
        _estado["conectado"] = False
        try:
            gravar()
        except Exception:
            pass
        time.sleep(10)                                   # a Binance derruba a conexão a cada 24 h


def iniciar(ativos):
    """Sobe o coletor (uma vez por processo). `ativos` = a lista da conta."""
    global _thread
    _simbolos.clear()
    _simbolos.update(simbolo(a) for a in ativos)
    _estado["ligado"] = True          # antes do teste: um `parar()` recente não pode vencer
    if _thread is not None and _thread.is_alive():
        return False
    _estado["desde"] = time.time()
    _thread = threading.Thread(target=_laco, name="liquidacoes", daemon=True)
    _thread.start()
    return True


def parar():
    if not _estado["ligado"]:
        return
    _estado["ligado"] = False
    ws = _ws
    if ws is not None:
        try:
            ws.close()
        except Exception:
            pass
