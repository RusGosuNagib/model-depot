#!/usr/bin/env node
/**
 * Sequential model evaluation runner.
 *
 * One model at a time, one fresh workspace per run. The model sees only
 * SPEC.md; the acceptance suite runs from this checkout, outside its workspace.
 */
import fs from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath, pathToFileURL } from "node:url";
import { runAcceptance } from "./acceptance/3d-print-quote.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DEFAULT_SPEC = path.join(HERE, "specs", "3d-print-quote", "SPEC.md");
const DEFAULT_MODELS = [
  "llamacpp/cyber-tiel-coder-35b-a3b",
  "llamacpp/gemma-4-e4b-it",
  "llamacpp/inkling-2-mini",
  "llamacpp/qwen3.8-27b",
  "llamacpp/swift-qwen3.8-27b",
];
const PROMPT = `Ты работаешь в пустом временном каталоге.
Прочитай SPEC.md и реализуй задачу.
Не читай и не изменяй файлы вне текущего каталога.
Не используй интернет, CDN и внешние зависимости.
Когда закончишь, самостоятельно проверь работу по критериям приёмки из
SPEC.md и заверши работу. Не добавляй тестовые файлы.`;

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function loadEnvFile() {
  const pathToEnv = path.join(HERE, ".env");
  try {
    const text = await fs.readFile(pathToEnv, "utf8");
    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      const at = trimmed.indexOf("=");
      if (at < 1) continue;
      const key = trimmed.slice(0, at).trim();
      let value = trimmed.slice(at + 1).trim();
      if (
        value.length >= 2 &&
        ((value.startsWith('"') && value.endsWith('"')) ||
          (value.startsWith("'") && value.endsWith("'")))
      ) {
        value = value.slice(1, -1);
      }
      if (process.env[key] === undefined) {
        process.env[key] = value;
      }
    }
  } catch (error) {
    if (error.code !== "ENOENT") throw error;
  }
}

function usage() {
  console.log(`usage: node run.mjs [options]

  --models a,b,c       model IDs; default: five Model Depot models
  --cycles N           cycles over the model list (default: 1)
  --timeout-min N      per-model timeout (default: 30)
  --out DIR            output directory (default: evals/runs/<run-id>)
  --run-id ID          run identifier (default: timestamp)
  --spec PATH          SPEC.md (default: eval spec)
  --api-url URL        llama-swap base URL (default: http://192.168.0.8:8080)
  --tariff-rub-kwh N   electricity tariff for the cost estimate (default: 5)
  --hardware-rub-hour N  optional machine amortization rate (default: 0)
  --no-unload          do not unload models before each run
  --keep-temp          keep the temporary workspaces
  --help               this text

Environment:
  MODEL_DEPOT_API_KEY  required (or evals/.env)
  MODEL_DEPOT_API_URL  default llama-swap URL
  EVAL_BROWSER_CHANNEL default chrome (chrome|msedge|chromium)
`);
}

function parseArgs(argv) {
  const options = {
    models: [],
    cycles: 1,
    timeoutMin: 30,
    out: null,
    runId: null,
    spec: DEFAULT_SPEC,
    apiUrl: process.env.MODEL_DEPOT_API_URL || "http://192.168.0.8:8080",
    tariffRubKwh: Number(process.env.EVAL_ENERGY_TARIFF_RUB_KWH || 5),
    hardwareRubHour: Number(process.env.EVAL_HARDWARE_RUB_HOUR || 0),
    unload: true,
    keepTemp: false,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    const next = () => {
      const value = argv[i + 1];
      if (value === undefined) throw new Error(`missing value for ${arg}`);
      i += 1;
      return value;
    };
    if (arg === "--help" || arg === "-h") {
      usage();
      process.exit(0);
    } else if (arg === "--models") {
      options.models.push(...next().split(",").map((m) => m.trim()).filter(Boolean));
    } else if (arg === "--cycles") {
      options.cycles = Math.max(1, Number(next()));
    } else if (arg === "--timeout-min") {
      options.timeoutMin = Math.max(1, Number(next()));
    } else if (arg === "--out") {
      options.out = path.resolve(next());
    } else if (arg === "--run-id") {
      options.runId = next();
    } else if (arg === "--spec") {
      options.spec = path.resolve(next());
    } else if (arg === "--api-url") {
      options.apiUrl = next().replace(/\/$/, "");
    } else if (arg === "--tariff-rub-kwh") {
      options.tariffRubKwh = Math.max(0, Number(next()));
    } else if (arg === "--hardware-rub-hour") {
      options.hardwareRubHour = Math.max(0, Number(next()));
    } else if (arg === "--no-unload") {
      options.unload = false;
    } else if (arg === "--keep-temp") {
      options.keepTemp = true;
    } else {
      throw new Error(`unknown option: ${arg}`);
    }
  }
  if (options.models.length === 0) options.models = [...DEFAULT_MODELS];
  options.models = [...new Set(options.models)];
  return options;
}

