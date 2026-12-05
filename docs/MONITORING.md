# Monitoring

**English** | [Русский](MONITORING.ru.md)

The `monitoring` compose profile adds Prometheus, Grafana, Loki and Alloy.
cAdvisor is a separate `cadvisor` profile.

## Ports

| Service | Port |
| --- | --- |
| Prometheus | 9090 |
| Grafana | 3000 |
| Loki | 3100 |
| control (dashboard, inventory + Activity metrics) | 9095 |
| cAdvisor (optional) | 8081 |

## Unified dashboard

The control service serves the operator dashboard at `http://HOST:9095/`.
Sections stay on the same origin: `/` (overview), `/models`, `/activity`,
`/graphs`, `/logs` and `/diagnostics`. The browser never needs to open Grafana,
Prometheus or the llama-swap UI.

Charts are built from `PROMETHEUS_URL` (`http://prometheus:9090` by default) and
logs from `LOKI_URL` (`http://loki:3100`). Both are internal compose addresses
and are queried by the control process. With the `monitoring` profile off, the
model, Activity and diagnostics sections keep working; `/graphs` and `/logs`
report that their backend is unavailable. `/metrics` remains the Prometheus
scrape endpoint, so the chart page uses `/graphs`.

The graph page also renders the `llm_model_state` history as a state timeline
and, when the `cadvisor` profile is active, per-container CPU, memory and
network panels. `/explore` runs arbitrary PromQL and LogQL range queries
through the same clients; `/engine` and `/playground` use llama-swap directly
and do not need the monitoring profile.

Grafana stays useful as an optional deep-dive; it is not required for the
dashboard.

<a href="assets/diagrams/en/15-sequence-dashboard.png"><img src="assets/diagrams/en/15-sequence-dashboard.png" alt="Dashboard read path" width="100%"></a>

*Dashboard read path: the browser stays on the control origin. [Editable source](DIAGRAMS.md)*

## What is collected

| Source | Metrics |
| --- | --- |
| `llama-swap /metrics` | `llamaswap_*`: CPU/RAM of the container, GPU VRAM, util, temp, fan, power |
| `control /metrics` | `llm_*`: inventory, fit verdicts, model sizes, Activity-derived requests/tokens/tok-s/duration |
| `llama-swap /upstream/<model>/metrics` | `llamacpp_*`: prompt/generation tokens, tok/s, requests processing/deferred, KV/slots, spec-decode |
| `windows_exporter` / `node_exporter` | real host CPU, RAM, disk, network |
| cAdvisor | per-container CPU/RAM/network/block |
| Alloy → Loki | container logs |

## Per-model llama.cpp metrics

The scanner adds `--metrics` to every model command. The control service polls
`/running` and exposes a Prometheus HTTP SD endpoint at `/prom_targets` with one
target per model in the `ready` state:

```json
[
  {
    "targets": ["llama-swap:8080"],
    "labels": {
      "__metrics_path__": "/upstream/qwen3-14b/metrics",
      "model": "qwen3-14b"
    }
  }
]
```

Prometheus scrapes those targets directly. Only ready models are listed, so
monitoring never wakes an unloaded model. `/upstream/<model>/...` is llama-swap's
direct proxy to the model process, so dynamic ports are irrelevant.

## Activity database

`llama-swap` writes request rows to `/data/metrics.db` (SQLite) when `store.path`
is set. The control reads it read-only and exposes cumulative aggregates:
requests by model/task/status, input/output/cache/reasoning tokens, total
duration and average decode tok/s. Activity rows never contain prompt or
completion text; that lives only in the optional capture database below.

## Model lifecycle

The control derives one observed state per model from llama-swap `/running`,
the latest Activity row and `hot_window_seconds` (300 by default in
`config/defaults.yaml`). The tracker runs every five seconds; no per-model timer
survives a stop, so a late timeout cannot overwrite the next deployment.

| State | Meaning |
| --- | --- |
| `cold` | configured but not loaded |
| `loading` | llama-swap is starting the model |
| `hot` | ready and used within `hot_window_seconds`, or newly ready |
| `warm` | ready, idle longer than the hot window, still inside TTL |
| `unloading` | llama-swap is stopping the model |
| `failed` | the last load/request failed; `last_error` has the reason |
| `unavailable` | the engine is down or the model verdict is `too_big`/`error` |

<a href="assets/diagrams/en/16-state-machine.png"><img src="assets/diagrams/en/16-state-machine.png" alt="Lifecycle state machine" width="100%"></a>

*Observed lifecycle states and transitions. [Editable source](DIAGRAMS.md)*

`GET /state` returns the current states, `state_since` and `last_error`:

```json
{
  "generated_at": "2026-12-03T12:00:00+00:00",
  "engine_reachable": true,
  "hot_window_seconds": 300,
  "models": [
    {
      "id": "qwen3-14b",
      "state": "hot",
      "state_since": "2026-12-03T11:58:10Z",
      "last_error": "",
      "ready_since": "2026-12-03T11:57:12Z",
      "last_activity": "2026-12-03T11:58:10Z",
      "last_activity_unix": 1790001490,
      "last_activity_id": 42
    }
  ]
}
```

