// Releases: published GitHub Releases for this bot, update and rollback.
import { state, el, notice, getJson, postJson, shortDate } from "../../core.js";
import { confirmAction, askEnvironment } from "../../dialogs.js";
import { refreshAll } from "../../data.js";

let ctx = null, includePre = false, panelRef = null, token = 0;

async function update(release) {
  const bot = ctx.bot;
  const env = bot.environment.length ? await askEnvironment({
    title: "Update " + bot.name + " to " + release.version,
    description: "Existing settings are reused from the running container. Fill a value only to set or override it; required settings that are new in this version must be provided.",
    fields: bot.environment, submitLabel: "Review update", requireRequired: false,
  }) : {};
  if (env === null) return;
  if (!await confirmAction({ title: "Update to " + release.version, message: "The current container is stopped and kept for rollback; the new one reuses the same data volumes. If it fails to start, the previous container is restarted.", confirmLabel: "Update" })) return;
  state.busy = true;
  try {
    notice("Updating " + bot.name + "… pulling the image can take a minute.");
    await postJson("/api/v1/bots/" + encodeURIComponent(ctx.botId) + "/update", { version: release.version, environment: env });
    notice(bot.name + " updated to " + release.version + ".");
  } catch (error) { notice("Update failed: " + error.message); }
  finally { state.busy = false; await refreshAll(); await draw(); }
}

async function rollback() {
  if (!await confirmAction({ title: "Roll back " + ctx.bot.name, message: "The most recent retained container is restarted and the current one is stopped. Rollback restores the previous image, not a backup of your data.", confirmLabel: "Roll back", danger: true })) return;
  state.busy = true;
  try { await postJson("/api/v1/bots/" + encodeURIComponent(ctx.botId) + "/rollback"); notice("Rolled back."); }
  catch (error) { notice("Rollback failed: " + error.message); }
  finally { state.busy = false; await refreshAll(); await draw(); }
}

async function draw() {
  const mine = ++token, panel = panelRef;
  panel.replaceChildren();
  const bar = el("div", "toolbar");
  const label = el("label", "check"); const box = el("input"); box.type = "checkbox"; box.checked = includePre;
  box.addEventListener("change", () => { includePre = box.checked; draw(); });
  label.append(box, " Show pre-releases");
  const rb = el("button", "danger-button", "Roll back"); rb.type = "button"; rb.disabled = !state.deployments[ctx.botId] || state.busy; rb.addEventListener("click", () => rollback());
  bar.append(label, rb); panel.append(bar);
  const list = el("div", "release-list"); panel.append(list); list.append(el("p", "muted", "Loading releases…"));
  try {
    const releases = await getJson("/api/v1/bots/" + encodeURIComponent(ctx.botId) + "/releases?include_prereleases=" + includePre);
    if (mine !== token) return;
    list.replaceChildren();
    if (!releases.length) list.append(el("p", "muted", "No published releases found."));
    const installed = !!state.deployments[ctx.botId];
    for (const r of releases) {
      const row = el("article", "release-row" + (r.current ? " current" : ""));
      const info = el("div", "release-info");
      const title = el("strong", "", r.name && r.name !== r.tag ? r.name + " · " + r.version : r.version);
      info.append(title, el("span", "", shortDate(r.published_at) + (r.prerelease ? " · pre-release" : "")));
      row.append(info);
      if (r.current) row.append(el("span", "tag", "Current"));
      else {
        const b = el("button", "secondary-button", "Update"); b.type = "button";
        b.disabled = !installed || state.busy || r.prerelease; b.title = r.prerelease ? "Only stable releases can be installed" : installed ? "" : "Install the bot first";
        b.addEventListener("click", () => update(r)); row.append(b);
      }
      if (r.html_url) { const a = el("a", "link", "Notes ↗"); a.href = r.html_url; a.target = "_blank"; a.rel = "noopener noreferrer"; row.append(a); }
      list.append(row);
    }
  } catch (error) {
    if (mine !== token) return;
    list.replaceChildren(el("p", "muted", error.status === 409 ? "This bot has no release source configured." : "Could not load releases: " + error.message));
  }
}

export function mount(panel, context) { ctx = context; panelRef = panel; return draw(); }
export function unmount() { token++; }
