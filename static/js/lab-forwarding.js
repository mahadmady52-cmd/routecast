/* Failure lab add-ons: send a data packet while routing recovers, and chart packet loss.
 * Forwarding mirrors backend/forwarding.py: one hop per round, each router uses its table
 * at the moment the packet arrives, so transient loops and black holes show up. */
(() => {
  'use strict';
  const { S, C, $, esc, guarded, animatePackets, MODE_COLOR, PROTOCOLS } = RC;
  const TTL = 32;
  const HOP_MS = 650;
  let sending = false;

  function adjacency(topo) {
    const adj = {};
    topo.nodes.forEach((n) => { adj[n] = new Set(); });
    topo.edges.forEach((e) => { adj[e.source].add(e.target); adj[e.target].add(e.source); });
    return adj;
  }

  function forward(timeline, adj, src, dst, start) {
    const hops = [src];
    let cur = src, t = start, ttl = TTL;
    while (cur !== dst) {
      const table = timeline[Math.min(t, timeline.length - 1)][cur] || {};
      const e = table[dst];
      if (!e || e.next_hop == null || e.cost >= S.INF) return { hops, status: 'no_route' };
      if (!adj[cur].has(e.next_hop)) return { hops, status: 'link_down', next: e.next_hop };
      if (--ttl <= 0) return { hops, status: 'looped' };
      cur = e.next_hop; t += 1; hops.push(cur);
    }
    return { hops, status: 'delivered' };
  }

  const wait = (ms) => new Promise((res) => setTimeout(res, ms));

  async function send() {
    if (!S.lab || sending) return;
    const src = $('pktFrom').value, dst = $('pktTo').value;
    if (src === dst) throw new Error('Pick two different routers.');
    const run = RC.labRun(S.lab.mode);
    const timeline = run.rounds.map((r) => r.tables);
    const start = S.frame;
    const res = forward(timeline, adjacency(S.lab.afterTopo), src, dst, start);
    sending = true; RC.stop(); $('pktSend').disabled = true;
    S.quietFlights = true;  // keep LSA dots out of the way while the packet moves
    try {
      $('pktOut').innerHTML = `packet ${esc(src)} → ${esc(dst)} leaves ${esc(src)} at ${S.lab.mode === 'ls' ? 'tick' : 'round'} ${start}…`;
      const shown = res.hops.slice(0, 18);
      for (let i = 1; i < shown.length; i++) {
        RC.goto(Math.min(start + i - 1, S.frames - 1));
        animatePackets([{ from: shown[i - 1], to: shown[i], color: '#ffffff', r: 7, label: 'pkt' }], HOP_MS);
        await wait(HOP_MS);
      }
      if (res.status === 'link_down') {
        animatePackets([{ from: res.hops[res.hops.length - 1], to: res.next, color: C.red, r: 7, ms: HOP_MS / 2 }], HOP_MS / 2);
        await wait(HOP_MS / 2);
      }
      RC.goto(Math.min(start + res.hops.length - 1, S.frames - 1));
      const path = res.hops.map(esc).join(' → ') + (res.hops.length > shown.length ? ' …' : '');
      const why = {
        delivered: new Set(res.hops).size < res.hops.length
          ? `<span class="warn">delivered in ${res.hops.length - 1} hops, after bouncing through a transient loop</span>`
          : `<span class="good">delivered</span> in ${res.hops.length - 1} hops`,
        looped: `<span class="loop">caught in a forwarding loop: TTL expired after ${TTL} hops</span>`,
        no_route: `<span class="loop">dropped at ${esc(res.hops[res.hops.length - 1])}: no route (black hole)</span>`,
        link_down: `<span class="loop">dropped at ${esc(res.hops[res.hops.length - 1])}: its table still points across the failed link to ${esc(res.next)}</span>`,
      }[res.status];
      $('pktOut').innerHTML = `${why}<br><small>${path}</small>`;
    } finally {
      sending = false; S.quietFlights = false; $('pktSend').disabled = false;
    }
  }

  function drawLoss() {
    if (!S.lab) return;
    const svg = $('lossChart'), W = 320, H = 150, P = { l: 30, r: 10, t: 14, b: 24 };
    const series = S.lab.exp.results.map((r) => ({ p: r.protocol, pts: r.traffic.per_tick.map((x) => x.looped + x.no_route + x.link_down) }));
    const maxX = Math.max(1, ...series.map((s) => s.pts.length - 1));
    const maxY = Math.max(1, ...series.flatMap((s) => s.pts));
    const x = (i) => P.l + (i / maxX) * (W - P.l - P.r), y = (v) => P.t + (1 - v / maxY) * (H - P.t - P.b);
    let out = '';
    [0, 0.5, 1].forEach((f) => { const v = Math.round(maxY * f); out += `<line x1="${P.l}" x2="${W - P.r}" y1="${y(v)}" y2="${y(v)}" stroke="#243252"/><text x="${P.l - 5}" y="${y(v) + 3}" fill="#8fa0c0" font-size="9" text-anchor="end">${v}</text>`; });
    out += `<text x="${W / 2}" y="${H - 5}" fill="#8fa0c0" font-size="9" text-anchor="middle">round / tick the packets were sent</text>`;
    series.forEach((s) => {
      const active = s.p === S.lab.mode;
      out += `<polyline fill="none" stroke="${MODE_COLOR[s.p]}" stroke-width="${active ? 2.6 : 1.4}" opacity="${active ? 1 : 0.65}" points="${s.pts.map((v, i) => `${x(i)},${y(v)}`).join(' ')}"/>`;
    });
    if (S.view === 'lab') out += `<line x1="${x(Math.min(S.frame, maxX))}" x2="${x(Math.min(S.frame, maxX))}" y1="${P.t}" y2="${H - P.b}" stroke="#2dd4bf" stroke-dasharray="3 3"/>`;
    out += PROTOCOLS.map((m, i) => `<text x="${P.l + 4 + i * 70}" y="${P.t - 3}" fill="${MODE_COLOR[m]}" font-size="9">● ${{ ls: 'link-state', none: 'none', split: 'split hor.', poison: 'poison rev.' }[m]}</text>`).join('');
    svg.innerHTML = out;
  }

  RC.on('labReady', (lab) => {
    const ids = lab.afterTopo.nodes.slice().sort();
    const opts = ids.map((n) => `<option>${esc(n)}</option>`).join('');
    $('pktFrom').innerHTML = opts; $('pktTo').innerHTML = opts;
    $('pktFrom').value = lab.pair[0] && ids.includes(lab.pair[0]) ? lab.pair[0] : ids[0];
    $('pktTo').value = lab.pair[1] && ids.includes(lab.pair[1]) ? lab.pair[1] : ids[ids.length - 1];
    $('pktOut').textContent = 'Step to any round, then send a packet to see whether it gets through while routing is still recovering.';
  });
  RC.on('render', (view) => { if (view === 'lab') drawLoss(); });
  RC.on('ready', () => { $('pktSend').addEventListener('click', () => guarded(send)); });
})();
