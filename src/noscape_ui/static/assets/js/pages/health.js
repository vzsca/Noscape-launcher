// /health: Core, version, Docker, containers and bots.
import { $, state, on } from "../core.js";
import { refreshAll, isInstalled } from "../data.js";

const offs = [];
function render() {
  const set = (id, v) => { const e = $(id); if (e) e.textContent = v; };
  const h = state.health;
  set("h-core", h.coreOk ? "Online" : "Offline");
  set("h-version", h.version ? "v" + h.version : "—");
  set("h-docker", h.coreOk ? (h.docker === "available" ? "Available" : "Unavailable") : "Unknown");
  const running = state.containers.filter(c => c.state === "running").length;
  set("h-containers", state.containers.length ? running + " running / " + state.containers.length : "None");
  const installed = state.bots.filter(b => isInstalled(b.bot_id)).length;
  set("h-bots", installed + " installed / " + state.bots.length + " in catalogue");
}
export async function mount() {
  offs.push(on("health-updated", render), on("bots-updated", render));
  render(); refreshAll().catch(() => {});
}
export function unmount() { while (offs.length) offs.pop()(); }
