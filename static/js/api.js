// JSON fetch helpers. Errors carry the server's {"detail"} text.

export class ApiError extends Error {
  constructor(message, status) { super(message); this.status = status; }
}

function detailText(detail) {
  if (typeof detail === 'string') return detail;
  if (Array.isArray(detail)) return detail.map(d => d.msg || JSON.stringify(d)).join('；');
  return '请求失败';
}

export async function api(path, {method = 'GET', body, form, signal} = {}) {
  const init = {method, signal, headers: {}};
  if (form) init.body = form;
  else if (body !== undefined) { init.body = JSON.stringify(body); init.headers['Content-Type'] = 'application/json'; }
  let res;
  try { res = await fetch(path, init); }
  catch (e) {
    if (e.name === 'AbortError') throw e;
    throw new ApiError('连不上本机服务', 0);
  }
  const text = await res.text();
  let data = null;
  if (text) { try { data = JSON.parse(text); } catch { data = text; } }
  if (!res.ok) {
    const msg = data && typeof data === 'object' && 'detail' in data ? detailText(data.detail)
      : res.status === 404 ? '没有找到' : `请求失败（${res.status}）`;
    throw new ApiError(msg, res.status);
  }
  return data;
}

export const get = (path, params) => api(params ? path + qs(params) : path);
export const post = (path, body) => api(path, {method: 'POST', body: body ?? {}});
export const patch = (path, body) => api(path, {method: 'PATCH', body});
export const del = path => api(path, {method: 'DELETE'});

export function qs(params) {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params || {})) {
    if (v === undefined || v === null || v === '') continue;
    p.set(k, v);
  }
  const s = p.toString();
  return s ? '?' + s : '';
}
