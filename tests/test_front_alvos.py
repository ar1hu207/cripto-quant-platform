"""O lucro de cada TP no painel (`A.alvos`, web/app/comum.js).

O numero que a tela promete tem de ser o que o bot lanca quando o alvo bate. Por isso a prova
roda o `comum.js` de verdade no node e compara com `simulador._pnl`, a funcao do fechamento, em
vez de repetir a formula aqui. Sem node na maquina as provas de conta sao puladas; as de leitura
de arquivo rodam sempre.
"""
import json
import os
import re
import shutil
import subprocess

import pytest

import simulador

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(RAIZ, "web")
NODE = shutil.which("node")
CFG = {"taxa_por_lado": "0.0005"}

# a posicao real de 15/12 na conta R (numeros do livro), so com os campos que a conta usa
LINK = {
    "id": 39, "ativo": "LINK/USDT", "direcao": "SHORT", "entrada": 6.922, "alavancagem": 9.0,
    "valor_reais": 21.47358222222222, "taxa_entrada": 0.0002, "qty": 27.92, "qty_inicial": 27.92,
    "aberto_em": "2026-12-15 08:16:30.358000",
    "plano": {"valor_inicial": 21.47358222222222, "niveis": [
        {"preco": 6.456, "r": 2.0, "fonte": "R", "frac": 0.34, "feito": False, "qty": 9.49},
        {"preco": 5.94119168, "r": 4.21, "fonte": "estrutura", "frac": 0.33, "feito": False, "qty": 9.21},
        {"preco": 5.524, "r": 6.0, "fonte": "R", "frac": 0.33, "feito": False, "qty": 9.22}]}}


def _ler(*partes):
    with open(os.path.join(*partes), encoding="utf-8") as f:
        return f.read()


def _alvos(pos, trades=()):
    if not NODE:
        pytest.skip("sem node")
    pos = dict(pos)
    pos["tps"] = json.dumps(pos.pop("plano")) if pos.get("plano") else pos.get("tps")
    js = ("global.window={APX:{fmt:{px:String,money:String,cls:function(){return ''},f0:String},on:function(){}},"
          "matchMedia:function(){return{matches:false}}};"
          "global.document={documentElement:{style:{setProperty:function(){}}},addEventListener:function(){}};"
          "global.localStorage={getItem:function(){return null},setItem:function(){}};"
          f"require({json.dumps(os.path.join(WEB, 'app', 'comum.js'))});"
          f"var p={json.dumps(pos)},e={json.dumps({'config': CFG, 'trades': list(trades)})};"
          "console.log(JSON.stringify({a:window.APX.alvos(p,e),h:window.APX.alvosHtml(p,e)}));")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _papel(**k):
    """Posicao de papel: sem `qty`, o pedaco sai da fracao do tamanho original."""
    p = {"ativo": "SOL/USDT", "direcao": "LONG", "entrada": 100.0, "alavancagem": 5.0, "valor_reais": 1000.0,
         "taxa_entrada": None, "aberto_em": "2026-12-15 09:00:00",
         "plano": {"valor_inicial": 1000.0, "niveis": [
             {"preco": 104.0, "r": 2.0, "fonte": "R", "frac": 0.34, "feito": False},
             {"preco": 108.0, "r": 4.0, "fonte": "R", "frac": 0.33, "feito": False},
             {"preco": 112.0, "r": 6.0, "fonte": "R", "frac": 0.33, "feito": False}]}}
    p.update(k)
    return p


def _do_bot(pos, margem, preco):
    return simulador._pnl({**pos, "valor_reais": margem}, preco, CFG)[0]


def test_conta_real_usa_a_quantidade_da_ordem_e_bate_com_o_fechamento():
    a = _alvos(LINK)["a"]
    for o, t in zip(a["itens"], LINK["plano"]["niveis"]):
        assert o["lucro"] == pytest.approx(_do_bot(LINK, t["qty"] * 6.922 / 9, t["preco"]), abs=1e-6)
    assert a["total"] == pytest.approx(sum(o["lucro"] for o in a["itens"]))
    assert a["total"] == pytest.approx(26.2, abs=0.1) and a["semAlvo"] == 0