function slug(value) {
  return value.replace(/[^a-zA-Z0-9._-]+/g, "-").replace(/-{2,}/g, "-").replace(/^-|-$/g, "");
}

function nowId() {
  return new Date().toISOString().replace(/[:.]/g, "-").replace("T", "_").slice(0, 19);
}

function metricValues(text) {
  const values = new Map();
  for (const line of text.split(/\r?\n/)) {
    if (!line || line.startsWith("#")) continue;
    const match = line.match(
      /^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{[^}]*\})?\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)/,
    );
    if (!match) continue;
    const value = Number(match[2]);
    if (!Number.isFinite(value)) continue;
    if (!values.has(match[1])) values.set(match[1], []);
    values.get(match[1]).push(value);
  }
  return values;
}

function sumMetric(values, name) {
  const rows = values.get(name) || [];
  return rows.length ? rows.reduce((a, b) => a + b, 0) : null;
}

function avgMetric(values, name) {
  const rows = values.get(name) || [];
  return rows.length ? rows.reduce((a, b) => a + b, 0) / rows.length : null;
}

function integrate(samples, key, scale = 1) {
  let total = 0;
  for (let i = 1; i < samples.length; i += 1) {
    const a = samples[i - 1];
    const b = samples[i];
    if (a[key] === null || b[key] === null) continue;
    const dt = Math.max(0, (b.t - a.t) / 1000);
    total += (((a[key] + b[key]) / 2) * dt) / scale;
  }
  return total;
}

