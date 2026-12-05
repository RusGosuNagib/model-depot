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
| control (дашборд, инвентарь + метрики Activity) | 9095 |
| cAdvisor (опционально) | 8081 |

## Единый дашборд

Сервис control отдаёт операторский дашборд на `http://HOST:9095/`. Разделы
остаются на одном origin: `/` (обзор), `/models`, `/activity`, `/graphs`,
`/logs` и `/diagnostics`. Браузеру не нужно открывать Grafana, Prometheus или
UI llama-swap.

Графики строятся из `PROMETHEUS_URL` (по умолчанию `http://prometheus:9090`),
логи — из `LOKI_URL` (`http://loki:3100`). Это внутренние адреса compose,
их опрашивает процесс control. Если профиль `monitoring` выключен, разделы
моделей, Activity и диагностики продолжают работать, а `/graphs` и `/logs`
сообщают, что их backend недоступен. `/metrics` остаётся scrape-эндпоинтом
Prometheus, поэтому страница графиков называется `/graphs`.

Страница графиков также рисует историю `llm_model_state` как таймлайн
состояний и, при включённом профиле `cadvisor`, панели CPU, памяти и сети по
контейнерам. `/explore` выполняет произвольные PromQL и LogQL запросы через
тех же клиентов; `/engine` и `/playground` работают с llama-swap напрямую и
не требуют профиля monitoring.

Grafana остаётся полезной как необязательный deep-dive; для дашборда она не
нужна.

<a href="assets/diagrams/ru/15-sequence-dashboard.png"><img src="assets/diagrams/ru/15-sequence-dashboard.png" alt="Чтение дашборда" width="100%"></a>

*Чтение дашборда: браузер остаётся на origin control. [Editable source](DIAGRAMS.ru.md)*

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
длительность и средний decode tok/s. В строках Activity нет текста промптов или
ответов; он бывает только в опциональной базе capture, описанной ниже.

## Жизненный цикл модели

Control выводит одно наблюдаемое состояние на модель из `/running` llama-swap,
последней строки Activity и `hot_window_seconds` (по умолчанию 300 в
`config/defaults.yaml`). Трекер обновляется каждые пять секунд; таймеров на
модель нет, поэтому поздний таймаут не может перезаписать следующий deployment.

| Состояние | Значение |
| --- | --- |
| `cold` | настроена, но не загружена |
| `loading` | llama-swap запускает модель |
| `hot` | готова и использовалась в пределах `hot_window_seconds`, либо только что стала готова |
| `warm` | готова, простой дольше hot-окна, но внутри TTL |
| `unloading` | llama-swap останавливает модель |
| `failed` | последняя загрузка/запрос упали; причина в `last_error` |
| `unavailable` | движок недоступен или вердикт модели `too_big`/`error` |

<a href="assets/diagrams/ru/16-state-machine.png"><img src="assets/diagrams/ru/16-state-machine.png" alt="Конечный автомат жизненного цикла" width="100%"></a>

*Наблюдаемые состояния и переходы жизненного цикла. [Editable source](DIAGRAMS.ru.md)*

`GET /state` отдаёт текущие состояния, `state_since` и `last_error`:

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

`/inventory` несёт те же поля `state`, `state_since`, `last_error` и
`last_activity`. Control-дашборд показывает состояние, время перехода и
последнюю ошибку. Состояние также сохраняется в `config/data/state.json`,
поэтому причина `failed` переживает рестарт, пока её не сбросит следующая
успешная загрузка или запрос.

Задание Prometheus `control` теперь скрейпится каждые пять секунд, поэтому
запрос становится `hot` в пределах окна приёмки:

- `llm_model_state{model,state} 1`
- `llm_model_last_activity_timestamp_seconds{model}`
- существующий `llm_model_loaded` равен 1 для `hot` и `warm`.

В обзорном дашборде Grafana есть панель **Model state timeline**.

Динамическое состояние не пишется в сгенерированный конфиг llama-swap:
`/v1/models` отдаёт llama-swap и показывает только свой loaded/unloaded.
Перезапись конфига при каждом изменении состояния заставляла бы llama-swap
перезагружаться и могла бы помешать работающей модели, поэтому агенты читают
`/state` или метрики control.

