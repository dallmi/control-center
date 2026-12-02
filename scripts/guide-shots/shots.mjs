// Takes the user guide screenshots from a staged, invented Control Center.
// Run: npm install && npx playwright install chromium && npm run shots
// Output: ../../control_center/static/guide/img/shot-NN-slug.png
// Only some: npm run shots -- 13 (the numbers NN to take; the others stay as they are)
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync, mkdirSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { createServer } from "node:net";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const HERE = dirname(fileURLToPath(import.meta.url));
const ROOT = resolve(HERE, "..", "..");
const OUT = join(ROOT, "control_center", "static", "guide", "img");
const NOW = "2026-12-02T10:30:00";
const ONLY = process.argv.slice(2).map((n) => "shot-" + String(n).padStart(2, "0") + "-");
const wanted = (name) => !ONLY.length || ONLY.some((p) => name.startsWith(p));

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
  // a renamed or dropped shot must not linger from an earlier capture
  for (const f of readdirSync(OUT)) {
    if (/^shot-.*\.png$/.test(f) && wanted(f)) rmSync(join(OUT, f));
  }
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
    // the "chromium" channel (new headless) honours --lang for 24-hour time inputs
    browser = await chromium.launch({ channel: "chromium", args: ["--lang=en-GB"] });
    const ctx = await browser.newContext({
      viewport: { width: 1400, height: 900 }, deviceScaleFactor: 1,
      locale: "en-GB", timezoneId: "Europe/Zurich", colorScheme: "light",
    });
    const page = await ctx.newPage();
    const shot = async (name, target) => {
      if (!wanted(name)) return;
      const path = join(OUT, name);
      if (target) await target.screenshot({ path });
      else await page.screenshot({ path });
      console.log("saved", name);
    };
    // element crop with a little air around it, kept inside the viewport
    const padded = async (name, locator, pad = 4) => {
      if (!wanted(name)) return;
      await locator.scrollIntoViewIfNeeded();
      const b = await locator.boundingBox();
      const x = Math.max(0, b.x - pad), y = Math.max(0, b.y - pad);
      const width = Math.min(1400 - x, b.width + 2 * pad);
      const height = Math.min(900 - y, b.height + 2 * pad);
      await page.screenshot({ path: join(OUT, name), clip: { x, y, width, height } });
      console.log("saved", name);
    };
    // the open job's panel from its title to the end of the log, taken
    // beyond the viewport so title, buttons and log are all in the picture
    const detailShot = async (name) => {
      if (!wanted(name)) return;
      const b = await page.evaluate(() => {
        const d = document.getElementById("d-title").getBoundingClientRect();
        const r = document.getElementById("run-view").getBoundingClientRect();
        const log = document.querySelector("#run-view pre, #run-view .log");
        const l = (log || document.getElementById("run-view")).getBoundingClientRect();
        return { top: d.top + scrollY, bottom: Math.max(l.bottom, r.bottom) + scrollY };
      });
      const x = 441;
      const y = Math.max(0, b.top - 24);
      await page.screenshot({ path: join(OUT, name), fullPage: true,
        clip: { x, y, width: 1400 - x, height: Math.min(b.bottom - y + 12, 1100) } });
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
    await page.waitForFunction(() => document.getElementById("s-preview").textContent.includes("Next scheduled"));
    await padded("shot-08-schedule-dialog.png", page.locator("#sched-dialog"), -2);

    // 09 settings
    await open();
    await page.click("#settings-open");
    await page.waitForSelector("#settings-dialog[open]");
    await padded("shot-09-settings.png", page.locator("#settings-dialog"), -2);

    // 10 running job with log
    await open("#job=campaign_performance");
    await page.waitForSelector("#d-title:not(:empty)");
    await detailShot("shot-10-running.png");

    // 11 failed run
    await open("#job=search_trends_daily");
    await page.waitForSelector("#d-title:not(:empty)");
    await page.getByText("Jump to the error").click();
    await detailShot("shot-11-failed.png");

    // 12 add job
    await open();
    await page.click("#add-any-job");
    await page.waitForSelector("#job-dialog[open]");
    await padded("shot-12-add-job.png", page.locator("#job-dialog"), -2);

    // 13 delivery dialog of an output that keeps history
    if (wanted("shot-13-")) {
      await open("#job=web_analytics_monthly");
      await page.waitForSelector("#d-title:not(:empty)");
      await page.waitForSelector("#outputs-view tbody tr");
      await page.locator("#outputs-view tbody tr").first().click();
      await page.waitForSelector("#output-dialog[open]");
      await page.waitForFunction(() => document.getElementById("o-preview").textContent.includes("Next delivery"));
      await padded("shot-13-outputs.png", page.locator("#output-dialog"), -2);
    }
  } finally {
    if (browser) await browser.close();
    cleanup();
  }
}

main().catch((e) => { console.error(e); process.exit(1); });
