const state = {
  view: "overview",
  bots: [],
  containers: [],
  deployments: new Map(),
  deploymentErrors: new Map(),
  selectedBot: null,
  currentLogs: "",
  confirmAction: null,
  search: "",
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { ...(options.body ? { "Content-Type": "application/json" } : {}), ...options.headers },
  });
  const type = response.headers.get("content-type") || "";
  const payload = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    const message = payload && typeof payload === "object" ? payload.detail : payload;
    throw new Error(message || `Request failed (${response.status})`);
  }
  return payload;
}

function toast(message, kind = "success") {
  const item = document.createElement("div");
  item.className = `toast ${kind === "error" ? "error" : ""}`;
  item.textContent = message;
  $("#toast-region").append(item);
  window.setTimeout(() => item.remove(), 4800);
}

function setCoreStatus(health) {
  const online = Boolean(health);
  const healthy = health?.status === "ok";
  const dotClass = !online ? "offline" : healthy ? "online" : "";
  ["#sidebar-status-dot", "#top-status-dot"].forEach((selector) => {
    $(selector).className = `status-dot ${dotClass}`;
  });
  $("#sidebar-status").textContent = !online ? "Unavailable" : healthy ? "Operational" : "Degraded";
  $("#sidebar-version").textContent = health ? `Core v${health.version} · Docker ${health.docker}` : "API · 127.0.0.1:8765";
  $("#top-status").textContent = !online ? "Core unavailable" : healthy ? "Core connected" : "Core connected · Docker unavailable";
  $("#metric-core").textContent = !online ? "Offline" : healthy ? "Online" : "Degraded";
  $("#metric-core-foot").textContent = health ? `Version ${health.version} · Docker ${health.docker}` : "Unable to reach local Core";
}

function showView(view) {
  state.view = view;
  $$(".page").forEach((page) => page.classList.toggle("active", page.id === `page-${view}`));
  $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === view));
  const names = { overview: "Overview", bots: "Bots", containers: "Containers", activity: "Activity", "bot-detail": "Bot details" };
  $("#page-crumb").textContent = names[view] || "Overview";
  if (view === "activity") loadActivity();
  if (view === "bot-detail" && state.selectedBot) renderBotDetail(state.selectedBot);
}

function statusPill(status) {
  const normalized = String(status || "unknown").toLowerCase();
  if (normalized === "running") return '<span class="status-pill status-running">● Running</span>';
  if (normalized === "exited" || normalized === "created") return '<span class="status-pill status-stopped">● Stopped</span>';
  return `<span class="status-pill status-neutral">${esc(normalized)}</span>`;
}

function containerRow(container) {
  return `<div class="container-row">
    <div class="service-icon">▣</div>
    <div class="service-info"><strong>${esc(container.name)}</strong><small>${esc(container.image)}</small></div>
    <span class="service-status"><span class="state-dot ${container.state === "running" ? "running" : ""}"></span>${esc(container.state)}</span>
  </div>`;
}

function miniBotRow(bot) {
  const installed = state.deployments.has(bot.bot_id);
  const unavailable = state.deploymentErrors.has(bot.bot_id);
  const label = installed ? "Installed" : unavailable ? "Unknown" : "Available";
  return `<div class="mini-bot-row"><div class="service-icon">◈</div><div class="service-info"><strong>${esc(bot.name)}</strong><small>v${esc(bot.version)} · ${esc(bot.bot_id)}</small></div><span class="status-pill ${installed ? "status-installed" : "status-neutral"}">${label}</span></div>`;
}

