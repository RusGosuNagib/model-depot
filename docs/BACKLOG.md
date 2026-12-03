# Backlog and design notes

**English** | [Русский](BACKLOG.ru.md)

This document holds candidate improvements for the model depot. The short list
in the README is only an index; this file records enough detail to implement an
item without re-discovering the reasoning. Nothing here is a release commitment.
Unless a note says otherwise, items are independent.

Each note follows the same shape: problem, behavior, design, failure modes,
acceptance, open questions. The notes are numbered in the order we intend to
build them, so the list is a plan rather than a bag of identifiers.

## Order of work

The order follows dependencies rather than novelty: diagnostics first, then
observability and safety, then lifecycle and the mutation model, then deployment
features, then hardening. Each row repeats the note number and names the
upstream mechanism worth copying instead of inventing.

| # | Item | Copy from | Takeaway |
| --- | --- | --- | --- |
| 1 | [Preflight with machine-readable refusal](#1-preflight-with-machine-readable-refusal) | llama.cpp `--fit`, `--fit-ctx`, `--fit-target`; GPUStack `gguf-parser-go` | Report a context and memory range (`ctx_min`/`ctx_max`, `need_bytes_min`/`need_bytes_max`) instead of one verdict; derive codes and suggestions from an ordered strategy list (`gpu` → `partial` → `cpu` → refused) |
| 2 | [`/readyz` and structured logs](#2-readyz-and-structured-logs) | KServe V2 protocol; llama-swap `healthCheckTimeout`, `sendLoadingState` | Add `/v2/health/live`, `/v2/health/ready` and per-model ready; the `starting` progress and progress-based deadline move to item 4 |
| 3 | [Log and capture hygiene](#3-log-and-capture-hygiene) | llama.cpp `--log-prompts-dir` (opt-in), Docker log rotation | Prompts stay off unless an explicit capture flag is set; redact `Authorization`; replace default rotation with size and age caps |
| 4 | [Explicit lifecycle states](#4-explicit-lifecycle-states-and-a-thermal-roster) | LocalAI `/backend/monitor`; `ollama ps` | Use a state enum and per-component memory breakdown; invalidate a stopped deployment's timers so a late timeout cannot kill its replacement |
| 5 | [Desired state vs observed state](#5-desired-state-vs-observed-state) | Ollama `keep_alive` and preload; llama-swap `POST /api/models/pause` | `desired: always` is preload plus `keep_alive: -1`; `pause` unloads everything and rejects requests until resumed |
| 6 | [Admission control](#6-hard-limits-and-admission-control) | llama-swap `globalConcurrencyLimit`; Ollama `OLLAMA_MAX_QUEUE` | A shared semaphore rejects with 429 immediately; only an explicit bulk queue is bounded and returns 503 with `Retry-After` |
| 7 | [Operation slot](#7-operation-slot--single-writer-lock) | OS advisory lock (our own design) | One lock file with pid, host, operation and `started_at` plus an OS-level exclusive lock; read-only commands skip it; stale detection by host and PID |
| 8 | [Param profiles](#8-param-profiles-over-one-artifact) | llama-swap profiles (`/api/profiles`) | Render profiles as separate entries over one file; the llama-swap profile switch can later select a whole route set without regenerating the config |
| 9 | [Entity spine](#9-entity-spine-and-refcount-with-profiles) | LocalAI Activity; OCI digests (Ramalama) as a reference only | Keep an operation journal (`queued`/`running`/`failed` with reasons) and rebuild observed state from it; refcount artifacts instead of copying weights |
| 10 | [Reconciliation and GC](#10-startup-reconciliation-and-garbage-collection) | LocalAI Activity | Idempotent cleanup with dry-run and an allowlist; never delete weights without an explicit `prune` |
| 11 | [Benchmarks](#11-p50p99-benchmarks-and-a-leakcontainment-drill) | GPUStack Auto Tune; Triton Model Analyzer | Treat the run as a constrained search for the highest concurrency that meets the latency budget; write observed VRAM back and warn in `doctor` when it drifts from the prediction |
| 12 | [No-network by default](#12-no-network-by-default-configurable) | llama.cpp `--offline`; Ollama `OLLAMA_NO_CLOUD` | One switch maps to engine flags and an internal Docker network; `doctor` proves that egress is blocked |
| 13 | [Fuzz the GGUF parser](#13-fuzz-the-gguf-parser) | llama.cpp `--check-tensors` | Upstream has no GGUF fuzz target; `--check-tensors` is only a deep check for a suspect file, so the property tests stay ours |

What not to copy: multi-model concurrency by default (llama.cpp `--models-max 4`,
Ollama `OLLAMA_MAX_LOADED_MODELS`), Kubernetes routing stacks (llm-d, NVIDIA
Dynamo), cloud fallbacks and OCI model stores. They either break the
one-model-at-a-time invariant or duplicate the plain directory layout.

Primary sources checked: llama.cpp `tools/server/README.md` and
`--help`; llama-swap `docs/config.example.yaml` and `config-schema.json`;
the Ollama FAQ; LocalAI backend monitor and Activity docs; the GPUStack
scheduler; the KServe V2 protocol; Triton Model Analyzer; Ramalama.

## 1. Preflight with machine-readable refusal

**Problem.** A model can fail at load time with an opaque engine error. Users and
agents need to know before acting whether a deployment can run, and if not, why.

**Behavior.** A preflight command and API answer for one model or profile. It
checks that the file and shards exist, that GGUF metadata parses, that the fit
fits VRAM or RAM, that the engine is reachable, that the port is free, that auth
is configured when required, that the profile is valid, and that `desired` does
not conflict with the current policy. It has no side effects.

```json
{
  "model": "qwen3-14b-32k",
  "ok": false,
  "code": "vram_insufficient",
  "message": "needs 12.4 GiB, budget 11.2 GiB",
  "details": {"need_bytes": 13314398617, "budget_bytes": 12025908428, "context": 32768},
  "suggestions": ["context: 16384", "kv_cache: q4_0", "device: cpu"]
}
```

**Design.** `server.ps1 preflight <id> --json` and `server.sh preflight <id>
--json` call the control service; `GET /preflight/<id>` returns the same object.
Stable codes: `model_missing`, `gguf_invalid`, `vram_insufficient`,
`ram_insufficient`, `engine_unavailable`, `config_invalid`, `port_conflict`,
`auth_missing`, `profile_invalid`, `desired_conflict`. Exit code 0 for `ok`,
2 for a refusal. The dashboard and agents consume the JSON; humans get a short
table.

The fit publishes a range, not a single number. `ctx_min` is the floor the
engine may pick (`--fit-ctx`, 4096 by default), `ctx_max` is the largest context
that fits today, and `need_bytes_min`/`need_bytes_max` follow from them. This
mirrors llama.cpp's own `--fit` calculation, so a pinned `context` and an
automatic one can be compared. Suggestions come from the same ordered strategy
list (`gpu` → `partial` → `cpu`), so a refusal names the next viable step
instead of a generic "too big".

**Failure modes.** The resource snapshot may be stale; preflight uses budgets
(total minus reserve), not instantaneous free memory. A concurrent load can
invalidate the answer, so the loader must check again. Suggestions must be
derived from the same fit calculation, not hardcoded.

**Acceptance.** The JSON schema is stable and documented; preflight never loads
or unloads anything; every refusal names a code and at least one actionable
suggestion; `verify` uses preflight before its cold-start loop.

**Open questions.** Should preflight estimate the expected cold-start time from
historical benchmarks? Optional.

## 2. `/readyz` and structured logs

**Problem.** `/health` only says the process is alive. An agent needs to know
whether the depot can actually serve: config rendered, scanner finished, engine
reachable, auth configured. Logs are unstructured and hard to query.

**Behavior.** `/healthz` is liveness; `/readyz` returns 200 only when every
dependency is ready and 503 with a reason otherwise. Logs are JSON with
timestamp, level, component, operation, model and request ID, and never contain
secrets.

```json
{"ts":"2026-12-03T12:00:00Z","level":"info","component":"control","op":"scan","models":3,"duration_ms":42}
```

**Design.** The control HTTP server exposes both endpoints. Readiness checks
have short timeouts and are cached for a few seconds. A request ID is accepted
from `X-Request-ID` or generated. `doctor` and agent probes use `/readyz`, not
`/healthz`. The compose gate for llama-swap stays on `/healthz`: `/readyz`
probes llama-swap, so gating its start on readiness would deadlock. The same
object answers the KServe V2 aliases —
`/v2/health/live`, `/v2/health/ready` and `/v2/models/<id>/ready` — so existing
clients and probes work without a custom adapter. A model that is loading
reports `starting` with progress, and the load deadline restarts on progress so
a slow but live load is not killed; that lifecycle reporting lands with item 4,
not with readiness itself.

**Failure modes.** A startup race can report ready before the first scan; a
dependency that hangs can stall the check; log volume can grow. Use timeouts,
cache the result and rotate logs.

**Acceptance.** `/readyz` is 503 before the first scan and 200 after; killing
llama-swap turns it to 503; every log line parses as JSON; no secret appears in
logs.

**Open questions.** Whether readiness should include the loaded model count or
only dependencies. Proposal: dependencies only.

## 3. Log and capture hygiene

**Problem.** Request/response captures and verbose logs can store prompts,
outputs and secrets. They also grow without bound.

**Behavior.** Captures are off by default. Logs never include request bodies,
authorization headers or file contents. Access logs are optional. Debug
captures are opt-in, time-limited and clearly announced. Rotation and retention
are configured, not left to defaults.

```yaml
captureBuffer: 0
logToStdout: "proxy,http"
```

**Design.** The generated llama-swap config sets `captureBuffer: 0` and a
conservative `logToStdout`. The control logger redacts `Authorization`,
`api_key` and similar fields. Docker logging uses size rotation. Activity keeps
token counts, timings and status codes, never prompt text. Enabling captures
requires an explicit environment flag and a retention period.

**Failure modes.** An operator enables captures for debugging and forgets them;
a third-party engine logs prompts; disk fills; a crash leaves captures on disk.
Startup should report whether captures are enabled.

**Acceptance.** A default install writes no prompt or response text under
`/data`; enabling captures requires an explicit flag; bearer tokens are redacted
in logs; retention deletes old captures.

**Open questions.** Whether to support encrypted captures for debugging. Not
planned.

## 4. Explicit lifecycle states and a thermal roster

**Problem.** Loaded/unloaded is too coarse. The dashboard cannot distinguish a
model that is starting from one that is ready and serving, ready but idle, or
failed. TTL behavior is implicit.

**Behavior.** Every deployment has one observed state: `cold` (configured, not
loaded), `loading`, `hot` (ready and used within `hot_window`), `warm` (ready,
idle longer than `hot_window` but inside TTL), `unloading`, `failed` (last load
failed) or `unavailable` (engine or container is down). `state_since` and
`last_error` are exposed.

**Design.** The control service derives state from llama-swap `/running`, the
last request timestamp in the Activity database, and the configured TTL. State
is persisted in `config/data/state.json` so a restart does not lose `failed`
reasons. LocalAI's backend monitor is the reference shape: a numeric state
(`ready`, `busy`, `error`) and a per-component memory breakdown. A stopped
deployment must also drop its watchdog timers and eviction state, so a late
timeout cannot shut down its replacement. Prometheus gets
`llm_model_state{model,state}=1` and
`llm_model_last_activity_timestamp_seconds`. The dashboard shows a state
timeline. `/v1/models` metadata gains `state`.

**Failure modes.** A crashed control service can leave stale state; startup
reconciliation fixes it. A model may be `ready` with no requests yet: count it
as `hot` until `hot_window` expires. Clock changes should use monotonic time for
windows and wall time only for display.

**Acceptance.** A request moves a model to `hot` within five seconds; after TTL
it passes through `warm` to `cold`; a failed load shows `failed` with a reason;
the dashboard shows the transitions.

**Open questions.** Default `hot_window` (proposal: five minutes) and whether it
is configurable per model.

## 5. Desired state vs observed state

**Problem.** Starting and stopping is imperative. After a reboot, a crash or an
agent action, the system can drift: the stack is up but an important model is
not, or a model that should stay cold is loaded.

**Behavior.** Each deployment has `desired: auto | always | never`. `always`
means preload on startup and keep warm; `never` means never load automatically;
`auto` means load on request. The stack itself has a desired state: `up` after
`start`, `down` after `stop`. A reconciler compares desired with observed and
acts, with backoff and without thrashing.

```yaml
# overrides.yaml
desired: always
```

**Design.** The control service runs a reconcile loop every 15 seconds. It reads
desired state from the rendered config, observed state from the roster, and
acquires the operation lock before acting. A load failure is retried with
exponential backoff and recorded; it is not retried forever. Manual `stop` sets
the stack desired state to `down` and pauses reconciliation until `start`.

`always` is preload, not a second scheduler: send an empty request (or call the
engine's load endpoint) and pin the model with `keep_alive: -1`. `never` means
the model is never autoloaded. `stop` maps to llama-swap's
`POST /api/models/pause`, which unloads everything and rejects inference until
resumed.

**Failure modes.** Two `always` models conflict with one-at-a-time; `doctor`
must reject that configuration unless `max_loaded_models` is raised. A missing
model file keeps `always` in `failed` with a clear reason. A crash loop must not
pin the GPU; backoff caps at several minutes.

**Acceptance.** Killing the llama-swap container leads to the `always` model
being loaded again; a `never` model stays unloaded; `auto` is untouched; the
loop never flaps between load and unload; `doctor` reports conflicting desired
states.

**Open questions.** Should `stop` clear model desired states or only the stack
state? Proposal: only the stack state.

## 6. Hard limits and admission control

**Problem.** "One model at a time" does not limit concurrent requests. A burst
can queue forever, exhaust memory or make latency unpredictable.

**Behavior.** Per-model and global concurrency limits, a bounded queue, request
timeouts and a clear rejection policy. Over-limit requests get HTTP 429 with
`Retry-After` instead of an unbounded wait. Request body size and max tokens can
be capped.

```yaml
limits:
  max_concurrent_requests: 4
  max_queue: 8
  request_timeout_seconds: 600
  per_model_concurrency: 1
```

**Design.** llama-swap already supports `concurrencyLimit` and
`globalConcurrencyLimit`; the scanner emits them from policy. The control
service exposes queue depth and rejection metrics. Admission happens before a
cold load is triggered, so a rejected request does not start a model. Future
per-key quotas reuse the same gate. The global limit is one shared semaphore
that answers 429 immediately, not a hidden queue. If a bounded queue is enabled
for bulk jobs, a full queue returns 503 with `Retry-After`.

**Failure modes.** Client retry storms; unfairness between models; websocket
sessions counting as one long request; per-profile limits interacting with
global limits.

**Acceptance.** N+1 simultaneous requests produce a documented mix of served and
429 responses; no OOM; queue depth and rejects are visible in metrics; a
rejected request never starts a model.

**Open questions.** Default policy: reject with 429 rather than queue, because
OpenCode retries. Keep the queue for explicit bulk jobs only.

## 7. Operation slot / single-writer lock

**Problem.** The scanner, `start`, `stop`, `verify`, `reconcile` and an agent can
mutate the same files or the same stack at the same time. That can produce a
half-written config, two competing swaps or a confusing failure.

**Behavior.** At most one mutating operation runs at a time. Read-only commands
(`status`, `preflight`, `doctor`) do not take the lock. A second mutating command
either waits with a timeout or fails immediately with the lock owner and age.

```json
{"pid": 1234, "host": "server", "operation": "refresh", "started_at": "2026-12-03T12:00:00Z"}
```

**Design.** A lock file at `config/data/operation.lock` holds the metadata, and
an OS-level exclusive lock on the same file provides the actual mutual
exclusion. The platform scripts acquire the lock around `start`, `stop`,
`refresh`, `verify` and `reconcile`; the scanner takes it around the atomic
config write. Stale locks are detected by host and PID and can be removed with
`--force-unlock`. The lock is released on exit and on error.

**Failure modes.** A crash leaves a stale file; PID reuse can fool a naive check;
network filesystems may not honour the lock; Windows file locking differs from
Linux. Do not use the lock on NFS. Nested acquisition must be rejected or
re-entrant by the same process.

**Acceptance.** Two concurrent `refresh` runs produce one success and one clear
wait/fail message; no partial `llama-swap.yaml` is ever observed; `doctor` can
report a stale lock; `stop` waits for an in-flight render.

**Open questions.** Start with one global lock; per-model locks can come later if
parallel loads become a requirement.

## 8. Param profiles over one artifact

**Problem.** One GGUF can be useful at several context sizes, KV-cache types and
offload settings. Today one model directory produces exactly one llama-swap
entry, so comparing a 16k/q8 build with a 32k/q4 build means duplicating the
weights on disk or rewriting `overrides.yaml` by hand.

**Behavior.** `overrides.yaml` gains a `profiles` list. Each profile is a
deployment of the same artifact with its own parameters. A directory without
`profiles` behaves as it does now: one deployment. Profile IDs become suffixes:
`qwen3-14b` + `16k` becomes `qwen3-14b-16k`.

```yaml
profiles:
  - id: 16k
    name: Qwen3 14B (16k)
    context: 16384
    kv_cache: q8_0
  - id: 32k
    name: Qwen3 14B (32k, CPU)
    context: 32768
    kv_cache: q4_0
    device: cpu
```

**Design.** Top-level keys are defaults for every profile; profile keys win.
The scanner runs the fit calculation once per profile, so one profile can be
`gpu` and another `cpu` or `too_big`. All profiles render `-m` pointing at the
same file. The inventory lists one artifact and N deployments. `/v1/models`
metadata carries `artifact_id`, `profile`, `context`, `device` and `verdict`.
Model IDs must stay unique; duplicate profile IDs are a configuration error.

**Failure modes.** A profile that does not fit is omitted from llama-swap but
still appears in the inventory with its verdict and reason. A changed file
invalidates every profile at once. A missing shard or `mmproj` affects all
profiles. TTL is per profile.

**Acceptance.** One GGUF plus two profiles produces two entries in
`/v1/models`; each loads and answers; switching between them is a normal swap;
the inventory shows one artifact with `ref_count: 2`; no weights are duplicated.

**Open questions.** Should artifact identity use a content hash or
`size+mtime`? Default to `size+mtime`; make a hash opt-in.

## 9. Entity spine and refcount with profiles

**Problem.** With profiles, one file backs several deployments. Deleting or
updating that file can silently break deployments, and inventory needs a stable
identity that is not just a directory name.

**Behavior.** The inventory separates four entities: an artifact (the file set
and its identity), a deployment (artifact plus profile parameters), an alias
(a client-facing name) and the abstract model. Artifacts carry `ref_count`.
Deleting weights is blocked while any deployment references them; `prune`
supports `--dry-run` and requires confirmation.

```json
{
  "artifacts": {
    "qwen3-14b-7f3a": {"path": "/models/qwen3-14b/model.gguf", "size": 9000000000, "ref_count": 2}
  },
  "deployments": {
    "qwen3-14b-16k": {"artifact": "qwen3-14b-7f3a", "context": 16384},
    "qwen3-14b-32k": {"artifact": "qwen3-14b-7f3a", "context": 32768}
  },
  "aliases": {"qwen3-14b": "qwen3-14b-16k"}
}
```

**Design.** Artifact identity defaults to a stable string built from normalized
path, size and mtime; an optional SHA-256 can be enabled for strong pinning. The
scanner builds the spine on every scan and writes it to `inventory.json`.
`prune` removes only unreferenced artifacts and never touches a running
deployment. Aliases are rendered as llama-swap aliases or separate entries.

**Failure modes.** A file changed while a deployment is loaded: the artifact
identity changes and the deployment is marked `stale` until reload. Hardlinks
and copies may share content but not identity. Case-insensitive filesystems can
collapse two paths into one.

**Acceptance.** One artifact with three profiles reports `ref_count: 3`; prune
is refused while it is referenced; after removing the profiles, prune deletes
the file only with confirmation; aliases resolve to the intended deployment.

**Open questions.** Whether the default identity should include an inode or only
path, size and mtime. Proposal: path, size and mtime.

## 10. Startup reconciliation and garbage collection

**Problem.** Crashes and reboots leave debris: one-off containers, temporary
config files, stale locks, partial downloads and old logs. Over time this wastes
disk and confuses the next start.

**Behavior.** On start and on every reconcile, the control service performs an
idempotent cleanup: remove stopped one-off containers belonging to this project,
remove `.tmp` files older than a threshold, clear stale locks, detect partial
downloads and leave them alone, check for orphan `llama-server` processes, and
apply log and capture retention. It never deletes a model file unless `prune`
was explicitly requested.

**Design.** Cleanup is a separate function with a dry-run mode and an allowlist
of paths and container labels. `docker compose up --remove-orphans` handles
containers; the control service handles files and locks. Every action is logged
with the path or resource and the reason. Age thresholds are configuration, not
magic numbers.

**Failure modes.** Deleting a file that is still being read; racing a download;
Windows file locks; removing a container another project owns. The allowlist and
project label checks prevent the last case.

**Acceptance.** Killing the control process with SIGKILL and restarting leaves no
stale lock and a valid regenerated config; an interrupted `.part` file is
ignored and reported; no one-off containers remain after `start`; the disk report
shows the reclaimed space.

**Open questions.** Default retention for logs, captures and temporary files.

## 11. p50/p99 benchmarks and a leak/containment drill

**Problem.** "It works" is not enough. Cold-start time, decode speed, memory
release and leak behaviour can regress silently.

**Behavior.** A benchmark command runs each selected model or profile several
times from cold, measures load time, time to first token, decode tok/s and peak
VRAM, and reports p50/p99. A leak drill unloads everything and verifies that no
process or VRAM is left behind. `verify` runs a configurable number of swaps and
records the same series.

```bash
server.sh bench --models qwen3-14b-16k --runs 5
```

**Design.** The control service drives the API, unloads between runs, reads
`nvidia-smi` or the platform equivalent, and writes `config/data/bench.json`.
Results are also exposed as Prometheus gauges. Conditions (driver version,
model, context, other GPU users) are recorded with the result. CI cannot run
GPU benchmarks; this is a local acceptance step. Observed peak VRAM and load
time are written back into the inventory and compared with the prediction;
`doctor` warns when the error exceeds a tolerance, which is how the fit stops
drifting. Treat the run as a constrained search (GPUStack Auto Tune, Triton
Model Analyzer): report the highest concurrency that meets the latency budget,
not only peak throughput.

**Failure modes.** Thermal throttling, other applications using the GPU, page
cache making later runs faster, and model variance can distort numbers. Report
medians, not means, and note the conditions.

**Acceptance.** The command prints a p50/p99 table and writes JSON; a leak drill
finds zero leftover processes and no VRAM held; `verify --swaps 10` passes; two
runs under the same conditions differ by less than the documented tolerance.

**Open questions.** Fixed prompt and output length for comparability; proposal:
a short deterministic prompt and 128 output tokens.

## 12. No-network by default, configurable

**Problem.** The model container has outbound internet access by default, even
though models do not need it. That is unnecessary attack surface. At the same
time, the operator may later want remote access from the internet, not only LAN.

**Behavior.** Network mode is explicit: `isolated` (default; no egress from the
model container), `lan` (reachable on the local network, no internet egress) or
`public` (remote access through an authenticated TLS reverse proxy). The API
must never be exposed directly to the internet.

```yaml
network:
  mode: isolated   # isolated | lan | public
```

**Design.** Docker networks separate the backend from the edge. `backend` is
internal and carries llama-swap, control and Prometheus. `edge` publishes the
API port. A reverse proxy (Caddy or Traefik) sits on both networks in `public`
mode and adds TLS, authentication and rate limits. Host exporters are scraped
over a separate network because an internal network has no route to the host.
`doctor` verifies that egress is blocked in `isolated` mode and that `public`
mode has TLS and auth.

**Failure modes.** Published ports on internal networks can behave differently
across Docker Desktop and Linux; `host.docker.internal` may be unreachable from
an internal network; IPv6 may bypass IPv4 assumptions; a proxy misconfiguration
can expose the backend. Each mode needs an acceptance test.

**Acceptance.** In `isolated` mode, a shell inside the llama-swap container
cannot reach the internet, while `/v1` still answers from the LAN; control and
Prometheus still scrape; in `public` mode the proxy requires TLS and
authentication; `doctor` fails if `public` is selected without them.

**Open questions.** Which reverse proxy to ship, and whether future model
downloads should use a domain allowlist.

## 13. Fuzz the GGUF parser

**Problem.** The scanner reads files that may be corrupt, truncated or hostile.
A parser bug could crash the control service, hang it or allocate unbounded
memory.

**Behavior.** The parser must reject malformed input with a typed error, never
hang, never allocate without a bound and never read outside the file. A fuzz
target and a regression corpus run locally and in a nightly CI job.

```bash
python -m tests.fuzz_gguf --iterations 10000
```

**Design.** Use Hypothesis for cross-platform property tests and optionally
Atheris for coverage-guided fuzzing on Linux. Seed with valid tiny GGUF files
produced by the test builder. Bound input size, string length and array counts;
enforce the existing `MAX_STRING_BYTES` and `MAX_KV_COUNT`. Any exception other
than `GGUFFormatError` is a bug.

**Failure modes.** Huge counts, nested arrays, invalid UTF-8, negative or
overflowing lengths, truncated headers, seek past EOF. Python integers do not
overflow, but seeks and allocations must still be bounded.

**Acceptance.** Ten thousand fuzz iterations complete without a crash, hang or
unbounded allocation; malformed files produce `GGUFFormatError`; the regression
corpus is committed; the nightly job is green.

**Open questions.** Whether to run Atheris in CI or only locally; Hypothesis is
the portable baseline.
