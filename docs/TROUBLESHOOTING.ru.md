# Решение проблем

[English](TROUBLESHOOTING.md) | **Русский**

## Модель не появляется в /v1/models

1. Проверь имя папки и что файл оканчивается на `.gguf`.
2. Запусти `refresh` и прочитай вывод сканера.
3. Посмотри вердикт в `config/inventory.json`. Модели `too_big` и `error`
   намеренно исключены из llama-swap.
4. Проверь логи контейнера: `docker compose logs control`.

## Модель не загружается (OOM)

- Открой `GET /logs/stream/upstream` и поищи `CUDA out of memory`.
- Уменьши `context` в `overrides.yaml`, снизь `gpu_layers` или поставь
  `device: cpu`.
- На карте с 12 ГБ помни, что рабочий стол и браузер тоже едят VRAM. Сканер
  резервирует 768 MiB, но игра или браузер могут забрать больше.
- На Windows CPU-модели делят лимит памяти Docker/WSL VM. Подними его в
  Docker Desktop -> Settings -> Resources и перезапусти стек.

## Холодный старт медленный

- Модель читается из bind-mount. На Windows NTFS-маунты проходят через слой
  трансляции и могут быть медленнее нативных дисков.
- Сначала попробуй `flags: ["--no-mmap"]` для GPU-моделей, если время загрузки
  уходит в page faults. Сначала измерь, потом меняй.
- Держи веса на NVMe SSD. Не клади их на сетевую шару.
- `ttl` управляет тем, сколько модель остаётся тёплой. Больший TTL избавляет от
  повторных холодных стартов.

## Не работает tool calling

- Добавь `tools: true` в `overrides.yaml` модели, чтобы передавался `--jinja`.
- Некоторым моделям нужен явный chat template; передай его через
  `flags: ["--chat-template", "..."]` или флаг файла шаблона, который
  поддерживает твоя сборка llama.cpp.
- Проверь `llama-server --help` для запиненной сборки; флаги меняются между
  релизами.

## GPU не виден внутри Docker

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

Если команда не работает:

- обнови NVIDIA-драйвер на Windows/Linux;
- на Windows убедись, что Docker Desktop использует WSL2-бэкенд;
- на Linux установи `nvidia-container-toolkit` и перезапусти Docker;
- не устанавливай Linux-драйвер GPU внутри WSL.

## Порт недоступен из LAN

- Проверь правило фаервола для опубликованного порта.
- Слушай на LAN-интерфейсе, а не только на loopback.
- Предпочитай VPN (Tailscale/WireGuard) вместо выставления порта наружу.
- Не отключай API-ключ.

## `stop` останавливает слишком много или слишком мало

`STOP_SCOPE` в `.env`:

- `stack` — только этот compose-проект (безопасный дефолт);
- `docker` — ещё и Docker Desktop (влияет на другие контейнеры);
- `all` — ещё и `wsl --shutdown` на Windows.

`doctor` предупреждает, если запущены другие контейнеры, а scope не `stack`.

## Сканер пишет `error` для модели

Заголовок GGUF не читается или файл обрезан. Перекачай его и проверь контрольную
сумму. Сканер никогда не загружает тензорные данные, поэтому валидный файл
должен разбираться быстро.

## `/readyz` отдаёт 503

`/readyz` объясняет причину: `code` — первая упавшая проверка, `checks`
содержит детали. `/healthz` — только liveness, поэтому 200 там не значит, что
депо может обслуживать запрос.

| `code` | Что делать |
| --- | --- |
| `config_missing` | конфиг ещё не отрендерен: запусти `refresh`, затем смотри `docker compose logs control` |
| `inventory_missing` | первый скан не закончился или `inventory.json` битый: проверь логи сканера и файлы `.gguf` |
| `auth_missing` | `API_KEY` пуст; верни его в `.env` и перезапусти. Без ключа не работай |
| `engine_unavailable` | llama-swap лежит или отвергает ключ: проверь `docker compose ps` и `docker compose logs llama-swap` |

`/v2/models/<id>/ready` отдаёт 503 с `model_not_runnable`, когда вердикт
модели `too_big` или `error`; смотри `reason_code` в `config/inventory.json` и
запускай `preflight <id>` за подсказками.

## Модель в состоянии `failed` или `unavailable`

`GET /state` объясняет состояние и содержит `state_since` и `last_error`:

- `failed` — последняя загрузка или запрос упали. `last_error` — ошибка
  движка; исправь её, затем успешная загрузка или запрос сбросят состояние.
- `unavailable` с `last_error: engine_unavailable` — llama-swap лежит; проверь
  `docker compose ps` и `docker compose logs llama-swap`.
- `unavailable` с `reason_code` fit — модель `too_big` или `error`; смотри
  `config/inventory.json` или запусти `preflight <id>`.
- `cold` — норма после TTL: следующий запрос загрузит модель, и она пройдёт
  `loading` → `hot` за несколько секунд.
- `hot` значит, что модель недавно использовалась или только что стала готова;
  `warm` — готова, но простаивает дольше `hot_window_seconds`.

Состояние хранится в `config/data/state.json`. Удаляй его, только если хочешь
сбросить сохранённую историю `last_error`.

## Capture занимают диск или содержат чувствительные промпты

Capture по умолчанию выключены. Если их включали для отладки, поставь
`CAPTURE_BUFFER_MB=0` в `.env` и пересоздай контейнер control. Старые строки
удаляются через `CAPTURE_RETENTION_HOURS` (по умолчанию 24); чтобы стереть их
сразу, останови стек и удали `config/data/metrics_captures.db*`. Никогда не
копируй содержимое capture в issue или лог.

## Метрики пустые

- Проверь `curl http://HOST:9095/metrics`.
- Проверь `curl http://HOST:8080/metrics`.
- Таргеты Prometheus: `http://HOST:9090/targets`.
- Per-model метрики `llamacpp:*` требуют состояния `ready`; `GET /running`
  показывает состояние.
