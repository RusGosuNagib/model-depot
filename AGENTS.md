# Agent runbook — Model Depot

**English** | [Русский](AGENTS.ru.md)

You are operating a model depot on a host that runs llama-swap. Follow this
document; do not improvise around it.

## Goal

One OpenAI-compatible endpoint at `http://<host>:8080/v1` where:

- a request starts the requested model on demand;
- only one model is loaded at a time;
- idle models unload after the configured TTL;
- GGUF files dropped into `MODELS_DIR/<model-id>/` are discovered automatically;
- the inventory and fit decision are computed from the real files and real
  hardware, never from a hardcoded list.

## Hard rules

1. **Never commit generated or machine-specific files:** `.env`, `models/`,
   `config/llama-swap.yaml`, `config/inventory.json`, `config/resources.json`,
   `config/api_key`, `config/data/`, `core/monitoring/prometheus/targets/*.yml`.
2. **Never edit `config/llama-swap.yaml` by hand.** Change
   `MODELS_DIR/<id>/overrides.yaml` or `config/defaults.yaml`, then `refresh`.
3. **Never expose `/v1` or port `9095` to the internet.** `9095` has no auth and
   serves `/inventory` and `/preflight`; LAN or VPN only.
4. **Keep the API key enabled.** `bootstrap` writes it to `.env` and
   `config/api_key`; do not start the stack with an empty `API_KEY`.
5. **Keep `STOP_SCOPE=stack`** on shared machines. `docker`/`all` stop Docker
   Desktop and WSL and affect other projects.
6. **One model at a time.** Do not enable a second simultaneous model or raise
   `max_loaded_models` unless the operator asks.
7. **Pin images.** `bootstrap` resolves a digest into `.env`; keep it.
8. **Documentation is bilingual.** English is canonical; update the Russian pair
   in the same commit. See the section below.
9. **Keep request captures off outside debugging.** Captures contain prompt and
   completion text. Enable them only with `CAPTURE_BUFFER_MB` plus
   `CAPTURE_RETENTION_HOURS`, and turn them back off when finished.
10. **Bump the version and changelog before every PR.** Update `VERSION` and add
    the matching section to `CHANGELOG.md` and `CHANGELOG.ru.md`.
    `python3 scripts/check.py --base origin/main` rejects a version that did
    not move.

## Documentation is bilingual

Every documentation change is made in both languages in the same commit. English
is canonical; translate it into Russian rather than rewriting the English from
the Russian. There is no automated checker, so review the pair before committing.

| English | Russian |
| --- | --- |
| `README.md` | `README.ru.md` |
| `AGENTS.md` | `AGENTS.ru.md` |
| `docs/PLATFORMS.md` | `docs/PLATFORMS.ru.md` |
| `docs/ADDING-A-MODEL.md` | `docs/ADDING-A-MODEL.ru.md` |
| `docs/STRATA-TEST.md` | `docs/STRATA-TEST.ru.md` |
| `docs/MONITORING.md` | `docs/MONITORING.ru.md` |
| `docs/TROUBLESHOOTING.md` | `docs/TROUBLESHOOTING.ru.md` |
| `docs/BACKLOG.md` | `docs/BACKLOG.ru.md` |
| `docs/DIAGRAMS.md` | `docs/DIAGRAMS.ru.md` |
| `docs/INSTALL.md` | `docs/INSTALL.ru.md` |
| `platforms/macos/README.md` | `platforms/macos/README.ru.md` |
| `CHANGELOG.md` | `CHANGELOG.ru.md` |

A guide that is not listed here still keeps its `*.ru.md` sibling in sync.

## Versioning

`VERSION` holds the SemVer value for the whole repository. Before opening a
pull request, bump it and add `## [x.y.z] - YYYY-MM-DD` as the first released
section of `CHANGELOG.md` and `CHANGELOG.ru.md`.

- PATCH: fixes, documentation and tests with no new capability.
- MINOR: a new backward-compatible capability.
- MAJOR: a breaking API, configuration or on-disk layout change.

`core/scanner/tests/test_version.py` fails when the latest changelog section
does not match `VERSION`. `scripts/check.py --base <ref>` fails when `VERSION`
is not greater than the base branch. The version and the changelog
section are the release record; do not create git tags or a separate release
workflow for them.

