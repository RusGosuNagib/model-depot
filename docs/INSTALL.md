# Installing Model Depot

**English** | [Русский](INSTALL.ru.md)

This guide takes a fresh machine to a working model depot. Windows 11 with
NVIDIA is the reference path; Linux and macOS are covered at the end.

## Requirements

- Windows 11 build 22000 or newer, with administrator rights.
- A recent NVIDIA driver with WSL2 support.
- Virtualization enabled in BIOS/UEFI.
- Internet access and access to the private repository.
- Free disk space for models (for example `D:\llm\models`).
- The machine must stay logged in: Docker Desktop runs in a user session.
- Enable **Docker Desktop -> Settings -> General -> Start Docker Desktop when you
  sign in**. The stack has `restart: unless-stopped`, but that only helps after
  the engine starts.

If an agent performs the installation, a human must approve the first UAC
prompt and keep the user session alive.

## Get the repository

The repository is private. With the GitHub CLI:

```powershell
winget install --id GitHub.cli -e --accept-package-agreements --accept-source-agreements
gh auth login
gh repo clone RusGosuNagib/model-depot
cd model-depot
```

Without `gh`, use Git Credential Manager or a fine-grained read-only token:

```powershell
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
```

## Windows 11: bootstrap

Run from PowerShell. The script self-elevates with UAC.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

If a direct `.\platforms\windows\bootstrap.ps1` or `server.ps1` command is
blocked by the execution policy, use the `powershell -NoProfile
-ExecutionPolicy Bypass -File ...` form shown above. The desktop shortcuts do
this already.

The bootstrap performs these steps:

1. Checks Windows 11, virtualization, RAM, disk and network.
2. Installs WSL2 and Docker Desktop if they are missing.
3. Verifies GPU passthrough inside a container.
4. Selects the llama-swap image for the GPU and driver, then pins it by digest.
5. Generates `.env` with `API_KEY` and the Grafana password.
6. Adds a firewall rule for the API port.
7. Installs `windows_exporter` for host metrics when `-InstallHostExporter` is
   passed.
8. Builds the control image and the llama-swap image — llama-server plus the
   Strata engine — renders the first config, starts the stack and creates
   desktop shortcuts.

The llama-swap image is built locally from `docker/strata`, so the first start
downloads both base images and takes a few minutes longer than a pull. The
digest pinned in `.env` must be a llama.cpp build newer than the 0.2.x one,
otherwise Qwen4 does not load; a fresh bootstrap resolves the current tag, and
an existing install can rerun the bootstrap or edit `LLAMA_SWAP_IMAGE`. Strata
adds the `strata_data` volume: the first start of a Strata model prepares a
pack there (5–8 minutes on a bind mount) and later starts reuse it.

A reboot may be required. The script registers the `Model-Depot-Bootstrap`
scheduled task and resumes after sign-in. If it does not resume, run the same
command again.

## After a reboot

Sign in, wait for Docker Desktop to start, then check:

```powershell
.\platforms\windows\server.ps1 doctor
```

`doctor` must report Docker, the GPU, the ports and the configuration without
fatal errors.

The resume task is `Model-Depot-Bootstrap`. Its output is appended to
`%TEMP%\model-depot-bootstrap.log`. If the task finishes with a non-zero result
because Docker Desktop was not ready after login, start Docker Desktop manually
and rerun the same bootstrap command; it is idempotent:

```powershell
docker desktop start
powershell -NoProfile -ExecutionPolicy Bypass -File .\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

## Docker Desktop memory

The model container and the monitoring stack live in the Docker/WSL VM. If the
VM is too small, CPU models fail to load even when the host has RAM.

Set **Docker Desktop -> Settings -> Resources -> Advanced** to about 80% of
host RAM (for 32 GB that is 24-25 GB), then restart the stack:

```powershell
.\platforms\windows\server.ps1 stop
.\platforms\windows\server.ps1 start
```

Docker Desktop with the WSL2 backend takes its memory limit from
`%UserProfile%\.wslconfig`, not from `settings-store.json`. The effective
setting looks like this:

```ini
[wsl2]
memory=25GB
```

`bootstrap.ps1 -ConfigureMemory` can update `.wslconfig` and run `wsl --shutdown`
automatically, but it is still experimental and `wsl --shutdown` stops every
WSL distribution on the machine. The manual path avoids unexpected disruption:

```powershell
# edit %UserProfile%\.wslconfig, then:
wsl --shutdown
docker desktop start
docker info --format '{{.MemTotal}}'
```

Verify that Docker reports roughly the requested memory before running
`refresh` and `verify`.

## Add models

One model per directory:

```text
D:\llm\models\
  qwen3-14b\
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml
  inkling-2-mini\
    Inkling-2-mini-IQ2_XXS.gguf
