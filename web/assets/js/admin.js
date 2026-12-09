// Administrator-only usage, query history and aggregate traffic.
import { api, getMe, money } from './api.js?v=20261209-login2';
import { $, h } from './dom.js';
import { relativeTime } from './format.js';
import { mountSignIn } from './signin.js?v=20261209-login2';

const root = $('[data-admin]');
const state = { days: 30, userOffset: 0, queryOffset: 0, request: 0 };
const number = (n) => Number(n || 0).toLocaleString();
const stat = (label, value, note) => h('div', { class: 'stat' },
  h('div', { class: 'stat-label' }, label), h('div', { class: 'stat-value' }, value),
  note ? h('p', { class: 'stat-note' }, note) : null);
const table = (caption, headings, rows) => h('div', { class: 'admin-scroll', tabindex: '0', 'aria-label': caption },
  h('table', { class: 'admin-table' }, h('caption', { class: 'sr-only' }, caption),
    h('thead', {}, h('tr', {}, headings.map((t) => h('th', { scope: 'col' }, t)))),
    h('tbody', {}, rows.length ? rows : h('tr', {}, h('td', { colspan: headings.length, class: 'muted' }, 'No activity to show.')))));
const section = (title, ...children) => h('section', { class: 'admin-section' }, h('h2', {}, title), ...children);

