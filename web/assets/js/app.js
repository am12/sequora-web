// Workspace: compose an analysis, follow it live, read its claims.
import { api, getConfig, getMe, money } from './api.js?v=20261209-login2';
import { $, h } from './dom.js';
import { SERVERS, describeKind, duration, inspectSequence, linkFor, relativeTime, richText, titleCase } from './format.js';
import { mountSignIn } from './signin.js?v=20261209-login2';

const state = { cfg: null, me: null, runs: [], stream: null, timer: null, draft: { sequence: '', question: '', title: '' } };
const view = () => $('[data-view]');

async function init() {
  state.cfg = await getConfig();
  state.me = await getMe();
  $('[data-allowance]').textContent = money(state.cfg.per_user_usd);
  if (!state.me) return showSignIn();
  showWorkspace();
}

function showSignIn() {
  $('[data-signin-view]').hidden = false;
  mountSignIn($('[data-signin]'), {
    onSignedIn: (me) => {
      state.me = me;
      $('[data-signin-view]').hidden = true;
      showWorkspace();
    },
  });
}

async function showWorkspace() {
  $('[data-shell]').hidden = false;
  $('[data-account]').hidden = false;
  $('[data-account-email]').textContent = state.me.email;
  $('[data-admin-link]').hidden = !state.me.is_admin;
  $('[data-signout]').onclick = async () => {
    await api('api/auth/logout', { method: 'POST', body: {} }).catch(() => {});
    window.location.href = './';
  };
  renderBalance();
  await loadHistory();
  window.addEventListener('hashchange', route);
  route();
}

function renderBalance() {
  const b = state.me.balance;
  $('[data-balance-amount]').textContent = money(b.remaining_usd);
  $('[data-balance]').title = `${money(b.spent_usd)} spent of ${money(b.limit_usd)}` + (b.held_usd > 0 ? `, ${money(b.held_usd)} reserved for a run in progress` : '');
  $('[data-balance-fill]').style.width = `${Math.max(0, Math.min(100, (b.remaining_usd / b.limit_usd) * 100))}%`;
}

async function refreshMe() {
  const me = await getMe();
  if (me) { state.me = me; renderBalance(); }
}

// ── history ─────────────────────────────────────────────────────────────

async function loadHistory() {
  const { runs } = await api('api/runs');
  state.runs = runs;
  renderHistory();
}

function renderHistory() {
  const current = currentRunId();
  const list = $('[data-history]');
  list.replaceChildren(...state.runs.map((r) => h('li', {},
    h('a', { class: `history-item${r.id === current ? ' active' : ''}`, href: `#/runs/${r.id}` },
      h('span', { class: 'history-item-title' }, r.title),
      h('span', { class: 'history-item-meta' },
        h('span', { class: `dot dot-${r.status}`, title: titleCase(r.status) }),
        relativeTime(r.created_at),
        r.cost_usd ? ` · ${money(r.cost_usd)}` : '')))));
  $('[data-history-empty]').hidden = state.runs.length > 0;
}

