# Changelog

**English** | [Русский](CHANGELOG.ru.md)

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

Every pull request bumps `VERSION` and adds a new section here and in
`CHANGELOG.ru.md`. The version test and CI fail when the latest section does not
match the version.

## [0.3.2] - 2026-12-09

### Fixed

- The Strata fit now reads every GGUF shard and excludes the
  `per_layer_token_embd` engram from the resident and total-memory estimates.
  Qwen4-35B-A3B keeps its 131072-token context instead of being capped at
  24576.
- `docker/strata/strata-serve` is forced to LF by `.gitattributes`, so a
  Windows checkout no longer breaks the shebang in the built image.
- Dashboard refresh timers no longer multiply themselves; Overview, Activity
  and Metrics keep a single interval instead of spawning one per tick.

## [0.3.1] - 2026-12-09

### Changed

- `docs/INSTALL.md` and its Russian pair describe the local image build, the
  digest bump and the `strata_data` volume added by 0.3.0.

## [0.3.0] - 2026-12-09

### Added

- One image for both engines: `docker/strata` builds llama-swap with the Strata
  engine and `strata-serve`, which keeps the engine in the foreground and stops
  it on SIGTERM. `compose.yaml` builds that image and keeps the prepared packs
  in the `strata_data` volume; the container still runs as an unprivileged user.
- `strata_model` in `overrides.yaml` and `{strata_model}` in the template: a
  two-shard GGUF such as Qwen4 needs the Strata size name (`UD-IQ4_XS`). The
  scanner reports `strata_model_missing` when the key is absent.

### Changed

- `config/defaults.yaml` ships the working `strata_cmd` template, so a model
  with `engine: strata`, `family` and `strata_model` launches without further
  configuration.
- The llama-swap base image must be newer than the digest that shipped with
  0.2.x: that build cannot load Qwen4 (`unknown pre-tokenizer type: 'qwen4'`).
  The image stays pinned, now by the newer digest in `.env`.
- The generated llama-swap config sets `healthCheckTimeout` to 1800 s when a
  Strata model is present. The default of 120 s is shorter than the first
  start, which prepares a pack.

## [0.2.3] - 2026-12-09

### Added

- `docs/STRATA-RESULTS.md` and its Russian pair: the measured comparison for
  Qwen4-35B-A3B `UD-IQ4_XS` and Inkling-2-Mini `UD-IQ2_XXS`/`UD-Q4_K_XL`, with
  the host, versions, settings, throughput, quality, stability and the verdict.
- `scripts/quality_check.py`: the five quality checks from the plan — one tool
  call, two in one turn, a needle, code whose asserts are executed, and a
  Russian answer checked for CJK characters.
- `scripts/gguf_info.py`: prints the GGUF architecture, trained context, layer
  and expert counts the comparison needs.

### Changed

- `scripts/bench_endpoint.py` counts `reasoning_content` as generated tokens, so
  a thinking model no longer reports zero decode, and writes CSV through the
  `csv` module. The prompt size is calibrated on a small probe instead of the
  full request, so a 256k row cannot overshoot the context.
- `docs/STRATA-TEST.md` and its Russian pair record what the measurements
  required: the family selectors (`qwen4-35b-a3b`, `inkling-2-mini`), per-family
  KV formats, Strata's answer reserve, `STRATA_ARENA_PIN_GIB`, the needle output
  budget, and a relaunch per context.

## [0.2.2] - 2026-12-08

### Added

- `docs/STRATA-TEST.md` and its Russian pair: a repeatable plan that compares
  Strata with llama.cpp on the same GGUF files for Inkling-2-Mini and
  Qwen4-35B-A3B. It fixes the fairness rules, the throughput and quality
  measurements, the stability check, the verdict rules and a results template.
- `scripts/bench_endpoint.py`: a stdlib measurement client for any
  OpenAI-compatible endpoint. It reports TTFT, prefill and decode per context
  and writes CSV, so both engines are measured by the same code.

### Changed

- `scripts/check.py` also byte-compiles the scripts directory.

## [0.2.1] - 2026-12-08

### Changed

- The hosted GitHub Actions workflow is gone. `scripts/check.py` runs the same
  checks locally: unit tests, byte-compilation, YAML/JSON validation, JavaScript
  and shell syntax, shellcheck, compose config and PowerShell parsing. `--image`
  adds the control image build and `--base <ref>` compares `VERSION` with a
  branch. Steps whose tool is not installed are listed as skipped instead of
  failing the run.