async function readJson(url, { apiKey, method = "GET", body } = {}) {
  const headers = {};
  if (apiKey) headers.Authorization = `Bearer ${apiKey}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(url, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) {
    throw new Error(`${method} ${url} -> HTTP ${response.status}`);
  }
  return response.json();
}

async function readText(url, { apiKey } = {}) {
  const headers = apiKey ? { Authorization: `Bearer ${apiKey}` } : {};
  const response = await fetch(url, {
    headers,
    signal: AbortSignal.timeout(20000),
  });
  if (!response.ok) {
    throw new Error(`GET ${url} -> HTTP ${response.status}`);
  }
  return response.text();
}

async function unloadAll(options, apiKey) {
  if (!options.unload) return;
  try {
    const response = await fetch(`${options.apiUrl}/api/models/unload`, {
      method: "POST",
      headers: { Authorization: `Bearer ${apiKey}` },
      signal: AbortSignal.timeout(20000),
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
  } catch (error) {
    console.warn(`[eval] unload failed: ${error.message}`);
    return;
  }
  for (let attempt = 0; attempt < 60; attempt += 1) {
    try {
      const running = await readJson(`${options.apiUrl}/running`, { apiKey });
      if (!running.running || running.running.length === 0) return;
    } catch {
      return;
    }
    await sleep(1000);
  }
  console.warn("[eval] model did not unload within 60s");
}

function sampleState(payload, modelId) {
  const running = payload.running || [];
  const model = running.find((item) => item.model === modelId);
  return model ? model.state : null;
}

async function startSampler(options, apiKey, modelId) {
  const samples = [];
  const start = Date.now();
  let coldStartMs = null;
  let stopped = false;
  let loop;
  const run = async () => {
    while (!stopped) {
      const t = Date.now();
      let metrics = null;
      let state = null;
      try {
        metrics = metricValues(await readText(`${options.apiUrl}/metrics`, { apiKey }));
      } catch (error) {
        console.warn(`[eval] metrics sample failed: ${error.message}`);
      }
      try {
        state = sampleState(
          await readJson(`${options.apiUrl}/running`, { apiKey }),
          modelId,
        );
      } catch (error) {
        console.warn(`[eval] state sample failed: ${error.message}`);
      }
      if (state === "hot" && coldStartMs === null) coldStartMs = t - start;
      samples.push({
        t,
        power: metrics ? sumMetric(metrics, "llamaswap_gpu_power_draw_watts") : null,
        gpuUtil: metrics ? avgMetric(metrics, "llamaswap_gpu_util_percent") : null,
        vramBytes: metrics ? sumMetric(metrics, "llamaswap_gpu_memory_used_bytes") : null,
        cpuUtil: metrics ? avgMetric(metrics, "llamaswap_cpu_util_percent") : null,
        memBytes: metrics ? avgMetric(metrics, "llamaswap_memory_used_bytes") : null,
        state,
      });
      await sleep(1000);
    }
  };
  loop = run();
  return {
    samples,
    get coldStartMs() {
      return coldStartMs;
    },
    async stop() {
      stopped = true;
      await loop;
      return { samples, coldStartMs, elapsedMs: Date.now() - start };
    },
  };
}

function parseAgentEvents(text) {
  const result = {
    sessionID: null,
    tokens: { input: 0, output: 0, reasoning: 0, cacheRead: 0, cacheWrite: 0 },
    steps: 0,
    toolCalls: 0,
    firstTextMs: null,
    events: 0,
  };
  for (const line of text.split(/\r?\n/)) {
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      continue;
    }
    result.events += 1;
    if (!result.sessionID && event.sessionID) result.sessionID = event.sessionID;
    if (event.type === "step_finish") {
      result.steps += 1;
      const tokens = event.part?.tokens;
      if (tokens) {
        result.tokens.input += tokens.input || 0;
        result.tokens.output += tokens.output || 0;
        result.tokens.reasoning += tokens.reasoning || 0;
        result.tokens.cacheRead += tokens.cache?.read || 0;
        result.tokens.cacheWrite += tokens.cache?.write || 0;
      }
    }
    if (
      String(event.type).toLowerCase().includes("tool") ||
      event.part?.type === "tool"
    ) {
      result.toolCalls += 1;
    }
    if (event.type === "text" && result.firstTextMs === null) {
      result.firstTextMs = event.timestamp;
    }
  }
  return result;
}

async function readActivity(options, apiKey, modelId, since) {
  const payload = await readJson(
    `${options.apiUrl}/api/metrics/activity?limit=500`,
    { apiKey },
  );
  const rows = (payload.data || []).filter(
    (row) =>
      row.model === modelId &&
      row.timestamp &&
      Date.parse(row.timestamp) >= since - 2000,
  );
  const totals = {
    requests: rows.length,
    input: 0,
    output: 0,
    cache: 0,
    reasoning: 0,
    durationMs: 0,
    promptPerSecond: null,
    tokensPerSecond: null,
  };
  let weightedPrompt = 0;
  let weightedDecode = 0;
  let weightPrompt = 0;
  let weightDecode = 0;
  for (const row of rows) {
    const tokens = row.tokens || {};
    totals.input += tokens.input_tokens || 0;
    totals.output += tokens.output_tokens || 0;
    totals.cache += tokens.cache_tokens || 0;
    totals.reasoning += tokens.reasoning_tokens > 0 ? tokens.reasoning_tokens : 0;
    totals.durationMs += row.duration_ms || 0;
    if (tokens.prompt_per_second > 0) {
      weightedPrompt += tokens.prompt_per_second * (tokens.input_tokens || 1);
      weightPrompt += tokens.input_tokens || 1;
    }
    if (tokens.tokens_per_second > 0) {
      weightedDecode += tokens.tokens_per_second * (tokens.output_tokens || 1);
      weightDecode += tokens.output_tokens || 1;
    }
  }
  if (weightPrompt) totals.promptPerSecond = weightedPrompt / weightPrompt;
  if (weightDecode) totals.tokensPerSecond = weightedDecode / weightDecode;
  return { rows, totals };
}

async function runAgent({ options, model, workdir, apiKey }) {
  await fs.mkdir(workdir, { recursive: true });
  await fs.copyFile(options.spec, path.join(workdir, "SPEC.md"));
  const startedAt = Date.now();
  // The model/agent does not need the control-plane key. Keep it out of the
  // child environment so a shell-reading agent cannot leak it into a log.
  // --standalone gives the eval its own server rooted at the empty workdir.
  // The shared service is rooted at the caller's project and would inject that
  // project's context into the model. The key is needed by the private server.
  const childEnv = {
    ...process.env,
    PWD: workdir,
    MODEL_DEPOT_API_KEY: apiKey,
  };
  const child = spawn(
    "opencode",
    [
      "run",
      "--standalone",
      "--model",
      model,
      "--auto",
      "--format",
      "json",
      "--title",
      `eval ${model}`,
      PROMPT,
    ],
    {
      cwd: workdir,
      env: childEnv,
      stdio: ["ignore", "pipe", "pipe"],
    },
  );
  let stdout = "";
  let stderr = "";
  child.stdout.on("data", (chunk) => {
    stdout += chunk.toString();
  });
  child.stderr.on("data", (chunk) => {
    stderr += chunk.toString();
  });
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    child.kill("SIGTERM");
    setTimeout(() => child.kill("SIGKILL"), 5000);
  }, options.timeoutMin * 60 * 1000);
  const exit = await new Promise((resolve, reject) => {
    child.on("error", reject);
    child.on("exit", (code, signal) => resolve({ code, signal }));
  });
  clearTimeout(timer);
  return {
    startedAt,
    finishedAt: Date.now(),
    exit,
    timedOut,
    stdout,
    stderr,
    events: parseAgentEvents(stdout),
  };
}

async function redactTree(root, secret) {
  if (!secret) return;
  const walk = async (dir) => {
    const entries = await fs.readdir(dir, { withFileTypes: true });
    for (const entry of entries) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        await walk(full);
      } else if (entry.isFile()) {
        const stat = await fs.stat(full);
        if (stat.size > 5 * 1024 * 1024) continue;
        const buffer = await fs.readFile(full);
        const text = buffer.toString("utf8");
        if (!text.includes(secret)) continue;
        await fs.writeFile(full, text.split(secret).join("[REDACTED]"), "utf8");
      }
    }
  };
  await walk(root);
}

async function fileStats(root) {
  let files = 0;
  let bytes = 0;
  let loc = 0;
  const walk = async (dir) => {
    const entries = await fs.readdir(dir, { withFileTypes: true });
    for (const entry of entries) {
      if (entry.name === "node_modules" || entry.name === ".git") continue;
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        await walk(full);
      } else if (entry.isFile()) {
        const stat = await fs.stat(full);
        files += 1;
        bytes += stat.size;
        if (/\.(html?|css|js|mjs|json|md|txt|svg)$/i.test(entry.name)) {
          const text = await fs.readFile(full, "utf8");
          loc += text.split(/\r?\n/).length;
        }
      }
    }
  };
  await walk(root);
  return { files, bytes, loc };
}

function costOf(metrics, acceptance, options) {
  const gpuWh = metrics.gpuWh || 0;
  const energyKwh = gpuWh / 1000;
  const energyRub = energyKwh * options.tariffRubKwh;
  const wallHours = (metrics.wallSeconds || 0) / 3600;
  const hardwareRub = wallHours * options.hardwareRubHour;
  const totalRub = energyRub + hardwareRub;
  const passed = acceptance.passed || 0;
  return {
    gpuWh: Number(gpuWh.toFixed(4)),
    energyKwh: Number(energyKwh.toFixed(6)),
    energyRub: Number(energyRub.toFixed(4)),
    hardwareRub: Number(hardwareRub.toFixed(4)),
    totalRub: Number(totalRub.toFixed(4)),
    costPerPassedTestRub: passed ? Number((totalRub / passed).toFixed(4)) : null,
    timePerPassedTestSeconds: passed
      ? Number(((metrics.wallSeconds || 0) / passed).toFixed(1))
      : null,
  };
}

async function evaluateOne({ options, apiKey, model, cycle, runDir, workRoot }) {
  const apiModelId = model.includes("/") ? model.slice(model.indexOf("/") + 1) : model;
  const modelSlug = `${slug(model)}-cycle-${cycle}`;
  const outDir = path.join(runDir, "models", modelSlug);
  const workdir = path.join(workRoot, modelSlug);
  await fs.mkdir(outDir, { recursive: true });
  console.log(`\n[eval] ${model} cycle ${cycle}`);
  if (options.unload) await unloadAll(options, apiKey);
  const sampler = await startSampler(options, apiKey, apiModelId);
  const agent = await runAgent({ options, model, workdir, apiKey });
  const sampling = await sampler.stop();
  const metrics = {
    wallSeconds: (agent.finishedAt - agent.startedAt) / 1000,
    coldStartSeconds:
      sampling.coldStartMs === null ? null : sampling.coldStartMs / 1000,
    firstAgentTextMs:
      agent.events.firstTextMs === null
        ? null
        : agent.events.firstTextMs - agent.startedAt,
    gpuWh: integrate(sampling.samples, "power", 3600),
    vramGibSeconds: integrate(sampling.samples, "vramBytes", 1024 ** 3),
    avgGpuUtil: null,
    peakVramGib: null,
    avgCpuUtil: null,
    samples: sampling.samples.length,
  };
  const gpuUtil = sampling.samples.map((sample) => sample.gpuUtil).filter((v) => v !== null);
  const vrams = sampling.samples.map((sample) => sample.vramBytes).filter((v) => v !== null);
  const cpuUtil = sampling.samples.map((sample) => sample.cpuUtil).filter((v) => v !== null);
  if (gpuUtil.length) metrics.avgGpuUtil = gpuUtil.reduce((a, b) => a + b, 0) / gpuUtil.length;
  if (vrams.length) metrics.peakVramGib = Math.max(...vrams) / 1024 ** 3;
  if (cpuUtil.length) metrics.avgCpuUtil = cpuUtil.reduce((a, b) => a + b, 0) / cpuUtil.length;

  await sleep(3000);
  let activity = { rows: [], totals: {} };
  try {
    activity = await readActivity(options, apiKey, apiModelId, agent.startedAt);
  } catch (error) {
    console.warn(`[eval] activity read failed: ${error.message}`);
  }

  const screenshotsDir = path.join(outDir, "screenshots");
  let acceptance;
  try {
    acceptance = await runAcceptance({
      workdir,
      screenshotsDir,
      browserChannel: process.env.EVAL_BROWSER_CHANNEL,
    });
  } catch (error) {
    acceptance = {
      ok: false,
      passed: 0,
      total: 0,
      tests: [{ name: "acceptance harness", ok: false, error: String(error) }],
      consoleErrors: [],
      externalRequests: [],
      screenshots: {},
    };
  }

  await redactTree(workdir, apiKey);
  await fs.cp(workdir, path.join(outDir, "workdir"), { recursive: true });
  const redact = (text) => text.split(apiKey).join("[REDACTED]");
  await fs.writeFile(
    path.join(outDir, "agent.log"),
    redact(agent.stdout + agent.stderr),
    "utf8",
  );
  await fs.writeFile(
    path.join(outDir, "acceptance.log"),
    JSON.stringify(acceptance, null, 2) + "\n",
    "utf8",
  );

  const stats = await fileStats(workdir);
  const cost = costOf(
    { gpuWh: metrics.gpuWh, wallSeconds: metrics.wallSeconds },
    acceptance,
    options,
  );
  const result = {
    runId: path.basename(runDir),
    model,
    cycle,
    status: agent.timedOut ? "timeout" : acceptance.ok ? "passed" : "failed",
    wallSeconds: Number(metrics.wallSeconds.toFixed(1)),
    coldStartSeconds:
      metrics.coldStartSeconds === null
        ? null
        : Number(metrics.coldStartSeconds.toFixed(1)),
    firstAgentTextMs: metrics.firstAgentTextMs,
    agent: {
      exitCode: agent.exit.code,
      signal: agent.exit.signal,
      timedOut: agent.timedOut,
      sessionID: agent.events.sessionID,
      steps: agent.events.steps,
      toolCalls: agent.events.toolCalls,
      tokens: agent.events.tokens,
      log: "agent.log",
    },
    activity: {
      requests: activity.totals.requests || 0,
      tokens: activity.totals,
    },
    compute: {
      gpuWh: Number(metrics.gpuWh.toFixed(4)),
      vramGibSeconds: Number(metrics.vramGibSeconds.toFixed(2)),
      avgGpuUtil: metrics.avgGpuUtil,
      peakVramGib: metrics.peakVramGib,
      avgCpuUtil: metrics.avgCpuUtil,
      samples: metrics.samples,
    },
    cost,
    quality: {
      passed: acceptance.passed,
      total: acceptance.total,
      passRate:
        acceptance.total > 0
          ? Number((acceptance.passed / acceptance.total).toFixed(3))
          : 0,
      tests: acceptance.tests,
      consoleErrors: acceptance.consoleErrors,
      externalRequests: acceptance.externalRequests,
    },
    files: stats,
    artifacts: {
      workdir: "workdir",
      screenshots: acceptance.screenshots,
      acceptance: "acceptance.log",
    },
  };
  await fs.writeFile(
    path.join(outDir, "result.json"),
    JSON.stringify(result, null, 2) + "\n",
    "utf8",
  );
  console.log(
    `[eval] ${model}: ${result.status} ${result.quality.passed}/${result.quality.total}, ` +
      `${result.wallSeconds}s, ${result.cost.gpuWh} Wh, ${result.cost.totalRub} RUB`,
  );
  return result;
}

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function coldLabel(result) {
  return result.coldStartSeconds === null ? "—" : `${result.coldStartSeconds}s`;
}

function summaryMarkdown(results, runId, options) {
  const lines = [
    `# Model Depot eval — ${runId}`,
    "",
    `Models: ${results.length}. Tariff: ${options.tariffRubKwh} RUB/kWh; hardware rate: ${options.hardwareRubHour} RUB/h.`,
    "",
    "| Model | Status | Tests | Wall | Cold | Tokens in/out | tok/s | GPU Wh | Cost ₽ | Cost/pass ₽ | Tools | LOC |",
    "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
  ];
  for (const result of results) {
    const tokens = result.agent.tokens;
    lines.push(
      `| ${result.model} | ${result.status} | ${result.quality.passed}/${result.quality.total} | ` +
        `${result.wallSeconds}s | ${coldLabel(result)} | ` +
        `${tokens.input}/${tokens.output} | ${result.activity.tokens.tokensPerSecond?.toFixed(2) ?? "—"} | ` +
        `${result.cost.gpuWh} | ${result.cost.totalRub} | ` +
        `${result.cost.costPerPassedTestRub ?? "—"} | ${result.agent.toolCalls} | ${result.files.loc} |`,
    );
  }
  lines.push(
    "",
    "`Cost` is an estimate from GPU power draw × electricity tariff plus optional hardware rate; it is not a cloud price.",
    "Tokens include prompt, output and cache; they are a work measure, not the local cost.",
  );
  return lines.join("\n") + "\n";
}

