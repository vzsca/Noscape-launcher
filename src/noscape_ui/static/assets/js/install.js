// Install flow shared by the catalogue and the bot page.
import { state, postJson, notice } from "./core.js";
import { askEnvironment } from "./dialogs.js";
import { botById, refreshAll, selectBot } from "./data.js";
import { navigate } from "./router.js";

export async function installBot(botId) {
  const bot = botById(botId);
  if (!bot) return;
  let environment = {};
  if (bot.environment.length) {
    environment = await askEnvironment({
      title: "Install " + bot.name,
      description: "Values are passed to Docker when the container is created. Secrets are never written to the launcher database.",
      fields: bot.environment, submitLabel: "Install",
    });
    if (environment === null) return;
  }
  state.busy = true;
  try {
    notice("Installing " + bot.name + "… pulling the image can take a minute.");
    await postJson("/api/v1/bots/" + encodeURIComponent(botId) + "/install", { environment });
    notice(bot.name + " is installed.");
    state.busy = false; await refreshAll(); selectBot(botId);
    await navigate("/bots/" + botId);
  } catch (error) { notice("Install failed: " + error.message); }
  finally { state.busy = false; }
}
