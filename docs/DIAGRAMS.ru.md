# Диаграммы архитектуры

**Русский** | [English](DIAGRAMS.md)

Эти диаграммы построены по коду в `core/scanner/`, `compose.yaml`,
`config/defaults.yaml` и платформенным адаптерам. Это разные уровни одной
системы: контекст, контейнеры, пакеты, компоненты, классы, объекты,
развёртывание, данные, поведение и жизненный цикл.

Исходники Mermaid лежат в репозитории вместе с документацией. Десять ключевых
диаграмм также сохранены как PNG-превью в `docs/assets/diagrams/`; редактируемый
исходник Mermaid свёрнут под каждым превью. Уровни C4 context и containers
нарисованы как flowchart для предсказуемой раскладки; по содержанию они
соответствуют C4. Остальные диаграммы используют нативные типы Mermaid.

## Указатель диаграмм

| Группа | Диаграмма | На какой вопрос отвечает |
| --- | --- | --- |
| Структура | Контекст (C4-style) | Кто пользуется депо и что находится снаружи? |
| Структура | Контейнеры (C4-style) | Какие процессы и хранилища работают на хосте? |
| Структура | Пакеты | Как зависят друг от друга модули Python? |
| Структура | Компоненты | Из каких частей состоит control-сервис? |
| Структура | Классы | Какие классы владеют состоянием и поведением? |
| Структура | Объекты | Как выглядит одна реальная запись inventory? |
| Структура | Композитная структура | Как `AppState` собран из портов и частей? |
| Структура | Развёртывание (Docker) | Что работает в контейнерах, томах и сетях? |
| Структура | Развёртывание (macOS) | Что меняется, когда движок запущен нативно? |
| Структура | Профиль | Какие стереотипы UML описывают домен? |
| Структура | Модель данных | Как связаны inventory, fit, state и Activity? |
| Поведение | Прецеденты | Что могут оператор, клиент и мониторинг? |
| Поведение | Активность (скан) | Как выполняется один `scan_once`? |
| Поведение | Последовательность (холодный старт) | Как запрос запускает и переключает модель? |
| Поведение | Последовательность (дашборд) | Как собирается ответ дашборда? |
| Поведение | Конечный автомат | Как модель переходит между состояниями? |
| Поведение | Коммуникация | Какие объекты участвуют в `/api/models`? |
| Поведение | Тайминг | Когда модель становится hot, warm и выгружается? |
| Поведение | Обзор взаимодействий | Как связаны циклы скана, состояния и HTTP? |

## 1. Контекст системы (C4-style)

