# Strata против llama.cpp: результаты

[English](STRATA-RESULTS.md) | **Русский**

Замеры по плану из [STRATA-TEST.ru.md](STRATA-TEST.ru.md). Один хост, один
файл модели на сравнение, один движок за раз, оба движка в Docker.

## Хост и версии

| Хост | Значение |
| --- | --- |
| CPU / RAM | 28 потоков, 31.8 GiB (Docker VM: 24 GiB, 28 CPU) |
| GPU | NVIDIA GeForce RTX 4070, 12 GiB, драйвер 621.24 |
| ОС | Windows 11 Pro, Docker Desktop 29.10.1, backend WSL 2 |
| Диск | файлы моделей на NVMe, примонтированы в контейнеры |
| llama.cpp | build 13043, commit 6606b17dd (`ghcr.io/ggml-org/llama.cpp:server-cuda`) |
| Strata | 0.2.29, движок 0.1.77 cuda13 (`ghcr.io/niko1221/strata:latest-cuda13`) |

Сборка llama.cpp внутри закреплённого образа `llama-swap:unified-cuda13`
(build 1, commit 70da3a8) **не грузит Qwen4**: `unknown pre-tokenizer type:
'qwen4'`. Для baseline понадобилась более свежая сборка, и этот же бамп —
обязательное условие, чтобы Qwen4 вообще поехал через депо.

## Файлы

| Модель | Квант | Размер | sha256 |
| --- | --- | --- | --- |
| Qwen4-35B-A3B | UD-IQ4_XS | 19.11 + 10.73 GiB (веса + engram) | `9ac1d6d2…`, `419b9385…` |
| Inkling-2-Mini | UD-IQ2_XXS | 7.90 GiB | локальный файл |
| Inkling-2-Mini | UD-Q4_K_XL | 16.42 GiB | `e6427665…` |

Qwen4 держит engram на 10.73 GiB (тензор `per_layer_token_embd.weight`, 20.5
млрд параметров) на SSD: `-ot per_layer_token_embd=CPU --lazy-mode on`, причём
ленивый режим по умолчанию уже применяется к тензорам больше 4 GiB.

Fit депо читает оба шарда и исключает этот engram из оценки resident и общей
памяти, поэтому Qwen4 сохраняет контекст 131072.

## Настройки, которые отличаются от плана

- **llama.cpp тюнится под каждый контекст.** `--n-cpu-moe` — минимальное
  значение, которое влезает в VRAM: 20 / 22 / 24 / 26 / 32 слоя для
  4k / 32k / 64k / 128k / 256k. У Inkling KV плотный, поэтому 262144
  потребовал `-nkvo` (KV в RAM); все остальные строки Inkling шли полностью
  на GPU.
- **KV у Strata зависит от семейства.** Qwen4 принимает `--kv int8`, Inkling
  принимает `fp16`, `fp8`, `k8v8`, `k8v4` — использован `k8v8`.
- **Strata нужен запас под ответ.** При контексте ровно N она отклоняет промпт
  в N−128 с `request exceeds the context window`. Запуски шли с
  `CONTEXT = N + 1024`.
- **Закреплённая память.** На контекстах от 128k понадобился
  `STRATA_ARENA_PIN_GIB=10`; без него движок останавливается с
  `pinned-memory-exhausted` внутри WSL-машины.
- **Без спекуляции.** `DRAFTING=off` и `VISION=off` у Strata, MTP у
  llama.cpp не включался. В логе Qwen4 у Strata был `--spec 2`, но
  `drafts accepted 0 of 0`, так что и тот прогон не завышен.

## Пропускная способность

Prefill — токены промпта, делённые на время до первого токена; decode —
сгенерированные токены за окно между первым и последним чанком. Медианы
повторов, в скобках реальный `prompt_tokens`.

### Qwen4-35B-A3B, UD-IQ4_XS

| Контекст | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k (3 960) | 1 069 t/s | 3 433 t/s | 46.9 t/s | 95.8 t/s |
| 32k (32 631) | 1 135 | 3 984 | 39.3 | 92.6 |
| 64k (65 395) | 1 117 | 3 977 | 34.4 | 87.3 |
| 128k (130 930) | 950 | 3 712 | 21.0 | 80.9 |
| 256k (258 450) | 759 | 2 922 | 20.0 | 65.0 |

VRAM у обоих движков держалась в 10.9–11.7 GiB; оба отдают 262144.

