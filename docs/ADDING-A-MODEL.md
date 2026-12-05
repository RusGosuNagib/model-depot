# Adding a model

**English** | [Русский](ADDING-A-MODEL.ru.md)

The filesystem is the source of truth. There is no model list to edit.

## Layout

```
MODELS_DIR/
  qwen3-14b/
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml            # optional
  inkling-2-mini/
    inkling-2-mini-IQ2_XXS.gguf
  vision-model/
    model-Q4_K_M.gguf
    mmproj-model-f16.gguf     # detected as the vision projector
  split-model/
    model-00001-of-00004.gguf
    model-00002-of-00004.gguf
    ...
```

Rules:

- The directory name becomes the model ID (`qwen3-14b`).
- One model per directory. Multiple unrelated GGUFs in one directory get IDs
  like `dir--stem`.
- Split shards are detected by `-00001-of-00004.gguf`; only the first shard is
  passed to `llama-server`.
- `mmproj*.gguf` is attached automatically as `--mmproj`.
- Files directly in `MODELS_DIR` are also discovered, using the file stem as
  the ID.

## overrides.yaml

```yaml
name: Qwen3 14B
device: auto            # auto | gpu | cpu | hybrid
context: 16384          # pin the context instead of auto-fitting
gpu_layers: 99          # device: gpu or hybrid
n_cpu_moe: 20           # device: hybrid, MoE models
threads: 12             # device: cpu
no_mmap: false          # true only for older llama.cpp builds
kv_cache: q8_0          # f16 | q8_0 | q4_0 | ...
tools: true             # adds --jinja and advertises tool support
embeddings: false       # adds --embeddings
rerank: false           # adds --reranking
ttl: 1800               # seconds of inactivity
flags:                  # extra llama-server flags, verbatim
  - "--flash-attn"
```

`device: auto` is the default: the scanner prefers GPU (possibly at a smaller
context), then CPU, then reports `too_big`.

## Fit verdicts

| Verdict | Meaning |
| --- | --- |
| `fits` | runs on the GPU at the chosen context |
| `slow` | does not fit VRAM; runs on CPU |
| `forced` | `device: cpu` was requested |
| `hybrid` | `device: hybrid` was requested |
| `too_big` | does not fit VRAM or RAM at the minimum context |
| `error` | GGUF metadata could not be read |

<a href="assets/diagrams/en/04-components.png"><img src="assets/diagrams/en/04-components.png" alt="Component view" width="100%"></a>

*Component view: scanner, fit and preflight inside the control service. [Editable source](DIAGRAMS.md)*

A `too_big` model is not added to llama-swap. It still appears in the inventory
and in the control dashboard.

Every decision also carries a machine-readable range: `ctx_min`, `ctx_max`,
`need_bytes_min`, `need_bytes_max`, `budget_bytes`, `reason_code` and a
`strategies` list with one entry per placement (`gpu`, `hybrid`, `cpu`).
`ctx_max` is the largest context that fits the selected budget, so it can be
larger than the chosen `context`; it is `0` when nothing fits. `reason_code`
uses stable values such as `fits_vram`, `fits_ram_only`, `forced_cpu`,
`insufficient_memory` and `no_accelerator`.

## Preflight

<a href="assets/diagrams/en/12-use-cases.png"><img src="assets/diagrams/en/12-use-cases.png" alt="Use cases" width="100%"></a>

*Use cases around models, preflight and verification. [Editable source](DIAGRAMS.md)*

Check one model without loading it:

```powershell
.\platforms\windows\server.ps1 preflight qwen3-14b -Json
```

```bash
./platforms/linux/server.sh preflight qwen3-14b --json
```

Exit code 0 means ok, 2 means refused, 1 means the control service is
unreachable. The same object is at `GET /preflight/<id>` on the control port.
Nothing is loaded or unloaded.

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

Codes: `ok`, `model_missing`, `gguf_invalid`, `vram_insufficient`,
`ram_insufficient`, `engine_unavailable`. `verify` calls preflight before its
cold-start loop and skips models that are refused.

## Refresh and verify

```bash
# Windows
.\platforms\windows\server.ps1 refresh

# Linux
./platforms/linux/server.sh refresh
```

The scanner also polls every 60 seconds. A new file appears at
`GET /v1/models` without restarting containers.

```bash
curl -s http://HOST:8080/v1/models -H "Authorization: Bearer $API_KEY"
```

## Capturing requests while debugging a model

Request/response captures are off by default: the generated config sets
`captureBuffer: 0`, so prompt and completion text is not written under `/data`.
To inspect what llama-swap sends to a model, opt in with a bounded buffer and a
retention period in `.env`:

```bash
CAPTURE_BUFFER_MB=32
CAPTURE_RETENTION_HOURS=24
```

Recreate the control container (`docker compose up -d control`), run `refresh`,
then open the Activity page in `/ui`. Captures are stored in
`/data/metrics_captures.db`; the control deletes rows older than the retention
period. Set `CAPTURE_BUFFER_MB=0` and recreate the control container when you
are done. Do not leave captures enabled or paste captured prompts into issues.

## CPU-only models

Set `device: cpu`. On Windows the model runs inside the Docker/WSL VM, so the
VM memory limit must be large enough. On Linux it uses the container's memory.
The scanner accounts for KV cache and overhead, but it cannot change the VM
limit; `doctor` reports it.

The scanner leaves mmap enabled by default. Current llama.cpp builds reject the
removed `--no-mmap` flag, so `--no-mmap` is added only when `no_mmap: true` is
explicitly set for an older binary. For a current build that needs the old
behaviour, pass `flags: ["--load-mode", "none"]` instead.

## Tool calling

Default is `tools: false`. Set `tools: true` for models known to support tool
calling. The scanner then adds `--jinja` and advertises the capability in
`/v1/models`. Test it from OpenCode before relying on it.
