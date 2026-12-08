// Bots, deployments, containers and Core health.
import { state, emit, getJson, api, on } from "./core.js";
import { getPrefs } from "./prefs.js";

export const botById = id => state.bots.find(b => b.bot_id === id) || null;
export const isInstalled = id => !!state.deployments[id];

// Docker lists short IDs, deployments store the container ID: compare by prefix.
export function containerOf(botId) {
  const d = state.deployments[botId];
  if (!d) return null;
  return state.containers.find(c => d.container_id.startsWith(c.id) || c.id.startsWith(d.container_id)) || null;
}

export function botState(botId) {
  if (!isInstalled(botId)) return { key: "none", label: "Not installed", tone: "idle" };
  if (state.busy) return { key: "waiting", label: "Waiting", tone: "warn" };
  const c = containerOf(botId);
  const s = c ? String(c.state).toLowerCase() : "missing";
  if (s === "running") return { key: "on", label: "Bot on", tone: "" };
  if (s === "restarting" || s === "created" || s === "paused") return { key: "starting", label: "Starting", tone: "warn" };
  if (s === "dead") return { key: "error", label: "Error", tone: "bad" };
  return { key: "off", label: c ? "Bot off" : "Container missing", tone: c ? "idle" : "bad" };
}

export async function loadBots() {
  state.bots = await getJson("/api/v1/bots");
  const entries = await Promise.all(state.bots.map(async bot => {
    try { return [bot.bot_id, await getJson("/api/v1/bots/" + encodeURIComponent(bot.bot_id) + "/deployment")]; }
    catch (error) { if (error.status === 404) return [bot.bot_id, null]; throw error; }
  }));
  state.deployments = Object.fromEntries(entries);
  const installed = state.bots.filter(b => state.deployments[b.bot_id]);
  if (!installed.some(b => b.bot_id === state.selectedBot)) {
    let saved = null; try { saved = localStorage.getItem("noscape.bot"); } catch {}
    state.selectedBot = (installed.find(b => b.bot_id === saved) || installed[0] || {}).bot_id || null;
  }
  emit("bots-updated");
}

export async function loadContainers() {
  state.containers = await getJson("/api/v1/containers");
  emit("containers-updated"); emit("bots-updated");
}

export async function loadHealth() {
  try {
    const h = await getJson("/api/v1/health");
    const dockerOk = h.docker === "available";
    state.health = { coreOk: true, docker: h.docker, version: h.version, label: dockerOk ? "Healthy" : "Degraded", dockerOk };
  } catch {
    state.health = { coreOk: false, docker: "unknown", version: "", label: "Offline", dockerOk: false };
  }
  emit("health-updated");
}

export async function refreshAll() {
  await Promise.allSettled([loadHealth(), loadBots().then(loadContainers)]);
}

export function selectBot(id) {
  state.selectedBot = id;
  try { localStorage.setItem("noscape.bot", id); } catch {}
  emit("bots-updated");
}

// Start / stop / restart the container of a bot, then refresh.
export async function containerAction(botId, action) {
  const c = containerOf(botId);
  if (!c) throw Error("This bot has no container.");
  state.busy = true; emit("bots-updated");
  try { await api("/api/v1/containers/" + encodeURIComponent(c.id) + "/" + action, { method: "POST" }); }
  finally { state.busy = false; await loadContainers().catch(() => {}); }
}

export function startPolling() { stopPolling(); state.healthTimer = setInterval(() => refreshAll().catch(() => {}), getPrefs().refreshSeconds * 1000); }
on("prefs-updated", () => { if (state.healthTimer) startPolling(); });
export function stopPolling() { if (state.healthTimer) { clearInterval(state.healthTimer); state.healthTimer = null; } }
