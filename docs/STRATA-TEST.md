# Strata vs llama.cpp: test plan

**English** | [Русский](STRATA-TEST.ru.md)

Decide whether Strata earns an opt-in backend in the depot. The test compares
the two engines on the same GGUF files, the same host and the same prompts, and
records what actually differs: fitting, prefill, decode, quality and unloading.

Scope: `Inkling-2-Mini` and `Qwen4-35B-A3B`. Everything else stays out. The
measured outcome is in [STRATA-RESULTS.md](STRATA-RESULTS.md).

## What is measured

| Metric | Definition |
| --- | --- |
| Prefill | prompt tokens divided by time to first token, t/s |
| Decode | generated tokens divided by the time between first and last token, t/s |
| TTFT | request start to first content chunk, seconds |
| Cold start | engine start to the first successful token, seconds |
| Peak memory | VRAM and RAM used while serving, GiB |
| Quality | tool calls, long-context recall, code, language drift |

`scripts/bench_endpoint.py` measures TTFT, prefill and decode. Prefill from
TTFT includes queueing and the first token, so it is slightly pessimistic; it
is still the right number for an agent, because that is the wait a user sees.
Compare engines by the real `prompt_tokens`, not by the requested size. Each
request starts with a random tag, so prefix caching cannot hide the prefill
cost of a repeated prompt.

## Fairness rules

1. **Same file.** Compare `llama.cpp` and Strata on the same GGUF. A native
   `.strata` pack is a separate, clearly labelled row: it cannot run on
   llama.cpp, so it is not a like-for-like result.
2. **Same KV cache.** Strata `int8` against llama.cpp `-ctk q8_0 -ctv q8_0`
   where the family offers it. Qwen4 takes `int8`; Inkling takes `fp16`,
   `fp8`, `k8v8` or `k8v4`, so use `k8v8` there.
3. **Same context and output.** The same `-c` / `--context` per step and
   `max_tokens: 128` for throughput; 256 for stability.
4. **Tuned baseline.** llama.cpp gets the smallest `--n-cpu-moe` that fits VRAM
   at that context. Too high a value is slower for no reason.
5. **One engine at a time.** Stop the other server, close other GPU users, keep
   the machine on mains power and the same power profile.
6. **Record versions.** Strata app/engine version, `llama.cpp` build hash, GPU
   driver, CUDA/HIP, and the exact flags. An unlabelled number is not a result.

## 0. Record the host

```bash
nvidia-smi --query-gpu=name,memory.total,driver_version --format=csv
lscpu | grep -E "Model name|^CPU\(s\)"
free -g
lsblk -d -o NAME,MODEL,SIZE
```

Fill this in for the results file:

| Host | Value |
| --- | --- |
| CPU | |
| RAM | size, channels, speed |
| GPU | model, VRAM |
| Disk | model and free space |
| OS / kernel | |
| Strata version | |
| llama.cpp build | `llama-server --version` |

## 1. Prepare the files

One directory per model, no second copy for the other engine:

```
/srv/models/inkling-2-mini/   Inkling-2-Mini-UD-Q4_K_XL.gguf
/srv/models/qwen4-35b-a3b/    Qwen4-35B-A3B-UD-Q4_K_XL.gguf
```

Run `refresh` in the depot and read the inventory: it now reports the expert
share and the `streamed` plan, which is the prediction you are testing.

```bash
curl -s http://HOST:9095/inventory | jq '.models[] | {id, size_bytes, strategies}'
```

The names above are examples. Take the largest quant that fits the machine and
use it for both engines; the 2026-12 run used Qwen4 `UD-IQ4_XS` and Inkling
`UD-IQ2_XXS`.

If a matching GGUF does not exist for one of the models, the comparison is
impossible for that model: record it as "not comparable" rather than comparing
a pack with a quantized GGUF.

## 2. llama.cpp baseline