<a href="assets/diagrams/ru/18-timing.png"><img src="assets/diagrams/ru/18-timing.png" alt="Тайминг hot, warm и TTL" width="100%"></a>

*Тайминг hot, warm и TTL (hot_window = 300 с, TTL = 3600 с). [Editable source](DIAGRAMS.ru.md)*

## Дашборды

`core/monitoring/grafana/dashboards/overview.json` провижинится автоматически.
Он покрывает загруженные и доступные модели, память GPU, загрузку и температуру
GPU, запросы в секунду, decode tok/s, среднюю длительность, инвентарь, переходы
состояний моделей и логи llama-swap.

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
- Логи Docker: 20 МБ × 3 файла на сервис. Лимит задан один раз в
  `compose.yaml` (`x-logging`) и используется всеми сервисами; не
  переопределяй его отдельно для сервиса.
- Сохранённые capture запросов: `CAPTURE_RETENTION_HOURS` (по умолчанию 24).
  Control удаляет более старые строки из `/data/metrics_captures.db` при каждом
  скане.

## Логи и capture

Сгенерированный конфиг llama-swap использует `logToStdout: "proxy,http"` и
`captureBuffer: 0`. Proxy- и access-логов достаточно, чтобы видеть свопы и
статусы; вывод upstream-движка не копируется в stdout, а capture запросов и
ответов выключены.

Capture хранят текст промптов и ответов. Включай их только для отладки, задав
положительный буфер и период хранения в `.env`:

```bash
CAPTURE_BUFFER_MB=32
CAPTURE_RETENTION_HOURS=24
```

Пересоздай контейнер control, чтобы он прочитал новое окружение, затем выполни
`refresh`. При включённых capture сгенерированный конфиг содержит
`captureBuffer: 32` и `store.persistCaptures: true`, а capture пишутся в
`/data/metrics_captures.db`. Control удаляет строки старше периода хранения
даже после того, как capture снова выключили. Старт сообщает состояние в логе
control:

```json
{"ts":"2026-12-03T12:00:00Z","level":"info","component":"control","op":"startup","capture":"off","capture_buffer_mb":0,"capture_retention_hours":24,"capture_persist":false}
```

Когда отладка закончена, поставь `CAPTURE_BUFFER_MB=0` и пересоздай контейнер
control. Чтобы стереть capture сразу, останови стек и удали
`config/data/metrics_captures.db*`, не дожидаясь retention.

## Логи control

Control-сервис пишет по одному JSON-объекту на строку в stdout; Docker их
собирает, Alloy отправляет в Loki. Человекочитаемых строк в control больше нет.

```json
{"ts":"2026-12-03T12:00:00Z","level":"info","component":"control","op":"scan","models":3,"runnable":2,"duration_ms":42}
```

- `ts`, `level`, `component` и `op` присутствуют всегда; остальное — контекст:
  `model`, `request_id`, `code`, `duration_ms`, `verdict`, `reason_code`.
- `op` — это `startup`, `scan`, `scan.model`, `serve`, `http`,
  `capture_prune` или предупреждение/ошибка вроде `capture_disabled`,
  `scan_failed`, `gguf_unreadable`, `config_read_failed`,
  `activity_read_failed`, `state_read_failed`, `state_write_failed`,
  `state_failed`.
- Каждый HTTP-запрос логируется как `op: http` с `path`, `status`,
  `duration_ms` и `request_id`. ID приходит из `X-Request-ID` или
  генерируется; то же значение возвращается в заголовке ответа.
- `Authorization`, `api_key`, `token` и `password` редактируются. Тела
  запросов и ответов и промпты не логируются никогда.

```bash
docker compose logs control | jq -c 'select(.level != "info")'
docker compose logs control | jq -r 'select(.op == "scan") | "\(.models) models, \(.duration_ms) ms"'
docker compose logs control | jq -r 'select(.op == "http" and .status >= 500) | .path'
```

Loki разбирает строку стадией `json`, поэтому Grafana фильтрует по `level`,
`op` и `model` без регулярных выражений.
