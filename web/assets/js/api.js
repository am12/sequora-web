// JSON API client.
export async function api(path, { method = 'GET', body } = {}) {
  const res = await fetch(path, {
    method,
    credentials: 'same-origin',
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = {};
  try { data = await res.json(); } catch { /* empty body */ }
  if (!res.ok) {
    const err = new Error(data.error || `Request failed (${res.status}).`);
    err.status = res.status;
    throw err;
  }
  return data;
}

let config;
export const getConfig = () => (config ??= api('api/config').catch((err) => { config = null; throw err; }));

export async function getMe() {
  try { return await api('api/me'); } catch (err) { if (err.status === 401) return null; throw err; }
}

export const money = (usd) => `$${Number(usd || 0).toFixed(2)}`;
