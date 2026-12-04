# macOS (экспериментально)

[English](README.md) | **Русский**

Этот путь запускает модели нативно через Metal. Docker на macOS не имеет
доступа к GPU, поэтому сервер моделей не должен работать в контейнере.

## Что работает

- `llama-swap` и `llama-server`, установленные через Homebrew.
- Сканер запускается хостовым Python и рендерит тот же `llama-swap.yaml`.
- `GET /v1/models`, `/ui`, `/running` и база Activity работают так же, как на
  Linux и Windows.
- Fit устройства использует unified memory (`memory_model: unified`).

## Что ещё не автоматизировано

- Стек мониторинга требует macOS-специфичного compose-оверрая: Prometheus,
  Grafana, Loki и Alloy работают в Docker, но должны скрейпить нативный
  `llama-swap` на `host.docker.internal:8080` и нативный сканер на
  `host.docker.internal:9095`.
- Нативный сканер по умолчанию ходит в compose-хосты
  `http://prometheus:9090` и `http://loki:3100`. Для опубликованных
  контейнеров мониторинга запускай его с
  `PROMETHEUS_URL=http://127.0.0.1:9090` и `LOKI_URL=http://127.0.0.1:3100`;
  иначе разделы моделей и Activity продолжат работать, а графики и логи
  сообщат, что backend недоступен.
- Ярлыки на рабочем столе делаются через Automator или alias; установщика нет.
- Автозапуск через `launchd`; юнит не поставляется.

## Ручной запуск

```bash
brew install llama.cpp llama-swap
python3 -m venv .venv
.venv/bin/pip install -r core/scanner/requirements.txt

# Один скан. MODELS_MOUNT должен быть реальным путём хоста, потому что сервер
# моделей работает нативно.
MODELS_MOUNT="$HOME/models" \
  .venv/bin/python core/scanner/scan.py \
  --models-dir "$HOME/models" \
  --config-dir "$PWD/config" \
  --resources config/resources.json \
  --binary "$(brew --prefix)/bin/llama-server" \
  --once

# Запустить llama-swap на переднем плане.
llama-swap -config config/llama-swap.yaml -listen 0.0.0.0:8080
```

Создай `config/resources.json` с `memory_model: unified`, общим объёмом
unified-памяти и accelerator, у которого `memory_total_bytes` равен тому же
пулу. Тогда сканер будет подбирать модели под общую память, а не под отдельный
бюджет VRAM.

## Статус

Относись к этому как к отправной точке, а не к поддерживаемому развёртыванию.
Протестированные пути — Linux и Windows.
