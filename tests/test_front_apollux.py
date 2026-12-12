"""[front-apollux] O que a casca Apollux promete e um merge distraido quebraria sem ninguem ver.

`web/` publica sozinho no merge (CLAUDE.md §5): nao ha revisor entre o commit e o painel no
celular do dono. Cada teste aqui e uma regra do CLAUDE.md §2 ou do DESIGN.md que, se quebrar,
quebra em silencio -- script de terceiro lendo a credencial, cache servindo JS velho contra HTML
novo, view vazando CSS para outra, cor literal que nao troca com a paleta, paleta sem contraste.

Sem navegador e sem node: so leitura de arquivo, para rodar no CI como o resto da suite.
"""
import json
import os
import re

import pytest

RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(RAIZ, "web")
VIEWS = os.path.join(WEB, "app", "views")
ROTAS_COM_VIEW = ["painel", "operar", "apollo", "analise", "mercado", "motor", "carteira", "pesquisa"]
ROTAS_EM_BREVE = ["acoes", "fundamentos", "noticias", "mobile"]


def _ler(*partes):
    with open(os.path.join(*partes), encoding="utf-8") as f:
        return f.read()


def _arquivos_web():
    for base, _, nomes in os.walk(WEB):
        for n in nomes:
            if n.endswith((".html", ".js")):
                yield os.path.join(base, n)


# ---------------------------------------------------------------- script de terceiro (§2)

def test_nenhum_script_de_terceiro_no_web():
    """O grep do CLAUDE.md §2 (`grep -rn "src=['\\"]http" web/` vazio), em Python. A credencial
    do painel vive no localStorage, e um script de CDN no mesmo documento a le."""
    achados = []
    for p in _arquivos_web():
        for i, linha in enumerate(_ler(p).splitlines(), 1):
            if re.search(r"src=['\"]http", linha):
                achados.append(f"{os.path.relpath(p, RAIZ)}:{i}")
    assert achados == []


def test_index_carrega_so_script_relativo_e_que_existe():
    html = _ler(WEB, "index.html")
    srcs = re.findall(r"<script[^>]*\ssrc=\"([^\"]+)\"", html)
    assert "vendor/gsap.min.js" in srcs and "app/casca.js" in srcs
    for s in srcs:
        assert not s.startswith(("http", "//")), s
        assert os.path.isfile(os.path.join(WEB, s)), f"index.html carrega {s}, que nao existe"


def test_gsap_vendorado_e_a_versao_declarada():
    cab = _ler(WEB, "vendor", "gsap.min.js")[:200]
    assert "GSAP 3.12.5" in cab


def test_o_painel_classico_saiu_do_ar_e_nao_volta():
    """`web/classico.html` era o index de antes do Apollux, mantido "ate o dono assinar a
    paridade". Em 2026-11-28 o dono disse que so usa o Apollux, e o classico saiu: enquanto
    existia era mais uma pagina publicada lendo a mesma credencial do localStorage, com escape,
    CSP e testes proprios para manter. Tudo que esta em `web/` vai ao ar no merge, entao quem
    precisar dele para comparar le do git (`git show 7ecaa0d:web/classico.html`), sem publicar."""
    for nome in ("classico.html", "classico.js"):
        assert not os.path.exists(os.path.join(WEB, nome)), nome
    # nada no front carrega nem aponta para ele (comentario de origem pode citar o nome)
    aponta = re.compile(r"""(?:href|src|action|start_url|url)["']?\s*[=:]\s*["'][^"']*classico""", re.I)
    for pasta, _, nomes in os.walk(WEB):
        if os.path.basename(pasta) == "vendor":
            continue
        for nome in nomes:
            if nome.endswith((".html", ".js", ".json", ".webmanifest")):
                assert not aponta.search(_ler(pasta, nome)), os.path.join(pasta, nome)
    assert "Painel clássico" not in _ler(WEB, "index.html")       # o item do menu Conta
    # e nenhum vercel.json volta a ter regra, redirect ou excecao para ele
    for vj in (os.path.join(RAIZ, "vercel.json"), os.path.join(WEB, "vercel.json")):
        assert "classico" not in _ler(vj).lower(), vj


# ---------------------------------------------------------------- contrato das views

@pytest.mark.parametrize("vid", ROTAS_COM_VIEW)
def test_cada_view_segue_o_contrato(vid):
    """`window.PULSE_VIEWS.<id> = {id, titulo, html, init(root), destroy()}` (contrato do mock).
    destroy e o que limpa timer, listener e canvas: sem ele, a view continua pollando depois de
    sair da tela."""
    js = _ler(VIEWS, f"{vid}.js")
    assert re.search(rf"window\.PULSE_VIEWS\.{vid}\s*=", js)
    assert re.search(rf"id:\s*'{vid}'", js)
    for chave in ("titulo:", "html:", "init:", "destroy:"):
        assert chave in js, f"{vid}.js sem {chave}"


