# Платформы

[English](PLATFORMS.md) | **Русский**

В репозитории три слоя:

1. **`core/`** — не зависит от ОС: сканер, compose, мониторинг, шаблон OpenCode.
2. **`config/defaults.yaml`** — политика: TTL, лимиты контекста, резервы памяти.
3. **`platforms/<os>/`** — адаптеры хоста: установка, start/stop, ярлыки,
   экспортёры, фаервол.

Факты машины (пути, GPU, RAM, тег образа, stop scope) живут в `.env`. Они
никогда не захардкожены в `core/`.

## Матрица поддержки

| Платформа | `RUNTIME` | Сервер моделей | GPU-метрики | Метрики хоста | Статус |
| --- | --- | --- | --- | --- | --- |
| Windows 11 + NVIDIA | `docker` | llama-swap `unified-cuda13` (или `unified-cuda`) | nvidia-smi через llama-swap | windows_exporter (нативно) | эталон |
| Linux + NVIDIA | `docker` | `unified-cuda13` / `unified-cuda` | nvidia-smi через llama-swap | node_exporter (нативно) | поддерживается |
| Linux + AMD | `docker` | `unified-vulkan` | sysfs / rocm-smi через llama-swap | node_exporter (нативно) | поддерживается |
| macOS Apple Silicon | `native` | Homebrew llama.cpp (Metal) | mactop / ioreg через llama-swap | node_exporter (нативно) | экспериментально |

Docker на macOS не имеет доступа к Metal, поэтому сервер моделей там должен
работать нативно. Мониторинг при этом может оставаться в Docker.

## Слои конфигурации

```
config/defaults.yaml   политика в git
.env                   факты машины и секреты (gitignored)
MODELS_DIR/<id>/overrides.yaml   факты модели (gitignored)
config/resources.json  runtime-снимок, пишет серверный скрипт
config/llama-swap.yaml генерирует сканер (gitignored)
config/data/state.json состояние жизненного цикла и последние ошибки (gitignored)
```

Приоритет: `overrides.yaml` > `.env` > `defaults.yaml` > встроенные значения.

<a href="assets/diagrams/ru/02-containers.png"><img src="assets/diagrams/ru/02-containers.png" alt="Контейнеры" width="100%"></a>

*Контейнеры: control, движок и общие монтирования. [Editable source](DIAGRAMS.ru.md)*

## Windows 11 + NVIDIA

- `bootstrap.ps1` ставит WSL2 и Docker Desktop, если их нет.
- Проверяет проброс GPU командой
  `docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi`.
- Превращает тег образа в digest и записывает его в `.env`.
- Docker Desktop должен автоматически запускаться при входе; иначе
  `restart: unless-stopped` не к чему прицепиться.
- Память WSL2-виртуалки задаётся в `%UserProfile%\.wslconfig`
  (`[wsl2]` / `memory=...`), а не в `settings-store.json`. Ставь около 80% RAM
  хоста и выполни `wsl --shutdown`.
- `STOP_SCOPE` управляет тем, что именно гасит `stop`:
  - `stack` — только этот compose-проект;
  - `docker` — ещё и Docker Desktop (влияет на другие контейнеры);
  - `all` — ещё и `wsl --shutdown` (освобождает память WSL).
- Для метрик хоста нужен нативно установленный `windows_exporter`. Bootstrap
  ставит его при `-InstallHostExporter`.

## Linux + NVIDIA / AMD

- Нужны Docker Engine и NVIDIA container toolkit.
- `bootstrap.sh` проверяет их и падает с точной командой установки, а не гадает.
- `server.sh install-service` пишет systemd-юнит, который вызывает
  `server.sh start` / `stop`.
- Метрики хоста — `node_exporter` на `:9100`.

## macOS Apple Silicon

- `brew install llama.cpp llama-swap`.
- Сервер моделей работает нативно; Docker используется только для мониторинга.
- Для автозапуска используется `launchd`.
- Путь помечен как экспериментальный: протестируй его, прежде чем полагаться.

## Правила переносимости

- Никаких абсолютных путей к моделям в репозитории.
- Никаких предположений, что GPU — NVIDIA; llama-swap сам определяет мониторы.
- Apple Silicon использует unified memory: fit считается от общего бюджета.
- Скрипты хранят LF-переводы строк (`.gitattributes`).
- Экспортёры хоста платформенные; контракт метрик — Prometheus.