## Working agreement

- Work on a branch and open a PR; do not push to `main`.
- Run `python3 scripts/check.py` before the PR: add `--base origin/main` for the
  version comparison and `--image` for the control image build. There is no
  hosted CI; the script runs the unit tests, the version/changelog check,
  YAML/JSON validation, JavaScript and shell syntax, shellcheck, compose config
  and PowerShell parsing. It never starts the stack, loads a model or touches a
  GPU.
- Keep `*.sh`, `*.ps1`, YAML and JSON as LF. `.gitattributes` enforces it;
  CRLF scripts fail in containers with `\r: command not found`.

## Repo map

- `core/scanner/scan.py` — the only Python entrypoint. `--once` scans and
  renders; `--serve` scans once, then serves `/healthz`, `/readyz`, the KServe
  aliases `/v2/health/{live,ready}` and `/v2/models/<id>/ready`, `/metrics`,
  `/inventory`, `/state`, `/preflight/<id>`, the `/api/*` dashboard JSON and the
  page routes `/`, `/models`, `/activity`, `/engine`, `/graphs`, `/explore`,
  `/logs`, `/playground`, `/diagnostics`. The control container runs
  `--serve --interval 60`.
- `core/scanner/webui.py` and `core/scanner/static/` — the unified dashboard
  shell and assets. `/metrics` stays the Prometheus scrape endpoint; charts are
  `/graphs`. The control process proxies Prometheus and Loki queries so the
  browser uses one origin.
- `core/scanner/gateway.py` — HTTP clients for llama-swap, Prometheus and Loki.
  Engine actions (`/api/engine/*`) and text chat (`/api/chat`) use the control
  API key; mutations require a same-origin `Origin` when a browser sends one.
- `core/scanner/health.py` — liveness/readiness checks with 2s timeouts and a
  2s cache. `core/scanner/logutil.py` — one-line JSON logs with redaction and
  request IDs. `core/scanner/lifecycle.py` — observed `cold`…`unavailable`
  states from `/running`, Activity and TTL, persisted in `/data/state.json`.
- `core/scanner/fit.py` — memory fit plus `ctx_min`/`ctx_max`,
  `need_bytes_*`, `budget_bytes`, stable `reason_code` and ordered
  `strategies` (`gpu` → `hybrid` → `cpu`).
- `core/scanner/preflight.py` — turns one inventory entry into the preflight
  object. `core/scanner/gguf_meta.py` — bounded GGUF header parser.
- `platforms/{windows,linux,macos}/` — host adapters. `*.ps1` require
  PowerShell 5.1; `bootstrap.ps1` re-launches itself with UAC.
- `config/defaults.yaml` — committed policy. Everything else under `config/`
  is runtime output. `evals/` is a standalone Node/Playwright model benchmark;
  it is not part of the control service or the pre-PR check.
- `compose.yaml` plus `compose.nvidia.yaml`/`compose.amd.yaml`; monitoring is
  the `monitoring` compose profile. `opencode/opencode.jsonc` is a static
  provider template: update its model list after `refresh`.
- `scripts/check.py` — the local pre-PR check. It replaces the hosted workflow:
  unit tests, byte-compilation, YAML/JSON validation, JavaScript and shell
  syntax, shellcheck, compose config and PowerShell parsing; `--image` also
  builds the control image. `--base <ref>` compares `VERSION` with a branch.
  `scripts/bench_endpoint.py` measures prefill, TTFT and decode for
  `docs/STRATA-TEST.md` against any OpenAI-compatible endpoint.
- `VERSION` and `CHANGELOG.md`/`CHANGELOG.ru.md` — the repository release
  version and its bilingual history; bump them before every PR.

The scanner is not an installable package. Modules import siblings by top-level
name (`from fit import ...`); run from `core/scanner` or set `PYTHONPATH`, or
tests fail with `ModuleNotFoundError`.

## Dev loop

```bash
python3 scripts/check.py                  # run what this machine has
python3 scripts/check.py --base origin/main
python3 scripts/check.py --image           # also builds the control image
cd core/scanner && python3 -m unittest tests.test_fit.FitTests.test_fits_gpu -v
```