async function refreshAll({ quiet = false } = {}) {
  const button = $("#refresh-button");
  let coreReachable = false;
  button.classList.add("loading");
  try {
    const health = await api("/api/v1/health");
    coreReachable = true;
    setCoreStatus(health);
    const [botsResult, containersResult] = await Promise.allSettled([
      api("/api/v1/bots"),
      api("/api/v1/containers"),
    ]);
    if (botsResult.status === "rejected") throw botsResult.reason;
    state.bots = botsResult.value;
    state.containers = containersResult.status === "fulfilled" ? containersResult.value : [];
    const deployments = await Promise.all(state.bots.map(async (bot) => {
      try {
        return [bot.bot_id, await api(`/api/v1/bots/${encodeURIComponent(bot.bot_id)}/deployment`), null];
      } catch (error) {
        if (String(error.message).toLowerCase().includes("no deployment")) return [bot.bot_id, null, null];
        return [bot.bot_id, null, error.message];
      }
    }));
    state.deployments = new Map(deployments.filter(([, value]) => value).map(([botId, value]) => [botId, value]));
    state.deploymentErrors = new Map(deployments.filter(([, , error]) => error).map(([botId, , error]) => [botId, error]));
    renderOverview();
    renderBots();
    renderContainers();
    if (state.view === "bot-detail" && state.selectedBot) renderBotDetail(state.selectedBot);
    if (!quiet) toast("Launcher data refreshed.");
  } catch (error) {
    if (!coreReachable) {
      setCoreStatus(null);
      $("#overview-containers").innerHTML = '<div class="empty-state">Core unavailable. Start Noscape Core and refresh.</div>';
      $("#overview-bots").innerHTML = '<div class="empty-state">Catalogue unavailable.</div>';
    }
    if (!quiet) toast(error.message, "error");
  } finally {
    button.classList.remove("loading");
  }
}

function renderOverview() {
  const running = state.containers.filter((container) => container.state === "running").length;
  $("#metric-bots").textContent = state.bots.length;
  $("#metric-containers").textContent = state.containers.length;
  $("#metric-running-foot").textContent = `${running} running`;
  $("#metric-installed").textContent = state.deployments.size;
  $("#bot-nav-count").textContent = state.bots.length;
  $("#container-nav-count").textContent = state.containers.length;
  $("#overview-containers").innerHTML = state.containers.length
    ? state.containers.slice(0, 5).map(containerRow).join("")
    : '<div class="empty-state">No Noscape-managed containers found.</div>';
  $("#overview-bots").innerHTML = state.bots.length
    ? state.bots.slice(0, 5).map(miniBotRow).join("")
    : '<div class="empty-state">No manifests found. Add bot JSON manifests to the Core catalogue directory.</div>';
}

function renderBots() {
  const query = state.search.toLowerCase();
  const bots = state.bots.filter((bot) => `${bot.name} ${bot.bot_id} ${bot.description || ""}`.toLowerCase().includes(query));
  $("#bots-count").textContent = `${bots.length} BOTS`;
  $("#bots-grid").innerHTML = bots.length ? bots.map((bot) => {
    const deployment = state.deployments.get(bot.bot_id);
    const icon = bot.bot_id === "v-bot" ? "VB" : bot.bot_id === "exe" ? ".EX" : bot.bot_id.slice(0, 2).toUpperCase();
    return `<article class="bot-card">
      <div class="bot-card-top"><div class="bot-card-title"><div class="service-icon">${esc(icon)}</div><div><h3>${esc(bot.name)}</h3><span class="eyebrow">${esc(bot.bot_id)}</span></div></div>${deployment ? statusPill(deployment.status) : state.deploymentErrors.has(bot.bot_id) ? '<span class="status-pill status-neutral">Status unavailable</span>' : bot.installable ? '<span class="status-pill status-neutral">Available</span>' : '<span class="status-pill status-stopped">Release pending</span>'}</div>
      <p>${esc(bot.description || "No description provided.")}</p>
      ${state.deploymentErrors.has(bot.bot_id) ? '<p class="field-help">Could not verify installation: ' + esc(state.deploymentErrors.get(bot.bot_id)) + '</p>' : ''}
      <div class="bot-meta"><span>VERSION ${esc(bot.version)}</span><span>·</span><span>${bot.environment.length} CONFIG VALUES</span><span>·</span><span>${bot.volumes.length} VOLUMES</span></div>
      <div class="bot-card-actions"><button class="button button-secondary" data-detail="${esc(bot.bot_id)}">Details</button>${deployment ? '<button class="button button-primary" data-detail="' + esc(bot.bot_id) + '">Manage</button>' : state.deploymentErrors.has(bot.bot_id) ? '<button class="button button-secondary" data-refresh-status="true">Retry status</button>' : bot.installable ? '<button class="button button-primary" data-install="' + esc(bot.bot_id) + '">Install</button>' : '<button class="button button-secondary" disabled title="' + esc(bot.availability_note || "Release not published") + '">Release pending</button>'}</div>
    </article>`;
  }).join("") : '<div class="empty-state">No bots match this filter.</div>';
}

