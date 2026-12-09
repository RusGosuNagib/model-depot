# Runbook агента — Model Depot

[English](AGENTS.md) | **Русский**

Ты обслуживаешь депо моделей на хосте с llama-swap. Следуй этому документу,
не импровизируй.

## Цель

Один OpenAI-совместимый эндпоинт `http://<host>:8080/v1`, где:

- запрос запускает нужную модель по требованию;
- одновременно загружена только одна модель;
- простаивающие модели выгружаются по настроенному TTL;
- GGUF-файлы, положенные в `MODELS_DIR/<model-id>/`, обнаруживаются
  автоматически;
- инвентарь и решение о fit считаются по реальным файлам и реальному железу,
  а не по захардкоженному списку.

## Жёсткие правила

1. **Никогда не коммить сгенерированные и машинно-зависимые файлы:** `.env`,
   `models/`, `config/llama-swap.yaml`, `config/inventory.json`,
   `config/resources.json`, `config/api_key`, `config/data/`,
   `core/monitoring/prometheus/targets/*.yml`.
2. **Никогда не правь `config/llama-swap.yaml` руками.** Меняй
   `MODELS_DIR/<id>/overrides.yaml` или `config/defaults.yaml`, затем `refresh`.
3. **Никогда не выставляй `/v1` или порт `9095` в интернет.** У `9095` нет
   авторизации, он отдаёт `/inventory` и `/preflight`; только LAN или VPN.
4. **Держи API-ключ включённым.** `bootstrap` пишет его в `.env` и
   `config/api_key`; не запускай стек с пустым `API_KEY`.
5. **Оставляй `STOP_SCOPE=stack`** на общих машинах. `docker`/`all`
   останавливают Docker Desktop и WSL и затрагивают другие проекты.
6. **Одна модель за раз.** Не включай вторую одновременную модель и не поднимай
   `max_loaded_models`, если оператор не попросил.
7. **Пини образы.** `bootstrap` разрешает тег в digest и пишет его в `.env`;
   сохраняй его.
8. **Документация двуязычная.** Английская версия каноническая; обновляй
   русскую пару в том же коммите. Смотри раздел ниже.
9. **Держи capture запросов выключенными вне отладки.** Capture содержат текст
   промптов и ответов. Включай их только с `CAPTURE_BUFFER_MB` и
   `CAPTURE_RETENTION_HOURS`, а после отладки выключай.
10. **Поднимай версию и changelog перед каждым PR.** Обновляй `VERSION` и
    добавляй соответствующий раздел в `CHANGELOG.md` и `CHANGELOG.ru.md`.
    `python3 scripts/check.py --base origin/main` падает, если версия не
    выросла.

## Двуязычная документация

Любое изменение документации делается сразу на двух языках в одном коммите.
Английская версия каноническая; переводи с неё на русский, а не переписывай
английскую с русского. Автоматической проверки нет, поэтому сверь пару перед
коммитом.

| Английский | Русский |
| --- | --- |
| `README.md` | `README.ru.md` |
| `AGENTS.md` | `AGENTS.ru.md` |
| `docs/PLATFORMS.md` | `docs/PLATFORMS.ru.md` |
| `docs/ADDING-A-MODEL.md` | `docs/ADDING-A-MODEL.ru.md` |
| `docs/STRATA-TEST.md` | `docs/STRATA-TEST.ru.md` |
| `docs/MONITORING.md` | `docs/MONITORING.ru.md` |
| `docs/TROUBLESHOOTING.md` | `docs/TROUBLESHOOTING.ru.md` |
| `docs/BACKLOG.md` | `docs/BACKLOG.ru.md` |
| `docs/DIAGRAMS.md` | `docs/DIAGRAMS.ru.md` |
| `docs/INSTALL.md` | `docs/INSTALL.ru.md` |
| `platforms/macos/README.md` | `platforms/macos/README.ru.md` |
| `CHANGELOG.md` | `CHANGELOG.ru.md` |

Гайд, которого нет в таблице, всё равно синхронизируй с его парой `*.ru.md`.

## Версионирование

`VERSION` хранит значение SemVer для всего репозитория. Перед открытием pull
request подними его и добавь `## [x.y.z] - YYYY-MM-DD` первым выпущенным
разделом в `CHANGELOG.md` и `CHANGELOG.ru.md`.

- PATCH: исправления, документация и тесты без новой возможности.
- MINOR: новая обратно совместимая возможность.
- MAJOR: ломающее изменение API, конфигурации или раскладки на диске.

`core/scanner/tests/test_version.py` падает, если последний раздел changelog не
совпадает с `VERSION`. `scripts/check.py --base <ref>` падает, если `VERSION`
не больше, чем в базовой ветке. Версия и раздел changelog — это и есть запись
о релизе; не создавай для них git-теги и отдельный release-workflow.