On Windows use `python scripts\check.py`. The script lists skipped tools at the
end, so a machine without Docker, Node or shellcheck still runs the Python
tests. There is no Python formatter or linter config; do not invent one.

## How a scan and a request flow

- `scan_once` walks `MODELS_DIR` (one directory per model; split shards
  `*-00001-of-0000N.gguf` and `mmproj-*.gguf` stay with the model), parses
  metadata, runs `fit_model`, renders the llama-swap config atomically and
  writes the inventory.
- `too_big` and `error` models stay in the inventory but are omitted from
  llama-swap. `ctx_max` is the largest context that fits and may exceed the
  chosen `context`; `ctx_max: 0` means nothing fits. `reason_code` is stable.
- llama-swap watches the generated config; `/v1` stays on llama-swap. Control
  exposes only its own dashboard API, and `/api/chat` forwards a playground turn
  to `/v1/chat/completions` with the server key. `refresh` runs one scan
  immediately (Windows also rebuilds control).
- In `--serve` mode the control attempts its first scan before it starts
  listening, so `/healthz` is not gated by scan time. A liveness 200 alone does
  not prove that scan succeeded; `/readyz` reports `config_missing` or
  `inventory_missing` until it did. Readiness still waits for llama-swap:
  `/readyz` reports `engine_unavailable` until it answers.
- The scanner polls every 60s because inotify does not cross Docker bind mounts
  on Windows. Do not replace polling with a filesystem watcher.
- The control also refreshes lifecycle state every 5s from `/running`, the
  latest Activity row and TTL. It writes `/data/state.json` only on a transition
  (or a new Activity row). `hot_window_seconds` (default 300) separates `hot`
  from `warm`; only a successful load/request clears `failed`.
- `verify` calls `/preflight/<id>` first, then cold starts, swaps and the unload
  check. Stricter runs: `-Swaps 10` (Windows), `SWAPS=10 ... verify` (Linux).

<a href="docs/assets/diagrams/en/19-interaction-overview.png"><img src="docs/assets/diagrams/en/19-interaction-overview.png" alt="Runtime interaction overview" width="100%"></a>

*Runtime loops: startup, scan, state and HTTP. [Editable source](docs/DIAGRAMS.md)*

## Logs and captures

- Control logs are one JSON object per line. `Authorization`, `api_key`, `token`
  and `password` are redacted; request/response bodies and prompts are never
  logged. Docker keeps 20 MB × 3 files per service via `x-logging`.
- The generated llama-swap config sets `logToStdout: "proxy,http"` and
  `captureBuffer: 0`. Upstream engine output is not copied to stdout, and
  captures are off.
- Captures are opt-in: set `CAPTURE_BUFFER_MB` to a positive value and
  `CAPTURE_RETENTION_HOURS` (24 by default) in `.env`, then recreate control.
  The startup log has `op: startup` and `capture: on|off`; persisted captures
  go to `/data/metrics_captures.db` and older rows are pruned on each scan.
- After debugging set `CAPTURE_BUFFER_MB=0` and recreate control. Never paste
  captured prompts into logs, issues or PRs.

## Preflight

```powershell
.\platforms\windows\server.ps1 preflight qwen3-14b -Json
```

```bash
./platforms/linux/server.sh preflight qwen3-14b --json
```

Exit 0 means ok, 2 means refused, 1 means the control service is unreachable.
`GET /preflight/<id>` returns 200, 404 for `model_missing`, 409 for other
refusals. Suggestions are derived from the fit; nothing is loaded or unloaded.

## Deploy

### Windows 11

