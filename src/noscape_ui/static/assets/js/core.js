// Shared state, DOM helpers, API client and a tiny event bus.
export const $ = id => document.getElementById(id);

export const state = {
  bots: [],            // manifests: GET /api/v1/bots
  deployments: {},     // bot_id -> current deployment snapshot, or null when not installed
  containers: [],      // managed containers: GET /api/v1/containers
  health: { coreOk: false, docker: "unknown", version: "", label: "…" },
  selectedBot: null, busy: false, healthTimer: null,
};

const listeners = new Map();
export function on(event, handler) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(handler);
  return () => listeners.get(event)?.delete(handler);
}
export function emit(event, detail) {
  for (const handler of [...(listeners.get(event) || [])]) {
    try { handler(detail); } catch (error) { console.error(error); }
  }
}

let noticeTimer = null;
export function notice(message, visible = true) {
  const el = $("notice");
  el.textContent = message; el.classList.toggle("hidden", !visible);
  clearTimeout(noticeTimer);
  if (visible) noticeTimer = setTimeout(() => el.classList.add("hidden"), 9000);
}
export function setTitle(text) { $("view-title").textContent = text; }

export function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function shortDate(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? String(iso) : d.toLocaleString();
}
export function shortDigest(digest) { return digest ? String(digest).replace(/^sha256:/, "").slice(0, 12) : "—"; }

// FastAPI errors carry { detail: string | [{ msg, loc }] }.
export async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  let response;
  try { response = await fetch(path, { ...options, headers }); }
  catch { throw Error("Cannot reach the Noscape Core."); }
  if (!response.ok) {
    let detail = response.statusText || "Request failed";
    try {
      const data = await response.json();
      if (typeof data.detail === "string") detail = data.detail;
      else if (Array.isArray(data.detail)) detail = data.detail.map(d => d.msg).join("; ");
    } catch {}
    const error = Error(detail); error.status = response.status; throw error;
  }
  return response;
}
export async function getJson(path) { return (await api(path)).json(); }
export async function postJson(path, body) {
  const response = await api(path, { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) });
  return response.json().catch(() => ({}));
}