## Договорённости

- Работай в ветке и открывай PR; не пушь в `main`.
- Перед PR запусти `python3 scripts/check.py`: добавь `--base origin/main` для
  сравнения версий и `--image` для сборки образа control. Хостингового CI нет;
  скрипт гоняет unit-тесты, проверку версии/changelog, валидацию YAML/JSON,
  синтаксис JavaScript и shell, shellcheck, compose config и парсинг
  PowerShell. Он не поднимает стек, не загружает модель и не трогает GPU.
- Держи `*.sh`, `*.ps1`, YAML и JSON в LF. `.gitattributes` это обеспечивает;
  CRLF-скрипты падают в контейнере с `\r: command not found`.

## Карта репозитория

- `core/scanner/scan.py` — единственная точка входа Python. `--once` сканирует
  и рендерит; `--serve` сначала сканирует, затем отдаёт `/healthz`, `/readyz`,
  KServe-алиасы `/v2/health/{live,ready}` и `/v2/models/<id>/ready`, `/metrics`,
  `/inventory`, `/state`, `/preflight/<id>`, JSON дашборда `/api/*` и страницы
  `/`, `/models`, `/activity`, `/engine`, `/graphs`, `/explore`, `/logs`,
  `/playground`, `/diagnostics`. Контейнер control запускает его с
  `--serve --interval 60`.
- `core/scanner/webui.py` и `core/scanner/static/` — оболочка и ассеты единого
  дашборда. `/metrics` остаётся scrape-эндпоинтом Prometheus; графики — на
  `/graphs`. Процесс control проксирует запросы к Prometheus и Loki, поэтому
  браузер работает с одним origin.
- `core/scanner/gateway.py` — HTTP-клиенты для llama-swap, Prometheus и Loki.
  Действия с движком (`/api/engine/*`) и текстовый чат (`/api/chat`)
  используют API-ключ control; мутации проверяют same-origin `Origin`, если
  браузер его присылает.
- `core/scanner/health.py` — проверки liveness/readiness с таймаутами 2 с и
  кешем на 2 с. `core/scanner/logutil.py` — однострочные JSON-логи с
  редактированием секретов и request ID. `core/scanner/lifecycle.py` —
  наблюдаемые состояния `cold`…`unavailable` из `/running`, Activity и TTL,
  сохраняются в `/data/state.json`.
- `core/scanner/fit.py` — расчёт fit плюс `ctx_min`/`ctx_max`, `need_bytes_*`,
  `budget_bytes`, стабильный `reason_code` и упорядоченные `strategies`
  (`gpu` → `hybrid` → `cpu`).
- `core/scanner/preflight.py` — превращает запись инвентаря в preflight-объект.
  `core/scanner/gguf_meta.py` — ограниченный парсер заголовка GGUF.
- `platforms/{windows,linux,macos}/` — адаптеры хоста. `*.ps1` требуют
  PowerShell 5.1; `bootstrap.ps1` перезапускает себя через UAC.
- `config/defaults.yaml` — закоммиченная политика. Всё остальное в `config/` —
  результат работы рантайма. `evals/` — отдельный Node/Playwright-бенчмарк
  моделей; он не входит ни в control-сервис, ни в предPR-проверку.
- `compose.yaml` плюс `compose.nvidia.yaml`/`compose.amd.yaml`; мониторинг —
  профиль `monitoring`. `opencode/opencode.jsonc` — статический шаблон
  провайдера: обновляй список моделей после `refresh`.
- `scripts/check.py` — локальная проверка перед PR. Заменяет хостинговый
  workflow: unit-тесты, байт-компиляция, валидация YAML/JSON, синтаксис
  JavaScript и shell, shellcheck, compose config и парсинг PowerShell;
  `--image` дополнительно собирает образ control, `--base <ref>` сравнивает
  `VERSION` с веткой. `scripts/bench_endpoint.py` измеряет prefill, TTFT и
  декод для `docs/STRATA-TEST.ru.md` на любом OpenAI-совместимом эндпоинте.
- `VERSION` и `CHANGELOG.md`/`CHANGELOG.ru.md` — версия релиза репозитория и её
  двуязычная история; поднимай их перед каждым PR.

Сканер — не устанавливаемый пакет. Модули импортируют соседей по имени
(`from fit import ...`); запускай из `core/scanner` или выставь `PYTHONPATH`,
иначе тесты падают с `ModuleNotFoundError`.

## Цикл разработки

```bash
python3 scripts/check.py                  # что есть на этой машине
python3 scripts/check.py --base origin/main
python3 scripts/check.py --image           # ещё и сборка образа control
cd core/scanner && python3 -m unittest tests.test_fit.FitTests.test_fits_gpu -v
```

