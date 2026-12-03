# Agent runbook — Model Depot

**English** | [Русский](AGENTS.ru.md)

You are operating a model depot on a host that runs llama-swap. Follow this
document; do not improvise around it.

## Goal

One OpenAI-compatible endpoint at `http://<host>:8080/v1` where:

- a request starts the requested model on demand;
- only one model is loaded at a time;
- idle models unload after the configured TTL;
- GGUF files dropped into `MODELS_DIR/<model-id>/` are discovered automatically;
- the inventory and fit decision are computed from the real files and real
  hardware, never from a hardcoded list.

## Hard rules

1. **Never commit `.env`, model weights, `config/llama-swap.yaml`,
   `config/inventory.json` or `config/resources.json`.**
2. **Never edit generated `config/llama-swap.yaml` by hand.** Edit
   `MODELS_DIR/<model-id>/overrides.yaml` or `config/defaults.yaml` and run
   `refresh`.
3. **Never expose `/v1` to the internet.** LAN or VPN only.
4. **Do not change `STOP_SCOPE` to `docker` or `all`** on a shared machine
   without explicit approval: it stops infrastructure other projects may use.
5. **Pin images.** `bootstrap` resolves a digest; keep it.
6. **One model at a time** is a feature, not a bug. Do not add a second
   simultaneous model unless the operator asks for it.
7. **Documentation is bilingual.** Never change an English guide without
   changing its Russian pair in the same commit. See the section below.

## Documentation is bilingual

Every documentation change is made in both languages in the same commit.
English is canonical; translate it into Russian rather than rewriting the
English from the Russian.

| English | Russian |
| --- | --- |
| `README.md` | `README.ru.md` |
| `AGENTS.md` | `AGENTS.ru.md` |
| `docs/PLATFORMS.md` | `docs/PLATFORMS.ru.md` |
| `docs/ADDING-A-MODEL.md` | `docs/ADDING-A-MODEL.ru.md` |
| `docs/MONITORING.md` | `docs/MONITORING.ru.md` |
| `docs/TROUBLESHOOTING.md` | `docs/TROUBLESHOOTING.ru.md` |
| `docs/BACKLOG.md` | `docs/BACKLOG.ru.md` |
| `docs/INSTALL.md` | `docs/INSTALL.ru.md` |
| `platforms/macos/README.md` | `platforms/macos/README.ru.md` |

After editing both files:

1. Run `python scripts/docs_sync.py --update`.
2. Commit the English file, the Russian file, and `docs/translations.json`.

`python scripts/docs_sync.py --check` must pass. CI and the pre-commit hook run
it, so a one-sided documentation change cannot be merged.

## Deploy

### Windows 11

```powershell
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

If it asks for a reboot, reboot and log in. The scheduled task resumes
automatically. Then:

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

## Add a model

1. Download a GGUF into `MODELS_DIR/<model-id>/`. Keep one model per directory.
2. If it is a split model, keep all shards in the directory.
3. If it is a vision model, put `mmproj-*.gguf` next to it.
4. If it needs tool calling, CPU-only execution, a fixed context or extra
   flags, add `overrides.yaml` in the directory.
5. Run `refresh`.
6. Confirm with `GET /v1/models` that the model ID appears.

## Acceptance criteria

Run `verify`. It must report:

- every model is listed by `/v1/models`;
- cold start under 90 seconds per model (or the operator accepts the time);
- 10 consecutive swaps complete without OOM;
- `/running` is empty after `POST /api/models/unload`;
- memory is released (no stale `llama-server` processes);
- tool calling works for models with `tools: true`.

## When something fails

- **Model will not load:** `GET /logs/stream/upstream`, then
  `docs/TROUBLESHOOTING.md`.
- **OOM:** check the fit verdict in `config/inventory.json`; lower `context`,
  reduce `gpu_layers`, or set `device: cpu`.
- **New model does not appear:** check the scanner logs
  (`docker compose logs control`), the directory name, and the `.gguf`
  extension.
- **Slow cold start:** see the NTFS bind-mount section in
  `docs/TROUBLESHOOTING.md`.

## Do not

- Do not write a model list by hand.
- Do not enable a second model to "make it faster".
- Do not disable the API key.
- Do not run the stack as `root` on Linux hosts shared with other users.
