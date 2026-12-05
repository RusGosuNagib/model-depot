# Troubleshooting

**English** | [Русский](TROUBLESHOOTING.ru.md)

## A model does not appear in /v1/models

1. Check the directory name and that the file ends in `.gguf`.
2. Run `refresh` and read the scanner output.
3. Inspect the verdict in `config/inventory.json`. `too_big` and `error` models
   are deliberately excluded from llama-swap.
4. Check the container logs: `docker compose logs control`.
5. Incomplete `*.gguf.part` downloads are ignored by the scanner. Verify the
   download and remove the `.part` file; never rename a partial file to `.gguf`.

## Model fails to load (OOM)

- Open `GET /logs/stream/upstream` and look for `CUDA out of memory`.
- Lower `context` in `overrides.yaml`, reduce `gpu_layers`, or set
  `device: cpu`.
- On a 12 GB card, remember that the desktop and browser also use VRAM. The
  scanner reserves 768 MiB, but a game or a browser can take more.
- On Windows, CPU models share the Docker/WSL VM memory limit. Raise it in
  Docker Desktop -> Settings -> Resources, then restart the stack.

## Cold start is slow

- The model is read from a bind mount. On Windows, NTFS bind mounts go through
  a translation layer and can be slower than native disks.
- First try `flags: ["--no-mmap"]` for GPU models if load time is dominated by
  page faults. Measure before changing.
- Keep weights on an NVMe SSD. Do not put them on a network share.
- `ttl` controls how long a model stays warm. A longer TTL avoids repeated cold
  starts.

<a href="assets/diagrams/en/14-sequence-cold-start.png"><img src="assets/diagrams/en/14-sequence-cold-start.png" alt="Cold start and swap" width="100%"></a>

*Cold start and swap sequence. [Editable source](DIAGRAMS.md)*

## Tool calling does not work

- Add `tools: true` to the model's `overrides.yaml` so `--jinja` is passed.
- Some models need an explicit chat template; pass it with
  `flags: ["--chat-template", "..."]` or a template file flag supported by your
  llama.cpp build.
- Check `llama-server --help` for the pinned build; flags change between
  releases.

## GPU is not visible inside Docker

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

If this fails:

- update the NVIDIA driver on Windows/Linux;
- on Windows, ensure Docker Desktop uses the WSL2 backend;
- on Linux, install `nvidia-container-toolkit` and restart Docker;
- do not install a Linux GPU driver inside WSL.

## Port is not reachable from the LAN

- Check the firewall rule for the published port.
- Bind on the LAN interface, not only loopback.
- Prefer a VPN (Tailscale/WireGuard) over exposing the port.
- Keep the API key enabled.

## `stop` stops too much or too little

`STOP_SCOPE` in `.env`:

- `stack` — only this compose project (safe default);
- `docker` — also Docker Desktop (affects other containers);
- `all` — also `wsl --shutdown` on Windows.

`doctor` warns when other containers are running and the scope is not `stack`.

To free RAM/CPU for games, use the explicit Windows command:

```powershell
.\platforms\windows\server.ps1 stop-all -Force
```

It stops the compose stack, Docker Desktop, WSL, `windows_exporter` and
`wslservice` (both become `Manual`). It affects other Docker/WSL projects, so
it is separate from `STOP_SCOPE=stack` and requires `-Force`. Stopping the two
services may request UAC. Restore with `Start-Service wslservice`,
`docker desktop start`, `server.ps1 start`, then start `windows_exporter` again.

`server.ps1 start` starts `wslservice` when needed. `windows_exporter` stays
manual until you start it explicitly.

## Scanner reports `error` for a model

The GGUF header is unreadable or the file is truncated. Re-download it and
verify the checksum. The scanner never loads tensor data, so a valid file
should parse quickly.

## `/readyz` returns 503

`/readyz` explains itself: `code` is the first failing check and `checks` holds
the detail. `/healthz` is liveness only, so a 200 there does not mean the depot
can serve a request.

| `code` | What to do |
| --- | --- |
| `config_missing` | no rendered config yet: run `refresh`, then read `docker compose logs control` |
| `inventory_missing` | the first scan has not finished or `inventory.json` is invalid: check the scanner logs and the `.gguf` files |
| `auth_missing` | `API_KEY` is empty; restore it in `.env` and restart. Never run without a key |
| `engine_unavailable` | llama-swap is down or rejects the key: check `docker compose ps` and `docker compose logs llama-swap` |

`/v2/models/<id>/ready` returns 503 with `model_not_runnable` when the model
verdict is `too_big` or `error`; read `reason_code` in `config/inventory.json`
and run `preflight <id>` for suggestions.

## A model shows `failed` or `unavailable`

`GET /state` explains the state and carries `state_since` and `last_error`:

- `failed` — the last load or request failed. `last_error` is the engine error;
  fix it, then a successful load or request clears the state.
