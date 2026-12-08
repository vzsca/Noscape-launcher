// Sidebar: navigation, installed bots (one link per bot), bot status button + menu, operator info.
import { $, state, on, notice, el } from "./core.js";
import { botById, botState, containerAction, selectBot, refreshAll, isInstalled } from "./data.js";
import { confirmAction } from "./dialogs.js";
import { operatorName } from "./prefs.js";

let activePage = "", activeBot = null;

function renderNav() {
  document.querySelectorAll("a.nav-item[data-link]").forEach(a => a.classList.toggle("active", a.dataset.link === activePage));
}

function renderBotList() {
  const root = $("bot-list"); root.replaceChildren();
  const installed = state.bots.filter(b => isInstalled(b.bot_id));
  for (const bot of installed) {
    const st = botState(bot.bot_id);
    const link = el("a", "bot-item" + (activePage === "bot" && activeBot === bot.bot_id ? " active" : ""));
    link.href = "/bots/" + encodeURIComponent(bot.bot_id); link.dataset.link = "bot";
    link.append(el("span", "status-dot " + st.tone), el("span", "", bot.name));
    link.title = bot.name + " · " + st.label;
    root.append(link);
  }
  if (!installed.length) root.append(el("p", "list-empty", "No bot installed yet."));
}

function renderHealthPill() {
  const h = state.health;
  $("core-dot").className = "status-dot " + (h.coreOk ? (h.dockerOk ? "" : "warn") : "bad");
  $("core-health").textContent = h.label;
}

function renderStatusControls() {
  const id = state.selectedBot, bot = id ? botById(id) : null;
  const st = bot ? botState(id) : { key: "none", label: "Bot off", tone: "idle" };
  const name = bot ? bot.name : "No bot installed";
  $("bot-status-label").textContent = st.label; $("bot-status-name").textContent = name;
  $("bot-dot").className = "status-dot " + st.tone; $("popover-dot").className = "status-dot " + st.tone;
  $("popover-state-label").textContent = st.label; $("popover-bot-name").textContent = name;
  const toggle = $("bot-toggle"), canAct = !!bot && !state.busy && st.key !== "starting" && st.label !== "Container missing";
  toggle.textContent = st.key === "on" ? "Turn off" : st.key === "waiting" || st.key === "starting" ? "Please wait…" : "Turn on";
  toggle.disabled = !canAct; toggle.className = st.key === "on" ? "secondary-button wide" : "primary wide";
  $("bot-restart").disabled = !canAct || st.key !== "on";
  const list = $("popover-bots"); list.replaceChildren();
  for (const b of state.bots.filter(x => isInstalled(x.bot_id))) {
    const item = el("button", "popover-item" + (b.bot_id === id ? " active" : "")); item.type = "button";
    item.setAttribute("role", "menuitemradio"); item.setAttribute("aria-checked", String(b.bot_id === id));
    item.append(el("span", "", b.name), el("span", "popover-check", botState(b.bot_id).key === "on" ? "● on" : b.bot_id === id ? "✓" : ""));
    item.addEventListener("click", () => { closePopovers(); selectBot(b.bot_id); });
    list.append(item);
  }
  if (!list.children.length) list.append(el("p", "popover-empty", "Install a bot to control it here."));
}

function closePopovers() {
  for (const id of ["bot-popover", "account-popover"]) $(id).classList.add("hidden");
  $("bot-button").setAttribute("aria-expanded", "false"); $("account-menu").setAttribute("aria-expanded", "false");
}
function togglePopover(id, button) {
  const open = $(id).classList.contains("hidden"); closePopovers();
  if (open) { $(id).classList.remove("hidden"); button.setAttribute("aria-expanded", "true"); }
}

async function toggleSelected() {
  const id = state.selectedBot, bot = botById(id), st = botState(id);
  if (!bot) return;
  if (st.key === "on") {
    if (!await confirmAction({ title: "Turn off " + bot.name, message: "The container will be stopped. Its data volumes are kept.", confirmLabel: "Turn off" })) return;
    await containerAction(id, "stop");
  } else await containerAction(id, "start");
}
async function restartSelected() {
  const id = state.selectedBot, bot = botById(id);
  if (bot && await confirmAction({ title: "Restart " + bot.name, message: "The container will be restarted.", confirmLabel: "Restart" })) await containerAction(id, "restart");
}

export function initSidebar() {
  on("route", ({ page, params }) => { activePage = page; activeBot = page === "bot" ? params.id : null; renderNav(); renderBotList(); });
  on("health-updated", renderHealthPill);
  on("bots-updated", () => { renderBotList(); renderStatusControls(); });
  const renderOperator = () => {
    const name = operatorName();
    $("account-name").textContent = name; $("account-avatar").textContent = name.slice(0, 1).toUpperCase();
    $("popover-account-name").textContent = name; $("account-status").textContent = location.host || "127.0.0.1";
  };
  on("prefs-updated", renderOperator); renderOperator();
  document.querySelectorAll("#account-popover a").forEach(a => a.addEventListener("click", closePopovers));

  $("bot-button").addEventListener("click", e => { e.stopPropagation(); togglePopover("bot-popover", $("bot-button")); });
  $("account-menu").addEventListener("click", e => { e.stopPropagation(); togglePopover("account-popover", $("account-menu")); });
  document.querySelectorAll(".popover").forEach(p => p.addEventListener("click", e => e.stopPropagation()));
  document.addEventListener("click", closePopovers);
  document.addEventListener("keydown", e => { if (e.key === "Escape") closePopovers(); });
  $("bot-toggle").addEventListener("click", () => { closePopovers(); toggleSelected().catch(e => notice(e.message)); });
  $("bot-restart").addEventListener("click", () => { closePopovers(); restartSelected().catch(e => notice(e.message)); });
  $("popover-open").addEventListener("click", closePopovers);
  $("refresh-bots").addEventListener("click", () => refreshAll().catch(e => notice(e.message)));
  $("collapse-sidebar").addEventListener("click", () => { $("sidebar").classList.add("collapsed"); $("open-sidebar").classList.remove("hidden"); });
  $("open-sidebar").addEventListener("click", () => { $("sidebar").classList.remove("collapsed"); $("open-sidebar").classList.add("hidden"); });
  renderNav(); renderBotList(); renderHealthPill(); renderStatusControls();
}