`/inventory` carries the same `state`, `state_since`, `last_error` and
`last_activity` fields. The control dashboard shows the state, transition time
and last error. State is also persisted in `config/data/state.json`, so a
`failed` reason survives a restart until a later successful load or request
clears it.

The Prometheus `control` job now scrapes every five seconds, so a request
appears as `hot` within the acceptance window:

- `llm_model_state{model,state} 1`
- `llm_model_last_activity_timestamp_seconds{model}`
- the existing `llm_model_loaded` is 1 for `hot` and `warm`.

The Grafana overview includes a **Model state timeline** panel.

Dynamic state is not written into the generated llama-swap config:
`/v1/models` is served by llama-swap and only reports its own loaded/unloaded
status. Rewriting the config on every state change would make llama-swap reload
and could disturb a running model, so agents should read `/state` or the control
metrics.

<a href="assets/diagrams/en/18-timing.png"><img src="assets/diagrams/en/18-timing.png" alt="Hot, warm and TTL timing" width="100%"></a>

*Hot, warm and TTL timing (hot_window = 300 s, TTL = 3600 s). [Editable source](DIAGRAMS.md)*

## Dashboards

`core/monitoring/grafana/dashboards/overview.json` is provisioned
automatically. It covers loaded/runnable models, GPU memory, GPU utilization and
temperature, requests per second, decode tok/s, average duration, inventory,
model state transitions and llama-swap logs.

Add more dashboards by dropping JSON files into the same directory; Grafana
reloads them every 30 seconds.

## Host exporters

- **Windows:** `windows_exporter` on `:9182`, installed by
  `bootstrap.ps1 -InstallHostExporter`.
- **Linux:** `node_exporter` on `:9100`, installed by
  `bootstrap.sh --install-exporter`.

The platform server script writes the scrape target to
`core/monitoring/prometheus/targets/host.yml`.

## cAdvisor

On Linux, set `CONTAINER_METRICS=cadvisor` in `.env` and restart. On Docker
Desktop (Windows/macOS) cAdvisor often reports partial data; leave
`CONTAINER_METRICS=auto` unless you have verified it.

## Retention

- Prometheus: 30 days.
- Loki: 14 days.
- Docker logs: 20 MB × 3 files per service. The limit is defined once in
  `compose.yaml` (`x-logging`) and every service uses it; do not override it
  per service.
- Persisted request captures: `CAPTURE_RETENTION_HOURS` (24 by default). The
  control deletes older rows from `/data/metrics_captures.db` on each scan.

## Logs and captures

The generated llama-swap config uses `logToStdout: "proxy,http"` and
`captureBuffer: 0`. Proxy and access logs are enough to see swaps and status
codes; upstream engine output is not copied to stdout and request/response
captures are disabled.

Captures store prompt and completion text. Enable them only while debugging, by
setting a positive buffer and a retention period in `.env`:

```bash
CAPTURE_BUFFER_MB=32
CAPTURE_RETENTION_HOURS=24
```

Recreate the control container so it reads the new environment, then `refresh`.
With captures enabled the generated config contains `captureBuffer: 32` and
`store.persistCaptures: true`, and captures are written to
`/data/metrics_captures.db`. The control prunes rows older than the retention
period even after captures are disabled again. Startup announces the state in
the control log:

```json
{"ts":"2026-12-03T12:00:00Z","level":"info","component":"control","op":"startup","capture":"off","capture_buffer_mb":0,"capture_retention_hours":24,"capture_persist":false}
```

Set `CAPTURE_BUFFER_MB=0` and recreate the control container when debugging is
finished. To erase captures immediately, stop the stack and delete
`config/data/metrics_captures.db*` instead of waiting for retention.

## Control logs

The control service writes one JSON object per line to stdout; Docker collects
it and Alloy ships it to Loki. There are no human-readable control lines.

```json
{"ts":"2026-12-03T12:00:00Z","level":"info","component":"control","op":"scan","models":3,"runnable":2,"duration_ms":42}
```

- `ts`, `level`, `component` and `op` are always present; the rest is context:
  `model`, `request_id`, `code`, `duration_ms`, `verdict`, `reason_code`.
- `op` is `startup`, `scan`, `scan.model`, `serve`, `http`, `capture_prune`,
  or a warning/failure such as `capture_disabled`, `scan_failed`,
  `gguf_unreadable`, `config_read_failed`, `activity_read_failed`,
  `state_read_failed`, `state_write_failed`, `state_failed`.
- Every HTTP request logs `op: http` with `path`, `status`, `duration_ms` and
  `request_id`. The request ID comes from `X-Request-ID` or is generated; the
  same value is returned in the response header.
- `Authorization`, `api_key`, `token` and `password` are redacted. Request and
  response bodies and prompts are never logged.

```bash
docker compose logs control | jq -c 'select(.level != "info")'
docker compose logs control | jq -r 'select(.op == "scan") | "\(.models) models, \(.duration_ms) ms"'
docker compose logs control | jq -r 'select(.op == "http" and .status >= 500) | .path'
```

Loki can parse the line with the `json` stage, so Grafana filters on `level`,
`op` and `model` without regular expressions.