- `unavailable` with `last_error: engine_unavailable` — llama-swap is down;
  check `docker compose ps` and `docker compose logs llama-swap`.
- `unavailable` with a fit `reason_code` — the model is `too_big` or `error`;
  read `config/inventory.json` or run `preflight <id>`.
- `cold` is normal after TTL: the next request loads the model, so it should
  pass through `loading` to `hot` within a few seconds.
- `hot` means used recently or newly ready; `warm` means ready but idle past
  `hot_window_seconds`.

State is persisted in `config/data/state.json`. Delete it only when you want to
discard the retained `last_error` history.

<a href="assets/diagrams/en/16-state-machine.png"><img src="assets/diagrams/en/16-state-machine.png" alt="Lifecycle state machine" width="100%"></a>

*Lifecycle states and transitions behind `/state`. [Editable source](DIAGRAMS.md)*

## Wrong port: API, control or Loki

Most 404s come from mixing the two Model Depot ports:

| Port | What lives there |
| --- | --- |
| 8080 | llama-swap: `/v1`, `/v1/models`, `/ui`, `/running` |
| 9095 | control: dashboard, `/healthz`, `/readyz`, `/state`, `/inventory`, `/metrics`, `/preflight/<id>` |
| 3100 | Loki: `/metrics`, `/ready`; `/` is 404 by design |

`server.ps1 preflight` uses the control port (9095). On an old commit where it
still used 8080, call `http://localhost:9095/preflight/<id>` directly or update.

## CPU model exits immediately with `--no-mmap`

Symptom: a `device: cpu` model fails in under a second with
`upstream command exited prematurely`, and a manual run reports
`error: invalid argument: --no-mmap`.

Current llama.cpp builds removed `--no-mmap`. The scanner no longer adds it by
default. If an `overrides.yaml` has `no_mmap: true` for a current image, remove
it or set `false`; if you need the old no-mmap behaviour, use
`flags: ["--load-mode", "none"]` instead.

## Reboot/resume task finished with exit 1

The bootstrap registers `Model-Depot-Bootstrap` to resume after sign-in. If it
runs before Docker Desktop is ready, it can exit non-zero:

```powershell
Get-ScheduledTaskInfo Model-Depot-Bootstrap
Get-Content (Join-Path $env:TEMP "model-depot-bootstrap.log") -Tail 100
```

Start Docker Desktop manually, wait until `docker info` works, then rerun the
bootstrap command. It is idempotent.

## A large `docker pull` hangs after downloading

Docker Desktop can leave the CLI waiting after a multi-GB image is already in
the local store. The bootstrap has a 20-minute pull timeout and then checks
`docker image inspect`; if the image is present, it continues. If you are on an
older commit, pin the digest in `.env`:

```text
LLAMA_SWAP_IMAGE=ghcr.io/mostlygeek/llama-swap@sha256:...
```

## Loki `/ready` returns 503

Loki 3.3.2 in the single-binary filesystem configuration can report 503 on
`/ready` while `/metrics` works and queries return 200. Model Depot does not use
Loki readiness for model state; do not make it the only healthcheck. A 404 on
Loki `/` is expected.

## Captures fill disk or contain sensitive prompts

Captures are off by default. If they were enabled for debugging, set
`CAPTURE_BUFFER_MB=0` in `.env` and recreate the control container. Existing
rows age out after `CAPTURE_RETENTION_HOURS` (24 by default); to erase them
immediately, stop the stack and delete `config/data/metrics_captures.db*`.
Never copy capture contents into an issue or a log.

## Metrics are empty

- Check `curl http://HOST:9095/metrics`.
- Check `curl http://HOST:8080/metrics`.
- Prometheus targets: `http://HOST:9090/targets`.
- Per-model `llamacpp:*` metrics require the model to be `ready`;
  `GET /running` shows the state.

## Engine action or playground request fails

- `/engine` says the engine is unreachable: check `docker compose ps` and
  `curl http://HOST:8080/health`.
- A load can take up to the model's cold-start time; the request intentionally
  waits. If it returns `engine_http_error`, read the control log and
  `GET /logs/stream/upstream`.
- A browser mutation with `origin_rejected` means its `Origin` does not match
  the address you opened. Use the direct `http://HOST:9095/` address rather
  than a proxy with a different origin.
- The playground uses the control API key. `401` or `403` from the engine means
  `API_KEY` in `.env` and the control container disagree; recreate control.

## Dashboard graphs or logs say the backend is unavailable

The unified page at `http://HOST:9095/` reads charts from Prometheus and logs
from Loki through the control process. Start the `monitoring` profile and check
that control can reach `PROMETHEUS_URL` and `LOKI_URL` (compose defaults:
`http://prometheus:9090` and `http://loki:3100`). The models, Activity and
diagnostics sections work without monitoring; only `/graphs` and `/logs`
degrade. `/graphs` is the chart page; `/metrics` is still the Prometheus scrape
endpoint.