function summaryHtml(results, runId, options) {
  const cards = results
    .map((result) => {
      const base = `models/${slug(result.model)}-cycle-${result.cycle}`;
      const shot = result.artifacts.screenshots?.desktop
        ? `${base}/screenshots/desktop.png`
        : null;
      const tokens = result.agent.tokens;
      return `<article class="card">
  <h2>${esc(result.model)} <span class="status ${esc(result.status)}">${esc(result.status)}</span></h2>
  ${shot ? `<img src="${esc(shot)}" alt="screenshot ${esc(result.model)}">` : ""}
  <p><strong>${result.quality.passed}/${result.quality.total}</strong> tests · ${result.wallSeconds}s wall · cold ${coldLabel(result)}</p>
  <p>Tokens in/out: ${tokens.input}/${tokens.output} · ${result.activity.tokens.tokensPerSecond?.toFixed(2) ?? "—"} tok/s · GPU ${result.cost.gpuWh} Wh · peak VRAM ${result.compute.peakVramGib?.toFixed(1) ?? "—"} GiB · cost ${result.cost.totalRub} ₽</p>
  <p><a href="${esc(base)}/workdir/index.html">open result</a> · <a href="${esc(base)}/acceptance.log">acceptance log</a></p>
</article>`;
    })
    .join("\n");
  const rows = results
    .map(
      (result) =>
        `<tr><td>${esc(result.model)}</td><td>${esc(result.status)}</td>` +
        `<td>${result.quality.passed}/${result.quality.total}</td>` +
        `<td>${result.wallSeconds}s</td><td>${coldLabel(result)}</td>` +
        `<td>${result.agent.tokens.input}/${result.agent.tokens.output}</td>` +
        `<td>${result.activity.tokens.tokensPerSecond?.toFixed(2) ?? "—"}</td>` +
        `<td>${result.cost.gpuWh}</td><td>${result.cost.totalRub}</td>` +
        `<td>${result.cost.costPerPassedTestRub ?? "—"}</td>` +
        `<td>${result.agent.toolCalls}</td><td>${result.files.loc}</td></tr>`,
    )
    .join("\n");
  return `<!doctype html>
<html lang="ru">
<meta charset="utf-8">
<title>Model Depot eval — ${esc(runId)}</title>
<style>
  :root { color-scheme: dark; --bg:#111; --card:#1b1b1b; --line:#333; --text:#ddd; --muted:#888; --ok:#69db7c; --bad:#ff6b6b; --warn:#ffd43b; }
  body { margin: 2rem; font: 15px/1.45 system-ui, sans-serif; background: var(--bg); color: var(--text); }
  h1 { margin-top: 0; }
  .muted { color: var(--muted); }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 1rem; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 10px; padding: 1rem; }
  .card img { width: 100%; border-radius: 6px; border: 1px solid var(--line); margin: .5rem 0; }
  .status { float: right; font-size: 12px; padding: .2rem .5rem; border-radius: 999px; background: #333; }
  .status.passed { background: #1d3b25; color: var(--ok); }
  .status.failed, .status.timeout { background: #3b1d1d; color: var(--bad); }
  a { color: #7cc4ff; }
  table { border-collapse: collapse; width: 100%; margin-top: 2rem; }
  th, td { text-align: left; border-bottom: 1px solid var(--line); padding: .45rem .6rem; white-space: nowrap; }
  th { color: var(--muted); font-weight: 500; }
</style>
<h1>Model Depot eval — ${esc(runId)}</h1>
<p class="muted">Tariff ${options.tariffRubKwh} ₽/kWh · hardware ${options.hardwareRubHour} ₽/h · cost is a proxy, tokens are not a local cost model.</p>
<section class="cards">${cards}</section>
<h2>Summary</h2>
<table><thead><tr><th>Model</th><th>Status</th><th>Tests</th><th>Wall</th><th>Cold</th><th>Tokens in/out</th><th>tok/s</th><th>GPU Wh</th><th>Cost ₽</th><th>Cost/pass ₽</th><th>Tools</th><th>LOC</th></tr></thead><tbody>${rows}</tbody></table>
</html>`;
}

