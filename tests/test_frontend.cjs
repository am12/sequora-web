// Run with Node --experimental-vm-modules and jsdom available on NODE_PATH.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const source = path.resolve(__dirname, '../web/assets/js');
const flush = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };

function harness(handler) {
  const dom = new JSDOM('<main id="root" data-admin></main>', { url: 'https://test.example/admin', runScripts: 'outside-only' });
  const requests = [];
  dom.window.fetch = async (url, options = {}) => {
    requests.push({ url, ...options });
    const result = await handler(url, options);
    return { ok: (result.status || 200) < 400, status: result.status || 200, json: async () => result.data };
  };
  const cache = new Map();
  async function moduleFor(filename) {
    if (cache.has(filename)) return cache.get(filename);
    const module = new vm.SourceTextModule(await fs.readFile(filename, 'utf8'), { context: dom.getInternalVMContext(), identifier: filename });
    cache.set(filename, module);
    await module.link((specifier, parent) => moduleFor(path.resolve(path.dirname(parent.identifier), specifier.split('?')[0])));
    return module;
  }
  return { window: dom.window, document: dom.window.document, requests, close: () => dom.window.close(),
    async load(name) { const module = await moduleFor(path.join(source, name)); await module.evaluate(); return module.namespace; } };
}

async function signInLifecycle() {
  let signedIn = false;
  const env = harness((url) => {
    if (url === 'api/config') return { data: { turnstile_site_key: 'public-key', turnstile_action: 'signin' } };
    if (url === 'api/auth/start') return { data: { ok: true } };
    if (url === 'api/auth/verify') return { data: { ok: true, me: { email: 'admin@example.org' } } };
    throw Error(url);
  });
  try {
    const { mountSignIn } = await env.load('signin.js');
    const root = env.document.querySelector('#root');
    mountSignIn(root, { onSignedIn: () => { signedIn = true; } });
    await flush();
    const widgets = [];
    const removed = [];
    env.window.turnstile = {
      ready: () => { throw new Error('Cloudflare rejects ready() with async scripts'); },
      render: (_, options) => { widgets.push(options); return widgets.length; },
      remove: (id) => removed.push(id), reset: () => {},
    };
    let submit = root.querySelector('[type=submit]');
    assert.equal(submit.disabled, true, 'Must wait for a token before sending a code');
    root.querySelector('[name=email]').value = 'admin@example.org';
    root.querySelector('form').dispatchEvent(new env.window.Event('submit', { cancelable: true }));
    await flush();
    assert.equal(env.requests.filter((r) => r.url === 'api/auth/start').length, 0);
    env.document.querySelector('script').onload();
    await flush();
    widgets[0].callback('first-token');
    assert.equal(submit.disabled, false);
    root.querySelector('form').dispatchEvent(new env.window.Event('submit', { cancelable: true }));
    await flush();
    assert.equal(JSON.parse(env.requests.find((r) => r.url === 'api/auth/start').body).turnstile, 'first-token');
    assert.deepEqual(removed, [1]);
    [...root.querySelectorAll('button')].find((b) => b.textContent === 'Send a new code').click();
    await flush();
    assert.equal(widgets.length, 2, 'Resending must acquire a fresh challenge');
    submit = root.querySelector('[type=submit]');
    widgets[0].callback('stale-token');
    assert.equal(submit.disabled, true, 'An old widget cannot enable the new form');
    widgets[1]['error-callback']('110100');
    assert.match(root.textContent, /site configuration error \(110100\)/);
    widgets[1].callback('second-token');
    widgets[1]['expired-callback']();
    assert.equal(submit.disabled, true);
    widgets[1].callback('third-token');
    root.querySelector('form').dispatchEvent(new env.window.Event('submit', { cancelable: true }));
    await flush();
    root.querySelector('[name=code]').value = '123456';
    root.querySelector('form').dispatchEvent(new env.window.Event('submit', { cancelable: true }));
    await flush();
    assert.equal(signedIn, true);
  } finally { env.close(); }
}

