/* Library tab: topologies saved in SQLite, Internet Topology Zoo networks, and run history. */
(() => {
  'use strict';
  const { S, $, esc, api, guarded, pct } = RC;
  const KIND_NAME = { dijkstra: 'Dijkstra', dv: 'Distance vector', ls: 'Link-state', lab: 'Failure lab', live: 'Live network',
    experiment: 'LS vs DV experiment', scaling: 'DV scaling', quiz: 'Quiz' };

  async function getJson(url, opts) {
    const res = await fetch(url, opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
    return data;
  }

  function currentData() {
    const pos = S.net.getPositions();
    return {
      nodes: S.nodes.getIds().map((id) => ({ id, x: Math.round(pos[id].x), y: Math.round(pos[id].y), label: S.labels[id] || undefined })),
      edges: S.edges.get().map((e) => ({ source: e.from, target: e.to, cost: e.cost })),
    };
  }

  function openTopology(topo, positions, labels, message) {
    RC.setMode('dijkstra');
    RC.setTopology(topo, positions, labels);
    $('narrationText').innerHTML = message;
  }

  /* ------------------------------------------------------------- saved topologies */
  async function loadSaved() {
    const list = await getJson('/api/topologies');
    $('libTopos').innerHTML = list.length ? list.map((t) =>
      `<li><div><b>${esc(t.name)}</b><br><small class="muted">${t.routers} routers · ${t.links} links · ${esc(t.source)} · ${esc(t.updated_at.replace('T', ' ').slice(0, 16))}</small></div>` +
      `<div class="btnrow"><button data-open="${t.id}">Open</button><button data-del="${t.id}" class="danger">Delete</button></div></li>`).join('')
      : '<li class="muted">Nothing saved yet. Build or load a network, name it above and press Save current.</li>';
  }

  async function save() {
    const name = $('libName').value.trim();
    if (!name) throw new Error('Give the topology a name first.');
    if (!S.nodes.length) throw new Error('The current topology is empty.');
    const body = { name, data: currentData() };
    let res = await fetch('/api/topologies', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (res.status === 400) {
      const err = (await res.json()).error || '';
      if (!/already exists/.test(err)) throw new Error(err);
      if (!confirm(`Replace the saved topology "${name}"?`)) return;
      res = await fetch('/api/topologies', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ ...body, overwrite: true }) });
      if (!res.ok) throw new Error((await res.json()).error);
    }
    $('libName').value = '';
    await loadSaved();
  }

  async function openSaved(id) {
    const t = await getJson(`/api/topologies/${id}`);
    const nodes = t.data.nodes.map((n) => (typeof n === 'string' ? { id: n } : n));
    const positions = {}, labels = {};
    nodes.forEach((n) => { if (Number.isFinite(n.x) && Number.isFinite(n.y)) positions[n.id] = [n.x, n.y]; if (n.label) labels[n.id] = n.label; });
    openTopology({ nodes: nodes.map((n) => n.id), edges: t.data.edges }, positions, labels,
      `Opened saved topology <b>${esc(t.name)}</b> (${nodes.length} routers).`);
  }

  async function deleteSaved(id) {
    if (!confirm('Delete this saved topology? This cannot be undone.')) return;
    await getJson(`/api/topologies/${id}`, { method: 'DELETE' });
    await loadSaved();
  }

  /* ------------------------------------------------------------- topology zoo */
  async function loadZoo() {
    const list = await getJson('/api/zoo');
    $('zooList').innerHTML = list.map((z) =>
      `<li><div><b>${esc(z.name)}</b> <small class="muted">${z.routers} routers · ${z.links} links</small><br><small>${esc(z.description)}</small></div>` +
      `<div class="btnrow"><button data-zoo="${esc(z.name)}">Load</button></div></li>`).join('');
  }

  function zooMessage(r) {
    const costs = r.cost_mode === 'hops' ? 'every link costs 1'
      : `link cost = great-circle distance, 1 unit ≈ ${r.km_per_cost_unit} km (scaled so no shortest path reaches infinity)`;
    const notes = [r.dropped_routers ? `${r.dropped_routers} disconnected router(s) dropped` : '',
      r.missing_coordinates ? `${r.missing_coordinates} router(s) had no coordinates and were placed automatically` : ''].filter(Boolean).join('; ');
    return `Loaded <b>${esc(r.name)}</b>: ${esc(r.description)}. ${r.topology.nodes.length} routers, ${r.topology.edges.length} links; ${costs}.` +
      (notes ? ` <br><small>${esc(notes)}.</small>` : '') + ' Hover a router to see its city.';
  }

  async function openZoo(name) {
    const r = await getJson(`/api/zoo/${encodeURIComponent(name)}?cost=${$('zooCost').value}`);
    openTopology(r.topology, r.positions, r.labels, zooMessage(r));
  }

  async function importGml(file) {
    if (file.size > 2_000_000) throw new Error('That file is too large (2 MB limit).');
    const r = await api('/api/zoo/import', { gml: await file.text(), cost_mode: $('zooCost').value });
    openTopology(r.topology, r.positions, r.labels, zooMessage(r));
  }

  /* ------------------------------------------------------------- run history */
  function summarize(run) {
    const s = run.summary;
    switch (run.kind) {
      case 'dijkstra': return `${s.steps} steps, ${s.reachable} reachable`;
      case 'dv': return `${s.converged ? 'converged in ' + s.rounds_to_converge + ' rounds' : 'did not converge'}, ${s.messages} msgs, ${s.bytes} B`;
      case 'ls': return `final after tick ${s.ticks_to_converge}, ${s.lsa_messages} LSAs + ${s.ack_messages} acks, ${s.bytes} B`;
      case 'lab': return Object.entries(s).map(([p, v]) => `${p === 'ls' ? 'LS' : esc(p)}: ${v.time} / ${pct(v.loss_rate)} lost`).join(' · ');
      case 'live': return (s.measurements || []).map((m) => `${esc(m.event)}: ${m.seconds}s`).slice(0, 4).join(' · ') + ` · ${s.packets} pkts`;
      case 'experiment': return `${(s.rows || []).length} sizes · <a href="/api/runs/${run.id}/raw.csv" download>per-trial CSV</a>`;
      case 'scaling': return `${(s.rows || []).length} sizes`;
      case 'quiz': return `${s.correct}/${s.total} (${s.percent}%)`;
      default: return '';
    }
  }

  async function loadHistory() {
    const kind = $('histKind').value;
    const runs = await getJson('/api/runs?limit=200' + (kind ? `&kind=${kind}` : ''));
    $('histCsv').href = '/api/runs.csv' + (kind ? `?kind=${kind}` : '');
    $('histTable').querySelector('tbody').innerHTML = runs.length ? runs.map((r) =>
      `<tr><td>${r.id}</td><td>${esc(r.created_at.replace('T', ' ').slice(0, 19))}</td><td>${esc(KIND_NAME[r.kind] || r.kind)}</td>` +
      `<td>${esc(r.label)}</td><td>${r.routers ?? '–'}</td><td>${summarize(r)}</td></tr>`).join('')
      : '<tr><td colspan="6" class="muted">No runs recorded yet. Every simulation, experiment and live session is saved here automatically.</td></tr>';
  }

  async function clearHistory() {
    if (!confirm('Delete the whole run history? This cannot be undone.')) return;
    await getJson('/api/runs', { method: 'DELETE' });
    await loadHistory();
  }

  RC.modes.lib = {
    panel: 'libPanel',
    enter() { guarded(() => Promise.all([loadSaved(), loadZoo(), loadHistory()])); },
  };

  RC.on('ready', () => {
    $('libSave').addEventListener('click', () => guarded(save));
    $('libName').addEventListener('keydown', (e) => { if (e.key === 'Enter') guarded(save); });
    $('libTopos').addEventListener('click', (e) => {
      const b = e.target.closest('button'); if (!b) return;
      if (b.dataset.open) guarded(() => openSaved(b.dataset.open));
      if (b.dataset.del) guarded(() => deleteSaved(b.dataset.del));
    });
    $('zooList').addEventListener('click', (e) => { const b = e.target.closest('button[data-zoo]'); if (b) guarded(() => openZoo(b.dataset.zoo)); });
    $('zooImport').addEventListener('click', () => $('zooFile').click());
    $('zooFile').addEventListener('change', (e) => guarded(async () => { const f = e.target.files[0]; e.target.value = ''; if (f) await importGml(f); }));
    $('histKind').addEventListener('change', () => guarded(loadHistory));
    $('histRefresh').addEventListener('click', () => guarded(loadHistory));
    $('histClear').addEventListener('click', () => guarded(clearHistory));
  });
})();
