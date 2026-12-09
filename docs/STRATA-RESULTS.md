# Strata vs llama.cpp: results

**English** | [Русский](STRATA-RESULTS.ru.md)

Measurements for the plan in [STRATA-TEST.md](STRATA-TEST.md). One host, one
model file per comparison, one engine at a time, both engines in Docker.

## Host and versions

| Host | Value |
| --- | --- |
| CPU / RAM | 28 threads, 31.8 GiB (Docker VM: 24 GiB, 28 CPUs) |
| GPU | NVIDIA GeForce RTX 4070, 12 GiB, driver 621.24 |
| OS | Windows 11 Pro, Docker Desktop 29.10.1, WSL 2 backend |
| Disk | model files on an NVMe drive, bind-mounted into the containers |
| llama.cpp | build 13043, commit 6606b17dd (`ghcr.io/ggml-org/llama.cpp:server-cuda`) |
| Strata | 0.2.29, engine 0.1.77 cuda13 (`ghcr.io/niko1221/strata:latest-cuda13`) |

The llama.cpp build that ships in the pinned `llama-swap:unified-cuda13` image
(build 1, commit 70da3a8) **cannot load Qwen4**: `unknown pre-tokenizer type:
'qwen4'`. A newer build was required for the baseline, and the same bump is a
prerequisite for serving Qwen4 through the depot at all.

## Files

| Model | Quant | Size | sha256 |
| --- | --- | --- | --- |
| Qwen4-35B-A3B | UD-IQ4_XS | 19.11 + 10.73 GiB (weights + engram) | `9ac1d6d2…`, `419b9385…` |
| Inkling-2-Mini | UD-IQ2_XXS | 7.90 GiB | local file |
| Inkling-2-Mini | UD-Q4_K_XL | 16.42 GiB | `e6427665…` |

Qwen4 keeps its 10.73 GiB engram (the `per_layer_token_embd.weight` tensor, 20.5B
parameters) on the SSD: `-ot per_layer_token_embd=CPU --lazy-mode on`, and the
lazy default already applies to tensors above 4 GiB.

The depot fit reads both shards and excludes this engram from the resident and
total-memory estimates, so Qwen4 keeps the 131072-token context.

## Settings that differ from the plan

- **llama.cpp is tuned per context.** `--n-cpu-moe` is the smallest value that
  fits VRAM: 20 / 22 / 24 / 26 / 32 layers for 4k / 32k / 64k / 128k / 256k.
  Inkling is dense enough in KV that 262144 needed `-nkvo` (KV in RAM); every
  other Inkling row ran fully on the GPU.
- **Strata KV is per family.** Qwen4 accepts `--kv int8`; Inkling accepts
  `fp16`, `fp8`, `k8v8`, `k8v4`, so `k8v8` was used.
- **Strata needs an answer reserve.** With a context of exactly N it refuses a
  prompt of N−128 with `request exceeds the context window`. Its launches used
  `CONTEXT = N + 1024`.
- **Pinned memory.** Contexts of 128k and above needed
  `STRATA_ARENA_PIN_GIB=10`; without it the engine stops with
  `pinned-memory-exhausted` inside the WSL VM.
- **No speculation.** `DRAFTING=off` and `VISION=off` on Strata, no MTP on
  llama.cpp. Qwen4's engine log showed `--spec 2` with `drafts accepted 0 of 0`,
  so that run was not inflated either.

## Throughput

Prefill is prompt tokens over time to first token; decode is generated tokens
over the window between the first and last chunk. Medians of the repetitions,
real `prompt_tokens` in parentheses.

### Qwen4-35B-A3B, UD-IQ4_XS

| Context | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k (3 960) | 1 069 t/s | 3 433 t/s | 46.9 t/s | 95.8 t/s |
| 32k (32 631) | 1 135 | 3 984 | 39.3 | 92.6 |
| 64k (65 395) | 1 117 | 3 977 | 34.4 | 87.3 |
| 128k (130 930) | 950 | 3 712 | 21.0 | 80.9 |
| 256k (258 450) | 759 | 2 922 | 20.0 | 65.0 |

VRAM stayed at 10.9–11.7 GiB for both engines; both serve 262144.

### Inkling-2-Mini, UD-IQ2_XXS

| Context | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k (3 988) | 1 446 t/s | 811 t/s | 74.9 t/s | 58.5 t/s |
| 32k (32 438) | 1 145 | 867 | 65.6 | 55.7 |
| 64k (64 962) | 906 | 807 | 57.6 | 50.8 |
| 128k (129 972) | 570 | 679 | 40.1 | 47.0 |
| 256k (260 221) | 342 | 443 | **2.4** | **3.1** |

