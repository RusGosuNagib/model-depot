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
    Math.abs(actual - expected) <= 0.011,
    `${label}: expected ${expected.toFixed(2)}, got ${actual}`,
  );
}

async function readText(page, testId) {
  return page.locator(`[data-testid="${testId}"]`).innerText();
}

async function calculate(page, values) {
  await page.locator('[data-testid="material"]').selectOption(values.material);
  await page.locator('[data-testid="weight"]').fill(String(values.weight));
  await page.locator('[data-testid="hours"]').fill(String(values.hours));
  await page.locator('[data-testid="quantity"]').fill(String(values.quantity));
  await page.locator('[data-testid="post"]').fill(String(values.post));
  await page.locator('[data-testid="margin"]').fill(String(values.margin));
  await page.locator('[data-testid="calculate"]').click();
  await page.waitForTimeout(50);
}

async function totalOf(page) {
  const text = await readText(page, "total");
  assert.ok(text.includes("₽"), `total must contain ₽: ${JSON.stringify(text)}`);
  return parseAmount(text);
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

    await runCase("PLA formula and breakdown", async () => {
      const page = await newPage();
      await page.goto(indexUrl);
      await calculate(page, {
        material: "pla",
        weight: 100,
        hours: 5,
        quantity: 2,
        post: 10,
        margin: 20,
      });
      assertClose(await totalOf(page), 990, "total");
      assertClose(parseAmount(await readText(page, "material-cost")), 250, "material");
      assertClose(parseAmount(await readText(page, "machine-cost")), 125, "machine");
      assertClose(parseAmount(await readText(page, "post-cost")), 37.5, "post");
      assertClose(parseAmount(await readText(page, "margin-cost")), 165, "margin");
      await page.close();
    });

    await runCase("PETG formula without extras", async () => {
      const page = await newPage();
      await page.goto(indexUrl);
      await calculate(page, {
        material: "petg",
        weight: 250,
        hours: 8,
        quantity: 1,
        post: 0,
        margin: 0,
      });
      assertClose(await totalOf(page), 950, "total");
      await page.close();
    });

    await runCase("ABS rounding and quantity", async () => {
      const page = await newPage();
      await page.goto(indexUrl);
      await calculate(page, {
        material: "abs",
        weight: 50,
        hours: 2,
        quantity: 3,
        post: 25,
        margin: 15,
      });
      assertClose(await totalOf(page), 905.63, "total");
      assertClose(parseAmount(await readText(page, "margin-cost")), 118.13, "margin");
      await page.close();
    });

    await runCase("invalid input is rejected", async () => {
      const page = await newPage();
      await page.goto(indexUrl);
      await page.locator('[data-testid="material"]').selectOption("pla");
      await page.locator('[data-testid="weight"]').fill("-1");
      await page.locator('[data-testid="hours"]').fill("5");
      await page.locator('[data-testid="quantity"]').fill("1");
      await page.locator('[data-testid="post"]').fill("10");
      await page.locator('[data-testid="margin"]').fill("20");
      await page.locator('[data-testid="calculate"]').click();
      await page.waitForTimeout(50);
      assert.ok(
        await page.locator('[data-testid="error"]').isVisible(),
        "error element must be visible",
      );
      const total = await readText(page, "total");
      assert.ok(!/\d/.test(total), `total must not contain a price: ${total}`);
      await page.close();
    });

    await runCase("mobile viewport has no horizontal overflow", async () => {
      const page = await newPage();
      await page.setViewportSize({ width: 390, height: 844 });
      await page.goto(indexUrl);
      await calculate(page, {
        material: "pla",
        weight: 100,
        hours: 5,
        quantity: 2,
        post: 10,
        margin: 20,
      });
      const overflow = await page.evaluate(
        () => document.documentElement.scrollWidth > window.innerWidth + 1,
      );
      assert.equal(overflow, false, "page must not scroll horizontally at 390px");
      assert.ok(await page.locator('[data-testid="total"]').isVisible());
      await page.close();
    });

    // Capture the two states a human reviewer needs.
    const shot = async (name, width, height) => {
      const page = await newPage();
      await page.setViewportSize({ width, height });
      await page.goto(indexUrl);
      await calculate(page, {
        material: "pla",
        weight: 100,
        hours: 5,
        quantity: 2,
        post: 10,
        margin: 20,
      });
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
