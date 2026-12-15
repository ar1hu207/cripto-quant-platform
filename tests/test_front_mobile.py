"""[app-mobile] O app do celular (`web/m.html`) e o que ele divide com o painel do desktop.

Sao duas telas sobre o mesmo backend e as MESMAS regras: a conta do ticket (tamanho pelo risco,
liquidacao antes do stop, teto de risco aberto) mora uma vez so, em `web/app/comum.js`. Se o
celular ganhasse uma copia, a primeira correcao feita num lado deixaria o outro mostrando uma
perda no pior caso diferente para o mesmo sinal -- e o backend recusando o que a tela aprovou.

Como o test_front_apollux: leitura de arquivo, sem navegador, para rodar no CI. So as provas da
Analise executam a tela, no node com DOM de mentira.
"""
import json
import os
import re
import subprocess

import pytest

from tests.test_front_alvos import NODE

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(RAIZ, "web")


def _ler(*partes):
    with open(os.path.join(*partes), encoding="utf-8") as f:
        return f.read()


def _srcs(html):
    return re.findall(r"<script[^>]*\ssrc=\"([^\"]+)\"", html)


def test_m_html_carrega_so_script_relativo_e_que_existe():
    srcs = _srcs(_ler(WEB, "m.html"))
    for s in ("app/api.js", "app/comum.js", "app/m/app.js"):
        assert s in srcs, s
    for s in srcs:
        assert not s.startswith(("http", "//")), s
        assert os.path.isfile(os.path.join(WEB, s)), f"m.html carrega {s}, que nao existe"


def test_comum_vem_depois_do_api_e_antes_de_quem_o_usa():
    """comum.js pendura as regras em window.APX, que o api.js cria: fora de ordem, A.ticket e
    undefined e o ticket do sinal quebra na primeira tecla."""
    for html, quem in (("index.html", "app/casca.js"), ("m.html", "app/m/app.js")):
        srcs = _srcs(_ler(WEB, html))
        assert srcs.index("app/api.js") < srcs.index("app/comum.js") < srcs.index(quem), html


def test_a_conta_do_ticket_mora_so_no_comum():
    """O desktop e o celular calculam a previa pelo A.ticket; nenhum dos dois tem a formula."""
    comum = _ler(WEB, "app", "comum.js")
    assert re.search(r"A\.ticket\s*=\s*\{", comum)
    casca, mob = _ler(WEB, "app", "casca.js"), _ler(WEB, "app", "m", "app.js")
    assert "A.ticket.calc" in casca and "A.ticket.previa" in casca
    assert "A.ticket.calc" in mob and "A.ticket.previa" in mob
    for nome, js in (("casca.js", casca), ("m/app.js", mob)):
        assert not re.search(r"function calc\s*\(", js), f"{nome} voltou a ter um calc proprio"
        assert "0.9 /" not in js and "0.9/" not in js, f"{nome} recalcula a alavancagem maxima"


def test_nenhuma_cor_literal_no_app_do_celular():
    """Mesma regra das views (DESIGN.md, regra 1): cor por token, para trocar com a paleta."""
    js = _ler(WEB, "app", "m", "app.js")
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b(?![-\w])", js) == []
    assert re.findall(r"rgba?\(\s*\d", js) == []


def test_acao_destrutiva_no_celular_passa_pelo_arraste():
    """Um toque no bolso nao pode abrir trade, fechar posicao nem disparar o panico (DS §5):
    cada POST destrutivo do app vive numa funcao que so roda depois do arraste."""
    js = _ler(WEB, "app", "m", "app.js")
    # fechar e o panico do topo: o POST vem depois de um sheet com slide
    for fn, rota in (("fechar", "/fechar"), ("panico", "/panico")):
        m = re.search(rf"async function {fn}\(.*?\n  \}}\n", js, re.S)
        assert m, fn
        corpo = m.group(0)
        if rota in corpo:
            assert corpo.index("slide:") < corpo.index(f"'{rota}'"), fn
        else:
            assert "slide:" in corpo and "executaPanico" in corpo, fn
    # confirmar: so pelo slide do ticket
    assert re.search(r"armaSlide\(\$\('tk-slide'\), function \(\) \{ return self\.confirma\(\); \}\)", js)
    # ligar o Apollo: arraste; pausar e imediato (apertar guarda pode, afrouxar pede gesto)
    m = re.search(r"async function alternaAuto\(.*?\n  \}\n", js, re.S)
    assert m and "Arraste para ligar" in m.group(0)