def _css_da_view(js):
    m = re.search(r"var css = '<style>' \+(.*?)'</style>';", js, re.S)
    assert m, "bloco de CSS da view nao encontrado"
    return "".join(re.findall(r"'((?:[^'\\]|\\.)*)'", m.group(1)))


def _seletores(css):
    """Seletores de nivel de regra, abrindo @media e ignorando @keyframes."""
    css = re.sub(r"@keyframes[^{]*\{(?:[^{}]*\{[^{}]*\})*[^{}]*\}", "", css)
    saida, i, buf = [], 0, ""
    while i < len(css):
        c = css[i]
        if c == "{":
            sel = buf.strip()
            buf = ""
            if sel.startswith("@media") or sel.startswith("@supports"):
                i += 1
                continue                       # o conteudo do @media segue sendo lido como regra
            saida.append(sel)
            fim = css.index("}", i)            # pula o corpo da declaracao
            i = fim + 1
            continue
        if c == "}":
            buf = ""                           # fecha um @media
        else:
            buf += c
        i += 1
    return saida


@pytest.mark.parametrize("vid", ROTAS_COM_VIEW)
def test_css_de_cada_view_e_escopado(vid):
    """Toda regra da view comeca em `.v-<id>`. Uma regra solta (`.side{...}`) vaza para a
    casca e para as outras views -- foi assim que a Carteira estourou a 390 px."""
    sels = _seletores(_css_da_view(_ler(VIEWS, f"{vid}.js")))
    assert sels, f"{vid}.js sem regra de CSS"
    soltas = [s for sel in sels for s in sel.split(",") if not s.strip().startswith(f".v-{vid}")]
    assert soltas == []


@pytest.mark.parametrize("vid", ROTAS_COM_VIEW)
def test_nenhuma_cor_literal_nas_views(vid):
    """Tudo por token (DESIGN.md, regra 1). Cor literal nao troca com a paleta: no Solar ou no
    Osso ela aparece como a cor do Eletrico, e um verde literal num P&L engana."""
    js = _ler(VIEWS, f"{vid}.js")
    assert re.findall(r"#[0-9a-fA-F]{3,8}\b(?![-\w])", js) == []
    assert re.findall(r"rgba?\(\s*\d", js) == []


def test_nenhum_dialogo_nativo_no_front_novo():
    """Panico, reset e config confirmam DENTRO da pagina (diff antes -> depois, digitar RESET).
    `confirm()` e um clique unico que o navegador ainda deixa marcar "nao perguntar de novo"."""
    for p in _arquivos_web():
        if os.path.join("web", "app") not in p:
            continue
        assert not re.search(r"(?<![\w.])(confirm|alert|prompt)\(", _ler(p)), p


def test_trava_diaria_nao_tem_controle_no_editor_de_config():
    """Limpar `trava_dia_em` a mao e relaxar invariante (CLAUDE.md §2). O editor do #apollo a
    deixa de fora, junto com o auto_trade (botao proprio) e os segredos do Telegram."""
    js = _ler(VIEWS, "apollo.js")
    fora = re.search(r"var FORA = \{([^}]*)\}", js)
    assert fora, "apollo.js sem a lista FORA"
    for chave in ("trava_dia_em", "auto_trade", "telegram_token"):
        assert chave in fora.group(1)


def test_as_doze_rotas_estao_na_navegacao():
    html = _ler(WEB, "index.html")
    rotas = re.findall(r'data-route="([a-z]+)"', html)
    assert rotas == ROTAS_COM_VIEW + ROTAS_EM_BREVE
    for r in ROTAS_COM_VIEW:
        assert os.path.isfile(os.path.join(VIEWS, f"{r}.js"))


# ---------------------------------------------------------------- PWA

def test_service_worker_casca_v4_e_api_fora_do_cache():
    sw = _ler(WEB, "sw.js")
    # v4 = o painel classico saiu: o activate apaga o cache v3, que guardava a copia do
    # classico.html de quem o abriu e a devolveria numa navegacao sem rede
    assert re.search(r"const CASCA = 'casca-v4'", sw)
    # /app/ rede-primeiro: HTML novo com JS velho do cache quebra a tela no dia do deploy
    assert "'/app/'" in sw
    # a API mora em outra origem e responde com a credencial: o SW nao toca nela
    assert "location.origin" in sw or "self.location.origin" in sw