const currentRunId = () => (location.hash.match(/^#\/runs\/([a-f0-9]+)/) || [])[1];

function route() {
  closeStream();
  const id = currentRunId();
  renderHistory();
  if (id) openRun(id);
  else showComposer();
}

function closeStream() {
  if (state.stream) { state.stream.close(); state.stream = null; }
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
}

// ── composer ────────────────────────────────────────────────────────────

function showComposer() {
  const { cfg, draft } = state;

  const seqInfo = h('span', { class: 'hint' }, 'FASTA or plain sequence');
  const seq = h('textarea', { class: 'textarea mono seq-input', rows: 7, spellcheck: 'false', autocomplete: 'off',
    placeholder: '>my_sequence\nMKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQ…', 'aria-label': 'Sequence' });
  seq.value = draft.sequence;
  const question = h('textarea', { class: 'textarea', rows: 3, maxlength: String(cfg.max_question_length),
    placeholder: 'What would you like to know? For example: identify this protein and its function.', 'aria-label': 'Question' });
  question.value = draft.question;
  const error = h('p', { class: 'form-error', role: 'alert', hidden: true });
  const submit = h('button', { class: 'btn btn-primary', type: 'submit' }, 'Run Sequora ', h('span', { class: 'arrow', 'aria-hidden': 'true' }, '→'));
  const reserveNote = h('p', { class: 'form-note' });

  function updateSeqInfo() {
    const info = inspectSequence(seq.value, cfg.max_sequence_length);
    seqInfo.className = `hint${info.error ? ' hint-error' : ''}`;
    seqInfo.textContent = info.empty ? 'FASTA or plain sequence' : info.error || describeKind(info.kind, info.length);
    return info;
  }

  function updateReserve() {
    const remaining = state.me.balance.remaining_usd;
    const low = remaining < cfg.min_balance_usd;
    submit.disabled = low;
    reserveNote.replaceChildren(low
      ? `Your demo balance (${money(remaining)}) is used up.`
      : `Up to ${money(Math.min(cfg.max_run_usd, remaining))} of your ${money(remaining)} is reserved while the run is in progress. You are charged only for what it uses.`);
  }

  const examples = h('div', { class: 'examples' }, ...cfg.examples.map((ex) =>
    h('button', { class: 'example', type: 'button', onclick: () => {
      seq.value = ex.sequence;
      question.value = ex.question;
      Object.assign(draft, { sequence: ex.sequence, question: ex.question, title: ex.label });
      updateSeqInfo();
    } }, h('span', { class: 'example-label' }, ex.label), h('span', { class: 'example-kind' }, ex.kind))));

  seq.addEventListener('input', () => { draft.sequence = seq.value; draft.title = ''; updateSeqInfo(); });
  question.addEventListener('input', () => { draft.question = question.value; });

  const form = h('form', { class: 'composer', novalidate: true },
    h('header', { class: 'composer-head' },
      h('h1', {}, 'New analysis'),
      h('p', {}, 'Paste a sequence and ask a question. Sequora chooses its own tools and returns claims with the evidence behind them.')),
    h('div', { class: 'field' }, h('span', { class: 'field-label' }, 'Examples'), examples),
    h('label', { class: 'field' }, h('span', { class: 'field-label' }, 'Sequence', seqInfo), seq),
    h('label', { class: 'field' }, h('span', { class: 'field-label' }, 'Question', h('span', { class: 'hint' }, 'Optional')), question),
    h('footer', { class: 'composer-foot' }, reserveNote, submit),
    error);

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    error.hidden = true;
    const info = updateSeqInfo();
    if (info.empty || info.error) {
      error.textContent = info.empty ? 'Paste a DNA, RNA or protein sequence.' : info.error;
      error.hidden = false;
      return seq.focus();
    }
    submit.disabled = true;
    try {
      const res = await api('api/runs', { method: 'POST', body: {
        sequence: seq.value, question: question.value, title: draft.title || undefined } });
      state.me = res.me;
      renderBalance();
      Object.assign(state.draft, { sequence: '', question: '', title: '' });
      await loadHistory();
      location.hash = `#/runs/${res.id}`;
    } catch (err) {
      error.textContent = err.message;
      error.hidden = false;
      submit.disabled = false;
      if (err.status === 401) location.reload();
    }
  });

  view().replaceChildren(form);
  updateSeqInfo();
  updateReserve();
}

// ── run view ────────────────────────────────────────────────────────────

async function openRun(id) {
  let run;
  try {
    run = await api(`api/runs/${id}`);
  } catch (err) {
    view().replaceChildren(h('div', { class: 'empty-state' }, h('h1', {}, 'Analysis not found'), h('p', {}, err.message),
      h('a', { class: 'btn btn-secondary', href: '#/new' }, 'New analysis')));
    return;
  }
  if (currentRunId() !== id) return;

  const ui = buildRunView(run);
  view().replaceChildren(ui.root);
  window.scrollTo({ top: 0 });

  const live = { started: null, tools: new Map(), toolCount: 0 };
  const es = new EventSource(`api/runs/${id}/events`);
  state.stream = es;
  es.onmessage = (msg) => handleEvent(JSON.parse(msg.data), run, ui, live);
  es.addEventListener('close', () => { es.close(); });
}