function renderContainers() {
  $("#containers-count").textContent = `${state.containers.length} CONTAINERS`;
  $("#containers-list").innerHTML = state.containers.length ? state.containers.map((container) => {
    const isRunning = container.state === "running";
    return `<article class="container-card"><div class="service-icon">▣</div><div class="container-main"><strong>${esc(container.name)}</strong><small>${esc(container.image)} · ${esc(container.id)}</small></div>${statusPill(container.state)}<div class="container-actions"><button class="mini-button" data-logs="${esc(container.id)}" data-name="${esc(container.name)}">Logs</button><button class="mini-button" data-container-action="${isRunning ? "restart" : "start"}" data-id="${esc(container.id)}">${isRunning ? "Restart" : "Start"}</button>${isRunning ? `<button class="mini-button" data-container-action="stop" data-id="${esc(container.id)}">Stop</button>` : ""}</div></article>`;
  }).join("") : '<div class="empty-state">No managed containers are running or stopped on this Docker host.</div>';
}

function openInstall(botId) {
  const bot = state.bots.find((item) => item.bot_id === botId);
  if (!bot || !bot.installable) return;
  $("#install-title").textContent = `Install ${bot.name}`;
  $("#install-fields").innerHTML = bot.environment.map((variable) => {
    const type = variable.secret ? "password" : "text";
    const required = variable.required ? "required" : "";
    const defaultValue = variable.secret ? "" : (variable.default || "");
    return `<label class="form-field"><span class="field-label"><span>${esc(variable.name)} ${variable.required ? '<span class="required-star">*</span>' : ""}</span><small>${variable.secret ? "SECRET" : variable.required ? "REQUIRED" : "OPTIONAL"}</small></span><input class="field-input" name="${esc(variable.name)}" type="${type}" value="${esc(defaultValue)}" ${required} autocomplete="off" placeholder="${variable.secret ? "Enter secret value" : variable.default ? "Default: " + esc(variable.default) : "Optional"}"><span class="field-help">${esc(variable.description || "")}</span></label>`;
  }).join("") || '<p class="field-help">This bot has no runtime configuration values.</p>';
  $("#install-form").dataset.botId = botId;
  $("#install-dialog").showModal();
}

async function submitInstall(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const botId = form.dataset.botId;
  const environment = {};
  $$("#install-fields input").forEach((input) => {
    if (input.value !== "") environment[input.name] = input.value;
  });
  const submit = $("#install-submit");
  submit.disabled = true;
  submit.textContent = "Installing…";
  try {
    const result = await api(`/api/v1/bots/${encodeURIComponent(botId)}/install`, {
      method: "POST", body: JSON.stringify({ environment }),
    });
    $("#install-dialog").close();
    form.reset();
    toast(`${result.bot_id} installed · v${result.version}`);
    await refreshAll({ quiet: true });
    openBotDetail(botId);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    submit.disabled = false;
    submit.textContent = "Install bot";
  }
}

function openConfiguration(botId) {
  const bot = state.bots.find((item) => item.bot_id === botId);
  if (!bot) return;
  $("#config-title").textContent = "Edit " + bot.name + " configuration";
  $("#config-fields").innerHTML = bot.environment.map((variable) => {
    const type = variable.secret ? "password" : "text";
    return '<label class="form-field"><span class="field-label"><span>' + esc(variable.name) + (variable.required ? ' <span class="required-star">*</span>' : '') + '</span><small>' + (variable.secret ? 'SECRET' : variable.required ? 'REQUIRED' : 'OPTIONAL') + '</small></span><input class="field-input" name="' + esc(variable.name) + '" type="' + type + '" autocomplete="off" placeholder="Leave blank to keep the current value"><span class="field-help">' + esc(variable.description || '') + '</span></label>';
  }).join("") || '<p class="field-help">This bot has no configurable environment values.</p>';
  $("#config-form").dataset.botId = botId;
  $("#config-dialog").showModal();
}

async function submitConfiguration(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const botId = form.dataset.botId;
  const environment = {};
  $("#config-fields input").forEach((input) => {
    if (input.value !== "") environment[input.name] = input.value;
  });
  if (!Object.keys(environment).length) {
    toast("Enter at least one value to change.", "error");
    return;
  }
  const submit = $("#config-submit");
  submit.disabled = true;
  submit.textContent = "Applying…";
  try {
    const result = await api("/api/v1/bots/" + encodeURIComponent(botId) + "/configuration", {
      method: "POST", body: JSON.stringify({ environment }),
    });
    $("#config-dialog").close();
    form.reset();
    toast(result.bot_id + " configuration updated");
    await refreshAll({ quiet: true });
    openBotDetail(botId);
  } catch (error) {
    toast(error.message, "error");
  } finally {
    submit.disabled = false;
    submit.textContent = "Apply configuration";
  }
}
function openBotDetail(botId) {
  const bot = state.bots.find((item) => item.bot_id === botId);
  if (!bot) return;
  state.selectedBot = bot;
  showView("bot-detail");
}

