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
                 │  control :9095  сканер + инвентарь +     │
                 │  метрики Activity + Prometheus HTTP SD   │
                 └──────────────▲───────────────────────────┘
                                │
                 Prometheus ── Grafana ── Loki ── Alloy
```

## Что это делает

- **Жизненный цикл по требованию.** Запрос к модели запускает её
  `llama-server`; переключение на другую модель выгружает предыдущую.
  Простаивающие модели выгружаются по TTL.
- **Обнаружение через файловую систему.** Положи GGUF в
  `MODELS_DIR/<model-id>/` — и он появится в `/v1/models` в течение минуты.
  Списка моделей, написанного руками, нет.
- **Подбор по фактам, а не по догадкам.** Сканер читает метаданные GGUF и
  реальные размеры файлов, считает KV-кэш и выбирает `gpu`, `cpu` или
  `too_big` относительно фактических VRAM/RAM машины.
- **Один эндпоинт.** `http://host:8080/v1`, `/v1/models`, `/ui`, `/running`,
  `/metrics`.
- **Наблюдаемость.** Prometheus, Grafana, Loki и Alloy в отдельном
  compose-профиле; per-model метрики llama.cpp через `/upstream`.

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
`http://localhost:8080/v1/models` и `http://localhost:8080/ui`.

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
| `verify` | приёмочные проверки: модели, холодный старт, свопы, память |
| `install-shortcuts` | ярлыки на рабочем столе (Windows/Linux) |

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
config/        defaults.yaml (в git), сгенерированные файлы (в .gitignore)
docs/          матрица платформ, гайд по моделям, troubleshooting
```

## Языки документации

Документация ведётся на английском и русском. **Агент, меняющий гайд, обязан
обновить оба файла в одном коммите**; английская версия каноническая. После
правки обоих запусти `python scripts/docs_sync.py --update` и закоммить два
файла плюс `docs/translations.json`. CI и опциональный pre-commit hook запускают
`--check`, поэтому одностороннее изменение не пройдёт. Для локальной проверки
один раз выполни `git config core.hooksPath .githooks`.

## Планы

Первые в очереди: preflight с машинно-читаемым отказом, `/readyz`, admission
control, desired state. В [docs/BACKLOG.ru.md](docs/BACKLOG.ru.md) есть таблица
этих пунктов и upstream-механизм, который каждый заимствует (`llama.cpp --fit`,
health из KServe V2, лимиты llama-swap, `keep_alive` у Ollama).

- Профили параметров поверх одного артефакта
- Явные состояния жизненного цикла и thermal roster
- Desired state vs observed state
- Preflight с машинно-читаемым отказом
- Operation slot / single-writer lock
- Entity spine и refcount вместе с профилями
- Startup reconciliation и уборка мусора
- No-network by default, управляемый конфигом
- Жёсткие лимиты и admission control
- Гигиена логов и capture
- `/readyz` и структурированные логи
- Бенчмарки p50/p99 и leak/containment drill
- Fuzz для GGUF-парсера

Подробные заметки по дизайну: [docs/BACKLOG.ru.md](docs/BACKLOG.ru.md).

## Документация

- [docs/INSTALL.ru.md](docs/INSTALL.ru.md) — гайд по установке для Windows, Linux и macOS.
- [docs/PLATFORMS.ru.md](docs/PLATFORMS.ru.md) — матрица платформ и адаптеры хоста.
- [docs/ADDING-A-MODEL.ru.md](docs/ADDING-A-MODEL.ru.md) — структура папок и overrides.
- [docs/MONITORING.ru.md](docs/MONITORING.ru.md) — Prometheus, Grafana, Loki, per-model метрики.
- [docs/TROUBLESHOOTING.ru.md](docs/TROUBLESHOOTING.ru.md) — OOM, медленная загрузка, инструменты.
- [AGENTS.md](AGENTS.md) — runbook для агента, который обслуживает сервер.
