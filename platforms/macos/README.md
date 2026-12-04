# macOS (experimental)

**English** | [Русский](README.ru.md)

This path serves models natively with Metal. Docker on macOS cannot access the
GPU, so the model server must not run in a container.

## What works

- `llama-swap` and `llama-server` installed with Homebrew.
- The scanner runs with the host Python and renders the same `llama-swap.yaml`.
- `GET /v1/models`, `/ui`, `/running` and the activity database work as on
  Linux and Windows.
- Device fit uses unified memory (`memory_model: unified`).

## What is not automated yet

- The monitoring stack needs a macOS-specific compose override: Prometheus,
  Grafana, Loki and Alloy run in Docker, but they must scrape the native
  `llama-swap` on `host.docker.internal:8080` and the native scanner on
  `host.docker.internal:9095`.
- The native scanner's dashboard defaults to the compose hostnames
  `http://prometheus:9090` and `http://loki:3100`. For the published
  monitoring containers, start it with `PROMETHEUS_URL=http://127.0.0.1:9090`
  and `LOKI_URL=http://127.0.0.1:3100`; otherwise the model and Activity
  sections still work and the graph/log sections report the backend as
  unavailable.
- Desktop shortcuts use an Automator app or an alias; no installer is shipped.
- Autostart uses `launchd`; no unit is shipped.

## Manual start

```bash
brew install llama.cpp llama-swap
python3 -m venv .venv
.venv/bin/pip install -r core/scanner/requirements.txt

# One scan. MODELS_MOUNT must be the real host path because the model server
# runs natively.
MODELS_MOUNT="$HOME/models" \
  .venv/bin/python core/scanner/scan.py \
  --models-dir "$HOME/models" \
  --config-dir "$PWD/config" \
  --resources config/resources.json \
  --binary "$(brew --prefix)/bin/llama-server" \
  --once

# Run llama-swap in the foreground.
llama-swap -config config/llama-swap.yaml -listen 0.0.0.0:8080
```

Create `config/resources.json` with `memory_model: unified`, the total unified
memory, and an accelerator whose `memory_total_bytes` is the same pool. The
scanner then fits models against shared memory instead of a separate VRAM
budget.

## Status

Treat this as a starting point, not a supported deployment. Linux and Windows
are the tested paths.