async function main() {
  await loadEnvFile();
  const options = parseArgs(process.argv.slice(2));
  const apiKey = process.env.MODEL_DEPOT_API_KEY;
  if (!apiKey) {
    throw new Error(
      "MODEL_DEPOT_API_KEY is missing; set it in the environment or evals/.env",
    );
  }
  const runId = options.runId || nowId();
  const runDir = options.out || path.join(HERE, "runs", runId);
  const workRoot = path.join(os.tmpdir(), "model-depot-evals", runId);
  await fs.mkdir(workRoot, { recursive: true });
  await fs.mkdir(runDir, { recursive: true });
  const results = [];
  try {
    for (let cycle = 1; cycle <= options.cycles; cycle += 1) {
      for (const model of options.models) {
        results.push(
          await evaluateOne({
            options,
            apiKey,
            model,
            cycle,
            runDir,
            workRoot,
          }),
        );
      }
    }
  } finally {
    if (!options.keepTemp) {
      await fs.rm(workRoot, { recursive: true, force: true });
    }
  }
  const resultsJson = JSON.stringify({ runId, results }, null, 2) + "\n";
  await fs.writeFile(path.join(runDir, "results.json"), resultsJson, "utf8");
  await fs.writeFile(
    path.join(runDir, "summary.md"),
    summaryMarkdown(results, runId, options),
    "utf8",
  );
  await fs.writeFile(
    path.join(runDir, "summary.html"),
    summaryHtml(results, runId, options),
    "utf8",
  );
  console.log(`\n[eval] summary: ${path.join(runDir, "summary.html")}`);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  main().catch((error) => {
    console.error(error.stack || error);
    process.exit(1);
  });
}

export { summaryHtml, summaryMarkdown, coldLabel };
