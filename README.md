# Model Depot

**English** | [Русский](README.ru.md)

> Single-host model depot for llama.cpp.

A portable, self-hosted model depot: one OpenAI-compatible endpoint that starts
models on demand, keeps exactly one loaded, unloads idle models, discovers new
GGUF files automatically, and exposes metrics and a dashboard.

```
                 ┌──────────────────────────────────────────┐
  OpenCode ─────▶│  llama-swap :8080                        │
  any OpenAI     │    ├─ llama-server  (gpu model)          │
  client         │    └─ llama-server  (cpu model)          │
                 └──────────────▲───────────────────────────┘
                                │ config
                 ┌──────────────┴───────────────────────────┐
                 │  control :9095  dashboard + scanner +    │
                 │  inventory + Activity + Prometheus SD    │
                 └──────────────▲───────────────────────────┘
                                │
                 Prometheus ── Grafana ── Loki ── Alloy
```

<a href="docs/assets/diagrams/en/01-context.png"><img src="docs/assets/diagrams/en/01-context.png" alt="System context" width="100%"></a>

*System context. [Editable source](docs/DIAGRAMS.md).*

## What it does

- **On-demand lifecycle.** A request for a model starts its `llama-server`;
  switching to another model unloads the previous one. Idle models unload after
  a TTL.
- **Filesystem discovery.** Drop a GGUF into `MODELS_DIR/<model-id>/` and it
  appears in `/v1/models` within a minute. No hand-written model list.
- **Fit by facts, not guesses.** The scanner reads GGUF metadata and real file
  sizes, computes the KV cache, and picks `gpu`, `cpu`, `streamed` (MoE experts
  from RAM) or `too_big` against the machine's actual VRAM/RAM.
- **A second engine, opt-in.** `engine: strata` in `overrides.yaml` hands a
  mixture-of-experts model to Strata; everything else stays on llama.cpp.
- **One endpoint.** `http://host:8080/v1`, `/v1/models`, `/ui`, `/running`,
  `/metrics`.
- **One dashboard.** Open `http://host:9095/` for overview, models, activity,
  engine controls, graphs, PromQL/LogQL explore, logs, a streaming text
  playground and diagnostics. Every section stays on the same origin;
  Prometheus and Loki are read through the control service, so Grafana and the
  llama-swap UI are optional. Graphs and logs need the monitoring profile.
- **Observability.** Prometheus, Grafana, Loki and Alloy under an optional
  compose profile; per-model llama.cpp metrics through `/upstream`.

### Request lifecycle

<a href="docs/assets/diagrams/en/14-sequence-cold-start.png"><img src="docs/assets/diagrams/en/14-sequence-cold-start.png" alt="Cold start and swap" width="100%"></a>

*Cold start and swap. [Editable source](docs/DIAGRAMS.md).*

## Screenshots

Captured from a real Windows 11 + RTX 4070 deployment.

| Playground | Models |
| --- | --- |
| ![Playground](docs/assets/screenshots/dashboard-playground.jpg) | ![Models](docs/assets/screenshots/dashboard-models.jpg) |
| **Engine controls** | **Metrics and model state timeline** |
| ![Engine](docs/assets/screenshots/dashboard-engine.jpg) | ![Metrics](docs/assets/screenshots/dashboard-metrics.jpg) |

These are the main sections of the unified control dashboard. The complete set
is available at `http://HOST:9095/`; the browser does not need to open Grafana
or the llama-swap UI.

## Supported platforms

| Platform | Runtime | Status |
| --- | --- | --- |
| Windows 11 + NVIDIA (Docker Desktop) | `docker` | reference target |
| Linux + NVIDIA (Docker Engine) | `docker` | supported |
| Linux + AMD (Docker Engine) | `docker` | supported, Vulkan image |
| macOS Apple Silicon | `native` | experimental (Metal, no Docker GPU) |

See [docs/PLATFORMS.md](docs/PLATFORMS.md).

## Quick start (Windows 11)

```powershell
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

Full step-by-step guide, including Docker memory and OpenCode:
[docs/INSTALL.md](docs/INSTALL.md).

`bootstrap.ps1` installs WSL2 and Docker Desktop if they are missing, verifies
GPU passthrough, resolves the image digest, generates `.env`, starts the stack,
and creates desktop shortcuts. Add `-Verify` to run the acceptance checks once at
least one model is present. Reboots may be required; the script resumes itself
with a scheduled task.

Then add a model:

```text
D:\llm\models\qwen3-14b\Qwen3-14B-Q4_K_M.gguf
```

Run `.\platforms\windows\server.ps1 refresh`, or wait for the scanner. Check
`http://localhost:8080/v1/models`, `http://localhost:8080/ui` and the unified
dashboard at `http://localhost:9095/`.