```powershell
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

If it asks for a reboot, reboot and log in: the scheduled task resumes. Then:

```powershell
.\platforms\windows\server.ps1 doctor
.\platforms\windows\server.ps1 verify
```

### Linux

```bash
./platforms/linux/bootstrap.sh --models-dir /srv/models
./platforms/linux/server.sh doctor
./platforms/linux/server.sh verify
```

## Add a model

1. Put a GGUF into `MODELS_DIR/<model-id>/`. One model per directory.
2. Keep split shards together. Vision models need `mmproj-*.gguf` alongside.
3. Add `overrides.yaml` for tools, CPU execution, a fixed context or extra
   flags. Supported keys: `name`, `engine` (`llama|strata`), `family` (Strata
   family selector), `strata_model` (Strata size name, e.g. `UD-IQ4_XS`),
   `device` (`auto|gpu|cpu|hybrid`), `context`, `kv_cache`,
   `tools`, `embeddings`, `rerank`, `ttl`, `gpu_layers`, `threads`, `no_mmap`,
   `n_cpu_moe`/`cpu_moe`, `flags`. `no_mmap` is opt-in and defaults to false:
   current llama.cpp builds reject `--no-mmap`; use
   `flags: ["--load-mode", "none"]` when a current build needs that behaviour.
   `engine: strata` is opt-in for MoE files; add `family` and `strata_model`.
   The `strata_cmd` template ships in `config/defaults.yaml`; see
   `docs/ADDING-A-MODEL.md`.
4. Run `refresh`; confirm the ID in `GET /v1/models` and with `preflight`.

## Acceptance criteria

Run `verify`. It must report:

- every runnable model is listed by `/v1/models` and passes preflight;
- cold start under 90 seconds per model (or the operator accepts the time);
- 10 consecutive swaps complete without OOM;
- `/running` is empty after `POST /api/models/unload`;
- memory is released (no stale `llama-server` processes);
- tool calling works for models with `tools: true`.

## Platform quirks

- **Windows:** Docker Desktop runs in the user session, so keep the user logged
  in and enable Docker Desktop auto-start at sign-in. The Docker/WSL VM RAM
  limit caps CPU models; set `%UserProfile%\.wslconfig` (`[wsl2] memory=...`)
  to about 80% of host RAM and run `wsl --shutdown`. `bootstrap -ConfigureMemory`
  is experimental. NTFS bind mounts are slow and inotify does not work; polling
  is deliberate. The reboot resume task logs to
  `%TEMP%\model-depot-bootstrap.log`; rerun bootstrap if Docker was not ready.
  `server.ps1 stop-all -Force` stops Docker Desktop, WSL, `windows_exporter`
  and `wslservice` (services become `Manual`, UAC may be requested); use it only
  when the operator wants the whole machine freed. `start` restarts
  `wslservice` as needed. Use forward slashes in `MODELS_DIR`.
- **Linux:** install `nvidia-container-toolkit` for NVIDIA. Do not run the
  stack as root on shared hosts. `server.sh install-service` adds systemd.
- **macOS:** experimental. Docker cannot use Metal, so `llama-swap` and
  `llama-server` run natively and Docker is monitoring-only. Follow
  `platforms/macos/README.md`.

## When something fails

- **Model will not load:** `GET /logs/stream/upstream`, then
  `docs/TROUBLESHOOTING.md`.
- **OOM:** read `reason_code` and `strategies` in `config/inventory.json`;
  lower `context`, reduce `gpu_layers`, or set `device: cpu`.
- **New model does not appear:** check the scanner logs
  (`docker compose logs control`), the directory name, the `.gguf` extension
  and whether the verdict is `too_big`/`error`.
- **Slow cold start:** see the NTFS bind-mount section in
  `docs/TROUBLESHOOTING.md`.
- **`/readyz` is 503:** read `code` and the failing `checks`
  (`curl http://HOST:9095/readyz`). `config_missing`/`inventory_missing` mean
  the scan has not finished, `auth_missing` means `API_KEY` is empty,
  `engine_unavailable` means llama-swap is down. The compose healthcheck gate
  uses `/healthz` on purpose: `/readyz` probes llama-swap, so gating llama-swap
  on it would deadlock start-up.
- **A model is `failed` or `unavailable`:** read `last_error` in
  `curl http://HOST:9095/state`. `engine_unavailable` means the engine is down;
  a fit `reason_code` means the model does not fit; any other text is the last
  load/request error. A successful load or request clears `failed`.

## Do not

- Do not write a model list by hand.
- Do not edit or commit generated config.
- Do not enable a second model to "make it faster".
- Do not disable the API key.
- Do not run the stack as `root` on Linux hosts shared with other users.