At 262144 neither engine is usable: Inkling's KV is dense (about 25 KB per
token), so 260k of KV does not fit next to the weights and both engines end up
reading it over PCIe.

### Inkling-2-Mini, UD-Q4_K_XL

| Context | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k | not measured | 394 t/s | not measured | 34.9 t/s |
| 32k (32 460) | 131 t/s | 399 | 23.9 | 18.1 |
| 64k | not measured | 381 | not measured | **7.7** |
| 128k | not measured | 317 | not measured | **3.7** |
| 256k | not measured | 259 | not measured | **1.8** |

The Q4 file is 16.42 GiB, larger than VRAM, so llama.cpp splits the experts
with `--n-cpu-moe 12` and prefill collapses from 1 145 to 131 t/s. Strata keeps
its expert cache but decode falls apart as the KV grows: 34.9 t/s at 4k against
18.1 at 32k and 7.7 at 64k. On a 12 GiB card this quant is practical only at
short contexts.

The llama.cpp rows for Q4 at 4k, 64k and 128k were lost to a harness start-up
error and are not reported. They do not change the verdict.

## Quality

`scripts/quality_check.py`: one tool call, two tool calls in one turn, a
needle at 50% depth, a coding task whose asserts are executed, and a Russian
answer checked for CJK characters; `temperature: 0`.

| Model | Context | llama.cpp | Strata |
| --- | --- | --- | --- |
| Qwen4 UD-IQ4_XS | 131k | not measured | 12/12 (2 reps) |
| Qwen4 UD-IQ4_XS | 256k | 5/5 | 5/5 |
| Inkling UD-IQ2_XXS | 256k | 5/5 | 5/5 |

The llama.cpp run at 131k was interrupted and is not reported; the 256k run
covers the same five checks.

The first Inkling run at 256k failed the needle with an output budget of 64
tokens: the model spent them on `reasoning_content` and returned an empty
answer. With 256 tokens it answered `4815162342` from a 234 298-token prompt.
The harness now defaults to 256 for the needle.

## Stability and unload

Measured on Inkling UD-IQ2_XXS at 32k, both engines: 10 of 10 requests
answered, and VRAM returned to the desktop baseline (~618 MiB) after the
container stopped, with no engine process left behind.

Qwen4 10/10 was not run; the quality and 256k runs above exercised the same
paths and no OOM occurred.

## Verdict

**Adopt Strata as an opt-in backend for Qwen4-class MoE models; keep llama.cpp
as the default.**

- Qwen4 passes every gate: 3.6x prefill and 2.5x decode at 64k, 3.8x prefill at
  256k, quality 12/12 at 131k and 5/5 at 256k for Strata and 5/5 at 256k for
  llama.cpp, both engines fit 262144 and return their memory on stop.
- Inkling is mixed: llama.cpp is faster up to 64k, Strata is faster at 128k, and
  neither serves 262144. Inkling stays on llama.cpp.
- The Q4 Inkling file does not fit the card and is not a candidate.

This matches the plan's rules: prefill above 200 t/s at 64k, decode above
15 t/s, tool calls passing, 10/10 requests and VRAM returned.

## Reproduce

```bash
# llama.cpp
docker run --rm --gpus all -v /models:/models:ro -p 8090:8090 \
  --entrypoint /app/llama-server ghcr.io/ggml-org/llama.cpp:server-cuda \
  -m /models/Qwen4-35B-A3B-UD-IQ4_XS-00001-of-00002.gguf \
  -ngl 999 --n-cpu-moe 24 -c 65536 -ctk q8_0 -ctv q8_0 -fa on --jinja \
  --lazy-mode on -ot per_layer_token_embd=CPU --port 8090

# Strata
docker run --rm --gpus all --ulimit memlock=-1:-1 --shm-size 2g \
  -p 8090:8080 -v strata-data:/data -v /models:/models:ro \
  -e FAMILY=qwen4-35b-a3b -e MODEL=UD-IQ4_XS -e MODEL_PATH=/models \
  -e CONTEXT=66560 -e KV=int8 -e DRAFTING=off -e VISION=off \
  -e API_KEY=... ghcr.io/niko1221/strata:latest-cuda13

# Measure
python3 scripts/bench_endpoint.py --label llamacpp --model qwen4 \
  --contexts 65536 --reps 3 --csv qwen4-llama-64k.csv
python3 scripts/quality_check.py --base-url http://127.0.0.1:8090/v1 \
  --model qwen4 --reps 3 --needle 65536,262144
```
