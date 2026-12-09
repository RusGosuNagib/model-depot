# Model Depot

[English](README.md) | **Русский**

> Депо моделей для llama.cpp на одной машине.

Портативное самохостинговое депо моделей: один OpenAI-совместимый эндпоинт,
который запускает модели по требованию, держит загруженной ровно одну,
выгружает простаивающие, автоматически находит новые GGUF-файлы и отдаёт
метрики с дашбордом.

```
                 ┌──────────────────────────────────────────┐
  OpenCode ─────▶│  llama-swap :8080                        │
  любой OpenAI   │    ├─ llama-server  (модель на GPU)      │
  клиент         │    └─ llama-server  (модель на CPU)      │
                 └──────────────▲───────────────────────────┘
                                │ конфиг
                 ┌──────────────┴───────────────────────────┐
                 │  control :9095  дашборд + сканер +       │
                 │  инвентарь + Activity + Prometheus SD    │
                 └──────────────▲───────────────────────────┘
                                │
                 Prometheus ── Grafana ── Loki ── Alloy
```

<a href="docs/assets/diagrams/ru/01-context.png"><img src="docs/assets/diagrams/ru/01-context.png" alt="Контекст системы" width="100%"></a>

*Контекст системы. [Editable source](docs/DIAGRAMS.ru.md).*

## Что это делает

- **Жизненный цикл по требованию.** Запрос к модели запускает её
  `llama-server`; переключение на другую модель выгружает предыдущую.
  Простаивающие модели выгружаются по TTL.
- **Обнаружение через файловую систему.** Положи GGUF в
  `MODELS_DIR/<model-id>/` — и он появится в `/v1/models` в течение минуты.
  Списка моделей, написанного руками, нет.
- **Подбор по фактам, а не по догадкам.** Сканер читает метаданные GGUF и
  реальные размеры файлов, считает KV-кэш и выбирает `gpu`, `cpu`, `streamed`
  (эксперты MoE из RAM) или `too_big` относительно фактических VRAM/RAM машины.
- **Второй движок, по выбору.** `engine: strata` в `overrides.yaml` отдаёт
  MoE-модель движку Strata; остальные остаются на llama.cpp.
- **Один эндпоинт.** `http://host:8080/v1`, `/v1/models`, `/ui`, `/running`,
  `/metrics`.
- **Один дашборд.** Открой `http://host:9095/`: обзор, модели, Activity,
  управление движком, графики, Explore для PromQL/LogQL, логи, потоковый
  текстовый playground и диагностика. Все разделы остаются на одном origin;
  Prometheus и Loki опрашиваются через control, поэтому Grafana и UI
  llama-swap необязательны. Графикам и логам нужен профиль monitoring.
- **Наблюдаемость.** Prometheus, Grafana, Loki и Alloy в отдельном
  compose-профиле; per-model метрики llama.cpp через `/upstream`.

### Жизненный цикл запроса

<a href="docs/assets/diagrams/ru/14-sequence-cold-start.png"><img src="docs/assets/diagrams/ru/14-sequence-cold-start.png" alt="Холодный старт и переключение" width="100%"></a>

*Холодный старт и переключение модели. [Editable source](docs/DIAGRAMS.ru.md).*

## Скриншоты

Снято на реальном развёртывании Windows 11 + RTX 4070.

| Playground | Модели |
| --- | --- |
| ![Playground](docs/assets/screenshots/dashboard-playground.jpg) | ![Модели](docs/assets/screenshots/dashboard-models.jpg) |
| **Управление движком** | **Метрики и таймлайн состояний моделей** |
| ![Engine](docs/assets/screenshots/dashboard-engine.jpg) | ![Метрики](docs/assets/screenshots/dashboard-metrics.jpg) |

Это основные разделы единого дашборда control. Полный набор доступен на
`http://HOST:9095/`; браузеру не нужно открывать Grafana или UI llama-swap.

## Поддерживаемые платформы

