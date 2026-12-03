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
duration and average decode tok/s.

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

Disk usage depends on request volume and log verbosity. `logToStdout` includes
the `http` stream by default; drop it in the generated config if access logs are
too noisy.