На Windows — `python scripts\check.py`. В конце скрипт перечисляет пропущенные
инструменты, поэтому машина без Docker, Node или shellcheck всё равно прогонит
Python-тесты. Конфига форматтера или линтера для Python нет; не придумывай его.

## Как идёт скан и запрос

- `scan_once` обходит `MODELS_DIR` (одна директория на модель; split-шарды
  `*-00001-of-0000N.gguf` и `mmproj-*.gguf` лежат вместе с моделью), парсит
  метаданные, вызывает `fit_model`, атомарно рендерит конфиг llama-swap и
  пишет инвентарь.
- Модели с `too_big` и `error` остаются в инвентаре, но не попадают в
  llama-swap. `ctx_max` — наибольший влезающий контекст, он может быть больше
  выбранного `context`; `ctx_max: 0` значит, что не влезает ничего.
  `reason_code` стабилен.
- llama-swap следит за сгенерированным конфигом; `/v1` остаётся на
  llama-swap. Control отдаёт только собственный API дашборда, а `/api/chat`
  пересылает ход playground в `/v1/chat/completions` с ключом сервера.
  `refresh` сразу запускает один скан (Windows ещё и пересобирает control).
- В режиме `--serve` control пытается выполнить первый скан до старта
  HTTP-сервера, поэтому `/healthz` не зависит от времени скана. Сам по себе
  200 liveness не доказывает, что скан удался; `/readyz` отдаёт
  `config_missing` или `inventory_missing`, пока это не так. Readiness всё
  равно ждёт llama-swap: `/readyz` отдаёт `engine_unavailable`, пока тот не
  ответит.
- Сканер опрашивает каталог раз в 60 секунд, потому что inotify не проходит
  через Docker bind mounts на Windows. Не заменяй опрос файловым watcher'ом.
- Control также обновляет состояние жизненного цикла каждые 5 секунд из
  `/running`, последней строки Activity и TTL. Он пишет `/data/state.json`
  только при переходе (или новой строке Activity). `hot_window_seconds` (по
  умолчанию 300) отделяет `hot` от `warm`; `failed` сбрасывает только успешная
  загрузка или запрос.
- `verify` сначала вызывает `/preflight/<id>`, затем холодные старты, свопы и
  проверку выгрузки. Строже: `-Swaps 10` (Windows), `SWAPS=10 ... verify`
  (Linux).

<a href="docs/assets/diagrams/ru/19-interaction-overview.png"><img src="docs/assets/diagrams/ru/19-interaction-overview.png" alt="Обзор взаимодействий runtime" width="100%"></a>

*Циклы runtime: старт, скан, состояние и HTTP. [Editable source](docs/DIAGRAMS.ru.md)*

## Логи и capture

- Логи control — по одному JSON-объекту на строку. `Authorization`, `api_key`,
  `token` и `password` редактируются; тела запросов и ответов и промпты не
  логируются. Docker хранит 20 МБ × 3 файла на сервис через `x-logging`.
- Сгенерированный конфиг llama-swap ставит `logToStdout: "proxy,http"` и
  `captureBuffer: 0`. Вывод upstream-движка не копируется в stdout, capture
  выключены.
- Capture включаются явно: задай положительный `CAPTURE_BUFFER_MB` и
  `CAPTURE_RETENTION_HOURS` (по умолчанию 24) в `.env`, затем пересоздай
  control. В стартовом логе `op: startup` и `capture: on|off`; сохранённые
  capture лежат в `/data/metrics_captures.db`, старые строки удаляются при
  каждом скане.
- После отладки поставь `CAPTURE_BUFFER_MB=0` и пересоздай control. Никогда не
  вставляй сохранённые промпты в логи, issues или PR.

## Preflight

```powershell
.\platforms\windows\server.ps1 preflight qwen3-14b -Json
```

```bash
./platforms/linux/server.sh preflight qwen3-14b --json
```

Код 0 — ok, 2 — отказ, 1 — control-сервис недоступен. `GET /preflight/<id>`
возвращает 200, 404 для `model_missing`, 409 для остальных отказов.
Suggestions выводятся из fit; ничего не загружается и не выгружается.

## Развёртывание

### Windows 11