@pytest.mark.parametrize("direcao,alvos", [("LONG", (104.0, 108.0, 112.0)), ("SHORT", (96.0, 92.0, 88.0))])
def test_papel_usa_a_fracao_do_original_nos_dois_lados(direcao, alvos):
    p = _papel(direcao=direcao)
    for t, px in zip(p["plano"]["niveis"], alvos):
        t["preco"] = px
    a = _alvos(p)["a"]
    for o, px, m in zip(a["itens"], alvos, (340.0, 330.0, 330.0)):
        assert o["lucro"] == pytest.approx(_do_bot(p, m, px), abs=1e-6)


def test_alvo_feito_mostra_o_lancado_e_os_outros_nao_encolhem():
    """Depois do TP1 a margem aberta cai para 660; a fracao continua sendo do ORIGINAL."""
    p = _papel(valor_reais=660.0)
    p["plano"]["niveis"][0].update(feito=True, fill=104.0)
    tr = {"ativo": "SOL/USDT", "aberto_em": p["aberto_em"], "motivo_saida": "tp1", "pnl_reais": 61.23}
    outro = {**tr, "aberto_em": "2026-12-01 09:00:00", "pnl_reais": 999.0}      # mesmo par, outra posicao
    a = _alvos(p, [tr, outro])["a"]
    assert a["itens"][0]["lucro"] == 61.23
    assert a["itens"][1]["lucro"] == pytest.approx(_do_bot(p, 330.0, 108.0), abs=1e-6)
    assert a["itens"][2]["lucro"] == pytest.approx(_do_bot(p, 330.0, 112.0), abs=1e-6)
    # o trade ja saiu dos 30 do /estado: a conta responde, com o preco em que encheu
    assert _alvos(p)["a"]["itens"][0]["lucro"] == pytest.approx(_do_bot(p, 340.0, 104.0), abs=1e-6)


def test_resto_livre_nao_vira_lucro_do_ultimo_alvo():
    """Plano com `resto_livre` (conta C): 34% no TP1 e 66% sem alvo. Dar os 66% ao TP1 triplicaria
    o numero na tela."""
    p = _papel()
    p["plano"].update(resto_livre=True, niveis=p["plano"]["niveis"][:1])
    a = _alvos(p)["a"]
    assert a["total"] == pytest.approx(_do_bot(p, 340.0, 104.0), abs=1e-6)
    assert a["semAlvo"] == pytest.approx(66.0)


def test_sem_plano_ou_plano_quebrado_nao_desenha_nada():
    for tps in (None, "", "{quebrado", '{"niveis": []}'):
        p = _papel()
        p.pop("plano")
        r = _alvos({**p, "tps": tps})
        assert r["a"] is None and r["h"] == ""


def test_alvo_pulado_por_lote_nao_promete_dinheiro():
    p = _papel()
    p["plano"]["niveis"][0].update(feito=True, pulado=True)
    a = _alvos(p)["a"]
    assert a["itens"][0]["lucro"] is None
    assert a["total"] == pytest.approx(a["itens"][1]["lucro"] + a["itens"][2]["lucro"])


def test_fatia_repassada_pelo_lote_conta_no_alvo_que_a_levou():
    """[TP-4] BTC em 0,002: o TP1 nao cabe num lote e a fatia dele sai no TP2. O percentual e o
    dinheiro vem da quantidade da ordem, nao da fracao do plano (33%)."""
    p = _papel(ativo="BTC/USDT", direcao="SHORT", entrada=47000.0, alavancagem=10.0, valor_reais=9.4,
               qty=0.002, qty_inicial=0.002)
    for t, px, q in zip(p["plano"]["niveis"], (45500.0, 44000.0, 42500.0), (None, 0.001, 0.001)):
        t.update(preco=px, **({"qty": q} if q else {"feito": True, "pulado": True}))
    a = _alvos(p)["a"]
    assert [round(o["pct"]) for o in a["itens"][1:]] == [50, 50] and a["semAlvo"] == 0
    assert a["itens"][1]["lucro"] == pytest.approx(_do_bot(p, 4.7, 44000.0), abs=1e-6)


