// History: append-only deployment history (GET /api/v1/bots/<id>/history).
import { el, getJson, shortDate, shortDigest } from "../../core.js";

export async function mount(panel, { botId }) {
  panel.append(el("p", "muted", "Loading history…"));
  try {
    const entries = await getJson("/api/v1/bots/" + encodeURIComponent(botId) + "/history?limit=50");
    panel.replaceChildren();
    if (!entries.length) { panel.append(el("p", "muted", "No deployment history yet.")); return; }
    const table = el("table", "history-table");
    const head = el("tr"); ["When", "Action", "Version", "Digest", "Status"].forEach(h => head.append(el("th", "", h)));
    const thead = el("thead"); thead.append(head); table.append(thead);
    const body = el("tbody");
    for (const e of entries) {
      const row = el("tr");
      [shortDate(e.recorded_at), e.action, e.version, shortDigest(e.image_digest), e.status].forEach(v => row.append(el("td", "", v)));
      body.append(row);
    }
    table.append(body); const wrap = el("div", "table-wrap"); wrap.append(table); panel.append(wrap);
  } catch (error) { panel.replaceChildren(el("p", "muted", "Could not load history: " + error.message)); }
}