- `AGENTS.md`, `README.md` and the dev loop now describe the local check instead
  of a CI job.

### Removed

- `.github/workflows/ci.yml`.

## [0.2.0] - 2026-12-07

### Added

- Opt-in second engine: `engine: strata` in `overrides.yaml` plans a
  mixture-of-experts model with the new `streamed` strategy (shared weights and
  KV cache in VRAM, expert weights from system RAM) and launches it through a
  `strata_cmd` template from `config/defaults.yaml`.
- GGUF parsing now reads tensor descriptors and counts expert tensor elements,
  so the MoE share comes from the real file. The scan cache is versioned to
  drop metadata written by an older scanner.
- `unlaunchable` verdict with stable `reason_code` values (`strata_cmd_unset`,
  `strata_family_missing`, `strata_cmd_invalid`, `strata_requires_moe`) for
  models whose fit passes but whose command cannot be built.
- The inventory, llama-swap metadata, preflight details and dashboard show the
  engine; preflight reports expert and resident bytes for a streamed refusal.

## [0.1.8] - 2026-12-07

### Added

- MIT license in `LICENSE`, a License section in both READMEs and the
  `license` field in `evals/package.json`.

## [0.1.7] - 2026-12-05

### Changed

- Architecture diagram previews are embedded in `README.md`, `docs/PLATFORMS.md`,
  `docs/MONITORING.md`, `docs/TROUBLESHOOTING.md`, `docs/ADDING-A-MODEL.md`,
  `docs/INSTALL.md` and `AGENTS.md` next to the flows they describe.

## [0.1.6] - 2026-12-05

### Added

- Architecture diagram guide in English and Russian: C4 context and containers,
  package and component views, class and object diagrams, composite structure,
  Docker and macOS deployment, a UML profile, an ER model, use cases, scan
  activity, cold-start and dashboard sequences, the lifecycle state machine,
  a communication view, a timing diagram and a runtime interaction overview.
- Ten key diagrams are also committed as PNG previews under
  `docs/assets/diagrams/`, with the Mermaid source kept in collapsible blocks.

## [0.1.5] - 2026-12-05

### Added

- Dashboard panels for the llama-swap container CPU and memory, available
  without the cAdvisor profile.
- Actionable empty-state hints for host and cAdvisor panels.

### Fixed

- Host CPU and memory panels now accept the current windows_exporter names
  `windows_cpu_time_seconds_total` and `windows_memory_physical_total_bytes`.

## [0.1.4] - 2026-12-05

### Changed

- The 3D-print eval is now a project calculator based on the real tool: SLA and
  FDM modes, presets, bottle/spool helpers, cost breakdown, reports, bulk edit
  and `localStorage` persistence.
- Replaced the acceptance suite and reference fixture to match the new spec.

## [0.1.3] - 2026-12-05

### Changed

- README screenshots now show the unified dashboard: playground, models,
  engine controls, metrics and the model state timeline.

## [0.1.2] - 2026-12-05

### Fixed

- `/api/charts` and `/api/explore/prom` omit `NaN` and infinite samples instead
  of emitting invalid JSON that the browser cannot parse.
- The playground persists its messages and settings in the browser, so moving
  to another dashboard section no longer clears the conversation.

## [0.1.1] - 2026-12-05

### Changed

- README now describes the full dashboard surface: engine controls, PromQL and
  LogQL Explore, the streaming playground and the `/graphs` chart page.

## [0.1.0] - 2026-12-05

### Added

- Unified dashboard on the control origin: overview, models, activity,
  metrics, logs and diagnostics without opening Grafana or the llama-swap UI.
- Engine controls: load, unload, unload all, pause, resume, profiles,
  `/running` details, hardware snapshot and engine logs.
- Prometheus and Loki explore pages with arbitrary PromQL and LogQL range
  queries.
- Model state timeline, host charts and cAdvisor container panels.
- Streaming text playground for any runnable model with system prompt,
  temperature and max-token controls.
- Repository SemVer in `VERSION`, a bilingual changelog and a PR version-bump
  check.

### Security

- Engine mutations require an explicit confirmation in the UI and reject a
  browser `Origin` that does not match the control host.
- The playground and engine actions use the server API key; the dashboard
  remains LAN/VPN-only because the control port has no authentication.
