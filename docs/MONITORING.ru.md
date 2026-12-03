# Мониторинг

[English](MONITORING.md) | **Русский**

Профиль compose `monitoring` добавляет Prometheus, Grafana, Loki и Alloy.
cAdvisor — отдельный профиль `cadvisor`.

## Порты

| Сервис | Порт |
| --- | --- |
| Prometheus | 9090 |
| Grafana | 3000 |
| Loki | 3100 |
| control (инвентарь + метрики Activity) | 9095 |
| cAdvisor (опционально) | 8081 |

## Что собирается

| Источник | Метрики |
| --- | --- |
| `llama-swap /metrics` | `llamaswap_*`: CPU/RAM контейнера, VRAM, util, temp, fan, power |
| `control /metrics` | `llm_*`: инвентарь, вердикты fit, размеры моделей, запросы/токены/tok-s/длительность из Activity |
| `llama-swap /upstream/<model>/metrics` | `llamacpp_*`: prompt/generation токены, tok/s, requests processing/deferred, KV/slots, spec-decode |
| `windows_exporter` / `node_exporter` | реальные CPU, RAM, диск и сеть хоста |
| cAdvisor | CPU/RAM/сеть/block по контейнерам |
| Alloy → Loki | логи контейнеров |

## Per-model метрики llama.cpp

Сканер добавляет `--metrics` в команду каждой модели. Сервис control опрашивает
`/running` и отдаёт Prometheus HTTP SD эндпоинт `/prom_targets` — по одному
таргету на каждую модель в состоянии `ready`:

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

Prometheus скрейпит эти таргеты напрямую. В списке только готовые модели,
поэтому мониторинг никогда не разбудит выгруженную модель.
`/upstream/<model>/...` — прямой прокси llama-swap к процессу модели, так что
динамические порты не важны.

## База Activity

`llama-swap` пишет строки запросов в `/data/metrics.db` (SQLite), когда задан
`store.path`. Control читает её read-only и отдаёт накопленные агрегаты:
запросы по модели/задаче/статусу, input/output/cache/reasoning токены, суммарную
длительность и средний decode tok/s.

## Дашборды

`core/monitoring/grafana/dashboards/overview.json` провижинится автоматически.
Он покрывает загруженные и доступные модели, память GPU, загрузку и температуру
GPU, запросы в секунду, decode tok/s, среднюю длительность, инвентарь и логи
llama-swap.

Добавляй новые дашборды, просто кладя JSON-файлы в ту же папку; Grafana
перечитывает их каждые 30 секунд.

## Экспортёры хоста

- **Windows:** `windows_exporter` на `:9182`, ставится
  `bootstrap.ps1 -InstallHostExporter`.
- **Linux:** `node_exporter` на `:9100`, ставится
  `bootstrap.sh --install-exporter`.

Серверный скрипт платформы записывает scrape-таргет в
`core/monitoring/prometheus/targets/host.yml`.

## cAdvisor

На Linux поставь `CONTAINER_METRICS=cadvisor` в `.env` и перезапусти. На Docker
Desktop (Windows/macOS) cAdvisor часто отдаёт неполные данные; оставляй
`CONTAINER_METRICS=auto`, пока не проверишь.

## Хранение

- Prometheus: 30 дней.
- Loki: 14 дней.

Расход диска зависит от объёма запросов и болтливости логов. `logToStdout` по
умолчанию включает поток `http`; убери его в сгенерированном конфиге, если
access-логи слишком шумные.
