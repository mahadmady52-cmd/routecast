/* Quiz mode: before the stepper reveals the next Dijkstra step or DV round, the user predicts it. */
(() => {
  'use strict';
  const { S, $, esc, guarded } = RC;
  const Q = { score: 0, total: 0, askedAt: null, answer: null, mode: null };
  const fmt = (v) => (v >= S.INF ? '∞' : v);
  const GATED = ['stNext', 'stPlay', 'stLast', 'stRange'];

  const active = () => (S.view === 'dijkstra' && $('djQuiz').checked) || (S.view === 'dv' && $('dvQuiz').checked);

  function lock(on) {
    GATED.forEach((id) => { $(id).disabled = on; });
    S.quizLock = on;
  }

  function showScore() {
    $('quizScore').textContent = Q.total ? `${Q.score} / ${Q.total}` : '';
    $('quizSave').disabled = !Q.total;
  }

  function reset() {
    Q.askedAt = null; Q.answer = null;
    $('quizBox').hidden = true; lock(false);
  }

  function ask() {
    if (!active()) { reset(); return; }
    if (S.frame >= S.frames - 1) {
      lock(false);
      $('quizBox').hidden = false;
      $('quizQ').innerHTML = `<b>Finished.</b> You scored ${Q.score} out of ${Q.total}. Save the score to the run history, or press Run again for another round.`;
      $('quizA').innerHTML = '';
      return;
    }
    if (Q.askedAt === S.frame && Q.mode === S.view) return;  // question already on screen
    Q.askedAt = S.frame; Q.mode = S.view;
    $('quizBox').hidden = false; $('quizFeedback').innerHTML = '';
    if (S.view === 'dijkstra') askDijkstra(); else askDV();
    showScore();
  }

  function askDijkstra() {
    const step = S.dj.steps[S.frame];
    const settled = new Set(S.frame === 0 ? [] : S.dj.steps[S.frame - 1].settled);
    const choices = S.nodes.getIds().sort().filter((n) => !settled.has(n));
    Q.answer = { kind: 'dj', node: step.visited, distance: step.distance };
    lock(true);
    $('quizQ').innerHTML = S.frame === 0
      ? 'Which router does Dijkstra settle <b>first</b>?'
      : 'Which router will Dijkstra settle <b>next</b>? (Look at the tentative distances in the table.)';
    $('quizA').innerHTML = choices.map((n) => `<button data-a="${esc(n)}">${esc(n)}</button>`).join('');
  }

  function askDV() {
    const run = S.dv.run, next = run.rounds[S.frame + 1];
    lock(true);
    if (!next.changes.length) {
      Q.answer = { kind: 'dv-none' };
      $('quizQ').innerHTML = `Will <b>any</b> routing table change in round ${S.frame + 1}?`;
      $('quizA').innerHTML = '<button data-a="yes">Yes</button><button data-a="no">No, it has converged</button>';
      return;
    }
    const mine = next.changes.filter((c) => c.node === S.router);
    const pool = mine.length ? mine : next.changes;
    const c = pool[Math.floor(Math.random() * pool.length)];
    Q.answer = { kind: 'dv', change: c };
    const hops = S.nodes.getIds().sort().filter((n) => n !== c.node);
    $('quizQ').innerHTML = `After round ${S.frame + 1}, what will router <b>${esc(c.node)}</b>'s route to <b>${esc(c.dest)}</b> be? ` +
      `<small class="muted">(now: ${fmt(c.old_cost)} via ${esc(c.old_next_hop ?? '–')})</small>`;
    $('quizA').innerHTML = `<label class="inline">Cost <input id="qCost" type="text" placeholder="number or inf"></label>` +
      `<label class="inline">Next hop <select id="qHop"><option value="">none (unreachable)</option>${hops.map((n) => `<option>${esc(n)}</option>`).join('')}</select></label>` +
      '<button data-a="submit" class="primary">Check</button>';
  }

  function check(value) {
    const a = Q.answer; if (!a) return;
    let ok, explain;
    if (a.kind === 'dj') {
      ok = value === a.node;
      explain = `<b>${esc(a.node)}</b> had the smallest tentative distance (${a.distance}) among unsettled routers, so it is settled next.`;
    } else if (a.kind === 'dv-none') {
      ok = value === 'no';
      explain = 'No neighbour learned anything new last round, so no table can change: the network has <b>converged</b>.';
    } else {
      const raw = ($('qCost').value || '').trim().toLowerCase();
      const cost = ['inf', '∞', 'infinity', String(S.INF)].includes(raw) ? S.INF : parseInt(raw, 10);
      const hop = $('qHop').value || null;
      const c = a.change;
      const wantHop = c.new_cost >= S.INF ? null : c.new_next_hop;
      ok = cost === c.new_cost && (c.new_cost >= S.INF || hop === wantHop);
      explain = `${esc(c.node)} → ${esc(c.dest)} becomes <b>${fmt(c.new_cost)}</b> via <b>${esc(wantHop ?? '–')}</b>: ` +
        (c.new_cost >= S.INF ? 'no neighbour offers a usable route any more.' : `the cheapest neighbour cost plus that neighbour's advertised distance.`);
    }
    Q.total += 1; if (ok) Q.score += 1;
    $('quizFeedback').innerHTML = (ok ? '<span class="good">✓ Correct.</span> ' : '<span class="bad">✗ Not quite.</span> ') + explain;
    $('quizA').innerHTML = '';
    showScore();
    Q.answer = null;
    lock(false);
    setTimeout(() => { if (active()) RC.goto(S.frame + 1); }, 1100);
  }

  async function saveScore() {
    if (!Q.total) return;
    await RC.api('/api/quiz/score', { mode: Q.mode === 'dv' ? 'distance vector' : 'dijkstra', correct: Q.score, total: Q.total });
    $('quizFeedback').innerHTML = `Saved ${Q.score}/${Q.total} to the run history.`;
    Q.score = 0; Q.total = 0; showScore();
  }

  RC.on('render', (view) => { if (view === 'dijkstra' || view === 'dv') ask(); else reset(); });
  RC.on('invalidate', reset);
  RC.on('frames', () => { Q.askedAt = null; });
  RC.on('ready', () => {
    ['djQuiz', 'dvQuiz'].forEach((id) => $(id).addEventListener('change', () => { Q.askedAt = null; if (S.view) ask(); else reset(); }));
    $('quizA').addEventListener('click', (e) => {
      const b = e.target.closest('button[data-a]'); if (!b) return;
      check(b.dataset.a === 'submit' ? null : b.dataset.a);
    });
    $('quizA').addEventListener('keydown', (e) => { if (e.key === 'Enter' && e.target.id === 'qCost') check(null); });
    $('quizSave').addEventListener('click', () => guarded(saveScore));
    // Keyboard stepping must respect the quiz lock too.
    document.addEventListener('keydown', (e) => { if (S.quizLock && ['ArrowRight', ' '].includes(e.key)) e.stopImmediatePropagation(); }, true);
  });
})();
