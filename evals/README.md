# Model evals

**English** | [Русский](README.ru.md)

A local, sequential evaluation of Model Depot models. Each model gets a fresh
workspace, one `SPEC.md`, and no history from a previous run. The model builds
the page; a hidden Playwright suite checks the result.

This is a benchmark harness, not part of the control service.

## Current spec

`specs/3d-print-quote/SPEC.md` builds a small project calculator, not a single
form: projects and figures, SLA and FDM modes, material presets, bottle/spool
price helpers, full cost breakdown, project reports and a bulk margin edit.
Projects persist in `localStorage`, so the page still runs from `file://` with
no server and no network.

`evals/fixtures/reference` is a known-good implementation of the same spec. It
is used only to smoke-test the harness; models never receive it.

## Requirements

- Node.js 20+.
- Chrome or Microsoft Edge (Playwright uses the installed browser via
  `EVAL_BROWSER_CHANNEL`, default `chrome`).
- A running Model Depot with `/v1` and `/metrics` reachable.
- `MODEL_DEPOT_API_KEY` in the environment or in `evals/.env`.

## Setup

```bash
cd evals
npm install
cp .env.example .env
# edit .env: MODEL_DEPOT_API_KEY and, if needed, URLs
```

`npm install` installs `playwright-core` only; it does not download browsers.
Set `EVAL_BROWSER_CHANNEL=msedge` on Windows if Chrome is absent.

## Run

One model, one cycle:

```bash
node run.mjs --models llamacpp/inkling-2-mini --cycles 1
```

All five supported models:

```bash
node run.mjs \
  --models llamacpp/cyber-tiel-coder-35b-a3b,llamacpp/gemma-4-e4b-it,llamacpp/inkling-2-mini,llamacpp/qwen3.8-27b,llamacpp/swift-qwen3.8-27b \
  --cycles 1
```

Useful options:

```text
--timeout-min 30       per-model timeout
--out evals/runs/id    output directory
--tariff-rub-kwh 5     electricity tariff for the cost estimate
--hardware-rub-hour 0  optional machine amortization rate
--no-unload            do not unload models before each run
--keep-temp            keep temporary workspaces
```

Models run **sequentially**: Model Depot is built for one loaded model at a
time. Do not parallelize the runner.

## What happens per model

1. Unload the current model and wait for `/running` to become empty.
2. Create a fresh temp directory outside the repository; copy only `SPEC.md`.
3. Run `opencode run --model <id>` with a new session (`--continue` and
   `--session` are never used).
4. Sample `llamaswap_gpu_*` metrics every second.
5. Stop the agent, wait for Activity rows, and run the hidden Playwright suite.
6. Copy the output, screenshot, logs and result into `evals/runs/<run-id>/`.
7. Move to the next model.

The agent does not see this harness, the acceptance suite, or previous runs.
`evals/fixtures/reference` is a known-good page used only to smoke-test the
harness; models never receive it.

## Output

```text
evals/runs/<run-id>/
  summary.html       # cards, screenshots, metrics
  summary.md
  results.json
  models/<model>-cycle-N/
    workdir/         # exactly what the model built
    screenshots/
      desktop.png
      mobile.png
    agent.log
    acceptance.log
    result.json
```

Open `summary.html` in a browser, or open a model's
`workdir/index.html` directly.

## Metrics

### Quality

- `passed / total` acceptance checks and `pass_rate`;
- console errors;
- external network requests;
- desktop and mobile screenshots.

The agent's own self-check is useful for its workflow, but only the hidden suite
decides pass/fail.

### Speed

- `wallSeconds`;
- `coldStartSeconds` (from `cold` to `hot`);
- `firstAgentTextMs` (first assistant text event minus agent start; not model TTFT);
- agent steps and tool calls;
- tokens per second from Activity when available.

### Tokens

`input`, `output`, `reasoning`, `cacheRead`, `cacheWrite` from OpenCode JSON
events, plus the same aggregates from llama-swap Activity. Tokens are recorded,
but they are a work measure, not a local cost model.

### Compute and cost

The runner samples:

- `llamaswap_gpu_power_draw_watts`
- `llamaswap_gpu_util_percent`
- `llamaswap_gpu_memory_used_bytes`
- `llamaswap_cpu_util_percent`
- `llamaswap_memory_used_bytes`

It reports:

- `gpuWh = ∫ power dt`;
- `vramGibSeconds`;
- average GPU utilization and peak VRAM;
- optional `energyRub = kWh × tariff`;
- optional `hardwareRub = hours × rate`;
- `costPerPassedTestRub` and `timePerPassedTestSeconds`.

Cost is an estimate from GPU power draw, not a cloud-provider price. For full
machine power, add a wall meter or a configured baseline for CPU/system power.
Do not compare models on tokens alone.

## Adding a spec

Create `specs/<name>/SPEC.md` with:

- entry point and allowed files;
- exact formula/behavior;
- stable `data-testid` attributes;
- validation rules;
- acceptance criteria.

Then add a hidden acceptance suite under `acceptance/` and pass
`--spec specs/<name>/SPEC.md`. Keep concrete test values out of the spec so a
model cannot hardcode them.

## Limitations

- Models with a context below the OpenCode system prompt plus tools cannot
  build a page; `llamacpp/ornith-1.5-9b` (16K) is intentionally not in the
  default list.
- Browser screenshots require Chrome/Edge and a display-capable Playwright
  install.
- The run is sequential and can take tens of minutes per cycle.
- The private OpenCode server receives `MODEL_DEPOT_API_KEY` through its
  environment. Logs and copied outputs are scrubbed, but a shell-capable model
  could read the process environment. Use a dedicated key if that matters.
