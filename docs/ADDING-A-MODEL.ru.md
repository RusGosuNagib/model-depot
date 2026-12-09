# Добавление модели

[English](ADDING-A-MODEL.md) | **Русский**

Файловая система — источник правды. Списка моделей, который надо править, нет.

## Структура папок

```
MODELS_DIR/
  qwen3-14b/
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml            # необязательно
  inkling-2-mini/
    inkling-2-mini-IQ2_XXS.gguf
  vision-model/
    model-Q4_K_M.gguf
    mmproj-model-f16.gguf     # определяется как vision projector
  split-model/
    model-00001-of-00004.gguf
    model-00002-of-00004.gguf
    ...
```

Правила:

- Имя папки становится ID модели (`qwen3-14b`).
- Одна модель на папку. Несколько несвязанных GGUF в одной папке получают ID
  вида `dir--stem`.
- Split-шарды определяются по `-00001-of-00004.gguf`; в `llama-server`
  передаётся только первый шард.
- `mmproj*.gguf` автоматически цепляется как `--mmproj`.
- Файлы прямо в `MODELS_DIR` тоже находятся; ID — имя файла без расширения.

## overrides.yaml

```yaml
name: Qwen3 14B
engine: llama            # llama | strata; strata — MoE-движок ниже
family: qwen             # селектор семейства Strata, только с engine: strata
device: auto            # auto | gpu | cpu | hybrid
context: 16384          # зафиксировать контекст вместо автоподбора
gpu_layers: 99          # device: gpu или hybrid
n_cpu_moe: 20           # device: hybrid, для MoE-моделей
threads: 12             # device: cpu
no_mmap: false          # true только для старых сборок llama.cpp
kv_cache: q8_0          # f16 | q8_0 | q4_0 | ...
tools: true             # добавляет --jinja и заявляет поддержку инструментов
embeddings: false       # добавляет --embeddings
rerank: false           # добавляет --reranking
ttl: 1800               # секунды простоя
flags:                  # дополнительные флаги llama-server, как есть
  - "--flash-attn"
```

`device: auto` — значение по умолчанию: сканер предпочитает GPU (возможно, с
меньшим контекстом), затем CPU, затем ставит `too_big`.

## Вердикты fit

| Вердикт | Значение |
| --- | --- |
| `fits` | работает на GPU с выбранным контекстом |
| `slow` | не влезает в VRAM; работает на CPU |
| `forced` | запрошен `device: cpu` |
| `hybrid` | запрошен `device: hybrid` |
| `streamed` | MoE с `engine: strata`: общие веса и KV в VRAM, эксперты из RAM |
| `too_big` | не влезает ни в VRAM, ни в RAM на минимальном контексте |
| `unlaunchable` | fit прошёл, но команду запуска собрать нельзя |
| `error` | не удалось прочитать метаданные GGUF |

<a href="assets/diagrams/ru/04-components.png"><img src="assets/diagrams/ru/04-components.png" alt="Компоненты" width="100%"></a>

*Компоненты: сканер, fit и preflight внутри control. [Editable source](DIAGRAMS.ru.md)*

Модель `too_big` не добавляется в llama-swap. Она остаётся в инвентаре и в
control-дашборде. То же с `unlaunchable`: причина и подсказки остаются в
инвентаре.

Каждое решение также несёт машинно-читаемый диапазон: `ctx_min`, `ctx_max`,
`need_bytes_min`, `need_bytes_max`, `budget_bytes`, `reason_code` и список
`strategies` с записью на каждый вариант размещения (`gpu`, `hybrid`, `cpu`;
у модели Strata — `gpu`, `streamed`, `cpu`).
`ctx_max` — наибольший контекст, который влезает в выбранный бюджет, поэтому
он может быть больше выбранного `context`; если не влезает ничего, он равен
`0`. `reason_code` использует стабильные значения: `fits_vram`,
`fits_ram_only`, `forced_cpu`, `fits_streamed_experts`, `insufficient_memory`,
`no_accelerator`.

