// Client-side router: every page is a separate HTML fragment, stylesheet and module.
//   /dashboard      pages/dashboard.html   css/dashboard.css   js/pages/dashboard.js
//   /catalogue      pages/catalogue.html   css/catalogue.css   js/pages/catalogue.js
//   /containers     pages/containers.html  css/containers.css  js/pages/containers.js
//   /health         pages/health.html      css/health.css      js/pages/health.js   (/status redirects here)
//   /settings       pages/settings.html    css/settings.css    js/pages/settings.js
//   /login          pages/login.html       css/login.css       js/pages/login.js
//   /bots/<id>      pages/bot.html         css/bot.css         js/pages/bot.js (+ js/pages/bot/*.js)
//   /               redirects to the start page chosen in Settings (default /dashboard)
import { $, setTitle, emit } from "./core.js";

const ROUTES = [
  { page: "bot", pattern: /^\/bots\/([a-z0-9][a-z0-9-]{1,62})$/, keys: ["id"], title: "Bot" },
  { page: "catalogue", pattern: /^\/catalogue$/, keys: [], title: "Add a bot" },
  { page: "containers", pattern: /^\/containers$/, keys: [], title: "Containers" },
  { page: "health", pattern: /^\/health$/, keys: [], title: "Noscape Health" },
  { page: "dashboard", pattern: /^\/dashboard$/, keys: [], title: "Dashboard" },
  { page: "settings", pattern: /^\/settings$/, keys: [], title: "Settings" },
  { page: "login", pattern: /^\/login$/, keys: [], title: "Operator" },
];

let current = null, sequence = 0, home = () => "/dashboard";
const ALIASES = { "/status": "/health" };
export function setHome(fn) { home = fn; }

function resolve(pathname) {
  for (const route of ROUTES) {
    const match = route.pattern.exec(pathname);
    if (match) return { route, params: Object.fromEntries(route.keys.map((k, i) => [k, match[i + 1]])) };
  }
  return null;
}

function loadStylesheet(page) {
  let link = $("page-css");
  if (!link) { link = document.createElement("link"); link.id = "page-css"; link.rel = "stylesheet"; document.head.append(link); }
  const href = "/assets/css/" + page + ".css";
  if (link.getAttribute("href") === href) return Promise.resolve();
  return new Promise(done => { link.onload = link.onerror = () => done(); link.setAttribute("href", href); });
}

export async function render() {
  const ticket = ++sequence;
  if (ALIASES[location.pathname]) history.replaceState({}, "", ALIASES[location.pathname]);
  let target = resolve(location.pathname);
  if (!target) { history.replaceState({}, "", home()); target = resolve(location.pathname) || resolve("/dashboard"); }
  const { route, params } = target;
  if (current && current.page === route.page && current.module.update) {
    current.params = params; setTitle(route.title); emit("route", { page: route.page, params });
    await current.module.update($("page"), params);
    return;
  }
  if (current?.module?.unmount) { try { await current.module.unmount(); } catch (error) { console.error(error); } }
  current = null;
  const [html, module] = await Promise.all([
    fetch("/assets/pages/" + route.page + ".html").then(r => { if (!r.ok) throw Error("Page not found"); return r.text(); }),
    import("/assets/js/pages/" + route.page + ".js"),
    loadStylesheet(route.page),
  ]);
  if (ticket !== sequence) return;
  $("page").innerHTML = html;
  current = { page: route.page, module, params };
  setTitle(route.title); emit("route", { page: route.page, params });
  await module.mount($("page"), params);
}

export function navigate(path, { replace = false } = {}) {
  if (path !== location.pathname) history[replace ? "replaceState" : "pushState"]({}, "", path);
  return render();
}

export function startRouter() {
  window.addEventListener("popstate", () => render().catch(console.error));
  document.addEventListener("click", event => {
    const link = event.target.closest?.("a[data-link]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    navigate(link.getAttribute("href")).catch(console.error);
  });
  return render();
}