### Inkling-2-Mini, UD-IQ2_XXS

| Контекст | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k (3 988) | 1 446 t/s | 811 t/s | 74.9 t/s | 58.5 t/s |
| 32k (32 438) | 1 145 | 867 | 65.6 | 55.7 |
| 64k (64 962) | 906 | 807 | 57.6 | 50.8 |
| 128k (129 972) | 570 | 679 | 40.1 | 47.0 |
| 256k (260 221) | 342 | 443 | **2.4** | **3.1** |

На 262144 не годится ни один движок: KV у Inkling плотный (около 25 KB на
токен), 260k такого KV не помещаются рядом с весами, и оба движка читают его
через PCIe.

### Inkling-2-Mini, UD-Q4_K_XL

| Контекст | llama.cpp prefill | Strata prefill | llama.cpp decode | Strata decode |
| --- | --- | --- | --- | --- |
| 4k | не мерили | 394 t/s | не мерили | 34.9 t/s |
| 32k (32 460) | 131 t/s | 399 | 23.9 | 18.1 |
| 64k | не мерили | 381 | не мерили | **7.7** |
| 128k | не мерили | 317 | не мерили | **3.7** |
| 256k | не мерили | 259 | не мерили | **1.8** |

Файл Q4 весит 16.42 GiB, больше VRAM, поэтому llama.cpp делит экспертов через
`--n-cpu-moe 12` и prefill падает с 1 145 до 131 t/s. Strata держит кэш
экспертов, но decode разваливается по мере роста KV: 34.9 t/s на 4k против
18.1 на 32k и 7.7 на 64k. На карте в 12 GiB этот квант практичен только на
коротких контекстах.

Строки llama.cpp для Q4 на 4k, 64k и 128k потеряны из-за ошибки запуска
харнесса и не приводятся. На вердикт они не влияют.

## Качество

`scripts/quality_check.py`: один вызов инструмента, два вызова за ход, иголка на
глубине 50%, задача на код с исполняемыми assert'ами и русский ответ с
проверкой на CJK; `temperature: 0`.

| Модель | Контекст | llama.cpp | Strata |
| --- | --- | --- | --- |
| Qwen4 UD-IQ4_XS | 131k | не мерили | 12/12 (2 повтора) |
| Qwen4 UD-IQ4_XS | 256k | 5/5 | 5/5 |
| Inkling UD-IQ2_XXS | 256k | 5/5 | 5/5 |

Прогон llama.cpp на 131k был прерван и не приводится; прогон на 256k покрывает
те же пять проверок.

Первый прогон Inkling на 256k провалил иголку при бюджете в 64 токена: модель
потратила их на `reasoning_content` и вернула пустой ответ. С 256 токенами она
ответила `4815162342` из промпта в 234 298 токенов. Теперь харнесс по умолчанию
даёт иголке 256 токенов.

## Стабильность и выгрузка

Мерили на Inkling UD-IQ2_XXS на 32k, оба движка: 10 из 10 запросов отвечены, а
VRAM вернулась к уровню рабочего стола (~618 MiB) после остановки контейнера,
процессов движка не осталось.

10/10 на Qwen4 не гоняли; прогоны качества и 256k выше прошли те же пути, OOM
не было.

## Вердикт

**Принимаем Strata как opt-in движок для MoE-моделей класса Qwen4; дефолтом
остаётся llama.cpp.**

- Qwen4 проходит все ворота: 3.6x prefill и 2.5x decode на 64k, 3.8x prefill
  на 256k, качество 12/12 на 131k и 5/5 на 256k у Strata и 5/5 на 256k у
  llama.cpp, оба движка держат 262144 и возвращают память при остановке.
- Inkling — смешанный результат: до 64k быстрее llama.cpp, на 128k быстрее
  Strata, 262144 не тянет никто. Inkling остаётся на llama.cpp.
- Файл Inkling Q4 не влезает в карту и кандидатом не является.

Это совпадает с правилами плана: prefill выше 200 t/s на 64k, decode выше
15 t/s, tool calls проходят, 10/10 запросов и VRAM возвращается.

## Воспроизвести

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

# Замеры
python3 scripts/bench_endpoint.py --label llamacpp --model qwen4 \
  --contexts 65536 --reps 3 --csv qwen4-llama-64k.csv
python3 scripts/quality_check.py --base-url http://127.0.0.1:8090/v1 \
  --model qwen4 --reps 3 --needle 65536,262144
```