function buildRunView(run) {
  const pill = h('span', { class: 'status-pill' });
  const cost = h('span', { class: 'run-cost' });
  const cancel = h('button', { class: 'btn btn-quiet btn-small', type: 'button', hidden: true }, 'Cancel');
  const download = h('button', { class: 'btn btn-secondary btn-small', type: 'button', hidden: true }, 'Download JSON');
  const traceList = h('ol', { class: 'trace-list' });
  const traceCount = h('span', { class: 'trace-count' });
  const findings = h('div', { class: 'findings' });

  cancel.addEventListener('click', async () => {
    cancel.disabled = true;
    await api(`api/runs/${run.id}/cancel`, { method: 'POST', body: {} }).catch(() => {});
  });

  const root = h('article', { class: 'run' },
    h('header', { class: 'run-head' },
      h('div', { class: 'run-title-row' }, h('h1', {}, run.title), h('div', { class: 'run-actions' }, pill, cancel, download)),
      h('p', { class: 'run-meta' }, describeKind(run.seq_type, run.seq_length), ' · ', cost),
      run.question ? h('p', { class: 'run-question' }, run.question) : null,
      h('details', { class: 'run-input' }, h('summary', {}, 'Input sequence'), h('pre', { class: 'mono' }, formatSequence(run.sequence)))),
    h('div', { class: 'run-body' },
      findings,
      h('aside', { class: 'trace', 'aria-label': 'Trace' },
        h('div', { class: 'trace-head' }, h('h2', {}, 'Trace'), traceCount),
        traceList)));

  setPlaceholder(findings, 'queued');
  return { root, pill, cost, cancel, download, traceList, traceCount, findings };
}

function formatSequence(seq) {
  return (seq.match(/.{1,60}/g) || []).map((line) => line.match(/.{1,10}/g).join(' ')).join('\n');
}

function setPill(ui, status, text) {
  ui.pill.className = `status-pill status-${status}`;
  ui.pill.replaceChildren(h('span', { class: 'dot' }), text);
}

function setPlaceholder(findings, phase) {
  const copy = {
    queued: ['Waiting for a free slot', 'Your analysis starts as soon as one of the current runs finishes.'],
    running: ['Gathering evidence', 'Sequora is working through its tools. Claims appear here when the analysis is complete, usually within a few minutes.'],
  }[phase];
  findings.replaceChildren(h('div', { class: 'findings-placeholder' },
    h('div', { class: 'progress-line', 'aria-hidden': 'true' }),
    h('h2', {}, copy[0]), h('p', {}, copy[1])));
}

function handleEvent(ev, run, ui, live) {
  switch (ev.type) {
    case 'queued':
      setPill(ui, 'queued', ev.position > 1 ? `Queued · ${ev.position} ahead` : 'Queued');
      ui.cancel.hidden = false;
      ui.cost.textContent = money(0);
      break;
    case 'status':
      if (ev.phase === 'starting') {
        live.started = ev.t;
        setPill(ui, 'running', 'Starting');
        setPlaceholder(ui.findings, 'running');
        startTimer(ui, live);
      } else if (ev.phase === 'connected') {
        const up = Object.values(ev.servers || {}).filter((s) => s === 'connected').length;
        addTrace(ui, h('li', { class: 'trace-item trace-system' }, `Connected to ${up} tool servers`));
      } else if (ev.phase === 'budget_reached') {
        addTrace(ui, h('li', { class: 'trace-item trace-warn' }, 'Reached this run’s spending limit. Wrapping up.'));
      }
      break;
    case 'cost':
      ui.cost.textContent = `${money(ev.usd)} so far`;
      break;
    case 'tool_start':
      toolStart(ev, ui, live);
      break;
    case 'tool_end':
      toolEnd(ev, ui, live);
      break;
    case 'tool_denied': {
      const row = live.tools.get(ev.id);
      if (row) markTool(row, 'denied', ev.reason);
      break;
    }
    case 'note':
      addTrace(ui, h('li', { class: 'trace-item trace-note' }, h('span', { class: 'trace-who' }, 'Sequora'), h('p', {}, richText(ev.text))));
      break;
    case 'thinking':
      addTrace(ui, h('li', { class: 'trace-item trace-thinking' },
        h('details', {}, h('summary', {}, 'Reasoning'), h('p', {}, ev.text))));
      break;
    case 'end':
      finish(ev, run, ui, live);
      break;
    default:
      break;
  }
}