def test_nenhum_dialogo_nativo_no_celular():
    js = _ler(WEB, "app", "m", "app.js")
    assert not re.search(r"(?<![\w.])(confirm|alert|prompt)\(", js)


def test_index_manda_o_celular_para_o_app_e_respeita_a_escolha():
    """Largura decide; escolha explicita (apx.ui) vence. Sem o `pref !== 'desktop'`, quem toca
    em "Versao completa" no celular volta para o app num loop.

    O desvio mora em app/desvio.js, nao mais num <script> embutido: a CSP e `script-src 'self'`
    e script embutido nao executa (tests/test_front_cabecalhos.py)."""
    html = _ler(WEB, "index.html")
    js = _ler(WEB, "app", "desvio.js")
    assert "localStorage.getItem('apx.ui')" in js
    assert "pref === 'mobile'" in js and "pref !== 'desktop'" in js
    assert "location.replace('m.html' + location.search + location.hash)" in js
    # e roda antes de qualquer script da casca: senao o desktop pinta antes de sair. Primeiro
    # script da pagina, e SEM defer/async, que o deixariam para depois da primeira pintura.
    tag = re.search(r"<script[^>]*\ssrc=\"app/desvio\.js\"[^>]*>", html)
    assert tag, "index.html nao carrega app/desvio.js"
    assert "defer" not in tag.group(0) and "async" not in tag.group(0)
    assert _srcs(html)[0] == "app/desvio.js"
    # o app e o menu da conta gravam a mesma chave, com os valores que o desvio le
    assert "A.store.set('apx.ui', 'desktop')" in _ler(WEB, "app", "m", "app.js")
    assert 'id="mi-celular"' in html
    assert "$('mi-celular').addEventListener('click', function () { A.store.set('apx.ui', 'mobile'); })" \
        in _ler(WEB, "app", "casca.js")


def test_o_app_usa_o_mesmo_gate_de_login():
    """api.js procura o gate por id; o m.html tem que ter todos, ou o login nao abre."""
    html = _ler(WEB, "m.html")
    for i in ("gate", "gate-form", "gate-user", "gate-pass", "gate-btn", "gate-msg", "toast"):
        assert f'id="{i}"' in html, i


# ---------------------------------------------------------------- [PUSH-1] notificacao nativa

def test_todo_push_vira_notificacao_no_service_worker():
    """O iOS retira a permissao do app que recebe push e nao mostra nada. O handler mostra
    notificacao em todo caminho, inclusive com corpo que nao e JSON."""
    sw = _ler(WEB, "sw.js")
    m = re.search(r"addEventListener\('push', e => \{(.*?)\n\}\);", sw, re.S)
    assert m, "sw.js sem handler de push"
    corpo = m.group(1)
    assert "e.waitUntil(self.registration.showNotification(" in corpo
    assert "catch (x)" in corpo                      # JSON quebrado nao derruba o showNotification
    assert corpo.count("return") == 0                # nenhum caminho sai antes de mostrar
    assert "addEventListener('notificationclick'" in sw


def test_toque_na_notificacao_so_aceita_hash():
    """A pagina so troca de tela com o que comeca por '#': uma mensagem com 'javascript:' ou URL
    de fora nao navega para lugar nenhum."""
    js = _ler(WEB, "app", "m", "app.js")
    assert "d.tipo === 'abrir' && typeof d.url === 'string' && d.url.charAt(0) === '#'" in js


def test_pedido_de_permissao_e_a_primeira_coisa_do_toque():
    """No iPhone o dialogo de permissao so abre dentro do gesto; um await de rede antes dele o
    tira do gesto e o iOS nega calado."""
    js = _ler(WEB, "app", "m", "app.js")
    m = re.search(r"ativar: async function \(\) \{(.*?)\n    \},", js, re.S)
    assert m, "ativar() nao encontrado"
    corpo = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)     # comentario nao e codigo
    assert corpo.index("Notification.requestPermission()") < corpo.index("await A.api")
    primeiro_await = re.search(r"await ([\w.]+)", corpo).group(1)
    assert primeiro_await == "Notification.requestPermission"
    assert "userVisibleOnly: true" in corpo


def test_push_saiu_do_em_construcao():
    js = _ler(WEB, "app", "m", "app.js")
    assert "cad('Push no celular'" not in js
    assert 'id="nt-st"' in js


