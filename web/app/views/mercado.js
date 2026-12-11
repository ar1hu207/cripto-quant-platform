/* Apollux · view Mercado (#mercado): a leitura do mercado inteiro numa tela só, medo, posicionamento e
   tendência por grau, com a frase do momento no topo.

   Dado real, um pedido só: GET /mercado (na abertura, no botão "atualizar" e a cada 5 min; o backend
   reusa a resposta por 5 min e o que é diário só muda na virada do dia UTC). É LEITURA: nenhuma ordem
   lê esta tela. As mesmas leituras são gravadas em cada sinal do motor (sinais.fg, primaria, funding30,
   z_sardinha, z_baleia, fase_d1, marcas_d1), para julgar ao vivo se alguma separa o trade que paga.

   Classe e texto saem SEMPRE das tabelas desta view; o que vem do backend entra no HTML só por A.esc
   (texto) ou por F.* (número). */
(function () {
  'use strict';
  var A = window.APX, F = A.fmt;
  var MENOS = '−';
  var css = '<style>' +
  '.v-mercado{display:grid;gap:18px;min-width:0}' +
  '.v-mercado .agora{display:flex;flex-wrap:wrap;gap:8px}' +
  '.v-mercado .agora span{font-size:13px;padding:6px 10px;border:1px solid var(--line2);border-radius:999px;background:var(--panel2);color:var(--txt)}' +
  '.v-mercado .agora span:first-child{border-color:rgba(var(--accent-rgb),var(--glow));color:var(--accent)}' +
  '.v-mercado .top{display:flex;gap:10px;align-items:center;margin-left:auto}' +
  '.v-mercado .grid3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:18px}' +
  '@media (max-width:1180px){.v-mercado .grid3{grid-template-columns:minmax(0,1fr)}}' +
  '.v-mercado .mq-kv{display:grid;gap:10px;font-size:12.5px}' +
  '.v-mercado .mq-kv>div{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;align-items:baseline}' +
  '.v-mercado .mq-kv .k{color:var(--txt2)} .v-mercado .mq-kv .v{font-family:var(--f-mono);text-align:right}' +
  '.v-mercado .mq-kv small{grid-column:1/-1;font-family:var(--f-mono);font-size:10.5px;color:var(--mute);line-height:1.4}' +
  '.v-mercado .grau{font-family:var(--f-mono);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--mute);border-top:1px solid var(--line);padding-top:10px;margin-top:2px}' +
  '.v-mercado .grau:first-child{border-top:0;padding-top:0}' +
  '.v-mercado .fgb{height:6px;border-radius:3px;background:linear-gradient(90deg,var(--neg),var(--warn),var(--pos));position:relative;grid-column:1/-1}' +
  '.v-mercado .fgb i{position:absolute;top:-3px;width:3px;height:12px;border-radius:2px;background:var(--txt);left:var(--w)}' +
  '.v-mercado .lista{display:grid;gap:6px;font-size:12.5px}' +
  '.v-mercado .lista div{display:flex;justify-content:space-between;gap:10px} .v-mercado .lista div span:last-child{font-family:var(--f-mono)}' +
  '.v-mercado .tf{display:inline-flex;gap:4px} .v-mercado .tf i{font-style:normal;font-family:var(--f-mono);font-size:10.5px;padding:1px 5px;border-radius:4px;border:1px solid var(--line2);color:var(--mute)}' +
  '.v-mercado .tf i.lv{color:var(--pos);border-color:rgba(var(--pos-rgb),.4)} .v-mercado .tf i.sv{color:var(--neg);border-color:rgba(var(--neg-rgb),.4)} .v-mercado .tf i.ok{font-weight:700}' +
  '.v-mercado .foot{font-family:var(--f-mono);font-size:11px;color:var(--mute);margin-top:10px;line-height:1.5}' +
  '.v-mercado .msg{font-size:12.5px;color:var(--mute)}' +
  '.v-mercado .dx-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:18px}' +
  '@media (max-width:1180px){.v-mercado .dx-grid{grid-template-columns:minmax(0,1fr)}}' +
  '.v-mercado .dx-bar{height:6px;border-radius:3px;background:var(--line2);position:relative;overflow:hidden;min-width:60px}' +
  '.v-mercado .dx-bar i{position:absolute;left:0;top:0;bottom:0;border-radius:3px;background:var(--accent);width:var(--w)}' +
  '</style>';

  var FASE = { queda: ['em queda', 'neutro'], repique: ['repique', 'info'], fundo_mais_alto: ['fundo mais alto', 'info'], rompeu: ['rompeu o topo do repique', 'info'], alta: ['em alta', 'neutro'], recuo: ['recuo', 'warn'], topo_mais_baixo: ['topo mais baixo', 'warn'], perdeu: ['perdeu o fundo do recuo', 'warn'] };
  var FORCA = { forte: ['forte', 'long'], fraca: ['fraca', 'neutro'], sem: ['sem marca', 'warn'] };
  var PRIM = { alta: ['alta', 'long'], baixa: ['baixa', 'short'], mista: ['mista', 'neutro'] };
  var D1 = { '1': ['só compra', 'long'], '-1': ['só venda', 'short'], '0': ['nenhum lado', 'neutro'] };
  var FUNDO = { repique: 1, fundo_mais_alto: 1, rompeu: 1 };

  var S = null;
  function $(id) { return document.getElementById(id); }
  function num(v) { return typeof v === 'number' && isFinite(v); }
  function sinal(v, d) { return num(v) ? (v > 0 ? '+' : v < 0 ? MENOS : '') + F.fix(Math.abs(v), d == null ? 2 : d) : '—'; }
  function chip(par) { return par ? '<span class="chip ' + par[1] + '">' + par[0] + '</span>' : '<span class="mute">—</span>'; }
  function pct(v, d) { return num(v) ? F.pct(v, d == null ? 1 : d) : '—'; }

  var html = css + '<div class="v-mercado">' +
    '<section class="card"><div class="card-head"><h2 class="h2">Agora</h2><div class="top"><span class="count mute" id="mk-upd">—</span><button type="button" class="btn ghost sm" id="mk-atu">atualizar</button></div></div>' +
      '<div class="agora" id="mk-agora"><div class="skel"></div></div></section>' +
    '<section class="grid3">' +
      '<article class="card"><div class="card-head"><h2 class="h2">Termômetro</h2><span class="count mute">medo × euforia</span></div><div class="mq-kv" id="mk-term"><div class="skel"></div></div></article>' +
      '<article class="card"><div class="card-head"><h2 class="h2">Tendência por grau</h2><span class="count mute">primária · diário · gráfico do sinal</span></div><div class="mq-kv" id="mk-tend"><div class="skel"></div></div></article>' +
      '<article class="card"><div class="card-head"><h2 class="h2">Oportunidade</h2><span class="count mute">o que está fora do normal</span></div><div class="mq-kv" id="mk-opor"><div class="skel"></div></div></article>' +
    '</section>' +
    '<section class="card" id="dx-card"><div class="card-head"><h2 class="h2">Decisor de exaustão</h2><span class="count mute" id="dx-st">—</span></div>' +
      '<div class="dx-grid"><div class="mq-kv" id="dx-placar"><div class="skel"></div></div><div class="mq-kv" id="dx-agora"><div class="skel"></div></div></div>' +
      '<div class="tablewrap"><table class="tbl"><thead><tr><th>Quando</th><th>Par</th><th>Lado</th><th class="num">Nota</th><th>O que fez</th><th>24 h depois (1R)</th></tr></thead><tbody id="dx-tb"><tr><td colspan="6"><div class="skel"></div></td></tr></tbody></table></div>' +
      '<div class="foot">Entra a favor do diário quando o movimento contrário satura (RSI, fluxo taker, distância da média, sardinha, open interest, liquidações) e perde força. Barra quando há cascata de liquidação na direção da entrada: vender logo depois que os comprados foram liquidados é vender o fundo do pavio. Regra fixa antes do resultado; o juiz é este placar, contra B, C e D no mesmo período.</div></section>' +
    '<section class="card"><div class="card-head"><h2 class="h2">Moeda a moeda</h2><span class="count mute" id="mk-n">—</span></div>' +
      '<div class="tablewrap"><table class="tbl"><thead><tr><th>Par</th><th class="num">24 h</th><th>Diário</th><th class="num">Vira em 10 d a</th><th class="num">Se parar aqui</th><th>Fase da virada</th><th class="num">RSI d</th><th class="num">7 d</th><th class="num">Funding 30 d</th><th class="num">Sardinha z</th><th class="num">Baleia z</th><th id="mk-tfh">Gráfico do sinal</th></tr></thead><tbody id="mk-tb"><tr><td colspan="12"><div class="skel"></div></td></tr></tbody></table></div>' +
      '<div class="foot">Leitura, não sinal: nenhuma ordem lê esta tela. Cada número dela é gravado em cada sinal do motor, para medir ao vivo se separa o trade que paga. ' +
      '"Vira em 10 d a" é o preço que, mantido, faz o filtro do diário mudar de lado em até 10 dias (conta das médias de 20 e 50 dias, não previsão). ' +
      'Sardinha = long/short das contas (z de 30 dias, ponto de 1 h): positivo, a multidão está mais comprada que o normal. Baleia = posições dos maiores contra a sardinha. ' +
      'Gráfico do sinal = lado das médias e ADX na última vela fechada, pela mesma conta do motor; em negrito, ADX no portão.</div></section>' +
  '</div>';

  function termometro(m, btc) {
    var fg = m.fear_greed, h = '';
    h += '<div><span class="k">Fear &amp; Greed</span><span class="v">' + (fg ? F.f0(fg.valor) + ' <span class="txt2">' + A.esc(fg.label) + '</span>' : 'indisponível') + '</span>' +
      (fg ? '<div class="fgb" aria-hidden="true"><i style="--w:' + F.f0(Math.max(0, Math.min(100, fg.valor))) + '%"></i></div>' : '') +
      '<small>comprar o medo extremo reprovou 3 vezes no histórico; não vender na euforia é pista fraca</small></div>';
    var z = btc ? btc.z_sardinha : null, zb = btc ? btc.z_baleia : null;
    h += '<div><span class="k">Sardinhas no BTC</span><span class="v">z ' + sinal(z) + '</span>' +
      '<small>' + (num(z) ? (z > 0 ? 'multidão mais comprada que o normal' : 'multidão mais vendida que o normal') + ' · baleia z ' + sinal(zb) + ' · ' : '') + 'ficar contra a sardinha passou como filtro no T9 (ainda não ligado)</small></div>';
    h += '<div><span class="k">Funding agora (média)</span><span class="v">' + (num(m.funding_8h_med) ? F.pct(m.funding_8h_med, 4) + ' / 8h' : '—') + '</span>' +
      '<small>negativo = o vendido paga o comprado</small></div>';
    h += '<div><span class="k">Funding de 30 dias (média)</span><span class="v">' + (num(m.funding30_med) ? F.pct(m.funding30_med * 365, 1) + ' a.a.' : '—') + '</span>' +
      '<small>30 dias negativos é a melhor história de fundo na pesquisa de 02/12 (poucos episódios)</small></div>';
    var dv = m.dvol;
    h += '<div><span class="k">DVOL (medo nas opções)</span><span class="v">' + (dv && num(dv.dvol) ? F.f1(dv.dvol) + (num(dv.pct) ? ' <span class="txt2">p' + F.f0(dv.pct * 100) + '</span>' : '') : '—') + '</span>' +
      '<small>percentil contra os 180 dias anteriores · como veto, desligado por decisão sua (21/11)</small></div>';
    $('mk-term').innerHTML = h;
  }

  function tendencia(m, btc) {
    var p = m.primaria_btc, d1 = m.d1 || {}, c = m.curta, h = '';
    h += '<div class="grau">Primária · BTC × média de 200 dias</div>';
    h += '<div><span class="k">Primária do BTC</span><span class="v">' + chip(p && PRIM[p.estado]) + '</span>' +
      (p && num(p.dist_pct) ? '<small>preço ' + F.pct(p.dist_pct, 1) + ' da média de 200 d · média ' + (p.incl_pct >= 0 ? 'subindo' : 'caindo') + ' ' + F.pct(p.incl_pct, 1) + ' em 20 d · em primária de baixa, fundo forte rendeu mais no corte de 07/12</small>' : '') + '</div>';
    h += '<div class="grau">Intermediária · filtro do diário</div>';
    h += '<div><span class="k">Moedas por lado</span><span class="v"><span class="neg">' + F.f0(d1.venda || 0) + ' venda</span> · <span class="pos">' + F.f0(d1.compra || 0) + ' compra</span> · ' + F.f0(d1.nenhum || 0) + ' sem lado</span></div>';
    var v = btc && btc.virada_d1, alvo = v && (v.compra || v.venda), nome = v && v.compra ? 'compra' : 'venda';
    if (alvo) h += '<div><span class="k">BTC vira para ' + nome + '</span><span class="v">' + F.px(alvo.preco) + ' <span class="txt2">' + F.pct(alvo.dist_pct, 1) + '</span></span>' +
      '<small>preço mantido para virar em até 10 dias · em até 30 dias: ' + F.px(alvo.preco_30d) + ' · se parar aqui: ' + (alvo.dias_parado != null ? 'vira em ' + F.f0(alvo.dias_parado) + ' dias' : 'não vira') + '</small></div>';
    h += '<div class="grau">Curta · gráfico do sinal (' + A.esc((m.timeframes || []).join(' / ')) + ')</div>';
    if (c) h += '<div><span class="k">Com ADX no portão (≥ ' + F.f0(c.adx_min) + ')</span><span class="v"><span class="neg">' + F.f0(c.venda_prontos) + ' venda</span> · <span class="pos">' + F.f0(c.compra_prontos) + ' compra</span></span>' +
      '<small>de ' + F.f0(c.total) + ' gráficos · o motor só vende rompimento com ADX no portão: diário em venda e nenhum gráfico de venda pronto é o bot parado</small></div>';
    else h += '<div><span class="k">Gráfico do sinal</span><span class="v">—</span></div>';
    $('mk-tend').innerHTML = h;
  }

  function oportunidade(m, l) {
    var am = m.amplitude, h = '';
    h += '<div><span class="k">Amplitude (Zweig)</span><span class="v">' + (am && am.lado != null ? chip(am.lado > 0 ? ['impulso de alta', 'long'] : ['impulso de baixa', 'short']) : '—') + '</span>' +
      (am && num(am.z) ? '<small>' + F.f0(am.z * 100) + '% das ' + F.f0(am.n) + ' moedas fechando em alta (média de 10 dias) · pista só em 2023-26</small>' : '') + '</div>';
    var fundos = l.filter(function (x) { return x.fase && FUNDO[x.fase.fase]; }).sort(function (a, b) { return ((b.fase.marcas || []).length) - ((a.fase.marcas || []).length); });
    h += '<div><span class="k">Fundos em formação</span><span class="v">' + F.f0(fundos.length) + '</span><small>' +
      (fundos.length ? fundos.slice(0, 8).map(function (x) { var f = FORCA[x.fase.forca]; return A.esc(F.base(x.ativo)) + ' ' + (f ? f[0] : 'sem leitura'); }).join(' · ') : 'nenhuma moeda em repique no diário fechado') + '</small></div>';
    var sq = l.filter(function (x) { return x.squeeze; });
    h += '<div><span class="k">Risco de squeeze de alta</span><span class="v ' + (sq.length ? 'warn' : '') + '">' + F.f0(sq.length) + '</span><small>' +
      (sq.length ? sq.map(function (x) { return A.esc(F.base(x.ativo)) + ' ' + F.pct(x.funding_anual, 0) + ' a.a.'; }).join(' · ') : 'nenhuma: vendido pagando mais de 25% a.a. com o preço subindo no dia') + '</small></div>';
    var est = l.filter(function (x) { return x.contexto && num(x.contexto.rsi) && (x.contexto.rsi <= 30 || x.contexto.rsi >= 70); });
    h += '<div><span class="k">Esticadas no diário (RSI ≤ 30 ou ≥ 70)</span><span class="v">' + F.f0(est.length) + '</span><small>' +
      (est.length ? est.slice(0, 10).map(function (x) { return A.esc(F.base(x.ativo)) + ' ' + F.f0(x.contexto.rsi); }).join(' · ') : 'nenhuma') + '</small></div>';
    var neg = l.filter(function (x) { return num(x.funding30) && x.funding30 < 0; }).sort(function (a, b) { return a.funding30 - b.funding30; });
    h += '<div><span class="k">Funding de 30 d negativo</span><span class="v">' + F.f0(neg.length) + '</span><small>' +
      (neg.length ? neg.slice(0, 8).map(function (x) { return A.esc(F.base(x.ativo)) + ' ' + F.pct(x.funding30 * 365, 1); }).join(' · ') + ' (a.a.)' : 'nenhuma') + '</small></div>';
    $('mk-opor').innerHTML = h;
  }

  function linha(x, tfs) {
    var v = x.virada_d1 || {}, alvo = v.compra || v.venda, ctx = x.contexto || {}, fa = x.fase || {};
    var fase = fa.fase ? chip(FASE[fa.fase] || [A.esc(fa.fase), 'neutro']) + (FORCA[fa.forca] ? ' ' + chip(FORCA[fa.forca]) : '') : '<span class="mute">—</span>';
    var graf = '<span class="tf">' + tfs.map(function (tf) {
      var c = (x.curta || {})[tf];
      if (!c) return '<i title="' + A.esc(tf) + ': sem leitura">' + A.esc(tf) + ' —</i>';
      return '<i class="' + (c.lado > 0 ? 'lv' : 'sv') + (c.pronto ? ' ok' : '') + '" title="' + A.esc(tf) + ': ' + (c.lado > 0 ? 'compra' : 'venda') + ', ADX ' + F.f0(c.adx) + ', nota ' + F.f0(c.conviccao) + (c.rompeu ? ', rompeu 20 velas' : '') + '">' + A.esc(tf) + ' ' + F.f0(c.adx) + '</i>';
    }).join('') + '</span>';
    return '<tr><td class="par"><b>' + A.esc(F.par(x.ativo)) + '</b>' + (x.squeeze ? ' <span class="chip warn" title="vendido pagando mais de 25% a.a. com o preço subindo">squeeze</span>' : '') + '</td>' +
      '<td class="mono num ' + (num(x.var24) ? F.cls(x.var24) : '') + '">' + pct(x.var24) + '</td>' +
      '<td>' + chip(D1[String(v.lado)]) + '</td>' +
      '<td class="mono num">' + (alvo ? F.px(alvo.preco) + ' <span class="mute">' + F.pct(alvo.dist_pct, 0) + '</span>' : '—') + '</td>' +
      '<td class="mono num">' + (alvo ? (alvo.dias_parado != null ? F.f0(alvo.dias_parado) + ' d' : 'não vira') : '—') + '</td>' +
      '<td>' + fase + '</td>' +
      '<td class="mono num">' + (num(ctx.rsi) ? F.f0(ctx.rsi) : '—') + '</td>' +
      '<td class="mono num ' + (num(ctx.ret7) ? F.cls(ctx.ret7) : '') + '">' + pct(ctx.ret7, 1) + '</td>' +
      '<td class="mono num">' + (num(x.funding30) ? F.pct(x.funding30 * 365, 1) : '—') + '</td>' +
      '<td class="mono num">' + sinal(x.z_sardinha) + '</td>' +
      '<td class="mono num">' + sinal(x.z_baleia) + '</td>' +
      '<td>' + graf + '</td></tr>';
  }

  var DX_ST = { novo: ['na fila', 'info'], confirmado: ['entrou', 'long'], expirado: ['não entrou', 'neutro'], barrado_liq: ['barrado: cascata', 'warn'] };
  var DX_FIM = { alvo: ['alvo', 'long'], stop: ['stop', 'short'], aberto: ['nem um nem outro', 'neutro'] };

  function placarLinha(nome, p, sub) {
    if (!p) return '<div><span class="k">' + A.esc(nome) + '</span><span class="v mute">sem leitura</span></div>';
    return '<div><span class="k">' + A.esc(nome) + '</span><span class="v">' + F.f0(p.n) + ' trades · ' +
      (num(p.r_soma) ? '<span class="' + F.cls(p.r_soma) + '">' + F.r(p.r_soma) + '</span>' : '—') + ' · <span class="' + F.cls(p.pnl) + '">' + F.money(p.pnl) + '</span></span>' +
      '<small>' + (p.n ? F.f0(p.ganhos) + ' de ' + F.f0(p.n) + ' no lucro' + (num(p.r_medio) ? ' · média ' + F.r(p.r_medio) + ' por trade' : '') : 'nenhum trade fechado') + (sub ? ' · ' + A.esc(sub) : '') + '</small></div>';
  }

  function hip(g) {
    g = g || {}; var a = +g.alvo || 0, s = +g.stop || 0, o = +g.aberto || 0, n = a + s + o;
    return n ? F.f0(a) + ' alvo · ' + F.f0(s) + ' stop · ' + F.f0(o) + ' sem toque (' + F.f0(n) + ')' : 'nenhum com 24 h ainda';
  }

  function desenhaDx() {
    var d = S && S.dx;
    if (!d) return;
    $('dx-st').textContent = (d.ligado ? 'ligado' + (d.exclusivo ? ', só ele opera' : ', junto da tendência') : 'desligado nesta conta') + ' · regra ' + d.regra + (d.desde ? ' · desde ' + A.dia(d.desde) : '');
    var h = '<div class="grau">Placar desde que ligou</div>';
    h += placarLinha('Decisor (' + A.NOME_CONTA + ')', d.placar && d.placar.exaustao, 'nota mínima ' + (d.nota_min == null ? '—' : d.nota_min));
    h += placarLinha('Tudo que a ' + A.NOME_CONTA + ' fechou', d.placar && d.placar.todos);
    ['B', 'C', 'D'].forEach(function (c) { if (c !== A.CONTA && S.cmp) h += placarLinha(A.CONTAS[c].nome + ' (' + A.CONTAS[c].papel + ')', S.cmp[c] && S.cmp[c].todos); });
    h += '<div class="grau">Desfecho hipotético dos gatilhos (24 h, alvo = stop espelhado)</div>';
    h += '<div><span class="k">Liberados</span><span class="v">' + hip((d.hipotetico || {}).liberado) + '</span></div>';
    h += '<div><span class="k">Barrados por cascata</span><span class="v">' + hip((d.hipotetico || {}).barrado) + '</span><small>se o barrado bate mais stop que o liberado, a antimanipulação está acertando</small></div>';
    $('dx-placar').innerHTML = h;
    var c = (d.liquidacoes || {}).coletor || {}, l = (d.liquidacoes || {}).ultima_hora || [], lt = d.leituras || [];
    var g = '<div class="grau">Agora</div>';
    g += '<div><span class="k">Coletor de liquidações</span><span class="v">' + chip(c.saudavel ? ['recebendo', 'long'] : (c.ligado ? ['sem dado', 'warn'] : ['desligado', 'neutro'])) + '</span>' +
      (c.erro ? '<small>' + A.esc(c.erro) + '</small>' : '') + '</div>';
    g += '<div><span class="k">Liquidado na última hora</span><span class="v">' + F.f0(l.length) + ' moedas</span><small>' +
      (l.length ? l.slice(0, 6).map(function (x) { return A.esc(x.simbolo) + ' comprados US$ ' + F.f0(x.long) + ' / vendidos US$ ' + F.f0(x.short); }).join(' · ') : 'nada registrado') + '</small></div>';
    var quase = lt.filter(function (x) { return x.setup || num(x.nota); }).slice(0, 8);
    g += '<div><span class="k">Saturando agora</span><span class="v">' + F.f0(quase.length) + '</span></div>';
    g += quase.map(function (x) {
      var nt = num(x.nota) ? x.nota : (num(x.pre_nota) ? x.pre_nota : 0);
      return '<div><span class="k">' + A.esc(F.par(x.ativo)) + ' ' + A.esc(x.tf) + ' ' + chip(x.lado_d1 === 1 ? ['compra', 'long'] : ['venda', 'short']) + '</span><span class="v">' + (num(x.nota) ? 'nota ' + F.f0(x.nota) : 'parcial ' + F.f0(nt)) + '</span>' +
        '<div class="dx-bar" aria-hidden="true"><i style="--w:' + F.f0(Math.max(0, Math.min(100, nt))) + '%"></i></div><small>' + A.esc(F.decBR(x.motivo || '')) + '</small></div>';
    }).join('') || '';
    $('dx-agora').innerHTML = g;
    var tb = (d.gatilhos || []).slice(0, 15).map(function (x) {
      return '<tr><td class="mono">' + A.dia(x.ts) + ' ' + A.esc(String(x.ts || '').slice(11, 16)) + '</td><td class="par"><b>' + A.esc(F.par(x.ativo)) + '</b> <span class="mute">' + A.esc(x.tf) + '</span></td>' +
        '<td>' + chip(x.direcao === 'LONG' ? ['compra', 'long'] : ['venda', 'short']) + '</td><td class="mono num">' + F.f0(x.conviccao) + '</td>' +
        '<td>' + chip(DX_ST[x.status] || [A.esc(x.status), 'neutro']) + (x.rejeicao ? ' <span class="mute">' + A.esc(F.decBR(x.rejeicao)) + '</span>' : '') + '</td>' +
        '<td>' + (x.desfecho ? chip(DX_FIM[x.desfecho] || [A.esc(x.desfecho), 'neutro']) : '<span class="mute">aguardando</span>') + '</td></tr>';
    }).join('');
    $('dx-tb').innerHTML = tb || '<tr><td colspan="6" class="mute">nenhum gatilho ainda</td></tr>';
  }

  async function carregaDx() {
    var me = S, d = null;
    if (!me) return;
    try { d = await A.api('/decisor'); } catch (e) { d = null; }
    if (S !== me) return;
    if (!d) { $('dx-st').textContent = 'sem leitura (falta o deploy do decisor?)'; return; }
    S.dx = d; S.cmp = null; desenhaDx();
    if (!d.desde || A.CONTA !== 'A') return;
    var cmp = {};
    await Promise.all(['B', 'C', 'D'].map(function (c) {
      return A.apiConta(c, '/decisor?desde=' + encodeURIComponent(d.desde)).then(function (r) { cmp[c] = r.placar; }, function () { cmp[c] = null; });
    }));
    if (S !== me) return;
    S.cmp = cmp; desenhaDx();
  }

  function desenha() {
    var v = S && S.v; if (!v) return;
    var m = v.mercado || {}, l = v.ativos || [], btc = l.find(function (x) { return x.ativo === 'BTC/USDT'; }) || null, tfs = m.timeframes || [];
    $('mk-agora').innerHTML = (v.resumo || []).map(function (t) { return '<span>' + A.esc(t) + '</span>'; }).join('') || '<div class="msg">sem leitura agora</div>';
    termometro(m, btc); tendencia(m, btc); oportunidade(m, l);
    var ord = l.slice().sort(function (a, b) { return (a.ativo === 'BTC/USDT' ? -1 : 0) - (b.ativo === 'BTC/USDT' ? -1 : 0) || (num(a.var24) ? -a.var24 : 0) - (num(b.var24) ? -b.var24 : 0); });
    $('mk-tb').innerHTML = ord.map(function (x) { return linha(x, tfs); }).join('') || '<tr><td colspan="12" class="mute">nenhuma moeda na lista</td></tr>';
    $('mk-n').textContent = l.length + (l.length === 1 ? ' moeda' : ' moedas') + ' · unidade do funding: % ao ano';
    var d = new Date(v.gerado_ms);
    $('mk-upd').textContent = 'leitura das ' + d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', timeZone: 'America/Sao_Paulo' });
  }

  async function carrega() {
    var me = S, v = null, erro = null;
    if (!me || me.busy) return; me.busy = true;
    if (!me.v) $('mk-agora').innerHTML = '<div class="msg">montando a leitura (a primeira do dia leva até meio minuto)…</div>';
    try { v = await A.api('/mercado'); } catch (e) { erro = e; }
    me.busy = false;
    if (S !== me) return;
    if (erro || !v) {
      if (!S.v) $('mk-agora').innerHTML = '<div class="msg">' + (erro && erro.status === 404 ? 'O backend ainda não tem a leitura de mercado: falta o deploy no servidor.' : 'Não consegui ler o /mercado (' + A.esc(erro ? A.erroTxt(erro) : 'resposta vazia') + ').') + '</div>';
      return;
    }
    S.v = v; desenha();
  }

  window.PULSE_VIEWS = window.PULSE_VIEWS || {};
  window.PULSE_VIEWS.mercado = {
    id: 'mercado', titulo: 'Mercado', html: html,
    init: function (root) {
      S = { root: root, v: null, busy: false, timers: [] };
      root.addEventListener('click', function (ev) { var t = ev.target.closest('button'); if (t && t.id === 'mk-atu') { carrega(); carregaDx(); } });
      S.timers.push(setInterval(function () { if (!document.hidden) { carrega(); carregaDx(); } }, 300000));
      carrega(); carregaDx();
    },
    destroy: function () { if (!S) return; S.timers.forEach(clearInterval); S = null; }
  };
})();
