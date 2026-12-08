// Confirmation dialog and environment-variable form.
import { $, el } from "./core.js";

export function confirmAction({ title, message, confirmLabel = "Confirm", danger = false }) {
  return new Promise(resolve => {
    const dialog = $("confirm-dialog");
    $("confirm-title").textContent = title; $("confirm-message").textContent = message;
    const ok = $("confirm-ok"); ok.textContent = confirmLabel; ok.className = danger ? "danger-button" : "primary";
    const finish = value => { dialog.removeEventListener("close", onClose); $("confirm-cancel").onclick = null; ok.onclick = null; if (dialog.open) dialog.close(); resolve(value); };
    const onClose = () => finish(false);
    dialog.addEventListener("close", onClose);
    $("confirm-cancel").onclick = () => finish(false);
    ok.onclick = event => { event.preventDefault(); finish(true); };
    dialog.showModal();
  });
}

// fields: manifest `environment` entries { name, required, secret, description, default }.
// Resolves to { NAME: "value" } with empty values omitted, or null if cancelled.
export function askEnvironment({ title, description, fields, submitLabel = "Continue", requireRequired = true }) {
  return new Promise(resolve => {
    const dialog = $("env-dialog"), form = $("env-form"), box = $("env-fields");
    $("env-title").textContent = title; $("env-description").textContent = description || "";
    $("env-error").textContent = ""; $("env-submit").textContent = submitLabel; box.replaceChildren();
    fields.forEach((f, i) => {
      const row = el("div", "env-field"), id = "env-" + i;
      const label = el("label", "", f.name); label.htmlFor = id;
      if (f.required && requireRequired) label.append(" ", el("em", "", "*"));
      const input = el("input"); input.id = id; input.name = f.name;
      input.type = f.secret ? "password" : "text"; input.autocomplete = "off"; input.spellcheck = false;
      if (f.default != null) input.placeholder = f.default;
      row.append(label, input);
      const hint = [f.description, f.secret ? "Secret, never stored by the launcher" : "", f.default != null ? "default: " + f.default : ""].filter(Boolean).join(" · ");
      if (hint) row.append(el("small", "", hint));
      box.append(row);
    });
    const finish = value => { dialog.removeEventListener("close", onClose); form.onsubmit = null; $("env-cancel").onclick = null; if (dialog.open) dialog.close(); resolve(value); };
    const onClose = () => finish(null);
    dialog.addEventListener("close", onClose);
    $("env-cancel").onclick = () => finish(null);
    form.onsubmit = event => {
      event.preventDefault();
      const values = {};
      for (const f of fields) {
        const v = form.elements[f.name]?.value ?? "";
        if (v !== "") values[f.name] = v;
        else if (f.required && requireRequired && f.default == null) { $("env-error").textContent = f.name + " is required."; return; }
      }
      finish(values);
    };
    dialog.showModal();
    box.querySelector("input")?.focus();
  });
}