```

Find a GGUF that LM Studio already downloaded:

```powershell
Get-ChildItem "$env:USERPROFILE\.lmstudio\models" -Recurse -Filter *.gguf
Get-ChildItem "$env:USERPROFILE\.cache\lm-studio\models" -Recurse -Filter *.gguf
```

Copy it, or create a hardlink if the source and `D:` are on the same volume.
Hardlinks do not work across volumes.

For a tool-capable model such as Qwen3-14B, add `overrides.yaml`:

```powershell
@"
tools: true
context: 16384
"@ | Set-Content D:\llm\models\qwen3-14b\overrides.yaml
```

The scanner also polls every 60 seconds. To refresh immediately:

```powershell
.\platforms\windows\server.ps1 refresh
```

Check `http://localhost:8080/v1/models` and `http://localhost:8080/ui`.

## Verify

```powershell
.\platforms\windows\server.ps1 verify
```

<a href="assets/diagrams/en/12-use-cases.png"><img src="assets/diagrams/en/12-use-cases.png" alt="Use cases" width="100%"></a>

*Use cases: doctor, preflight, refresh and verify. [Editable source](DIAGRAMS.md)*

For a stricter check:

```powershell
.\platforms\windows\server.ps1 verify -Swaps 10
```

The first cold start can take 30-90 seconds per model. Models with the verdict
`too_big` do not appear in `/v1/models`; inspect `config/inventory.json` for the
reason.

## Connect OpenCode

Find the server IP with `ipconfig` (IPv4 address). Read the API key on the
server:

```powershell
Get-Content .env | Select-String '^API_KEY='
```

Point the OpenCode provider at the server and list the IDs reported by
`/v1/models`:

```jsonc
{
  "providers": {
    "model-depot": {
      "name": "Model Depot",
      "package": "@opencode/ai/providers/openai-compatible",
      "env": ["MODEL_DEPOT_API_KEY"],
      "settings": {
        "baseURL": "http://192.168.1.50:8080/v1",
        "headerTimeout": 900000,
        "chunkTimeout": false
      },
      "models": {
        "qwen3-14b": { "name": "Qwen3 14B" },
        "inkling-2-mini": { "name": "Inkling 2 mini" }
      }
    }
  }
}
```

On the laptop set the key and test the endpoint:

```bash
export MODEL_DEPOT_API_KEY="..."
curl http://192.168.1.50:8080/v1/models -H "Authorization: Bearer $MODEL_DEPOT_API_KEY"
```

If the request fails, check the Windows network profile. The bootstrap creates a
firewall rule for the Private profile; a Public network blocks it.

## Start and stop

Desktop shortcuts:

- **Model Depot — Start**
- **Model Depot — Stop**
- **Model Depot — Status**
- **Model Depot — Refresh**

Manual commands:

```powershell
.\platforms\windows\server.ps1 start
.\platforms\windows\server.ps1 stop
.\platforms\windows\server.ps1 status
```

`STOP_SCOPE` defaults to `stack`: only this compose project is stopped. Set it
to `docker` or `all` only on a dedicated machine; those modes stop Docker
Desktop and WSL, which may affect other projects.

To free RAM/CPU for games or another workload, stop everything deliberately:

```powershell
.\platforms\windows\server.ps1 stop-all -Force
```

`stop-all` stops the compose stack, Docker Desktop, WSL, `windows_exporter`
and `wslservice` (both become `Manual`). It affects other Docker/WSL projects,
hence the explicit `-Force`. Service changes may request UAC. To restore:

```powershell
Start-Service wslservice
docker desktop start
.\platforms\windows\server.ps1 start
Start-Service windows_exporter
Set-Service windows_exporter -StartupType Automatic
```

`server.ps1 start` starts `wslservice` automatically when it is stopped, but
`windows_exporter` stays manual until you start it explicitly.

## Monitoring

- `http://<server>:8080/ui` — llama-swap models, logs and playground.
- `http://localhost:3000` on the server — Grafana; the password is in `.env`.
- `http://localhost:9090` on the server — Prometheus.

The bootstrap opens only the API port in the firewall. For remote Grafana,
add a firewall rule deliberately or use Tailscale/VPN.

## Troubleshooting

Start with `doctor` and the container logs:

```powershell
.\platforms\windows\server.ps1 doctor
docker compose logs control llama-swap
```

If the GPU is not visible, check the driver, the Docker Desktop WSL2 backend and
the container itself:

```powershell
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

- **PowerShell blocks the script:** run it with `powershell -ExecutionPolicy
  Bypass -File ...`.
- **Private repository cannot be cloned:** run `gh auth login` or use a token.
- **A model is too big:** lower `context`, set `device: cpu`, or use a smaller
  quant.
- **Docker memory is too small:** see the Docker Desktop section above.
- **OpenCode cannot connect:** check the IP, the API key and the firewall
  profile.

## Linux

Docker Engine and the NVIDIA container toolkit must be present. Then:

```bash
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
./platforms/linux/bootstrap.sh --models-dir /srv/models --install-exporter
```

`server.sh` exposes the same `start`, `stop`, `status`, `refresh`, `doctor` and
`verify` commands. `server.sh install-service` adds a systemd unit.

## macOS

macOS runs the model server natively with Metal; Docker is used only for
monitoring. This path is experimental. Follow
[platforms/macos/README.md](../platforms/macos/README.md).