def test_a_conta_mora_so_no_comum_e_as_duas_casas_a_usam():
    for partes in (("m", "app.js"), ("views", "painel.js"), ("views", "operar.js")):
        js = _ler(WEB, "app", *partes)
        assert "A.alvosHtml(" in js, partes
        assert not re.search(r"JSON\.parse\(p\.tps", js), f"{partes} le o plano por conta propria"
    for html in ("index.html", "m.html"):
        assert ".alvos{" in _ler(WEB, html), html


def test_o_detalhe_da_posicao_e_o_mesmo_no_computador_e_no_celular():
    """O celular tinha a tela e o computador nao. O conteudo mora no comum (`A.posicao`): com uma
    copia em cada casa, a proxima linha nova nasceria so num lado, que foi como isto comecou."""
    assert "A.posicao = function" in _ler(WEB, "app", "comum.js")
    for partes in (("casca.js",), ("m", "app.js")):
        js = _ler(WEB, "app", *partes)
        assert "A.posicao(" in js, partes
        assert "Risco na abertura" not in js, f"{partes} voltou a montar as linhas por conta propria"
    for view in ("painel.js", "operar.js"):                  # as duas telas do computador que listam posicao
        js = _ler(WEB, "app", "views", view)
        assert "A.detalhePosicao(" in js and "Ver detalhes" in js, view


def test_fechar_pelo_detalhe_ainda_pede_confirmacao():
    """A janela de detalhe nao manda /fechar: ela chama o `fecharPosicao`, que confirma."""
    m = re.search(r"async function detalhePosicao\(.*?\n  \}\n", _ler(WEB, "app", "casca.js"), re.S)
    assert m and "/fechar" not in m.group(0) and "fecharPosicao(vivo)" in m.group(0)


def _stop0(pos, corpo):
    """Roda `A.stop0` de verdade, com o comum.js inteiro, e devolve o que `corpo` imprimir."""
    if not NODE:
        pytest.skip("sem node")
    js = ("var S=String;global.window={APX:{fmt:{px:S,f0:function(v){return v.toFixed(0)},f2:function(v){return v.toFixed(2)},par:S},on:function(){},esc:S,"
          "modo:function(){return MODO}},matchMedia:function(){return{matches:false}}};var MODO='papel';"
          "global.document={documentElement:{style:{setProperty:function(){}}},addEventListener:function(){}};"
          "global.localStorage={getItem:function(){return null},setItem:function(){}};"
          f"require({json.dumps(os.path.join(WEB, 'app', 'comum.js'))});var A=window.APX,p={json.dumps(pos)};{corpo}")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


CURTA = {"id": 1, "ativo": "X/USDT", "direcao": "SHORT", "entrada": 600.0, "stop": 624.0,
       "stop_abertura": 624.0, "preco_atual": 575.0}


@pytest.mark.parametrize("muda,botao,origem", [
    ({}, "ativo", ""),
    ({"preco_atual": 600.0}, "apagado", ""),                    # em cima da entrada: fecharia na hora
    ({"preco_atual": 606.0}, "apagado", ""),
    ({"stop": 600.0}, "nenhum", "no 0x0"),
    ({"stop": 600.1}, "nenhum", "no 0x0"),                       # o passo de preco da corretora
    ({"stop": 580.0}, "nenhum", "movido pelo trailing"),
    ({"stop": 615.0}, "ativo", "movido pelo trailing"),
    ({"direcao": "LONG", "stop": 576.0, "stop_abertura": 576.0, "preco_atual": 606.0}, "ativo", ""),
    ({"direcao": "LONG", "stop": 576.0, "stop_abertura": 576.0}, "apagado", ""),
])
def test_botao_do_0x0_so_aparece_quando_ha_o_que_apertar(muda, botao, origem):
    r = _stop0({**CURTA, **muda}, "console.log(JSON.stringify([A.stop0.botao(p),A.stop0.origem(p)]))")
    assert ("nenhum" if not r[0] else "apagado" if " disabled" in r[0] else "ativo") == botao
    assert r[1] == origem


