# Architecture diagrams

**English** | [Русский](DIAGRAMS.ru.md)

These diagrams are derived from the code in `core/scanner/`, `compose.yaml`,
`config/defaults.yaml` and the platform adapters. They are views of the same
system at different levels: context, containers, packages, components, classes,
objects, deployment, data, behavior and lifecycle.

The Mermaid sources are committed with the documentation. Ten key diagrams are
also committed as PNG previews under `docs/assets/diagrams/`; the editable
Mermaid source is collapsed below each preview. The C4 context and container
levels are drawn as flowcharts for predictable layout; their content follows
C4. Every other diagram uses a native Mermaid diagram type.

## Diagram index

| Group | Diagram | Question it answers |
| --- | --- | --- |
| Structure | Context (C4-style) | Who uses the depot, and what is outside it? |
| Structure | Containers (C4-style) | Which processes and stores run on the host? |
| Structure | Packages | How do the Python modules depend on each other? |
| Structure | Components | What are the control service's internal parts? |
| Structure | Classes | Which classes own which state and behavior? |
| Structure | Objects | What does one real inventory entry look like? |
| Structure | Composite structure | How is `AppState` assembled from ports and parts? |
| Structure | Deployment (Docker) | What runs in containers, volumes and networks? |
| Structure | Deployment (macOS) | What changes when the engine is native? |
| Structure | Profile | Which UML stereotypes describe the domain? |
| Structure | Data model | How are inventory, fit, state and Activity related? |
| Behavior | Use cases | What can an operator, client and monitoring do? |
| Behavior | Activity (scan) | How does one `scan_once` run? |
| Behavior | Sequence (cold start) | How does a request start and swap a model? |
| Behavior | Sequence (dashboard) | How is a dashboard response assembled? |
| Behavior | State machine | How does a model move between lifecycle states? |
| Behavior | Communication | Which objects collaborate for `/api/models`? |
| Behavior | Timing | When does a model become hot, warm and unloaded? |
| Behavior | Interaction overview | How do the scan, state and HTTP loops interact? |

## 1. System context (C4-style)

![System context](assets/diagrams/en/01-context.png)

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

The context shows the two public entry points: `:8080` for OpenAI traffic and
`:9095` for the operator. Monitoring reads the control and engine metrics; the
host exporter feeds the monitoring stack. Model files are the shared source of
truth between the scanner and the engine.

## 2. Container view (C4-style)

![Container view](assets/diagrams/en/02-containers.png)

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

`control` is the Python process that scans `MODELS_DIR`, renders the config and
serves the dashboard. `llama-swap` is the only process on `/v1`; it starts
`llama-server` on demand and unloads it after the TTL. The monitoring profile is
optional and can be omitted without losing the model, activity and diagnostics
pages.

## 3. Package dependencies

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

`preflight.py` does not import `fit.py`; it reads the fit decision already
stored in the inventory. The dotted edges from `platforms/` are process
boundaries, not Python imports.

## 4. Component view

