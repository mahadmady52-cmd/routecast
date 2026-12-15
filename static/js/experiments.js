/* Experiments tab: link-state vs distance-vector scaling study (plus the original DV study). */
(() => {
  'use strict';
  const { $, esc, api, guarded, MODE_COLOR, PROTOCOLS, pct } = RC;
  const SHORT = { ls: 'link-state', none: 'DV none', split: 'DV split horizon', poison: 'DV poison reverse' };
  const METRICS = [
    { key: 'time', title: 'Time to re-converge', unit: 'rounds / ticks', fmt: (v) => v },
    { key: 'messages', title: 'Control messages sent', unit: 'messages', fmt: (v) => Math.round(v) },
    { key: 'bytes', title: 'Control traffic', unit: 'bytes', fmt: (v) => (v >= 1000 ? (v / 1000).toFixed(1) + 'k' : Math.round(v)) },
    { key: 'loss_rate', title: 'Data packets lost while converging', unit: '% of packets', fmt: pct, scale: 100 },
  ];
  let last = null;

  /** Round an axis maximum up to 1, 2, 2.5, 5 or 10 times a power of ten, so the 4 gridlines get round labels. */
  function niceMax(v) {
    const p = 10 ** Math.floor(Math.log10(v));
    return [1, 2, 2.5, 5, 10].map((m) => m * p).find((x) => x >= v * 1.02) || 10 * p;
  }

  function sizes() {
    const list = $('expSizes').value.split(',').map((s) => parseInt(s.trim(), 10));
    if (!list.length || list.length > 8 || list.some((n) => !Number.isInteger(n) || n < 3 || n > 30)) {
      throw new Error('Sizes must be 1-8 whole numbers between 3 and 30, e.g. 4, 8, 12.');
    }
    return list;
  }

  function syncKind() {
    const scaling = $('expKind').value === 'scaling';
    $('expScaling').hidden = !scaling;
    $('expProtocols').hidden = scaling;
  }

  async function run() {
    syncKind();
    if ($('expKind').value === 'scaling') return RC.runScaling();
    const btn = $('expRun');
    btn.disabled = true; btn.textContent = 'Running…';
    try {
      last = await api('/api/protocols/scaling', {
        sizes: sizes(), trials: parseInt($('expTrials').value, 10), failure: $('expFail').value, max_cost: parseInt($('expCost').value, 10),
      });
      show(last);
    } finally { btn.disabled = false; btn.textContent = 'Run experiment'; }
  }

  function chart(rows, metric) {
    const W = 340, H = 210, P = { l: 46, r: 10, t: 30, b: 34 };
    const xs = rows.map((r) => r.n), minX = Math.min(...xs), maxX = Math.max(...xs);
    const val = (r, p) => (r[p][metric.key] == null ? null : r[p][metric.key] * (metric.scale || 1));
    const maxY = niceMax(Math.max(metric.scale ? 5 : 1, ...rows.flatMap((r) => PROTOCOLS.map((p) => val(r, p))).filter((v) => v != null)));
    const X = (n) => P.l + (maxX === minX ? 0.5 : (n - minX) / (maxX - minX)) * (W - P.l - P.r);
    const Y = (v) => P.t + (1 - v / maxY) * (H - P.t - P.b);
    let out = `<text x="${P.l}" y="14" fill="#e6ecf8" font-size="12" font-weight="600">${esc(metric.title)}</text>`;
    for (let i = 0; i <= 4; i++) {
      const v = maxY * i / 4;
      out += `<line x1="${P.l}" x2="${W - P.r}" y1="${Y(v)}" y2="${Y(v)}" stroke="#243252"/>` +
        `<text x="${P.l - 6}" y="${Y(v) + 4}" fill="#8fa0c0" font-size="10" text-anchor="end">${metric.scale ? Math.round(v) + '%' : v >= 1000 ? +(v / 1000).toFixed(1) + 'k' : +v.toFixed(1)}</text>`;
    }
    rows.forEach((r) => { out += `<text x="${X(r.n)}" y="${H - 18}" fill="#8fa0c0" font-size="10" text-anchor="middle">${r.n}</text>`; });
    out += `<text x="${(W + P.l) / 2}" y="${H - 4}" fill="#8fa0c0" font-size="10" text-anchor="middle">routers (${esc(metric.unit)})</text>`;
    PROTOCOLS.forEach((p) => {
      const pts = rows.filter((r) => val(r, p) != null).map((r) => [X(r.n), Y(val(r, p)), r]);
      out += `<polyline fill="none" stroke="${MODE_COLOR[p]}" stroke-width="2.2" points="${pts.map((q) => q[0] + ',' + q[1]).join(' ')}"/>`;
      pts.forEach(([x, y, r]) => { out += `<circle cx="${x}" cy="${y}" r="3" fill="${MODE_COLOR[p]}"><title>${SHORT[p]}, ${r.n} routers: ${metric.fmt(r[p][metric.key])}</title></circle>`; });
    });
    return `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="${esc(metric.title)} versus network size">${out}</svg>`;
  }

  function show(r) {
    const rows = r.rows.filter((x) => x.trials_used > 0);
    if (!rows.length) {
      $('protoCharts').innerHTML = '';
      $('protoTakeaway').textContent = 'No usable networks for that setting (very small networks may have no link of that kind). Try bigger sizes.';
      return;
    }
    const legend = `<div class="chart-legend">${PROTOCOLS.map((p) => `<span><i style="background:${MODE_COLOR[p]}"></i>${SHORT[p]}</span>`).join('')}</div>`;
    $('protoCharts').innerHTML = legend + METRICS.map((m) => `<div class="chartbox">${chart(rows, m)}</div>`).join('');

    const thead = '<tr><th>Routers</th><th>Trials</th>' + METRICS.map((m) => `<th>${esc(m.title)}<br><small>LS / none / split / poison</small></th>`).join('') + '</tr>';
    $('protoTable').querySelector('thead').innerHTML = thead;
    $('protoTable').querySelector('tbody').innerHTML = rows.map((x) => `<tr><td>${x.n}</td><td>${x.trials_used}</td>` +
      METRICS.map((m) => `<td>${PROTOCOLS.map((p) => (x[p][m.key] == null ? '–' : m.fmt(x[p][m.key]))).join(' / ')}</td>`).join('') + '</tr>').join('');

    const big = rows[rows.length - 1];
    const faster = (big.none.time / Math.max(big.ls.time, 0.01)).toFixed(1);
    let txt = `At ${big.n} routers, link-state re-converged in ${big.ls.time} ticks versus ${big.none.time} rounds for plain distance-vector (${faster}x faster), ` +
      `losing ${pct(big.ls.loss_rate)} of data packets during recovery versus ${pct(big.none.loss_rate)}. `;
    txt += r.failure === 'bridge'
      ? 'Because the failed link split the network, plain distance-vector counts to infinity; split horizon and poison reverse cut that short. '
      : 'With a backup path available, all distance-vector variants recover in a similar number of rounds. ';
    txt += big.ls.messages > big.none.messages
      ? 'The price of link-state is control traffic: flooding plus acknowledgements sends more messages.'
      : 'Link-state also sent fewer control messages here, because only the routers next to the failure originate new LSAs.';
    $('protoTakeaway').textContent = txt;
    $('protoCsv').hidden = false;
  }

  function downloadCsv() {
    if (!last || !last.raw.length) return;
    const cols = Object.keys(last.raw[0]);
    const cell = (v) => { const s = String(v); return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s; };
    const text = [cols.join(','), ...last.raw.map((r) => cols.map((c) => cell(r[c])).join(','))].join('\n');
    const url = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
    const a = document.createElement('a'); a.href = url; a.download = `routecast-ls-vs-dv-${last.failure}.csv`; a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  RC.modes.exp = { panel: 'expPanel', enter: syncKind };
  RC.on('ready', () => {
    $('expKind').addEventListener('change', syncKind);
    $('expRun').addEventListener('click', () => guarded(run));
    $('protoCsv').addEventListener('click', downloadCsv);
  });
})();
