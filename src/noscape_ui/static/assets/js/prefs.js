// Per-browser preferences (localStorage). Nothing here is sent to the Core.
import { emit } from "./core.js";

export const DEFAULTS = { operator: "", landing: "/dashboard", refreshSeconds: 10 };
export const LANDINGS = ["/dashboard", "/catalogue", "/containers", "/health"];
export const REFRESH_CHOICES = [5, 10, 30, 60];
const KEY = "noscape.prefs";

export function getPrefs() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(KEY) || "{}") || {}; } catch {}
  const prefs = { ...DEFAULTS, ...saved };
  if (!LANDINGS.includes(prefs.landing)) prefs.landing = DEFAULTS.landing;
  if (!REFRESH_CHOICES.includes(Number(prefs.refreshSeconds))) prefs.refreshSeconds = DEFAULTS.refreshSeconds;
  prefs.refreshSeconds = Number(prefs.refreshSeconds);
  prefs.operator = String(prefs.operator || "").slice(0, 40);
  return prefs;
}
export function setPrefs(patch) {
  const next = { ...getPrefs(), ...patch };
  try { localStorage.setItem(KEY, JSON.stringify(next)); } catch {}
  emit("prefs-updated", next);
  return next;
}
export function resetPrefs() {
  try { localStorage.removeItem(KEY); } catch {}
  const next = getPrefs(); emit("prefs-updated", next); return next;
}
export const operatorName = () => getPrefs().operator || "Local operator";