![Component view](assets/diagrams/en/04-components.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart LR
    subgraph control["control container / process :9095"]
        http["HTTP server<br/>Handler"]
        pages["Dashboard shell<br/>webui.py + static/"]
        app["AppState<br/>orchestration and payloads"]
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
        logs["logutil<br/>JSON logs"]
    end

    subgraph engine["llama-swap :8080"]
        router["Router and model supervisor"]
        lserver["llama-server<br/>GPU or CPU"]
    end

    subgraph stores["Stores"]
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

## 5. Class view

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

`scan_once` is a function, not a method of `AppState`. The `scan_module` and
`fit_module` boxes are module-level collaborators shown as classes to keep the
relationships readable.

## 6. Object snapshot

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

The numbers are illustrative. They show the shape of one inventory entry, not a
specific deployment.

## 7. Composite structure of `AppState`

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

`httpPort` is served by the inner `Handler`. The scan loop and the state loop
share `AppState`, but they have different cadences: 60 seconds for the scan and
5 seconds for lifecycle state.

## 8. Deployment — Docker host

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

`control` and `llama-swap` share `config/`, `config/data/` and `MODELS_DIR`.
They are grouped under **Shared mounts** instead of drawing six mount edges,
which keeps the deployment readable. The `control` healthcheck gates
`llama-swap` start-up; the gate uses `/healthz` on purpose because `/readyz`
probes `llama-swap`. cAdvisor is an optional profile.

## 9. Deployment — macOS native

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

The scanner and `llama-swap` share `config/` and `MODELS_DIR` on the host; they
are grouped under **Shared paths** instead of drawing mount edges. Docker is
used only for monitoring and scrapes the native services through
`host.docker.internal`. Metal is available only to the native `llama-server`.
Device fit uses `memory_model: unified`; the VRAM and RAM budgets come from the
same pool.

## 10. UML profile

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

This is the `DepotProfile` domain profile: the stereotypes map one-to-one to the
dictionaries exchanged by the scanner, inventory, lifecycle tracker and gateway.
Tagged values such as `ttl=3600`, `device=gpu` and `state=hot` are documented in
the prose instead of floating notes, so they cannot overlap the relationships.
It is a domain profile, not a general-purpose UML extension.

## 11. Data model (ER)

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

`ACTIVITY_ROW` is the real SQLite table read by `ActivityMetrics`. `INVENTORY`,
`LIFECYCLE_RECORD`, `RESOURCES` and `SCAN_CACHE` are logical entities backed by
JSON documents; they are shown here to make the relationships explicit.

## 12. Use cases

![Use cases](assets/diagrams/en/12-use-cases.png)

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

The diagram groups use cases by actor. `Preflight`, refresh and add reuse the
scan; a chat request starts `llama-server`; the dashboard and metrics observe
lifecycle state. Those include relationships are described here instead of
drawn as long crossing edges. `Preflight` never loads a model, and `Dashboard`
reads the same state that `/metrics` exposes.

## 13. Activity — one scan

```mermaid
flowchart TB
    start((start)) --> resolve["resolve MODELS_DIR"]
    resolve --> discover["discover()<br/>walk directories, group shards and mmproj"]
    discover --> loop{"more entries?"}
    loop -- no --> render["render_config()"]
    loop -- yes --> stat["path_size()<br/>stat files, get size and mtime"]
    stat --> cache{"cache hit?<br/>same size and mtime"}
    cache -- yes --> meta["meta from scan_cache.json"]
    cache -- no --> parse["parse_gguf()<br/>header and metadata only"]
    parse --> parseOk{"GGUF readable?"}
    parseOk -- no --> error["decision = error<br/>reason_code = gguf_unreadable"]
    parseOk -- yes --> fit["fit_model()<br/>gpu, hybrid and cpu strategies"]
    meta --> fit
    fit --> verdict{"verdict?"}
    verdict -- "too_big / error" --> noCmd["cmd = empty<br/>keep in inventory"]
    verdict -- "fits / forced / slow / hybrid" --> cmd["build_cmd()<br/>llama-server arguments"]
    error --> next["append inventory entry"]
    noCmd --> next
    cmd --> next
    next --> loop
    render --> write["write config, inventory and cache atomically"]
    write --> prune["prune captures if enabled"]
    prune --> log["log scan summary and per-model rows"]
    log --> done((done))
```

`too_big` and `error` models stay in `inventory.json` but are omitted from the
generated `llama-swap.yaml`. `ctx_max: 0` means the model does not fit at the
minimum context.

## 14. Sequence — cold start and swap

![Cold start and swap](assets/diagrams/en/14-sequence-cold-start.png)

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
    alt another model is loaded
        S->>L: stop previous llama-server
    end
    S->>L: spawn with generated cmd<br/>--port, -m, -ngl/-t, -c, --metrics
    L-->>S: ready
    S-->>C: SSE stream

    loop every 5 s
        K->>S: GET /running
        S-->>K: [{model: X, state: ready}]
        K->>K: LifecycleTracker.refresh() -> hot
        K->>K: write state.json on transition
    end

    loop every 5 s
        P->>K: GET /metrics
        P->>S: GET /upstream/X/metrics
    end
```

</details>

The generated command is the contract between the scanner and the engine.
`llama-swap` watches the config file, so a refresh does not need to restart the
container.

## 15. Sequence — dashboard read path

![Dashboard read path](assets/diagrams/en/15-sequence-dashboard.png)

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
        par panels in parallel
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

The browser never talks to Prometheus, Loki or Grafana directly; the control
origin is the only origin the dashboard uses.

## 16. State machine — lifecycle

![Lifecycle state machine](assets/diagrams/en/16-state-machine.png)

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

Any state becomes `unavailable` when the engine is unreachable; the diagram
draws only the `cold -> unavailable` path to keep the layout readable. `failed`
persists until a successful load or request clears it, and
`hot_window_seconds` defaults to 300. The tracker has no timers: each refresh
recomputes the state from `/running`, the latest Activity row and the persisted
anchors in `state.json`.

## 17. Communication — `/api/models`

![Communication for /api/models](assets/diagrams/en/17-communication.png)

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

The numbered messages are the collaboration order for one request. The same
`refresh_lifecycle` path is used by `/inventory`, `/state`, `/api/overview` and
`/metrics`.

## 18. Timing — hot, warm and TTL

![Hot, warm and TTL timing](assets/diagrams/en/18-timing.png)

<details>
<summary>Mermaid source</summary>

```mermaid
gantt
    title Lifecycle of one model (hot_window = 300 s, TTL = 3600 s)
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

`hot_window_seconds` separates `hot` from `warm`; `ttl_seconds` is when
`llama-swap` unloads an idle model. Scenario A has no further requests;
scenario B receives a second request at 1200 s. A new request or a successful
load clears `failed` and anchors a new hot window.

## 19. Interaction overview — runtime loops

![Runtime interaction overview](assets/diagrams/en/19-interaction-overview.png)

<details>
<summary>Mermaid source</summary>

```mermaid
flowchart TB
    subgraph boot["Startup: scan.py --serve"]
        startup["log startup and capture policy"]
        firstScan["scan_once() before the HTTP listener"]
        stateBuild["build AppState<br/>readiness, lifecycle, clients"]
        listen["ThreadingHTTPServer :9095"]
        startup --> firstScan --> stateBuild --> listen
    end

    subgraph scanLoop["Scan loop every 60 s"]
        discover["discover GGUF files"]
        fit["parse metadata and fit"]
        render["render llama-swap.yaml"]
        write["write inventory and cache"]
        discover --> fit --> render --> write
    end

    subgraph stateLoop["State loop every 5 s"]
        running["poll llama-swap /running"]
        latest["read latest Activity rows"]
        refresh["LifecycleTracker.refresh()"]
        persist["write state.json on transition"]
        running --> refresh
        latest --> refresh
        refresh --> persist
    end

    subgraph httpLoop["HTTP server :9095"]
        dashboard["dashboard pages and /api/*"]
        health["/healthz, /readyz, /v2/*"]
        preflight["/preflight/<id>"]
        metrics["/metrics and /prom_targets"]
        chat["/api/chat -> /v1/chat/completions"]
    end

    subgraph dataPath["Request path :8080"]
        client["OpenAI client"]
        swap["llama-swap"]
        engine["llama-server"]
        client --> swap --> engine
    end

    listen --> scanLoop
    listen --> stateLoop
    listen --> httpLoop
    scanLoop -->|"new config"| dataPath
    stateLoop --> metrics
    dashboard --> stateLoop
    health --> stateLoop
    preflight --> write
    chat --> swap
```

</details>

The scan loop and the state loop are independent threads. The scan loop owns the
inventory and the generated config; the state loop owns observed lifecycle and
`state.json`. The HTTP server reads both through `AppState`.

## Maintenance

When a diagram and the code disagree, the code wins. Update the diagram in the
same change that alters the behavior. Keep the English and Russian files in
sync; see `AGENTS.md`.
