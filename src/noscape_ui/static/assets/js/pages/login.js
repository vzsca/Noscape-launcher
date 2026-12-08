// /login: local operator name. Cosmetic: the Core API has no authentication.
import { $ } from "../core.js";
import { getPrefs, setPrefs } from "../prefs.js";
import { navigate } from "../router.js";

export async function mount() {
  const p = getPrefs();
  $("login-current").textContent = p.operator ? "Current: " + p.operator : "Current: Local operator (default)";
  $("login-name").value = p.operator;
  $("login-form").addEventListener("submit", e => {
    e.preventDefault(); setPrefs({ operator: $("login-name").value.trim() });
    navigate(getPrefs().landing).catch(console.error);
  });
  $("login-out").addEventListener("click", () => { setPrefs({ operator: "" }); navigate("/login", { replace: true }).catch(console.error); });
}