## Второй движок: Strata

`engine: strata` отдаёт одну MoE-модель движку
[Strata](https://github.com/Niko1221/Strata) вместо llama.cpp. Strata держит
общие веса и KV-кэш в VRAM, а веса экспертов подкачивает из системной RAM —
именно это позволяет запустить MoE на 50–80 ГБ на карте с 16 ГБ. Решение
по-прежнему считается по реальному файлу: сканер считает элементы экспертных
тензоров в заголовке GGUF и отдаёт стратегию `streamed`. Ни списка моделей, ни
захардкоженной таблицы памяти здесь нет.

```yaml
engine: strata
family: qwen4-35b-a3b   # селектор семейства Strata, передаётся в шаблон
strata_model: UD-IQ4_XS # имя размера Strata; нужно для GGUF из двух шардов
context: 131072         # 128k — обычная цель для кодинг-агентов
```

`device` для модели Strata игнорируется: размещение выбирается по VRAM и доле
экспертов, а принудительные `cpu` или `hybrid` только спрятали бы рабочую
модель.

Fit читает все шарды, а не только тот, что передаётся движку. Тензор
`per_layer_token_embd` (engram Qwen4) стримится с SSD и исключается из оценки
resident и общей памяти.

Команду сканер не придумывает. Шаблон задаёт оператор в
`config/defaults.yaml`. `docker/strata` собирает один образ, в котором живут
llama-swap, llama-server и движок Strata, и кладёт туда `strata-serve` —
обёртку, которая держит движок на переднем плане:

```yaml
strata_cmd: >-
  env FAMILY={family} MODEL={strata_model} MODEL_PATH={model_dir}
  CONTEXT={context} STRATA_PRESET={id} STRATA_DATA_DIR=/data/strata
  STRATA_ARENA_PIN_GIB=10 strata-serve --port {port}
```

Плейсхолдеры: `{port}` (превращается в `${PORT}` llama-swap), `{id}`,
`{context}`, `{family}`, `{model}` (основной файл GGUF), `{model_dir}` (папка
модели) и `{strata_model}` (имя размера Strata, например `UD-IQ4_XS`). Шаблон
должен держать процесс на переднем плане: `strata launch` запускает сервер и
возвращает управление, поэтому `strata-serve` запускает его, ждёт и
останавливает движок по SIGTERM. Файлы модели читаются на месте, а
подготовленный пак лежит в томе `strata_data`. Когда в конфиге есть модель
Strata, сканер поднимает `healthCheckTimeout` llama-swap до 1800 с: первый
запуск готовит пак, и 120 с по умолчанию его бы обрезали.

Если конфигурация неполная, модель остаётся в инвентаре как `unlaunchable`, а
не запускается сломанной:

| `reason_code` | Значение |
| --- | --- |
| `strata_cmd_unset` | `strata_cmd` пуст в `config/defaults.yaml` |
| `strata_family_missing` | в шаблоне есть `{family}`, но в overrides нет `family` |
| `strata_model_missing` | в шаблоне есть `{strata_model}`, но в overrides нет `strata_model` |
| `strata_cmd_invalid` | в шаблоне неизвестный плейсхолдер или лишняя скобка |
| `strata_requires_moe` | в файле нет экспертных тензоров, Strata его не обслужит |

Чего это не даёт:

- Плотные модели остаются на llama.cpp. `engine` задаётся на модель, поэтому
  оба движка сосуществуют; из пути llama.cpp пропадает только модель Strata.
- Strata поддерживает короткий список семейств моделей. Всё остальное обязано
  остаться на llama.cpp, что бы ни говорил вердикт.
- Разделение экспертов — оценка по числу элементов тензоров, а не байт-в-байт
  план. Итоговое размещение всё равно выбирает тюнер Strata.
- Скорость — свойство машины. На медленной DDR видеокарта может простаивать;
  перед заменой модели на llama.cpp измерьте prefill и декод на том контексте,
  с которым будете работать. Модель больше VRAM + RAM отклоняется: подкачка
  экспертов с SSD — отдельный компромисс.

## Preflight

<a href="assets/diagrams/ru/12-use-cases.png"><img src="assets/diagrams/ru/12-use-cases.png" alt="Прецеденты" width="100%"></a>

*Прецеденты вокруг моделей, preflight и проверки. [Editable source](DIAGRAMS.ru.md)*

Проверить одну модель, не загружая её:

```powershell
.\platforms\windows\server.ps1 preflight qwen3-14b -Json
```

```bash
./platforms/linux/server.sh preflight qwen3-14b --json
```

Код выхода 0 — ok, 2 — отказ, 1 — control-сервис недоступен. Тот же объект
отдаёт `GET /preflight/<id>` на порту control. Ничего не загружается и не
выгружается.

```json
{
  "model": "qwen3-14b",
  "ok": false,
  "code": "vram_insufficient",
  "message": "needs 12.44 GiB at 4096 tokens; VRAM budget 11.25 GiB and RAM budget 30.0 GiB",
  "details": {
    "device": "too_big",
    "context": 4096,
    "ctx_min": 4096,
    "ctx_max": 0,
    "need_bytes": 13358000000,
    "budget_bytes": 0,
    "reason_code": "insufficient_memory",
    "vram_budget_bytes": 12079595520,
    "ram_budget_bytes": 32212254720
  },
  "suggestions": ["kv_cache: q4_0", "device: cpu"]
}
```

Коды: `ok`, `model_missing`, `gguf_invalid`, `vram_insufficient`,
`ram_insufficient`, `engine_unavailable`. `verify` вызывает preflight перед
циклом холодных стартов и пропускает модели, получившие отказ.

## Refresh и verify

```bash
# Windows
.\platforms\windows\server.ps1 refresh

# Linux
./platforms/linux/server.sh refresh
```

Сканер также опрашивает папку каждые 60 секунд. Новый файл появляется в
`GET /v1/models` без рестарта контейнеров.

```bash
curl -s http://HOST:8080/v1/models -H "Authorization: Bearer $API_KEY"
```

## Capture запросов при отладке модели

Capture запросов и ответов по умолчанию выключены: сгенерированный конфиг
ставит `captureBuffer: 0`, поэтому текст промптов и ответов не пишется под
`/data`. Чтобы посмотреть, что llama-swap отправляет модели, включи capture с
ограниченным буфером и периодом хранения в `.env`:

```bash
CAPTURE_BUFFER_MB=32
CAPTURE_RETENTION_HOURS=24
```

Пересоздай контейнер control (`docker compose up -d control`), выполни
`refresh`, затем открой страницу Activity в `/ui`. Capture лежат в
`/data/metrics_captures.db`; control удаляет строки старше периода хранения.
Поставь `CAPTURE_BUFFER_MB=0` и пересоздай контейнер control, когда закончишь.
Не оставляй capture включёнными и не вставляй сохранённые промпты в issues.

## Модели только на CPU

Поставь `device: cpu`. На Windows модель работает внутри Docker/WSL-виртуалки,
поэтому лимит памяти VM должен быть достаточно большим. На Linux используется
память контейнера. Сканер учитывает KV-кэш и оверхед, но не может изменить лимит
VM; `doctor` показывает его.

Сканер по умолчанию оставляет mmap включённым. Текущие сборки llama.cpp больше
не принимают удалённый флаг `--no-mmap`, поэтому `--no-mmap` добавляется только
при явном `no_mmap: true` для старого бинаря. Если текущей сборке нужно старое
поведение, передай `flags: ["--load-mode", "none"]`.

## Tool calling

По умолчанию `tools: false`. Ставь `tools: true` для моделей, которые точно
умеют вызывать инструменты. Тогда сканер добавляет `--jinja` и заявляет
возможность в `/v1/models`. Проверь это из OpenCode, прежде чем полагаться.
