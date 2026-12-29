/* Apollux · regras compartilhadas entre o app de computador (index.html + app/casca.js) e o app do
   celular (m.html + app/m/app.js).

   Mora aqui o que é REGRA, não tela: o tamanho de um trade pelo risco, a prévia de perda no pior caso,
   o julgamento "ainda dá pra entrar" de um sinal, a aplicação de uma paleta e os dois desenhos pequenos
   que as duas casas usam (sparkline, contador). Cada uma das duas telas desenha à sua maneira; o número
   que ela desenha sai daqui. Com duas cópias, um ajuste no ticket do desktop deixaria o celular abrindo
   trade com outro tamanho para o mesmo sinal, e nada na tela diria qual dos dois está certo.

   Depende de app/api.js (window.APX) e de app/paletas.js (window.APOLLUX_PALETAS). */
(function () {
  'use strict';
  var A = window.APX, F = A.fmt, root = document.documentElement;
  var hasGsap = function () { return typeof window.gsap !== 'undefined'; };

  /* ================= paleta (fonte única dos valores: app/paletas.js) ================= */
  var PAL = window.APOLLUX_PALETAS || [];
  function hexRgb(h) { h = String(h).replace('#', ''); return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)]; }
  function byId(id) { for (var i = 0; i < PAL.length; i++) if (PAL[i].id === id) return PAL[i]; return null; }
  /* escreve os tokens da paleta no :root; quem chama cuida dos próprios controles e do evento */
  function pintaPaleta(p) {
    var t = p.t, s = root.style;
    var map = { '--bg': t.bg, '--panel': t.panel, '--panel2': t.panel2, '--line': t.line, '--line2': t.line2, '--txt': t.text, '--txt2': t.text2, '--mute': t.mute,
      '--accent': t.accent, '--accent-ink': t.on, '--pos': t.pos, '--neg': t.neg, '--warn': t.warn, '--info': t.info };
    for (var k in map) s.setProperty(k, map[k]);
    var rgb = { '--bg-rgb': t.bg, '--panel-rgb': t.panel, '--txt-rgb': t.text, '--line-rgb': t.line, '--accent-rgb': t.accent, '--pos-rgb': t.pos, '--neg-rgb': t.neg, '--warn-rgb': t.warn };
    for (var r in rgb) s.setProperty(r, hexRgb(rgb[r]).join(','));
    var g = Math.max(0, Math.min(1, +t.glow || .5));
    s.setProperty('--glow', g.toFixed(3)); s.setProperty('--glow-hi', Math.min(1, g * 1.6).toFixed(3));
    s.setProperty('--glow-lo', (g * .5).toFixed(3)); s.setProperty('--glow-xlo', (g * .25).toFixed(3));
    var mt = document.querySelector('meta[name="theme-color"]'); if (mt) mt.setAttribute('content', t.bg);
  }
  /* ?paleta= na query ou no hash vence o localStorage, que vence o padrão (Osso: o dono trocou o padrão do
     Elétrico para o Osso em 12/11, D-3). A MESMA chave nos dois apps: trocar no celular troca no desktop. */
  function paletaInicial() {
    var q = (location.search + '&' + location.hash).match(/[?&#]paleta=([a-z-]+)/);
    return (q && byId(q[1])) || byId(A.store.get('pulse.paleta')) || byId('osso') || PAL[0];
  }
  A.paletas = PAL; A.paletaPorId = byId; A.pintaPaleta = pintaPaleta; A.paletaInicial = paletaInicial;

  /* ================= ticket: tamanho pelo risco e prévia do pior caso =================
     Port literal do modal do painel clássico: risco% da banca, R efetivo = min(stop, liquidação), taxa nos
     dois lados. O risco digitado só dimensiona ESTE trade; não grava config. A liquidação é a mesma regra
     do simulador.abrir (0,9 / alavancagem): a essa distância o backend recusa o trade, então mandar seria só
     colher a recusa. */
  function calc(s, lev, riscoPct) {
    var e = A.estado || {}, cfg = e.config || {};
    var banca = e.banca ? e.banca.atual : 0;
    var taxa = parseFloat(cfg.taxa_por_lado) || 0.0005;
    var sd = s.preco ? Math.abs(s.preco - s.stop_sugerido) / s.preco : 0.03;
    var l = lev || 1, risco = (riscoPct || 1) / 100;
    var sdEf = Math.min(sd, 0.9 / l);
    var valor = Math.max(1, Math.round(banca * risco / Math.max((sdEf + 2 * taxa) * l, 0.0001)));
    return { valor: valor, sd: sd, sdEf: sdEf, taxa: taxa, banca: banca, risco: risco, l: l };
  }
  /* maior alavancagem em que a liquidação ainda vem DEPOIS do stop */
  function levMax(sd) { return Math.floor(0.9 / (sd || 1)); }
  /* a liquidação (90% da margem) chega antes do stop: o backend recusa o trade */
  function liqAntes(sd, l) { return 0.9 / (l || 1) < sd; }
  /* Números da prévia para um valor e uma alavancagem digitados. `expo` é nulo quando o backend não
     publicou o teto; `nOrd` avisa que o teto que o backend aplica conta as ordens descansando. */
  function previa(s, v, l, riscoPct) {
    var c = calc(s, l, riscoPct), e = A.estado || {}, rg = e.risco || {};
    var liq = 0.9 / (l || 1), la = liqAntes(c.sd, l), sdEf = Math.min(c.sd, liq);
    var perdaBruta = v * l * (sdEf + 2 * c.taxa), perda = Math.min(perdaBruta, v), perdaPct = c.banca ? perda / c.banca * 100 : 0;
    var wr = ((e.metricas || {}).por_conviccao || []).find(function (x) { var p = String(x.faixa).split('-').map(Number); return s.conviccao >= p[0] && s.conviccao < p[1]; });
    var expo = rg.risco_aberto_max_rs ? { nt: rg.risco_aberto_rs + perda, tt: rg.risco_aberto_max_rs } : null;
    if (expo) expo.estoura = expo.nt > expo.tt;
    return { c: c, liq: liq, liqAntes: la, sdEf: sdEf, perdaBruta: perdaBruta, perda: perda, perdaPct: perdaPct, margemInteira: perdaBruta >= v,
      nocional: v * l, expo: expo, nOrd: (e.ordens || []).length, wr: wr || null, trava: !!rg.trava_dia, levMax: levMax(c.sd) };
  }
  A.ticket = { calc: calc, previa: previa, levMax: levMax, liqAntes: liqAntes };

  /* ================= alvos: quanto cada TP tira da posição =================
     A conta é a do fechamento (`simulador._pnl`): movimento até o alvo sobre o pedaço que sai nele, menos a
     taxa de entrada (a gravada NA POSIÇÃO, que pode ser maker) e a de saída. Funding fica de fora: depende de
     quanto tempo a posição ainda dura. O tamanho do pedaço, na ordem em que é confiável: a quantidade da ordem
     que está na corretora (`qty`, já no lote dela); senão a fração do tamanho ORIGINAL, e o último alvo leva o
     que sobrou, salvo no plano de resto livre. Alvo já feito mostra o P&L LANÇADO no diário; a conta só
     responde por ele se o trade já saiu dos 30 do /estado. Devolve null quando a posição não tem plano. */
  function contaPos(p, e) {
    var plano = null; try { plano = p && p.tps ? JSON.parse(p.tps) : null; } catch (x) { plano = null; }
    var ent = +(p || {}).entrada, lev = +(p || {}).alavancagem;
    if (!(ent > 0) || !(lev > 0)) return null;
    e = e || A.estado || {};
    var tS = parseFloat((e.config || {}).taxa_por_lado); if (!isFinite(tS)) tS = 0.0005;
    var tE = p.taxa_entrada != null ? +p.taxa_entrada : tS, d = p.direcao === 'LONG' ? 1 : -1;
    return {
      plano: plano || {}, ent: ent, d: d, aberta: +p.qty || +p.valor_reais * lev / ent,
      q0: +p.qty_inicial || (+(plano || {}).valor_inicial || +p.valor_reais) * lev / ent,
      lucro: function (q, px) { return q * ent * (d * (px / ent - 1) - tE - tS); }
    };
  }
  A.alvos = function (p, e) {
    var k = contaPos(p, e), nv = (k && k.plano.niveis) || []; if (!nv.length) return null;
    e = e || A.estado || {};
    var plano = k.plano, q0 = k.q0, livre = k.aberta, lucro = k.lucro;
    var itens = nv.map(function (t, i) {
      var o = { n: i + 1, preco: +t.preco, r: +t.r, fonte: t.fonte || '', feito: !!t.feito, pulado: !!t.pulado, pct: (+t.frac || 0) * 100, lucro: null };
      if (o.pulado) return o;
      if (o.feito) {
        var tr = (e.trades || []).filter(function (x) { return x.ativo === p.ativo && x.aberto_em === p.aberto_em && x.motivo_saida === 'tp' + o.n; });
        o.lucro = tr.length ? tr.reduce(function (a, x) { return a + (+x.pnl_reais || 0); }, 0) : lucro((+t.frac || 0) * q0, +t.fill || o.preco);
        return o;
      }
      var q = +t.qty > 0 ? +t.qty : i === nv.length - 1 && !plano.resto_livre ? livre : (+t.frac || 0) * q0;
      q = Math.max(0, Math.min(q, livre)); livre -= q;
      o.pct = q0 ? q / q0 * 100 : 0; o.lucro = lucro(q, o.preco);
      return o;
    });
    return { itens: itens, total: itens.reduce(function (a, o) { return a + (o.lucro || 0); }, 0), semAlvo: q0 && livre / q0 > 0.01 ? livre / q0 * 100 : 0 };
  };
  /* A linha dos alvos nos cartões e tabelas das duas casas (estilo .alvos no index.html e no m.html). */
  A.alvosHtml = function (p, e) {
    var al = A.alvos(p, e); if (!al) return '';
    return '<div class="alvos">' + al.itens.map(function (o) {
      return '<span' + (o.feito ? ' class="ok"' : '') + '>TP' + o.n + ' ' + F.px(o.preco) + ' ' + (o.pulado ? '<i>sem ordem</i>' : '<b class="' + F.cls(o.lucro) + '">' + F.money(o.lucro) + '</b>' + (o.feito ? ' <i>feito</i>' : '')) + '</span>';
    }).join('') + '<span class="tot">' + (al.semAlvo ? 'alvos somam' : 'se bater todos') + ' <b class="' + F.cls(al.total) + '">' + F.money(al.total) + '</b>' + (al.semAlvo ? ' <i>+ ' + F.f0(al.semAlvo) + '% sem alvo</i>' : '') + '</span></div>';
  };

  /* ================= a posição desenhada no gráfico, como a ferramenta de posição do TradingView =================
     `A.caixa` é a parte sem tela: que preços entram e o que cada etiqueta diz. O dinheiro do stop é o da parte que
     ainda está aberta, pela conta do fechamento. Alvo já feito ou sem ordem própria não vira linha: não há mais
     nada naquele preço. O risco/retorno é do plano inteiro contra o stop ORIGINAL, e some no plano com resto livre
     (a parte sem alvo não tem retorno para dividir). */
  A.caixa = function (p, e) {
    var k = contaPos(p, e); if (!k) return null;
    var al = A.alvos(p, e), stop = +p.stop || null, dist = function (px) { return F.f1(Math.abs(px / k.ent - 1) * 100) + '%'; };
    var tps = (al ? al.itens : []).filter(function (o) { return !o.feito && !o.pulado; });
    var sAb = +p.stop_abertura || stop, perda = sAb ? -k.lucro(k.q0, sAb) : 0, rr = al && !al.semAlvo && perda > 0 ? al.total / perda : null;
    var nStop = stop ? k.lucro(k.aberta, stop) : null, ganho = !!stop && k.d * (stop - k.ent) > 0;
    var itens = [{ tipo: 'entrada', preco: k.ent, cor: +p.pnl >= 0 ? 'pos' : 'neg', curto: [p.direcao + ' ' + F.money(p.pnl)],
      longo: [p.direcao + ' ' + F.f0(p.alavancagem) + 'x · ' + F.money(p.pnl)].concat(rr ? ['risco/retorno ' + F.f1(rr)] : []) }];
    if (stop) itens.push({ tipo: 'stop', preco: stop, cor: nStop >= 0 ? 'pos' : 'neg', valor: nStop, curto: ['Stop ' + F.money(nStop)], longo: ['Stop ' + F.money(nStop) + ' · ' + dist(stop)] });
    tps.forEach(function (o) { itens.push({ tipo: 'tp', preco: o.preco, cor: 'pos', valor: o.lucro, curto: ['TP' + o.n + ' ' + F.money(o.lucro)], longo: ['TP' + o.n + ' ' + F.money(o.lucro) + ' · ' + dist(o.preco)] }); });
    var px = itens.map(function (i) { return i.preco; });
    return { direcao: p.direcao, entrada: k.ent, stop: stop, stopNoLucro: ganho, rr: rr, fim: tps.length ? Math[k.d > 0 ? 'max' : 'min'].apply(null, tps.map(function (o) { return o.preco; })) : null,
      aberto: p.aberto_em, itens: itens, min: Math.min.apply(null, px), max: Math.max.apply(null, px) };
  };

  /* Uma por série de velas. `set(posicoes, velas, e)` a cada retrato (posição vazia limpa tudo) e `encaixa()` no
     lugar do fitContent().
     A ESCALA é metade do serviço: a biblioteca ajusta o eixo só pelas velas, então stop e TP fora da faixa delas
     existiam como linha e ninguém os via. `autoscaleInfo` põe a posição inteira na conta do eixo (arrastar o eixo
     na mão continua valendo). A folga à direita é onde as etiquetas moram, para não cobrir as velas. */
  A.posNoGrafico = function (chart, serie) {
    var caixas = [], velas = [], plines = [], folga = false, pede = function () {};
    var ts = function () { return chart.timeScale(); };
    function xVela(i) { var v = velas[i], x = v ? ts().timeToCoordinate(v.time) : null; return x == null ? null : x; }
    function iEntrada(c) {                                   /* a vela em que a posição abriu; -1 = antes da primeira da tela */
      var d = A.ts(c.aberto), t = d ? d.getTime() / 1000 : 0, i = velas.length - 1;
      while (i >= 0 && velas[i].time > t) i--;
      return i;
    }
    function cada(fn) {
      return function (alvo) {
        alvo.useMediaCoordinateSpace(function (s) {
          caixas.forEach(function (c) {
            var i = iEntrada(c), x0 = i < 0 ? 0 : xVela(i); if (x0 == null || x0 > s.mediaSize.width) return;
            s.context.save(); fn(s.context, c, Math.max(0, x0), s.mediaSize.width, s.mediaSize.height); s.context.restore();
          });
        });
      };
    }
    var zonas = cada(function (g, c, x0, W) {
      var faixa = function (a, b, cor) { var ya = serie.priceToCoordinate(a), yb = serie.priceToCoordinate(b); if (ya == null || yb == null) return; g.fillStyle = cor; g.fillRect(x0, Math.min(ya, yb), W - x0, Math.abs(ya - yb)); };
      if (c.fim != null) faixa(c.entrada, c.fim, A.rgba('pos', .14));
      if (c.stop != null) faixa(c.entrada, c.stop, A.rgba(c.stopNoLucro ? 'pos' : 'neg', c.stopNoLucro ? .16 : .18));
    });
    var etiquetas = cada(function (g, c, x0, W, H) {
      var largo = W >= 480, fs = largo ? 11 : 10, lh = fs + 4, xu = xVela(velas.length - 1), esq = xu != null && xu < W ? Math.max(x0, xu) : x0;
      g.font = '600 ' + fs + 'px "Fira Code", monospace'; g.textAlign = 'center'; g.textBaseline = 'middle';
      var l = c.itens.map(function (o) {
        var tx = largo ? o.longo : o.curto, w = Math.max.apply(null, tx.map(function (t) { return g.measureText(t).width; })) + 14, h = tx.length * lh + 4;
        return { tx: tx, w: w, h: h, cor: o.cor, y: serie.priceToCoordinate(o.preco) };
      }).filter(function (o) { return o.y != null && o.y > -4 && o.y < H + 4; }).sort(function (a, b) { return a.y - b.y; });
      /* preços colados: uma etiqueta empurra a outra em vez de cobrir */
      l.forEach(function (o, i) { var min = i ? l[i - 1].y + l[i - 1].h / 2 + 2 : 2; o.y = Math.max(o.y, min + o.h / 2); });
      for (var i = l.length - 1, teto = H - 2; i >= 0; i--) { l[i].y = Math.min(l[i].y, teto - l[i].h / 2); teto = l[i].y - l[i].h / 2 - 2; }
      l.forEach(function (o) {
        var cx = Math.max(o.w / 2 + 4, Math.min((esq + W) / 2, W - o.w / 2 - 4)), x = cx - o.w / 2, y = o.y - o.h / 2, r = 4;
        g.fillStyle = A.cor(o.cor); g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + o.w, y, x + o.w, y + o.h, r); g.arcTo(x + o.w, y + o.h, x, y + o.h, r); g.arcTo(x, y + o.h, x, y, r); g.arcTo(x, y, x + o.w, y, r); g.closePath(); g.fill();
        g.fillStyle = A.cor('bg'); o.tx.forEach(function (t, k) { g.fillText(t, cx, y + 2 + lh * (k + .5) + .5); });
      });
    });
    /* folga à direita, em velas, do tamanho de uma etiqueta. A largura vem da opção do gráfico (menos o eixo): a do
       timeScale ainda é 0 antes do primeiro desenho */
    function abreFolga() {
      var W = Math.max(200, chart.options().width - 62), px = W < 480 ? 112 : 200;
      folga = caixas.length > 0; ts().applyOptions({ rightOffset: folga ? Math.ceil(velas.length * px / (W - px)) : 0 });
    }
    var vista = function (z, desenha) { var r = { draw: desenha }; return { zOrder: function () { return z; }, renderer: function () { return r; } }; };
    var vistas = [vista('bottom', zonas), vista('top', etiquetas)];
    serie.attachPrimitive({
      attached: function (o) { pede = o.requestUpdate; }, detached: function () { pede = function () {}; },
      updateAllViews: function () {}, paneViews: function () { return vistas; },
      autoscaleInfo: function () {
        if (!caixas.length) return null;
        return { priceRange: { minValue: Math.min.apply(null, caixas.map(function (c) { return c.min; })), maxValue: Math.max.apply(null, caixas.map(function (c) { return c.max; })) } };
      }
    });
    return {
      set: function (posicoes, vs, e) {
        velas = vs || [];
        /* sem velas (trocando de par) não há onde desenhar, e a folga do gráfico anterior fica como está */
        caixas = velas.length ? (posicoes || []).map(function (p) { return A.caixa(p, e); }).filter(Boolean) : [];
        plines.forEach(function (l) { try { serie.removePriceLine(l); } catch (x) {} }); plines = [];
        caixas.forEach(function (c) { c.itens.forEach(function (o) {
          plines.push(serie.createPriceLine({ price: o.preco, color: A.cor(o.tipo === 'entrada' ? 'txt2' : o.tipo === 'stop' ? 'neg' : 'pos'), lineWidth: o.tipo === 'entrada' ? 2 : 1, lineStyle: o.tipo === 'entrada' ? 0 : 2, axisLabelVisible: true, title: '' }));
        }); });
        /* só quando a posição aparece ou some: aplicar a folga ROLA o gráfico, e a cada retrato isso arrancaria da
           mão de quem está olhando o passado */
        if (velas.length && caixas.length > 0 !== folga) abreFolga();
        pede();
      },
      /* no lugar do fitContent(), depois do `set`: refaz a folga para o tamanho de agora e encaixa as velas */
      encaixa: function () { abreFolga(); ts().fitContent(); }
    };
  };

  /* ================= tela da posição: o que ela diz, para as duas casas =================
     O celular a mostra numa tela (#pos/<id>) e o computador numa janela (casca.js, detalhePosicao). Cada linha é
     [rótulo, explicação, valor em HTML]; quem desenha a linha é a casa. Todo valor passa por F.* ou é texto fixo. */
  A.posicao = function (p, e) {
    e = e || A.estado || {}; var cfg = e.config || {}, al = A.alvos(p, e);
    var roe = p.valor_reais ? p.pnl / p.valor_reais * 100 : 0, rAgora = p.risco_abertura ? p.pnl / p.risco_abertura : null;
    var mov = A.stop0.origem(p);
    var dStop = p.preco_atual ? (p.stop - p.preco_atual) / p.preco_atual * 100 : 0;
    var taxaE = p.taxa_entrada != null ? (Math.abs(p.taxa_entrada - (parseFloat(cfg.taxa_maker) || -1)) < 1e-12 ? 'maker ' : 'taker ') + F.fix(p.taxa_entrada * 100, 3) + '%' : 'taker ' + F.fix((parseFloat(cfg.taxa_por_lado) || 0) * 100, 3) + '% (a mercado)';
    var din = function (v) { return '<b class="' + F.cls(v) + '">' + F.money(v) + '</b>'; };
    return {
      resumo: F.pct(roe, 1) + ' ROE' + (rAgora != null ? ' · ' + F.r(rAgora) : '') + ' · há ' + A.idade(p.aberto_em),
      dados: [
        ['Entrada', '', F.px(p.entrada)], ['Atual', '', F.px(p.preco_atual)],
        ['Stop', mov ? mov + ' · era ' + F.px(p.stop_abertura) : '', '<span class="neg">' + F.px(p.stop) + '</span> · ' + F.pct(dStop, 2)],
        ['Risco na abertura', 'até o stop original, com taxa', p.risco_abertura ? F.brl(p.risco_abertura) : '—'],
        ['Margem · nocional', '', F.brl(p.valor_reais) + ' · ' + F.brl(p.valor_reais * p.alavancagem)],
        ['Taxa de entrada', '', taxaE], ['Convicção na entrada', '', p.conviccao != null ? F.f0(p.conviccao) : '—'],
        ['Aberta em', '', A.ddmm(p.aberto_em) + ' ' + A.hhmm(p.aberto_em)]],
      alvos: al ? al.itens.map(function (o) {
        return ['TP' + o.n + ' · ' + F.px(o.preco), (o.pulado ? 'menor que um lote, sem ordem própria' : (o.feito ? 'vendeu ' : 'vende ') + F.f0(o.pct) + '%') + ' · ' + F.f1(o.r) + 'R' + (o.fonte === 'estrutura' ? ' · estrutura' : ''),
          o.pulado ? '—' : din(o.lucro) + (o.feito ? ' · feito' : '')];
      }).concat([[al.semAlvo ? 'Soma dos alvos' : 'Se bater todos', (al.semAlvo ? F.f0(al.semAlvo) + '% segue sem alvo, no trailing · ' : '') + 'já com taxa, sem funding', din(al.total)]]) : []
    };
  };

  /* status do sinal: o MESMO julgamento do clássico (statusEntrada), lógica intocada */
  A.statusEntrada = function (s, pa) {
    if (!pa) return { txt: 'aguardando preço ao vivo', cls: 'neutro' };
    var d = s.direcao === 'LONG' ? 1 : -1, favor = (pa - s.preco) / s.preco * 100 * d;
    var stopDist = Math.abs(s.preco - s.stop_sugerido) / s.preco * 100 || 1;
    var t = A.ts(s.ts), ageMin = t ? (Date.now() - t) / 60000 : 0;
    var tfMin = { '5m': 5, '15m': 15, '30m': 30, '1h': 60, '4h': 240, '1d': 1440 }[s.tf] || 15;
    if (favor <= -stopDist) return { txt: 'invalidado: já teria batido o stop', cls: 'short' };
    if (favor >= stopDist * 0.8) return { txt: 'já correu: movimento já aconteceu', cls: 'warn' };
    if (ageMin / tfMin >= 4) return { txt: 'expirou: sinal antigo, reavalie', cls: 'warn' };
    if (favor <= -stopDist * 0.4) return { txt: 'janela apertada: preço andou contra', cls: 'warn' };
    return { txt: 'ainda dá pra entrar', cls: 'long' };
  };

  /* sparkline SVG a partir de uma série (string; a linha da tabela é template) */
  A.spark = function (vals, cls) {
    var v = (vals || []).filter(function (x) { return typeof x === 'number' && isFinite(x); });
    if (v.length < 2) return '<span class="mute">—</span>';
    var w = 72, h = 22, lo = Math.min.apply(null, v), hi = Math.max.apply(null, v), sp = (hi - lo) || 1;
    var X = function (i) { return (i * (w - 4) / (v.length - 1) + 2).toFixed(1); }, Y = function (x) { return ((1 - (x - lo) / sp) * (h - 6) + 3).toFixed(1); };
    var d = v.map(function (x, i) { return (i ? 'L' : 'M') + X(i) + ' ' + Y(x); }).join(' ');
    var c = cls || (v[v.length - 1] > v[0] ? 'pos' : v[v.length - 1] < v[0] ? 'neg' : 'flat');
    return '<svg class="spark ' + c + '" viewBox="0 0 ' + w + ' ' + h + '" aria-hidden="true"><path d="' + d + '"/><circle cx="' + X(v.length - 1) + '" cy="' + Y(v[v.length - 1]) + '" r="2"/></svg>';
  };

  /* contador: conta na PRIMEIRA carga; nos polls seguintes só troca o texto com um flash curto */
  A.contar = function (el, valor, render) {
    if (!el) return;
    var ant = el._v;
    el._v = valor;
    if (ant === undefined && !A.RM && hasGsap()) {
      var o = { v: 0 }; gsap.to(o, { v: valor, duration: 1.4, ease: 'power3.out', onUpdate: function () { el.innerHTML = render(o.v); } });
      return;
    }
    el.innerHTML = render(valor);
    if (ant !== undefined && ant !== valor && !A.RM) { el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash'); }
  };

  /* ================= filtro do diário [TD-1]: a chave rápida =================
     O dono liga e desliga o `tendencia_filtro` à mão, olhando o mercado (pedido de 29/11): desligado, o
     Apollo abre também contra a tendência do diário; ligado, só a favor. É a MESMA chave do editor de
     config, gravada pelo mesmo POST /config (validado pelo catálogo, registrado na auditoria): o botão
     encurta o caminho, não cria rota nem regra. Mora aqui porque as duas casas têm o botão, e as duas
     precisam ler o estado e gravar igual.
     Religar volta sempre ao `d1`, o modo medido (T38, T70) e o de todas as contas; quem quiser o `d2`
     escolhe no editor do computador. Chave ausente no /estado (backend antigo) conta como desligado, que é
     como o autotrader a lê. */
  A.filtro = {
    modo: function (e) { var v = String(((e || A.estado || {}).config || {}).tendencia_filtro || 'off').toLowerCase(); return v === 'd1' || v === 'd2' ? v : 'off'; },
    ligado: function (e) { return A.filtro.modo(e) !== 'off'; },
    /* os candidatos que o filtro segurou no último ciclo do auto (`contra_tendencia` do autotrader) */
    barrados: function (e) { var l = ((e || A.estado || {}).auto || {}).contra_tendencia; return Array.isArray(l) ? l : []; },
    gravar: function (liga) { return A.api('/config', { tendencia_filtro: liga ? 'd1' : 'off' }); }
  };

  /* ================= [G6] motivo da ação manual ================= */
  /* Opcional, ao lado da confirmação que já existe: nenhum clique a mais. Só aparece com `grava_acoes`
     ligado nesta conta (servidor antigo não manda a chave). Vai na query (`?motivo=`), que o backend
     antigo ignora. Os códigos são os de `acoes.MOTIVOS` (um teste compara). */
  A.motivo = {
    nomes: {
      realizar_lucro: 'Garantir o lucro', cortar_perda: 'Cortar a perda', proteger: 'Proteger o que já andou',
      mercado_virou: 'O mercado virou', concordo_sinal: 'Concordo com o sinal', discordo_sinal: 'Não concordo com o sinal',
      reduzir_risco: 'Reduzir o risco', liberar_vaga: 'Liberar vaga ou margem', parar: 'Vou parar por agora',
      ajuste_teste: 'Ajuste ou teste', outro: 'Outro'
    },
    por: {
      abrir: ['concordo_sinal', 'mercado_virou', 'ajuste_teste', 'outro'],
      fechar: ['realizar_lucro', 'cortar_perda', 'proteger', 'mercado_virou', 'reduzir_risco', 'liberar_vaga', 'parar', 'ajuste_teste', 'outro'],
      stop_entrada: ['proteger', 'mercado_virou', 'parar', 'ajuste_teste', 'outro'],
      panico: ['mercado_virou', 'reduzir_risco', 'parar', 'ajuste_teste', 'outro'],
      reset: ['ajuste_teste', 'outro'],
      ligar_auto: ['mercado_virou', 'ajuste_teste', 'outro']
    },
    /* um campo por diálogo. `liga` guarda a escolha, porque o diálogo esvazia a caixa antes de responder;
       `rota` devolve o caminho sem nada quando ninguém escolheu */
    campo: function (acao) {
      var v = '', on = String(((A.estado || {}).config || {}).grava_acoes) === '1';
      return {
        html: on ? '<label class="fld">Motivo (opcional)<select class="inp" data-motivo><option value="">sem motivo</option>' +
          A.motivo.por[acao].map(function (k) { return '<option value="' + k + '">' + A.motivo.nomes[k] + '</option>'; }).join('') + '</select></label>' : '',
        liga: function (box) { var s = box.querySelector('[data-motivo]'); if (s) s.addEventListener('change', function () { v = s.value; }); },
        rota: function (caminho) { return v ? caminho + '?motivo=' + encodeURIComponent(v) : caminho; }
      };
    }
  };

  /* ================= [TP-5] stop no 0x0, a mão ================= */
  /* O dono leva o stop de UMA posição para a entrada, sem esperar o TP1. Só aperta: o backend recusa se
     o preço não está no lucro, e não mexe se o stop já passou da entrada. A regra, o texto e a gravação
     moram aqui porque as duas casas têm o botão; cada uma confirma do seu jeito (diálogo, arraste). */
  A.stop0 = {
    /* na entrada ou além dela. A folga de 5% do risco cobre o arredondamento do passo de preço da corretora */
    feito: function (p) {
      var d = p.direcao === 'LONG' ? 1 : -1, r = p.stop_abertura != null ? Math.abs(p.entrada - p.stop_abertura) : 0;
      return !!p.stop && (p.entrada - p.stop) * d <= (r * 0.05 || p.entrada * 0.0005);
    },
    /* quanto o preço pode voltar, em %, até bater no stop novo. Negativa ou zero: não está no lucro */
    folga: function (p) { return p.preco_atual ? (p.preco_atual - p.entrada) / p.preco_atual * 100 * (p.direcao === 'LONG' ? 1 : -1) : 0; },
    /* '' quando não há o que apertar; apagado, com o motivo, quando a posição não está no lucro. `cls` é para a
       tabela do Painel, onde ele vai embaixo do número do stop: um segundo botão ao lado do Fechar cobria colunas */
    botao: function (p, cls) {
      if (A.stop0.feito(p)) return '';
      var ok = A.stop0.folga(p) > 0;
      return '<button type="button" class="' + (cls || 'btn ghost sm') + '" data-stop0="' + A.esc(p.id) + '"' + (ok ? '' : ' disabled title="Só com a posição no lucro: agora o stop na entrada fecharia na hora"') + '>Stop no 0x0</button>';
    },
    /* como o stop chegou onde está, para as telas que mostram o stop ao lado do preço */
    origem: function (p) {
      if (p.stop_abertura == null || Math.abs(p.stop - p.stop_abertura) <= 1e-12) return '';
      return A.stop0.feito(p) && Math.abs(p.stop - p.entrada) <= Math.abs(p.entrada - p.stop_abertura) * 0.05 ? 'no 0x0' : 'movido pelo trailing';
    },
    corpo: function (p, e) {
      var cfg = (e || A.estado || {}).config || {}, f = A.stop0.folga(p), nota = function (t) { return '<p class="note">' + t + '</p>'; };
      return '<div class="diff"><div><span>Stop</span><span>' + F.px(p.stop) + ' → <b>' + F.px(p.entrada) + '</b></span></div>' +
        '<div><span>Preço agora</span><span>' + F.px(p.preco_atual) + '</span></div>' +
        '<div><span>Folga até o stop novo</span><b class="' + (f < 1 ? 'warn' : '') + '">' + F.f2(f) + '%</b></div></div>' +
        (f < 1 ? nota('<b class="warn">A folga é curta:</b> uma oscilação comum já tira você da posição.') : '') +
        nota('Se o preço voltar à entrada, a posição fecha perto do zero, menos a taxa. Os alvos continuam. Não dá para afrouxar o stop depois.') +
        (String(cfg.auto_trade) === '1' ? nota('O risco dela sai do teto, então o Apollo <b>pode abrir outra posição</b> no lugar.') : '') +
        (A.modo() === 'binance' ? nota('<b class="neg">Conta real:</b> o bot troca a ordem de stop na Binance.') : '');
    },
    /* true = o stop está na entrada. Recusa e erro viram aviso na tela e devolvem false */
    gravar: async function (p, m) {
      try {
        var rota = '/stop-entrada', r = await A.api(m ? m.rota(rota) : rota, { id: p.id });
        if (r.ok === false) { A.toast(r.erro, 'neg'); return false; }
        A.toast(F.par(p.ativo) + (r.mudou ? ': stop no 0x0, em ' : ': o stop já estava em ') + F.px(r.stop)); A.carregar(); return true;
      } catch (err) { A.toast(err.status === 404 ? 'O servidor desta conta ainda não tem o stop no 0x0: falta atualizar' : 'Erro: ' + A.erroTxt(err), 'neg'); return false; }
    }
  };

  /* ================= [TP-6] 0x0 automático no caminho até o TP1: a chave rápida ================= */
  /* Ligado, o bot leva o stop para a entrada quando o preço já andou a fração gravada (80% de fábrica) do
     caminho até o TP1. É a MESMA chave do editor, pelo mesmo POST /config. Servidor sem a regra não manda a
     chave no /estado: ali o botão fica apagado e diz por quê, em vez de gravar no vazio. */
  A.zero = {
    cfg: function (e) { return (e || A.estado || {}).config || {}; },
    tem: function (e) { return A.zero.cfg(e).tp_zero_caminho != null; },
    ligado: function (e) { return String(A.zero.cfg(e).tp_zero_caminho) === '1'; },
    pct: function (e) { return F.f0((parseFloat(A.zero.cfg(e).tp_zero_caminho_frac) || 0.8) * 100) + '%'; },
    /* a regra lê o TP1 do plano: com os alvos desligados ela não tem o que medir */
    semAlvo: function (e) { return String(A.zero.cfg(e).tp_ativo) !== '1'; },
    texto: function (e) {
      if (!A.zero.tem(e)) return 'falta atualizar o servidor desta conta';
      if (!A.zero.ligado(e)) return 'desligado · 0x0 só ' + (String(A.zero.cfg(e).tp_stop_entrada) === '1' ? 'depois do TP1' : 'pela sua mão');
      return 'ligado · ' + (A.zero.semAlvo(e) ? 'sem efeito: os alvos (TP) estão desligados' : 'a ' + A.zero.pct(e) + ' do caminho até o TP1');
    },
    /* as posições em que a regra age já no próximo ciclo, para o dono saber antes de ligar */
    agora: function (e) {
      var fr = parseFloat(A.zero.cfg(e).tp_zero_caminho_frac) || 0.8;
      return ((e || A.estado || {}).posicoes || []).filter(function (p) {
        var n = null; try { n = p.tps ? JSON.parse(p.tps).niveis : null; } catch (x) {}
        var d = p.direcao === 'LONG' ? 1 : -1, t = n && n[0] ? (n[0].preco - p.entrada) * d : 0;
        return t > 0 && !A.stop0.feito(p) && (p.preco_atual - p.entrada) * d >= fr * t;
      });
    },
    corpo: function (e) {
      var nota = function (t) { return '<p class="note">' + t + '</p>'; }, l = A.zero.agora(e);
      return nota('Quando o preço andar <b>' + A.zero.pct(e) + ' do caminho</b> entre a entrada e o TP1, o bot leva o stop para a entrada. Se voltar dali, a posição sai perto do zero, menos a taxa.') +
        nota('É um seguro, não um ganho: no histórico custa um pouco por trade, porque às vezes tira você antes de o preço voltar a andar.') +
        (A.zero.semAlvo(e) ? nota('<b class="warn">Os alvos (TP) estão desligados nesta conta:</b> sem TP1 a regra não faz nada.') : '') +
        (l.length ? nota('<b class="warn">Já passaram do ponto:</b> ' + A.esc(l.map(function (p) { return F.par(p.ativo); }).join(', ')) + '. O stop delas vai à entrada no próximo ciclo, e não volta.') : '') +
        (String(A.zero.cfg(e).auto_trade) === '1' ? nota('O risco dessas posições sai do teto, então o Apollo <b>pode abrir outra</b> no lugar.') : '') +
        (A.modo() === 'binance' ? nota('<b class="neg">Conta real:</b> o bot troca a ordem de stop na Binance. Com o servidor desligado a regra não age.') : '');
    },
    /* true = gravou. O aviso sai daqui, igual nas duas casas */
    gravar: async function (liga) {
      try {
        await A.api('/config', { tp_zero_caminho: liga ? '1' : '0' });
        A.toast(liga ? '0x0 automático ligado: a ' + A.zero.pct() + ' do caminho até o TP1' : '0x0 automático desligado: o stop que já subiu fica onde está'); await A.carregar(); return true;
      } catch (err) { A.toast('Recusado: ' + A.erroTxt(err), 'neg'); return false; }
    }
  };

  /* ================= pânico na conta em corretora ================= */
  /* [LIVE-6] O que o pânico NÃO resolveu, item por item. No papel só uma posição pode falhar ao fechar;
     na conta em corretora a falha pode ser uma posição, uma ordem que não cancelou ou a varredura da
     conta, cada uma com o erro que a Binance devolveu. "N posições não fecharam" com só o primeiro erro
     escondia o resto, e a frase "as ordens foram canceladas" podia ser falsa. */
  A.panicoFalhas = function (fl) {
    return '<p><b class="neg">' + fl.length + (fl.length === 1 ? ' item ficou sem resolver na corretora' : ' itens ficaram sem resolver na corretora') + '</b>:</p>' +
      fl.map(function (f) { return '<p class="mono" style="font-size:12px;margin:4px 0"><b>' + A.esc(f.ativo ? F.par(f.ativo) : 'a conta') + '</b>' + (f.erro ? ' · ' + A.esc(f.erro) : '') + '</p>'; }).join('') +
      '<p>O Apollo está desligado. Aperte o pânico de novo e confira na Binance: posição ou ordem que sobrou lá continua valendo.</p>';
  };
  /* posição que a varredura fechou na corretora e o livro não conhecia: entra no aviso do pânico */
  A.panicoVarridas = function (r) { var n = (r.varridas || []).length; return n ? ' · ' + n + (n === 1 ? ' fechada fora do livro' : ' fechadas fora do livro') : ''; };
})();
