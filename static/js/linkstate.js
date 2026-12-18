/* Link-state flooding view: LSAs spreading hop by hop, each router's LSDB and SPF result. */
(() => {
  'use strict';
  const { S, C, $, esc, key, api, guarded, paint, setFrames, animatePackets, routerColor } = RC;
  const fmt = (v) => (v >= S.INF ? '∞' : v);

  RC.frameUnits.ls = 'tick';

  function scenario() {
    const t = $('lsType').value;
    if (t === 'cold') return null;
    if (t === 'remove_node') return { type: t, node: $('lsNode').value };
    const e = S.edges.get($('lsEdge').value);
    if (!e) throw new Error('This topology has no links to change.');
    if (t === 'set_cost') {
      const cost = parseInt($('lsCost').value, 10);
      if (!(cost >= 1 && cost < S.INF)) throw new Error(`Cost must be between 1 and ${S.INF - 1}.`);
      return { type: t, source: e.from, target: e.to, cost };
    }
    return { type: t, source: e.from, target: e.to };
  }

  function syncForm() {
    const t = $('lsType').value;
    $('lsEdgeWrap').hidden = t === 'cold' || t === 'remove_node';
    $('lsNodeWrap').hidden = t !== 'remove_node';
    $('lsCostWrap').hidden = t !== 'set_cost';
  }

  async function run() {
    const change = scenario();
    const topo = RC.topology();
    let r, cold = !change;
    if (cold) {
      r = await api('/api/ls/run', { topology: topo });
    } else {
      const out = await api('/api/ls/failure', { topology: topo, change });
      r = out.after.run;
    }
    S.ls = { run: r, change, cold, nodes: Object.keys(r.ticks[0].tables).sort() };
    S.view = 'ls';
    const ids = S.ls.nodes;
    S.router = S.router && ids.includes(S.router) ? S.router : ids[0];
    $('tableWrap').hidden = false; $('lsdbWrap').hidden = false; $('logWrap').hidden = false; $('routeWrap').hidden = false;
    $('logTitle').textContent = 'LSAs this tick';
    $('routerPick').innerHTML = ids.map((n) => `<button data-r="${esc(n)}">${esc(n)}</button>`).join('');
    $('routeDest').innerHTML = ids.map((n) => `<option>${esc(n)}</option>`).join('');
    $('routeDest').value = ids[ids.length - 1] === S.router ? ids[0] : ids[ids.length - 1];
    $('legend').innerHTML = `<span><i style="background:${C.accent}"></i>LSA arrives, new</span><span><i style="background:#8fa0c0"></i>duplicate (ignored)</span>` +
      `<span><i style="background:${C.amber}"></i>SPF result changed</span><span><i style="background:${C.red}"></i>failed</span>`;
    setFrames(r.ticks.length, 0);
  }

  function render() {
    const { run: r, change, cold } = S.ls;
    const t = r.ticks[S.frame], ids = S.ls.nodes;
    if (!ids.includes(S.router)) S.router = ids[0];
    const changed = new Set(t.changes.map((c) => c.node));
    const nodeStyle = {}, edgeStyle = {}, labels = {};
    const total = ids.length;
    ids.forEach((n) => {
      const known = Object.keys(t.lsdb[n] || {}).length;
      labels[n] = `${n}\n${known}/${total}`;
      if (changed.has(n)) nodeStyle[n] = { bg: '#4a3a0a', border: C.amber, bw: 3 };
      if (t.originated.includes(n)) nodeStyle[n] = { bg: '#14423c', border: C.accent, bw: 4 };
    });
    t.transmissions.forEach((x) => {
      const id = key(x.from, x.to), dup = x.result === 'duplicate';
      const prevStyle = edgeStyle[id];
      if (!prevStyle || !dup) edgeStyle[id] = { color: dup ? '#5a6a8a' : routerColor(x.origin), width: dup ? 2 : 4, dashes: dup ? [3, 5] : false };
    });
    if (change && change.type === 'remove_edge') edgeStyle[key(change.source, change.target)] = { color: C.red, width: 3, dashes: [4, 6], label: '✕' };
    if (change && change.type === 'set_cost') {
      const e = S.edges.get(key(change.source, change.target));
      edgeStyle[key(change.source, change.target)] = { color: C.amber, width: 4, label: `${e ? e.cost : '?'} → ${change.cost}` };
    }
    if (change && change.type === 'remove_node') {
      nodeStyle[change.node] = { bg: '#3a1519', border: C.red, bw: 3, dim: true };
      S.edges.get().filter((e) => e.from === change.node || e.to === change.node)
        .forEach((e) => { edgeStyle[e.id] = { color: C.red, width: 2, dashes: [4, 6], label: '✕' }; });
    }
    nodeStyle[S.router] = { ...(nodeStyle[S.router] || {}), border: C.accent, bw: 4 };

    // trace the selected router's current route
    const dest = $('routeDest').value || ids[0];
    const tp = RC.tracePath(t.tables, S.router, dest);
    if (tp.status !== 'unreachable') tp.path.slice(1).forEach((n, i) => {
      const id = key(tp.path[i], n);
      if (S.edges.get(id)) edgeStyle[id] = { ...(edgeStyle[id] || {}), color: tp.status === 'loop' ? C.red : C.blue, width: 7 };
    });
    $('routeOut').innerHTML = tp.status === 'ok' ? `${esc(S.router)} → ${esc(dest)}: ${tp.path.map(esc).join(' → ')}`
      : tp.status === 'loop' ? `<span class="loop">forwarding loop: ${tp.path.map(esc).join(' → ')}</span>`
      : `${esc(S.router)} → ${esc(dest)}: unreachable`;
    paint({ nodeStyle, edgeStyle, labels });
    if (t.transmissions.length) {
      animatePackets(t.transmissions.map((x) => ({ from: x.from, to: x.to, color: x.result === 'new' ? routerColor(x.origin) : '#5a6a8a', r: x.result === 'new' ? 6 : 4 })), 650);
    }

    // narration
    const last = S.frame === r.ticks.length - 1;
    const news = t.transmissions.filter((x) => x.result === 'new').length;
    let msg;
    if (S.frame === 0) {
      msg = cold
        ? `Tick 0: every router originates an <b>LSA</b> describing its own links (the number under each router is how many LSAs it holds). Nobody can route yet: a link is only used once <i>both</i> ends have advertised it.`
        : `Tick 0: the routers touching the change (${t.originated.map((n) => `<b>${esc(n)}</b>`).join(', ') || 'none'}) notice it, bump their LSA sequence number, rerun SPF and start flooding.`;
    } else {
      msg = `Tick ${S.frame}: <b>${t.transmissions.length}</b> LSA${t.transmissions.length === 1 ? '' : 's'} arrived; ${news} were new and get flooded on, ${t.transmissions.length - news} were duplicates and are only acknowledged.`;
      if (t.changes.length) msg += ` ${changed.size} router${changed.size === 1 ? '' : 's'} reran SPF and changed routes.`;
    }
    if (last) {
      msg += `<br><br><b>Flooding finished.</b> Routes were final after tick <b>${r.ticks_to_converge}</b>. ` +
        `${r.lsa_messages} LSAs + ${r.ack_messages} acks = ${r.messages} messages (${r.bytes} bytes), ${r.duplicates} duplicates, ${r.spf_runs} SPF runs.`;
    }
    $('narrationText').innerHTML = msg;

    // routing table of the selected router
    document.querySelectorAll('#routerPick button').forEach((b) => b.classList.toggle('on', b.dataset.r === S.router));
    $('tableTitle').textContent = `SPF result at ${S.router}`;
    $('table').querySelector('thead').innerHTML = '<tr><th>Dest</th><th>Cost</th><th>Next hop</th></tr>';
    const mine = t.changes.filter((c) => c.node === S.router);
    $('table').querySelector('tbody').innerHTML = ids.map((d) => {
      const e = t.tables[S.router][d]; const ch = mine.find((c) => c.dest === d);
      return `<tr><td>${esc(d)}</td><td class="${ch ? 'chg' : ''} ${e.cost >= S.INF ? 'bad' : ''}">${fmt(e.cost)}</td><td>${e.next_hop ? esc(e.next_hop) : '–'}</td></tr>`;
    }).join('');

    // LSDB of the selected router
    $('lsdbTitle').textContent = `Link-state database of ${S.router}`;
    const db = t.lsdb[S.router] || {};
    const arrivedNow = new Set(t.transmissions.filter((x) => x.to === S.router && x.result === 'new').map((x) => x.origin));
    $('lsdb').querySelector('tbody').innerHTML = ids.map((o) =>
      `<tr><td><i class="dot" style="background:${routerColor(o)}"></i>${esc(o)}</td><td class="${arrivedNow.has(o) ? 'chg' : ''}">${db[o] ?? '–'}</td>` +
      `<td>${arrivedNow.has(o) ? '<b>just arrived</b>' : db[o] != null ? 'stored' : '<span class="muted">not received</span>'}</td></tr>`).join('');

    $('log').innerHTML = t.transmissions.slice(0, 80).map((x) =>
      `<li class="${x.to === S.router || x.from === S.router ? 'cur' : ''}">${esc(x.from)} → ${esc(x.to)}: LSA(${esc(x.origin)}, seq ${x.seq}) <b>${x.result}</b></li>`).join('') || '<li>no LSAs in flight</li>';
  }

  RC.renderers.ls = render;
  RC.modes.ls = { enter: syncForm };

  RC.on('ready', () => {
    $('lsType').addEventListener('change', syncForm);
    $('lsRun').addEventListener('click', () => guarded(run));
    syncForm();
  });
})();