async function scriptLoadRetry() {
  const env = harness(() => ({ data: { turnstile_site_key: 'public-key' } }));
  try {
    const { mountSignIn } = await env.load('signin.js');
    const root = env.document.querySelector('#root');
    mountSignIn(root, { onSignedIn() {} });
    await flush();
    env.document.querySelector('script').onerror();
    await flush();
    assert.match(root.textContent, /could not load/);
    root.querySelector('[name=email]').value = 'admin@example.org';
    [...root.querySelectorAll('button')].find((button) => button.textContent === 'Retry verification').click();
    await flush();
    assert.equal(env.document.querySelectorAll('script').length, 1, 'A failed script load must be retriable');
    assert.equal(root.querySelector('[name=email]').value, 'admin@example.org', 'Retry preserves the entered email');
  } finally { env.close(); }
}

async function unavailableScriptApi() {
  const env = harness(() => ({ data: { turnstile_site_key: 'public-key' } }));
  try {
    const { mountSignIn } = await env.load('signin.js');
    const root = env.document.querySelector('#root');
    mountSignIn(root, { onSignedIn() {} }); await flush();
    env.document.querySelector('script').onload(); await flush();
    assert.match(root.textContent, /could not load/);
    assert.equal([...root.querySelectorAll('button')].find((b) => b.textContent === 'Retry verification').hidden, false);
  } finally { env.close(); }
}

async function realCloudflareLoader() {
  // Optional integration check against a freshly downloaded Cloudflare api.js.
  // Keep the third-party script out of the repository. No challenge token is
  // forged and no iframe network requests are made by this DOM environment.
  if (!process.env.SEQUORA_TURNSTILE_SCRIPT) return;
  const env = harness(() => ({ data: { turnstile_site_key: '0x4AAAAAAGmq8BAArv7nKvQl', turnstile_action: 'signin' } }));
  try {
    const { mountSignIn } = await env.load('signin.js');
    const roots = [];
    const attach = env.window.Element.prototype.attachShadow;
    env.window.Element.prototype.attachShadow = function (options) {
      const shadow = attach.call(this, options); roots.push(shadow); return shadow;
    };
    mountSignIn(env.document.querySelector('#root'), { onSignedIn() {} }); await flush();
    const script = env.document.querySelector('script');
    script.setAttribute('async', '');
    Object.defineProperty(env.document, 'currentScript', { configurable: true, get: () => script });
    env.window.eval(await fs.readFile(process.env.SEQUORA_TURNSTILE_SCRIPT, 'utf8'));
    assert.throws(() => env.window.turnstile.ready(() => {}), /async\/defer/, 'Reproduces the previous production failure');
    script.onload(); await flush();
    const frames = [...env.document.querySelectorAll('iframe'), ...roots.flatMap((r) => [...r.querySelectorAll('iframe')])];
    assert.ok(frames.some((f) => f.src.startsWith('https://challenges.cloudflare.com/')), 'Real widget iframe rendered');
    assert.doesNotMatch(env.document.querySelector('#root').textContent, /could not load/);
  } finally { env.close(); }
}

async function deliveryErrors() {
  const env = harness(() => ({ status: 403, data: {
    error: 'This email address cannot receive sign-in codes yet. The site administrator must verify it with the email provider.',
    code: 'email_recipient_unverified',
  } }));
  try {
    const { api } = await env.load('api.js');
    await assert.rejects(api('api/auth/start', { method: 'POST', body: { email: 'a@example.org' } }), (err) => {
      assert.equal(err.status, 403);
      assert.equal(err.code, 'email_recipient_unverified');
      assert.match(err.message, /verify it with the email provider/);
      return true;
    });
    env.window.fetch = async () => ({ ok: false, status: 502, json: async () => { throw new SyntaxError('HTML gateway response'); } });
    await assert.rejects(api('api/auth/start'), /website is temporarily unavailable/);
  } finally { env.close(); }
}