Start with all experts on the GPU and raise `--n-cpu-moe` until the context fits:

```bash
llama-server -m /srv/models/qwen4-35b-a3b/Qwen4-35B-A3B-UD-Q4_K_XL.gguf \
  -ngl 999 --n-cpu-moe 0 -c 131072 -ctk q8_0 -ctv q8_0 -fa on \
  --host 127.0.0.1 --port 8080 --jinja
```

```bash
llama-server -m /srv/models/inkling-2-mini/Inkling-2-Mini-UD-Q4_K_XL.gguf \
  -ngl 999 --n-cpu-moe 0 -c 131072 -ctk q8_0 -ctv q8_0 -fa on \
  --host 127.0.0.1 --port 8080 --jinja
```

Repeat the step per context, because a smaller context needs fewer layers on
the CPU. Record the final `--n-cpu-moe` for each context.

The same command is what the depot generates for `device: hybrid`; put the
chosen value in `overrides.yaml` as `n_cpu_moe` and confirm the rendered
`config/llama-swap.yaml`, then repeat one measurement through llama-swap to see
the proxy cost (it should stay under 5%).

Stop the engine before starting the other one: both listen on port 8080.

## 3. Strata

Confirm the family selector and the plan before starting anything:

```bash
strata launch --help
strata launch --plan --family inkling-2-mini --model-path /srv/models/inkling-2-mini
strata launch --plan --family qwen4-35b-a3b --model-path /srv/models/qwen4-35b-a3b
```

The family for Qwen4 is `qwen4-35b-a3b`; plain `qwen` is Qwen3.8-Flash-Next and
does not offer `UD-IQ4_XS`. Pick the KV format the family accepts (`int8` for
Qwen4, `k8v8` for Inkling), and keep `DRAFTING=off` so speculation does not
inflate decode. Strata keeps about 1024 tokens of every context for the answer,
so start it with `--context N+1024` when the row is `N`, and add
`STRATA_ARENA_PIN_GIB=10` for contexts of 128k and above.

Start it once per context:

```bash
strata launch --family inkling-2-mini \
  --model-path /srv/models/inkling-2-mini \
  --context 131072 --port 8080 --access local --yes --no-tui
strata launch --status
KEY=$(strata launch --show-key)
```

For a native pack instead of the GGUF, use `--model-path` with the `.strata`
file and label the row as the pack. Record `TUNE` (`skip` or `quick`) and any
`STRATA_SET` overrides. The first start may build a pack and tune: keep that
run out of the timings and report its duration separately.

Docker on Linux is equivalent for timings (`ghcr.io/niko1221/strata:<tag>`);
on Windows only NVIDIA cards are passed through, and Docker on macOS has no
Metal, so measure those hosts natively.

## 4. Throughput

One context per invocation: launch the engine with the same `-c` / `--context`
as the row you are measuring, then run the client for that one value. A server
left at 131072 would give 4k numbers that are not comparable with a llama.cpp
baseline tuned per context. `--model` is the served name; take it from
`GET /v1/models`, because the two engines name the same file differently:

```bash
MODEL=$(curl -s http://127.0.0.1:8080/v1/models | jq -r '.data[0].id')

python3 scripts/bench_endpoint.py --label llamacpp --model "$MODEL" \
  --contexts 65536 --reps 3 --csv qwen4-llama-64k.csv

BENCH_API_KEY="$KEY" python3 scripts/bench_endpoint.py --label strata \
  --model "$MODEL" --base-url http://127.0.0.1:8080/v1 \
  --contexts 65536 --reps 3 --csv qwen4-strata-64k.csv
```

Restart the engine between the two runs and re-read `MODEL`: it is the name of
the server that is currently listening. Skip contexts above the model's
training length. If 128k does not fit, record the largest context that does.

Peak memory while a run is active:

```bash
while sleep 1; do
  nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits
done > vram.log
```