function startTimer(ui, live) {
  if (state.timer) clearInterval(state.timer);
  const tick = () => setPill(ui, 'running', `Running · ${duration(Date.now() / 1000 - live.started)}`);
  tick();
  state.timer = setInterval(tick, 1000);
}

function addTrace(ui, item) {
  const list = ui.traceList;
  const atBottom = list.scrollHeight - list.scrollTop - list.clientHeight < 40;
  list.append(item);
  if (atBottom) list.scrollTop = list.scrollHeight;
}

function toolStart(ev, ui, live) {
  if (ev.tool === 'ToolSearch') {
    const row = h('li', { class: 'trace-item trace-system' }, 'Loading tools…');
    live.tools.set(ev.id, { row, kind: 'search' });
    return addTrace(ui, row);
  }
  live.toolCount += 1;
  ui.traceCount.textContent = `${live.toolCount} tool call${live.toolCount === 1 ? '' : 's'}`;
  const params = Object.entries(ev.input || {}).map(([k, v]) => h('span', { class: 'param' }, h('span', { class: 'param-key' }, k), ' ', v));
  const status = h('span', { class: 'tool-status' });
  const time = h('span', { class: 'tool-time' });
  const out = h('details', { class: 'tool-output', hidden: true }, h('summary', {}, 'Output'), h('pre', { class: 'mono' }));
  const row = h('li', { class: 'trace-item trace-tool is-running' },
    h('div', { class: 'tool-line' }, status, h('span', { class: 'tool-name mono' }, ev.tool), h('span', { class: 'tool-server' }, SERVERS[ev.server] || ev.server), time),
    params.length ? h('div', { class: 'tool-params mono' }, params) : null,
    out);
  live.tools.set(ev.id, { row, out, time, started: ev.t, kind: 'tool' });
  addTrace(ui, row);
}

function toolEnd(ev, ui, live) {
  const entry = live.tools.get(ev.id);
  if (!entry) return;
  if (entry.kind === 'search') {
    let names = [];
    try { names = (JSON.parse(ev.detail).matches || []).map((n) => n.split('__').pop()); } catch { /* not JSON */ }
    entry.row.textContent = names.length ? `Loaded ${names.join(', ')}` : 'Loaded tools';
    return;
  }
  markTool(entry, ev.ok ? 'ok' : 'failed');
  entry.time.textContent = duration(ev.t - entry.started);
  if (ev.detail) {
    entry.out.querySelector('pre').textContent = ev.detail;
    entry.out.hidden = false;
  }
}

function markTool(entry, outcome, reason) {
  const row = entry.row || entry;
  row.classList.remove('is-running');
  row.classList.add(`is-${outcome}`);
  if (reason) row.append(h('p', { class: 'tool-reason' }, reason));
}

function finish(ev, run, ui, live) {
  closeTimer();
  ui.cancel.hidden = true;
  const labels = { done: 'Complete', failed: 'Did not finish', cancelled: 'Cancelled', interrupted: 'Interrupted' };
  setPill(ui, ev.status, labels[ev.status] || titleCase(ev.status));
  ui.cost.textContent = money(ev.cost_usd);
  for (const entry of live.tools.values()) if (entry.kind === 'tool' && entry.row.classList.contains('is-running')) markTool(entry, 'failed');

  if (ev.result) {
    renderFindings(ui.findings, ev.result, ev.error);
    ui.download.hidden = false;
    ui.download.onclick = () => downloadJson(run, ev);
  } else {
    ui.findings.replaceChildren(h('div', { class: 'findings-placeholder is-error' },
      h('h2', {}, labels[ev.status] || 'Stopped'), h('p', {}, ev.error || 'The analysis stopped before producing claims.'),
      h('a', { class: 'btn btn-secondary btn-small', href: '#/new' }, 'Start a new analysis')));
  }
  if (!live.started && ui.traceList.children.length === 0) ui.traceList.append(h('li', { class: 'trace-item trace-system' }, 'No tool activity was recorded.'));
  refreshMe();
  loadHistory();
}

