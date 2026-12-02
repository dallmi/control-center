// Takes the user guide screenshots from a staged, invented Control Center.
// Run: npm install && npx playwright install chromium && npm run shots
// Output: ../../control_center/static/guide/img/shot-NN-slug.png
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..");
const OUT = join(ROOT, "control_center", "static", "guide", "img");
const NOW = "2026-12-02T10:30:00";

function freePort() {
  return new Promise((ok, fail) => {
    const s = createServer();
    s.listen(0, "127.0.0.1", () => {
      const p = s.address().port;
      s.close(() => ok(p));
    });
    s.on("error", fail);
  });
}

function startStage(folder, port) {
  const child = spawn("python3", [join(ROOT, "scripts", "guide_stage.py"),
    folder, "--serve", String(port), "--now", NOW],
    { cwd: ROOT, stdio: ["ignore", "pipe", "inherit"] });
  const ready = new Promise((ok, fail) => {
    let buf = "";
    child.stdout.on("data", (d) => {
      buf += d;
      const m = /READY (http:\/\/\S+)/.exec(buf);
      if (m) ok(m[1]);
    });
    child.on("exit", (c) => fail(new Error("stage exited early: " + c)));
  });
  return { child, ready };
}

async function main() {
  mkdirSync(OUT, { recursive: true });
  const folder = mkdtempSync(join(tmpdir(), "cc-guide-"));
  const port = await freePort();
  const stage = startStage(folder, port);
  let browser;
  const cleanup = () => {
    try { stage.child.kill("SIGKILL"); } catch (e) { /* gone */ }
    try { rmSync(folder, { recursive: true, force: true }); } catch (e) { /* gone */ }
  };
  process.on("SIGINT", () => { cleanup(); process.exit(1); });
  try {
    const url = await stage.ready;
    browser = await chromium.launch();
    const ctx = await browser.newContext({
      viewport: { width: 1400, height: 900 }, deviceScaleFactor: 1,
      locale: "en-GB", timezoneId: "Europe/Zurich", colorScheme: "light",
    });
    const page = await ctx.newPage();
    const shot = async (name, target) => {
      const path = join(OUT, name);
      if (target) await target.screenshot({ path });
      else await page.screenshot({ path });
      console.log("saved", name);
    };
    // element crop with a little air around it, kept inside the viewport
    const padded = async (name, locator, pad = 4) => {
      await locator.scrollIntoViewIfNeeded();
      const b = await locator.boundingBox();
      const x = Math.max(0, b.x - pad), y = Math.max(0, b.y - pad);
      const width = Math.min(1400 - x, b.width + 2 * pad);
      const height = Math.min(900 - y, b.height + 2 * pad);
      await page.screenshot({ path: join(OUT, name), clip: { x, y, width, height } });
      console.log("saved", name);
    };
    const open = async (hash) => {
      await page.goto("about:blank");   // a hash-only change would keep dialogs open
      await page.goto(url + (hash || ""));
      await page.waitForSelector("#job-rows [data-job]");
      await page.waitForTimeout(400);   // let the board paint once
    };
    const openEditor = async (jobId) => {
      await open("#job=" + jobId);
      await page.waitForSelector("#d-title:not(:empty)");
      await page.click("#d-edit-job");
      await page.waitForSelector("#job-dialog[open] #j-steps li");
    };
    const dialog = (id) => page.locator("#" + id + " > *").first();

    // 01 the board (week view); an open job replaces it by the job list
    await open();
    await shot("shot-01-board.png");

    // 02 job panel with steps preview and latest run
    await open("#job=web_analytics_monthly");
    await page.waitForSelector("#d-title:not(:empty)");
    await shot("shot-02-job-panel.png");

    // 03..07 editor on a job with checks and steps
    await openEditor("web_analytics_monthly");
    await padded("shot-03-editor-top.png", page.locator("#job-dialog"), -2);
    await padded("shot-04-steps.png", page.locator("#j-steps-label").locator("xpath=ancestor::div[contains(@class,'group')][1]"));
    await page.locator("#j-steps .step-more-btn").first().click();
    await page.getByLabel("Arguments (optional)").first().fill("--month 2026-11");
    await padded("shot-05-step-details.png", page.locator("#j-steps li").first());
    await page.click("#j-pre-box summary");
    await padded("shot-06-checks.png", page.locator("#j-pre-box"));
    await page.click("#j-more summary");
    await padded("shot-07-more.png", page.locator("#j-more"));

    // 08 schedule dialog
    await open("#job=web_analytics_monthly");
    await page.waitForSelector("#d-title:not(:empty)");
    await page.click("#d-edit");
    await page.waitForSelector("#sched-dialog[open]");
    await padded("shot-08-schedule-dialog.png", page.locator("#sched-dialog"), -2);

    // 09 settings
    await open();
    await page.click("#settings-open");
    await page.waitForSelector("#settings-dialog[open]");
    await padded("shot-09-settings.png", page.locator("#settings-dialog"), -2);

    // 10 running job with log
    await open("#job=campaign_performance");
    await page.waitForSelector("#d-title:not(:empty)");
    await page.evaluate(() => window.scrollTo(0, document.getElementById("run-title").getBoundingClientRect().top + window.scrollY - 70));
    await page.waitForTimeout(300);
    await shot("shot-10-running.png");

    // 11 failed run
    await open("#job=search_trends_daily");
    await page.waitForSelector("#d-title:not(:empty)");
    await page.getByText("Jump to the error").click();
    await page.evaluate(() => window.scrollTo(0, document.getElementById("run-title").getBoundingClientRect().top + window.scrollY - 70));
    await page.waitForTimeout(500);
    await shot("shot-11-failed.png");

    // 12 add job
    await open();
    await page.click("#add-any-job");
    await page.waitForSelector("#job-dialog[open]");
    await padded("shot-12-add-job.png", page.locator("#job-dialog"), -2);
  } finally {
    if (browser) await browser.close();
    cleanup();
  }
}

main().catch((e) => { console.error(e); process.exit(1); });
