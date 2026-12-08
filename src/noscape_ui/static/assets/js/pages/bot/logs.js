// Logs: recent container output, with optional auto-refresh.
import { state, el, getJson } from "../../core.js";
import { containerOf } from "../../data.js";

let timer = null, tail = 200, pre = null, botRef = null, status = null, token = 0;

async function refresh() {
  const mine = ++token, container = containerOf(botRef);
  if (!container) { pre.textContent = state.deployments[botRef] ? "The container is missing." : "Install the bot to see its logs."; return; }
  try {
    const data = await getJson("/api/v1/containers/" + encodeURIComponent(container.id) + "/logs?tail=" + tail);
    if (mine !== token) return;
    const atBottom = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 24;
    pre.textContent = data.lines.length ? data.lines.join("\n") : "No output yet.";
    if (atBottom) pre.scrollTop = pre.scrollHeight;
    status.textContent = "Updated " + new Date().toLocaleTimeString();
  } catch (error) { status.textContent = "Could not read logs: " + error.message; }
}
const setAuto = on_ => { clearInterval(timer); timer = on_ ? setInterval(refresh, 5000) : null; };

export function mount(panel, { botId }) {
  botRef = botId;
  const bar = el("div", "toolbar");
  const select = el("select", "select"); [100, 200, 500, 1000].forEach(n => { const o = el("option", "", "Last " + n + " lines"); o.value = n; if (n === tail) o.selected = true; select.append(o); });
  select.addEventListener("change", () => { tail = Number(select.value); refresh(); });
  const label = el("label", "check"); const box = el("input"); box.type = "checkbox"; box.addEventListener("change", () => setAuto(box.checked)); label.append(box, " Auto-refresh");
  const btn = el("button", "secondary-button", "Refresh"); btn.type = "button"; btn.addEventListener("click", refresh);
  status = el("span", "muted small"); bar.append(select, label, btn, status);
  pre = el("pre", "log-view"); pre.tabIndex = 0; pre.setAttribute("aria-label", "Container logs");
  panel.append(bar, pre);
  return refresh();
}
export function unmount() { setAuto(false); token++; }