function sample() {
  return {
    generated_at: 1800000000, period: { days: 30, queries: 1, querying_users: 1 },
    users_summary: { total: 55, new: 2, disabled: 0 }, runs: { total: 4, by_status: { done: 1 } },
    traffic: { started_at: 1800000000, period_views: 2, by_path: [{ path: '/', views: 2 }] },
    daily: [{ date: '2026-12-08', page_views: null, queries: 0, new_users: 0 }, { date: '2026-12-09', page_views: 2, queries: 1, new_users: 1 }],
    queries: [{ id: 'abc123', email: 'visitor@example.org', created_at: 1800000000, status: 'done', title: '<img src=x onerror=alert(1)>', question: 'What is it?', seq_type: 'protein', seq_length: 147, n_tools: 3, cost_usd: 0.2 }],
    pagination: { user_offset: 0, query_offset: 0, limit: 50 },
    today_usd: 0.2, daily_cap_usd: 100, total_usd: 0.2, total_cap_usd: 950, queue: { running: 0, slots: 3, waiting: 0 },
    users: [{ id: 1, email: 'visitor@example.org', created_at: 1800000000, last_seen_at: null, n_runs: 1, spent_usd: 0.2, held_usd: 0, limit_usd: 5 }],
  };
}

async function adminInteractions() {
  const env = harness((url) => {
    if (url.startsWith('api/admin?')) return { data: sample() };
    if (url === 'api/admin/users/1') return { data: { ok: true } };
    throw Error(url);
  });
  try {
    await env.load('admin.js'); await flush();
    const root = env.document.querySelector('#root');
    assert.match(root.textContent, /Site statistics/);
    assert.match(root.textContent, /55 accounts/);
    assert.match(root.textContent, /Not recorded/);
    assert.equal(root.querySelectorAll('svg').length, 1);
    assert.equal(root.querySelectorAll('img').length, 0, 'Query text cannot inject markup');
    assert.equal(root.querySelector('a').getAttribute('href'), 'app#/runs/abc123');
    const range = root.querySelector('select');
    range.value = '7'; range.dispatchEvent(new env.window.Event('change')); await flush();
    assert.match(env.requests.at(-1).url, /days=7/);
    root.querySelector('[aria-label="Next accounts"]').click(); await flush();
    assert.match(env.requests.at(-1).url, /user_offset=50/);
    const limit = root.querySelector('input[type=number]');
    limit.value = '-1';
    const save = [...root.querySelectorAll('button')].find((b) => b.textContent === 'Save');
    save.click(); await flush();
    assert.equal(env.requests.filter((r) => r.method === 'POST').length, 0);
    limit.value = '7.5'; save.click(); await flush();
    assert.equal(JSON.parse(env.requests.find((r) => r.method === 'POST').body).limit_usd, 7.5);
  } finally { env.close(); }
}

async function adminAccess() {
  for (const signedIn of [false, true]) {
    const env = harness((url) => {
      if (url.startsWith('api/admin')) return { status: 404, data: { error: 'Not found.' } };
      if (url === 'api/me') return signedIn ? { data: { email: 'visitor@example.org', is_admin: false } } : { status: 401, data: {} };
      if (url === 'api/config') return { data: { turnstile_site_key: null } };
      throw Error(url);
    });
    try {
      await env.load('admin.js'); await flush();
      assert.match(env.document.body.textContent, signedIn ? /Administrator access required/ : /Administrator sign-in/);
      assert.equal(env.document.querySelectorAll('table').length, 0);
    } finally { env.close(); }
  }
}

(async () => {
  for (const test of [signInLifecycle, scriptLoadRetry, unavailableScriptApi, adminInteractions, adminAccess, deliveryErrors, realCloudflareLoader]) {
    await test(); console.log(`PASS ${test.name}`);
  }
})().catch((err) => { console.error(err); process.exitCode = 1; });