def test_confirmacao_do_0x0_diz_o_que_muda_e_o_que_custa():
    corpo = ("var c=function(a){return A.stop0.corpo(p,{config:{auto_trade:a}})};var r=[c('0')];MODO='binance';"
             "r.push(c('1'));console.log(JSON.stringify(r))")
    papel, real = _stop0(CURTA, corpo)
    assert "624 → <b>600</b>" in papel and ">4.35%<" in papel
    assert "folga é curta" not in papel and "outra posição" not in papel and "Conta real" not in papel
    assert "pode abrir outra posição" in real and "Conta real" in real      # a vaga que ele libera
    assert "folga é curta" in _stop0({**CURTA, "preco_atual": 597.0}, "console.log(JSON.stringify(A.stop0.corpo(p,{})))")


def test_0x0_confirma_antes_de_gravar_e_grava_num_lugar_so():
    """Computador confirma no dialogo, celular no arraste; o POST mora so no comum.js."""
    comum, casca, m = (_ler(WEB, "app", *c) for c in (("comum.js",), ("casca.js",), ("m", "app.js")))
    assert comum.count("'/stop-entrada'") == 1 and "stop-entrada" not in casca + m
    for js, pede in ((casca, "dialogo("), (m, "slide:")):
        f = re.search(r"async function stopNaEntrada\(.*?\n  \}\n", js, re.S).group(0)
        assert f.index(pede) < f.index("A.stop0.gravar(p, m)")
    for v in ("painel", "operar", "analise"):
        js = _ler(WEB, "app", "views", v + ".js")
        assert "A.stop0.botao(p)" in js and "A.stopNaEntrada(" in js, v


def _zero(cfg, pos=None):
    p = {**CURTA, "tps": json.dumps({"niveis": [{"preco": 550.0}]}), **(pos or {})}
    return _stop0(p, f"A.zero.agora;var e={{config:{json.dumps(cfg)},posicoes:[p]}};console.log(JSON.stringify("
                     "[A.zero.tem(e),A.zero.ligado(e),A.zero.texto(e),A.zero.agora(e).length,A.zero.corpo(e)]))")


def test_0x0_automatico_diz_o_que_faz_e_quem_ele_pega_agora():
    """SHORT 600, TP1 550: o ponto de 80% e 560."""
    on = {"tp_zero_caminho": "0", "tp_zero_caminho_frac": "0.8", "tp_ativo": "1", "tp_stop_entrada": "1"}
    tem, lig, txt, n, corpo = _zero(on)                            # preco 575: 50% do caminho
    assert (tem, lig, n) == (True, False, 0) and "depois do TP1" in txt and "Já passaram" not in corpo
    _, _, _, n, corpo = _zero(on, {"preco_atual": 560.0})
    assert n == 1 and "Já passaram do ponto" in corpo and "X/USDT" in corpo
    assert _zero(on, {"preco_atual": 560.0, "stop": 600.0})[3] == 0    # ja esta no 0x0
    _, lig, txt, _, _ = _zero({**on, "tp_zero_caminho": "1"})
    assert lig and "80%" in txt
    assert "alvos (TP) estão desligados" in _zero({**on, "tp_zero_caminho": "1", "tp_ativo": "0"})[2]


def test_0x0_automatico_num_servidor_antigo_nao_finge_que_liga():
    tem, lig, txt, _, _ = _zero({"tp_ativo": "1"})
    assert not tem and not lig and "falta atualizar o servidor" in txt
    for partes, b in ((("views", "apollo.js"), "b.disabled = !A.zero.tem(e)"), (("m", "app.js"), "$('a-ztg').disabled = !A.zero.tem(e)")):
        assert b in _ler(WEB, "app", *partes)


def test_0x0_automatico_confirma_antes_de_ligar_e_grava_num_lugar_so():
    """Ligar mexe no stop do que ja esta aberto e nao tem volta: dialogo no computador, arraste no
    celular. O POST mora no comum.js."""
    comum = _ler(WEB, "app", "comum.js")
    assert "A.api('/config', { tp_zero_caminho: liga ? '1' : '0' })" in comum
    for partes, pede in ((("views", "apollo.js"), "A.dialogo("), (("m", "app.js"), "slide:")):
        js = _ler(WEB, "app", *partes)
        f = re.search(r"async function alternaZero\(.*?\n  \}\n", js, re.S).group(0)
        assert f.index(pede) < f.index("A.zero.gravar(!lig)") and "'/config'" not in f