| Платформа | Runtime | Статус |
| --- | --- | --- |
| Windows 11 + NVIDIA (Docker Desktop) | `docker` | эталонная цель |
| Linux + NVIDIA (Docker Engine) | `docker` | поддерживается |
| Linux + AMD (Docker Engine) | `docker` | поддерживается, Vulkan-образ |
| macOS Apple Silicon | `native` | экспериментально (Metal, без GPU в Docker) |

Подробнее: [docs/PLATFORMS.md](docs/PLATFORMS.md).

## Быстрый старт (Windows 11)

```powershell
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

Пошаговый гайд, включая память Docker и OpenCode:
[docs/INSTALL.ru.md](docs/INSTALL.ru.md).

`bootstrap.ps1` ставит WSL2 и Docker Desktop, если их нет, проверяет проброс
GPU, пинит образ по digest, создаёт `.env`, поднимает стек и делает ярлыки на
рабочем столе. Может потребоваться перезагрузка; скрипт сам продолжит работу
через scheduled task. Добавь `-Verify`, чтобы после появления хотя бы одной
модели прогнать приёмочные проверки.

Затем положи модель:

```text
D:\llm\models\qwen3-14b\Qwen3-14B-Q4_K_M.gguf
```

Выполни `.\platforms\windows\server.ps1 refresh` или подожди сканер. Проверь
`http://localhost:8080/v1/models`, `http://localhost:8080/ui` и единый дашборд
на `http://localhost:9095/`.

## Быстрый старт (Linux)

```bash
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
./platforms/linux/bootstrap.sh --models-dir /srv/models
```

Полный гайд по всем платформам: [docs/INSTALL.ru.md](docs/INSTALL.ru.md).

## Команды

Windows (`platforms/windows/server.ps1`) и Linux
(`platforms/linux/server.sh`) предоставляют одинаковый набор команд:

| Команда | Действие |
| --- | --- |
| `start` | запустить ядро стека (и мониторинг, если включён) |
| `stop` | остановить согласно `STOP_SCOPE` |
| `status` | контейнеры, загруженная модель, ссылки |
| `refresh` | пересканировать модели и обновить снимок ресурсов |
| `doctor` | предполётные проверки с понятными ошибками |
| `preflight <id>` | проверить одну модель без загрузки; код 2 при отказе |
| `verify` | приёмочные проверки: модели, холодный старт, свопы, память |
| `install-shortcuts` | ярлыки на рабочем столе (Windows/Linux) |

На Windows `server.ps1 stop-all -Force` — явное действие «освободить машину»:
останавливает compose-стек, Docker Desktop, WSL, `windows_exporter` и
`wslservice` (последние два становятся `Manual`; может потребоваться UAC). Оно
затрагивает другие Docker-проекты; `STOP_SCOPE=stack` и обычный `stop` — нет.

## Тесты моделей

`evals/` — последовательный бенчмарк моделей: чистый workspace, одна спека,
скрытый Playwright-набор, токены, энергия GPU и оценка стоимости. Смотри
[`evals/README.ru.md`](evals/README.ru.md).

## Порты

| Порт | Сервис |
| --- | --- |
| 8080 | llama-swap: `/v1`, `/v1/models`, `/ui`, `/running` |
| 9095 | control: дашборд, health, readiness, state, inventory, metrics, preflight |
| 3000 | Grafana (профиль monitoring) |
| 9090 | Prometheus (профиль monitoring) |
| 3100 | Loki (профиль monitoring) |
| 9182 | windows_exporter / node_exporter |

Для доступа по LAN предназначены только API и control. У `9095` нет
авторизации, поэтому никогда не выставляй его в интернет.

<a href="docs/assets/diagrams/ru/02-containers.png"><img src="docs/assets/diagrams/ru/02-containers.png" alt="Контейнеры" width="100%"></a>

*Контейнеры: процессы, смонтированное состояние и опциональный профиль мониторинга. [Editable source](docs/DIAGRAMS.ru.md).*

## Дашборд

`http://host:9095/` — это операторский интерфейс. Все ссылки остаются на
origin control:

| Раздел | Содержимое |
| --- | --- |
| `/` | статус движка, загруженная модель, счётчики, токены, последние запросы |
| `/models` | инвентарь, verdict fit, размер, контекст, состояние, последняя ошибка |
| `/activity` | запросы и токены по моделям, последние запросы из Activity |
| `/engine` | load/unload/pause/resume, профили, железо, логи движка |
| `/graphs` | GPU, запросы, скорость декода, длительность, хост и контейнеры; таймлайн состояний |
| `/explore` | произвольные PromQL и LogQL запросы за диапазон |
| `/logs` | логи контейнеров из Loki |
| `/playground` | потоковый текстовый чат с любой запускаемой моделью |
| `/diagnostics` | проверки readiness, ресурсы, captures, эндпоинты того же origin |

`/metrics` остаётся эндпоинтом для Prometheus; страница графиков — `/graphs`,
чтобы пути не пересекались. Control опрашивает `PROMETHEUS_URL` и `LOKI_URL`
внутри compose-сети. Если профиль `monitoring` выключен, разделы моделей,
Activity и диагностики продолжают работать, а графики и логи сообщают, что
Prometheus или Loki недоступен.

Действия с движком и playground работают без отдельной авторизации и
используют API-ключ самого control. Держи `9095` только в LAN или VPN, как и
остальную поверхность control.

<a href="docs/assets/diagrams/ru/15-sequence-dashboard.png"><img src="docs/assets/diagrams/ru/15-sequence-dashboard.png" alt="Чтение дашборда" width="100%"></a>

*Чтение дашборда: браузер общается только с origin control. [Editable source](docs/DIAGRAMS.ru.md).*

## Health и readiness

Control-сервис на `:9095` разделяет liveness и readiness:

| Эндпоинт | Смысл |
| --- | --- |
| `/healthz`, `/v2/health/live` | liveness: процесс отвечает |
| `/readyz`, `/v2/health/ready` | readiness: конфиг отрендерен, первый скан прошёл, `API_KEY` задан, llama-swap доступен |
| `/v2/models/<id>/ready` | 200 для запускаемой модели при живом движке, 404 для неизвестного ID, 503 если модель не влезает или движок недоступен |
| `/state` | наблюдаемое состояние каждой модели: `cold`, `loading`, `hot`, `warm`, `unloading`, `failed` или `unavailable` |

`/healthz` всегда отвечает 200, пока процесс жив. `/readyz` возвращает 200 с
`{"ok": true}` или 503 со стабильным `code` — `config_missing`,
`inventory_missing`, `auth_missing`, `engine_unavailable` — и проблемными
`checks`. У проверки движка таймаут 2 секунды, весь результат кешируется на
2 секунды; локальные проверки файлов не зависят от сети.
Readiness одной модели никогда не загружает модель: депо работает on-demand,
поэтому «модель запускаема и движок доступен» — честный ответ. Старый `/health`
остаётся текстовым алиасом liveness.

Проверяй `/readyz` перед отправкой трафика в `/v1` из агента или пробы. Это
подсказка: llama-swap сам обслуживает `/v1` и не зависит от control-сервиса.

`/state` уточняет загружено/выгружено до жизненного цикла: `loading`, пока
llama-swap запускает модель; `hot` после запроса или пока модель только что
стала ready; `warm` после `hot_window_seconds` простоя; `unloading` во время
остановки; `cold`, когда TTL выгрузил модель; `failed` после неудачной
загрузки; `unavailable`, когда движок недоступен или модель не влезает. То же
состояние есть в `/inventory`, control-дашборде, `llm_model_state` и таймлайне
Grafana.

<a href="docs/assets/diagrams/ru/16-state-machine.png"><img src="docs/assets/diagrams/ru/16-state-machine.png" alt="Конечный автомат жизненного цикла" width="100%"></a>

*Наблюдаемый конечный автомат жизненного цикла. [Editable source](docs/DIAGRAMS.ru.md).*

## Добавление модели

```text
models/
  qwen3-14b/
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml          # необязательно
  inkling-2-mini/
    inkling-2-mini-IQ2_XXS.gguf
```

`overrides.yaml`:

```yaml
name: Qwen3 14B
device: auto            # auto | gpu | cpu | hybrid
context: 16384          # зафиксировать контекст вместо автоподбора
tools: true             # включить --jinja и заявить поддержку инструментов
kv_cache: q8_0
flags: ["--flash-attn"]
ttl: 1800
```

Подробнее: [docs/ADDING-A-MODEL.md](docs/ADDING-A-MODEL.md).

## Безопасность

- `/v1` защищён `API_KEY` (Bearer-токен).
- Порт предназначен только для LAN/VPN. Не выставляй его в интернет.
- `.env` хранит секреты и находится в `.gitignore`.
- Control-контейнер пишет сгенерированный конфиг; для базового набора функций
  ему не нужен Docker socket.

## Структура

```
core/          не зависит от ОС: compose, сканер, мониторинг, конфиг OpenCode
platforms/     адаптеры хоста: windows / linux / macos
scripts/       check.py — локальная проверка перед PR (CI нет)
config/        defaults.yaml (в git), сгенерированные файлы (в .gitignore)
docs/          матрица платформ, гайд по моделям, troubleshooting
```

## Версионирование

Текущая версия хранится в [`VERSION`](VERSION); история — в
[`CHANGELOG.ru.md`](CHANGELOG.ru.md). Каждый pull request поднимает значение
SemVer и добавляет совпадающий раздел в оба языка changelog.
`scripts/check.py --base origin/main` падает, если версия не выросла.
Git-тегов и отдельного release-workflow нет: версия и раздел changelog — это и
есть запись о релизе.

## Лицензия

MIT. См. [`LICENSE`](LICENSE).

## Языки документации

Документация ведётся на английском и русском. **Агент, меняющий гайд, обязан
обновить оба файла в одном коммите**; английская версия каноническая.
Автоматической проверки актуальности нет: поддерживать обе версии в актуальном
состоянии — ответственность агента.

## Планы

Пункты пронумерованы в том порядке, в котором мы собираемся их делать. В
[docs/BACKLOG.ru.md](docs/BACKLOG.ru.md) тот же порядок и upstream-механизм,
который каждый пункт заимствует (`llama.cpp --fit`, health из KServe V2, лимиты
llama-swap, `keep_alive` у Ollama).

- Preflight с машинно-читаемым отказом
- `/readyz` и структурированные логи
- Гигиена логов и capture
- Явные состояния жизненного цикла и thermal roster
- Desired state vs observed state
- Жёсткие лимиты и admission control
- Operation slot / single-writer lock
- Профили параметров поверх одного артефакта
- Entity spine и refcount вместе с профилями
- Startup reconciliation и уборка мусора
- Бенчмарки p50/p99 и leak/containment drill
- No-network by default, управляемый конфигом
- Fuzz для GGUF-парсера

Подробные заметки по дизайну: [docs/BACKLOG.ru.md](docs/BACKLOG.ru.md).

## Документация

- [docs/INSTALL.ru.md](docs/INSTALL.ru.md) — гайд по установке для Windows, Linux и macOS.
- [docs/PLATFORMS.ru.md](docs/PLATFORMS.ru.md) — матрица платформ и адаптеры хоста.
- [docs/ADDING-A-MODEL.ru.md](docs/ADDING-A-MODEL.ru.md) — структура папок и overrides.
- [docs/STRATA-TEST.ru.md](docs/STRATA-TEST.ru.md) — план теста: Strata против llama.cpp на одних файлах.
- [docs/MONITORING.ru.md](docs/MONITORING.ru.md) — Prometheus, Grafana, Loki, per-model метрики.
- [docs/TROUBLESHOOTING.ru.md](docs/TROUBLESHOOTING.ru.md) — OOM, медленная загрузка, инструменты.
- [docs/DIAGRAMS.ru.md](docs/DIAGRAMS.ru.md) — диаграммы архитектуры: C4, классы, компоненты, развёртывание, профили и поведение.
- [CHANGELOG.ru.md](CHANGELOG.ru.md) — версии и изменения.
- [AGENTS.md](AGENTS.md) — runbook для агента, который обслуживает сервер.
