import { spawn } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright";

const port = 4178;
const origin = `http://127.0.0.1:${port}`;
const server = spawn("python", ["-m", "noscape_ui.server"], {
  env: {
    ...process.env,
    NOSCAPE_UI_PORT: String(port),
    NOSCAPE_CORE_URL: "http://127.0.0.1:9",
  },
  stdio: ["ignore", "pipe", "pipe"],
});

let serverOutput = "";
server.stdout.on("data", chunk => { serverOutput += chunk.toString(); });
server.stderr.on("data", chunk => { serverOutput += chunk.toString(); });

let browser;
try {
  let ready = false;
  for (let attempt = 0; attempt < 50; attempt += 1) {
    if (server.exitCode !== null) throw new Error(`UI server exited early:\n${serverOutput}`);
    try {
      const response = await fetch(origin);
      if (response.ok) { ready = true; break; }
    } catch {}
    await delay(200);
  }
  if (!ready) throw new Error(`UI server did not become ready:\n${serverOutput}`);

  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));

  const routes = [
    ["/dashboard", "Dashboard"],
    ["/catalogue", "Catalogue"],
    ["/containers", "Containers"],
    ["/health", "Health"],
    ["/settings", "Settings"],
    ["/login", "Operator"],
    ["/bots/sample-bot", "Bot"],
  ];

  for (const [path, heading] of routes) {
    const response = await page.goto(origin + path);
    if (!response?.ok()) throw new Error(`Route ${path} returned HTTP ${response?.status()}`);
    await page.locator("#page").waitFor({ state: "visible" });
    await page.locator("#page h1").first().waitFor({ state: "visible", timeout: 5000 });
    const text = await page.locator("#page").innerText();
    if (!text.trim()) throw new Error(`Route ${path} rendered an empty page`);
    if (path !== "/bots/sample-bot" && !text.toLowerCase().includes(heading.toLowerCase())) {
      throw new Error(`Route ${path} did not render expected heading text: ${heading}`);
    }
  }

  await page.goto(origin + "/dashboard");
  await page.getByRole("link", { name: /Add a bot/i }).click();
  await page.waitForURL("**/catalogue");
  if (!(await page.locator("#page h1").innerText()).toLowerCase().includes("catalogue")) {
    throw new Error("Client-side navigation did not render the catalogue");
  }

  if (pageErrors.length) throw new Error(`Uncaught browser errors:\n${pageErrors.join("\n")}`);
  console.log(`Browser smoke test passed: ${routes.length} direct routes and client-side navigation.`);
} finally {
  if (browser) await browser.close();
  server.kill("SIGTERM");
  await Promise.race([
    new Promise(resolve => server.once("exit", resolve)),
    delay(3000),
  ]);
  if (server.exitCode === null) server.kill("SIGKILL");
}