def test_desligar_o_filtro_do_diario_no_celular_passa_pelo_arraste():
    """[TD-1] A chave rapida do filtro do diario: desligar afrouxa (o Apollo passa a abrir contra a
    tendencia) e so grava depois do arraste; ligar aperta e e imediato, como o pausar. A gravacao e
    a do comum.js, a mesma do computador."""
    js = _ler(WEB, "app", "m", "app.js")
    m = re.search(r"async function alternaFiltro\(.*?\n  \}\n", js, re.S)
    assert m, "m/app.js sem alternaFiltro"
    corpo = m.group(0)
    assert (corpo.index("if (lig) {") < corpo.index("Arraste para desligar")
            < corpo.index("A.filtro.gravar(!lig)"))
    assert "'/config'" not in corpo
    assert 'id="a-ftg"' in js and "$('a-ftg').addEventListener('click', alternaFiltro);" in js
    # desligado, o aviso fica no topo de toda tela (o cabecalho e o mesmo em todas)
    assert 'class="filtro-bar" id="m-filtro" href="#apollo" hidden' in js
    assert "fb.hidden = A.filtro.ligado(e);" in js
    assert ".filtro-bar[hidden]{display:none}" in _ler(WEB, "m.html")


def _analise(guardado, passos):
    """Roda a tela Analise de verdade no node, com DOM de mentira, e devolve o estado depois de cada
    passo (`passos` = a config `ativos` de cada /estado que chega; a tela abre antes do primeiro)."""
    if not NODE:
        pytest.skip("sem node")
    js = _ler(WEB, "app", "m", "app.js")
    tela = re.search(r"  TELAS\.analise = \{.*?\n  \};\n", js, re.S).group(0)
    prog = ("var TELAS={},tela,pintou=0,cargas=[];"
            "var els={};function $(id){return els[id]=els[id]||{addEventListener:function(){},querySelector:function(){return null},querySelectorAll:function(){return[]},"
            "set innerHTML(v){if(id==='an-pares')pintou++;this.h=v},get innerHTML(){return this.h}}}"
            "var esc=String,F={base:function(a){return a.split('/')[0]}};"
            f"var A={{estado:null,store:{{get:function(k){{return k==='m.an.ativo'?{json.dumps(guardado)}:null}},set:function(){{}}}},"
            "lib:function(){return new Promise(function(){})}};"
            f"{tela}"
            "tela=TELAS.analise;tela.carrega=function(){cargas.push(this.ativo)};"
            "function foto(){return{par:tela.ativo,chips:($('an-pares').h.match(/data-a=\"[^\"]+/g)||[]).map(function(x){return x.slice(8)}),"
            "aceso:(($('an-pares').h.match(/data-a=\"([^\"]+)\" aria-pressed=\"true\"/)||[])[1]),pintou:pintou,cargas:cargas.slice()}}"
            "var saida=[];tela.init();saida.push(foto());"
            f"{json.dumps(passos)}.forEach(function(c){{A.estado={{config:{{ativos:c}}}};tela.update(A.estado);saida.push(foto())}});"
            "tela.destroy();console.log(JSON.stringify(saida));")
    r = subprocess.run([NODE, "-e", prog], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


PARES = "BTC/USDT,ETH/USDT,SOL/USDT,LINK/USDT,ZEC/USDT"


def test_analise_recarregada_mostra_todos_os_pares_quando_a_config_chega():
    """15/12: recarregar direto na Analise deixava 3 pares ate sair e voltar. A lista vinha da config,
    lida uma vez no init, antes do primeiro /estado. O par guardado tambem se perdia (caia em BTC)."""
    antes, depois = _analise("LINK/USDT", [PARES])
    assert antes["chips"] == ["LINK/USDT"] and antes["par"] == "LINK/USDT"
    assert depois["chips"] == PARES.split(",")
    assert depois["par"] == depois["aceso"] == "LINK/USDT"
    assert depois["cargas"] == [], "o par nao mudou: nao ha por que baixar as velas de novo"


def test_analise_nao_redesenha_os_pares_a_cada_estado():
    """O /estado chega a cada 3s: refazer os botoes toda vez engoliria o toque e o foco."""
    fotos = _analise("LINK/USDT", [PARES, PARES, "", PARES])
    assert fotos[1]["pintou"] == fotos[-1]["pintou"]
    assert fotos[-1]["chips"] == PARES.split(",")


def test_analise_troca_de_par_se_o_guardado_saiu_da_config():
    """Par guardado noutra conta, ou tirado da lista: cai no primeiro e recarrega o grafico uma vez."""
    _, depois, de_novo = _analise("VELHO/USDT", [PARES, PARES])
    assert depois["par"] == depois["aceso"] == "BTC/USDT"
    assert de_novo["cargas"] == ["BTC/USDT"]
