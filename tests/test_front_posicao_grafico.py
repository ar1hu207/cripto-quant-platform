"""A posicao desenhada no grafico (`A.caixa` e `A.posNoGrafico`, web/app/comum.js).

As linhas de stop e TP ja existiam no Operar e o dono nao as via: a biblioteca ajusta o eixo so
pelas velas, e o que fica fora da faixa delas fica fora da tela. Por isso a prova cobra a ESCALA,
nao so a linha. O dinheiro do stop e conferido contra `simulador._pnl`, como o dos alvos.
"""
import json
import os
import subprocess

import pytest

from tests.test_front_alvos import CFG, LINK, NODE, WEB, _do_bot, _ler, _papel

VELAS = [{"time": 1000 + 60 * i, "open": 6.9, "high": 6.95, "low": 6.88, "close": 6.9} for i in range(50)]


def _roda(pos, corpo):
    if not NODE:
        pytest.skip("sem node")
    pos = dict(pos)
    pos["tps"] = json.dumps(pos.pop("plano")) if pos.get("plano") else None
    js = ("var S=String;global.window={APX:{fmt:{px:S,money:S,etq:function(v){return{l:(S)(v),usd:[]}},cls:S,f0:S,f1:S},on:function(){},cor:S,rgba:S,"
          "ts:function(){return new Date(2000e3)}},matchMedia:function(){return{matches:false}}};"
          "global.document={documentElement:{style:{setProperty:function(){}}},addEventListener:function(){}};"
          "global.localStorage={getItem:function(){return null},setItem:function(){}};"
          f"require({json.dumps(os.path.join(WEB, 'app', 'comum.js'))});var A=window.APX;"
          f"var p={json.dumps(pos)},e={json.dumps({'config': CFG, 'trades': []})},velas={json.dumps(VELAS)};"
          # grafico de mentira: guarda o que a tela pediu a biblioteca
          "var L=[],prim,folgas=[],encaixes=0;"
          "var chart={options:function(){return{width:700}},timeScale:function(){return{applyOptions:function(o){folgas.push(o.rightOffset)},fitContent:function(){encaixes++}}}};"
          "var serie={attachPrimitive:function(x){prim=x},createPriceLine:function(o){L.push(o);return o},removePriceLine:function(o){L.splice(L.indexOf(o),1)}};"
          f"{corpo}")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _caixa(pos):
    return _roda(pos, "console.log(JSON.stringify(A.caixa(p,e)));")


def _item(c, tipo):
    return [i for i in c["itens"] if i["tipo"] == tipo]


def test_o_dinheiro_do_stop_e_o_que_o_bot_lanca_se_ele_bater():
    c = _caixa({**LINK, "stop": 7.155, "stop_abertura": 7.155, "pnl": -0.12})
    stop, = _item(c, "stop")
    assert stop["valor"] == pytest.approx(_do_bot(LINK, LINK["valor_reais"], 7.155), abs=1e-6)
    assert stop["cor"] == "neg" and not c["stopNoLucro"]
    assert [i["preco"] for i in _item(c, "tp")] == [6.456, 5.94119168, 5.524] and c["fim"] == 5.524
    assert c["rr"] == pytest.approx(sum(i["valor"] for i in _item(c, "tp")) / -stop["valor"])


def test_depois_do_tp1_o_stop_so_responde_pelo_que_ainda_esta_aberto():
    """Feito nao vira linha; o stop no lucro fica verde; e o risco/retorno continua o do plano
    inteiro contra o stop ORIGINAL, senao ele incharia a cada passo do trailing."""
    p = _papel(valor_reais=660.0, stop=101.0, stop_abertura=98.0, pnl=10.0)
    antes = _caixa(_papel(stop=98.0, stop_abertura=98.0, pnl=0.0))
    p["plano"]["niveis"][0].update(feito=True, fill=104.0)
    c = _caixa(p)
    stop, = _item(c, "stop")
    assert stop["valor"] == pytest.approx(_do_bot(p, 660.0, 101.0), abs=1e-6) and stop["valor"] > 0
    assert c["stopNoLucro"] and stop["cor"] == "pos"
    assert [i["preco"] for i in _item(c, "tp")] == [108.0, 112.0]
    assert c["rr"] == pytest.approx(antes["rr"])


def test_sem_ordem_propria_sem_linha_e_resto_livre_sem_risco_retorno():
    p = _papel(stop=98.0, stop_abertura=98.0, pnl=0.0)
    p["plano"]["niveis"][1]["pulado"] = True
    assert [i["preco"] for i in _item(_caixa(p), "tp")] == [104.0, 112.0]
    q = _papel(stop=98.0, stop_abertura=98.0, pnl=0.0)
    q["plano"].update(resto_livre=True, niveis=q["plano"]["niveis"][:1])
    assert _caixa(q)["rr"] is None


def test_posicao_sem_plano_ainda_mostra_entrada_e_stop():
    c = _caixa({**LINK, "plano": None, "stop": 7.155, "stop_abertura": 7.155, "pnl": 0})
    assert [i["tipo"] for i in c["itens"]] == ["entrada", "stop"] and c["fim"] is None


def test_a_escala_enxerga_o_stop_e_todos_os_alvos():
    """A causa: as velas do teste vao de 6,88 a 6,95 e o plano de 5,524 a 7,155."""
    r = _roda({**LINK, "stop": 7.155, "stop_abertura": 7.155, "pnl": 0}, """
      var g=A.posNoGrafico(chart,serie),o={antes:prim.autoscaleInfo()};
      g.set([p],velas,e);g.encaixa();o.com=prim.autoscaleInfo().priceRange;o.linhas=L.map(function(l){return l.price});
      var n=folgas.length;g.set([p],velas,e);g.set([p],velas,e);o.rolou=folgas.length-n;o.linhas2=L.length;o.folga=folgas[n-1];
      g.set([],velas,e);o.sem=prim.autoscaleInfo();o.linhas3=L.length;o.fim=folgas[folgas.length-1];
      console.log(JSON.stringify(o));""")
    assert r["antes"] is None and r["com"] == {"minValue": 5.524, "maxValue": 7.155}
    assert sorted(r["linhas"]) == [5.524, 5.94119168, 6.456, 6.922, 7.155]
    assert r["rolou"] == 0, "cada retrato do backend rolaria o grafico de quem esta olhando o passado"
    assert r["linhas2"] == 5 and r["folga"] > 0
    assert r["sem"] is None and r["linhas3"] == 0 and r["fim"] == 0


def test_trocando_de_par_nada_e_desenhado_sobre_as_velas_do_anterior():
    r = _roda({**LINK, "stop": 7.155, "stop_abertura": 7.155, "pnl": 0},
              "var g=A.posNoGrafico(chart,serie);g.set([p],[],e);console.log(JSON.stringify([L.length,prim.autoscaleInfo(),folgas.length]));")
    assert r == [0, None, 0]


def test_os_tres_graficos_de_velas_usam_o_mesmo_desenho():
    for partes in (("views", "operar.js"), ("views", "analise.js"), ("m", "app.js")):
        js = _ler(WEB, "app", *partes)
        assert "A.posNoGrafico(" in js and ".encaixa()" in js, partes
        assert "fitContent" not in js, f"{partes}: o encaixe passa pelo posNoGrafico, que abre a folga das etiquetas"
