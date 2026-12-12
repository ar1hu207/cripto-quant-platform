/* Apollux · a cena 3D da aba Motor: a árvore de decisão em pontos (canvas 2D com projeção própria,
   sem biblioteca). Nó = nuvem de pontos com a forma do tipo (losango = portão, cubo = cálculo, anel
   = anotação, esfera = modelo/estado). Duas populações percorrem os ramos: a de FUNDO, que reparte
   pelos pesos de cada ramo (pesos vivos do funil quando a conta tem medição), e a dos sinais REAIS,
   um ponto por sinal gravado, que faz o caminho que o sinal fez e para no nó onde ele parou.
   Cor é sempre token da paleta lido do :root (relido a cada ~1,5 s: a paleta troca sem recarregar). */
(function () {
  'use strict';
  var M = window.APXMotor = window.APXMotor || {};
  M.cena = function (canvas, D, cb) {
    var ctx = canvas.getContext('2d');
    var DPR = Math.min(2, window.devicePixelRatio || 1);
    var W = 1, H = 1, insetR = 0, insetB = 0, nodes = null, esc = 1, emCasa = true, goal = null;
    /* Enquadra a árvore no espaço livre (a área do canvas menos o painel): procura a distância em que
       todos os nós, com folga para o rótulo, cabem na tela em toda a oscilação automática da câmera.
       `esc` escala também os voos das fases e da seleção, para o zoom relativo ser o mesmo. */
    function encaixa() {
      var aw = W - insetR, ah = H - insetB, Fz = Math.max(260, Math.min(aw, ah * 1.6)), cx = aw / 2, cy = ah / 2 + (insetR ? 30 : 10);
      var cp1 = Math.cos(0.28), sp1 = Math.sin(0.28);
      function cabe(dist) {
        for (var yi = -1; yi <= 1; yi++) {
          var yw = -0.22 + yi * 0.2, c1 = Math.cos(yw), s1 = Math.sin(yw);
          for (var i = 0; i < nodes.length; i++) {
            var n = nodes[i]; if (n.d.kind === 'folha') continue;
            var x = n.x - D.home[0], y = n.y - D.home[1], z = n.z - D.home[2];
            var x1 = x * c1 - z * s1, z1 = x * s1 + z * c1, y2 = y * cp1 - z1 * sp1, z2 = y * sp1 + z1 * cp1 + dist;
            if (z2 < 30) return false;
            var sc = Fz / z2, px = cx + x1 * sc, py = cy - y2 * sc, rx = (n.k.r + 70) * sc, ry = (n.k.r + 34) * sc;
            if (px - rx < 16 || px + rx > aw - 16 || py - ry < 16 || py + ry > ah - 16) return false;
          }
        }
        return true;
      }
      var d = 500; while (d < 8000 && !cabe(d)) d *= 1.05;
      esc = d / D.homeDist;
    }
    var reduce = !!(window.APX && APX.RM);
    var TAU = Math.PI * 2;
    function clamp(v, a, b) { return v < a ? a : v > b ? b : v; }
    function resize() {
      var r = canvas.getBoundingClientRect();
      W = Math.max(1, r.width); H = Math.max(1, r.height);
      canvas.width = Math.round(W * DPR); canvas.height = Math.round(H * DPR);
      var ins = cb && cb.inset ? cb.inset(W, H) : [0, 0];
      insetR = ins[0]; insetB = ins[1];
      if (nodes) { encaixa(); if (emCasa) goal.dist = D.homeDist * esc; }
    }
    var ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(resize) : null;
    if (ro) ro.observe(canvas); else window.addEventListener('resize', resize);
    resize();

    var C = {}, FM = 'monospace', FU = 'sans-serif';
    function rgbDe(nome) {
      var v = getComputedStyle(document.documentElement).getPropertyValue('--' + nome).trim(), m;
      if ((m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(v))) {
        var h = m[1].length === 3 ? m[1].replace(/./g, '$&$&') : m[1];
        return [0, 2, 4].map(function (i) { return parseInt(h.substr(i, 2), 16); }).join(',');
      }
      if ((m = /(\d+)\D+(\d+)\D+(\d+)/.exec(v))) return m[1] + ',' + m[2] + ',' + m[3];
      return C.txt || '200,200,200';
    }
    function paleta() {
      ['bg', 'txt', 'txt2', 'mute', 'info', 'accent', 'pos', 'neg', 'warn'].forEach(function (k) { C[k] = rgbDe(k); });
      var cs = getComputedStyle(document.documentElement);
      FM = cs.getPropertyValue('--f-mono').trim() || 'monospace'; FU = cs.getPropertyValue('--f-ui').trim() || 'sans-serif';
    }
    paleta();

    var seed = 7;
    function rnd() {
      seed = seed + 0x6D2B79F5 | 0;
      var t = Math.imul(seed ^ seed >>> 15, 1 | seed);
      t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
      return ((t ^ t >>> 14) >>> 0) / 4294967296;
    }

    // ------------------------------------------------------------ nós
    var K = D.kinds, byId = {};
    nodes = [];
    D.nodes.forEach(function (d) {
      var k = K[d.kind], r = k.r, pts = [], i, n;
      if (d.kind === 'portao') {                     // losango (octaedro), o símbolo de decisão
        n = 220;
        for (i = 0; i < n; i++) {
          var a = rnd() * 2 - 1, b = rnd() * 2 - 1, c = rnd() * 2 - 1, s = Math.abs(a) + Math.abs(b) + Math.abs(c) || 1;
          pts.push(a / s * r, b / s * r * 1.25, c / s * r);
        }
        for (i = 0; i < 6; i++) {                    // as seis pontas
          var ax = [[1, 0, 0], [-1, 0, 0], [0, 1.25, 0], [0, -1.25, 0], [0, 0, 1], [0, 0, -1]][i];
          pts.push(ax[0] * r, ax[1] * r, ax[2] * r);
        }
      } else if (d.kind === 'calc') {                // cubo
        n = 260;
        for (i = 0; i < n; i++) {
          var f = (rnd() * 6) | 0, u = rnd() * 2 - 1, v = rnd() * 2 - 1, sg = f & 1 ? 1 : -1, x, y, z;
          if (f < 2) { x = sg; y = u; z = v; } else if (f < 4) { y = sg; x = u; z = v; } else { z = sg; x = u; y = v; }
          pts.push(x * r * 0.8, y * r * 0.8, z * r * 0.8);
        }
      } else if (d.kind === 'anota') {               // anel
        n = 260;
        for (i = 0; i < n; i++) {
          var g = rnd() * TAU, h = rnd() * TAU, rr = r + 6 * Math.cos(h);
          pts.push(Math.cos(g) * rr, 6 * Math.sin(h), Math.sin(g) * rr);
        }
      } else {                                       // esfera de Fibonacci
        n = d.kind === 'folha' ? 26 : d.kind === 'sai' ? 120 : d.kind === 'off' ? 140 : 300;
        var GA = Math.PI * (3 - Math.sqrt(5));
        for (i = 0; i < n; i++) {
          var yy = 1 - (i + 0.5) / n * 2, rad = Math.sqrt(1 - yy * yy), th = i * GA;
          pts.push(Math.cos(th) * rad * r, yy * r, Math.sin(th) * rad * r);
        }
      }
      var no = { d: d, id: d.id, k: k, est: null, pts: new Float32Array(pts), n: pts.length / 3, x: d.p[0], y: d.p[1], z: d.p[2],
        hov: 0, flash: 0, sx: 0, sy: 0, ss: 0, vis: false, bars: null, ph: rnd() * TAU };
      if (d.pesos) {                                 // pesos: barras radiais no plano xz
        var mx = 0; d.pesos.forEach(function (p) { mx = Math.max(mx, p[1]); });
        var nb = d.pesos.length, full = nb > 8, bars = [];
        d.pesos.forEach(function (p, j) {
          var ang = full ? (j / nb) * TAU - Math.PI / 2 : (-Math.PI / 2) + (j - (nb - 1) / 2) * 0.42;
          var len = 12 + 88 * p[1] / mx, r0 = r + 10, q = [];
          var m = Math.max(6, Math.round(len / 3.2));
          for (var t2 = 0; t2 < m; t2++) {
            var rr2 = r0 + len * t2 / (m - 1);
            q.push(Math.cos(ang) * rr2, (rnd() - 0.5) * 3, Math.sin(ang) * rr2);
          }
          bars.push({ nome: p[0], v: p[1], ang: ang, tip: r0 + len, pts: new Float32Array(q) });
        });
        no.bars = bars;
      }
      byId[d.id] = no; nodes.push(no);
    });

    // rótulos dos portões e contas alternam em cima / embaixo, por fileira, na ordem do fluxo
    var alt = {};
    nodes.filter(function (n) { return n.d.kind === 'portao' || n.d.kind === 'calc'; })
      .forEach(function (n) { var key = n.y + '|' + n.z; alt[key] = (alt[key] || 0) + 1; n.below = alt[key] % 2 === 0; });

    // ------------------------------------------------------------ ramos
    var edges = [], outs = {}, par = {};
    D.edges.forEach(function (e) {
      var a = byId[e[0]], b = byId[e[1]];
      if (!a || !b) return;
      var tipo = e[2], p0 = [a.x, a.y, a.z], p2 = [b.x, b.y, b.z], p1;
      if (tipo === 'n') p1 = [a.x + 8, (a.y + b.y) / 2 + 30, a.z];
      else if (tipo === 'a') p1 = [(a.x + b.x) / 2 + 40, (a.y + b.y) / 2, (a.z + b.z) / 2 + 30];
      else if (Math.abs(a.y - b.y) > 300) p1 = [Math.max(a.x, b.x) + 170, (a.y + b.y) / 2, (a.z + b.z) / 2];
      else p1 = [(a.x + b.x) / 2, (a.y + b.y) / 2 + Math.abs(a.z - b.z) * 0.25 + Math.abs(a.y - b.y) * 0.1, (a.z + b.z) / 2];
      var len = Math.hypot(p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]);
      var ed = { a: a, b: b, tipo: tipo, w: tipo === 'f' ? e[3] : tipo === 's' ? 0.72 : tipo === 'n' ? 0.28 : 0,
        p0: p0, p1: p1, p2: p2, len: len, dots: [] };
      ed.w0 = ed.w;
      var nd = Math.max(6, Math.round(len / (tipo === 'a' ? 14 : 10)));
      for (var i = 1; i < nd; i++) ed.dots.push(i / nd);
      edges.push(ed); par[a.id + '>' + b.id] = ed;
      if (tipo !== 'a') (outs[a.id] = outs[a.id] || []).push(ed);
    });
    function bez(ed, u, o) {
      var v = 1 - u;
      o[0] = v * v * ed.p0[0] + 2 * v * u * ed.p1[0] + u * u * ed.p2[0];
      o[1] = v * v * ed.p0[1] + 2 * v * u * ed.p1[1] + u * u * ed.p2[1];
      o[2] = v * v * ed.p0[2] + 2 * v * u * ed.p1[2] + u * u * ed.p2[2];
    }
    function escolhe(id) {
      var L = outs[id]; if (!L || !L.length) return null;
      var s = 0, i; for (i = 0; i < L.length; i++) s += L[i].w;
      var r = rnd() * s;
      for (i = 0; i < L.length; i++) { r -= L[i].w; if (r <= 0) return L[i]; }
      return L[L.length - 1];
    }
    // partículas que percorrem a árvore: em cada portão, "sim" segue e "não" cai
    var AG = [], NAG = reduce ? 60 : 170;
    function nasce(ag) { ag.e = escolhe('vela'); ag.u = 0; if (!ag.e) return; ag.v = 150 + rnd() * 70; ag.fade = 1; }
    for (var q = 0; q < NAG; q++) { var ag = {}; nasce(ag); ag.u = rnd(); AG.push(ag); }
    var ANOT = edges.filter(function (e) { return e.tipo === 'a'; }).map(function (e) { return { e: e, us: [rnd(), rnd(), rnd(), rnd(), rnd(), rnd()] }; });

    // ------------------------------------------------------------ câmera
    encaixa();
    var cam = { yaw: -0.22, pitch: 0.28, dist: D.homeDist * esc + 900, tx: D.home[0], ty: D.home[1], tz: D.home[2] };
    goal = { yaw: -0.22, pitch: 0.28, dist: D.homeDist * esc, tx: D.home[0], ty: D.home[1], tz: D.home[2] };
    var cyw, syw, cp, spt, F, CX, CYs, PX = 0, PY = 0, PZ = 0;
    function setup() {
      cyw = Math.cos(cam.yaw); syw = Math.sin(cam.yaw); cp = Math.cos(cam.pitch); spt = Math.sin(cam.pitch);
      var aw = W - insetR, ah = H - insetB;
      F = Math.max(260, Math.min(aw * 1.0, ah * 1.6));
      CX = aw / 2; CYs = ah / 2 + (insetR ? 30 : 10);
    }
    function proj(x, y, z) {
      x -= cam.tx; y -= cam.ty; z -= cam.tz;
      var x1 = x * cyw - z * syw, z1 = x * syw + z * cyw;
      var y2 = y * cp - z1 * spt, z2 = y * spt + z1 * cp + cam.dist;
      PZ = z2;
      if (z2 < 30) return 0;
      var s = F / z2; PX = CX + x1 * s; PY = CYs - y2 * s; return s;
    }

    // ------------------------------------------------------------ interação
    var hovId = null, selId = null, dragging = false, moved = 0, lx = 0, ly = 0, lastUser = -1e9;
    function hit(mx, my) {
      var best = null, bd = 1e9;
      for (var i = 0; i < nodes.length; i++) {
        var n = nodes[i]; if (!n.vis) continue;
        var rr = Math.max(12, n.k.r * n.ss + 6), dx = n.sx - mx, dy = n.sy - my, dd = dx * dx + dy * dy;
        if (dd < rr * rr && dd < bd) { bd = dd; best = n.id; }
      }
      return best;
    }
    function voa(x, y, z, dist) { goal.tx = x; goal.ty = y; goal.tz = z; goal.dist = dist; }
    function select(id, fromUser) {
      selId = id && byId[id] ? id : null;
      if (selId) {
        var n = byId[selId];
        emCasa = false;
        voa(n.x, n.y, n.z, Math.max(1, esc) * (n.bars ? (n.bars.length > 8 ? 760 : 640) : n.d.kind === 'folha' ? 520 : 560));
        goal.pitch = n.bars ? 1.0 : 0.28;            // pesos: olha de cima para os raios se abrirem
      } else { emCasa = true; voa(D.home[0], D.home[1], D.home[2], D.homeDist * esc); goal.pitch = 0.28; }
      if (fromUser && cb && cb.select) cb.select(selId);
    }
    function fase(f) {
      selId = null;
      var F2 = D.fases.filter(function (x) { return x.n === f; })[0];
      goal.pitch = 0.28;
      emCasa = !F2;
      if (F2) voa(F2.foco[0], F2.foco[1], F2.foco[2], F2.dist * Math.max(1, esc) * 1.12);
      else voa(D.home[0], D.home[1], D.home[2], D.homeDist * esc);
      lastUser = performance.now();
    }
    function pos(e) { var r = canvas.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top]; }
    function onDown(e) { dragging = true; moved = 0; lx = e.clientX; ly = e.clientY; try { canvas.setPointerCapture(e.pointerId); } catch (x) {} }
    function onMove(e) {
      if (dragging) {
        var dx = e.clientX - lx, dy = e.clientY - ly;
        moved += Math.abs(dx) + Math.abs(dy); lx = e.clientX; ly = e.clientY;
        if (moved > 4) {
          goal.yaw += dx * 0.005; goal.pitch = clamp(goal.pitch + dy * 0.004, -1.3, 1.3);
          cam.yaw = goal.yaw; cam.pitch = goal.pitch; lastUser = performance.now(); canvas.style.cursor = 'grabbing';
        }
        return;
      }
      var m = pos(e), h = hit(m[0], m[1]);
      if (h !== hovId) { hovId = h; canvas.style.cursor = h ? 'pointer' : 'grab'; }
    }
    function onUp(e) {
      if (!dragging) return;
      dragging = false; canvas.style.cursor = hovId ? 'pointer' : 'grab';
      if (moved <= 4) { var m = pos(e); select(hit(m[0], m[1]), true); }
    }
    function onLeave() { if (!dragging) hovId = null; }
    function onWheel(e) { e.preventDefault(); emCasa = false; goal.dist = clamp(goal.dist * Math.exp(e.deltaY * 0.0011), 260, 4200); lastUser = performance.now(); }
    canvas.addEventListener('pointerdown', onDown); canvas.addEventListener('pointermove', onMove);
    canvas.addEventListener('pointerup', onUp); canvas.addEventListener('pointercancel', onUp);
    canvas.addEventListener('pointerleave', onLeave); canvas.addEventListener('wheel', onWheel, { passive: false });
    canvas.style.cursor = 'grab'; canvas.style.touchAction = 'none';

    // ------------------------------------------------------------ quadro
    var last = performance.now(), t = 0, raf = 0, alive = true;
    var tmp = [0, 0, 0], nq = 0;
    function rgba(c, al) { return 'rgba(' + c + ',' + clamp(al, 0, 1).toFixed(3) + ')'; }
    var NIV = { pos: 'pos', warn: 'warn', neg: 'neg', mute: 'mute' };
    var KPRI = { hub: 16, modelo: 15, ml: 15, entrada: 13, portao: 12, calc: 12, feat: 10, anota: 10, sai: 9, off: 7, folha: 0 };
    function foco(n) { return n.id === selId || n.id === hovId; }
    function ligado(n) {                                   // a folha aparece quando o pai está em foco
      return n.d.pai && (n.d.pai === selId || n.d.pai === hovId);
    }

    function frame(now) {
      if (!alive) return;
      var dt = Math.min(0.05, (now - last) / 1000); last = now;
      t += dt;
      if (++nq % 90 === 0) paleta();
      if (!dragging && !selId && now - lastUser > 8000) goal.yaw = -0.22 + Math.sin(t * 0.08) * 0.2;
      var k = 1 - Math.pow(0.02, dt);
      cam.yaw += (goal.yaw - cam.yaw) * k; cam.pitch += (goal.pitch - cam.pitch) * k; cam.dist += (goal.dist - cam.dist) * k;
      cam.tx += (goal.tx - cam.tx) * k; cam.ty += (goal.ty - cam.ty) * k; cam.tz += (goal.tz - cam.tz) * k;
      setup();
      ctx.setTransform(DPR, 0, 0, DPR, 0, 0);
      ctx.globalCompositeOperation = 'source-over';
      ctx.fillStyle = 'rgb(' + C.bg + ')'; ctx.fillRect(0, 0, W, H);
      ctx.globalCompositeOperation = 'lighter';
      var dimAll = !!selId;
      var selN = selId ? byId[selId] : null;
      function realce(n) {                                 // o nó selecionado e seus vizinhos ficam acesos
        if (!selN) return 1;
        if (n === selN) return 1;
        for (var i = 0; i < edges.length; i++) {
          var e = edges[i];
          if ((e.a === selN && e.b === n) || (e.b === selN && e.a === n)) return 0.75;
        }
        return 0.28;
      }

      // ramos (trilha pontilhada)
      for (var ei = 0; ei < edges.length; ei++) {
        var ed = edges[ei];
        var hl = selN && (ed.a === selN || ed.b === selN) ? 1 : dimAll ? 0.3 : 1;
        var col = ed.tipo === 'n' ? C.neg : ed.tipo === 'a' ? C.accent : C.txt2;
        if (ed.w === 0 && ed.tipo !== 'a') hl *= 0.35;
        var al = (ed.tipo === 'n' ? 0.2 : 0.28) * hl;
        if (ed.tipo === 'n' && !(foco(ed.a) || foco(ed.b))) al *= 0.6;
        ctx.fillStyle = rgba(col, al);
        for (var di = 0; di < ed.dots.length; di++) {
          bez(ed, ed.dots[di], tmp);
          var s = proj(tmp[0], tmp[1], tmp[2]);
          if (s) { var z0 = clamp(s * 2.2, 0.7, 1.8); ctx.fillRect(PX, PY, z0, z0); }
        }
      }

      // nós
      for (var ni = 0; ni < nodes.length; ni++) {
        var n = nodes[ni], d = n.d;
        var tg = foco(n) || ligado(n) ? 1 : 0;
        n.hov += (tg - n.hov) * Math.min(1, dt * 6);
        n.flash = Math.max(0, n.flash - dt * 2.2);
        var sc = proj(n.x, n.y, n.z);
        n.vis = !!sc; n.sx = PX; n.sy = PY; n.ss = sc;
        if (!sc) continue;
        if (d.kind === 'folha' && !tg && dimAll) { n.vis = false; continue; }
        var desl = n.est && n.est.off, base = d.kind === 'folha' ? 0.35 : d.kind === 'off' || desl ? 0.26 : d.kind === 'anota' ? 0.5 : 0.78;
        var a2 = base * realce(n) * (1 + n.hov * 0.6) + n.flash * 0.35;
        ctx.fillStyle = rgba(desl ? C.mute : C[n.k.tok] || C.txt, a2);
        var sp = t * 0.25 + n.ph, cs = Math.cos(sp), sn = Math.sin(sp), br = 1 + Math.sin(t * 1.6 + n.ph) * 0.03 + n.flash * 0.08;
        var P = n.pts;
        for (var j = 0; j < n.n; j++) {
          var px = P[j * 3] * br, py = P[j * 3 + 1] * br, pz = P[j * 3 + 2] * br;
          var rx = px * cs - pz * sn, rz = px * sn + pz * cs;
          var s2 = proj(n.x + rx, n.y + py, n.z + rz);
          if (!s2) continue;
          var zz = clamp(s2 * 2.4, 0.7, 2.4);
          ctx.fillRect(PX, PY, zz, zz);
        }
        // barras dos pesos
        if (n.bars) {
          var ab = (0.5 + n.hov * 0.5) * realce(n);
          ctx.fillStyle = rgba(d.kind === 'ml' ? C.accent : C.warn, ab);
          for (var bi = 0; bi < n.bars.length; bi++) {
            var B = n.bars[bi].pts, grow = 0.9 + 0.1 * Math.sin(t * 2 + bi);
            for (var bj = 0; bj < B.length; bj += 3) {
              var s3 = proj(n.x + B[bj] * grow, n.y + B[bj + 1], n.z + B[bj + 2] * grow);
              if (s3) { var z3 = clamp(s3 * 2.6, 0.8, 2.4); ctx.fillRect(PX, PY, z3, z3); }
            }
          }
        }
        // halo do estado vivo: verde funciona, amarelo gargalo, vermelho parado, cinza sem medição
        if (n.est && NIV[n.est.nivel]) {
          var cr = C[n.est.nivel], rr3 = n.k.r + 12, pul = n.est.nivel === 'neg' ? 0.25 * Math.sin(t * 5) : 0;
          ctx.fillStyle = rgba(cr, (n.est.nivel === 'mute' ? 0.35 : 0.75 + pul) * (dimAll && selId !== n.id ? 0.45 : 1));
          var nh = n.est.nivel === 'mute' ? 18 : 44;
          for (var h = 0; h < nh; h++) {
            var ga = h / nh * TAU + t * 0.4;
            if (proj(n.x + Math.cos(ga) * rr3, n.y, n.z + Math.sin(ga) * rr3)) ctx.fillRect(PX - 0.9, PY - 0.9, 1.8, 1.8);
          }
        }
      }

      // partículas que percorrem a árvore
      for (var ai = 0; ai < AG.length; ai++) {
        var A = AG[ai];
        if (!A.e) nasce(A);
        if (!A.e) continue;
        A.u += A.v * dt * (reduce ? 0.35 : 1) / Math.max(40, A.e.len);
        if (A.u >= 1) {
          var bN = A.e.b;
          if (A.e.tipo === 's') bN.flash = Math.min(1, bN.flash + 0.25);
          var nx = escolhe(bN.id);
          if (!nx) { nasce(A); continue; }
          A.e = nx; A.u = 0;
        }
        bez(A.e, A.u, tmp);
        if (!proj(tmp[0], tmp[1], tmp[2])) continue;
        var queda = A.e.tipo === 'n', fim = !outs[A.e.b.id];
        var fa = fim ? clamp((1 - A.u) * 4, 0, 1) : 1;
        var hl2 = selN && (A.e.a === selN || A.e.b === selN) ? 1 : dimAll ? 0.35 : 1;
        ctx.fillStyle = queda ? rgba(C.neg, 0.45 * fa * hl2) : rgba(C.txt, 0.4 * fa * hl2);
        ctx.fillRect(PX - 0.8, PY - 0.8, 1.7, 1.7);
      }
      // fluxo das anotações (roxo)
      ctx.fillStyle = rgba(C.accent, dimAll ? 0.3 : 0.6);
      ANOT.forEach(function (o) {
        for (var i = 0; i < o.us.length; i++) {
          o.us[i] = (o.us[i] + dt * 90 / o.e.len) % 1;
          bez(o.e, o.us[i], tmp);
          if (proj(tmp[0], tmp[1], tmp[2])) ctx.fillRect(PX - 1, PY - 1, 1.8, 1.8);
        }
      });

      // sinais REAIS: cada um percorre o caminho que fez e para no nó onde parou
      var rotReais = [];
      for (var ri = REAIS.length - 1; ri >= 0; ri--) {
        var S = REAIS[ri];
        if (S.espera > 0) { S.espera -= dt; continue; }
        if (S.i < S.eds.length) {
          var E2 = S.eds[S.i];
          S.u += (reduce ? 120 : 330) * dt / Math.max(40, E2.len);
          if (S.u >= 1) { E2.b.flash = Math.min(1, E2.b.flash + 0.5); S.i++; S.u = 0; }
        } else S.fim += dt;
        if (S.fim > S.dura) { REAIS.splice(ri, 1); continue; }
        var E3 = S.eds[Math.min(S.i, S.eds.length - 1)];
        if (!E3) { REAIS.splice(ri, 1); continue; }
        bez(E3, S.i < S.eds.length ? S.u : 1, tmp);
        var s5 = proj(tmp[0], tmp[1], tmp[2]);
        if (!s5) continue;
        var fade = S.fim > S.dura - 1.5 ? clamp((S.dura - S.fim) / 1.5, 0, 1) : 1;
        var cR = C[S.cor] || C.accent, rad = clamp(s5 * 6, 2.6, 5);
        ctx.fillStyle = rgba(cR, 0.18 * fade); ctx.beginPath(); ctx.arc(PX, PY, rad * 2.6, 0, TAU); ctx.fill();
        ctx.fillStyle = rgba(cR, 0.95 * fade); ctx.beginPath(); ctx.arc(PX, PY, rad, 0, TAU); ctx.fill();
        rotReais.push([PX, PY - rad - 6, S.rot, cR, fade, S.id === focoSinal]);
      }

      // rótulos
      ctx.globalCompositeOperation = 'source-over';
      ctx.textAlign = 'center'; ctx.textBaseline = 'alphabetic';
      var ord = nodes.filter(function (n) { return n.vis; }).sort(function (a, b) {
        return (foco(b) ? 100 : 0) + (ligado(b) ? 50 : 0) + KPRI[b.d.kind] - (foco(a) ? 100 : 0) - (ligado(a) ? 50 : 0) - KPRI[a.d.kind];
      });
      var boxes = [];
      function livre(bx) {
        for (var i = 0; i < boxes.length; i++) {
          var o = boxes[i];
          if (bx[0] < o[2] && bx[2] > o[0] && bx[1] < o[3] && bx[3] > o[1]) return false;
        }
        return true;
      }
      ord.forEach(function (n) {
        var d = n.d, fo = foco(n), lg = ligado(n);
        if (d.kind === 'folha' && !fo && !lg) return;
        var below = d.kind === 'folha' || n.below, bdg = n.est && n.est.badge;
        var curto = (d.kind === 'portao' || d.kind === 'calc') && !fo && d.rule;   // só a regra
        var off = (n.k.r * n.ss) + 8 + (n.est && NIV[n.est.nivel] ? 8 * n.ss * 3 : 0);
        var lx2 = n.sx, ly2 = below ? n.sy + off + 12 : n.sy - off - (d.rule && !curto ? 14 : 2);
        if (curto) {
          ctx.font = '500 10.5px ' + FM;
          var wc = Math.max(ctx.measureText(d.rule).width, bdg ? ctx.measureText(bdg).width : 0) + 6, bc = [lx2 - wc / 2, ly2 - 11, lx2 + wc / 2, ly2 + (bdg ? 16 : 3)];
          if (!livre(bc)) return;
          boxes.push(bc);
          var ac = (dimAll && realce(n) < 0.5) ? 0.35 : 0.95;
          ctx.fillStyle = rgba(n.est && n.est.off ? C.mute : d.kind === 'portao' ? C.info : C.txt2, ac);
          ctx.fillText(d.rule, lx2, ly2);
          if (bdg) { ctx.font = '600 10.5px ' + FM; ctx.fillStyle = rgba(C[n.est.nivel] || C.txt2, ac); ctx.fillText(bdg, lx2, ly2 + 13); }
          return;
        }
        ctx.font = '600 12.5px ' + FU;
        var w1 = ctx.measureText(d.t).width;
        ctx.font = '500 10px ' + FM;
        var w2 = Math.max(d.rule ? ctx.measureText(d.rule).width : 0, bdg ? ctx.measureText(bdg).width : 0);
        var w = Math.max(w1, w2) + 6;
        var bx = [lx2 - w / 2, ly2 - 13, lx2 + w / 2, ly2 + (d.rule ? 16 : 4) + (bdg ? 13 : 0)];
        if (!fo && !lg && !livre(bx)) return;
        boxes.push(bx);
        var a3 = (dimAll && !fo && !lg && realce(n) < 0.5) ? 0.35 : 0.95;
        ctx.font = '600 12.5px ' + FU;
        ctx.fillStyle = rgba(d.kind === 'folha' ? C.neg : d.kind === 'off' || (n.est && n.est.off) ? C.mute : C.txt, a3);
        ctx.fillText(d.t, lx2, ly2);
        var ly3 = ly2;
        if (d.rule) {
          ly3 += 13;
          ctx.font = '500 10px ' + FM;
          ctx.fillStyle = rgba(d.kind === 'portao' ? C.info : C.txt2, a3 * 0.95);
          ctx.fillText(d.rule, lx2, ly3);
        }
        if (bdg) {
          ctx.font = '600 10.5px ' + FM;
          ctx.fillStyle = rgba(C[n.est.nivel] || C.txt2, a3);
          ctx.fillText(bdg, lx2, ly3 + 13);
        }
      });
      // nomes das barras do nó em foco
      var fn = selN || (hovId ? byId[hovId] : null);
      if (fn && fn.bars && fn.hov > 0.3) {
        var lim = fn.bars.length > 8 ? 9 : fn.bars.length;
        ctx.font = '500 10.5px ' + FM;
        for (var bi2 = 0; bi2 < lim; bi2++) {
          var Bb = fn.bars[bi2];
          if (!proj(fn.x + Math.cos(Bb.ang) * (Bb.tip + 14), fn.y, fn.z + Math.sin(Bb.ang) * (Bb.tip + 14))) continue;
          ctx.textAlign = Math.cos(Bb.ang) < -0.2 ? 'right' : Math.cos(Bb.ang) > 0.2 ? 'left' : 'center';
          ctx.fillStyle = rgba(fn.d.kind === 'ml' ? C.accent : C.warn, fn.hov);
          var val = fn.d.kind === 'ml' ? String(Bb.v).replace('.', ',') + '%' : String(Bb.v);
          ctx.fillText(val + ' · ' + Bb.nome, PX, PY + 4);
        }
        ctx.textAlign = 'center';
      }
      // rótulos dos sinais reais por cima de tudo (o em foco sempre; os outros se couberem)
      ctx.font = '600 10.5px ' + FM;
      rotReais.sort(function (a, b) { return (b[5] ? 1 : 0) - (a[5] ? 1 : 0); }).forEach(function (r) {
        var wr = ctx.measureText(r[2]).width + 8, br2 = [r[0] - wr / 2, r[1] - 11, r[0] + wr / 2, r[1] + 3];
        if (!r[5] && !livre(br2)) return;
        boxes.push(br2);
        ctx.fillStyle = rgba(C.bg, 0.7 * r[4]); ctx.fillRect(br2[0], br2[1], wr, 14);
        ctx.fillStyle = rgba(r[3], r[4]); ctx.fillText(r[2], r[0], r[1]);
      });
      raf = requestAnimationFrame(frame);
    }
    raf = requestAnimationFrame(frame);
    /* sinal real: `caminho` = ids dos nós na ordem; nó sem aresta até o seguinte é pulado */
    var REAIS = [], focoSinal = null;
    function lanca(s) {
      var eds = [];
      for (var i = 1; i < s.caminho.length; i++) { var e = par[s.caminho[i - 1] + '>' + s.caminho[i]]; if (e) eds.push(e); }
      if (!eds.length) return;
      for (var j = REAIS.length - 1; j >= 0; j--) if (REAIS[j].id === s.id) REAIS.splice(j, 1);
      if (REAIS.length > 60) REAIS.shift();
      REAIS.push({ id: s.id, eds: eds, i: 0, u: 0, fim: 0, espera: s.atraso || 0, dura: s.dura || 9, rot: s.rotulo, cor: s.cor });
    }
    return {
      select: function (id) { select(id, false); },
      fase: fase,
      lanca: lanca,
      focoSinal: function (id) { focoSinal = id; },
      ajusta: resize,
      estado: function (id, est) { if (byId[id]) byId[id].est = est; },
      peso: function (a, b, w) { var e = par[a + '>' + b]; if (e && e.tipo !== 'a') e.w = Math.max(0, w); },
      pesoPadrao: function (a, b) { var e = par[a + '>' + b]; return e ? e.w0 : null; },
      destroy: function () {
        alive = false; cancelAnimationFrame(raf);
        if (ro) ro.disconnect(); else window.removeEventListener('resize', resize);
        canvas.removeEventListener('pointerdown', onDown); canvas.removeEventListener('pointermove', onMove);
        canvas.removeEventListener('pointerup', onUp); canvas.removeEventListener('pointercancel', onUp);
        canvas.removeEventListener('pointerleave', onLeave); canvas.removeEventListener('wheel', onWheel);
      }
    };
  };
})();
