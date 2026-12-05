# Решение проблем

[English](TROUBLESHOOTING.md) | **Русский**

## Модель не появляется в /v1/models

1. Проверь имя папки и что файл оканчивается на `.gguf`.
2. Запусти `refresh` и прочитай вывод сканера.
3. Посмотри вердикт в `config/inventory.json`. Модели `too_big` и `error`
   намеренно исключены из llama-swap.
4. Проверь логи контейнера: `docker compose logs control`.
5. Недокачанные `*.gguf.part` сканер игнорирует. Проверь загрузку и удали
   `.part`; никогда не переименовывай частичный файл в `.gguf`.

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

<a href="assets/diagrams/ru/14-sequence-cold-start.png"><img src="assets/diagrams/ru/14-sequence-cold-start.png" alt="Холодный старт и переключение" width="100%"></a>

*Последовательность холодного старта и переключения. [Editable source](DIAGRAMS.ru.md)*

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

Чтобы освободить RAM/CPU для игр, используй явную команду Windows:

```powershell
.\platforms\windows\server.ps1 stop-all -Force
```

Она останавливает compose-стек, Docker Desktop, WSL, `windows_exporter` и
`wslservice` (оба становятся `Manual`). Это затрагивает другие Docker/WSL-проекты,
поэтому команда отдельная от `STOP_SCOPE=stack` и требует `-Force`. Для
остановки служб может потребоваться UAC. Вернуть:
`Start-Service wslservice`, `docker desktop start`, `server.ps1 start`, затем
снова запустить `windows_exporter`.

`server.ps1 start` сам запускает `wslservice`, если он нужен.
`windows_exporter` остаётся в Manual, пока его не запустить явно.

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

<a href="assets/diagrams/ru/16-state-machine.png"><img src="assets/diagrams/ru/16-state-machine.png" alt="Конечный автомат жизненного цикла" width="100%"></a>

*Состояния и переходы жизненного цикла за `/state`. [Editable source](DIAGRAMS.ru.md)*

## Перепутаны порты: API, control или Loki

Большинство 404 — это смешение двух портов Model Depot:

| Порт | Что там |
| --- | --- |
| 8080 | llama-swap: `/v1`, `/v1/models`, `/ui`, `/running` |
| 9095 | control: дашборд, `/healthz`, `/readyz`, `/state`, `/inventory`, `/metrics`, `/preflight/<id>` |
| 3100 | Loki: `/metrics`, `/ready`; `/` — 404 by design |

`server.ps1 preflight` ходит на control-порт (9095). На старом коммите, где он
ещё использовал 8080, вызывай `http://localhost:9095/preflight/<id>` напрямую
или обнови репозиторий.

## CPU-модель падает сразу с `--no-mmap`

Симптом: модель с `device: cpu` падает меньше чем за секунду с
`upstream command exited prematurely`, а ручной запуск пишет
`error: invalid argument: --no-mmap`.

Текущие сборки llama.cpp убрали `--no-mmap`. Сканер больше не добавляет его по
умолчанию. Если в `overrides.yaml` стоит `no_mmap: true` для текущего образа,
убери его или поставь `false`; если нужно старое поведение, используй
`flags: ["--load-mode", "none"]`.

## Задача resume после reboot завершилась с кодом 1

Bootstrap регистрирует `Model-Depot-Bootstrap`, чтобы продолжить после входа.
Если она запускается раньше Docker Desktop, возможен ненулевой код:

```powershell
Get-ScheduledTaskInfo Model-Depot-Bootstrap
Get-Content (Join-Path $env:TEMP "model-depot-bootstrap.log") -Tail 100
```

Запусти Docker Desktop вручную, дождись `docker info` и повтори bootstrap —
он идемпотентен.

## Большой `docker pull` зависает после скачивания

Docker Desktop может оставить CLI ждать, когда образ на несколько ГБ уже лежит
локально. В bootstrap есть таймаут 20 минут и проверка `docker image inspect`:
если образ есть, установка продолжается. На старом коммите закрепи digest в
`.env`:

```text
LLAMA_SWAP_IMAGE=ghcr.io/mostlygeek/llama-swap@sha256:...
```

## Loki `/ready` отдаёт 503

Loki 3.3.2 в single-binary/filesystem конфигурации может отдавать 503 на
`/ready`, пока `/metrics` работает и запросы возвращают 200. Model Depot не
использует readiness Loki для состояния моделей; не делай его единственным
healthcheck. 404 на `/` у Loki ожидаем.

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

## Действие с движком или запрос из playground падает

- `/engine` говорит, что движок недоступен: проверь `docker compose ps` и
  `curl http://HOST:8080/health`.
- Загрузка может занимать всё время холодного старта; запрос намеренно ждёт.
  Если вернулся `engine_http_error`, смотри лог control и
  `GET /logs/stream/upstream`.
- `origin_rejected` у мутации означает, что `Origin` браузера не совпадает с
  адресом, который ты открыл. Используй прямой `http://HOST:9095/`, а не
  прокси с другим origin.
- Playground использует API-ключ control. `401` или `403` от движка значит,
  что `API_KEY` в `.env` и в контейнере control разошлись; пересоздай control.

## Графики или логи дашборда сообщают, что backend недоступен

Единая страница на `http://HOST:9095/` берёт графики из Prometheus, а логи из
Loki через процесс control. Включи профиль `monitoring` и проверь, что control
достаёт `PROMETHEUS_URL` и `LOKI_URL` (значения compose по умолчанию:
`http://prometheus:9090` и `http://loki:3100`). Разделы моделей, Activity и
диагностики работают без мониторинга; деградируют только `/graphs` и `/logs`.
`/graphs` — страница графиков; `/metrics` остаётся scrape-эндпоинтом
Prometheus.