async function load() {
  const request = ++state.request;
  root.setAttribute('aria-busy', 'true');
  let data;
  try {
    data = await api(`api/admin?days=${state.days}&user_offset=${state.userOffset}&query_offset=${state.queryOffset}`);
  } catch (err) {
    if (request !== state.request) return;
    root.removeAttribute('aria-busy');
    if (err.status === 404) {
      let me;
      try { me = await getMe(); } catch { /* show retry below */ }
      if (request !== state.request) return;
      if (me === null) {
        const form = h('div', { class: 'admin-signin' });
        root.replaceChildren(h('h1', {}, 'Administrator sign-in'),
          h('p', {}, 'Sign in with an administrator email to view site statistics.'), form);
        mountSignIn(form, { onSignedIn: load });
        return;
      }
      if (me) {
        root.replaceChildren(h('h1', {}, 'Administrator access required'),
          h('p', {}, `${me.email} does not have administrator access.`), signOut());
        return;
      }
    }
    root.replaceChildren(h('h1', {}, 'Site statistics'), h('p', { class: 'form-error', role: 'alert' }, err.message),
      h('button', { class: 'btn btn-primary', onclick: load }, 'Try again'));
    return;
  }
  if (request !== state.request) return;
  root.removeAttribute('aria-busy');
  const range = h('select', { class: 'input', 'aria-label': 'Statistics period' },
    [7, 30, 90].map((days) => h('option', { value: days, selected: days === state.days }, `Last ${days} days`)));
  range.onchange = () => { state.days = Number(range.value); state.queryOffset = 0; load(); };
  const period = `${data.period.days} calendar days, including today (UTC)`;
  const completed = data.runs.by_status.done || 0;
  const failed = (data.runs.by_status.failed || 0) + (data.runs.by_status.interrupted || 0);
  root.replaceChildren(
    h('div', { class: 'admin-heading' },
      h('div', {}, h('p', { class: 'eyebrow' }, 'Administration'), h('h1', {}, 'Site statistics'),
        h('p', { class: 'muted' }, `Updated ${new Date(data.generated_at * 1000).toLocaleString()}`)),
      h('div', { class: 'admin-controls' }, range,
        h('button', { class: 'btn btn-secondary', onclick: load }, 'Refresh'), signOut())),
    h('p', { class: 'muted' }, `Selected period: ${period}. Account and lifetime totals are labeled separately.`),
    h('div', { class: 'stats' },
      stat('Accounts · all time', number(data.users_summary.total), `${number(data.users_summary.disabled)} disabled`),
      stat('New accounts', number(data.users_summary.new), 'Joined in the selected period'),
      stat('Users submitting queries', number(data.period.querying_users), 'Distinct accounts in the selected period'),
      stat('Queries submitted', number(data.period.queries), `${number(data.runs.total)} all time`),
      stat('Completed queries', number(completed), `${number(failed)} failed or interrupted in this cohort`),
      stat('Page views', number(data.traffic.period_views), 'Home and workspace loads in the selected period')),
    section('Daily activity',
      h('div', { class: 'admin-scroll', tabindex: '0', 'aria-label': 'Daily activity chart' }, activityChart(data.daily)),
      h('p', { class: 'chart-legend' }, h('span', { class: 'legend-views' }, 'Page views'), h('span', { class: 'legend-queries' }, 'Queries')),
      h('p', { class: 'form-note' }, `Traffic recording began ${new Date(data.traffic.started_at * 1000).toLocaleString()}. Earlier traffic is unavailable; the first day may be partial. Page views count server-served home and workspace loads, including repeat visits and bots. They are not unique visitors. No traffic cookies or IP addresses are stored.`),
      h('details', {}, h('summary', {}, 'View daily counts'), table('Daily activity, UTC', ['Date (UTC)', 'Page views', 'Queries', 'New accounts'],
        [...data.daily].reverse().map((d) => h('tr', {}, h('td', {}, d.date), h('td', {}, d.page_views === null ? 'Not recorded' : number(d.page_views)),
          h('td', {}, number(d.queries)), h('td', {}, number(d.new_users)))))),
      table('Page views by page', ['Page', 'Views in selected period'], data.traffic.by_path.map((p) => h('tr', {},
        h('td', {}, p.path === '/' ? 'Home' : 'Workspace'), h('td', {}, number(p.views)))))),
    section('Query outcomes',
      h('p', { class: 'form-note' }, 'Current status of queries submitted in the selected period.'),
      h('div', { class: 'admin-outcomes' }, ['queued', 'running', 'done', 'failed', 'cancelled', 'interrupted'].map((status) =>
        h('span', { class: `status-pill status-${status}` }, `${status === 'done' ? 'completed' : status}: ${number(data.runs.by_status[status])}`)))),
    section('Recent queries',
      table('Submitted queries', ['Submitted', 'User', 'Query', 'Status', 'Sequence', 'Tools', 'Cost'], data.queries.map(queryRow)),
      pager('queryOffset', data.pagination.query_offset, data.period.queries, data.pagination.limit, 'queries')),
    section('Usage and queue', h('div', { class: 'stats' },
      stat('Spend · today UTC', money(data.today_usd), data.daily_cap_usd ? `Includes reserved funds; ${money(data.daily_cap_usd)} daily cap` : 'Includes reserved funds; no daily cap'),
      stat('Spend · lifetime', money(data.total_usd), data.total_cap_usd ? `Includes reserved funds; ${money(data.total_cap_usd)} lifetime cap` : 'Includes reserved funds; no lifetime cap'),
      stat('Running now', `${data.queue.running} / ${data.queue.slots}`, `${data.queue.waiting} queued`))),
    section('Accounts',
      h('p', { class: 'form-note' }, 'All accounts, newest first. Query counts and balances are lifetime totals. Last seen updates at most once every five minutes.'),
      table('Accounts and spending limits', ['Email', 'Joined', 'Last seen', 'Queries', 'Spent + reserved', 'Limit (USD)', 'Actions'], data.users.map(userRow)),
      pager('userOffset', data.pagination.user_offset, data.users_summary.total, data.pagination.limit, 'accounts')));
}

function pager(key, offset, total, limit, label) {
  return h('div', { class: 'admin-pagination' },
    h('span', { class: 'muted' }, total ? `${number(Math.min(offset + 1, total))}–${number(Math.min(offset + limit, total))} of ${number(total)} ${label}` : `0 ${label}`),
    h('button', { class: 'btn btn-quiet btn-small', disabled: offset === 0, 'aria-label': `Previous ${label}`,
      onclick: () => { state[key] = Math.max(0, offset - limit); load(); } }, 'Previous'),
    h('button', { class: 'btn btn-quiet btn-small', disabled: offset + limit >= total, 'aria-label': `Next ${label}`,
      onclick: () => { state[key] = offset + limit; load(); } }, 'Next'));
}