## Quick start (Linux)

```bash
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
./platforms/linux/bootstrap.sh --models-dir /srv/models
```

Full guide for all platforms: [docs/INSTALL.md](docs/INSTALL.md).

## Commands

Windows (`platforms/windows/server.ps1`) and Linux
(`platforms/linux/server.sh`) expose the same verbs:

| Command | Action |
| --- | --- |
| `start` | start the core stack (and monitoring if enabled) |
| `stop` | stop according to `STOP_SCOPE` |
| `status` | containers, loaded model, links |
| `refresh` | rescan models, refresh resource snapshot |
| `doctor` | preflight checks with actionable errors |
| `preflight <id>` | check one model without loading it; exit 2 on refusal |
| `verify` | acceptance tests: models, cold start, swaps, memory |
| `install-shortcuts` | desktop shortcuts (Windows/Linux) |

On Windows, `server.ps1 stop-all -Force` is the explicit "free the machine"
action: it stops the compose stack, Docker Desktop, WSL, `windows_exporter` and
`wslservice` (the last two become `Manual`; UAC may be requested). It affects
other Docker projects; `STOP_SCOPE=stack` and plain `stop` do not.

## Model evals

`evals/` contains a sequential model benchmark: fresh workspace, one spec, a
hidden Playwright acceptance suite, token counts, GPU energy and cost estimates.
See [`evals/README.md`](evals/README.md).

## Ports

| Port | Service |
| --- | --- |
| 8080 | llama-swap: `/v1`, `/v1/models`, `/ui`, `/running` |
| 9095 | control: dashboard, health, readiness, state, inventory, metrics, preflight |
| 3000 | Grafana (monitoring profile) |
| 9090 | Prometheus (monitoring profile) |
| 3100 | Loki (monitoring profile) |
| 9182 | windows_exporter / node_exporter |

Only the API and control ports are meant for LAN access. `9095` has no
authentication, so never expose it to the internet.

<a href="docs/assets/diagrams/en/02-containers.png"><img src="docs/assets/diagrams/en/02-containers.png" alt="Container view" width="100%"></a>

*Container view: processes, mounted state and the optional monitoring profile. [Editable source](docs/DIAGRAMS.md).*

## Dashboard

`http://host:9095/` is the operator view. All links stay on the control origin:

| Section | Content |
| --- | --- |
| `/` | engine status, loaded model, counts, tokens, latest requests |
| `/models` | inventory, fit verdict, size, context, lifecycle state, last error |
| `/activity` | requests and tokens per model, recent requests from Activity |
| `/engine` | load/unload/pause/resume, profiles, hardware, engine logs |
| `/graphs` | GPU, requests, decode speed, duration, host and container charts; state timeline |
| `/explore` | arbitrary PromQL and LogQL range queries |
| `/logs` | container logs from Loki |
| `/playground` | streaming text chat with any runnable model |
| `/diagnostics` | readiness checks, resources, captures, same-origin endpoints |

`/metrics` remains the Prometheus scrape endpoint; the chart page is `/graphs`
so the two do not collide. The control process queries `PROMETHEUS_URL` and
`LOKI_URL` inside the compose network. When the `monitoring` profile is off,
the models, activity and diagnostics sections still work and the graph and log
sections say that Prometheus or Loki is unavailable.

The engine actions and the playground are unauthenticated and run with the
control service's API key. Keep `9095` on the LAN or VPN only, as for the rest
of the control surface.

<a href="docs/assets/diagrams/en/15-sequence-dashboard.png"><img src="docs/assets/diagrams/en/15-sequence-dashboard.png" alt="Dashboard read path" width="100%"></a>

*Dashboard read path: the browser talks only to the control origin. [Editable source](docs/DIAGRAMS.md).*

## Health and readiness

The control service on `:9095` separates liveness from readiness:

| Endpoint | Meaning |
| --- | --- |
| `/healthz`, `/v2/health/live` | liveness: the process answers |
| `/readyz`, `/v2/health/ready` | readiness: config rendered, first scan done, `API_KEY` set, llama-swap reachable |
| `/v2/models/<id>/ready` | 200 for a runnable model while the engine is up, 404 for an unknown ID, 503 when it does not fit or the engine is down |
| `/state` | observed lifecycle state per model: `cold`, `loading`, `hot`, `warm`, `unloading`, `failed` or `unavailable` |