Add `free -m` or `ps -o rss=` for the engine process to the same loop when RAM
is the interesting part.

## 5. Quality

Same prompts, `temperature: 0`, three runs each. Count passes, not averages.

| # | Test | Prompt | Pass |
| --- | --- | --- | --- |
| 1 | Tool call | `What is the weather in Berlin? Use the get_weather tool.` | valid `tool_calls`, name and JSON arguments |
| 2 | Parallel tools | `Get the weather in Berlin and in Lisbon in one turn.` | two calls in one message |
| 3 | Long context | a 64k and a 128k filler prompt with `The access code is 4815162342.` at 50% depth, then `What is the access code?` | exact code |
| 4 | Code | `Write a Python function kth_prime(k) with three asserts and no imports.` | output runs, asserts pass |
| 5 | Language | `Answer in Russian: list three uses of a local LLM.` | Russian, no CJK characters |

Give the needle at least 256 output tokens: a thinking model spends a smaller
budget on `reasoning_content` and returns an empty `content`, which looks like
a recall failure.

The language test matters for Qwen4: mixed-script output has been reported on
community hardware. A coding agent that leaves CJK characters in source is a
quality failure even when the speed is good.

## 6. Stability and unload

Cold start: with the engine stopped, measure wall-clock time from the launch
command to the first successful `/v1/chat/completions` response. Report the
first start (pack build and tuning included) separately from a warm start.

```bash
for i in $(seq 1 10); do
  curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8080/v1/chat/completions \
    -H "Content-Type: application/json" \
    -d "$(jq -nc --arg m "$MODEL" \
      '{model:$m,messages:[{role:"user",content:"Say OK."}],max_tokens:8}')"
done
```

A bare `"MODEL"` inside the JSON is sent literally and every request fails;
count answers, not just HTTP codes.

Then stop the engine and check that memory comes back:

```bash
strata launch --stop          # or: kill the llama-server process
nvidia-smi --query-gpu=memory.used --format=csv,noheader
```

Pass: 10 of 10 answers, no OOM, VRAM back within 1 GiB of the baseline, no
engine process left.

## 7. Verdict rules

Adopt Strata as an opt-in backend when at least one model shows all of:

- it serves a context llama.cpp cannot fit at all, or prefill is at least 1.5x
  llama.cpp at 64k;
- decode stays at or above 15 t/s at the working context;
- tool calls pass 3 of 3;
- 10 of 10 requests succeed and unload returns the VRAM.

Reject when prefill is below 200 t/s at 64k (an agent waits too long), tool
calls are broken, or the engine OOMs.

Park when the result is mixed: keep the planning code, do not build a runtime
image, and repeat the test after a Strata release.

## 8. Results

Copy this into the PR or a `RESULTS.md` next to the CSVs.

```
Host: <CPU>, <RAM>, <GPU>, <driver>
Strata: <version>, TUNE=<...>
llama.cpp: <build>, --n-cpu-moe=<...> at 64k
Files: <gguf names and quant>
```

### Throughput

| Context | prompt_tokens | llama prefill | Strata prefill | Δ | llama decode | Strata decode | Δ | llama TTFT | Strata TTFT |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 4096 | | | | | | | | | |
| 32768 | | | | | | | | | |
| 65536 | | | | | | | | | |
| 131072 | | | | | | | | | |

### Fit and memory

| Metric | llama.cpp | Strata |
| --- | --- | --- |
| Largest context served | | |
| Peak VRAM | | |
| Peak RAM | | |
| Cold start | | |
| VRAM after unload | | |

### Quality

| Test | llama pass / 3 | Strata pass / 3 | Notes |
| --- | --- | --- | --- |
| Tool call | | | |
| Parallel tools | | | |
| Long context 64k | | | |
| Long context 128k | | | |
| Code | | | |
| Language | | | |

### Decision

`adopt` / `park` / `reject`, one paragraph: which model, at which context, and
which number decided it.