function signOut() {
  return h('button', { class: 'btn btn-quiet', onclick: async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try { await api('api/auth/logout', { method: 'POST', body: {} }); await load(); }
    catch (err) { button.disabled = false; button.textContent = err.message; }
  } }, 'Sign out');
}

function queryRow(q) {
  const estimated = q.cost_usd == null;
  return h('tr', {}, h('td', { title: new Date(q.created_at * 1000).toISOString() }, relativeTime(q.created_at)),
    h('td', {}, q.email), h('td', { class: 'admin-query' },
      h('a', { href: `app#/runs/${encodeURIComponent(q.id)}` }, q.title || 'Untitled analysis'),
      q.question ? h('p', { class: 'muted' }, q.question) : null),
    h('td', {}, q.status === 'done' ? 'completed' : q.status),
    h('td', {}, `${q.seq_type} · ${number(q.seq_length)}`), h('td', {}, number(q.n_tools)),
    h('td', {}, `${money(estimated ? q.est_cost_usd : q.cost_usd)}${estimated ? ' est.' : ''}`));
}

function userRow(u) {
  const limit = h('input', { class: 'input', type: 'number', min: '0', step: '0.01', value: String(u.limit_usd), 'aria-label': `Spending limit for ${u.email}` });
  const save = h('button', { class: 'btn btn-quiet btn-small', type: 'button' }, 'Save');
  const toggle = h('button', { class: 'btn btn-quiet btn-small', type: 'button' }, u.disabled ? 'Enable' : 'Disable');
  const message = h('p', { class: 'form-note', role: 'status' });
  async function update(button, body) {
    button.disabled = true; message.textContent = '';
    try { await api(`api/admin/users/${u.id}`, { method: 'POST', body }); await load(); }
    catch (err) { message.textContent = err.message; button.disabled = false; }
  }
  save.onclick = () => {
    if (!limit.value.trim() || !limit.checkValidity()) { message.textContent = 'Enter a nonnegative spending limit.'; return; }
    update(save, { limit_usd: Number(limit.value) });
  };
  toggle.onclick = () => update(toggle, { disabled: !u.disabled });
  return h('tr', {},
    h('td', {}, u.email, u.disabled ? h('span', { class: 'muted' }, ' · disabled') : null),
    h('td', {}, relativeTime(u.created_at)), h('td', {}, u.last_seen_at ? relativeTime(u.last_seen_at) : 'Never'),
    h('td', {}, number(u.n_runs)), h('td', {}, money(u.spent_usd + u.held_usd)), h('td', {}, limit),
    h('td', {}, save, toggle, message));
}

function activityChart(days) {
  const svg = (tag, attrs, text) => {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
    if (text != null) node.textContent = text;
    return node;
  };
  const chart = svg('svg', { viewBox: '0 0 960 230', class: 'activity-chart', role: 'img', 'aria-label': 'Daily page views and submitted queries. Exact values are in the daily counts table below.' });
  const max = Math.max(2, ...days.flatMap((d) => [d.page_views || 0, d.queries]));
  const step = 880 / days.length;
  for (const fraction of [0, 0.5, 1]) {
    const y = 190 - fraction * 160;
    chart.append(svg('line', { x1: 55, x2: 940, y1: y, y2: y, class: 'chart-grid' }),
      svg('text', { x: 45, y: y + 5, 'text-anchor': 'end' }, String(max * fraction)));
  }
  days.forEach((d, i) => {
    for (const [offset, value, cls, label] of [[0, d.page_views, 'chart-views', 'page views'], [0.42, d.queries, 'chart-queries', 'queries']]) {
      if (value == null) continue;
      const height = value / max * 160;
      const bar = svg('rect', { x: 55 + i * step + offset * step, y: 190 - height, width: Math.max(1, step * 0.36), height, class: cls });
      bar.append(svg('title', {}, `${d.date}: ${number(value)} ${label}`));
      chart.append(bar);
    }
    if ([0, Math.floor(days.length / 2), days.length - 1].includes(i)) {
      chart.append(svg('text', { x: 55 + i * step, y: 218, 'text-anchor': i === days.length - 1 ? 'end' : 'start' }, d.date.slice(5)));
    }
  });
  return chart;
}

load();
