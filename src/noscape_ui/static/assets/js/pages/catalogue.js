// Catalogue: bot manifests known to the Core (GET /api/v1/bots) with an install action.
import { $, state, on, el } from "../core.js";
import { isInstalled } from "../data.js";
import { installBot } from "../install.js";

let off = null;

function render() {
  const root = $("catalogue-list"); if (!root) return;
  root.replaceChildren();
  if (!state.bots.length) {
    const box = el("div", "empty-state");
    box.append(el("div", "empty-icon", "▣"), el("h2", "", "No bots in the catalogue"),
      el("p", "", "Add a JSON manifest to the directory set by NOSCAPE_MANIFEST_DIR (default ./manifests). It appears here automatically."));
    root.append(box); return;
  }
  for (const bot of state.bots) {
    const installed = isInstalled(bot.bot_id);
    const installable = bot.installable !== false;
    const card = el("article", "bot-card");
    const head = el("div", "bot-card-head");
    head.append(el("div", "bot-card-icon", bot.name.charAt(0).toUpperCase()));
    const title = el("div", "bot-card-title"); title.append(el("strong", "", bot.name), el("span", "", "v" + bot.version + " · " + bot.bot_id));
    head.append(title);
    const meta = el("p", "bot-card-meta", [bot.environment.length + " setting" + (bot.environment.length === 1 ? "" : "s"), bot.volumes.length + " volume" + (bot.volumes.length === 1 ? "" : "s"), bot.healthcheck ? "health-checked" : ""].filter(Boolean).join(" · "));
    const actions = el("div", "bot-card-actions");
    if (installed) {
      const open = el("a", "secondary-button", "Open"); open.href = "/bots/" + bot.bot_id; open.dataset.link = "bot"; actions.append(open);
    } else if (!installable) {
      const btn = el("button", "secondary-button", "Release pending"); btn.type = "button"; btn.disabled = true;
      btn.title = bot.availability_note || "This bot release is not available yet.";
      actions.append(btn);
    } else {
      const btn = el("button", "primary", "Install"); btn.type = "button"; btn.disabled = state.busy;
      btn.addEventListener("click", () => installBot(bot.bot_id));
      actions.append(btn);
    }
    card.append(head, el("p", "bot-card-description", bot.description || "No description provided."), meta);
    if (!installable && !installed && bot.availability_note) card.append(el("p", "bot-card-meta", bot.availability_note));
    card.append(actions);
    root.append(card);
  }
}

export async function mount() { off = on("bots-updated", render); render(); }
export function unmount() { off?.(); off = null; }