```powershell
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

Если просит перезагрузку — перезагрузись и войди: задача по расписанию
продолжит. Затем:

```powershell
.\platforms\windows\server.ps1 doctor
.\platforms\windows\server.ps1 verify
```

### Linux

```bash
./platforms/linux/bootstrap.sh --models-dir /srv/models
./platforms/linux/server.sh doctor
./platforms/linux/server.sh verify
```

## Добавление модели

1. Положи GGUF в `MODELS_DIR/<model-id>/`. Одна модель на директорию.
2. Split-шарды держи вместе. Для vision-модели нужен `mmproj-*.gguf` рядом.
3. Добавь `overrides.yaml` для инструментов, CPU, фиксированного контекста или
   дополнительных флагов. Поддерживаемые ключи: `name`, `engine`
   (`llama|strata`), `family` (селектор семейства Strata), `strata_model` (имя
   размера Strata, например `UD-IQ4_XS`), `device`
   (`auto|gpu|cpu|hybrid`), `context`, `kv_cache`, `tools`, `embeddings`,
   `rerank`, `ttl`, `gpu_layers`, `threads`, `no_mmap`,
   `n_cpu_moe`/`cpu_moe`, `flags`. `no_mmap` включается явно и по умолчанию
   равен false: текущие сборки llama.cpp отвергают `--no-mmap`; если текущей
   сборке нужно старое поведение, используй
   `flags: ["--load-mode", "none"]`. `engine: strata` — явный выбор для
   MoE-файлов, добавь `family` и `strata_model`; шаблон `strata_cmd` уже есть в
   `config/defaults.yaml`; см. `docs/ADDING-A-MODEL.ru.md`.
4. Запусти `refresh`; проверь ID в `GET /v1/models` и через `preflight`.

## Критерии приёмки

Запусти `verify`. Он должен показать:

- каждая рабочая модель есть в `/v1/models` и проходит preflight;
- холодный старт меньше 90 секунд на модель (или оператор принял время);
- 10 свопов подряд без OOM;
- `/running` пуст после `POST /api/models/unload`;
- память освобождена (нет зависших процессов `llama-server`);
- вызов инструментов работает для моделей с `tools: true`.

## Особенности платформ

- **Windows:** Docker Desktop работает в пользовательской сессии, поэтому
  пользователь должен оставаться залогиненным и включить автозапуск Docker
  Desktop при входе. Лимит RAM Docker/WSL ограничивает CPU-модели; задай
  `%UserProfile%\.wslconfig` (`[wsl2] memory=...`) около 80% RAM хоста и выполни
  `wsl --shutdown`. `bootstrap -ConfigureMemory` экспериментальный. NTFS bind
  mounts медленные, inotify не работает; опрос каталога сделан намеренно.
  Задача resume после reboot пишет лог в
  `%TEMP%\model-depot-bootstrap.log`; если Docker не был готов, повтори
  bootstrap. `server.ps1 stop-all -Force` останавливает ещё Docker Desktop, WSL,
  `windows_exporter` и `wslservice` (службы становятся `Manual`, может
  потребоваться UAC); используй его только когда оператор хочет освободить всю
  машину. `start` при необходимости снова запускает `wslservice`. В `MODELS_DIR`
  используй прямые слэши.
- **Linux:** для NVIDIA поставь `nvidia-container-toolkit`. Не запускай стек от
  `root` на общих хостах. `server.sh install-service` добавляет systemd.
- **macOS:** экспериментально. Docker не умеет Metal, поэтому `llama-swap` и
  `llama-server` работают нативно, а Docker — только для мониторинга. Смотри
  `platforms/macos/README.ru.md`.

## Когда что-то падает

- **Модель не загружается:** `GET /logs/stream/upstream`, затем
  `docs/TROUBLESHOOTING.ru.md`.
- **OOM:** смотри `reason_code` и `strategies` в `config/inventory.json`;
  уменьши `context`, снизь `gpu_layers` или поставь `device: cpu`.
- **Новая модель не появилась:** проверь логи сканера
  (`docker compose logs control`), имя директории, расширение `.gguf` и вердикт
  `too_big`/`error`.
- **Медленный холодный старт:** смотри раздел про NTFS bind mounts в
  `docs/TROUBLESHOOTING.ru.md`.
- **Модель в состоянии `failed` или `unavailable`:** смотри `last_error` в
  `curl http://HOST:9095/state`. `engine_unavailable` значит, что движок лежит;
  `reason_code` fit значит, что модель не влезает; любой другой текст — ошибка
  последней загрузки/запроса. Успешная загрузка или запрос сбрасывает `failed`.
- **`/readyz` отдаёт 503:** смотри `code` и проблемные `checks`
  (`curl http://HOST:9095/readyz`). `config_missing`/`inventory_missing` —
  скан ещё не закончился, `auth_missing` — пустой `API_KEY`,
  `engine_unavailable` — llama-swap лежит. Healthcheck-гейт в compose
  намеренно использует `/healthz`: `/readyz` проверяет llama-swap, и гейт на
  нём замкнул бы старт.

## Нельзя

- Писать список моделей руками.
- Править или коммитить сгенерированный конфиг.
- Включать вторую модель, чтобы «стало быстрее».
- Отключать API-ключ.
- Запускать стек от `root` на Linux-хостах, общих с другими пользователями.
