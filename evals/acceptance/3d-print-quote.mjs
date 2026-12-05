#!/usr/bin/env node
/**
 * External acceptance checks for the 3D-print quote eval.
 *
 * The agent never sees this file: it runs from the eval checkout, against the
 * output of the model in a separate directory.
 */
import assert from "node:assert/strict";
import fs from "node:fs/promises";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { chromium } from "playwright-core";

const HERE = path.dirname(fileURLToPath(import.meta.url));

function parseAmount(text) {
  if (typeof text !== "string") {
    throw new Error("element is missing");
  }
  const normalized = text.replace(/\u00a0/g, " ").replace(/\s/g, "");
  const match = normalized.match(/-?\d+(?:[.,]\d+)?/);
  if (!match) {
    throw new Error(`no number in ${JSON.stringify(text)}`);
  }
  return Number(match[0].replace(",", "."));
}

function assertClose(actual, expected, label) {
  assert.ok(
    Math.abs(actual - expected) <= 0.51,
    `${label}: expected ${expected.toFixed(2)}, got ${actual}`,
  );
}

async function readText(page, testId) {
  return page.locator(`[data-testid="${testId}"]`).innerText();
}

async function readValue(page, testId) {
  return page.locator(`[data-testid="${testId}"]`).inputValue();
}

async function setFields(page, values) {
  for (const [testId, value] of Object.entries(values)) {
    await page.locator(`[data-testid="${testId}"]`).fill(String(value));
  }
  await page.waitForTimeout(80);
}

async function money(page, testId) {
  const text = await readText(page, testId);
  assert.ok(/₽|руб/i.test(text), `${testId} must show a currency: ${JSON.stringify(text)}`);
  return parseAmount(text);
}

async function number(page, testId) {
  return parseAmount(await readText(page, testId));
}

async function openFresh(page, indexUrl) {
  await page.goto(indexUrl, { waitUntil: "load" });
  await page.evaluate(() => localStorage.clear());
  await page.reload({ waitUntil: "load" });
}

async function selectOptionByText(page, testId, text) {
  const option = page
    .locator(`[data-testid="${testId}"] option`)
    .filter({ hasText: text })
    .first();
  const value = await option.getAttribute("value");
  assert.notEqual(value, null, `option ${JSON.stringify(text)} is missing`);
  await page.locator(`[data-testid="${testId}"]`).selectOption(value);
}

async function createProject(page, name) {
  await page.locator('[data-testid="new-project"]').click();
  await page.waitForFunction(
    () => document.querySelector('[data-testid="project-name"]')?.value === "Новый проект",
  );
  await page.locator('[data-testid="project-name"]').fill(name);
  await page.waitForFunction(
    (projectName) =>
      Array.from(document.querySelectorAll('[data-testid="project-list"] li')).some((item) =>
        item.textContent.includes(projectName),
      ),
    name,
  );
}

async function createFigure(page, name, mode = "sla") {
  await page.locator('[data-testid="new-figure"]').click();
  await page.waitForFunction(
    () => (document.querySelector('[data-testid="figure-name"]')?.value || "").startsWith("Фигурка"),
  );
  await page.locator('[data-testid="figure-name"]').fill(name);
  if (mode === "fdm") {
    await page.locator('[data-testid="tab-fdm"]').click();
    await page.waitForTimeout(80);
  }
}

async function openFigure(page, name) {
  await page.locator('[data-testid="figure-list"] li', { hasText: name }).click();
  await page.waitForTimeout(80);
}

