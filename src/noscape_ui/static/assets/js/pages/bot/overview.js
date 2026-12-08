// Overview: current deployment and what the manifest declares.
import { state, el, shortDate, shortDigest } from "../../core.js";
import { installBot } from "../../install.js";

function table(rows) {
  const t = el("dl", "facts");
  for (const [k, v] of rows) { t.append(el("dt", "", k)); const dd = el("dd"); if (v instanceof Node) dd.append(v); else dd.textContent = v; t.append(dd); }
  return t;
}
const tags = items => { const box = el("div", "tag-list"); items.forEach(i => box.append(el("span", "tag", i))); if (!items.length) box.append(el("span", "muted", "None")); return box; };

export function mount(panel, { botId, bot }) {
  if (!bot) { panel.append(el("p", "muted", "This bot is not in the catalogue.")); return; }
  const dep = state.deployments[botId];
  const left = el("section", "panel-card"); left.append(el("h2", "panel-title", "Deployment"));
  if (dep) {
    left.append(table([["Version", dep.version], ["Status", dep.status], ["Container", dep.container_name], ["Image", dep.image], ["Digest", shortDigest(dep.image_digest)], ["Deployed", shortDate(dep.deployed_at)], ["Volumes", tags(dep.volume_names)]]));
  } else {
    left.append(el("p", "muted", "This bot is not installed yet."));
    if (bot.installable === false) {
      left.append(el("p", "muted", bot.availability_note || "This bot release is not available yet."));
      const pending = el("button", "secondary-button", "Release pending"); pending.type = "button"; pending.disabled = true; left.append(pending);
    } else {
      const b = el("button", "primary", "Install " + bot.name); b.type = "button"; b.addEventListener("click", () => installBot(botId)); left.append(b);
    }
  }
  const right = el("section", "panel-card"); right.append(el("h2", "panel-title", "Manifest"));
  right.append(table([
    ["Catalogue version", bot.version], ["Image", bot.image], ["Release source", bot.release_repository || "None"],
    ["Settings", tags(bot.environment.map(e => e.name + (e.required ? "" : " (optional)") + (e.secret ? " 🔒" : "")))],
    ["Volumes", tags(bot.volumes.map(v => v.name + " → " + v.target + (v.read_only ? " (ro)" : "")))],
    ["Health check", bot.healthcheck ? "Docker HEALTHCHECK, up to " + bot.healthcheck.startup_timeout_seconds + " s" : "Running state only"],
  ]));
  panel.append(left, right);
}