def test_a_logo_e_a_mesma_em_todo_lugar():
    """Logo do Apollux (13/11): uma imagem so, icons/marca.png, no painel e no app do celular.
    O glifo antigo (onda de pulso em SVG) e o emoji do painel classico nao voltam."""
    for nome in ("index.html", "m.html"):
        html = _ler(WEB, nome)
        assert 'src="icons/marca.png"' in html, nome
        assert "polyline points=\"6,17" not in html, nome
        assert not re.search(r'class="(logo|gate-mark)"[^>]*>\U0001F916', html), nome
    assert os.path.isfile(os.path.join(WEB, "icons", "marca.png"))


def test_icones_do_app_no_tamanho_e_sem_transparencia():
    """O iPhone pinta de preto o que for transparente no apple-touch-icon, e o manifesto promete os
    tamanhos que declara. A marca, ao contrario, e transparente: senta no fundo de qualquer paleta."""
    import struct

    def ihdr(nome):
        # cabecalho PNG: 8 bytes de assinatura, depois o IHDR com largura, altura e tipo de cor
        # (2 = RGB, 6 = RGBA). Le direto para nao pedir Pillow ao CI.
        with open(os.path.join(WEB, "icons", nome), "rb") as f:
            b = f.read(26)
        assert b[:8] == b"\x89PNG\r\n\x1a\n" and b[12:16] == b"IHDR", nome
        w, h = struct.unpack(">II", b[16:24])
        return w, h, b[25]

    tamanhos = {"icon-192.png": 192, "icon-512.png": 512, "maskable-512.png": 512,
                "apple-touch-icon.png": 180, "favicon-32.png": 32}
    for nome, n in tamanhos.items():
        assert ihdr(nome) == (n, n, 2), nome
    assert ihdr("marca.png")[2] == 6


def test_todo_endereco_de_icone_carrega_versao():
    """O iPhone guarda o icone da tela de inicio pelo ENDERECO. Na PR #35 a logo trocou com o mesmo
    nome de arquivo e o celular do dono seguiu com a antiga. Todo endereco de icone leva ?v=N, o
    mesmo N em todo lugar, e aponta para um arquivo que existe: trocar a logo de novo = subir o N."""
    achados = []
    for nome in ("index.html", "m.html"):
        achados += re.findall(r'href="(icons/(?:apple-touch-icon|favicon-32)\.png[^"]*)"', _ler(WEB, nome))
    achados += [i["src"] for i in json.loads(_ler(WEB, "manifest.webmanifest"))["icons"]]
    achados += re.findall(r"'(icons/icon-192\.png[^']*)'", _ler(WEB, "sw.js"))
    assert len(achados) == 2 * 2 + 3 + 2
    versoes = set()
    for url in achados:
        m = re.fullmatch(r"(icons/[a-z0-9-]+\.png)\?v=(\d+)", url)
        assert m, url
        assert os.path.isfile(os.path.join(WEB, m.group(1))), url
        versoes.add(m.group(2))
    assert len(versoes) == 1, versoes


def test_manifesto_apollux():
    m = json.loads(_ler(WEB, "manifest.webmanifest"))
    assert m["name"] == "Apollux" and m["short_name"] == "Apollux"
    assert m["background_color"].upper() == m["theme_color"].upper() == "#0B0B0C"


# ---------------------------------------------------------------- backend: o mount de /app

def test_api_monta_app_com_a_guarda_do_vendor():
    """Diretorio ausente nao pode derrubar o processo (StaticFiles levanta RuntimeError): sem
    `web/app` o painel nao carrega, mas worker, risco e API seguem de pe."""
    src = _ler(RAIZ, "api.py")
    m = re.search(r'_APP = os\.path\.join\(WEB, "app"\)\nif os\.path\.isdir\(_APP\):\n'
                  r'    app\.mount\("/app", StaticFiles\(directory=_APP\), name="app"\)\nelse:', src)
    assert m


# ---------------------------------------------------------------- paletas e contraste

def _paletas():
    js = _ler(WEB, "app", "paletas.js")
    blocos = re.findall(r'id: "([a-z]+)".*?t: \{(.*?)\}', js, re.S)
    out = {}
    for pid, corpo in blocos:
        t = dict(re.findall(r'(\w+): "(#[0-9A-Fa-f]{6})"', corpo))
        t["glow"] = float(re.search(r"glow: ([0-9.]+)", corpo).group(1))
        out[pid] = t
    return out