export async function runAcceptance({ workdir, screenshotsDir, browserChannel } = {}) {
  const channel = browserChannel || process.env.EVAL_BROWSER_CHANNEL || "chrome";
  await fs.mkdir(screenshotsDir, { recursive: true });

  const browser = await chromium.launch({ channel, headless: true });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 900 },
  });
  const tests = [];
  const consoleErrors = [];
  const externalRequests = [];

  const newPage = async () => {
    const page = await context.newPage();
    page.setDefaultTimeout(5000);
    page.on("console", (message) => {
      if (message.type() === "error") {
        consoleErrors.push(message.text());
      }
    });
    page.on("pageerror", (error) => {
      consoleErrors.push(error.message);
    });
    page.on("request", (request) => {
      const url = request.url();
      if (!/^(file|data|blob):/i.test(url)) {
        externalRequests.push(url);
      }
    });
    return page;
  };

  const runCase = async (name, fn) => {
    try {
      await fn();
      tests.push({ name, ok: true });
    } catch (error) {
      tests.push({ name, ok: false, error: String(error.message || error) });
    }
  };

  const indexUrl = pathToFileURL(path.join(workdir, "index.html")).href;

  try {
    await runCase("page opens", async () => {
      const page = await newPage();
      await page.goto(indexUrl, { waitUntil: "load" });
      assert.ok((await page.title()).trim().length > 0, "page title is empty");
      await page.close();
    });

    await runCase("project and figure can be created and renamed", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Тестовый проект");
      await createFigure(page, "Эльф 75 мм");
      assert.ok(
        await page.locator('[data-testid="project-list"] li', { hasText: "Тестовый проект" }).count(),
        "project is missing from the list",
      );
      assert.ok(
        await page.locator('[data-testid="figure-list"] li', { hasText: "Эльф 75 мм" }).count(),
        "figure is missing from the list",
      );
      await page.close();
    });

    await runCase("SLA formula and breakdown", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "SLA");
      await createFigure(page, "Смола");
      await setFields(page, {
        "sla-volume": 40,
        "sla-price": 2,
        "sla-waste": 10,
        "sla-amort": 30,
        "sla-print-hours": 4,
        "sla-power": 80,
        "sla-kwh": 7.28,
        "sla-alcohol": 20,
        "sla-cleaning": 25,
        "sla-labor-hours": 1,
        "sla-rate": 300,
        "sla-file": 0,
        "sla-margin": 30,
      });
      assertClose(await number(page, "sla-resin"), 88, "resin");
      assertClose(await number(page, "sla-amort-cost"), 26, "amortization");
      assertClose(await number(page, "sla-power-cost"), 2, "power");
      assertClose(await number(page, "sla-consumables"), 45, "consumables");
      assertClose(await number(page, "sla-labor"), 300, "labor");
      assertClose(await number(page, "sla-cost"), 462, "cost");
      assertClose(await number(page, "sla-margin-cost"), 139, "margin");
      assertClose(await money(page, "sla-total"), 600, "total");
      assert.match(await readText(page, "sla-margin-pct"), /30\s*%/);
      await page.close();
    });

    await runCase("SLA bottle price and water wash", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "SLA extras");
      await createFigure(page, "Смола");
      await setFields(page, {
        "sla-bottle-price": 2000,
        "sla-bottle-volume": 1000,
      });
      assertClose(Number(await readValue(page, "sla-price")), 2, "bottle price per ml");

      await page.locator('[data-testid="sla-wash-water"]').click();
      await setFields(page, {
        "sla-volume": 0,
        "sla-price": 0,
        "sla-print-hours": 0,
        "sla-water-price": 28.52,
        "sla-water-liters": 8,
        "sla-cleaning": 25,
        "sla-labor-hours": 0,
        "sla-rate": 0,
        "sla-margin": 0,
      });
      assertClose(await number(page, "sla-consumables"), 25, "water consumables");
      await page.close();
    });

    await runCase("FDM formula and breakdown", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "FDM");
      await createFigure(page, "Пластик", "fdm");
      await setFields(page, {
        "fdm-weight": 50,
        "fdm-price": 1.5,
        "fdm-waste": 10,
        "fdm-print-hours": 5,
        "fdm-power": 100,
        "fdm-kwh": 7.28,
        "fdm-amort-hour": 5,
        "fdm-labor-hours": 0.5,
        "fdm-rate": 300,
        "fdm-file": 0,
        "fdm-margin": 30,
      });
      assertClose(await number(page, "fdm-material"), 83, "material");
      assertClose(await number(page, "fdm-power-cost"), 4, "power");
      assertClose(await number(page, "fdm-amort-cost"), 25, "amortization");
      assertClose(await number(page, "fdm-labor"), 150, "labor");
      assertClose(await number(page, "fdm-cost"), 261, "cost");
      assertClose(await number(page, "fdm-margin-cost"), 78, "margin");
      assertClose(await money(page, "fdm-total"), 339, "total");
      await page.close();
    });

    await runCase("presets and spool price", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Presets");
      await createFigure(page, "Смола");
      await selectOptionByText(page, "sla-preset", "Стандартная");
      assertClose(Number(await readValue(page, "sla-price")), 2, "SLA preset");

      await page.locator('[data-testid="tab-fdm"]').click();
      await selectOptionByText(page, "fdm-preset", "PETG");
      assertClose(Number(await readValue(page, "fdm-price")), 1.8, "FDM preset");
      await setFields(page, {
        "fdm-spool-price": 1500,
        "fdm-spool-weight": 1000,
      });
      assertClose(Number(await readValue(page, "fdm-price")), 1.5, "spool price");
      await page.close();
    });

    await runCase("negative values are treated as zero", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Negative");
      await createFigure(page, "Смола");
      await setFields(page, {
        "sla-volume": -5,
        "sla-price": -2,
        "sla-labor-hours": -1,
      });
      const total = await money(page, "sla-total");
      assert.ok(total >= 0, `total must not be negative: ${total}`);
      await page.close();
    });

    await runCase("project state survives reload", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Сохранённый проект");
      await createFigure(page, "Сохранённая фигурка");
      await setFields(page, { "sla-volume": 33, "sla-price": 2 });
      await page.waitForTimeout(700);
      await page.reload({ waitUntil: "load" });
      await page.waitForTimeout(300);
      assert.ok(
        await page.locator('[data-testid="project-list"] li', { hasText: "Сохранённый проект" }).count(),
        "project did not survive reload",
      );
      assert.ok(
        await page.locator('[data-testid="figure-list"] li', { hasText: "Сохранённая фигурка" }).count(),
        "figure did not survive reload",
      );
      assert.equal(await readValue(page, "sla-volume"), "33");
      await page.close();
    });

    await runCase("project reports", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Отчёт");
      await createFigure(page, "Смола");
      await setFields(page, {
        "sla-volume": 40,
        "sla-price": 2,
        "sla-waste": 10,
        "sla-amort": 0,
        "sla-print-hours": 0,
        "sla-power": 0,
        "sla-kwh": 0,
        "sla-alcohol": 0,
        "sla-cleaning": 0,
        "sla-labor-hours": 0,
        "sla-rate": 0,
        "sla-file": 0,
        "sla-margin": 0,
      });
      await createFigure(page, "Пластик", "fdm");
      await setFields(page, {
        "fdm-weight": 50,
        "fdm-price": 1.5,
        "fdm-waste": 0,
        "fdm-print-hours": 0,
        "fdm-power": 0,
        "fdm-kwh": 0,
        "fdm-amort-hour": 0,
        "fdm-labor-hours": 1,
        "fdm-rate": 100,
        "fdm-file": 0,
        "fdm-margin": 0,
      });
      await page.locator('[data-testid="show-report"]').click();
      assertClose(await money(page, "report-cost"), 263, "report cost");
      assertClose(await money(page, "report-price"), 263, "report price");
      assertClose(await money(page, "report-profit"), 0, "report profit");
      assertClose(await money(page, "friends-total"), 163, "friends total");

      await page.locator('[data-testid="report-client"]').click();
      assertClose(await money(page, "client-total"), 263, "client total");
      assert.equal(await page.locator('[data-testid="report-cost"]').isVisible(), false);
      await page.locator('[data-testid="report-friends"]').click();
      assertClose(await money(page, "friends-total"), 163, "friends total again");
      await page.close();
    });

    await runCase("bulk margin applies to every figure", async () => {
      const page = await newPage();
      await openFresh(page, indexUrl);
      await createProject(page, "Bulk");
      await createFigure(page, "Смола");
      await setFields(page, { "sla-margin": 10 });
      await createFigure(page, "Пластик", "fdm");
      await setFields(page, { "fdm-margin": 50 });

      await page.locator('[data-testid="bulk-edit"]').click();
      await page.locator('[data-testid="bulk-param"]').selectOption("margin");
      await page.locator('[data-testid="bulk-value"]').fill("20");
      await page.locator('[data-testid="bulk-apply"]').click();
      await page.waitForTimeout(100);

      await openFigure(page, "Смола");
      assertClose(Number(await readValue(page, "sla-margin")), 20, "SLA margin");
      await openFigure(page, "Пластик");
      assertClose(Number(await readValue(page, "fdm-margin")), 20, "FDM margin");
      await page.close();
    });

    await runCase("mobile viewport has no horizontal overflow", async () => {
      const page = await newPage();
      await page.setViewportSize({ width: 390, height: 844 });
      await openFresh(page, indexUrl);
      await createProject(page, "Мобильный");
      await createFigure(page, "Смола");
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth + 1,
      );
      assert.equal(overflow, false, "page must not scroll horizontally at 390px");
      assert.ok(await page.locator('[data-testid="sla-total"]').isVisible());
      await page.close();
    });

    const shot = async (name, width, height) => {
      const page = await newPage();
      await page.setViewportSize({ width, height });
      await openFresh(page, indexUrl);
      await createProject(page, "Демо");
      await createFigure(page, "Эльф 75 мм");
      await page.screenshot({
        path: path.join(screenshotsDir, `${name}.png`),
        fullPage: true,
      });
      await page.close();
    };
    await runCase("desktop screenshot", () => shot("desktop", 1440, 900));
    await runCase("mobile screenshot", () => shot("mobile", 390, 844));

    tests.push({
      name: "no external network requests",
      ok: externalRequests.length === 0,
      error: externalRequests.length ? externalRequests.join(", ") : undefined,
    });
    tests.push({
      name: "no browser console errors",
      ok: consoleErrors.length === 0,
      error: consoleErrors.length ? consoleErrors.join("; ") : undefined,
    });
  } finally {
    await context.close();
    await browser.close();
  }

  const failed = tests.filter((test) => !test.ok);
  return {
    ok: failed.length === 0,
    passed: tests.length - failed.length,
    total: tests.length,
    tests,
    consoleErrors,
    externalRequests,
    screenshots: {
      desktop: path.join(screenshotsDir, "desktop.png"),
      mobile: path.join(screenshotsDir, "mobile.png"),
    },
  };
}

async function main() {
  const args = process.argv.slice(2);
  const workdir = args[args.indexOf("--workdir") + 1];
  const out = args[args.indexOf("--out") + 1];
  const screenshots = args.includes("--screenshots")
    ? args[args.indexOf("--screenshots") + 1]
    : path.join(out || HERE, "screenshots");
  if (!workdir || !out) {
    console.error(
      "usage: node 3d-print-quote.mjs --workdir <dir> --out <result.json> [--screenshots <dir>]",
    );
    process.exit(2);
  }
  const result = await runAcceptance({ workdir, screenshotsDir: screenshots });
  await fs.mkdir(path.dirname(out), { recursive: true });
  await fs.writeFile(out, JSON.stringify(result, null, 2) + "\n", "utf8");
  process.stdout.write(JSON.stringify(result) + "\n");
  process.exit(result.ok ? 0 : 1);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  main().catch((error) => {
    console.error(error.stack || error);
    process.exit(1);
  });
}
