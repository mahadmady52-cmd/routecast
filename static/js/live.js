/* Live network tab: drives the real UDP routers in backend/live.py and shows what they do. */
(() => {
  'use strict';
  const { S, C, $, esc, key, api, guarded, paint, animatePackets } = RC;
  const POLL_MS = 300;
  const PTYPE_COLOR = { DV_UPDATE: C.blue, HELLO: '#64748b', LSA: C.accent, LSA_ACK: '#3b4a6b', DATA: '#ffffff' };
  const fmt = (v) => (v >= S.INF ? '∞' : v);

  const L = { running: false, cursor: 0, timer: null, state: null, log: [], topoKey: null, packets: {} };

  const topoKey = () => JSON.stringify(RC.topology());

  function syncForm() {
    $('liveModeWrap').hidden = $('liveProto').value !== 'dv';
    $('liveStart').hidden = L.running;
    $('liveStop').hidden = !L.running;
    $('liveControls').hidden = !L.running;
    ['liveProto', 'liveMode', 'liveSpeed'].forEach((id) => { $(id).disabled = L.running; });
    $('liveBadge').hidden = !L.running;
  }

  async function start() {
    const topo = RC.topology();
    const r = await api('/api/live/start', { topology: topo, protocol: $('liveProto').value, dv_mode: $('liveMode').value, speed: parseFloat($('liveSpeed').value) });
    L.running = true; L.cursor = 0; L.log = []; L.packets = {}; L.topoKey = topoKey();
    const ports = Object.values(r.ports);
    $('liveHint').innerHTML = `Routers are listening on <b>UDP 127.0.0.1:${Math.min(...ports)}-${Math.max(...ports)}</b>. In Wireshark, capture on the loopback adapter and use the display filter <code>routecast</code>.`;
    S.router = S.nodes.getIds().sort()[0];
    syncForm(); showPanels(true);
    poll();
  }

  async function stopNet() {
    await api('/api/live/stop', {});
    L.running = false; clearTimeout(L.timer); L.timer = null;
    syncForm();
    $('narrationText').innerHTML = 'Live network stopped. Its convergence measurements were saved to the run history (Library tab).';
    RC.paint();
  }

  function showPanels(on) {
    $('liveStatus').hidden = !on; $('tableWrap').hidden = !on; $('logWrap').hidden = !on;
    $('logTitle').textContent = 'Router events';
  }

  async function poll() {
    clearTimeout(L.timer);
    if (S.mode !== 'live') return;
    try {
      const res = await fetch(`/api/live/state?cursor=${L.cursor}&hello=${$('liveHello').checked ? 1 : 0}`);
      const st = await res.json();
      if (!st.running) {
        if (L.running) { L.running = false; syncForm(); }
        return;
      }
      // A button press polls while the timed poll may still be in flight: keep only events not seen yet.
      const fresh = st.events.filter((e) => e.id > L.cursor);
      L.running = true; L.cursor = Math.max(L.cursor, st.cursor); L.state = st;
      ingest(fresh);
      draw();
    } catch (e) {
      RC.showError('Lost contact with the live network: ' + e.message);
    }
    if (L.running && S.mode === 'live') L.timer = setTimeout(poll, POLL_MS);
  }

  function ingest(events) {
    const flights = [];
    events.forEach((e) => {
      if (e.kind === 'tx' && S.nodes.get(e.to)) {
        flights.push({ from: e.router, to: e.to, color: PTYPE_COLOR[e.ptype] || C.accent, r: e.ptype === 'DATA' ? 7 : e.ptype === 'HELLO' || e.ptype === 'LSA_ACK' ? 3 : 5, label: e.ptype === 'DATA' ? 'pkt' : '' });
      } else if (!['rx', 'tx', 'drop'].includes(e.kind) || (e.kind === 'drop' && e.ptype === 'DATA')) {
        L.log.push(e);
      }
      if (e.kind === 'data') {
        const p = L.packets[e.packet_id] = L.packets[e.packet_id] || { src: e.src, dst: e.dst };
        if (e.status !== 'sent') { p.status = e.status; p.hops = e.hops; p.reason = e.reason; }
      }
    });
    if (L.log.length > 300) L.log = L.log.slice(-300);
    if (flights.length) animatePackets(flights, Math.max(250, Math.min(600, POLL_MS * 1.6)));
  }

  function describe(e) {
    const r = `<b>${esc(e.router)}</b>`;
    switch (e.kind) {
      case 'route': return `${r}: route to ${esc(e.dest)} = ${fmt(e.cost)} via ${esc(e.next_hop ?? '–')} <span class="muted">(${esc(e.why)})</span>`;
      case 'route_deleted': return `${r}: route to ${esc(e.dest)} garbage-collected`;
      case 'neighbor': return `${r}: neighbour ${esc(e.neighbor)} is <b>${esc(e.state)}</b>${e.why ? ` <span class="muted">(${esc(e.why)})</span>` : ''}`;
      case 'link': return `${r}: link to ${esc(e.neighbor)} ${esc(e.state)}`;
      case 'lsa_originated': return `${r}: originates LSA #${e.seq} <span class="muted">(${esc(e.why)})</span>`;
      case 'lsa_installed': return `${r}: installs LSA(${esc(e.origin)} #${e.seq}) from ${esc(e.frm)}`;
      case 'drop': return `${r}: dropped ${esc(e.ptype)} to ${esc(e.to ?? '?')} <span class="muted">(${esc(e.reason)})</span>`;
      case 'holddown': return `${r}: hold-down ignores ${esc(e.ignored_from)}'s route to ${esc(e.dest)}`;
      case 'data': return `${r}: packet #${e.packet_id} ${esc(e.src)}→${esc(e.dst)} <b>${esc(e.status)}</b>${e.reason ? ' (' + esc(e.reason) + ')' : ''}${e.hops && e.hops.length ? ' via ' + e.hops.map(esc).join('→') : ''}`;
      case 'event': return `<span class="evt">⚡ ${esc(e.label)}</span>`;
      case 'converged': return `<span class="good">✓ converged ${e.seconds.toFixed(2)} s after "${esc(e.label)}"</span>`;
      case 'error': return `<span class="bad">${r}: ${esc(e.message)}</span>`;
      default: return `${r}: ${esc(e.kind)}`;
    }
  }

  function draw() {
    const st = L.state; if (!st) return;
    const nodeStyle = {}, edgeStyle = {}, labels = {};
    Object.entries(st.routers).forEach(([n, r]) => {
      if (!r.alive) nodeStyle[n] = { bg: '#3a1519', border: C.red, bw: 3, dim: true };
      labels[n] = r.alive ? n : `${n}\n✕`;
    });
    if (S.router && st.routers[S.router]) nodeStyle[S.router] = { ...(nodeStyle[S.router] || {}), border: C.accent, bw: 4 };
    st.links.forEach((l) => {
      const id = key(l.source, l.target);
      const extra = [l.loss ? `${Math.round(l.loss * 100)}% loss` : '', l.delay ? `${Math.round(l.delay * 1000)} ms` : ''].filter(Boolean).join(', ');
      if (l.state === 'cut') edgeStyle[id] = { color: C.red, width: 3, dashes: [4, 6], label: '✕ cut' };
      else if (l.state === 'silent') edgeStyle[id] = { color: '#f97316', width: 3, dashes: [2, 6], label: 'silent fail' };
      else if (extra) edgeStyle[id] = { color: C.amber, width: 3, label: `${l.cost} (${extra})` };
      else edgeStyle[id] = { label: String(l.cost) };
    });
    paint({ nodeStyle, edgeStyle, labels });

    const conv = st.converging;
    $('liveClock').innerHTML = `t = <b>${st.t.toFixed(1)} s</b> · ${st.protocol === 'dv' ? 'RIP-style DV (' + esc(st.dv_mode) + ')' : 'OSPF-style link-state'} · ` +
      (conv ? '<span class="warn">converging…</span>' : '<span class="good">converged ✓</span>');
    $('liveMeasure').querySelector('tbody').innerHTML = st.measurements.slice().reverse().slice(0, 12).map((m) =>
      `<tr><td>${esc(m.event)}</td><td class="${m.status === 'converged' ? 'good' : m.status === 'superseded' ? 'muted' : 'warn'}">` +
      `${m.status === 'converged' ? m.seconds.toFixed(2) + ' s' : m.status === 'superseded' ? 'interrupted' : 'converging…'}</td></tr>`).join('');
    const by = Object.entries(st.totals.by_type).map(([t, c]) => `${t} ${c}`).join(' · ');
    $('liveTotals').textContent = `${st.totals.tx_packets} packets (${(st.totals.tx_bytes / 1024).toFixed(1)} KiB) sent so far: ${by}`;

    // selected router's table
    const ids = Object.keys(st.routers).sort();
    if (!S.router || !st.routers[S.router]) S.router = ids[0];
    $('routerPick').innerHTML = ids.map((n) => `<button data-r="${esc(n)}" class="${n === S.router ? 'on' : ''}">${esc(n)}</button>`).join('');
    const r = st.routers[S.router];
    $('tableTitle').textContent = `Routing table of ${S.router}` + (r.alive ? ` (UDP port ${r.port})` : ' (crashed)');
    if (!r.alive) {
      $('table').querySelector('thead').innerHTML = '';
      $('table').querySelector('tbody').innerHTML = '<tr><td>This router is down. Its neighbours find out only through their timers.</td></tr>';
    } else if (st.protocol === 'dv') {
      $('table').querySelector('thead').innerHTML = '<tr><th>Dest</th><th>Cost</th><th>Next hop</th><th>Age</th><th>State</th></tr>';
      $('table').querySelector('tbody').innerHTML = Object.entries(r.table).sort().map(([d, e]) => {
        const tm = (r.timers || {})[d];
        const state = d === S.router ? 'self' : e.cost >= S.INF ? (tm && tm.holddown ? 'hold-down' : `garbage in ${tm && tm.gc_in != null ? tm.gc_in + ' s' : '?'}`) : 'valid';
        return `<tr><td>${esc(d)}</td><td class="${e.cost >= S.INF ? 'bad' : ''}">${fmt(e.cost)}</td><td>${esc(e.next_hop ?? '–')}</td><td>${tm ? tm.age + ' s' : ''}</td><td>${esc(state)}</td></tr>`;
      }).join('');
    } else {
      $('table').querySelector('thead').innerHTML = '<tr><th>Dest</th><th>Cost</th><th>Next hop</th></tr>';
      $('table').querySelector('tbody').innerHTML = Object.entries(r.table).sort().map(([d, e]) =>
        `<tr><td>${esc(d)}</td><td class="${e.cost >= S.INF ? 'bad' : ''}">${fmt(e.cost)}</td><td>${esc(e.next_hop ?? '–')}</td></tr>`).join('') +
        `<tr><td colspan="3" class="muted">adjacent: ${(r.adjacent || []).map(esc).join(', ') || 'none'} · LSDB: ${Object.entries(r.lsdb || {}).map(([o, l]) => `${esc(o)}#${l.seq}`).join(' ')}</td></tr>`;
    }

    $('log').innerHTML = L.log.slice(-80).reverse().map((e) =>
      `<li class="${e.router === S.router ? 'cur' : ''}"><span class="muted">${e.t.toFixed(2)}s</span> ${describe(e)}</li>`).join('');

    const pk = Object.entries(L.packets).slice(-1)[0];
    let msg = conv
      ? 'Routers are exchanging updates. The clock on the right measures how long the network takes to agree on correct routes again.'
      : 'All routing tables match Dijkstra on the current network. Break something on the left and watch the routers recover in real time.';
    if (pk) msg += `<br><br>Last packet #${pk[0]} ${esc(pk[1].src)} → ${esc(pk[1].dst)}: <b>${esc(pk[1].status || 'in flight')}</b>${pk[1].hops ? ' via ' + pk[1].hops.map(esc).join(' → ') : ''}`;
    $('narrationText').innerHTML = msg;
    $('legend').innerHTML = Object.entries(PTYPE_COLOR).filter(([t]) => st.protocol === 'ls' ? t !== 'DV_UPDATE' : !['HELLO', 'LSA', 'LSA_ACK'].includes(t))
      .map(([t, c]) => `<span><i style="background:${c}"></i>${t}</span>`).join('');
  }

  function edge() {
    const e = S.edges.get($('liveEdge').value);
    if (!e) throw new Error('Pick a link first.');
    return e;
  }

  async function linkCmd(body) {
    const e = edge();
    await api('/api/live/link', { source: e.from, target: e.to, ...body });
    poll();
  }

  async function downloadConfig() {
    const cfg = await api('/api/live/config', { topology: RC.topology(), protocol: $('liveProto').value, dv_mode: $('liveMode').value });
    const url = URL.createObjectURL(new Blob([JSON.stringify(cfg, null, 2)], { type: 'application/json' }));
    const a = document.createElement('a'); a.href = url; a.download = 'routecast-network.json'; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    $('narrationText').innerHTML = 'Downloaded <b>routecast-network.json</b>. Edit each router\'s "host" to the IP of the laptop that will run it, copy the file to every laptop, then on each run:<br><code>python backend/router_node.py --config routecast-network.json --name A</code>';
  }

  RC.modes.live = {
    enter() {
      syncForm();
      fetch('/api/live/state?cursor=0&hello=0').then((r) => r.json()).then((st) => {
        L.running = !!st.running; syncForm();
        if (L.running) { showPanels(true); L.cursor = 0; L.log = []; poll(); }
      }).catch(() => {});
    },
    leave() { clearTimeout(L.timer); L.timer = null; },
  };

  RC.on('invalidate', () => {
    if (S.mode !== 'live') return;
    if (L.running) {
      showPanels(true);
      if (L.topoKey && L.topoKey !== topoKey()) RC.showError('The topology changed. Stop and restart the live network to use the new one.');
    }
  });

  RC.on('ready', () => {
    $('liveProto').addEventListener('change', syncForm);
    $('liveStart').addEventListener('click', () => guarded(start));
    $('liveStop').addEventListener('click', () => guarded(stopNet));
    document.querySelectorAll('[data-link]').forEach((b) => b.addEventListener('click', () => guarded(() => linkCmd({ state: b.dataset.link }))));
    $('liveSetCost').addEventListener('click', () => guarded(() => linkCmd({ cost: parseInt($('liveCost').value, 10) })));
    $('liveSetQuality').addEventListener('click', () => guarded(() => linkCmd({ loss: (parseFloat($('liveLoss').value) || 0) / 100, delay_ms: parseFloat($('liveDelay').value) || 0 })));
    $('liveKill').addEventListener('click', () => guarded(async () => { await api('/api/live/router', { node: $('liveNode').value, action: 'kill' }); poll(); }));
    $('liveRevive').addEventListener('click', () => guarded(async () => { await api('/api/live/router', { node: $('liveNode').value, action: 'revive' }); poll(); }));
    $('livePing').addEventListener('click', () => guarded(async () => {
      if ($('livePingFrom').value === $('livePingTo').value) throw new Error('Pick two different routers.');
      await api('/api/live/send', { source: $('livePingFrom').value, dest: $('livePingTo').value }); poll();
    }));
    $('liveConfig').addEventListener('click', () => guarded(downloadConfig));
    $('liveEdge').addEventListener('change', () => { const e = S.edges.get($('liveEdge').value); if (e) $('liveCost').value = e.cost; });
    S.net.on('click', (p) => { if (S.mode === 'live' && p.nodes.length) { S.router = p.nodes[0]; draw(); } });
    $('routerPick').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b && S.mode === 'live') { S.router = b.dataset.r; draw(); } });
  });
  RC.on('selects', (ids) => {
    if (ids.length > 1 && $('livePingTo').value === $('livePingFrom').value) $('livePingTo').value = ids[ids.length - 1];
  });
})();
