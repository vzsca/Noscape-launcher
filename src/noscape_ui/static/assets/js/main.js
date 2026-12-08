// Entry point: shared services, then the router.
import { notice } from "./core.js";
import { initSidebar } from "./sidebar.js";
import { refreshAll, startPolling } from "./data.js";
import { getPrefs } from "./prefs.js";
import { startRouter, setHome } from "./router.js";

initSidebar();
setHome(() => getPrefs().landing);
try { await refreshAll(); } catch (error) { notice(error.message); }
startPolling();
await startRouter();
