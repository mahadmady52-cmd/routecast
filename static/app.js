/* ROUTECAST front-end core. Talks to the Flask API; all algorithm work happens server-side.
 * Feature modules in static/js/ plug in through window.RC (modes, renderers, events). */
(() => {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const key = (a, b) => [a, b].sort().join('~');

  const C = {
    node: '#1d2b4a', nodeBorder: '#4b6199', text: '#e6ecf8', edge: '#4b6199',
    amber: '#fbbf24', green: '#4ade80', red: '#f87171', blue: '#60a5fa', accent: '#2dd4bf', panel: '#111a2e',
  };
  const MODE_COLOR = { none: C.red, split: C.amber, poison: C.green, ls: C.blue };
  const MODE_NAME = { none: 'No loop prevention', split: 'Split horizon', poison: 'Poison reverse', ls: 'Link-state (OSPF-style)' };
  const PROTOCOLS = ['ls', 'none', 'split', 'poison'];
  /** A loss rate (0-1) as a percentage; small non-zero values keep a decimal so they never read as 0%. */
  const pct = (v) => { const p = v * 100; return (p > 0 && p < 9.95 ? p.toFixed(1) : Math.round(p)) + '%'; };

  const S = {
    mode: 'dijkstra', INF: 32, samples: {}, nodes: new vis.DataSet(), edges: new vis.DataSet(), net: null,
    view: null,            // 'dijkstra' | 'dv' | 'lab' once something has been run
    dj: null, dv: null, lab: null,
    frame: 0, frames: 0, timer: null, router: null, pendingEdgeCost: null,
    labels: {},            // router id -> long name (e.g. city for Topology Zoo networks)
  };

  /* ---------------------------------------------------------------- module plumbing */
  const listeners = {};
  const on = (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); };
  const emit = (ev, ...args) => (listeners[ev] || []).forEach((fn) => fn(...args));
  const modes = {};        // name -> { panel?: id of a full-width panel, enter?(), leave?() }
  const renderers = {};    // S.view -> render function for the stepper
  const frameUnits = { dijkstra: 'step' };

  /* Moving dots drawn on top of the graph: packets in flight. */
  const flights = [];
  let flightLoop = null;
  function animatePackets(list, ms = 700) {
    const t0 = performance.now();
    list.slice(0, 120).forEach((p) => flights.push({ ...p, t0, ms: p.ms || ms }));
    if (!flightLoop && flights.length) {
      const tick = () => {
        const now = performance.now();
        for (let i = flights.length - 1; i >= 0; i--) if (now - flights[i].t0 > flights[i].ms) flights.splice(i, 1);
        S.net.redraw();
        flightLoop = flights.length ? requestAnimationFrame(tick) : null;
      };
      flightLoop = requestAnimationFrame(tick);
    }
  }
  function drawFlights(ctx) {
    if (!flights.length) return;
    const pos = S.net.getPositions(), now = performance.now();
    flights.forEach((f) => {
      const a = pos[f.from], b = pos[f.to]; if (!a || !b) return;
      const k = Math.min(1, Math.max(0, (now - f.t0) / f.ms));
      const x = a.x + (b.x - a.x) * k, y = a.y + (b.y - a.y) * k;
      ctx.beginPath(); ctx.arc(x, y, f.r || 6, 0, 2 * Math.PI);
      ctx.fillStyle = f.color || C.accent; ctx.fill();
      ctx.lineWidth = 2; ctx.strokeStyle = C.panel; ctx.stroke();
      if (f.label) { ctx.font = '11px ui-monospace, Menlo, monospace'; ctx.fillStyle = C.text; ctx.fillText(f.label, x + 9, y - 8); }
    });
  }
  /** A stable colour per router, so each router's LSAs can be told apart. */
  function routerColor(id) {
    let h = 0; for (const ch of String(id)) h = (h * 31 + ch.charCodeAt(0)) % 360;
    return `hsl(${h}, 75%, 62%)`;
  }

  /* ---------------------------------------------------------------- helpers */
  function topology() {
    return {
      nodes: S.nodes.getIds(),
      edges: S.edges.get().map((e) => ({ source: e.from, target: e.to, cost: e.cost })),
    };
  }

  async function api(path, body) {
    const res = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  function showError(msg) {
    const el = $('error');
    el.textContent = msg || '';
    el.hidden = !msg;
  }

  async function guarded(fn) {
    showError('');
    try { await fn(); } catch (e) { showError(e.message); }
  }

  function askCost(title, initial) {
    return new Promise((resolve) => {
      const dlg = $('costDialog');
      $('costDialogTitle').textContent = title;
      $('costInput').value = initial ?? 1;
      dlg.addEventListener('close', () => {
        const v = parseInt($('costInput').value, 10);
        resolve(dlg.returnValue === 'ok' && v >= 1 && v < S.INF ? v : null);
      }, { once: true });
      dlg.showModal();
    });
  }

  function nextName() {
    const used = new Set(S.nodes.getIds());
    for (let i = 0; i < 26; i++) { const n = String.fromCharCode(65 + i); if (!used.has(n)) return n; }
    let i = 1; while (used.has('R' + i)) i++;
    return 'R' + i;
  }

  /* ---------------------------------------------------------------- graph */
  function initGraph() {
    S.net = new vis.Network($('graph'), { nodes: S.nodes, edges: S.edges }, {
      physics: false,
      interaction: { hover: true, multiselect: false, dragView: true, zoomView: true },
      nodes: { shape: 'circle', size: 26, borderWidth: 2, font: { color: C.text, size: 15, face: 'ui-monospace, Menlo, monospace', multi: false },
               color: { background: C.node, border: C.nodeBorder, highlight: { background: C.node, border: C.accent }, hover: { background: C.node, border: C.accent } } },
      edges: { width: 2, color: { color: C.edge, highlight: C.accent, hover: C.accent }, smooth: false,
               font: { color: C.text, size: 13, strokeWidth: 5, strokeColor: C.panel, face: 'ui-monospace, Menlo, monospace', align: 'middle' } },
      manipulation: {
        enabled: false,
        addEdge: async (data, cb) => {
          setAddEdgeButton(false);
          if (data.from === data.to) return cb(null);
          if (S.edges.get(key(data.from, data.to))) { showError('Those routers are already linked.'); return cb(null); }
          const cost = await askCost(`Cost of link ${data.from} – ${data.to}`, 1);
          if (cost == null) return cb(null);
          cb({ id: key(data.from, data.to), from: data.from, to: data.to, cost, label: String(cost) });
          invalidate();
        },
      },
    });
    S.net.on('afterDrawing', drawFlights);
  }

  function setAddEdgeButton(on) { $('addEdge').classList.toggle('on', on); }

  function loadSample(k) {
    const s = S.samples[k]; if (!s) return;
    stop(); invalidate(true);
    S.nodes.clear(); S.edges.clear();
    S.labels = {};
    S.nodes.add(s.topology.nodes.map((id) => ({ id, label: id, x: s.positions[id][0], y: s.positions[id][1] })));
    S.edges.add(s.topology.edges.map((e) => ({ id: key(e.source, e.target), from: e.source, to: e.target, cost: e.cost, label: String(e.cost) })));
    refreshSelects();
    S.net.fit({ animation: false });
    $('narrationText').innerHTML = k === 'line'
      ? 'Try the <b>Failure lab</b>: fail link B–C and compare what each loop-prevention mode does.'
      : 'Pick a source router and run Dijkstra, or switch to <b>Distance vector</b>.';
  }

  /** Reset all dynamic styling, then apply `nodeStyle[id]` / `edgeStyle[key]`. */
  function paint({ nodeStyle = {}, edgeStyle = {}, labels = {} } = {}) {
    S.nodes.update(S.nodes.get().map((n) => {
      const st = nodeStyle[n.id] || {};
      return {
        id: n.id, label: labels[n.id] ?? n.id,
        color: { background: st.bg || C.node, border: st.border || C.nodeBorder, highlight: { background: st.bg || C.node, border: C.accent }, hover: { background: st.bg || C.node, border: C.accent } },
        borderWidth: st.bw || 2, opacity: st.dim ? 0.35 : 1,
      };
    }));
    S.edges.update(S.edges.get().map((e) => {
      const st = edgeStyle[e.id] || {};
      return {
        id: e.id, label: st.label ?? String(e.cost), width: st.width || 2, dashes: st.dashes || false,
        color: { color: st.color || C.edge, highlight: C.accent, hover: C.accent },
      };
    }));
  }

  function refreshSelects() {
    const ids = S.nodes.getIds().sort();
    const opts = (list) => list.map((v) => `<option value="${esc(v)}">${esc(v)}${S.labels[v] ? ' (' + esc(S.labels[v]) + ')' : ''}</option>`).join('');
    const keep = (el, html) => { const old = el.value; el.innerHTML = html; if ([...el.options].some((o) => o.value === old)) el.value = old; };
    const edgeOpts = S.edges.get().map((e) => `<option value="${esc(e.id)}">${esc(e.from)} – ${esc(e.to)} (cost ${e.cost})</option>`).join('');
    document.querySelectorAll('select.sel-node').forEach((el) => keep(el, opts(ids)));
    document.querySelectorAll('select.sel-edge').forEach((el) => keep(el, edgeOpts));
    emit('selects', ids);
  }

  function invalidate(silent) {
    stop();
    S.view = null; S.dj = S.dv = S.lab = null; S.router = null;
    $('stepper').hidden = true; $('tableWrap').hidden = true; $('routeWrap').hidden = true;
    $('labResults').hidden = true; $('logWrap').hidden = true; $('legend').innerHTML = '';
    $('lsdbWrap').hidden = true; $('logTitle').textContent = 'Log';
    paint();
    refreshSelects();
    emit('invalidate');
    if (!silent) $('narrationText').textContent = 'Topology changed: run the simulation again.';
  }


  /* ---------------------------------------------------------------- generate / save / load */
  function setTopology(topo, positions, labels) {
    stop();
    S.labels = labels || {};
    S.nodes.clear(); S.edges.clear();
    S.nodes.add(topo.nodes.map((id, i) => {
      const p = positions && positions[id];
      const title = S.labels[id] || undefined;
      return p ? { id, label: id, title, x: p[0], y: p[1] } : { id, label: id, title, x: 160 * Math.cos(2 * Math.PI * i / topo.nodes.length), y: 160 * Math.sin(2 * Math.PI * i / topo.nodes.length) };
    }));
    invalidate(true);
    S.edges.add(topo.edges.map((e) => ({ id: key(e.source, e.target), from: e.source, to: e.target, cost: e.cost, label: String(e.cost) })));
    refreshSelects();
    S.net.fit({ animation: false });
  }

  async function generate() {
    const n = parseInt($('genN').value, 10), mc = parseInt($('genC').value, 10);
    const r = await api('/api/generate', { n, max_cost: mc });
    setTopology(r.topology, r.positions);
    $('narrationText').textContent = `Generated a random connected network with ${n} routers and ${r.topology.edges.length} links.`;
  }

  function saveJson() {
    const pos = S.net.getPositions();
    const data = {
      app: 'routecast', version: 1,
      nodes: S.nodes.getIds().map((id) => ({ id, x: Math.round(pos[id].x), y: Math.round(pos[id].y) })),
      edges: S.edges.get().map((e) => ({ source: e.from, target: e.to, cost: e.cost })),
    };
    const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
    const a = document.createElement('a'); a.href = url; a.download = 'routecast-topology.json'; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function parseSaved(text) {
    let d; try { d = JSON.parse(text); } catch { throw new Error('That file is not valid JSON.'); }
    if (!d || !Array.isArray(d.nodes) || !Array.isArray(d.edges)) throw new Error('Not a ROUTECAST topology file (needs "nodes" and "edges").');
    if (d.nodes.length < 1 || d.nodes.length > 40) throw new Error('A topology needs between 1 and 40 routers.');
    const ids = d.nodes.map((n) => (typeof n === 'string' ? n : n && n.id));
    if (ids.some((id) => typeof id !== 'string' || !/^[A-Za-z0-9_]{1,8}$/.test(id))) throw new Error('Router names must be 1–8 letters, digits or underscores.');
    if (new Set(ids).size !== ids.length) throw new Error('Duplicate router names.');
    const seen = new Set();
    d.edges.forEach((e) => {
      if (!e || !ids.includes(e.source) || !ids.includes(e.target) || e.source === e.target) throw new Error('A link refers to an unknown router.');
      if (!Number.isInteger(e.cost) || e.cost < 1 || e.cost >= S.INF) throw new Error(`Link costs must be whole numbers from 1 to ${S.INF - 1}.`);
      const k = key(e.source, e.target); if (seen.has(k)) throw new Error('Duplicate link ' + e.source + '–' + e.target + '.'); seen.add(k);
    });
    const positions = {};
    d.nodes.forEach((n) => { if (n && typeof n === 'object' && Number.isFinite(n.x) && Number.isFinite(n.y)) positions[n.id] = [n.x, n.y]; });
    return { topo: { nodes: ids, edges: d.edges.map((e) => ({ source: e.source, target: e.target, cost: e.cost })) }, positions };
  }

  /* ---------------------------------------------------------------- Experiments */
  async function runExperiment() {
    const sizes = $('expSizes').value.split(',').map((s) => parseInt(s.trim(), 10));
    if (sizes.some((n) => !Number.isInteger(n) || n < 2 || n > 30) || sizes.length < 1 || sizes.length > 8) throw new Error('Sizes must be 1–8 whole numbers between 2 and 30, e.g. 4, 8, 12.');
    $('expRun').disabled = true; $('expRun').textContent = 'Running…';
    try {
      const r = await api('/api/scaling', { sizes, trials: parseInt($('expTrials').value, 10), failure: $('expFail').value, max_cost: parseInt($('expCost').value, 10) });
      showExperiment(r);
    } finally { $('expRun').disabled = false; $('expRun').textContent = 'Run experiment'; }
  }

  function showExperiment(r) {
    const f = (v) => (v == null ? '–' : v);
    $('expTable').querySelector('tbody').innerHTML = r.rows.map((x) =>
      `<tr><td>${x.n}</td><td>${f(x.avg_diameter)}</td><td>${f(x.avg_initial_rounds)}</td><td>${f(x.recovery_rounds.none)}</td><td>${f(x.recovery_rounds.split)}</td><td>${f(x.recovery_rounds.poison)}</td>` +
      `<td>${x.count_to_infinity_rate.none == null ? '–' : Math.round(x.count_to_infinity_rate.none * 100) + '% / ' + Math.round(x.count_to_infinity_rate.split * 100) + '%'}</td></tr>`).join('');
    const rows = r.rows.filter((x) => x.trials_used > 0);
    if (!rows.length) {
      $('expChart').innerHTML = '';
      $('expTakeaway').textContent = 'No usable networks for that setting (very small networks may have no link of that kind). Try bigger sizes.';
      return;
    }
    const series = [
      { name: 'diameter (hops)', get: (x) => x.avg_diameter, color: '#8fa0c0', dash: '4 4' },
      { name: 'initial convergence', get: (x) => x.avg_initial_rounds, color: C.accent },
      { name: 'recovery: none', get: (x) => x.recovery_rounds.none, color: C.red },
      { name: 'recovery: split horizon', get: (x) => x.recovery_rounds.split, color: C.amber },
      { name: 'recovery: poison reverse', get: (x) => x.recovery_rounds.poison, color: C.green },
    ];
    const W = 640, H = 300, P = { l: 44, r: 16, t: 34, b: 38 };
    const xs = rows.map((x) => x.n), minX = Math.min(...xs), maxX = Math.max(...xs);
    const maxY = Math.max(5, ...series.flatMap((s) => rows.map(s.get)).filter((v) => v != null));
    const X = (n) => P.l + (maxX === minX ? 0.5 : (n - minX) / (maxX - minX)) * (W - P.l - P.r);
    const Y = (v) => P.t + (1 - v / maxY) * (H - P.t - P.b);
    let out = '';
    for (let i = 0; i <= 4; i++) { const v = Math.round(maxY * i / 4); out += `<line x1="${P.l}" x2="${W - P.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#243252"/><text x="${P.l - 6}" y="${Y(v) + 4}" fill="#8fa0c0" font-size="11" text-anchor="end">${v}</text>`; }
    rows.forEach((x) => { out += `<text x="${X(x.n)}" y="${H - 18}" fill="#8fa0c0" font-size="11" text-anchor="middle">${x.n}</text>`; });
    out += `<text x="${W / 2}" y="${H - 3}" fill="#8fa0c0" font-size="11" text-anchor="middle">number of routers</text>`;
    out += `<text x="12" y="${H / 2}" fill="#8fa0c0" font-size="11" text-anchor="middle" transform="rotate(-90 12 ${H / 2})">rounds</text>`;
    series.forEach((s, i) => {
      const pts = rows.filter((x) => s.get(x) != null).map((x) => `${X(x.n)},${Y(s.get(x))}`);
      out += `<polyline fill="none" stroke="${s.color}" stroke-width="2.2" ${s.dash ? `stroke-dasharray="${s.dash}"` : ''} points="${pts.join(' ')}"/>`;
      pts.forEach((p) => { const [px, py] = p.split(','); out += `<circle cx="${px}" cy="${py}" r="3" fill="${s.color}"/>`; });
      out += `<text x="${P.l + (i % 3) * 190}" y="${i < 3 ? 14 : 28}" fill="${s.color}" font-size="11">● ${s.name}</text>`;
    });
    $('expChart').innerHTML = out;

    const big = rows[rows.length - 1], r2 = big.recovery_rounds;
    const base = `Initial convergence takes about as many rounds as the network's diameter (${big.avg_initial_rounds} rounds for a diameter of ${big.avg_diameter} at ${big.n} routers): information travels one hop per round. `;
    $('expTakeaway').textContent = base + (r.failure === 'bridge'
      ? `When the failed link splits the network, plain distance-vector needs ${r2.none} rounds to finish (count-to-infinity up to the infinity value), versus ${r2.split} with split horizon.`
      : `When the network has a backup path, recovery is fast (${r2.none} rounds with no prevention, ${r2.split} with split horizon) and mostly depends on the network's size, not on the loop-prevention mode.`);
  }

  /* ---------------------------------------------------------------- stepper */
  function setFrames(n, start = 0) {
    S.frames = n; S.frame = Math.min(start, n - 1);
    $('stepper').hidden = false;
    $('stRange').max = n - 1;
    emit('frames', n);
    render();
  }
  function goto(i) { S.frame = Math.max(0, Math.min(S.frames - 1, i)); render(); }
  function stop() { if (S.timer) { clearInterval(S.timer); S.timer = null; } $('stPlay').textContent = '▶'; }
  function play() {
    if (S.timer) return stop();
    if (S.frame >= S.frames - 1) S.frame = 0;
    $('stPlay').textContent = '⏸';
    render();
    S.timer = setInterval(() => { if (S.frame >= S.frames - 1) return stop(); goto(S.frame + 1); }, 1000);
  }

  function render() {
    $('stRange').value = S.frame;
    const unit = S.view === 'lab' && S.lab && S.lab.mode === 'ls' ? 'tick' : (frameUnits[S.view] || 'round');
    $('stLabel').textContent = `${unit} ${S.frame} / ${S.frames - 1}`;
    if (S.view === 'dijkstra') renderDijkstra();
    else if (S.view === 'dv' || S.view === 'lab') renderDV();
    else if (renderers[S.view]) renderers[S.view]();
    emit('render', S.view, S.frame);
  }

  /* ---------------------------------------------------------------- Dijkstra */
  async function runDijkstra() {
    const src = $('djSource').value;
    S.dj = await api('/api/dijkstra', { topology: topology(), source: src });
    S.view = 'dijkstra';
    $('tableWrap').hidden = false; $('routeWrap').hidden = false; $('logWrap').hidden = false; $('labResults').hidden = true;
    $('routerPick').innerHTML = '';
    $('routeDest').innerHTML = S.nodes.getIds().sort().filter((n) => n !== src).map((n) => `<option>${esc(n)}</option>`).join('');
    $('legend').innerHTML = `<span><i style="background:${C.accent}"></i>source</span><span><i style="background:${C.green}"></i>settled</span><span><i style="background:${C.amber}"></i>being settled</span>`;
    setFrames(S.dj.steps.length + 1, 0);
  }

  function djState(k) {
    // frame 0 = nothing visited yet; frame k>=1 = after settling steps[k-1]
    if (k === 0) {
      const dist = {}; const prev = {};
      S.nodes.getIds().forEach((n) => { dist[n] = n === S.dj.source ? 0 : null; prev[n] = null; });
      return { dist, prev, settled: [], current: null, step: null };
    }
    const st = S.dj.steps[k - 1];
    return { dist: st.dist, prev: st.prev, settled: st.settled, current: st.visited, step: st };
  }

  function renderDijkstra() {
    const k = S.frame, st = djState(k), d = S.dj;
    const settled = new Set(st.settled);
    const nodeStyle = {}, edgeStyle = {}, labels = {};
    S.nodes.getIds().forEach((n) => {
      labels[n] = `${n}\n${st.dist[n] == null ? '∞' : st.dist[n]}`;
      if (n === d.source) nodeStyle[n] = { border: C.accent, bw: 4, bg: settled.has(n) ? '#14423c' : C.node };
      if (settled.has(n)) nodeStyle[n] = { ...(nodeStyle[n] || {}), bg: '#14423c', border: n === d.source ? C.accent : C.green, bw: n === d.source ? 4 : 3 };
      if (n === st.current) nodeStyle[n] = { bg: '#4a3a0a', border: C.amber, bw: 4 };
    });
    S.nodes.getIds().forEach((n) => {
      const p = st.prev[n]; if (!p) return;
      edgeStyle[key(p, n)] = settled.has(n) ? { color: C.green, width: 5 } : { color: C.amber, width: 3, dashes: [6, 4] };
    });
    const dest = $('routeDest').value;
    let routeTxt = '';
    if (dest) {
      const path = []; let c = dest;
      while (c != null && !path.includes(c)) { path.push(c); c = st.prev[c]; }
      if (st.dist[dest] != null && path[path.length - 1] === d.source) {
        path.reverse();
        path.slice(1).forEach((n, i) => { edgeStyle[key(path[i], n)] = { color: C.blue, width: 7 }; });
        routeTxt = `${d.source} → ${dest}: ${path.join(' → ')} (cost ${st.dist[dest]}${settled.has(dest) ? '' : ', tentative'})`;
      } else routeTxt = `${d.source} → ${dest}: not reached yet`;
    }
    $('routeOut').textContent = routeTxt;
    paint({ nodeStyle, edgeStyle, labels });

    // narration + table + log
    const fmt = (v) => (v == null ? '∞' : v);
    if (k === 0) {
      $('narrationText').innerHTML = `Start: <b>${esc(d.source)}</b> has distance 0, every other router is ∞. Dijkstra repeatedly settles the closest unsettled router, then <i>relaxes</i> its links.`;
    } else {
      const rel = st.step.relaxed.map((r) => `${esc(r.node)}: ${fmt(r.old)} → <b>${r.new}</b>`).join(', ');
      $('narrationText').innerHTML = `Settle <b>${esc(st.current)}</b> at distance <b>${st.step.distance}</b>. ` +
        (rel ? `Relaxing its links improves ${rel}.` : 'No neighbour got a shorter distance.') +
        (k === d.steps.length ? ' <br><br><b>Done</b>: the green edges form the shortest-path tree.' : '');
    }
    $('tableTitle').textContent = `Distances from ${d.source}`;
    $('table').querySelector('thead').innerHTML = '<tr><th>Router</th><th>Dist</th><th>Via</th></tr>';
    $('table').querySelector('tbody').innerHTML = S.nodes.getIds().sort().map((n) => {
      const was = k > 0 && st.step.relaxed.some((r) => r.node === n);
      return `<tr><td>${esc(n)}${settled.has(n) ? ' ✓' : ''}</td><td class="${was ? 'chg' : ''}">${fmt(st.dist[n])}</td><td>${st.prev[n] ? esc(st.prev[n]) : '–'}</td></tr>`;
    }).join('');
    $('log').innerHTML = d.steps.slice(0, k).map((s, i) =>
      `<li class="${i === k - 1 ? 'cur' : ''}">settle ${esc(s.visited)} (d=${s.distance})${s.relaxed.length ? ' → ' + s.relaxed.map((r) => `${esc(r.node)}=${r.new}`).join(', ') : ''}</li>`).join('');
    $('log').scrollTop = $('log').scrollHeight;
  }

  /* ---------------------------------------------------------------- Distance vector */
  function tracePath(tables, src, dst) {
    const path = [src], seen = new Set([src]); let cur = src;
    while (cur !== dst) {
      const e = tables[cur] && tables[cur][dst];
      if (!e || e.next_hop == null || e.cost >= S.INF) return { path, status: 'unreachable' };
      cur = e.next_hop; path.push(cur);
      if (seen.has(cur)) return { path, status: 'loop' };
      seen.add(cur);
    }
    return { path, status: 'ok' };
  }

  async function runDV() {
    const mode = $('dvMode').value;
    const run = await api('/api/dv/run', { topology: topology(), mode });
    S.dv = { run, rounds: run.rounds, topo: topology(), mode };
    S.view = 'dv';
    showDVChrome();
    setFrames(run.rounds.length, 0);
  }

  /** Routers that exist in the run being shown (a failed router is gone after a lab event). */
  function runIds() { return S.view === 'lab' ? S.lab.afterTopo.nodes.slice().sort() : S.nodes.getIds().sort(); }

  function showDVChrome() {
    const ids = runIds();
    S.router = S.router && ids.includes(S.router) ? S.router : ids[0];
    $('tableWrap').hidden = false; $('routeWrap').hidden = false; $('logWrap').hidden = false;
    $('labResults').hidden = S.view !== 'lab';
    $('routerPick').innerHTML = ids.map((n) => `<button data-r="${esc(n)}">${esc(n)}</button>`).join('');
    $('routeDest').innerHTML = ids.map((n) => `<option>${esc(n)}</option>`).join('');
    $('legend').innerHTML = `<span><i style="background:${C.amber}"></i>table changed this round</span><span><i style="background:${C.blue}"></i>route being traced</span><span><i style="background:${C.red}"></i>loop / failure</span>`;
  }

  function activeRun() { return S.view === 'lab' ? labRun(S.lab.mode) : S.dv.run; }
  /** Lab run for a protocol; link-state ticks are reshaped to look like DV rounds. */
  function labRun(mode) {
    if (mode !== 'ls') return S.lab.runs[mode].after.run;
    if (!S.lab.lsRun) {
      const r = S.lab.exp.link_state.after.run;
      S.lab.lsRun = { converged: r.converged, rounds_to_converge: r.ticks_to_converge, count_to_infinity: false,
        rounds: r.ticks.map((t) => ({ round: t.tick, tables: t.tables, changes: t.changes, transmissions: t.transmissions })) };
    }
    return S.lab.lsRun;
  }
  function activeTopo() { return S.view === 'lab' ? S.lab.afterTopo : S.dv.topo; }

  function renderDV() {
    const run = activeRun(), r = run.rounds[S.frame], ids = runIds();
    if (!ids.includes(S.router)) S.router = ids[0];
    const tables = r.tables;
    const changedNodes = new Set(r.changes.map((c) => c.node));
    const nodeStyle = {}, edgeStyle = {}, labels = {};
    ids.forEach((n) => { if (changedNodes.has(n)) nodeStyle[n] = { bg: '#4a3a0a', border: C.amber, bw: 3 }; });
    if (S.view === 'lab') applyLabOverlay(nodeStyle, edgeStyle);
    nodeStyle[S.router] = { ...(nodeStyle[S.router] || {}), border: C.accent, bw: 4 };

    const dest = $('routeDest').value || ids[0];
    let routeHTML = '';
    if (tables[S.router]) {
      const tp = tracePath(tables, S.router, dest);
      const col = tp.status === 'loop' ? C.red : C.blue;
      if (tp.status !== 'unreachable') tp.path.slice(1).forEach((n, i) => {
        const id = key(tp.path[i], n);
        if (S.edges.get(id)) edgeStyle[id] = { ...(edgeStyle[id] || {}), color: col, width: 7 };
      });
      routeHTML = tp.status === 'ok' ? `${esc(S.router)} → ${esc(dest)}: ${tp.path.map(esc).join(' → ')}`
        : tp.status === 'loop' ? `<span class="loop">forwarding loop: ${tp.path.map(esc).join(' → ')}</span>`
        : `${esc(S.router)} → ${esc(dest)}: unreachable (${tp.path.map(esc).join(' → ')} …)`;
    }
    $('routeOut').innerHTML = routeHTML;
    paint({ nodeStyle, edgeStyle, labels });

    // right panel
    document.querySelectorAll('#routerPick button').forEach((b) => b.classList.toggle('on', b.dataset.r === S.router));
    $('tableTitle').textContent = `Routing table of ${S.router}`;
    $('table').querySelector('thead').innerHTML = '<tr><th>Dest</th><th>Cost</th><th>Next hop</th></tr>';
    const mine = r.changes.filter((c) => c.node === S.router);
    $('table').querySelector('tbody').innerHTML = ids.map((d) => {
      const e = tables[S.router][d]; const ch = mine.find((c) => c.dest === d);
      const costTxt = e.cost >= S.INF ? '∞' : e.cost;
      return `<tr><td>${esc(d)}</td><td class="${ch ? 'chg' : ''} ${e.cost >= S.INF ? 'bad' : ''}">${costTxt}${ch ? ` <small>(was ${ch.old_cost >= S.INF ? '∞' : ch.old_cost})</small>` : ''}</td><td class="${ch && ch.old_next_hop !== ch.new_next_hop ? 'chg' : ''}">${e.next_hop ? esc(e.next_hop) : '–'}</td></tr>`;
    }).join('');

    const cf = (v) => (v >= S.INF ? '∞' : v);
    const last = S.frame === run.rounds.length - 1;
    let msg;
    if (S.frame === 0) {
      msg = S.view === 'lab'
        ? 'These are the <b>converged tables from before the event</b>. The topology has now changed, but nobody has noticed yet except the routers next to the change.'
        : 'Round 0: each router knows only itself and its direct neighbours. Every round, routers swap their whole tables with neighbours and keep the cheapest total.';
    } else if (r.changes.length === 0) {
      msg = `Round ${S.frame}: <b>nothing changed</b>: ${run.converged ? `the network <b>converged</b> after ${run.rounds_to_converge} round${run.rounds_to_converge === 1 ? '' : 's'}.` : 'stopped at the round limit.'}`;
    } else {
      msg = `Round ${S.frame}: <b>${r.changes.length}</b> table entr${r.changes.length === 1 ? 'y' : 'ies'} changed.`;
    }
    if (last && !run.converged) msg += ' <b>Did not converge</b> within the round limit.';
    if (S.view === 'lab' && last && run.count_to_infinity) msg += ' <br><br>⚠ Costs climbed round after round: <b>count-to-infinity</b>.';
    if (S.view === 'lab' && S.lab.mode === 'ls') {
      msg = msg.replace(/Round /g, 'Tick ').replace(/round(s?)/g, 'tick$1');
      if (S.frame === 0) msg = 'Tick 0: the routers next to the change notice it, rerun SPF straight away and originate new LSAs. Everyone else still has the old map.';
      const tx = r.transmissions || [];
      if (tx.length) {
        msg += ` <br>${tx.length} LSA${tx.length === 1 ? '' : 's'} crossed a link this tick (${tx.filter((t) => t.result === 'duplicate').length} duplicates ignored).`;
        if (!S.quietFlights) animatePackets(tx.map((t) => ({ from: t.from, to: t.to, color: routerColor(t.origin), r: t.result === 'new' ? 6 : 4 })), 650);
      }
    }
    $('narrationText').innerHTML = msg;

    $('log').innerHTML = r.changes.slice(0, 60).map((c) =>
      `<li class="${c.node === S.router ? 'cur' : ''}">${esc(c.node)} → ${esc(c.dest)}: ${cf(c.old_cost)} via ${esc(c.old_next_hop ?? '–')} ⟶ <b>${cf(c.new_cost)}</b> via ${esc(c.new_next_hop ?? '–')}</li>`).join('') || '<li>no changes</li>';

    if (S.view === 'lab') drawChart();
  }

  /* ---------------------------------------------------------------- Failure lab */
  function currentChange() {
    const t = $('labType').value;
    if (t === 'remove_node') return { type: t, node: $('labNode').value };
    const e = S.edges.get($('labEdge').value);
    if (!e) throw new Error('This topology has no links to change.');
    return t === 'set_cost' ? { type: t, source: e.from, target: e.to, cost: parseInt($('labCost').value, 10) }
      : { type: t, source: e.from, target: e.to };
  }

  async function runLab() {
    const change = currentChange();
    if (change.type === 'set_cost' && !(change.cost >= 1 && change.cost < S.INF)) throw new Error(`Cost must be between 1 and ${S.INF - 1}.`);
    const topo = topology();
    const modes = ['none', 'split', 'poison'];
    const [exp, ...runs] = await Promise.all([
      api('/api/experiment', { topology: topo, change }),
      ...modes.map((m) => api('/api/dv/failure', { topology: topo, change, mode: m })),
    ]);
    S.lab = { change, exp, runs: Object.fromEntries(modes.map((m, i) => [m, runs[i]])), mode: $('labMode').value, afterTopo: runs[0].after.topology, pair: null, topo };
    S.lab.pair = pickPair();
    S.view = 'lab';
    showDVChrome();
    // chart pickers
    const ids = S.nodes.getIds().sort();
    const opts = ids.map((n) => `<option>${esc(n)}</option>`).join('');
    $('chartFrom').innerHTML = opts; $('chartTo').innerHTML = opts;
    $('chartFrom').value = S.lab.pair[0]; $('chartTo').value = S.lab.pair[1];
    S.router = S.lab.pair[0]; $('routeDest').value = S.lab.pair[1];
    fillComparison();
    emit('labReady', S.lab);
    setFrames(labRun(S.lab.mode).rounds.length, 0);
  }

  /** Choose the (router, destination) pair whose cost moved the most in the worst mode. */
  function pickPair() {
    let best = null, bestScore = -1;
    for (const m of ['none', 'split', 'poison']) {
      const rounds = labRun(m).rounds;
      const ids = Object.keys(rounds[0].tables);
      for (const v of ids) for (const d of ids) {
        if (v === d) continue;
        let score = 0;
        for (let i = 1; i < rounds.length; i++) if (rounds[i].tables[v][d].cost !== rounds[i - 1].tables[v][d].cost) score++;
        if (score > bestScore) { bestScore = score; best = [v, d]; }
      }
    }
    return best || [S.nodes.getIds()[0], S.nodes.getIds()[0]];
  }

  function fillComparison() {
    const tb = $('cmp').querySelector('tbody');
    const fmtB = (b) => (b >= 10000 ? (b / 1000).toFixed(1) + 'k' : b);
    const short = { ls: 'Link-state', none: 'DV none', split: 'DV split', poison: 'DV poison' };
    tb.innerHTML = S.lab.exp.results.map((r) =>
      `<tr class="${r.protocol === S.lab.mode ? 'sel' : ''}"><td><i class="dot" style="background:${MODE_COLOR[r.protocol]}"></i>${short[r.protocol]}` +
      `${r.count_to_infinity ? ' <span class="tag bad" title="count-to-infinity">∞</span>' : ''}${r.correct ? '' : ' <span class="tag bad" title="final tables wrong">✗</span>'}</td>` +
      `<td>${r.converged ? r.time_to_converge : '60+'}</td><td>${r.messages}</td><td>${fmtB(r.bytes)}</td>` +
      `<td class="${r.traffic.lost ? 'bad' : 'good'}">${pct(r.traffic.loss_rate)}</td></tr>`).join('');
    const t = S.lab.exp.results[0].traffic;
    $('lsNote').innerHTML = `Time is in rounds (DV) or ticks (link-state): both are one link traversal. Msgs and bytes are what each protocol put on the wire, using the real ROUTECAST packet sizes. ` +
      `Lost: share of ${t.sent} data packets (one per routable router pair at every tick 0-${S.lab.exp.window}${t.sampled ? ', sampled' : ''}) that never arrived while the network recovered. ` +
      `<span class="tag bad">∞</span> = count-to-infinity.`;
  }

  /** Visual overlay for the changed link/router in the lab view. */
  function applyLabOverlay(nodeStyle, edgeStyle) {
    const c = S.lab.change;
    if (c.type === 'remove_edge') edgeStyle[key(c.source, c.target)] = { color: C.red, width: 3, dashes: [4, 6], label: '✕' };
    if (c.type === 'set_cost') {
      const e = S.edges.get(key(c.source, c.target));
      edgeStyle[key(c.source, c.target)] = { color: C.amber, width: 4, label: `${e.cost} → ${c.cost}` };
    }
    if (c.type === 'remove_node') {
      nodeStyle[c.node] = { bg: '#3a1519', border: C.red, bw: 3, dim: true };
      S.edges.get().filter((e) => e.from === c.node || e.to === c.node).forEach((e) => { edgeStyle[e.id] = { color: C.red, width: 2, dashes: [4, 6], label: '✕' }; });
    }
  }

  function drawChart() {
    const svg = $('chart'), W = 320, H = 150, P = { l: 30, r: 10, t: 12, b: 24 };
    const [v, d] = [$('chartFrom').value, $('chartTo').value];
    if (v === d) { svg.innerHTML = `<text x="${W / 2}" y="${H / 2}" fill="#8fa0c0" text-anchor="middle" font-size="11">pick two different routers</text>`; return; }
    const series = PROTOCOLS.map((m) => ({
      m, pts: labRun(m).rounds.map((r) => (r.tables[v] && r.tables[v][d] ? r.tables[v][d].cost : S.INF)),
    }));
    const maxX = Math.max(...series.map((s) => s.pts.length - 1), 1);
    const x = (i) => P.l + (i / maxX) * (W - P.l - P.r);
    const y = (c) => P.t + (1 - c / S.INF) * (H - P.t - P.b);
    let out = '';
    [0, 0.25, 0.5, 0.75, 1].map((f) => Math.round(f * S.INF)).forEach((g) => { out += `<line x1="${P.l}" x2="${W - P.r}" y1="${y(g)}" y2="${y(g)}" stroke="#243252"/><text x="${P.l - 5}" y="${y(g) + 3}" fill="#8fa0c0" font-size="9" text-anchor="end">${g === S.INF ? '∞' : g}</text>`; });
    out += `<text x="${W / 2}" y="${H - 5}" fill="#8fa0c0" font-size="9" text-anchor="middle">round</text>`;
    series.forEach((s) => {
      const pts = [];
      s.pts.forEach((c, i) => { if (i) pts.push(`${x(i)},${y(s.pts[i - 1])}`); pts.push(`${x(i)},${y(c)}`); }); // step line
      const active = s.m === S.lab.mode;
      out += `<polyline fill="none" stroke="${MODE_COLOR[s.m]}" stroke-width="${active ? 2.5 : 1.5}" opacity="${active ? 1 : .6}" points="${pts.join(' ')}"/>`;
    });
    out += `<line x1="${x(S.frame)}" x2="${x(S.frame)}" y1="${P.t}" y2="${H - P.b}" stroke="#2dd4bf" stroke-dasharray="3 3"/>`;
    out += PROTOCOLS.map((m, i) => `<text x="${P.l + 4 + i * 70}" y="${P.t - 2}" fill="${MODE_COLOR[m]}" font-size="9">● ${{ ls: 'link-state', none: 'none', split: 'split hor.', poison: 'poison rev.' }[m]}</text>`).join('');
    svg.innerHTML = out;
    svg.setAttribute('aria-label', `Cost of ${v} to ${d} over rounds, for each loop-prevention mode`);
  }

  /* ---------------------------------------------------------------- wiring */
  function setMode(m) {
    const prev = S.mode;
    if (prev !== m && modes[prev] && modes[prev].leave) modes[prev].leave();
    S.mode = m; stop(); showError('');
    document.querySelectorAll('.tab').forEach((t) => { const on = t.dataset.mode === m; t.classList.toggle('active', on); t.setAttribute('aria-selected', on); });
    document.querySelectorAll('.ctl').forEach((el) => { el.hidden = el.id !== 'ctl-' + m; });
    const panel = modes[m] && modes[m].panel;
    document.querySelectorAll('.fullpanel').forEach((el) => { el.hidden = el.id !== panel; });
    $('graph').hidden = !!panel; $('legend').hidden = !!panel;
    $('topoSection').hidden = m === 'lib';
    document.querySelector('.panel.right').hidden = !!panel; document.querySelector('.layout').classList.toggle('exp', !!panel);
    invalidate(true);
    if (!panel) { S.net.setSize('100%', '100%'); S.net.redraw(); }
    $('narrationText').innerHTML = {
      dijkstra: 'Pick a source router and press Run Dijkstra.',
      dv: 'Choose a loop-prevention mode and press Run to watch tables converge.',
      ls: 'Pick a scenario and press <b>Flood LSAs</b> to watch link-state advertisements spread hop by hop.',
      lab: 'Choose a link or router to break, then compare how link-state and the three distance-vector variants recover, and how many packets each one loses.',
      live: 'Start a live network: every router becomes a real UDP socket running RIP-style or OSPF-style routing in real time.',
      exp: 'Measure how convergence, overhead and packet loss scale with network size.',
      lib: '',
    }[m] || '';
    if (modes[m] && modes[m].enter) modes[m].enter();
  }

  function syncLabForm() {
    const t = $('labType').value;
    $('labEdgeWrap').hidden = t === 'remove_node';
    $('labNodeWrap').hidden = t !== 'remove_node';
    $('labCostWrap').hidden = t !== 'set_cost';
  }

  async function init() {
    initGraph();
    const res = await fetch('/api/samples'); const data = await res.json();
    S.INF = data.infinity; S.samples = data.samples;
    $('infTxt').textContent = S.INF;
    ['costInput', 'labCost'].forEach((id) => { $(id).max = S.INF - 1; });
    $('sample').innerHTML = Object.entries(S.samples).map(([k, s]) => `<option value="${k}">${esc(s.name)}</option>`).join('');
    $('sample').addEventListener('change', (e) => { loadSample(e.target.value); if (S.mode === 'lab') applySuggested(e.target.value); });
    document.querySelectorAll('.tab').forEach((t) => t.addEventListener('click', () => setMode(t.dataset.mode)));

    $('addNode').addEventListener('click', () => {
      const p = S.net.getViewPosition(); const id = nextName();
      S.nodes.add({ id, label: id, x: p.x + (Math.random() - .5) * 120, y: p.y + (Math.random() - .5) * 120 });
      invalidate(true); $('narrationText').textContent = `Added router ${id}. Use “+ Link” to connect it.`;
    });
    $('addEdge').addEventListener('click', () => {
      if ($('addEdge').classList.contains('on')) { S.net.disableEditMode(); setAddEdgeButton(false); return; }
      S.net.addEdgeMode(); setAddEdgeButton(true); showError('');
      $('narrationText').textContent = 'Drag from one router to another to create a link.';
    });
    $('editSel').addEventListener('click', () => guarded(async () => {
      const [id] = S.net.getSelectedEdges(); const e = id && S.edges.get(id);
      if (!e) throw new Error('Select a link first (click on it).');
      const c = await askCost(`New cost for ${e.from} – ${e.to}`, e.cost);
      if (c != null) { S.edges.update({ id, cost: c, label: String(c) }); invalidate(true); }
    }));
    $('delSel').addEventListener('click', () => guarded(async () => {
      const ns = S.net.getSelectedNodes(), es = S.net.getSelectedEdges();
      if (!ns.length && !es.length) throw new Error('Select a router or link first.');
      ns.forEach((n) => { S.edges.remove(S.edges.get().filter((e) => e.from === n || e.to === n).map((e) => e.id)); S.nodes.remove(n); });
      S.edges.remove(es.filter((id) => S.edges.get(id)));
      invalidate(true);
    }));
    S.net.on('doubleClick', (p) => { if (p.edges.length && !p.nodes.length) { S.net.selectEdges([p.edges[0]]); $('editSel').click(); } });

    $('genBtn').addEventListener('click', () => guarded(generate));
    $('saveJson').addEventListener('click', saveJson);
    $('loadJson').addEventListener('click', () => $('fileIn').click());
    $('fileIn').addEventListener('change', (e) => guarded(async () => {
      const f = e.target.files[0]; e.target.value = ''; if (!f) return;
      if (f.size > 1_000_000) throw new Error('That file is too large.');
      const { topo, positions } = parseSaved(await f.text());
      setTopology(topo, positions);
      $('narrationText').textContent = `Loaded ${topo.nodes.length} routers and ${topo.edges.length} links from ${f.name}.`;
    }));
    $('djRun').addEventListener('click', () => guarded(runDijkstra));
    $('dvRun').addEventListener('click', () => guarded(runDV));
    $('labRun').addEventListener('click', () => guarded(runLab));
    $('labType').addEventListener('change', syncLabForm);
    $('labMode').addEventListener('change', () => { if (S.view === 'lab') { S.lab.mode = $('labMode').value; stop(); fillComparison(); setFrames(labRun(S.lab.mode).rounds.length, 0); } });
    $('dvMode').addEventListener('change', () => { if (S.view === 'dv') guarded(runDV); });

    $('stFirst').addEventListener('click', () => { stop(); goto(0); });
    $('stPrev').addEventListener('click', () => { stop(); goto(S.frame - 1); });
    $('stNext').addEventListener('click', () => { stop(); goto(S.frame + 1); });
    $('stLast').addEventListener('click', () => { stop(); goto(S.frames - 1); });
    $('stPlay').addEventListener('click', play);
    $('stRange').addEventListener('input', (e) => { stop(); goto(parseInt(e.target.value, 10)); });
    $('routerPick').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) { S.router = b.dataset.r; render(); } });
    $('routeDest').addEventListener('change', render);
    $('chartFrom').addEventListener('change', () => { S.router = $('chartFrom').value; render(); });
    $('chartTo').addEventListener('change', () => { $('routeDest').value = $('chartTo').value; render(); });
    S.net.on('click', (p) => { if (p.nodes.length && (S.view === 'dv' || S.view === 'lab') && runIds().includes(p.nodes[0])) { S.router = p.nodes[0]; render(); } });
    document.addEventListener('keydown', (e) => {
      if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName) || !S.view) return;
      if (e.key === 'ArrowRight') { stop(); goto(S.frame + 1); } else if (e.key === 'ArrowLeft') { stop(); goto(S.frame - 1); } else if (e.key === ' ') { e.preventDefault(); play(); }
    });

    loadSample('classic');
    syncLabForm();
    emit('ready');
  }

  function applySuggested(k) {
    const s = S.samples[k]; if (!s || !s.suggested_change) return;
    $('labType').value = s.suggested_change.type; syncLabForm();
    $('labEdge').value = key(s.suggested_change.source, s.suggested_change.target);
  }

  window.RC = {
    S, C, $, esc, key, api, guarded, showError, on, emit, modes, renderers, frameUnits,
    topology, setTopology, refreshSelects, invalidate, paint, setFrames, goto, stop, render, setMode,
    animatePackets, routerColor, tracePath, labRun, MODE_NAME, MODE_COLOR, PROTOCOLS, pct,
    runScaling: runExperiment, showScaling: showExperiment,
    start: () => init().catch((e) => showError('Could not start: ' + e.message)),
  };
})();
