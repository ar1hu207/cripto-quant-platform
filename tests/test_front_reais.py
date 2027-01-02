"""[BRL-1] A conta em corretora e LIDA em real, com o dolar pequeno embaixo (`fmt`, web/app/api.js).

So a leitura muda. As provas rodam o `api.js` de verdade no node, com a cotacao vinda de um `fetch`
de mentira: o real so aparece multiplicado, sem cotacao fica o dolar, o papel nao muda, e o que vai
para o backend continua sendo o numero digitado em USDT.
"""
import json
import os
import shutil
import subprocess

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(RAIZ, "web")
NODE = shutil.which("node")


def _ler(*partes):
    with open(os.path.join(WEB, *partes), encoding="utf-8") as f:
        return f.read()


def _roda(corpo, corretora="binance", preco="5.7469", guardada=None):
    if not NODE:
        pytest.skip("sem node")
    js = ("var LS=" + json.dumps({"cbCot": guardada} if guardada else {}) + ",els=[],urls=[];"
          "global.window=global;global.location={search:'',hash:'',origin:'http://x'};"
          "global.localStorage={getItem:k=>LS[k]||null,setItem:(k,v)=>{LS[k]=v},removeItem:k=>{delete LS[k]}};"
          "global.document={hidden:true,documentElement:{classList:{add(){},toggle(){}}},addEventListener(){},"
          "getElementById:()=>null,querySelectorAll:s=>s==='apx-din'?els:[]};"
          f"var PRECO={json.dumps(preco)};"
          "global.fetch=async u=>{urls.push(u);if(u.indexOf('binance')>=0){if(PRECO===null)throw new Error('rede');"
          "return{ok:true,json:async()=>({price:PRECO})}}"
          f"return{{ok:true,status:200,json:async()=>({{config:{{corretora:{json.dumps(corretora)}}}}})}}}};"
          f"require({json.dumps(os.path.join(WEB, 'app', 'api.js'))});var A=window.APX,F=A.fmt;"
          "(async()=>{await A.carregar();await new Promise(r=>setTimeout(r,20));"
          f"console.log(JSON.stringify(await (async()=>{{{corpo}}})()));process.exit(0)}})();")
    r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.replace("\\u00a0", " ").replace("\u00a0", " "))


def test_a_conta_em_corretora_mostra_o_real_e_o_dolar_embaixo():
    h, t = _roda("return [F.money(-10), F.moneyT(-10)]")
    assert "<apx-brl>−R$ 57,47</apx-brl> <apx-usd>−US$ 10,00</apx-usd>" in h
    assert t == "−R$ 57,47 (−US$ 10,00)"                       # toast e title nao levam tag


def test_o_papel_nao_converte_nem_busca_cotacao():
    h, urls = _roda("return [F.money(10), urls]", corretora="papel")
    assert h == "+R$ 10,00" and not [u for u in urls if "binance" in u]


def test_sem_cotacao_fica_o_dolar_e_nunca_um_real_inventado():
    for preco in (None, "0", "abc"):
        h, t, aviso = _roda("return [F.brl(10), F.brlT(10), F.cotTxt()]", preco=preco)
        assert "US$ 10,00" in h and "R$ 57" not in h and t == "US$ 10,00"
        assert "sem cotação" in aviso


def test_cotacao_guardada_ha_mais_de_um_dia_nao_vale():
    t = _roda("return F.brlT(10)", preco=None, guardada='{"v":4.0,"em":1}')
    assert t == "US$ 10,00"


def test_cotacao_nova_refaz_o_que_ja_esta_na_tela():
    """Lista desenhada uma vez so (trades, calendario) ficaria na cotacao velha ao lado do resto."""
    t = _roda("var e={dataset:{v:'10',f:'s'},innerHTML:''};els.push(e);PRECO='6';"
              "var d=Date.now;Date.now=()=>d()+16000;await A.carregar();await new Promise(r=>setTimeout(r,20));"
              "return e.innerHTML")
    assert "+R$ 60,00" in t and "+US$ 10,00" in t


def test_o_eixo_da_curva_fala_a_mesma_moeda_que_o_resto():
    assert _roda("return [F.eixo(160, 10), F.eixo(160, 2)]") == ["920", "919,50"]
    assert _roda("return [F.eixo(160, 30), F.eixo(160, 2)]", corretora="papel") == ["160", "160,00"]


def test_o_que_vai_para_o_backend_segue_em_dolar():
    """O campo do ticket e em USDT, e o valor enviado e o digitado: nenhuma conta com a cotacao fora do api.js."""
    assert "valor_reais: valorFinal" in _ler("app", "casca.js")
    assert "valorFinal = +box.querySelector('#tk-valor').value" in _ler("app", "casca.js")
    assert "valor_reais: v, alavancagem: l" in _ler("app", "m", "app.js")
    for pasta, _, nomes in os.walk(os.path.join(WEB, "app")):
        for n in nomes:
            if n.endswith(".js") and n != "api.js":
                assert "USDTBRL" not in _ler(os.path.relpath(pasta, WEB), n), n


def test_a_csp_abre_so_o_endereco_da_cotacao():
    """Com o caminho inteiro na CSP, o navegador recusa qualquer outra rota desse host."""
    url = "https://data-api.binance.vision/api/v3/ticker/price"
    assert url + "?symbol=USDTBRL" in _ler("app", "api.js")
    with open(os.path.join(RAIZ, "vercel.json"), encoding="utf-8") as f:
        fontes = f.read().split("connect-src ")[1].split(";")[0].split()
    assert fontes == ["'self'", "https://arthur-dl380.taild8de53.ts.net", url]
