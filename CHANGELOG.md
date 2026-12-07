# Changelog

**English** | [Русский](CHANGELOG.ru.md)

All notable changes are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[Semantic Versioning](https://semver.org/).

Every pull request bumps `VERSION` and adds a new section here and in
`CHANGELOG.ru.md`. The version test and CI fail when the latest section does not
match the version.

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