def _lum(h):
    def canal(c):
        c = int(c, 16) / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (canal(h[i:i + 2]) for i in (1, 3, 5))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contraste(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_doze_paletas_completas_e_osso_e_o_padrao():
    p = _paletas()
    assert len(p) == 12
    campos = {"bg", "panel", "panel2", "line", "line2", "text", "text2", "mute",
              "accent", "on", "pos", "neg", "warn", "info", "glow"}
    for pid, t in p.items():
        assert set(t) == campos, pid
    assert "osso" in p
    # a escolha da paleta inicial mora no comum.js, dividida entre o desktop e o app do celular
    assert re.search(r"byId\('osso'\)", _ler(WEB, "app", "comum.js"))


PARES = [("text", "panel"), ("text2", "panel"), ("mute", "panel"), ("mute", "panel2"),
         ("accent", "panel"), ("on", "accent"), ("pos", "panel"), ("neg", "panel"),
         ("warn", "panel")]


@pytest.mark.parametrize("pid", sorted(_paletas()))
def test_contraste_AA_em_todos_os_pares_de_texto(pid):
    """O portao de contraste do DESIGN.md: 4,5:1 (WCAG 2.1 AA, texto normal) em cada par que a
    interface usa para texto. Paleta nova ou ajuste de hex que derrube um par nao entra."""
    t = _paletas()[pid]
    baixos = {f"{a}/{b}": round(_contraste(t[a], t[b]), 2) for a, b in PARES
              if _contraste(t[a], t[b]) < 4.5}
    assert baixos == {}


def test_cada_montagem_de_view_recebe_um_no_novo():
    """As views delegam clique no `root` que recebem. Se a casca passar o `#view-root` (permanente),
    cada visita soma um listener e um clique vira N POSTs: Painel -> Operar -> Painel e o "Pausar"
    mandava dois `POST /auto`; duas visitas a Carteira e o "Aportar" comprava duas vezes."""
    js = _ler(WEB, "app", "casca.js")
    assert "v.init(mount)" in js and "v.init(viewRoot)" not in js
    assert re.search(r"viewRoot\.innerHTML = head\(route\) \+ '<div class=\"view-mount\"></div>'", js)


# ---------------------------------------------------------------- [LIVE-6] a conta real no painel

def _contas_do_front():
    js = _ler(WEB, "app", "api.js")
    return dict(re.findall(r"^\s+([A-Z]): \{ nome: '[^']*', papel: '[^']*', rota: '([^']*)' \}", js, re.M))


def test_a_conta_real_tem_aba_e_a_rota_dela_existe_no_backend():
    """Conta no front e repasse no backend nascem juntos: uma aba cujo prefixo o backend nao
    repassa responde 404 em toda requisicao, e um repasse sem aba ninguem ve."""
    import api
    rotas = _contas_do_front()
    assert rotas["A"] == "" and rotas["R"] == "/testeR"
    assert {k: v for k, v in rotas.items() if v} == {k: f"/teste{k}" for k in api.CONTAS_TESTE}
    html = _ler(WEB, "index.html")
    assert set(re.findall(r'class="conta" data-conta="([A-Z])"', html)) == set(rotas)
    # o botao travado que anunciava a conta saiu junto com o anuncio
    assert "em esteira" not in html and ".conta.lock" not in html
    # conta desconhecida no localStorage cai na A; conta nova nao exige mexer na validacao
    js = _ler(WEB, "app", "api.js")
    assert "hasOwnProperty.call(CONTAS, salva)" in js and "hasOwnProperty.call(CONTAS, c)" in js


def test_a_moeda_da_tela_segue_o_modo_que_o_backend_diz():
    """Em corretora o saldo e USDT. O simbolo sai de um lugar so (fmt.moeda), lido do /estado e
    nao da aba: a conta R no degrau de papel ainda e ficticia, e um 'R$' escrito a mao numa
    tela mostraria em reais o dinheiro que esta na Binance."""
    js = _ler(WEB, "app", "api.js")
    assert "function moeda() { return modo() === 'papel' ? 'R$' : 'US$'; }" in js
    assert "estado.config.corretora" in js and "c === 'demo' || c === 'binance' ? c : 'papel'" in js
    for rel in (("app", "api.js"), ("app", "casca.js"), ("app", "m", "app.js"),
                ("app", "views", "painel.js"), ("app", "views", "carteira.js")):
        s = _ler(WEB, *rel)
        for fixo in ('<span class="cur">R$</span>', "'R$\\u00a0'", "Valor (R$)", "VALOR R$", "' · R$ '"):
            assert fixo not in s, f"{'/'.join(rel)} ainda escreve {fixo!r} a mao"


def test_dinheiro_real_nunca_parece_paper():
    """Com dinheiro de verdade a conta e a marca do modo ficam vermelhas. Vermelho so quando a ordem
    VAI com dinheiro (binance, sem dry-run): no demo e no dry-run a marca e ambar, porque vermelho a
    toa deixa de avisar. E o rodape nao pode dizer 'dinheiro ficticio' numa conta que opera.
    A moldura na tela inteira (`body.modo-real::after`) saiu a pedido do dono em 27/11."""
    for pagina, js in (("index.html", ("app", "casca.js")), ("m.html", ("app", "m", "app.js"))):
        css = _ler(WEB, pagina)
        assert "body.modo-real::after" not in css, pagina
        assert re.search(r"\.modo-real [^{]*\{[^}]*var\(--neg", css), pagina    # a conta segue vermelha
        s = _ler(WEB, *js)
        assert "classList.toggle('modo-real'" in s, js
        assert re.search(r"valendo ?[:=] ?md === 'binance' && !seco", s), js
        assert "conta real: ordens e dinheiro de verdade na Binance Futures" in s, js
    html = _ler(WEB, "index.html")
    assert '<span id="foot-modo">paper trading: dinheiro fictício, preço real da Binance</span>' in html
    assert html.count("dinheiro fictício") == 1                # só dentro do span que o modo troca
    assert 'id="modo-conta" hidden' in html
    # o rotulo "(paper)" do mapa da Carteira so aparece onde e paper
    assert "binance futures (paper)" not in _ler(VIEWS, "carteira.js")


def test_panico_incompleto_na_corretora_lista_cada_item_com_o_erro():
    """Na conta em corretora a falha do panico pode ser posicao, ordem que nao cancelou ou a
    varredura; o dialogo do papel dizia 'N posicoes nao fecharam', mostrava so o primeiro erro e
    afirmava que as ordens tinham sido canceladas. As duas casas usam a mesma lista (comum.js)."""
    comum = _ler(WEB, "app", "comum.js")
    assert "A.panicoFalhas = function (fl)" in comum and "A.esc(f.erro)" in comum
    assert "f.ativo ? F.par(f.ativo) : 'a conta'" in comum
    for rel in (("app", "casca.js"), ("app", "m", "app.js")):
        s = _ler(WEB, *rel)
        assert "A.modo() !== 'papel' ? A.panicoFalhas(fl) :" in s, rel
        assert "A.panicoVarridas(r)" in s, rel


def test_o_dca_nao_e_oferecido_na_conta_em_corretora():
    """O DCA e simulacao: na conta que opera em corretora o backend recusa (dca._so_no_papel) e a
    Carteira esconde o formulario em vez de oferecer uma compra que nao acontece."""
    s = _ler(VIEWS, "carteira.js")
    assert "var parado = A.modo() !== 'papel';" in s
    assert "$('ct-dca-f').style.display = parado ? 'none' : '';" in s
    # a conta real nao entra no cartao que diz "paper"
    assert "k !== eu && k !== 'R'" in s



def test_filtro_do_diario_tem_chave_rapida_e_desligar_pede_confirmacao():
    """[TD-1] O dono liga e desliga o `tendencia_filtro` a mao, olhando o mercado (pedido de
    29/11). O botao e atalho para a MESMA chave do editor: grava so ela, pelo POST /config (catalogo
    + auditoria), num lugar so (comum.js). Desligar afrouxa e passa pelo dialogo ANTES de gravar;
    ligar aperta e e imediato. Com o filtro desligado o aviso fica no topo de toda tela: estado
    frouxo ligado a mao nao pode ficar esquecido."""
    comum = _ler(WEB, "app", "comum.js")
    assert "A.api('/config', { tendencia_filtro: liga ? 'd1' : 'off' })" in comum
    ap = _ler(VIEWS, "apollo.js")
    assert 'id="ap-filtro"' in ap and "t.id === 'ap-filtro'" in ap
    m = re.search(r"async function alternaFiltro\(.*?\n  \}\n", ap, re.S)
    assert m, "apollo.js sem alternaFiltro"
    corpo = m.group(0)
    assert (corpo.index("if (lig) {") < corpo.index("A.dialogo(") < corpo.index("if (!ok) return;")
            < corpo.index("A.filtro.gravar(!lig)"))
    assert "'/config'" not in corpo                    # a gravacao mora num lugar so
    assert 'id="filtro-off" href="#apollo" hidden' in _ler(WEB, "index.html")
    assert "$('filtro-off').hidden = A.filtro.ligado(e);" in _ler(WEB, "app", "casca.js")
