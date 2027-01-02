/* Apollux · cliente do backend (APX). Tudo que fala com a API passa por aqui: credencial, conta,
   poll do /estado, gate de login, estados de falha e os eventos que fazem a esfera do Apollo pulsar.

   Contratos herdados do painel clássico (aposentado em 2026-11-28), mantidos IGUAIS de propósito para quem já
   tem o app instalado não ser deslogado nem trocar de banca sem perceber:
   - credencial em localStorage 'cbAuth' ("Basic ..."), header Authorization em toda requisição;
   - conta em localStorage 'cbConta' ('A' | 'B' | 'C' | 'D' | 'E' | 'R'); B, C, D, E e R são outras instâncias, expostas em
     /testeB/..., /testeC/..., /testeD/..., /testeE/... e /testeR/... [AB-1, AB-2, AB-3, LIVE-5], então trocar de conta é trocar o
     prefixo de TODAS as rotas;
   - 401 nunca insiste com a mesma credencial (15 senhas erradas bloqueiam o IP): para o poll, descarta,
     abre o gate uma vez só (single-flight) e religa quando a credencial nova passa;
   - 429 para o poll, senão ele renova o próprio bloqueio.
   Poll: /estado a cada 3 s, como o clássico. Pausa com a aba escondida (apertar pode; acelerar não). */
