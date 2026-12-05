# Тесты моделей

[English](README.md) | **Русский**

Локальный последовательный eval моделей Model Depot. Каждая модель получает
чистый каталог, один `SPEC.md` и никакой истории предыдущего прогона. Модель
делает страницу, скрытый Playwright-набор проверяет результат.

Это стенд для замеров, а не часть control-сервиса.

## Текущая спека

`specs/3d-print-quote/SPEC.md` — это небольшой калькулятор проектов, а не одна
форма: проекты и фигурки, режимы SLA и FDM, пресеты материалов, авторасчёт
цены из банки/катушки, полная разбивка себестоимости, отчёты по проекту и
массовое изменение наценки. Проекты хранятся в `localStorage`, поэтому
страница по-прежнему открывается через `file://` без сервера и сети.

`evals/fixtures/reference` — эталонная реализация этой же спеки. Она нужна
только для проверки самого стенда; моделям её не дают.

## Требования

- Node.js 20+.
- Chrome или Microsoft Edge (Playwright использует установленный браузер
  через `EVAL_BROWSER_CHANNEL`, по умолчанию `chrome`).
- Запущенный Model Depot с доступными `/v1` и `/metrics`.
- `MODEL_DEPOT_API_KEY` в окружении или в `evals/.env`.

## Подготовка

```bash
cd evals
npm install
cp .env.example .env
# отредактируй .env: MODEL_DEPOT_API_KEY и при необходимости URL
```

`npm install` ставит только `playwright-core`; браузеры не скачиваются.
На Windows без Chrome задай `EVAL_BROWSER_CHANNEL=msedge`.

## Запуск

Одна модель, один цикл:

```bash
node run.mjs --models llamacpp/inkling-2-mini --cycles 1
```

Все пять поддерживаемых моделей:

```bash
node run.mjs \
  --models llamacpp/cyber-tiel-coder-35b-a3b,llamacpp/gemma-4-e4b-it,llamacpp/inkling-2-mini,llamacpp/qwen3.8-27b,llamacpp/swift-qwen3.8-27b \
  --cycles 1
```

Полезные опции:

```text
--timeout-min 30       таймаут на модель
--out evals/runs/id    каталог результатов
--tariff-rub-kwh 5     тариф электричества для оценки стоимости
--hardware-rub-hour 0  опциональная амортизация/аренда железа
--no-unload            не выгружать модели перед прогоном
--keep-temp            сохранить временные рабочие каталоги
```

Модели запускаются **последовательно**: Model Depot рассчитан на одну
загруженную модель. Не запускай раннер параллельно.

## Что происходит с каждой моделью

1. Выгружаем текущую модель и ждём пустой `/running`.
2. Создаём чистый временный каталог вне репозитория; копируем только `SPEC.md`.
3. Запускаем `opencode run --model <id>` с новой сессией (`--continue` и
   `--session` не используются).
4. Раз в секунду снимаем метрики `llamaswap_gpu_*`.
5. Останавливаем агента, ждём строки Activity и запускаем скрытый Playwright.
6. Копируем результат, скриншот, логи и `result.json` в `evals/runs/<run-id>/`.
7. Переходим к следующей модели.

Агент не видит этот стенд, приёмочные тесты и прошлые прогоны.
`evals/fixtures/reference` — эталонная страница только для проверки самого
стенда; моделям она не передаётся.

## Результаты

```text
evals/runs/<run-id>/
  summary.html       # карточки, скриншоты, метрики
  summary.md
  results.json
  models/<model>-cycle-N/
    workdir/         # ровно то, что сделала модель
    screenshots/
      desktop.png
      mobile.png
    agent.log
    acceptance.log
    result.json
```

Открой `summary.html` в браузере или `workdir/index.html` нужной модели.

## Метрики

### Качество

- `passed / total` и `pass_rate`;
- ошибки console;
- внешние сетевые запросы;
- скриншоты desktop и mobile.

Самопроверка агента полезна для его работы, но pass/fail решает только скрытый
набор тестов.

### Скорость

- `wallSeconds`;
- `coldStartSeconds` (от `cold` до `hot`);
- `firstAgentTextMs` (первый text-event ассистента минус старт агента; это не TTFT модели);
- шаги и tool calls агента;
- токены в секунду из Activity, если есть.

### Токены

`input`, `output`, `reasoning`, `cacheRead`, `cacheWrite` из JSON-событий
OpenCode плюс агрегаты из Activity llama-swap. Токены записываются, но это мера
работы, а не модель локальной стоимости.

### Железо и стоимость

Раннер снимает:

- `llamaswap_gpu_power_draw_watts`
- `llamaswap_gpu_util_percent`
- `llamaswap_gpu_memory_used_bytes`
- `llamaswap_cpu_util_percent`
- `llamaswap_memory_used_bytes`

Считает:

- `gpuWh = ∫ power dt`;
- `vramGibSeconds`;
- среднюю загрузку GPU и пиковую VRAM;
- опционально `energyRub = kWh × tariff`;
- опционально `hardwareRub = часы × ставка`;
- `costPerPassedTestRub` и `timePerPassedTestSeconds`.

Стоимость — оценка по мощности GPU, а не облачная цена. Для полной мощности
нужен ваттметр или настраиваемая база для CPU/системы. Не сравнивай модели
только по токенам.

## Как добавить спеку

Создай `specs/<name>/SPEC.md`:

- точка входа и разрешённые файлы;
- точная формула/поведение;
- стабильные `data-testid`;
- правила валидации;
- критерии приёмки.

Затем добавь скрытый набор в `acceptance/` и передай
`--spec specs/<name>/SPEC.md`. Конкретные проверочные значения в спеку не
клади, иначе модель сможет их захардкодить.

## Ограничения

- Модели с контекстом меньше системного prompt OpenCode и инструментов не
  смогут сделать страницу; `llamacpp/ornith-1.5-9b` (16K) намеренно не входит
  в список по умолчанию.
- Для скриншотов нужен Chrome/Edge и Playwright с доступом к браузеру.
- Прогон последовательный и может занимать десятки минут на цикл.
- Приватный OpenCode server получает `MODEL_DEPOT_API_KEY` через окружение.
  Логи и скопированные результаты вычищаются, но модель с доступом к shell
  теоретически может прочитать process environment. Если это важно,
  используй отдельный ключ.