function closeTimer() {
  if (state.timer) { clearInterval(state.timer); state.timer = null; }
}

function renderFindings(root, result, note) {
  const calib = new Map((result.confidence_calibration?.claims || []).map((c) => [c.index, c]));
  const claims = result.claims || [];
  root.replaceChildren(...[
    note ? h('p', { class: 'findings-note' }, note) : null,
    h('section', { class: 'summary' }, h('p', { class: 'eyebrow' }, 'Summary'), h('p', { class: 'summary-text' }, richText(result.summary || ''))),
    h('section', { class: 'claims' },
      h('div', { class: 'claims-head' }, h('p', { class: 'eyebrow' }, `Claims · ${claims.length}`),
        h('p', { class: 'claims-meta' }, `${result.total_evidence_sources ?? 0} distinct evidence sources`)),
      claims.length ? h('ol', { class: 'claim-list' }, claims.map((c, i) => renderClaim(c, calib.get(i)))) :
        h('p', { class: 'muted' }, 'No structured claims were returned for this analysis.')),
    h('p', { class: 'findings-foot' }, 'Claims are computational hypotheses grounded in the cited evidence. Confidence scores are the agent’s own estimates; check the evidence before relying on a claim.'),
  ].filter(Boolean));
}

function renderClaim(claim, calib) {
  const conf = Number(claim.confidence);
  const fill = h('span', { class: 'conf-fill' });
  fill.style.width = `${Math.round(Math.max(0, Math.min(1, conf)) * 100)}%`;
  const calibrated = calib?.status === 'applied';
  const evidence = claim.evidence || [];
  return h('li', { class: 'claim' },
    h('div', { class: 'claim-head' },
      h('span', { class: 'claim-tag' }, titleCase(claim.claim_type)),
      h('span', { class: 'conf', title: calibrated ? `Agent score ${Number(calib.raw_confidence).toFixed(2)}, calibrated to ${conf.toFixed(2)}` : 'Agent confidence' },
        h('span', { class: 'conf-bar' }, fill),
        h('b', {}, Number.isFinite(conf) ? conf.toFixed(2) : '—'),
        calibrated ? h('span', { class: 'conf-note' }, 'calibrated') : null)),
    h('p', { class: 'claim-text' }, richText(claim.statement)),
    evidence.length ? h('details', { class: 'evidence' },
      h('summary', {}, `${evidence.length} evidence source${evidence.length === 1 ? '' : 's'}`),
      h('ul', {}, evidence.map((e) => {
        const url = linkFor(e.source, e.source_id, e.url);
        return h('li', {},
          h('div', { class: 'ev-line' },
            h('span', { class: 'ev-source' }, e.source),
            e.source_id ? (url ? h('a', { class: 'ev-id mono', href: url, target: '_blank', rel: 'noopener noreferrer' }, e.source_id, ' ↗') : h('span', { class: 'ev-id mono' }, e.source_id)) : null,
            h('span', { class: 'ev-type' }, titleCase(e.type))),
          e.description ? h('p', { class: 'ev-desc' }, e.description) : null);
      }))) : null);
}

function downloadJson(run, ev) {
  const payload = { id: run.id, title: run.title, question: run.question, sequence: run.sequence,
    status: ev.status, cost_usd: ev.cost_usd, result: ev.result };
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }));
  const a = h('a', { href: url, download: `sequora-${run.id}.json` });
  document.body.append(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

init().catch((err) => {
  view()?.replaceChildren(h('p', { class: 'form-error' }, err.message));
});
