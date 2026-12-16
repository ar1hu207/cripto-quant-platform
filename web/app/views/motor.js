/* Apollux · view Motor (#motor): a árvore de decisão do bot AO VIVO, em 3D.

   A árvore (app/motor/arvore.js) diz o que cada peça faz: a conta, os pesos, os parâmetros. Por cima
   dela, um pedido só: GET /motor (na abertura, no botão "atualizar" e a cada 30 s com a aba aberta).
   Dele saem:
   - os PARÂMETROS da conta, no lugar do padrão do código (o padrão aparece ao lado quando difere);
   - os SINAIS REAIS da janela: cada um é um ponto que faz o caminho que o sinal fez e para no nó
     onde parou (barrado no fluxo, abaixo do corte do bot, ordem que expirou, saída por stop...);
   - o ESTADO de cada peça: halo verde (funciona), amarelo (gargalo), vermelho (parado), cinza (sem
     medição). Portão que descarta sem gravar (convicção, ADX, fatores, repetido) é cinza: a tela diz
     "sem medição" em vez de mostrar zero.
   É LEITURA: nenhuma ordem lê esta tela. Texto do backend entra no HTML só por A.esc; número por F.*. */
(function () {
  'use strict';
  var A = window.APX, F = A.fmt;
  var css = '<style>' +
  '.v-motor{display:grid;gap:18px;min-width:0}' +
  '.v-motor .top{display:flex;gap:8px;align-items:center;margin-left:auto;flex-wrap:wrap}' +
  '.v-motor .seg{display:inline-flex;border:1px solid var(--line2);border-radius:999px;overflow:hidden}' +
  '.v-motor .seg button{font:inherit;font-size:12px;padding:5px 10px;background:transparent;color:var(--txt2);border:0;cursor:pointer}' +
  '.v-motor .seg button.on{background:var(--panel2);color:var(--txt)}' +
  '.v-motor .fases{display:flex;flex-wrap:wrap;gap:6px;margin:4px 0 12px}' +
  '.v-motor .fases button{font:inherit;font-size:12px;padding:5px 11px;border:1px solid var(--line2);border-radius:999px;background:var(--panel2);color:var(--txt2);cursor:pointer}' +
  '.v-motor .fases button.on{color:var(--txt);border-color:rgba(var(--accent-rgb),var(--glow))}' +
  '.v-motor .fases b{font-family:var(--f-mono);font-weight:600;margin-right:6px;color:var(--mute)}' +
  '.v-motor .stage{position:relative;height:calc(100vh - 250px);min-height:560px;border-radius:12px;overflow:hidden;border:1px solid var(--line)}' +
  '.v-motor .stage canvas{position:absolute;inset:0;width:100%;height:100%;display:block}' +
  '.v-motor .side{position:absolute;top:0;right:0;bottom:0;width:380px;overflow:auto;padding:16px 18px 22px;background:rgba(var(--panel-rgb),.92);border-left:1px solid var(--line);display:grid;gap:14px;align-content:start}' +
  '@media (max-width:1180px){.v-motor .stage{height:auto;min-height:0;overflow:visible;border:0;border-radius:0}.v-motor .stage canvas{position:relative;height:62vh;min-height:420px;border:1px solid var(--line);border-radius:12px}.v-motor .side{position:static;width:auto;border-left:0;border-top:1px solid var(--line);margin-top:12px;border-radius:12px;background:var(--panel2)}}' +
  '.v-motor .stage.sem-painel .side{display:none}' +
  '.v-motor .eyb{font-family:var(--f-mono);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--mute)}' +
  '.v-motor .tt{font-family:var(--f-display);font-size:20px;line-height:1.15;color:var(--txt);margin-top:2px}' +
  '.v-motor .rule{font-family:var(--f-mono);font-size:12px;color:var(--info);margin-top:4px}' +
  '.v-motor .txt{font-size:13px;color:var(--txt2);line-height:1.5}' +
  '.v-motor .blk{display:grid;gap:7px}' +
  '.v-motor .blk>h3{font-family:var(--f-mono);font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;color:var(--mute);font-weight:500;margin:0;border-top:1px solid var(--line);padding-top:10px}' +
  '.v-motor .kv{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 10px;font-size:12.5px;align-items:baseline}' +
  '.v-motor .kv .k{color:var(--txt2)} .v-motor .kv .v{font-family:var(--f-mono);text-align:right;color:var(--txt)}' +
  '.v-motor .kv small{grid-column:1/-1;font-family:var(--f-mono);font-size:10.5px;color:var(--mute);line-height:1.4;margin-top:-2px}' +
  '.v-motor .mod{font-family:var(--f-mono);font-size:11.5px;line-height:1.55;color:var(--txt);background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:9px 10px;white-space:pre-wrap;margin:0}' +
  '.v-motor .bar{display:grid;grid-template-columns:minmax(0,1fr) 56px;gap:3px 10px;font-size:12px;align-items:center}' +
  '.v-motor .bar .nm{color:var(--txt2)} .v-motor .bar .vl{font-family:var(--f-mono);text-align:right;color:var(--txt)}' +
  '.v-motor .bar .tr{grid-column:1/-1;height:4px;border-radius:2px;background:var(--line);position:relative;overflow:hidden;margin-bottom:3px}' +
  '.v-motor .bar .tr i{position:absolute;left:0;top:0;bottom:0;width:var(--w);border-radius:2px;background:var(--warn)}' +
  '.v-motor .bar .tr i.ml{background:var(--accent)} .v-motor .bar .tr i.ok{background:var(--pos)} .v-motor .bar .tr i.bad{background:var(--neg)}' +
  '.v-motor .pr{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:2px 10px;font-size:12.5px;padding:6px 0;border-bottom:1px solid var(--line)}' +
  '.v-motor .pr .v{font-family:var(--f-mono);color:var(--txt)} .v-motor .pr small{grid-column:1/-1;font-family:var(--f-mono);font-size:10.5px;color:var(--mute)}' +
  '.v-motor .pr .dif{color:var(--warn)}' +
  '.v-motor .sn{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:2px 10px;font-size:12px;padding:6px 8px;border-radius:8px;cursor:pointer;align-items:baseline}' +
  '.v-motor .sn:hover,.v-motor .sn.on{background:var(--panel2)}' +
  '.v-motor .sn .h{font-family:var(--f-mono);color:var(--mute);font-size:11px} .v-motor .sn .p{color:var(--txt)} .v-motor .sn .r{font-family:var(--f-mono);text-align:right}' +
  '.v-motor .sn small{grid-column:2/-1;color:var(--txt2);font-size:11.5px}' +
  '.v-motor .et{display:grid;grid-template-columns:minmax(0,1fr) 40px;gap:3px 10px;font-size:12.5px;align-items:center;cursor:pointer;padding:2px 0}' +
  '.v-motor .et .n{font-family:var(--f-mono);text-align:right}' +
  '.v-motor .et .tr{grid-column:1/-1;height:4px;border-radius:2px;background:var(--line);position:relative;overflow:hidden}' +
  '.v-motor .et .tr i{position:absolute;left:0;top:0;bottom:0;width:var(--w);border-radius:2px;background:var(--info)}' +
  '.v-motor .et .tr i.warn{background:var(--warn)} .v-motor .et .tr i.pos{background:var(--pos)} .v-motor .et .tr i.neg{background:var(--neg)}' +
  '.v-motor .leg{display:flex;flex-wrap:wrap;gap:14px;font-size:11.5px;color:var(--txt2);margin-top:10px}' +
  '.v-motor .leg i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:6px;vertical-align:-1px;border:2px solid var(--mute)}' +
  '.v-motor .leg i.pos{border-color:var(--pos)} .v-motor .leg i.warn{border-color:var(--warn)} .v-motor .leg i.neg{border-color:var(--neg)}' +
  '.v-motor .leg i.sig{background:var(--accent);border-color:var(--accent)} .v-motor .leg i.amb{width:4px;height:4px;background:var(--txt2);border:0}' +
  '.v-motor .vivo{border:1px solid var(--line2);border-radius:10px;padding:10px 12px;display:grid;gap:6px}' +
  '.v-motor .vivo.pos{border-color:rgba(var(--pos-rgb),.45)} .v-motor .vivo.warn{border-color:rgba(var(--warn-rgb),.5)} .v-motor .vivo.neg{border-color:rgba(var(--neg-rgb),.5)}' +
  '.v-motor .vivo .st{font-family:var(--f-mono);font-size:12px} .v-motor .vivo .st.pos{color:var(--pos)} .v-motor .vivo .st.warn{color:var(--warn)} .v-motor .vivo .st.neg{color:var(--neg)} .v-motor .vivo .st.mute{color:var(--mute)}' +
  '.v-motor .msg{font-size:12.5px;color:var(--mute)}' +
  '.v-motor .lnk{font:inherit;font-size:12px;color:var(--txt2);background:none;border:0;padding:0;cursor:pointer;text-decoration:underline}' +
  '</style>';

  var html = css + '<div class="v-motor">' +
    '<section class="card"><div class="card-head"><h2 class="h2">Como o bot decide, agora</h2><div class="top">' +
      '<span class="count mute" id="mo-upd">—</span>' +
      '<div class="seg" id="mo-jan" role="group" aria-label="Janela"><button type="button" data-h="6">6 h</button><button type="button" data-h="24" class="on">24 h</button><button type="button" data-h="72">3 d</button><button type="button" data-h="168">7 d</button></div>' +
      '<button type="button" class="btn ghost sm" id="mo-pain" aria-pressed="true">recolher painel</button><button type="button" class="btn ghost sm" id="mo-atu">atualizar</button></div></div>' +
      '<div class="fases" id="mo-fases"></div>' +
      '<div class="stage" id="mo-stage"><canvas id="mo-cv" aria-label="Árvore de decisão do bot em 3D: arraste para girar, role para aproximar, clique numa peça"></canvas><aside class="side" id="mo-side"><div class="skel"></div><div class="skel"></div></aside></div>' +
      '<div class="leg"><span><i class="sig"></i>sinal real da janela, parando onde parou</span><span><i class="amb"></i>fluxo de fundo, repartido pelo funil medido</span>' +
      '<span><i class="pos"></i>funciona</span><span><i class="warn"></i>gargalo</span><span><i class="neg"></i>parado ou atrapalhando</span><span><i></i>sem medição</span></div>' +
    '</section></div>';

  /* ---------------------------------------------------------------- vocabulário */
  var ETAPA = {
    fila: ['na fila', 'fila', 'info'], fluxo: ['barrado no fluxo', 'g_fluxo', 'warn'], cascata: ['barrado por cascata', 'dx_casc', 'warn'],
    outro_do_ativo: ['outro sinal da moeda entrou', 'a_rank', 'mute'], abaixo_do_bot: ['abaixo do corte do bot', 'a_cand', 'warn'],
    fluxo_nd: ['fluxo não verificado', 'a_cand', 'warn'], so_dx: ['conta só opera o DX-1', 'a_cand', 'mute'],
    nao_escolhido: ['expirou: veto não registrado', 'fila', 'warn'], ordem: ['ordem descansando', 'a_exec', 'info'],
    ordem_expirada: ['ordem expirou', 'a_exec', 'warn'], ordem_cancelada: ['ordem cancelada', 'a_exec', 'warn'],
    entrou: ['entrou', 'pos', 'pos'], posicao: ['posição aberta', 'pos', 'pos'], saiu: ['fechou', 'pos', 'pos']
  };
  var NOME_SAIDA = { s_stop: 'stop', s_trail: 'trailing', s_tp: 'alvo', s_liq: 'liquidação', s_sc: 'cascata SC-1' };
  function saidaNo(m) {
    m = String(m || '').toLowerCase();
    if (/^stop/.test(m)) return 's_stop';
    if (/trail/.test(m)) return 's_trail';
    if (/^tp|alvo/.test(m)) return 's_tp';
    if (/liquid/.test(m)) return 's_liq';
    if (/cascata|sc-?1/.test(m)) return 's_sc';
    return null;
  }
  function liga(v) { return v === true || v === 1 || /^(1|true|sim|on)$/i.test(String(v == null ? '' : v).trim()); }
  function num(v) { return v != null && v !== '' && isFinite(+v); }
  function pctC(v, d) { return num(v) ? F.fix(+v * 100, d == null ? 0 : d) + '%' : '—'; }

  /* Valor de config, no formato da tela. A chave diz a unidade (fração → %, _r → R, _s → s). */
  var FRAC = { risco_por_trade: 1, exposicao_max: 0, risco_aberto_max: 0, limite_perda_dia: 0, auto_max_valor_frac: 0, taxa_por_lado: 2, taxa_maker: 2, exec_maker_off: 2 };
  var BOOL = { exigir_fluxo: 1, reversao_ativa: 1, dx_ativo: 1, dx_exclusivo: 1, auto_trade: 1, tp_ativo: 1, tp_resto_livre: 1, tp_zero_caminho: 1, trailing_ativo: 1 };
  function valCfg(k, v, j) {
    if (k === 'n_ativos') return j && num(j.n_ativos) ? F.f0(j.n_ativos) : '—';
    if (v == null) return null;
    if (Object.prototype.hasOwnProperty.call(BOOL, k)) return liga(v) ? 'sim' : 'não';
    if (Object.prototype.hasOwnProperty.call(FRAC, k)) return pctC(v, FRAC[k]);
    if (/_r$/.test(k) && num(v)) return F.decBR(String(+v)) + 'R';
    if (/_s$/.test(k) && num(v)) return F.f0(+v) + ' s';
    if ((k === 'alavancagem_padrao' || k === 'auto_lev_max') && num(v)) return F.f0(+v) + '×';
    if ((k === 'auto_freshness_min' || k === 'auto_cooldown_min') && num(v)) return F.f0(+v) + ' min';
    return F.decBR(String(v));
  }

  /* A regra curta de cada nó, escrita com o valor DA CONTA. */
  var REGRA = {
    vela: function (c, j) { return (j && num(j.n_ativos) ? F.f0(j.n_ativos) + ' moedas' : 'moedas') + ' × ' + String(c.timeframes || '').split(',').join(' · ') + ', a cada 60 s'; },
    rev: function (c) { return liga(c.reversao_ativa) ? 'ligada · ADX ≤ ' + c.adx_max_rev : 'desligada (reversao_ativa = 0)'; },
    dx_lado: function (c) { return liga(c.dx_ativo) ? 'lado = o do diário' + (liga(c.dx_exclusivo) ? ' · só ele opera' : '') : 'desligado nesta conta'; },
    g_conv: function (c) { return 'convicção ≥ ' + c.min_conviccao; },
    g_adx: function (c) { return 'ADX ≥ ' + c.adx_min; },
    g_fat: function (c) { return '≥ ' + c.min_fatores + ' fatores'; },
    g_fluxo: function (c) { return liga(c.exigir_fluxo) ? 'agressor ≥ 50% do lado' : 'desligado (exigir_fluxo = 0)'; },
    m2: function (c) { return String(c.auto_nota_modo) === 'ordenar' ? '300 árvores → ordena a vaga' : '300 árvores · só anota'; },
    a_trava: function (c) { return 'perda do dia < ' + pctC(c.limite_perda_dia) + ' do equity'; },
    a_vaga: function (c) { return 'posições + ordens < ' + c.auto_max_posicoes; },
    a_cand: function (c) { return 'convicção ≥ ' + c.auto_conviccao_min + ' · ≤ ' + c.auto_freshness_min + ' min · moeda livre'; },
    a_rank: function (c) { return String(c.auto_nota_modo) === 'ordenar' ? 'maior nota do M2' : 'maior convicção'; },
    a_d1: function (c) { var m = String(c.tendencia_filtro || 'off'); return m === 'off' ? 'desligado (tendencia_filtro = off)' : 'o diário permite o lado? (' + m + ')'; },
    a_tam: function (c) { return 'perda no stop = banca × ' + pctC(c.risco_por_trade, 1); },
    a_teto: function (c) { return 'risco aberto ≤ ' + pctC(c.risco_aberto_max) + ' · margem ≤ ' + pctC(c.exposicao_max); },
    a_exec: function (c) { return c.exec_modo === 'post_only' ? 'post-only · validade ' + F.f0(+c.exec_ordem_ttl_s) + ' s' : 'a mercado'; },
    s_tp: function (c) { return liga(c.tp_ativo) ? 'zonas de pivô e Fibonacci, ' + c.tp_min_r + 'R a ' + c.tp_max_r + 'R' + (liga(c.tp_resto_livre) ? ' · só TP1' : '') : 'desligado (tp_ativo = 0)'; },
    s_trail: function (c) { return liga(c.trailing_ativo) ? 'arma em ' + c.trailing_arma_r + 'R, segue ' + c.trailing_dist_r + 'R atrás' : 'desligado'; },
    s_sc: function (c) { return String(c.sc_modo || 'off') === 'off' ? 'desligada (sc_modo = off)' : 'modo ' + c.sc_modo + ' · 0,5R contra em 15 min'; }
  };

  /* ---------------------------------------------------------------- estado da view */
  var S = null;
  function $(id) { return document.getElementById(id); }

  function carregaScript(src) {
    return new Promise(function (res) {
      var s = document.createElement('script'); s.src = src;
      s.onload = function () { res(true); }; s.onerror = function () { res(false); };
      document.head.appendChild(s);
    });
  }

  /* O caminho que o sinal fez, nó a nó, até onde parou. Em fila, o último ciclo do bot (o único
     registrado) diz se ele está sendo vetado agora e por quem. */
  function caminho(s, j) {
    var dx = s.tipo === 'exaustao', c = dx ? ['vela', 'dx_lado', 'dx_setup', 'dx_gat', 'dx_stop', 'dx_nota', 'dx_casc'] : ['vela', 'ind', 'tend', 'g_conv', 'g_adx', 'g_fat', 'g_fluxo'];
    if (s.etapa === 'fluxo') return c.concat('g_fluxo_x');
    if (s.etapa === 'cascata') return c.concat('dx_casc_x');
    c = c.concat(dx ? ['dx_40', 'fila'] : ['anota', 'g_rep', 'fila']);
    var bot = ['a_trava', 'a_vaga', 'a_cand'], au = j.auto || {}, ativo = s.ativo;
    switch (s.etapa) {
      case 'fila':
        if (!au.ativo) return c;
        if (/trava/.test(au.motivo || '')) return c.concat('a_trava', 'a_trava_x');
        if (/posi|margem/.test(au.motivo || '')) return c.concat('a_trava', 'a_vaga', 'a_vaga_x');
        if ((au.contra_tendencia || []).indexOf(ativo) >= 0) return c.concat(bot, 'a_rank', 'a_d1', 'a_d1_x');
        if ((au.rejeitados || []).some(function (r) { return r.ativo === ativo && /teto/.test(r.erro || ''); })) return c.concat(bot, 'a_rank', 'a_d1', 'a_tam', 'a_teto', 'a_teto_x');
        return c;
      case 'nao_escolhido': return c.concat('fila_x');
      case 'abaixo_do_bot': case 'fluxo_nd': case 'so_dx': return c.concat(bot, 'a_cand_x');
      case 'outro_do_ativo': return c.concat(bot, 'a_rank');
      case 'ordem': return c.concat(bot, 'a_rank', 'a_d1', 'a_tam', 'a_teto', 'a_exec');
      case 'ordem_expirada': case 'ordem_cancelada': return c.concat(bot, 'a_rank', 'a_d1', 'a_tam', 'a_teto', 'a_exec', 'a_exec_x');
      case 'entrou': case 'posicao': return c.concat(bot, 'a_rank', 'a_d1', 'a_tam', 'a_teto', 'a_exec', 'pos');
      case 'saiu': var sn = saidaNo(s.trade_motivo); return c.concat(bot, 'a_rank', 'a_d1', 'a_tam', 'a_teto', 'a_exec', 'pos').concat(sn ? [sn] : []);
      default: return c;
    }
  }
  function corSinal(s) {
    if (s.etapa === 'saiu') return num(s.trade_r) ? (s.trade_r > 0 ? 'pos' : 'neg') : 'accent';
    if (s.etapa === 'posicao' || s.etapa === 'entrou') return 'pos';
    if (s.etapa === 'fila' || s.etapa === 'ordem') return 'accent';
    return 'warn';
  }
  function rotulo(s) { return F.base(s.ativo) + ' ' + (s.tf || '') + ' · ' + F.f0(s.conviccao); }

  /* ---------------------------------------------------------------- estado de cada peça */
  function idadeS(ts) { var d = A.ts(ts); return d ? Math.max(0, (Date.now() - d) / 1000) : null; }
  function grupo(g) { g = g || {}; var a = +g.alvo || 0, s = +g.stop || 0, o = +g.aberto || 0; return { a: a, s: s, o: o, n: a + s + o, res: a + s }; }
  /* O portão que barra: separa? Compara a taxa de STOP de quem ele barrou com a de quem passou
     (o mesmo 1R simétrico de 24 h). Barrado batendo mais stop = o portão acerta. */
  function juizPortao(d) {
    var p = grupo(d && d.passou), b = grupo(d && d.barrado);
    if (p.res < 20 || b.res < 20) return { nivel: 'mute', txt: 'amostra pequena (' + F.f0(b.res) + ' barrados resolvidos)', p: p, b: b };
    var sp = p.s / p.res * 100, sb = b.s / b.res * 100, dlt = sb - sp;
    if (dlt >= 5) return { nivel: 'pos', txt: 'barrado bate stop ' + F.f0(sb) + '% × ' + F.f0(sp) + '% de quem passa', p: p, b: b };
    if (dlt <= -5) return { nivel: 'neg', rotulo: 'atrapalha', txt: 'barra quem ganharia: stop ' + F.f0(sb) + '% × ' + F.f0(sp) + '%', p: p, b: b };
    return { nivel: 'warn', txt: 'barra sem separar: stop ' + F.f0(sb) + '% × ' + F.f0(sp) + '%', p: p, b: b };
  }
  function contaEtapas(j) { var o = {}; (j.recentes || []).forEach(function (s) { o[s.etapa] = (o[s.etapa] || 0) + 1; }); return o; }
  function somaFunil(f) { var n = 0; Object.keys(f || {}).forEach(function (k) { n += +f[k] || 0; }); return n; }

  function estados(j) {
    var c = j.config || {}, E = {}, sd = j.saude || {}, sc = sd.scan || {}, ag = j.agora || {}, au = j.auto || {};
    var fu = j.funil || {}, ft = fu.tendencia || {}, fx = fu.exaustao || {}, et = contaEtapas(j), jan = j.janela_h + ' h';
    var dxOn = liga(c.dx_ativo), soDx = dxOn && liga(c.dx_exclusivo);
    var idade = idadeS(sc.ts);
    E.vela = !sd.worker_on ? { nivel: 'neg', badge: 'worker parado', txt: 'O laço do worker não está rodando.' }
      : idade == null ? { nivel: 'mute', badge: 'sem varredura ainda' }
      : idade > 180 ? { nivel: 'neg', badge: 'varredura há ' + F.f0(idade / 60) + ' min', txt: 'A última varredura é de mais de 3 min atrás: o scan travou ou o ciclo está lento.' }
      : sc.total > 0 && !sc.ok ? { nivel: 'neg', badge: 'cego: 0 de ' + F.f0(sc.total), txt: 'Nenhum gráfico respondeu na última varredura (rede ou corretora).' }
      : { nivel: sc.falhas ? 'warn' : 'pos', badge: F.f0(sc.ok) + ' de ' + F.f0(sc.total) + ' gráficos', txt: 'Última varredura há ' + F.f0(idade) + ' s' + (sc.falhas ? ', ' + F.f0(sc.falhas) + ' falharam' : '') + (sc.fluxo_indisponivel ? ', fluxo indisponível em ' + F.f0(sc.fluxo_indisponivel) : '') + '.' };
    var nT = somaFunil(ft), nX = somaFunil(fx);
    E.tend = { nivel: nT ? 'pos' : 'warn', badge: F.f0(nT) + ' sinais em ' + jan, off: soDx, txt: soDx ? 'Gera sinal, mas nesta conta só o DX-1 opera: a tendência expira na fila.' : null };
    E.rev = { off: !liga(c.reversao_ativa) };
    ['dx_lado', 'dx_setup', 'dx_gat', 'dx_stop', 'dx_nota', 'dx_casc', 'dx_40'].forEach(function (id) { E[id] = { off: !dxOn }; });
    if (dxOn) {
      E.dx_nota = { nivel: nX ? 'pos' : 'warn', badge: F.f0(nX) + ' gatilhos em ' + jan };
      var jc = juizPortao((j.desfecho || {}).exaustao);
      E.dx_casc = { nivel: jc.nivel, rotulo: jc.rotulo, badge: F.f0(fx.barrado_liq || 0) + ' barrados', txt: jc.txt, juiz: jc };
    }
    ['g_conv', 'g_adx', 'g_fat', 'g_rep'].forEach(function (id) { E[id] = { nivel: 'mute', badge: 'sem medição', txt: 'Descarta sem gravar: não há contagem de quantos este portão cortou.' }; });
    if (!liga(c.exigir_fluxo)) E.g_fluxo = { off: true };
    else {
      var jf = juizPortao((j.desfecho || {}).tendencia);
      E.g_fluxo = { nivel: jf.nivel, rotulo: jf.rotulo, badge: F.f0(ft.rejeitado_fluxo || 0) + ' de ' + F.f0(nT) + ' barrados', txt: jf.txt + ' (' + F.f0(j.dias) + ' dias).', juiz: jf };
    }
    E.m2 = { off: String(c.auto_nota_modo) !== 'ordenar' };
    var nNovo = (ft.novo || 0) + (fx.novo || 0), nExp = (ft.expirado || 0) + (fx.expirado || 0), nTot = nT + nX;
    E.fila = { nivel: nTot && nExp / nTot > 0.5 ? 'warn' : 'pos', badge: F.f0(nNovo) + ' na fila · ' + (nTot ? F.f0(nExp / nTot * 100) : '0') + '% expira',
      txt: F.f0(nExp) + ' de ' + F.f0(nTot) + ' sinais da janela expiraram sem ninguém pegar.' };
    if (!liga(c.auto_trade)) E.a_trava = { nivel: 'neg', badge: 'bot desligado', txt: 'auto_trade = 0: nada daqui para baixo roda. A fila só anda pela mão.' };
    else if (ag.trava_dia) E.a_trava = { nivel: 'neg', badge: 'trava disparada', txt: 'Perda do dia passou do limite: nada abre até a virada.' };
    else E.a_trava = { nivel: 'pos', badge: 'livre' };
    E.a_vaga = { nivel: ag.livres ? 'pos' : 'warn', badge: F.f0(ag.livres) + ' de ' + F.f0(ag.vagas) + ' vagas livres', txt: F.f0(ag.posicoes) + ' posições e ' + F.f0(ag.ordens) + ' ordens ocupando.' };
    var nCand = (et.abaixo_do_bot || 0) + (et.fluxo_nd || 0) + (et.so_dx || 0);
    E.a_cand = { nivel: nCand ? 'warn' : 'pos', badge: F.f0(nCand) + ' descartados', txt: F.f0(et.abaixo_do_bot || 0) + ' abaixo do corte do bot, ' + F.f0(et.fluxo_nd || 0) + ' com fluxo não verificado, ' + F.f0(et.so_dx || 0) + ' fora do DX-1 (últimos sinais da janela).' };
    var nD1 = (au.contra_tendencia || []).length;
    E.a_d1 = String(c.tendencia_filtro || 'off') === 'off' ? { off: true } : { nivel: nD1 ? 'warn' : 'pos', badge: nD1 ? 'vetou ' + F.f0(nD1) + ' no último ciclo' : 'nada vetado agora', txt: nD1 ? 'Contra o diário agora: ' + (au.contra_tendencia || []).map(F.base).join(', ') + '. Os vetos de ciclos anteriores não são gravados.' : null };
    var nTeto = (au.rejeitados || []).filter(function (r) { return /teto/.test(r.erro || ''); }).length;
    E.a_teto = { nivel: nTeto ? 'warn' : 'mute', badge: nTeto ? 'recusou ' + F.f0(nTeto) + ' no último ciclo' : 'sem medição', txt: 'Só o último ciclo do bot é guardado.' };
    if (au.caps_tamanho) E.a_tam = { nivel: 'warn', badge: 'capou ' + F.f0(au.caps_tamanho) + ' no último ciclo' };
    var nOx = (et.ordem_expirada || 0) + (et.ordem_cancelada || 0);
    E.a_exec = { nivel: nOx ? 'warn' : 'pos', badge: c.exec_modo === 'post_only' ? F.f0(ag.ordens) + ' ordens · ' + F.f0(nOx) + ' expiraram' : 'a mercado' };
    E.pos = { nivel: 'pos', badge: F.f0(ag.posicoes) + ' abertas' };
    var porNo = {};
    (j.saidas || []).forEach(function (g) { var no = saidaNo(g.motivo) || 'pos_outras'; var o = porNo[no] = porNo[no] || { n: 0, r: 0, nr: 0, pnl: 0 }; o.n += g.n; o.pnl += g.pnl; if (num(g.r_medio)) { o.r += g.r_medio * g.n; o.nr += g.n; } });
    ['s_stop', 's_trail', 's_tp', 's_liq', 's_sc'].forEach(function (id) {
      var o = porNo[id], off = (id === 's_tp' && !liga(c.tp_ativo)) || (id === 's_trail' && !liga(c.trailing_ativo)) || (id === 's_sc' && String(c.sc_modo || 'off') === 'off');
      if (!o) { E[id] = { off: off, nivel: off ? null : 'mute', badge: off ? null : 'nenhuma em ' + F.f0(j.dias) + ' d' }; return; }
      var rm = o.nr ? o.r / o.nr : null;
      var nv = id === 's_liq' ? 'neg' : id === 's_stop' ? (rm != null && rm < -1.2 ? 'warn' : 'pos') : rm == null ? 'mute' : rm > 0 ? 'pos' : 'warn';
      E[id] = { off: off, nivel: nv, badge: F.f0(o.n) + ' · ' + (rm == null ? '—' : F.r(rm)) + ' médio', saida: o,
        txt: id === 's_stop' && rm != null && rm < -1.2 ? 'O stop sai pior que −1R em média: escorregamento.' : null };
    });
    return E;
  }

  /* Pesos vivos dos ramos: a população de fundo reparte como o funil medido reparte. */
  function pesos(j) {
    var c = S.cena, cf = j.config || {}, fu = j.funil || {}, ft = fu.tendencia || {}, fx = fu.exaustao || {};
    var nT = somaFunil(ft), nX = somaFunil(fx), dxOn = liga(cf.dx_ativo);
    c.peso('vela', 'dx_lado', dxOn ? Math.max(0.12, nT + nX ? nX / (nT + nX) : 0.3) : 0);
    c.peso('vela', 'ind', dxOn && liga(cf.dx_exclusivo) ? 0.35 : 0.7);
    c.peso('ind', 'rev', liga(cf.reversao_ativa) ? 0.15 : 0);
    if (nT && liga(cf.exigir_fluxo)) { var rj = (ft.rejeitado_fluxo || 0) / nT; c.peso('g_fluxo', 'g_fluxo_x', rj); c.peso('g_fluxo', 'anota', 1 - rj); }
    else { c.peso('g_fluxo', 'g_fluxo_x', liga(cf.exigir_fluxo) ? 0.28 : 0); c.peso('g_fluxo', 'anota', 0.72); }
    if (nX) { var rb = (fx.barrado_liq || 0) / nX; c.peso('dx_casc', 'dx_casc_x', rb); c.peso('dx_casc', 'dx_40', 1 - rb); }
    var nTot = nT + nX, nExp = (ft.expirado || 0) + (fx.expirado || 0);
    if (nTot) { c.peso('fila', 'fila_x', nExp / nTot); c.peso('fila', 'a_trava', 1 - nExp / nTot); }
    c.peso('a_trava', 'a_trava_x', liga(cf.auto_trade) && !(j.agora || {}).trava_dia ? 0.05 : 1);
    var cont = {};
    (j.saidas || []).forEach(function (g) { var no = saidaNo(g.motivo); if (no) cont[no] = (cont[no] || 0) + g.n; });
    if (Object.keys(cont).length) ['s_stop', 's_trail', 's_tp', 's_liq', 's_sc'].forEach(function (id) { c.peso('pos', id, cont[id] || 0); });
  }

  /* A árvore escreve dinheiro como `¤`; aqui vira a moeda da conta (R$ no papel, US$ na corretora).
     O texto original fica guardado no nó: a moeda só é conhecida depois do primeiro /estado. */
  var TEXTOS = ['t', 'rule', 'faz', 'recebe', 'sim', 'nao', 'folha'];
  function trocaMoeda() {
    var m = F.moeda(), tr = function (x) { return typeof x === 'string' ? x.replace(/¤/g, m) : x; };
    S.D.nodes.forEach(function (n) {
      if (!n._orig) {
        n._orig = {};
        TEXTOS.forEach(function (k) { n._orig[k] = n[k]; });
        n._orig.modelo = n.modelo && n.modelo.slice();
        n._orig.params = n.params && n.params.map(function (p) { return p.slice(0, 3); });
      }
      TEXTOS.forEach(function (k) { if (k !== 'rule' || !REGRA[n.id]) n[k] = tr(n._orig[k]); });
      if (n._orig.modelo) n.modelo = n._orig.modelo.map(tr);
      if (n._orig.params) n.params.forEach(function (p, i) { p[0] = tr(n._orig.params[i][0]); p[1] = tr(n._orig.params[i][1]); });
    });
  }

  /* Regras e parâmetros dos nós com o valor da conta. */
  function aplicaConfig(j) {
    var c = j.config || {};
    trocaMoeda();
    S.D.nodes.forEach(function (n) {
      if (REGRA[n.id]) { try { n.rule = REGRA[n.id](c, j); } catch (e) {} }
      (n.params || []).forEach(function (p) {
        if (p.length < 3) return;
        if (p._cod == null) p._cod = p[1];
        var v = valCfg(p[2], c[p[2]], j);
        p._vivo = v != null && (p[2] in c || p[2] === 'n_ativos') ? v : null;
      });
    });
    var rev = S.D.nodes.filter(function (n) { return n.id === 'rev'; })[0];
    if (rev) rev.kind = liga(c.reversao_ativa) ? 'modelo' : 'off';
  }

  /* ---------------------------------------------------------------- painel */
  function kv(k, v, sub) { return '<div class="kv"><span class="k">' + k + '</span><span class="v">' + v + '</span>' + (sub ? '<small>' + sub + '</small>' : '') + '</div>'; }
  function horaDe(ts) { return A.hhmm(ts); }
  function linhaSinal(s) {
    var e = ETAPA[s.etapa] || [A.esc(s.etapa), null, 'mute'], fim = e[0];
    if (s.etapa === 'saiu') fim = 'saiu por ' + A.esc(s.trade_motivo || '?');
    var r = s.etapa === 'saiu' && num(s.trade_r) ? '<span class="' + F.cls(s.trade_r) + '">' + F.r(s.trade_r) + '</span>' : s.desfecho ? '<span class="mute">' + (s.desfecho === 'alvo' ? '24 h: alvo' : s.desfecho === 'stop' ? '24 h: stop' : '24 h: nada') + '</span>' : '';
    return '<div class="sn' + (S.focoSinal === s.id ? ' on' : '') + '" data-sinal="' + (Math.floor(+s.id) || 0) + '"><span class="h">' + horaDe(s.ts) + '</span>' +
      '<span class="p"><b>' + A.esc(F.base(s.ativo)) + '</b> <span class="mute">' + A.esc(s.tf || '') + ' · ' + (s.direcao === 'LONG' ? 'compra' : 'venda') + (s.tipo === 'exaustao' ? ' · DX-1' : '') + ' · ' + F.f0(s.conviccao) + '</span></span>' +
      '<span class="r">' + r + '</span><small>' + fim + '</small></div>';
  }
  function ladoVivo(id) {
    var es = S.E && S.E[id], j = S.j;
    if (!es || !j) return '';
    var nv = es.off ? 'mute' : es.nivel || 'mute';
    var st = es.off ? 'desligado nesta conta' : es.rotulo ? es.rotulo : es.nivel === 'pos' ? 'funciona' : es.nivel === 'warn' ? 'gargalo' : es.nivel === 'neg' ? 'parado' : 'sem medição';
    var h = '<div class="vivo ' + nv + '"><div class="eyb">ao vivo · ' + A.esc(A.NOME_CONTA) + '</div><div class="st ' + nv + '">' + st + (es.badge && !es.off ? ' · ' + A.esc(es.badge) : '') + '</div>';
    if (es.txt) h += '<div class="txt">' + A.esc(es.txt) + '</div>';
    if (es.juiz) {
      var p = es.juiz.p, b = es.juiz.b;
      h += kv('Passou', F.f0(p.a) + ' alvo · ' + F.f0(p.s) + ' stop · ' + F.f0(p.o) + ' nada') + kv('Barrado', F.f0(b.a) + ' alvo · ' + F.f0(b.s) + ' stop · ' + F.f0(b.o) + ' nada', 'desfecho hipotético de 24 h, 1R simétrico, últimos ' + F.f0(j.dias) + ' dias');
    }
    if (es.saida) h += kv('Trades', F.f0(es.saida.n), 'P&L ' + F.money(es.saida.pnl) + ' em ' + F.f0(j.dias) + ' dias');
    h += '</div>';
    var aqui = (j.recentes || []).filter(function (s) { var cm = caminho(s, j); return cm[cm.length - 1] === id || cm[cm.length - 1] === id + '_x'; });
    if (aqui.length) h += '<div class="blk"><h3>Sinais que pararam aqui (' + F.f0(aqui.length) + ')</h3>' + aqui.slice(0, 8).map(linhaSinal).join('') + '</div>';
    return h;
  }
  function painelNo(n) {
    var d = n, h = '';
    if (d.kind === 'folha') {
      var pai = S.D.nodes.filter(function (x) { return x.id === d.pai; })[0];
      h += '<div><div class="eyb">' + A.esc(d.g) + '</div><div class="tt">' + A.esc(d.t) + '</div></div>';
      h += '<div class="txt">Onde cai o sinal que o portão "' + A.esc(pai ? pai.t : '') + '" recusa.' + (pai && pai.nao ? ' ' + A.esc(pai.nao) : '') + '</div>';
      h += ladoVivo(d.pai) + '<button type="button" class="lnk" data-no="' + A.esc(d.pai) + '">ver o portão</button>';
      return h;
    }
    h += '<div><div class="eyb">' + A.esc(d.g) + '</div><div class="tt">' + A.esc(d.t) + '</div>' + (d.rule ? '<div class="rule">' + A.esc(d.rule) + '</div>' : '') + '</div>';
    h += ladoVivo(d.id);
    h += '<div class="txt">' + A.esc(d.faz) + '</div>';
    if (d.recebe) h += '<div class="blk"><h3>Recebe</h3><div class="txt">' + A.esc(d.recebe) + '</div></div>';
    if (d.modelo) h += '<div class="blk"><h3>A conta</h3><pre class="mod">' + A.esc(d.modelo.join('\n')) + '</pre></div>';
    if (d.pesos) {
      var mx = 0; d.pesos.forEach(function (p) { mx = Math.max(mx, p[1]); });
      h += '<div class="blk"><h3>Pesos · ' + A.esc(d.unid || '') + '</h3>' + d.pesos.map(function (p) {
        var v = d.kind === 'ml' ? F.fix(p[1], 1) + '%' : F.f0(p[1]);
        return '<div class="bar"><span class="nm">' + A.esc(p[0]) + (p[2] ? ' <span class="mute">· ' + A.esc(p[2]) + '</span>' : '') + '</span><span class="vl">' + v + '</span>' +
          '<span class="tr"><i class="' + (d.kind === 'ml' ? 'ml' : '') + '" style="--w:' + F.f0(p[1] / mx * 100) + '%"></i></span></div>';
      }).join('') + (d.nota_pesos ? '<div class="txt">' + A.esc(d.nota_pesos) + '</div>' : '') + '</div>';
    }
    if (d.params && d.params.length) {
      h += '<div class="blk"><h3>Parâmetros desta conta</h3>' + d.params.map(function (p) {
        var vivo = p._vivo, cod = p._cod != null ? p._cod : p[1], dif = vivo != null && String(vivo) !== String(cod);
        return '<div class="pr"><span>' + A.esc(p[0]) + '</span><span class="v' + (dif ? ' dif' : '') + '">' + A.esc(vivo != null ? vivo : cod) + '</span>' +
          '<small>' + A.esc(p[2] || '') + (vivo == null ? ' · fixo no código' : dif ? ' · código: ' + A.esc(cod) : '') + '</small></div>';
      }).join('') + '</div>';
    }
    if (d.sim || d.nao) h += '<div class="blk"><h3>Para onde vai</h3>' + (d.sim ? kv('Sim', A.esc(d.sim)) : '') + (d.nao ? kv('Não', A.esc(d.nao)) : '') + '</div>';
    if (d.onde) h += '<div class="blk"><h3>No código</h3><div class="txt mono">' + A.esc(d.onde) + '</div></div>';
    h += '<button type="button" class="lnk" data-no="">voltar à visão geral</button>';
    return h;
  }
  function painelGeral() {
    var j = S.j, h = '';
    if (!j) return '<div class="msg">lendo o motor…</div>';
    var c = j.config || {}, sd = j.saude || {}, sc = sd.scan || {}, ag = j.agora || {}, au = j.auto || {}, idade = idadeS(sc.ts);
    h += '<div><div class="eyb">' + A.esc(A.NOME_CONTA) + ' · janela de ' + F.f0(j.janela_h) + ' h</div><div class="tt">O motor agora</div></div>';
    var ult = !au.ativo ? (liga(c.auto_trade) ? 'ainda não rodou' : 'desligado') : au.motivo ? A.esc(au.motivo) : 'rodou' + (au.ordem ? ', ordem por ' + A.esc(au.ordem) : '');
    h += '<div class="blk">' + kv('Bot (auto_trade)', liga(c.auto_trade) ? '<span class="pos">ligado</span>' : '<span class="neg">desligado</span>', 'último ciclo: ' + ult) +
      kv('Varredura', idade == null ? '—' : 'há ' + F.f0(idade) + ' s', F.f0(sc.ok) + ' de ' + F.f0(sc.total) + ' gráficos responderam' + (sc.falhas ? ' · ' + F.f0(sc.falhas) + ' falhas' : '')) +
      kv('Vagas', F.f0(ag.livres) + ' de ' + F.f0(ag.vagas), F.f0(ag.posicoes) + ' posições · ' + F.f0(ag.ordens) + ' ordens') +
      kv('Trava do dia', ag.trava_dia ? '<span class="neg">disparada</span>' : ag.trava_dia === false ? 'livre' : '—') + '</div>';
    var et = contaEtapas(j), tot = (j.recentes || []).length, ord = Object.keys(et).sort(function (a, b) { return et[b] - et[a]; });
    h += '<div class="blk"><h3>Onde os últimos ' + F.f0(tot) + ' sinais pararam</h3>' + (ord.map(function (k) {
      var e = ETAPA[k] || [A.esc(k), null, 'mute'];
      return '<div class="et" data-no="' + A.esc(e[1] || '') + '"><span>' + e[0] + '</span><span class="n">' + F.f0(et[k]) + '</span><span class="tr"><i class="' + e[2] + '" style="--w:' + F.f0(et[k] / tot * 100) + '%"></i></span></div>';
    }).join('') || '<div class="msg">nenhum sinal na janela</div>') + '</div>';
    h += '<div class="blk"><h3>Últimos sinais · clique para refazer o caminho</h3>' + ((j.recentes || []).slice(0, 14).map(linhaSinal).join('') || '<div class="msg">nenhum</div>') + '</div>';
    if ((j.saidas || []).length) h += '<div class="blk"><h3>Saídas · ' + F.f0(j.dias) + ' dias</h3>' + j.saidas.map(function (g) {
      return kv(A.esc(g.motivo), F.f0(g.n) + ' · ' + (num(g.r_medio) ? F.r(g.r_medio) : '—'), F.f0(g.ganhos) + ' no lucro · ' + F.money(g.pnl));
    }).join('') + '</div>';
    h += '<div class="txt">Sem medição hoje: os portões de convicção, ADX, fatores e repetido descartam sem gravar, e do auto-trader só o último ciclo é guardado. Esses nós ficam com o halo cinza.</div>';
    return h;
  }
  function painel() {
    var side = $('mo-side'); if (!side || !S) return;
    var n = S.sel && S.D.nodes.filter(function (x) { return x.id === S.sel; })[0];
    side.innerHTML = n ? painelNo(n) : painelGeral();
  }

  /* ---------------------------------------------------------------- sinais reais em reprise */
  var REPRISE_S = 1.4;
  function reprise() {
    if (!S || !S.j || !S.cena || document.hidden) return;
    var l = S.j.recentes || [];
    if (!l.length) return;
    var s = S.novos.length ? S.novos.shift() : l[S.rp++ % Math.min(l.length, 30)];
    if (s) S.cena.lanca({ id: s.id, caminho: caminho(s, S.j), rotulo: rotulo(s), cor: corSinal(s), dura: 8 });
  }
  function focaSinal(id) {
    var s = (S.j.recentes || []).filter(function (x) { return x.id === id; })[0];
    if (!s) return;
    S.focoSinal = id; S.cena.focoSinal(id);
    var cm = caminho(s, S.j);
    S.cena.lanca({ id: s.id, caminho: cm, rotulo: rotulo(s) + ' · ' + (ETAPA[s.etapa] || [s.etapa])[0], cor: corSinal(s), dura: 14 });
    painel();
  }

  /* ---------------------------------------------------------------- dado */
  function aplica(j) {
    var ant = S.j; S.j = j;
    aplicaConfig(j);
    S.E = estados(j);
    S.D.nodes.forEach(function (n) { S.cena.estado(n.id, S.E[n.id] || null); });
    pesos(j);
    var vistos = S.vistos;
    (j.recentes || []).slice().reverse().forEach(function (s) { if (ant && !vistos[s.id]) S.novos.push(s); vistos[s.id] = 1; });
    var d = A.ts(j.gerado);
    $('mo-upd').textContent = 'leitura das ' + (d ? d.toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'America/Sao_Paulo' }) : '—') + (S.novos.length ? ' · ' + S.novos.length + ' sinal(is) novo(s)' : '');
    painel();
  }
  async function carrega() {
    var me = S, j = null, erro = null;
    if (!me || me.busy || !me.cena) return; me.busy = true;
    try { j = await A.api('/motor?horas=' + me.horas); } catch (e) { erro = e; }
    me.busy = false;
    if (S !== me) return;
    if (erro || !j) {
      $('mo-upd').textContent = erro && erro.status === 404 ? 'o backend ainda não tem a rota /motor (falta o deploy)' : 'sem leitura (' + (erro ? A.erroTxt(erro) : 'vazio') + ')';
      if (!S.j) $('mo-side').innerHTML = '<div class="msg">' + (erro && erro.status === 404 ? 'O backend desta conta ainda não tem a rota <span class="mono">/motor</span>: falta o deploy no servidor. A árvore abaixo mostra o padrão do código.' : 'Não consegui ler o /motor.') + '</div>';
      return;
    }
    aplica(j);
  }

  function painelVisivel(v) {
    S.painel = v;
    $('mo-stage').classList.toggle('sem-painel', !v);
    var b = $('mo-pain'); b.textContent = v ? 'recolher painel' : 'mostrar painel'; b.setAttribute('aria-pressed', v ? 'true' : 'false');
    if (S.cena) S.cena.ajusta();
  }
  function seleciona(id) {
    S.sel = id || null;
    if (S.sel && !S.painel) painelVisivel(true);
    S.cena.select(S.sel);
    if (S.sel) Array.prototype.forEach.call($('mo-fases').children, function (b) { b.classList.remove('on'); });
    painel();
  }

  window.PULSE_VIEWS = window.PULSE_VIEWS || {};
  window.PULSE_VIEWS.motor = {
    id: 'motor', titulo: 'Motor', html: html,
    init: function (root) {
      var me = S = { root: root, j: null, E: null, cena: null, D: null, sel: null, fase: 0, horas: 24, busy: false, timers: [], vistos: {}, novos: [], rp: 0, focoSinal: null, painel: true };
      var ja = window.APXMotor && APXMotor.arvore && APXMotor.cena;
      Promise.all(ja ? [true, true] : [carregaScript('app/motor/arvore.js'), carregaScript('app/motor/cena.js')]).then(function (ok) {
        if (S !== me) return;
        if (!ok[0] || !ok[1] || !window.APXMotor || !APXMotor.cena) { $('mo-side').innerHTML = '<div class="msg">O desenho do motor não carregou (app/motor). Sem rede, o app só tem a casca guardada.</div>'; return; }
        me.D = APXMotor.arvore();
        trocaMoeda();
        /* O painel cobre a cena só quando está por cima dela (CSS decide pela largura da janela): a
           cena pergunta ao painel, e não à própria largura, quanto espaço sobra. */
        me.cena = APXMotor.cena($('mo-cv'), me.D, {
          inset: function () { var sd = $('mo-side'); return sd && getComputedStyle(sd).position === 'absolute' ? [sd.offsetWidth, 0] : [0, 0]; },
          select: function (id) { me.sel = id; me.focoSinal = null; me.cena.focoSinal(null); if (id && !me.painel) painelVisivel(true); painel(); }
        });
        $('mo-fases').innerHTML = '<button type="button" data-f="0" class="on">Árvore inteira</button>' + me.D.fases.map(function (f) {
          return '<button type="button" data-f="' + f.n + '"><b>' + f.n + '</b>' + A.esc(f.t) + '</button>';
        }).join('');
        painel();
        carrega();
        me.timers.push(setInterval(function () { if (!document.hidden) carrega(); }, 30000));
        me.timers.push(setInterval(reprise, REPRISE_S * 1000));
      });
      root.addEventListener('click', function (ev) {
        if (!S || !S.cena) return;
        var b = ev.target.closest('button,[data-no],[data-sinal]');
        if (!b || !root.contains(b)) return;
        if (b.id === 'mo-atu') { carrega(); return; }
        if (b.id === 'mo-pain') { painelVisivel(!S.painel); return; }
        if (b.hasAttribute('data-h')) {
          S.horas = +b.getAttribute('data-h'); S.vistos = {}; S.novos = []; S.j = null;
          Array.prototype.forEach.call($('mo-jan').children, function (x) { x.classList.toggle('on', x === b); });
          carrega(); return;
        }
        if (b.hasAttribute('data-f')) {
          var f = +b.getAttribute('data-f'); S.fase = f; S.sel = null;
          Array.prototype.forEach.call($('mo-fases').children, function (x) { x.classList.toggle('on', x === b); });
          S.cena.fase(f); painel(); return;
        }
        if (b.hasAttribute('data-sinal')) { focaSinal(+b.getAttribute('data-sinal')); return; }
        if (b.hasAttribute('data-no')) { seleciona(b.getAttribute('data-no')); }
      });
    },
    destroy: function () {
      if (!S) return;
      S.timers.forEach(clearInterval);
      if (S.cena) S.cena.destroy();
      S = null;
    }
  };
})();
