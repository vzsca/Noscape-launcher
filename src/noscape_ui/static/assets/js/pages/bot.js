// Bot page, one URL per bot: /bots/<id>. Tabs are separate modules in ./bot/.
import { $, state, on, el, setTitle, notice } from "../core.js";
import { botById, botState, containerAction, isInstalled, selectBot } from "../data.js";
import { confirmAction } from "../dialogs.js";
import { installBot } from "../install.js";

const TABS = ["overview", "releases", "history", "logs"];
let botId = null, tab = "overview", active = null, offs = [], ticket = 0;

function currentTab() { const h = location.hash.slice(1); return TABS.includes(h) ? h : "overview"; }

async function showTab(name) {
  const mine = ++ticket;
  if (active?.unmount) { try { active.unmount(); } catch {} }
  active = null; tab = name;
  document.querySelectorAll(".tab").forEach(t => { const on_ = t.dataset.tab === name; t.classList.toggle("active", on_); t.setAttribute("aria-selected", String(on_)); });
  const panel = $("bot-panel"); panel.replaceChildren(el("p", "muted", "Loading…"));
  const module = await import("/assets/js/pages/bot/" + name + ".js");
  if (mine !== ticket) return;
  panel.replaceChildren();
  active = module;
  await module.mount(panel, { botId, bot: botById(botId) });
}

function renderHeader() {
  const bot = botById(botId);
  if (!bot) { $("bot-name").textContent = "Unknown bot"; $("bot-sub").textContent = botId; $("bot-actions").replaceChildren(); return; }
  setTitle(bot.name);
  $("bot-name").textContent = bot.name; $("bot-description").textContent = bot.description || "";
  const st = botState(botId), dep = state.deployments[botId];
  $("bot-page-dot").className = "status-dot " + st.tone; $("bot-state").textContent = st.label;
  $("bot-sub").textContent = dep ? "v" + dep.version + " · " + dep.container_name : "Not installed · catalogue v" + bot.version;
  const actions = $("bot-actions"); actions.replaceChildren();
  if (!dep) {
    const b = el("button", "primary", "Install"); b.type = "button"; b.disabled = state.busy; b.addEventListener("click", () => installBot(botId)); actions.append(b); return;
  }
  const busy = state.busy, on_ = st.key === "on";
  const add = (label, cls, enabled, fn) => { const b = el("button", cls, label); b.type = "button"; b.disabled = !enabled || busy; b.addEventListener("click", () => fn().catch(e => notice(e.message))); actions.append(b); };
  if (!on_) add("Turn on", "primary", st.label !== "Container missing", () => containerAction(botId, "start"));
  if (on_) add("Turn off", "secondary-button", true, async () => { if (await confirmAction({ title: "Turn off " + bot.name, message: "The container will be stopped. Its data volumes are kept.", confirmLabel: "Turn off" })) await containerAction(botId, "stop"); });
  if (on_) add("Restart", "secondary-button", true, async () => { if (await confirmAction({ title: "Restart " + bot.name, message: "The container will be restarted.", confirmLabel: "Restart" })) await containerAction(botId, "restart"); });
}

async function load(id) {
  botId = id; if (isInstalled(id)) selectBot(id);
  renderHeader();
  await showTab(currentTab());
}

export async function mount(root, params) {
  document.querySelectorAll(".tab").forEach(t => t.addEventListener("click", () => { history.replaceState({}, "", location.pathname + "#" + t.dataset.tab); showTab(t.dataset.tab).catch(e => notice(e.message)); }));
  offs.push(on("bots-updated", renderHeader));
  await load(params.id);
}
// Switching between bots keeps the page mounted.
export async function update(root, params) { await load(params.id); }
export function unmount() { ticket++; if (active?.unmount) { try { active.unmount(); } catch {} } active = null; while (offs.length) offs.pop()(); }