![Контекст системы](assets/diagrams/ru/01-context.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    subgraph actors["Actors and external systems"]
        direction TB
        operator["Operator"]
        client["OpenAI client"]
        monitoring["Monitoring stack"]
        exporter["Host exporter"]
    end

    subgraph depot["Model Depot host"]
        direction TB
        control["Control service"]
        swap["llama-swap"]
        models[("GGUF store")]
    end

    client -->|"OpenAI API"| swap
    operator -->|"dashboard + API"| control
    monitoring -->|"scrapes"| control
    monitoring -->|"scrapes"| swap
    exporter -->|"host metrics"| monitoring
    control -->|"config"| swap
    swap -->|"loads"| models
    control -->|"metadata"| models
```

</details>

Контекст показывает две публичные точки входа: `:8080` для OpenAI-трафика и
`:9095` для оператора. Мониторинг читает метрики control и движка, а host
exporter питает стек мониторинга. Файлы моделей — общий источник истины для
сканера и движка.

## 2. Контейнеры (C4-style)

![Контейнеры](assets/diagrams/ru/02-containers.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    operator["Operator"]
    client["OpenAI client"]
    monitoring["Monitoring profile"]

    subgraph depot["Model Depot host"]
        direction TB
        subgraph app["Application containers"]
            direction LR
            control["control :9095"]
            swap["llama-swap :8080"]
        end
        subgraph stores["Mounted state"]
            direction LR
            models[("MODELS_DIR")]
            config[("config/")]
            data[("config/data/")]
        end
    end

    client -->|"OpenAI API"| swap
    operator -->|"dashboard"| control
    control -->|"writes"| config
    swap -->|"watches"| config
    control -->|"metadata"| models
    swap -->|"loads"| models
    control -->|"state"| data
    swap -->|"Activity"| data
    monitoring -->|"scrapes"| control
    monitoring -->|"scrapes"| swap
```

</details>

`control` — процесс на Python, который сканирует `MODELS_DIR`, рендерит конфиг
и отдаёт дашборд. `llama-swap` — единственный процесс на `/v1`; он запускает
`llama-server` по требованию и выгружает его по TTL. Профиль мониторинга
опционален: без него страницы моделей, активности и диагностики продолжают
работать.

## 3. Зависимости пакетов

```mermaid
flowchart TB
    subgraph scanner["core/scanner"]
        scan["scan.py"]
        fit["fit.py"]
        gguf["gguf_meta.py"]
        preflight["preflight.py"]
        health["health.py"]
        lifecycle["lifecycle.py"]
        gateway["gateway.py"]
        logutil["logutil.py"]
        webui["webui.py"]
        static["static/"]
    end

    subgraph adapters["platforms/"]
        windows["windows/*.ps1"]
        linux["linux/*.sh"]
        macos["macos/"]
    end

    subgraph runtime["runtime output"]
        config["config/llama-swap.yaml"]
        inventory["config/inventory.json"]
        cache["config/data/scan_cache.json"]
        state["config/data/state.json"]
    end

    scan --> fit
    scan --> gguf
    scan --> preflight
    scan --> health
    scan --> lifecycle
    scan --> logutil
    scan --> gateway
    scan --> webui
    webui --> static
    health --> logutil
    lifecycle --> logutil
    windows -.->|"compose / API"| scan
    linux -.->|"compose / API"| scan
    macos -.->|"host Python / API"| scan
    scan -->|writes| config
    scan -->|writes| inventory
    scan -->|writes| cache
    lifecycle -->|writes| state
```

`preflight.py` не импортирует `fit.py`: он читает решение fit, уже записанное в
inventory. Пунктирные рёбра из `platforms/` — это границы процессов, а не
Python-импорты.

## 4. Компоненты

![Компоненты](assets/diagrams/ru/04-components.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    subgraph control["control container / process :9095"]
        http["HTTP server<br/>Handler"]
        pages["Оболочка дашборда<br/>webui.py + static/"]
        app["AppState<br/>оркестрация и payloads"]
        scan["Scanner<br/>discover + scan_once"]
        fit["Fit<br/>fit_model + kv_bytes"]
        gguf["GGUF parser<br/>parse_gguf"]
        pre["Preflight<br/>build_preflight"]
        health["Health<br/>Readiness"]
        life["Lifecycle<br/>LifecycleTracker"]
        act["Activity<br/>ActivityMetrics"]
        eng["Engine client<br/>EngineClient"]
        promc["Prometheus client"]
        lokic["Loki client"]
        logs["logutil<br/>JSON-логи"]
    end

    subgraph engine["llama-swap :8080"]
        router["Router and model supervisor"]
        lserver["llama-server<br/>GPU or CPU"]
    end

    subgraph stores["Хранилища"]
        models[("MODELS_DIR<br/>GGUF files")]
        config[("config/<br/>llama-swap.yaml, inventory.json")]
        data[("data/<br/>state.json, metrics.db, scan_cache.json")]
    end

    subgraph obs["Monitoring profile"]
        prom["Prometheus"]
        grafana["Grafana"]
        loki["Loki"]
        alloy["Alloy"]
    end

    http --> pages
    http --> app
    http --> health
    http --> pre
    app --> act
    app --> life
    app --> eng
    app --> promc
    app --> lokic
    app --> scan
    scan --> gguf
    scan --> fit
    scan --> config
    scan --> data
    scan --> models
    life --> data
    act --> data
    eng --> router
    router --> lserver
    router --> models
    prom --> http
    prom --> router
    grafana --> prom
    grafana --> loki
    alloy --> loki
```

</details>

## 5. Классы

```mermaid
classDiagram
    direction LR

    class BaseHTTPRequestHandler

    class Handler {
        +do_GET()
        +do_POST()
        +do_PUT()
        -_route()
        -_chat()
    }

    class AppState {
        +config_dir
        +inventory
        +activity
        +engine
        +readiness
        +lifecycle
        +refresh_lifecycle()
        +inventory_payload()
        +metrics()
    }

    class ActivityMetrics {
        +db_path
        +latest()
        +rows()
    }

    class LifecycleTracker {
        +hot_window_seconds
        +refresh()
        +snapshot()
    }

    class Readiness {
        +snapshot()
    }

    class EngineClient {
        +running()
        +load()
        +unload()
        +chat_stream()
    }

    class PrometheusClient {
        +query_range()
    }

    class LokiClient {
        +query_range()
    }

    class GatewayError {
        +code
        +message
        +status
    }

    class scan_module["scan.py"] {
        <<module>>
        +discover()
        +scan_once()
        +render_config()
    }

    class fit_module["fit.py"] {
        <<module>>
        +fit_model()
        +kv_bytes()
    }

    class gguf_module["gguf_meta.py"] {
        <<module>>
        +parse_gguf()
    }

    class preflight_module["preflight.py"] {
        <<module>>
        +build_preflight()
    }

    class health_module["health.py"] {
        <<module>>
        +Readiness
        +model_readiness()
    }

    class make_handler {
        <<factory>>
        +make_handler()
    }

    Handler --|> BaseHTTPRequestHandler
    make_handler ..> Handler : creates
    Handler --> AppState : uses
    Handler --> Readiness : /readyz
    Handler ..> preflight_module : /preflight
    Handler ..> GatewayError : maps
    AppState *-- ActivityMetrics
    AppState *-- Readiness
    AppState *-- LifecycleTracker
    AppState --> EngineClient
    AppState --> PrometheusClient
    AppState --> LokiClient
    AppState ..> scan_module : scan loop
    AppState ..> fit_module : via inventory
    scan_module ..> fit_module
    scan_module ..> gguf_module
    scan_module ..> preflight_module
    EngineClient ..> GatewayError : raises
    PrometheusClient ..> GatewayError : raises
    LokiClient ..> GatewayError : raises
    LifecycleTracker ..> ActivityMetrics : latest rows
```

`scan_once` — функция, а не метод `AppState`. Блоки `scan_module` и `fit_module`
показывают модульные компоненты как классы, чтобы связи читались проще.

## 6. Снимок объектов

```mermaid
classDiagram
    direction LR

    class appState {
        <<AppState instance>>
        config_dir = "/config"
        swap_url = "http://llama-swap:8080"
        api_key = "***"
        inventory = inventory.json
    }

    class qwen {
        <<Model>>
        id = "qwen3-14b"
        quant = "Q4_K_M"
        size_bytes = 8.4e9
        device = "gpu"
        context = 32768
        verdict = "fits"
        reason_code = "fits_vram"
    }

    class gpuStrategy {
        <<Strategy>>
        device = "gpu"
        fits = true
        ctx_max = 32768
        budget_bytes = 12.0e9
    }

    class cpuStrategy {
        <<Strategy>>
        device = "cpu"
        fits = true
        ctx_max = 16384
        budget_bytes = 30.0e9
    }

    class lifecycleRecord {
        <<LifecycleRecord>>
        state = "hot"
        state_since = "2026-12-05T14:00:00Z"
        last_error = ""
    }

    class activityRow {
        <<Activity row>>
        id = 42
        model_id = "qwen3-14b"
        status = 200
        output_tokens = 512
    }

    appState --> qwen : models[0]
    qwen *-- gpuStrategy : strategies[0]
    qwen *-- cpuStrategy : strategies[2]
    qwen --> lifecycleRecord : observed as
    qwen --> activityRow : latest
```

Числа иллюстративные. Они показывают форму одной записи inventory, а не
конкретное развёртывание.

## 7. Композитная структура `AppState`

```mermaid
flowchart TB
    subgraph appState["appState : AppState"]
        direction TB
        httpPort["«port» control HTTP :9095"]
        enginePort["«port» engine :8080"]
        promPort["«port» Prometheus :9090"]
        lokiPort["«port» Loki :3100"]
        scanPart["«part» scan loop :60 s"]
        statePart["«part» state loop :5 s"]
        invPart["«part» inventory cache"]
        actPart["«part» activity : ActivityMetrics"]
        lifePart["«part» lifecycle : LifecycleTracker"]
        readyPart["«part» readiness : Readiness"]
        enginePart["«part» engine : EngineClient"]
        promPart["«part» prom : PrometheusClient"]
        lokiPart["«part» loki : LokiClient"]
    end

    browser["Operator browser"] --> httpPort
    httpPort --> invPart
    httpPort --> actPart
    httpPort --> readyPart
    httpPort --> enginePart
    httpPort --> promPart
    httpPort --> lokiPart
    scanPart --> invPart
    statePart --> lifePart
    statePart --> actPart
    invPart --> lifePart
    enginePart --> enginePort
    promPart --> promPort
    lokiPart --> lokiPort
    lifePart --> stateFile[("state.json")]
```

`httpPort` обслуживает внутренний `Handler`. Цикл скана и цикл состояния
используют общий `AppState`, но с разной частотой: 60 секунд для скана и
5 секунд для жизненного цикла.

## 8. Развёртывание — Docker-хост

```mermaid
flowchart TB
    client["OpenAI client"]
    browser["Operator browser"]

    subgraph host["Physical host or VM"]
        direction TB
        subgraph docker["Docker Engine / Docker Desktop"]
            direction LR
            subgraph core["Core stack"]
                direction TB
                control["control :9095"]
                swap["llama-swap :8080"]
                subgraph mounts["Shared mounts"]
                    direction LR
                    models[("MODELS_DIR :ro")]
                    cfg[("config/ :rw")]
                    data[("config/data/")]
                end
            end
            subgraph mon["Monitoring profile"]
                direction TB
                prom["Prometheus :9090"]
                grafana["Grafana :3000"]
                loki["Loki :3100"]
                alloy["Alloy"]
                cadvisor["cAdvisor :8081"]
            end
        end
        gpu["GPU + driver"]
        hostExp["Host exporter"]
    end

    client -->|":8080/v1"| swap
    browser -->|":9095"| control
    control -->|"config + /running"| swap
    prom -->|"scrape"| control
    prom -->|"scrape"| swap
    grafana --> prom
    grafana --> loki
    alloy -->|"logs"| loki
    gpu -.->|"CUDA / Vulkan"| swap
    hostExp -->|"metrics"| prom
```

`control` и `llama-swap` совместно используют `config/`, `config/data/` и
`MODELS_DIR`. Они сгруппированы в **Shared mounts**, а не соединены шестью
рёбрами монтирования — так развёртывание читается легче. Healthcheck `control`
управляет стартом `llama-swap`; используется именно `/healthz`, потому что
`/readyz` проверяет `llama-swap`. cAdvisor — опциональный профиль.

## 9. Развёртывание — macOS native

```mermaid
flowchart TB
    client["OpenAI client"]
    browser["Operator browser"]

    subgraph mac["macOS Apple Silicon"]
        direction TB
        subgraph native["Native processes"]
            direction LR
            scanner["scan.py :9095"]
            swap["llama-swap :8080"]
            server["llama-server (Metal)"]
        end
        subgraph paths["Shared paths"]
            direction LR
            cfg[("config/")]
            models[("MODELS_DIR")]
        end
        subgraph docker["Docker: monitoring only"]
            direction LR
            prom["Prometheus"]
            grafana["Grafana"]
            loki["Loki"]
            alloy["Alloy"]
        end
        gpu["Unified memory"]
    end

    client --> swap
    browser --> scanner
    swap -->|"starts"| server
    scanner -->|"poll /running"| swap
    prom -->|"scrape :8080"| swap
    prom -->|"scrape :9095"| scanner
    grafana --> prom
    grafana --> loki
    alloy --> loki
    gpu -.->|"Metal"| server
```

Сканер и `llama-swap` совместно используют `config/` и `MODELS_DIR` на хосте;
они сгруппированы в **Shared paths**, а не соединены рёбрами монтирования.
Docker нужен только для мониторинга: он скрейпит нативные сервисы через
`host.docker.internal`. Metal доступен только нативному `llama-server`. Fit
использует `memory_model: unified`; бюджеты VRAM и RAM берутся из одного
пула.

## 10. Профиль UML

```mermaid
classDiagram
    direction LR

    class Model {
        <<model>>
        +String id
        +String quant
        +int size_bytes
        +Path source
        +bool tools
        +int ttl
    }

    class FitDecision {
        <<fit-decision>>
        +String device
        +int context
        +String verdict
        +String reason_code
        +int ctx_min
        +int ctx_max
        +int budget_bytes
    }

    class Strategy {
        <<strategy>>
        +String device
        +bool fits
        +int budget_bytes
        +int ctx_max
        +String reason_code
    }

    class Override {
        <<override>>
        +String device
        +int context
        +String kv_cache
        +bool tools
        +list flags
    }

    class LifecycleRecord {
        <<lifecycle-record>>
        +String state
        +String state_since
        +String last_error
        +String last_activity
    }

    class GatewayFailure {
        <<gateway-failure>>
        +String code
        +String message
        +int status
    }

    class ReadinessCheck {
        <<readiness-check>>
        +bool ok
        +String error
    }

    Model "1" --> "1" FitDecision : fit
    Model "1" --> "1" Override : constrains
    FitDecision "1" *-- "3" Strategy : evaluates
    Model "1" --> "1" LifecycleRecord : observed as
    GatewayFailure ..> ReadinessCheck : reports
```

Это доменный профиль `DepotProfile`: стереотипы соответствуют словарям,
которыми обмениваются сканер, inventory, трекер жизненного цикла и gateway.
Tagged values вроде `ttl=3600`, `device=gpu` и `state=hot` описаны в тексте, а
не в плавающих заметках, поэтому они не перекрывают связи. Это доменный
профиль, а не универсальное расширение UML.

## 11. Модель данных (ER)

```mermaid
erDiagram
    INVENTORY ||--o{ MODEL : contains
    MODEL ||--o{ STRATEGY : evaluates
    MODEL ||--|| LIFECYCLE_RECORD : observed-as
    MODEL ||--o{ ACTIVITY_ROW : records
    RESOURCES ||--o{ MODEL : budgets
    SCAN_CACHE }o--|| MODEL : caches

    INVENTORY {
        string generated_at
        json resources
    }

    MODEL {
        string id PK
        string name
        string quant
        int size_bytes
        string device
        int context
        string verdict
        string reason_code
        int ctx_min
        int ctx_max
        int budget_bytes
    }

    STRATEGY {
        string device PK
        bool fits
        int budget_bytes
        int ctx_min
        int ctx_max
        int need_bytes_min
        int need_bytes_max
        string reason_code
    }

    LIFECYCLE_RECORD {
        string model_id PK
        string state
        string state_since
        string last_error
        string last_activity
        int last_activity_id
    }

    ACTIVITY_ROW {
        int id PK
        string model_id FK
        string task
        float ts_created
        int resp_status_code
        int input_tokens
        int output_tokens
        int cache_tokens
        int reasoning_tokens
        float duration_ms
        float tokens_per_second
        string error_msg
    }

    RESOURCES {
        string platform
        string memory_model
        int system_memory_total_bytes
        int system_memory_budget_bytes
        int accelerator_memory_total_bytes
    }

    SCAN_CACHE {
        string path PK
        int mtime
        int size
        json meta
        string error
    }
```

`ACTIVITY_ROW` — реальная таблица SQLite, которую читает `ActivityMetrics`.
`INVENTORY`, `LIFECYCLE_RECORD`, `RESOURCES` и `SCAN_CACHE` — логические
сущности на основе JSON-документов; они показаны, чтобы связи были явными.

## 12. Прецеденты

![Прецеденты](assets/diagrams/ru/12-use-cases.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    subgraph actors["Actors"]
        direction TB
        operator((Operator))
        client((OpenAI client))
        monitoring((Prometheus / Grafana))
        host((Host script))
    end

    subgraph cases["Model Depot use cases"]
        direction TB
        subgraph opCases["Operator"]
            direction TB
            dashboard([Browse dashboard])
            load([Load or unload])
            preflight([Preflight one model])
            refresh([Refresh inventory])
            add([Add a GGUF model])
        end
        subgraph clientCases["Client"]
            direction TB
            request([Request chat completion])
            list([List available models])
        end
        subgraph monCases["Monitoring"]
            scrape([Scrape metrics and logs])
        end
        subgraph hostCases["Host"]
            doctor([Run doctor / verify])
        end
        subgraph internals["System capabilities"]
            direction TB
            scan([Discover and fit models])
            start([Start llama-server])
            state([Observe lifecycle state])
        end
    end

    operator --> opCases
    client --> clientCases
    monitoring --> monCases
    host --> hostCases
```

</details>

Диаграмма группирует прецеденты по акторам. `Preflight`, refresh и add
переиспользуют скан; запрос чата запускает `llama-server`; дашборд и метрики
наблюдают жизненный цикл. Эти include-связи описаны здесь, а не нарисованы
длинными пересекающимися рёбрами. `Preflight` никогда не загружает модель, а
`Dashboard` читает то же состояние, которое отдаёт `/metrics`.

## 13. Активность — один скан

```mermaid
flowchart TB
    start((start)) --> resolve["resolve MODELS_DIR"]
    resolve --> discover["discover()<br/>обход каталогов, группировка шардов и mmproj"]
    discover --> loop{"есть ещё записи?"}
    loop -- no --> render["render_config()"]
    loop -- yes --> stat["path_size()<br/>stat файлов, size и mtime"]
    stat --> cache{"cache hit?<br/>тот же size и mtime"}
    cache -- yes --> meta["meta из scan_cache.json"]
    cache -- no --> parse["parse_gguf()<br/>только заголовок и метаданные"]
    parse --> parseOk{"GGUF читается?"}
    parseOk -- no --> error["decision = error<br/>reason_code = gguf_unreadable"]
    parseOk -- yes --> fit["fit_model()<br/>стратегии gpu, hybrid и cpu"]
    meta --> fit
    fit --> verdict{"verdict?"}
    verdict -- "too_big / error" --> noCmd["cmd = пусто<br/>остаётся в inventory"]
    verdict -- "fits / forced / slow / hybrid" --> cmd["build_cmd()<br/>аргументы llama-server"]
    error --> next["добавить запись в inventory"]
    noCmd --> next
    cmd --> next
    next --> loop
    render --> write["атомарно записать config, inventory и cache"]
    write --> prune["prune captures, если включены"]
    prune --> log["залогировать итог скана и строки по моделям"]
    log --> done((done))
```

Модели `too_big` и `error` остаются в `inventory.json`, но не попадают в
сгенерированный `llama-swap.yaml`. `ctx_max: 0` означает, что модель не
помещается даже при минимальном контексте.

## 14. Последовательность — холодный старт и переключение

![Холодный старт и переключение](assets/diagrams/ru/14-sequence-cold-start.png)

<details>
<summary>Mermaid source</summary>

```mermaid
sequenceDiagram
    autonumber
    participant C as OpenAI client
    participant S as llama-swap :8080
    participant L as llama-server
    participant K as control :9095
    participant P as Prometheus

    C->>S: POST /v1/chat/completions {model: X}
    S->>S: route model X and check /running
    alt другая модель уже загружена
        S->>L: остановить предыдущий llama-server
    end
    S->>L: запустить сгенерированную команду<br/>--port, -m, -ngl/-t, -c, --metrics
    L-->>S: ready
    S-->>C: SSE stream

    loop каждые 5 с
        K->>S: GET /running
        S-->>K: [{model: X, state: ready}]
        K->>K: LifecycleTracker.refresh() -> hot
        K->>K: записать state.json при переходе
    end

    loop каждые 5 с
        P->>K: GET /metrics
        P->>S: GET /upstream/X/metrics
    end
```

</details>

Сгенерированная команда — контракт между сканером и движком. `llama-swap`
следит за файлом конфигурации, поэтому refresh не требует перезапуска
контейнера.

## 15. Последовательность — чтение дашборда

![Чтение дашборда](assets/diagrams/ru/15-sequence-dashboard.png)

<details>
<summary>Mermaid source</summary>

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant H as Handler
    participant A as AppState
    participant I as inventory.json
    participant S as llama-swap
    participant M as ActivityMetrics
    participant L as LifecycleTracker
    participant P as Prometheus
    participant K as Loki

    B->>H: GET /api/overview
    H->>A: overview_payload()
    A->>A: refresh_lifecycle()
    A->>I: read inventory
    A->>S: GET /running (5 s cache)
    S-->>A: running models
    A->>M: latest() per model
    M-->>A: latest Activity rows
    A->>L: refresh(models, running, engine_ok, activity)
    L-->>A: states, last errors
    A-->>H: counts, models, activity totals
    H-->>B: JSON

    opt /api/charts
        B->>H: GET /api/charts?range=1h
        H->>A: charts_payload("1h")
        par панели параллельно
            A->>P: query_range(...)
            P-->>A: series
        end
        A-->>H: panels
        H-->>B: JSON
    end

    opt /api/logs
        B->>H: GET /api/logs?service=control
        H->>A: logs_payload("control")
        A->>K: query_range(...)
        K-->>A: log lines
        A-->>H: lines
        H-->>B: JSON
    end
```

</details>

Браузер никогда не обращается к Prometheus, Loki или Grafana напрямую:
дашборд использует только origin control-сервиса.

## 16. Конечный автомат — жизненный цикл

![Конечный автомат жизненного цикла](assets/diagrams/ru/16-state-machine.png)

<details>
<summary>Mermaid source</summary>

```mermaid
stateDiagram-v2
    direction LR
    [*] --> cold
    cold --> loading: request starts model
    loading --> hot: /running = ready
    loading --> failed: new 5xx Activity row
    hot --> warm: hot_window elapsed
    warm --> hot: new Activity row
    hot --> unloading: TTL or explicit stop
    warm --> unloading: TTL or explicit stop
    unloading --> cold: gone from /running
    failed --> cold: new successful Activity row
    cold --> unavailable: engine down or verdict too_big / error
    unavailable --> cold: engine reachable and runnable
```

</details>

Любое состояние становится `unavailable`, когда движок недоступен; на
диаграмме показан только путь `cold -> unavailable`, чтобы раскладка осталась
читаемой. `failed` держится, пока успешная загрузка или запрос его не сбросят;
`hot_window_seconds` по умолчанию равен 300. У трекера нет таймеров: каждый
refresh пересчитывает состояние из `/running`, последней строки Activity и
сохранённых опорных точек в `state.json`.

## 17. Коммуникация — `/api/models`

![Коммуникация для /api/models](assets/diagrams/ru/17-communication.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    B["Browser"]
    H["Handler"]
    A["appState : AppState"]
    R["refreshLifecycle"]
    I["inventory.json"]
    E["engine : EngineClient"]
    S["llama-swap"]
    M["activity : ActivityMetrics"]
    DB[("metrics.db")]
    L["lifecycle : LifecycleTracker"]
    ST[("state.json")]

    B -->|"1 GET /api/models"| H
    H -->|"2 inventory_payload()"| A
    A -->|"3 refresh_lifecycle()"| R
    R -->|"4 read"| I
    R -->|"5 running_snapshot()"| E
    E -->|"6 GET /running"| S
    R -->|"7 latest()"| M
    M -->|"8 read"| DB
    R -->|"9 refresh(models, running, engine_ok, activity)"| L
    L -->|"10 write on transition"| ST
    A -->|"11 generated_at, resources, models"| H
    H -->|"12 200 JSON"| B
```

</details>

Номера показывают порядок взаимодействия для одного запроса. Тот же путь
`refresh_lifecycle` используют `/inventory`, `/state`, `/api/overview` и
`/metrics`.

## 18. Тайминг — hot, warm и TTL

![Тайминг hot, warm и TTL](assets/diagrams/ru/18-timing.png)

<details>
<summary>Mermaid source</summary>

```mermaid
gantt
    title Жизненный цикл одной модели (hot_window = 300 с, TTL = 3600 с)
    dateFormat X
    axisFormat %s
    todayMarker off

    section A
    Hot window               :active, a1, 0, 300s
    Warm, idle               :a2, 300, 3600
    TTL unload -> cold       :crit, milestone, a3, after a2, 1s

    section B
    Hot window               :active, b1, 0, 300s
    Warm                     :b2, after b1, 900s
    Hot again                :active, b3, 1200, 300s
    Warm again               :b4, 1500, 3600
    TTL unload -> cold       :crit, milestone, b5, after b4, 1s
```

</details>

`hot_window_seconds` отделяет `hot` от `warm`; `ttl_seconds` — момент, когда
`llama-swap` выгружает простаивающую модель. Сценарий A — без новых запросов;
сценарий B — второй запрос на 1200 с. Новый запрос или успешная загрузка
сбрасывают `failed` и заново открывают hot-окно.

## 19. Обзор взаимодействий — циклы runtime

![Обзор взаимодействий runtime](assets/diagrams/ru/19-interaction-overview.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart TB
    subgraph boot["Старт: scan.py --serve"]
        startup["лог старта и политики captures"]
        firstScan["scan_once() до запуска HTTP-сервера"]
        stateBuild["создать AppState<br/>readiness, lifecycle, clients"]
        listen["ThreadingHTTPServer :9095"]
        startup --> firstScan --> stateBuild --> listen
    end

    subgraph scanLoop["Цикл скана каждые 60 с"]
        discover["обнаружить GGUF"]
        fit["прочитать метаданные и посчитать fit"]
        render["отрендерить llama-swap.yaml"]
        write["записать inventory и cache"]
        discover --> fit --> render --> write
    end

    subgraph stateLoop["Цикл состояния каждые 5 с"]
        running["poll llama-swap /running"]
        latest["прочитать последние строки Activity"]
        refresh["LifecycleTracker.refresh()"]
        persist["записать state.json при переходе"]
        running --> refresh
        latest --> refresh
        refresh --> persist
    end

    subgraph httpLoop["HTTP-сервер :9095"]
        dashboard["страницы дашборда и /api/*"]
        health["/healthz, /readyz, /v2/*"]
        preflight["/preflight/<id>"]
        metrics["/metrics и /prom_targets"]
        chat["/api/chat -> /v1/chat/completions"]
    end

    subgraph dataPath["Путь запроса :8080"]
        client["OpenAI client"]
        swap["llama-swap"]
        engine["llama-server"]
        client --> swap --> engine
    end

    listen --> scanLoop
    listen --> stateLoop
    listen --> httpLoop
    scanLoop -->|"новый конфиг"| dataPath
    stateLoop --> metrics
    dashboard --> stateLoop
    health --> stateLoop
    preflight --> write
    chat --> swap
```

</details>

Цикл скана и цикл состояния — независимые потоки. Цикл скана владеет
inventory и сгенерированным конфигом; цикл состояния владеет наблюдаемым
жизненным циклом и `state.json`. HTTP-сервер читает оба через `AppState`.

## Сопровождение

Если диаграмма и код расходятся, прав код. Обновляйте диаграмму в том же
изменении, которое меняет поведение. Держите английский и русский файлы
синхронными; см. `AGENTS.md`.
