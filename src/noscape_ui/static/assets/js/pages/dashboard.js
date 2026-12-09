// /dashboard: counters, one row per installed bot, latest deployment events across bots.
import { $, el, state, on, getJson, shortDate } from "../core.js";
import { refreshAll, isInstalled, botState, containerOf } from "../data.js";

const offs = [];
let alive = false, mountId = 0;

function tile(label, value) {
  const t = el("article", "health-tile"); t.append(el("span", "tile-label", label), el("strong", "", value)); return t;
}
function render() {
  const installed = state.bots.filter(b => isInstalled(b.bot_id));
  const running = installed.filter(b => botState(b.bot_id).key === "on").length;
  $("dash-tiles").replaceChildren(
    tile("CORE", state.health.coreOk ? "Online" : "Offline"),
    tile("DOCKER", state.health.coreOk ? (state.health.dockerOk ? "Available" : "Unavailable") : "Unknown"),
    tile("BOTS RUNNING", running + " / " + installed.length),
    tile("CONTAINERS", String(state.containers.length)),
  );
  const list = $("dash-bots"); list.replaceChildren();
  if (!installed.length) {
    const a = el("a", "dash-row"); a.href = "/catalogue"; a.dataset.link = "catalogue";
    a.append(el("span"), el("div", "", "No bot installed yet. Add one from the catalogue."), el("span"), el("span", "dash-state", "Add a bot →"));
    list.append(a);
  }
  for (const bot of installed) {
    const st = botState(bot.bot_id), d = state.deployments[bot.bot_id], c = containerOf(bot.bot_id);
    const a = el("a", "dash-row"); a.href = "/bots/" + encodeURIComponent(bot.bot_id); a.dataset.link = "bot";
    const info = el("div"); info.append(el("strong", "", bot.name), el("small", "", (c ? c.name : "no container") + " · " + bot.bot_id));
    a.append(el("span", "status-dot " + st.tone), info, el("span", "dash-state", "v" + (d.version || "?")), el("span", "dash-state", st.label));
    list.append(a);
  }
}
async function loadActivity(ticket) {
  const box = $("dash-activity");
  const installed = state.bots.filter(b => isInstalled(b.bot_id));
  if (!installed.length) { box.replaceChildren(el("p", "muted", "No activity yet.")); return; }
  const lists = await Promise.all(installed.map(b =>
    getJson("/api/v1/bots/" + encodeURIComponent(b.bot_id) + "/history?limit=5")
      .then(rows => rows.map(r => ({ ...r, bot: b.name }))).catch(() => [])));
  if (!alive || ticket !== mountId) return;
  const rows = lists.flat().sort((a, b) => String(b.recorded_at).localeCompare(String(a.recorded_at))).slice(0, 8);
  if (!rows.length) { box.replaceChildren(el("p", "muted", "No deployment history yet.")); return; }
  const table = el("table", "history-table"), head = el("tr");
  ["When", "Bot", "Action", "Version", "Status"].forEach(h => head.append(el("th", "", h)));
  const thead = el("thead"); thead.append(head); table.append(thead);
  const body = el("tbody");
  for (const r of rows) {
    const tr = el("tr"); [shortDate(r.recorded_at), r.bot, r.action, r.version, r.status].forEach(v => tr.append(el("td", "", v))); body.append(tr);
  }
  table.append(body); const wrap = el("div", "table-wrap"); wrap.append(table); box.replaceChildren(wrap);
}
export async function mount() {
  alive = true;
  const ticket = ++mountId;
  offs.push(on("health-updated", render), on("bots-updated", render));
  render();
  await refreshAll().catch(() => {});
  // Navigation can unmount this page while the initial API refresh is pending.
  // Never render into the next route's DOM after that asynchronous boundary.
  if (!alive || ticket !== mountId) return;
  render();
  await loadActivity(ticket);
}
export function unmount() {
  alive = false;
  mountId += 1;
  while (offs.length) offs.pop()();
}