`/healthz` always returns 200 while the process is alive. `/readyz` returns 200
with `{"ok": true}` or 503 with a stable `code` — `config_missing`,
`inventory_missing`, `auth_missing`, `engine_unavailable` — and the failing
`checks`. The engine probe has a 2-second timeout and the whole result is cached
for 2 seconds; local file checks are not network-bound.
Per-model readiness never loads the model: the depot is on-demand, so "runnable
and engine reachable" is the honest answer. The legacy `/health` stays as a
plain-text liveness alias.

Check `/readyz` before sending `/v1` traffic from an agent or probe. It is
advisory: llama-swap serves `/v1` on its own and is not gated by the control
service.

`/state` refines loaded/unloaded into a lifecycle: `loading` while llama-swap
starts a model, `hot` after a request or while it is newly ready, `warm` after
`hot_window_seconds` of idleness, `unloading` during a stop, `cold` when TTL has
unloaded it, `failed` after a failed load, and `unavailable` when the engine is
down or the model does not fit. The same state is in `/inventory`, the control
dashboard, `llm_model_state`, and the Grafana state timeline.

<a href="docs/assets/diagrams/en/16-state-machine.png"><img src="docs/assets/diagrams/en/16-state-machine.png" alt="Lifecycle state machine" width="100%"></a>

*Observed lifecycle state machine. [Editable source](docs/DIAGRAMS.md).*

## Adding a model

```text
models/
  qwen3-14b/
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml          # optional
  inkling-2-mini/
    inkling-2-mini-IQ2_XXS.gguf
```

`overrides.yaml`:

```yaml
name: Qwen3 14B
device: auto            # auto | gpu | cpu | hybrid
context: 16384          # pin the context instead of auto-fitting
tools: true             # enable --jinja and advertise tool support
kv_cache: q8_0
flags: ["--flash-attn"]
ttl: 1800
```

See [docs/ADDING-A-MODEL.md](docs/ADDING-A-MODEL.md).

## Security

- `/v1` is protected by `API_KEY` (Bearer token).
- The port is meant for LAN/VPN only. Do not expose it to the internet.
- `.env` holds secrets and is gitignored.
- The control container writes generated config; it does not need the Docker
  socket for the default feature set.

## Layout

```
core/          OS-neutral: compose, scanner, monitoring, OpenCode config
platforms/     host adapters: windows / linux / macos
scripts/       check.py, the local pre-PR check (no hosted CI)
config/        defaults.yaml (committed), generated files (gitignored)
docs/          platform matrix, model guide, troubleshooting
```

## Versioning

The current version is stored in [`VERSION`](VERSION); the history is in
[`CHANGELOG.md`](CHANGELOG.md). Every pull request bumps the SemVer value and
adds a matching section to both changelog languages.
`scripts/check.py --base origin/main` rejects a version that did not move.
There are no git tags or separate release workflow: the version file and the
changelog section are the release record.

## License

MIT. See [`LICENSE`](LICENSE).

## Documentation languages

Documentation is maintained in English and Russian. **An agent changing a guide
must update both files in the same commit**; English is canonical. There is no
automated freshness check: keeping both versions current is the agent's
responsibility.

## Roadmap

Items are numbered in the order we intend to build them.
[docs/BACKLOG.md](docs/BACKLOG.md) repeats that order with the upstream
mechanism each one borrows (`llama.cpp --fit`, KServe V2 health, llama-swap
limits, Ollama `keep_alive`).

- Preflight with machine-readable refusal
- `/readyz` and structured logs
- Log and capture hygiene
- Explicit lifecycle states and a thermal roster
- Desired state vs observed state
- Hard limits and admission control
- Operation slot / single-writer lock
- Param profiles over one artifact
- Entity spine and refcount together with profiles
- Startup reconciliation and garbage collection
- p50/p99 benchmarks and a leak/containment drill
- No-network by default, configurable
- Fuzz the GGUF parser

See [docs/BACKLOG.md](docs/BACKLOG.md) for the full design notes.

## Documentation

- [docs/INSTALL.md](docs/INSTALL.md) — installation guide for Windows, Linux and macOS.
- [docs/PLATFORMS.md](docs/PLATFORMS.md) — platform matrix and host adapters.
- [docs/ADDING-A-MODEL.md](docs/ADDING-A-MODEL.md) — directory layout, overrides.
- [docs/STRATA-TEST.md](docs/STRATA-TEST.md) — test plan: Strata against llama.cpp on the same files.
- [docs/MONITORING.md](docs/MONITORING.md) — Prometheus, Grafana, Loki, per-model metrics.
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — OOM, slow loads, tools.
- [docs/DIAGRAMS.md](docs/DIAGRAMS.md) — architecture diagrams: C4, classes, components, deployment, profiles and behavior.
- [CHANGELOG.md](CHANGELOG.md) — released versions and changes.
- [AGENTS.md](AGENTS.md) — runbook for an agent operating the server.
