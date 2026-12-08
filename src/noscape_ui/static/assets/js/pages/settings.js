// /settings: browser-side preferences and connection info.
import { $, el, state } from "../core.js";
import { getPrefs, setPrefs, resetPrefs, LANDINGS, REFRESH_CHOICES } from "../prefs.js";

const LABELS = { "/dashboard": "Dashboard", "/catalogue": "Add a bot", "/containers": "Containers", "/health": "Noscape Health" };

function fill() {
  const p = getPrefs();
  $("set-operator").value = p.operator;
  $("set-landing").replaceChildren(...LANDINGS.map(v => { const o = el("option", "", LABELS[v]); o.value = v; o.selected = v === p.landing; return o; }));
  $("set-refresh").replaceChildren(...REFRESH_CHOICES.map(v => { const o = el("option", "", v + " seconds"); o.value = String(v); o.selected = v === p.refreshSeconds; return o; }));
}
function info() {
  const rows = [["Core address", location.origin], ["Core version", state.health.version ? "v" + state.health.version : "unknown"],
    ["Authentication", "none (loopback-only API)"], ["Storage", "localStorage, key noscape.prefs"]];
  $("set-info").replaceChildren(...rows.flatMap(([k, v]) => [el("dt", "", k), el("dd", "", v)]));
}
export async function mount() {
  fill(); info();
  const saved = $("set-saved");
  $("settings-form").addEventListener("submit", e => {
    e.preventDefault();
    setPrefs({ operator: $("set-operator").value.trim(), landing: $("set-landing").value, refreshSeconds: Number($("set-refresh").value) });
    saved.textContent = "Saved.";
  });
  $("set-reset").addEventListener("click", () => { resetPrefs(); fill(); saved.textContent = "Defaults restored."; });
}