async function renderBotDetail(bot) {
  const deployment = state.deployments.get(bot.bot_id);
  const runtimeContainer = deployment
    ? state.containers.find((container) => deployment.container_id.startsWith(container.id))
    : null;
  const runtimeState = runtimeContainer?.state || deployment?.status || "unknown";
  $("#detail-title").textContent = bot.name;
  $("#detail-eyebrow").textContent = `BOT / ${bot.bot_id.toUpperCase()}`;
  $("#detail-description").textContent = bot.description || "No description provided.";
  $("#detail-status").className = `status-pill ${runtimeState === "running" ? "status-running" : deployment ? "status-stopped" : "status-neutral"}`;
  $("#detail-status").textContent = deployment ? runtimeState : "Not installed";
  if (!deployment && state.deploymentErrors.has(bot.bot_id)) {
    $("#detail-content").innerHTML = `<div class="detail-column"><section class="detail-card"><h3>Deployment status unavailable</h3><p class="page-description">${esc(state.deploymentErrors.get(bot.bot_id))}</p><p class="field-help">Noscape could not confirm whether this bot is installed. Refresh the status before attempting another installation.</p><div class="detail-actions"><button class="button button-secondary" data-refresh-status="true">Retry status</button></div></section></div>`;
    return;
  }
  if (!deployment) {
    $("#detail-content").innerHTML = `<div class="detail-column"><section class="detail-card"><h3>Application manifest</h3><div class="detail-kv"><span>Current version</span><span>${esc(bot.version)}</span></div><div class="detail-kv"><span>Container image</span><span>${esc(bot.image)}</span></div><div class="detail-kv"><span>Persistent volumes</span><span>${bot.volumes.map((volume) => esc(volume.target)).join(", ") || "None"}</span></div></section></div><div class="detail-column"><section class="detail-card"><h3>Deployment</h3><p class="page-description">${bot.installable ? "This bot is available in the local catalogue but has not been installed." : esc(bot.availability_note || "This bot release is not available yet.")}</p><div class="detail-actions spaced">${bot.installable ? `<button class="button button-primary" data-install="${esc(bot.bot_id)}">Install bot</button>` : '<button class="button button-secondary" disabled>Release pending</button>'}</div></section></div>`;
    return;
  }
  $("#detail-content").innerHTML = `<div class="detail-column">
    <section class="detail-card"><h3>Deployment details</h3>
      <div class="detail-kv"><span>Version</span><span>${esc(deployment.version)}</span></div>
      <div class="detail-kv"><span>Container</span><span>${esc(deployment.container_name)}</span></div>
      <div class="detail-kv"><span>Image digest</span><span>${esc(deployment.image_digest)}</span></div>
      <div class="detail-kv"><span>Deployed</span><span>${esc(new Date(deployment.deployed_at).toLocaleString())}</span></div>
      <div class="detail-kv"><span>Volumes</span><span>${deployment.volume_names.map(esc).join(", ") || "None"}</span></div>
    </section>
    <section class="detail-card"><h3>Runtime controls</h3><div class="detail-actions"><button class="button button-secondary" data-configure="${esc(bot.bot_id)}">Edit configuration</button><button class="button button-secondary" data-detail-action="logs" data-id="${esc(deployment.container_id)}" data-name="${esc(deployment.container_name)}">View logs</button>${runtimeState === "running" ? `<button class="button button-secondary" data-container-action="restart" data-id="${esc(deployment.container_id)}">Restart</button><button class="button button-danger" data-container-action="stop" data-id="${esc(deployment.container_id)}">Stop</button>` : `<button class="button button-primary" data-container-action="start" data-id="${esc(deployment.container_id)}">Start</button>`}</div></section>
    <section class="detail-card"><h3>Deployment history</h3><div id="detail-history" class="activity-list"><div class="empty-state">Loading history…</div></div></section>
  </div>
  <div class="detail-column">
    <section class="detail-card"><h3>Releases</h3><p class="field-help">Select a published stable release to update this bot.</p><div id="release-area"><div class="empty-state">Loading releases…</div></div></section>
    <section class="detail-card"><h3>Rollback</h3><p class="field-help">Restore the previously retained container. This does not restore a backup of bot data.</p><div class="detail-actions spaced"><button class="button button-secondary" data-confirm="rollback" data-bot="${esc(bot.bot_id)}">Rollback to previous version</button></div></section>
  </div>`;
  loadDetailHistory(bot.bot_id);
  loadReleases(bot.bot_id, deployment.version);
}

