# Troubleshooting

**English** | [Русский](TROUBLESHOOTING.ru.md)

## A model does not appear in /v1/models

1. Check the directory name and that the file ends in `.gguf`.
2. Run `refresh` and read the scanner output.
3. Inspect the verdict in `config/inventory.json`. `too_big` and `error` models
   are deliberately excluded from llama-swap.
4. Check the container logs: `docker compose logs control`.

## Model fails to load (OOM)

- Open `GET /logs/stream/upstream` and look for `CUDA out of memory`.
- Lower `context` in `overrides.yaml`, reduce `gpu_layers`, or set
  `device: cpu`.
- On a 12 GB card, remember that the desktop and browser also use VRAM. The
  scanner reserves 768 MiB, but a game or a browser can take more.
- On Windows, CPU models share the Docker/WSL VM memory limit. Raise it in
  Docker Desktop -> Settings -> Resources, then restart the stack.

## Cold start is slow

- The model is read from a bind mount. On Windows, NTFS bind mounts go through
  a translation layer and can be slower than native disks.
- First try `flags: ["--no-mmap"]` for GPU models if load time is dominated by
  page faults. Measure before changing.
- Keep weights on an NVMe SSD. Do not put them on a network share.
- `ttl` controls how long a model stays warm. A longer TTL avoids repeated cold
  starts.

## Tool calling does not work

- Add `tools: true` to the model's `overrides.yaml` so `--jinja` is passed.
- Some models need an explicit chat template; pass it with
  `flags: ["--chat-template", "..."]` or a template file flag supported by your
  llama.cpp build.
- Check `llama-server --help` for the pinned build; flags change between
  releases.

## GPU is not visible inside Docker

```bash
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

If this fails:

- update the NVIDIA driver on Windows/Linux;
- on Windows, ensure Docker Desktop uses the WSL2 backend;
- on Linux, install `nvidia-container-toolkit` and restart Docker;
- do not install a Linux GPU driver inside WSL.

## Port is not reachable from the LAN

- Check the firewall rule for the published port.
- Bind on the LAN interface, not only loopback.
- Prefer a VPN (Tailscale/WireGuard) over exposing the port.
- Keep the API key enabled.

## `stop` stops too much or too little

`STOP_SCOPE` in `.env`:

- `stack` — only this compose project (safe default);
- `docker` — also Docker Desktop (affects other containers);
- `all` — also `wsl --shutdown` on Windows.

`doctor` warns when other containers are running and the scope is not `stack`.

## Scanner reports `error` for a model

The GGUF header is unreadable or the file is truncated. Re-download it and
verify the checksum. The scanner never loads tensor data, so a valid file
should parse quickly.

## Metrics are empty

- Check `curl http://HOST:9095/metrics`.
- Check `curl http://HOST:8080/metrics`.
- Prometheus targets: `http://HOST:9090/targets`.
- Per-model `llamacpp:*` metrics require the model to be `ready`;
  `GET /running` shows the state.
