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
| control (inventory + Activity metrics) | 9095 |
| cAdvisor (optional) | 8081 |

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

## Dashboards

`core/monitoring/grafana/dashboards/overview.json` is provisioned
automatically. It covers loaded/runnable models, GPU memory, GPU utilization and
temperature, requests per second, decode tok/s, average duration, inventory and
llama-swap logs.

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
  `gguf_unreadable`, `config_read_failed`, `activity_read_failed`.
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