function compareStableVersions(left, right) {
  const parse = (version) => version.split("-")[0].split(".").map((part) => Number(part));
  const a = parse(left);
  const b = parse(right);
  for (let index = 0; index < 3; index += 1) {
    if ((a[index] || 0) !== (b[index] || 0)) return (a[index] || 0) - (b[index] || 0);
  }
  return 0;
}

async function loadReleases(botId, currentVersion) {
  const area = $("#release-area");
  if (!area) return;
  try {
    const releases = await api(`/api/v1/bots/${encodeURIComponent(botId)}/releases`);
    if (!area.isConnected) return;
    const choices = releases.filter((release) => compareStableVersions(release.version, currentVersion) > 0);
    if (!choices.length) {
      area.innerHTML = '<div class="empty-state">No newer stable releases found.</div>';
      return;
    }
    area.innerHTML = `<label class="form-field"><span class="field-label">Available stable release</span><select class="release-select" id="release-select">${choices.map((release) => `<option value="${esc(release.version)}">${esc(release.name)} · ${esc(release.version)}</option>`).join("")}</select></label><div id="release-notes" class="release-notes"></div><button class="button button-primary" id="update-button">Update bot</button><p class="field-help">Installed: ${esc(currentVersion)}. The Core verifies the selected published release before pulling its image.</p>`;
    const renderSelectedRelease = () => {
      const selected = choices.find((release) => release.version === $("#release-select").value);
      if (!selected) return;
      const published = selected.published_at ? new Date(selected.published_at).toLocaleString() : "Publication date unavailable";
      const link = typeof selected.html_url === "string" && selected.html_url.startsWith("https://github.com/")
        ? `<a href="${esc(selected.html_url)}" target="_blank" rel="noopener noreferrer">Open GitHub release ↗</a>`
        : "";
      $("#release-notes").innerHTML = `<div class="release-meta"><strong>${esc(selected.name)}</strong><span>v${esc(selected.version)} · ${esc(published)}</span></div><div class="release-body">${esc(selected.body || "No release notes provided.")}</div>${link}`;
    };
    $("#release-select").addEventListener("change", renderSelectedRelease);
    renderSelectedRelease();
    $("#update-button")?.addEventListener("click", () => confirmAction(
      "Update bot",
      `Update ${botId} to ${$("#release-select").value}? The current container will be retained for rollback.`,
      async () => {
        const version = $("#release-select").value;
        const result = await api(`/api/v1/bots/${encodeURIComponent(botId)}/update`, {
          method: "POST", body: JSON.stringify({ version, environment: {} }),
        });
        toast(`${botId} updated to v${result.version}`);
        await refreshAll({ quiet: true });
        openBotDetail(botId);
      },
    ));
  } catch (error) {
    if (area.isConnected) area.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

async function loadDetailHistory(botId) {
  const area = $("#detail-history");
  if (!area) return;
  try {
    const entries = await api(`/api/v1/bots/${encodeURIComponent(botId)}/history?limit=8`);
    if (!area.isConnected) return;
    area.innerHTML = entries.length ? entries.map(activityEntry).join("") : '<div class="empty-state">No deployment history.</div>';
  } catch (error) {
    if (area.isConnected) area.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

function activityEntry(entry) {
  return `<div class="activity-entry"><span class="activity-date">${esc(new Date(entry.recorded_at).toLocaleString())}</span><div><strong>${esc(entry.bot_id)} · v${esc(entry.version)}</strong><small>${esc(entry.container_name)}</small></div><span class="activity-action">${esc(entry.action)}</span></div>`;
}

async function loadActivity() {
  const area = $("#activity-list");
  if (!state.bots.length) {
    area.innerHTML = '<div class="empty-state">No bots are registered in the local catalogue.</div>';
    return;
  }
  area.innerHTML = '<div class="empty-state">Loading deployment records…</div>';
  try {
    const batches = await Promise.all(state.bots.map(async (bot) => {
      try { return await api(`/api/v1/bots/${encodeURIComponent(bot.bot_id)}/history?limit=20`); }
      catch { return []; }
    }));
    const entries = batches.flat().sort((a, b) => new Date(b.recorded_at) - new Date(a.recorded_at));
    area.innerHTML = entries.length ? entries.map(activityEntry).join("") : '<div class="empty-state">No deployment activity recorded yet.</div>';
  } catch (error) {
    area.innerHTML = `<div class="empty-state">${esc(error.message)}</div>`;
  }
}

async function showLogs(containerId, name) {
  $("#logs-title").textContent = `Logs · ${name || containerId}`;
  $("#logs-output").textContent = "Loading logs…";
  $("#logs-dialog").showModal();
  try {
    const result = await api(`/api/v1/containers/${encodeURIComponent(containerId)}/logs?tail=200`);
    state.currentLogs = result.lines.join("\n");
    $("#logs-output").textContent = state.currentLogs || "No log output.";
  } catch (error) {
    state.currentLogs = "";
    $("#logs-output").textContent = error.message;
  }
}

function confirmAction(title, description, action) {
  state.confirmAction = action;
  $("#confirm-title").textContent = title;
  $("#confirm-description").textContent = description;
  $("#confirm-dialog").showModal();
}

async function runConfirm() {
  const action = state.confirmAction;
  const button = $("#confirm-submit");
  if (!action) return;
  button.disabled = true;
  button.textContent = "Working…";
  try {
    await action();
    $("#confirm-dialog").close();
  } catch (error) {
    toast(error.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "Confirm";
    state.confirmAction = null;
  }
}

async function containerAction(containerId, action) {
  await api(`/api/v1/containers/${encodeURIComponent(containerId)}/${action}`, { method: "POST" });
  toast(`Container ${action} request completed.`);
  await refreshAll({ quiet: true });
}

document.addEventListener("click", (event) => {
  const target = event.target.closest("button, a");
  if (!target) return;
  if (target.dataset.view) { event.preventDefault(); showView(target.dataset.view); return; }
  if (target.dataset.action === "navigate-bots") { showView("bots"); return; }
  if (target.dataset.detail) { openBotDetail(target.dataset.detail); return; }
  if (target.dataset.install) { openInstall(target.dataset.install); return; }
  if (target.dataset.configure) { openConfiguration(target.dataset.configure); return; }
  if (target.dataset.refreshStatus) { refreshAll(); return; }
  if (target.dataset.logs) { showLogs(target.dataset.logs, target.dataset.name); return; }
  if (target.dataset.detailAction === "logs") { showLogs(target.dataset.id, target.dataset.name); return; }
  if (target.dataset.containerAction) {
    const { containerAction: action, id } = target.dataset;
    if (action === "stop" || action === "restart") {
      confirmAction(`${action[0].toUpperCase()}${action.slice(1)} container`, `Run ${action} on this managed container?`, () => containerAction(id, action));
    } else containerAction(id, action).catch((error) => toast(error.message, "error"));
    return;
  }
  if (target.dataset.confirm === "rollback") {
    const botId = target.dataset.bot;
    confirmAction("Rollback deployment", `Rollback ${botId} to the previous retained deployment? Bot data is not reverted.`, async () => {
      const result = await api(`/api/v1/bots/${encodeURIComponent(botId)}/rollback`, { method: "POST" });
      toast(`${botId} rolled back to v${result.version}`);
      await refreshAll({ quiet: true });
      openBotDetail(botId);
    });
    return;
  }
  if (target.hasAttribute("data-close-dialog")) target.closest("dialog").close();
});

$("#install-form").addEventListener("submit", submitInstall);
$("#config-form").addEventListener("submit", submitConfiguration);
$("#confirm-submit").addEventListener("click", runConfirm);
$("#refresh-button").addEventListener("click", () => refreshAll());
$("#activity-refresh").addEventListener("click", loadActivity);
$("#bot-search").addEventListener("input", (event) => { state.search = event.target.value; renderBots(); });
$("#copy-logs").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(state.currentLogs); toast("Logs copied."); }
  catch { toast("Clipboard access is unavailable in this browser.", "error"); }
});

refreshAll({ quiet: true });
window.setInterval(() => refreshAll({ quiet: true }), 30000);