(function () {
  'use strict';
  var root = document.documentElement;
  var STATIC = /[?&#]static=1(&|$)/.test(location.search + location.hash);
  if (STATIC) root.classList.add('is-static');
  var RM = STATIC || !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);

  /* ---- storage: leitura e escrita sempre em try/catch (aba privada, site data bloqueado) ---- */
  var store = {
    get: function (k) { try { return localStorage.getItem(k); } catch (e) { return null; } },
    set: function (k, v) { try { localStorage.setItem(k, v); } catch (e) {} },
    del: function (k) { try { localStorage.removeItem(k); } catch (e) {} }
  };

  /* [AB-2] As contas que o front conhece, num lugar só. Nome e papel eram escritos em cada tela
     como "B ou então A": com a terceira conta, o diálogo de Resetar diria "Paper A" estando na C.
     Quem precisa do nome lê NOME_CONTA; conta nova é uma linha aqui e um botão no HTML. */
  var CONTAS = {
    A: { nome: 'Paper A', papel: 'produção', rota: '' },
    B: { nome: 'Conta B', papel: 'teste A/B', rota: '/testeB' },
    C: { nome: 'Conta C', papel: 'A sem TP2 e TP3', rota: '/testeC' },
    /* [AB-3] filtro d1 + saída da C + tamanho da B: a melhor peça de cada uma, juntas */
    D: { nome: 'Conta D', papel: 'd1 + saída C + tamanho B', rota: '/testeD' },
    /* [PE-1] só o motor de probabilidade (chance.py) */
    E: { nome: 'Conta E', papel: 'motor de probabilidade', rota: '/testeE' },
    /* [LIVE-6] A instância que pode operar em corretora (deploy/cripto-bot-r.service). O nome é o da
       conta; o que ela É agora (papel, demo ou dinheiro real) quem diz é o backend: ver modo(). */
    R: { nome: 'Conta real', papel: 'Binance Futures', rota: '/testeR' }
  };
  var salva = store.get('cbConta');
  var CONTA = (salva && Object.prototype.hasOwnProperty.call(CONTAS, salva)) ? salva : 'A';
  var BASE = String(window.API_BASE || '').replace(/\/+$/, '');
  var API = BASE + CONTAS[CONTA].rota;
  var cred = store.get('cbAuth') || '';

  /* ---- formatação (pt-BR; números em mono tabular na tela) ---- */
  var f2 = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  var f0 = new Intl.NumberFormat('pt-BR', { maximumFractionDigits: 0 });
  var f1 = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  var MENOS = '−';
  /* [LIVE-6] Em que a conta opera, lido do que o backend respondeu (`config.corretora` do /estado:
     papel, demo ou binance) e não da aba: a conta R no primeiro degrau da esteira ainda é papel.
     Qualquer valor que não seja demo ou binance, e a falta da chave num backend mais antigo, é papel.
     A moeda segue o modo: em corretora o saldo é USDT, e chamar de R$ o dinheiro que está na Binance
     erra o valor por um fator de cinco. */
  function modo() { var c = estado && estado.config && estado.config.corretora; return c === 'demo' || c === 'binance' ? c : 'papel'; }
  function moeda() { return modo() === 'papel' ? 'R$' : 'US$'; }
  function n(v) { return typeof v === 'number' && isFinite(v) ? v : 0; }
  /* [BRL-1] A conta em corretora é LIDA em real, com o dólar pequeno embaixo (pedido do dono, 02/01/2027).
     Só a leitura: o que vem do backend e o que vai para ele (valor do trade, config) segue em USDT, e nada
     aqui converte número de formulário. O 'R$' só sai depois de multiplicar pela cotação; sem cotação a tela
     mostra o dólar sozinho, nunca um real inventado.
     `brl`, `money` e `cur` devolvem HTML nessa conta; onde só cabe texto (toast, title, aria-label, textContent)
     é `brlT`/`moneyT`. O valor em dólar fica no elemento, então cotação nova refaz o que já está na tela,
     inclusive lista desenhada uma vez só. Elementos com nome próprio porque as telas estilizam `small`, `i` e
     `span` por dentro de quase todo cartão. */
  var COT_URL = 'https://data-api.binance.vision/api/v3/ticker/price?symbol=USDTBRL', COT_S = 15, cot = null, cotTent = 0;
  try { cot = JSON.parse(store.get('cbCot')); } catch (e) {}
  if (!cot || !(cot.v > 0) || !(Date.now() - cot.em < 86400000)) cot = null;
  var NB = '\u00a0', REAL = 'R$';
  function sinal(v, f) { return f.indexOf('s') >= 0 && v > 0 ? '+' : v < 0 ? MENOS : ''; }
  /* f: s = com sinal de mais · c = símbolo em <span class="cur"> · n = sem símbolo (barra estreita) */
  function escreve(v, simb, f) { return sinal(v, f) + (f.indexOf('n') >= 0 ? '' : f.indexOf('c') >= 0 ? '<span class="cur">' + simb + '</span>' : simb + NB) + f2.format(Math.abs(v)); }
  function dinDentro(v, f) {
    if (!cot) return '<apx-brl>' + escreve(v, 'US$', f) + '</apx-brl>';
    return '<apx-brl>' + escreve(v * cot.v, REAL, f) + '</apx-brl> <apx-usd>' + escreve(v, 'US$', f.replace('c', '')) + '</apx-usd>';
  }
  function din(v, f) {
    v = n(v); if (modo() === 'papel') return escreve(v, REAL, f);
    return '<apx-din data-v="' + v + '" data-f="' + f + '">' + dinDentro(v, f) + '</apx-din>';
  }
  function dinT(v, f) {
    v = n(v); if (modo() === 'papel') return escreve(v, REAL, f);
    return cot ? escreve(v * cot.v, REAL, f) + ' (' + escreve(v, 'US$', f) + ')' : escreve(v, 'US$', f);
  }
  /* marca do eixo da curva: só o número, na moeda da leitura; centavos quando a faixa inteira é estreita */
  function eixo(v, faixa) { var k = modo() !== 'papel' && cot ? cot.v : 1; return faixa * k < 20 ? f2.format(v * k) : f0.format(v * k); }
  async function lerCotacao() {
    if (modo() === 'papel' || Date.now() - cotTent < COT_S * 1000) return;
    cotTent = Date.now();
    try {
      var r = await fetch(COT_URL, { cache: 'no-store', credentials: 'omit' }), v = r.ok ? +(await r.json()).price : 0;
      if (!(v > 0) || !isFinite(v)) return;
      cot = { v: v, em: Date.now() }; store.set('cbCot', JSON.stringify(cot));
      Array.prototype.forEach.call(document.querySelectorAll('apx-din'), function (el) { el.innerHTML = dinDentro(+el.dataset.v, el.dataset.f); });
      Array.prototype.forEach.call(document.querySelectorAll('[data-eixo]'), function (el) { el.textContent = eixo(+el.dataset.eixo, +el.dataset.faixa); });
    } catch (e) { /* sem cotação nova: vale a última, com a hora dela em cotTxt */ }
  }
  /* casas de um preço: ~5-6 algarismos significativos, que é o tick da Binance Futures nessas faixas */
  function pxCasas(v) { var a = Math.abs(n(v)); return a >= 10000 ? 1 : a >= 1000 ? 2 : a >= 10 ? 3 : a >= 1 ? 4 : a >= 0.01 ? 5 : 7; }
  var fmt = {
    f2: function (v) { return f2.format(n(v)); },
    f0: function (v) { return f0.format(n(v)); },
    f1: function (v) { return f1.format(n(v)); },
    /* número com d casas fixas (eixo do gráfico: todas as marcas com a mesma precisão) */
    fix: function (v, d) { return new Intl.NumberFormat('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }).format(n(v)); },
    /* múltiplo de R com sinal: +0,12R · −0,40R */
    r: function (v) { v = n(v); return (v > 0 ? '+' : v < 0 ? MENOS : '') + f2.format(Math.abs(v)) + 'R'; },
    /* R$ e o número nunca se separam na quebra de linha (\u00a0): no celular saía "+R$" numa linha e "138,51" na outra */
    brl: function (v) { return din(v, ''); },
    /* dinheiro com sinal explícito: P&L */
    money: function (v) { return din(v, 's'); },
    /* os mesmos dois em texto puro: "R$ 57,40 (US$ 10,00)" */
    brlT: function (v) { return dinT(v, ''); },
    moneyT: function (v) { return dinT(v, 's'); },
    /* número grande, com o símbolo menor ao lado */
    cur: function (v, comSinal) { return din(v, comSinal ? 'sc' : 'c'); },
    /* P&L sem símbolo, para a barra estreita do dia a dia */
    num: function (v) { return din(v, 'sn'); },
    /* etiqueta desenhada no gráfico: a linha principal e, na conta em dólar, a linha do dólar ([] quando não há) */
    etq: function (v) { v = n(v); return modo() === 'papel' || !cot ? { l: escreve(v, moeda(), 's'), usd: [] } : { l: escreve(v * cot.v, REAL, 's'), usd: [escreve(v, 'US$', 's')] }; },
    /* no elemento vão data-eixo e data-faixa, para a cotação nova refazer a marca */
    eixo: eixo,
    /* volume do book (USDT) em milhares */
    mil: function (v) { var d = modo() !== 'papel'; return (d && !cot ? 'US$' : REAL) + NB + f0.format(n(v) * (d && cot ? cot.v : 1) / 1000) + 'k'; },
    /* a cotação que a tela está usando, com a hora; '' no papel, que não converte */
    cotTxt: function () {
      if (modo() === 'papel') return '';
      if (!cot) return 'sem cotação do real agora: valores em dólar';
      var h = new Date(cot.em).toLocaleTimeString('pt-BR', { timeZone: 'America/Sao_Paulo', hour: '2-digit', minute: '2-digit' });
      return '1 USDT = R$ ' + new Intl.NumberFormat('pt-BR', { minimumFractionDigits: 4, maximumFractionDigits: 4 }).format(cot.v) + ' às ' + h + (Date.now() - cot.em > 120000 ? ' (sem atualizar)' : '');
    },
    /* o símbolo sozinho, para quem monta o número à mão (rótulo de campo, <span class="cur">) */
    moeda: moeda,
    pct: function (v, d) { v = n(v); var f = new Intl.NumberFormat('pt-BR', { minimumFractionDigits: d == null ? 2 : d, maximumFractionDigits: d == null ? 2 : d }); return (v > 0 ? '+' : v < 0 ? MENOS : '') + f.format(Math.abs(v)) + '%'; },
    /* preço: casas conforme a grandeza, as MESMAS do eixo do gráfico (pxCasas). Antes o texto tinha uma
       casa a menos que o gráfico: XRP a 1,0242 virava "1,024" no cabeçalho e "1.0242" no eixo, e o
       stop de DOGE a 0,06281 virava "0,0628", o que esconde 1 tick inteiro de distância. */
    px: function (v) {
      v = n(v); var d = pxCasas(v);
      return new Intl.NumberFormat('pt-BR', { minimumFractionDigits: d, maximumFractionDigits: d }).format(v);
    },
    pxCasas: function (v) { return pxCasas(v); },
    /* texto do backend (leitura do motor) vem com ponto decimal ("ADX 20.1"): na tela tudo é vírgula */
    decBR: function (s) { return String(s == null ? '' : s).replace(/(\d)\.(\d)/g, '$1,$2'); },
    par: function (a) { return String(a || '').replace('/USDT', 'USDT').replace(':USDT', ''); },
    base: function (a) { return String(a || '').split('/')[0]; },
    cls: function (v) { return v > 0 ? 'pos' : v < 0 ? 'neg' : ''; }
  };

  /* Timestamps do backend são naive em hora de São Paulo (CLAUDE.md §1). Nunca toISOString(): o dia
     muda de lado depois das 21h. Agrupamento por dia usa o PREFIXO da string. */
  /* O instante é ancorado em -03:00 (São Paulo, sem horário de verão desde 2019), não no fuso do
     navegador: num aparelho fora de SP, "há 2 min" virava "há 3h 2m" e o "hoje" mudava de dia. */
  function ts(s) { if (!s) return null; var d = new Date(String(s).slice(0, 19).replace(' ', 'T') + '-03:00'); return isNaN(d) ? null : d; }
  /* Os três devolvem pedaços da string que o backend mandou e vão direto para innerHTML em dezenas de
     pontos: o escape mora aqui, na fonte. Em timestamp válido (dígitos, '-', ':', '/') esc() não muda nada,
     então as comparações de data seguem iguais. */
  function dia(s) { return esc(String(s || '').slice(0, 10)); }
  function ddmm(s) { s = String(s || ''); return esc(s.slice(8, 10) + '/' + s.slice(5, 7)); }
  function hhmm(s) { return esc(String(s || '').slice(11, 16)); }
  function idade(s) {
    var d = ts(s); if (!d) return '—';
    var m = Math.max(0, Math.round((Date.now() - d) / 60000));
    if (m < 1) return 'agora'; if (m < 60) return m + ' min';
    var h = Math.floor(m / 60); if (h < 24) return h + 'h ' + ('0' + (m % 60)).slice(-2) + 'm';
    return Math.floor(h / 24) + 'd ' + (h % 24) + 'h';
  }
  function hoje() {
    try { return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/Sao_Paulo', year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date()); }
    catch (e) { var d = new Date(Date.now() - 3 * 3600000); return d.toISOString().slice(0, 10); }
  }
  function esc(s) { return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;'); }

  /* ---- barramento de eventos (views assinam no init e saem no destroy) ---- */
  var subs = {};
  function on(ev, fn) { (subs[ev] = subs[ev] || []).push(fn); return function () { off(ev, fn); }; }
  function off(ev, fn) { var a = subs[ev]; if (!a) return; var i = a.indexOf(fn); if (i >= 0) a.splice(i, 1); }
  function emit(ev, d) { (subs[ev] || []).slice().forEach(function (fn) { try { fn(d); } catch (e) { console.error('APX ' + ev, e); } }); }

  /* ---- toast ---- */
  var tt = 0;
  function toast(msg, tipo) {
    var t = document.getElementById('toast'); if (!t) return;
    t.textContent = msg; t.className = 'toast is-on' + (tipo ? ' ' + tipo : '');
    clearTimeout(tt); tt = setTimeout(function () { t.className = 'toast'; }, 3200);
  }

  /* ---- gate de login (markup em index.html) ---- */
  var $ = function (id) { return document.getElementById(id); };
  var gateSessao = null, gateTimer = 0, gateHealth = 0;
  function gateMsg(html, tipo) { var m = $('gate-msg'); m.innerHTML = html; m.className = 'gate-msg on ' + (tipo || 'err'); }
  function gateLimpa() { $('gate-msg').className = 'gate-msg'; }
  function gateOcupado(on, rotulo) {
    $('gate-btn').disabled = on; $('gate-btn').textContent = rotulo || 'Entrar';
    $('gate-user').disabled = on; $('gate-pass').disabled = on;
  }
  async function saude() {
    try {
      var r = await fetch(API + '/health', { cache: 'no-store' });
      var j = await r.json();
      return { ok: true, vivo: r.ok, j: j };
    } catch (e) { return { ok: false }; }
  }
  /* /health não passa pela autenticação: prova de vida do backend com o painel trancado. Versão E
     commit, os dois (o commit diz qual código está RODANDO; deploy é ato deliberado, CLAUDE.md §5). */
  async function gateSaude() {
    var s = $('gate-status'), t = $('gate-status-txt'), h = await saude();
    if (h.ok) {
      var sha = h.j.commit ? ' · ' + String(h.j.commit).slice(0, 7) : ' · sem git';
      s.className = 'gate-status ' + (h.vivo ? 'up' : 'warn');
      t.textContent = (h.vivo ? 'backend online' : 'backend no ar, ciclo parado') + ' · v' + h.j.versao + sha;
    } else { s.className = 'gate-status down'; t.textContent = 'backend sem resposta'; }
  }
  function gateEspera(seg) {
    clearInterval(gateTimer);
    var tick = function () {
      if (seg <= 0) { clearInterval(gateTimer); gateOcupado(false); gateLimpa(); $('gate-pass').focus(); return; }
      gateMsg('Tentativas demais. O backend libera de novo em <b>' + seg + ' s</b>.', 'warn'); seg--;
    };
    gateOcupado(true, 'Aguarde'); tick(); gateTimer = setInterval(tick, 1000);
  }
  async function gateEntrar(ev) {
    ev.preventDefault();
    var u = $('gate-user').value.trim(), p = $('gate-pass').value;
    if (!p) { gateMsg('Digite a senha.', 'info'); $('gate-pass').focus(); return; }
    var cand = 'Basic ' + btoa(unescape(encodeURIComponent(u + ':' + p)));
    gateLimpa(); gateOcupado(true, 'Verificando…');
    var r;
    /* /status é a rota autenticada mais barata: valida a senha sem arrastar a curva de equity */
    try { r = await fetch(API + '/status', { headers: { Authorization: cand } }); }
    catch (e) {
      gateOcupado(false); gateSaude();
      gateMsg('Sem resposta do backend. Ou o serviço está fora do ar, ou a origem deste painel não está liberada no <b>CORS_ORIGINS</b> do servidor.', 'err');
      return;
    }
    if (r.ok) { cred = cand; store.set('cbAuth', cand); gateOcupado(true, 'Entrando…'); gateFecha(true); return; }
    gateOcupado(false);
    if (r.status === 401) {
      var f = $('gate-form'); f.classList.remove('shake'); void f.offsetWidth; f.classList.add('shake');
      gateMsg('Usuário ou senha incorretos.', 'err'); var c = $('gate-pass'); c.focus(); c.select();
    } else if (r.status === 429) {
      var txt = await r.text().catch(function () { return ''; }), m = txt.match(/(\d+)\s*s/); gateEspera(m ? +m[1] : 120);
    } else if (r.status === 503) {
      gateMsg('O backend está no ar, mas sem <b>DASH_PASS</b> definido, e sem senha ele recusa acesso externo. Defina a senha no <b>.env</b> do servidor e reinicie.', 'warn');
    } else gateMsg('Resposta inesperada do backend (HTTP ' + r.status + ').', 'err');
  }
  function gateAbre() {
    if (gateSessao) return gateSessao.p;
    var res; var p = new Promise(function (r) { res = r; });
    gateSessao = { p: p, res: res };
    root.classList.add('gate-on'); $('gate').hidden = false;
    $('gate-foot').textContent = 'autenticando em ' + (API || location.origin) + (CONTA !== 'A' ? ' · conta ' + CONTA : '');
    gateLimpa(); gateOcupado(false); $('gate-pass').value = '';
    ($('gate-user').value.trim() ? $('gate-pass') : $('gate-user')).focus();
    gateSaude(); clearInterval(gateHealth); gateHealth = setInterval(gateSaude, 15000);
    emit('gate', true);
    return p;
  }
  function gateFecha(ok) {
    clearInterval(gateHealth); clearInterval(gateTimer);
    root.classList.remove('gate-on'); $('gate').hidden = true; $('gate-pass').value = '';
    emit('gate', false);
    if (gateSessao) { var r = gateSessao.res; gateSessao = null; r(!!ok); }
    if (ok) { carregar(); iniciar(); }
  }

  /* ---- fetch autenticado ---- */
  async function apiFetch(path, opts) {
    opts = opts || {};
    var mk = function () { var h = Object.assign({}, opts.headers || {}); if (cred) h.Authorization = cred; return Object.assign({}, opts, { headers: h }); };
    var usada = cred, escrita = !!opts.method && opts.method !== 'GET';
    var r = await fetch(API + path, mk());
    if (r.status === 429) {
      /* o poll para (senão ele renova o próprio bloqueio), mas volta sozinho: antes ele só voltava
         com troca de aba, e a tela congelava dizendo "ao vivo" (o LED lê o /health, que é público) */
      parar(); var t429 = await r.clone().text(); toast(t429, 'warn');
      var seg = parseInt(r.headers.get('Retry-After'), 10) || +((t429.match(/(\d+)\s*s/) || [])[1]) || 60;
      setOnline(false, 'muitas tentativas: o backend pediu para esperar ' + seg + ' s');
      clearTimeout(apiFetch.t429); apiFetch.t429 = setTimeout(function () { iniciar(); carregar(); }, seg * 1000);
      return r;
    }
    if (r.status === 401) {
      /* Este 401 é da credencial com que a requisição SAIU. Se ela já foi trocada (o login passou
         enquanto a resposta voltava), a credencial nova não tem culpa: antes ela era apagada aqui
         e o gate reabria sozinho logo depois de aceitar a senha certa. */
      var trocou = !!cred && usada !== cred;
      if (!trocou) { parar(); store.del('cbAuth'); cred = ''; }
      if (trocou || await gateAbre()) {
        /* Só LEITURA é refeita sozinha. Um POST (pânico, fechar, reset, config, confirmar) que
           tomou 401 era reenviado quando o login passasse, fosse dali a um minuto ou a três
           horas, com o mercado em outro lugar e sem ninguém reconfirmar. Agora ele NÃO vai: quem
           chamou recebe o erro e a pessoa repete a ação sabendo o que está fazendo. */
        if (escrita) { var e401 = new Error('Sessão renovada. A ação NÃO foi enviada: repita.'); e401.status = 401; throw e401; }
        r = await fetch(API + path, mk());
      }
    }
    return r;
  }
  /* GET (sem body) ou POST JSON. Erro HTTP vira exceção com o texto do backend. */
  async function api(path, body) {
    var o = body !== undefined ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    var r = await apiFetch(path, o);
    if (!r.ok) { var t = await r.text().catch(function () { return ''; }); var e = new Error(t || ('HTTP ' + r.status)); e.status = r.status; throw e; }
    return r.json();
  }
  /* [DX-1] LEITURA de outra conta, com a mesma credencial (as cinco ficam atrás do mesmo login): o
     placar do decisor na A compara com B, C e D no mesmo período. Só GET, sem o reenvio do 401 do
     apiFetch: quem chama trata o erro como "sem leitura daquela conta". */
  async function apiConta(c, path) {
    if (!Object.prototype.hasOwnProperty.call(CONTAS, c)) throw new Error('conta desconhecida');
    var h = {}; if (cred) h.Authorization = cred;
    var r = await fetch(BASE + CONTAS[c].rota + path, { headers: h });
    if (!r.ok) { var e = new Error('HTTP ' + r.status); e.status = r.status; throw e; }
    return r.json();
  }
  /* Mensagem legível de um erro de rota (o FastAPI devolve {"detail": ...}). */
  function erroTxt(e) {
    var m = (e && e.message) || String(e);
    try { var j = JSON.parse(m); var d = j.detail != null ? j.detail : j; if (typeof d === 'string') return d; if (d.recusados) return d.erro + ': ' + d.recusados.join('; '); return JSON.stringify(d); } catch (x) { return m; }
  }

  /* ---- poll do /estado ---- */
  var estado = null, timer = 0, online = null, emCurso = false;
  function setOnline(v, msg) {
    if (online === v) return; online = v;
    root.classList.toggle('is-offline', !v);
    emit(v ? 'online' : 'offline', msg);
  }
  /* Eventos reais para o Apollo: posição aberta/fechada, sinal novo, trava disparada, ordem nova.
     Só a partir do SEGUNDO estado: a primeira carga não é evento, é o retrato inicial. */
  function eventos(a, b) {
    if (!a) return;
    var ids = function (l) { var s = {}; (l || []).forEach(function (x) { s[x.id] = x; }); return s; };
    var pa = ids(a.posicoes), pb = ids(b.posicoes), sa = ids(a.pendentes), oa = ids(a.ordens);
    (b.posicoes || []).forEach(function (p) { if (!pa[p.id]) emit('evento', { tipo: 'posicao_aberta', p: p }); });
    (a.posicoes || []).forEach(function (p) { if (!pb[p.id]) emit('evento', { tipo: 'posicao_fechada', p: p }); });
    (b.pendentes || []).forEach(function (s) { if (!sa[s.id]) emit('evento', { tipo: 'sinal_novo', s: s }); });
    (b.ordens || []).forEach(function (o) { if (!oa[o.id]) emit('evento', { tipo: 'ordem_nova', o: o }); });
    var ta = a.risco && a.risco.trava_dia, tb = b.risco && b.risco.trava_dia;
    if (!ta && tb) emit('evento', { tipo: 'trava', r: b.risco });
  }
  async function carregar() {
    if (emCurso) return estado; emCurso = true;
    try {
      var r = await apiFetch('/estado');
      if (!r.ok) {
        if (r.status !== 401 && r.status !== 429) setOnline(false, 'HTTP ' + r.status);
        return estado;
      }
      var e = await r.json(), ant = estado;
      e._em = Date.now(); estado = e; setOnline(true); lerCotacao();
      eventos(ant, e);
      emit('estado', e);
      return e;
    } catch (err) {
      setOnline(false, 'sem resposta');
      return estado;
    } finally { emCurso = false; }
  }
  function iniciar() { if (timer || document.hidden) return; timer = setInterval(carregar, 3000); }
  function parar() { clearInterval(timer); timer = 0; }
  document.addEventListener('visibilitychange', function () {
    if (document.hidden) parar(); else if (!gateSessao) { carregar(); iniciar(); }
  });

  async function sair() {
    store.del('cbAuth'); cred = ''; parar();
    /* backend sem senha (monolito local) não tem sessão para encerrar */
    try { if ((await fetch(API + '/status')).ok) { carregar(); iniciar(); toast('Este backend não pede senha: não há sessão para encerrar'); return; } } catch (e) {}
    gateAbre();
  }
  function trocaConta(c) { if (c === CONTA || !Object.prototype.hasOwnProperty.call(CONTAS, c)) return; store.set('cbConta', c); location.reload(); }

  /* ---- libs vendoradas sob demanda (sempre de web/vendor, nunca de CDN) ---- */
  var libs = {};
  function lib(arquivo, global) {
    if (window[global]) return Promise.resolve(true);
    if (libs[arquivo]) return libs[arquivo];
    return (libs[arquivo] = new Promise(function (res) {
      var s = document.createElement('script'); s.src = 'vendor/' + arquivo;
      s.onload = function () { res(!!window[global]); };
      s.onerror = function () { libs[arquivo] = null; res(false); };
      document.head.appendChild(s);
    }));
  }

  /* Expectativa em R: a série sobre `risco_abertura` (denominador gravado na abertura e que não se move) é a
     honesta; a `expectancia_r` antiga divide pelo stop depois do trailing e sai enviesada para PARECER
     melhor (db.metricas, [F-2]). A tela mostrava a antiga. Sem trade com risco gravado, "—" e não "+0,00R":
     zero é medição, ausência não é. */
  function expR(m) {
    m = m || {};
    if (m.n_r_ab) return { v: m.expectancia_r_ab, sqn: m.sqn_r_ab, n: m.n_r_ab, txt: fmt.r(m.expectancia_r_ab) };
    return { v: 0, sqn: null, n: 0, txt: '—' };
  }

  /* Lightweight-Charts em pt-BR e no relógio de São Paulo. Sem isso o gráfico era o único lugar da tela
     com ponto decimal ("1.0232" ao lado de "1,023") e com hora UTC (3 h adiantada em relação ao
     resto do app, que é todo em hora de SP). O tempo das velas continua epoch UTC: só o RÓTULO muda.
     Uso: createChart(el, Object.assign(opts, { localization: L.localization })) e
     timeScale.tickMarkFormatter = L.tick. */
  function lwcLocal(precoFmt) {
    var tz = 'America/Sao_Paulo', mk = function (o) { try { return new Intl.DateTimeFormat('pt-BR', Object.assign({ timeZone: tz }, o)); } catch (e) { return new Intl.DateTimeFormat('pt-BR', o); } };
    var fHora = mk({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }), fDia = mk({ day: '2-digit', month: '2-digit' }),
      fMes = mk({ month: 'short' }), fAno = mk({ year: 'numeric' }), fTudo = mk({ day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    var dt = function (t) { return typeof t === 'number' ? new Date(t * 1000) : (t && t.year ? new Date(Date.UTC(t.year, t.month - 1, t.day, 12)) : new Date(t)); };
    return {
      localization: { locale: 'pt-BR', priceFormatter: precoFmt || fmt.px, timeFormatter: function (t) { return fTudo.format(dt(t)).replace(',', ''); } },
      /* tickMarkType: 0 ano · 1 mês · 2 dia · 3 hora · 4 hora com segundos */
      tick: function (t, tipo) { var d = dt(t); return tipo === 0 ? fAno.format(d) : tipo === 1 ? fMes.format(d).replace('.', '') : tipo === 2 ? fDia.format(d) : fHora.format(d); }
    };
  }

  /* Cores das paletas para quem só aceita string (canvas, lightweight-charts): lidas do :root na hora. */
  function cor(nome) { return getComputedStyle(root).getPropertyValue('--' + nome).trim(); }
  function rgba(nome, a) { return 'rgba(' + cor(nome + '-rgb') + ',' + a + ')'; }

  window.APX = {
    STATIC: STATIC, RM: RM, CONTA: CONTA, CONTAS: CONTAS, NOME_CONTA: CONTAS[CONTA].nome, PAPEL_CONTA: CONTAS[CONTA].papel, modo: modo,
    API: API, store: store, fmt: fmt, esc: esc,
    ts: ts, dia: dia, ddmm: ddmm, hhmm: hhmm, idade: idade, hoje: hoje,
    on: on, off: off, emit: emit, toast: toast,
    api: api, apiFetch: apiFetch, apiConta: apiConta, erroTxt: erroTxt, saude: saude,
    carregar: carregar, iniciar: iniciar, parar: parar, sair: sair, trocaConta: trocaConta,
    get estado() { return estado; }, get online() { return online; },
    lib: lib, cor: cor, rgba: rgba, lwcLocal: lwcLocal, expR: expR,
    _gateEntrar: gateEntrar, _gateAbre: gateAbre
  };
})();
