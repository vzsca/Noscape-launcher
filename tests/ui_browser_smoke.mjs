import { spawn } from "node:child_process";
import { setTimeout as delay } from "node:timers/promises";
import { createServer } from "node:net";
import { mkdtempSync, mkdirSync, writeFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { chromium } from "playwright";

async function freePort() {
  const server = createServer();
  await new Promise((resolve, reject) => server.listen(0, "127.0.0.1", resolve).once("error", reject));
  const { port } = server.address();
  await new Promise(resolve => server.close(resolve));
  return port;
}

async function waitFor(url, process, output) {
  for (let attempt = 0; attempt < 60; attempt += 1) {
    if (process.exitCode !== null) throw new Error(`Server exited early:\n${output()}`);
    try {
      const response = await fetch(url);
      if (response.ok) return;
    } catch {}
    await delay(200);
  }
  throw new Error(`Server did not become ready at ${url}:\n${output()}`);
}

const corePort = await freePort();
const uiPort = await freePort();
const coreOrigin = `http://127.0.0.1:${corePort}`;
const uiOrigin = `http://127.0.0.1:${uiPort}`;
const fixtureDir = mkdtempSync(join(tmpdir(), "noscape-ui-browser-"));
const manifestDir = join(fixtureDir, "manifests");
mkdirSync(manifestDir);
writeFileSync(join(manifestDir, "sample-bot.json"), JSON.stringify({
  bot_id: "sample-bot",
  name: "Sample Bot",
  description: "Live Core browser integration fixture",
  version: "1.2.3",
  image: "ghcr.io/vzsca/sample-bot:1.2.3",
  volumes: [{ name: "data", target: "/data" }]
}), "utf8");

function launch(command, args, env) {
  const child = spawn(command, args, { env, stdio: ["ignore", "pipe", "pipe"] });
  let output = "";
  child.stdout.on("data", chunk => { output += chunk.toString(); });
  child.stderr.on("data", chunk => { output += chunk.toString(); });
  return { child, output: () => output };
}

const coreProcess = launch("python", ["tests/fixtures/ui_core_server.py"], {
  ...process.env,
  NOSCAPE_HOST: "127.0.0.1",
  NOSCAPE_PORT: String(corePort),
  NOSCAPE_MANIFEST_DIR: manifestDir,
  NOSCAPE_STATE_DB: join(fixtureDir, "state.db"),
});
const uiProcess = launch("python", ["-m", "noscape_ui.server"], {
  ...process.env,
  NOSCAPE_UI_PORT: String(uiPort),
  NOSCAPE_CORE_URL: coreOrigin,
});

let browser;
try {
  await waitFor(`${coreOrigin}/api/v1/health`, coreProcess.child, coreProcess.output);
  await waitFor(uiOrigin, uiProcess.child, uiProcess.output);

  browser = await chromium.launch({ headless: true });
  const page = await browser.newPage();
  const pageErrors = [];
  page.on("pageerror", error => pageErrors.push(error.message));

  const routes = [
    ["/dashboard", "Dashboard"],
    ["/catalogue", "Add a bot"],
    ["/containers", "Containers"],
    ["/health", "Health"],
    ["/settings", "Settings"],
    ["/login", "Operator"],
    ["/bots/sample-bot", "Bot"],
  ];

  for (const [path, heading] of routes) {
    const response = await page.goto(uiOrigin + path);
    if (!response?.ok()) throw new Error(`Route ${path} returned HTTP ${response?.status()}`);
    await page.locator("#page").waitFor({ state: "visible" });
    await page.locator("#page h1").first().waitFor({ state: "visible", timeout: 5000 });
    const text = await page.locator("#page").innerText();
    if (!text.trim()) throw new Error(`Route ${path} rendered an empty page`);
    if (path !== "/bots/sample-bot" && !text.toLowerCase().includes(heading.toLowerCase())) {
      throw new Error(`Route ${path} did not render expected heading text: ${heading}`);
    }
  }

  await page.goto(uiOrigin + "/dashboard");
  await page.locator("#dash-bots").getByText("Sample Bot", { exact: true }).waitFor({ state: "visible", timeout: 5000 });
  await page.locator("#dash-bots").getByText("Bot on", { exact: true }).waitFor({ state: "visible", timeout: 5000 });
  await page.getByText("Online", { exact: true }).waitFor({ state: "visible", timeout: 5000 });

  await page.goto(uiOrigin + "/catalogue");
  await page.getByText("Live Core browser integration fixture", { exact: true }).waitFor({ state: "visible", timeout: 5000 });
  await page.locator("#catalogue-list").getByText("Sample Bot", { exact: true }).waitFor({ state: "visible", timeout: 5000 });

  await page.goto(uiOrigin + "/dashboard");
  await page.locator("#new-bot").click();
  await page.waitForURL("**/catalogue");
  await page.waitForFunction(() =>
    document.querySelector("#page h1")?.textContent?.trim().toLowerCase() === "add a bot"
  );

  if (pageErrors.length) throw new Error(`Uncaught browser errors:\n${pageErrors.join("\n")}`);
  console.log(`Browser integration passed: ${routes.length} routes, live Core-backed dashboard/catalogue data, and client-side navigation.`);
} finally {
  if (browser) await browser.close();
  for (const process of [uiProcess.child, coreProcess.child]) process.kill("SIGTERM");
  await Promise.all([uiProcess.child, coreProcess.child].map(process => Promise.race([
    new Promise(resolve => process.once("exit", resolve)),
    delay(3000),
  ])));
  for (const process of [uiProcess.child, coreProcess.child]) {
    if (process.exitCode === null) process.kill("SIGKILL");
  }
  rmSync(fixtureDir, { recursive: true, force: true });
}
