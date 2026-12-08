// Containers: every container carrying io.noscape.managed=true (GET /api/v1/containers).
import { $, state, on, el, notice, api } from "../core.js";
import { loadContainers } from "../data.js";
import { confirmAction } from "../dialogs.js";

let off = null;
const tone = s => (s === "running" ? "" : s === "restarting" || s === "created" || s === "paused" ? "warn" : s === "dead" ? "bad" : "idle");

async function act(container, action) {
  if (action !== "start" && !await confirmAction({ title: action[0].toUpperCase() + action.slice(1) + " " + container.name, message: "This acts on the Docker container directly.", confirmLabel: action[0].toUpperCase() + action.slice(1) })) return;
  try { await api("/api/v1/containers/" + encodeURIComponent(container.id) + "/" + action, { method: "POST" }); }
  catch (error) { notice(error.message); }
  await loadContainers().catch(() => {});
}

function render() {
  const root = $("containers-list"); if (!root) return;
  root.replaceChildren();
  if (!state.containers.length) {
    const box = el("div", "empty-state"); box.append(el("div", "empty-icon", "▣"), el("h2", "", "No managed containers"), el("p", "", "Containers created by Noscape (label io.noscape.managed=true) appear here."));
    root.append(box); return;
  }
  for (const c of state.containers) {
    const row = el("article", "container-row");
    const info = el("div", "container-info"); info.append(el("strong", "", c.name), el("span", "", c.image));
    const st = el("div", "container-state"); st.append(el("span", "status-dot " + tone(c.state)), el("span", "", c.status));
    const actions = el("div", "container-actions");
    const running = c.state === "running";
    for (const [label, action, enabled] of [["Start", "start", !running], ["Stop", "stop", running], ["Restart", "restart", running]]) {
      const b = el("button", "secondary-button", label); b.type = "button"; b.disabled = !enabled; b.addEventListener("click", () => act(c, action)); actions.append(b);
    }
    const bot = c.name; // name only; logs live on the bot page
    row.append(info, st, actions); root.append(row);
  }
}

export async function mount() {
  off = on("containers-updated", render);
  $("refresh-containers").addEventListener("click", () => loadContainers().catch(e => notice(e.message)));
  render();
  loadContainers().catch(e => notice(e.message));
}
export function unmount() { off?.(); off = null; }
