#!/usr/bin/env bash
# Model Depot host controller for Linux.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
cd "$REPO_ROOT"

if [[ -f .env ]]; then
  set -a
  # shellcheck disable=SC1091
  . ./.env
  set +a
fi

MODELS_DIR="${MODELS_DIR:-./models}"
LLAMA_SWAP_PORT="${LLAMA_SWAP_PORT:-8080}"
CONTROL_PORT="${CONTROL_PORT:-9095}"
STOP_SCOPE="${STOP_SCOPE:-stack}"
API_KEY="${API_KEY:-}"
MONITORING="${MONITORING:-on}"
CONTAINER_METRICS="${CONTAINER_METRICS:-auto}"
GPU_VENDOR="${GPU_VENDOR:-auto}"

if [[ "$GPU_VENDOR" == "auto" ]]; then
  if command -v nvidia-smi >/dev/null 2>&1; then
    GPU_VENDOR="nvidia"
  elif command -v rocm-smi >/dev/null 2>&1; then
    GPU_VENDOR="amd"
  else
    GPU_VENDOR="none"
  fi
fi

log()  { printf '[model-depot] %s\n' "$*"; }
die()  { printf '[model-depot] ERROR: %s\n' "$*" >&2; exit 1; }

compose() {
  local args=(compose --env-file .env -f compose.yaml)
  if [[ "$GPU_VENDOR" == "nvidia" ]]; then
    args+=(-f compose.nvidia.yaml)
  elif [[ "$GPU_VENDOR" == "amd" ]]; then
    args+=(-f compose.amd.yaml)
  fi
  if [[ "$MONITORING" == "on" ]]; then
    args+=(--profile monitoring)
  fi
  if [[ "$CONTAINER_METRICS" == "cadvisor" ]]; then
    args+=(--profile cadvisor)
  fi
  docker "${args[@]}" "$@"
}

ensure_docker() {
  command -v docker >/dev/null 2>&1 || die "docker is not installed. Run platforms/linux/bootstrap.sh"
  docker info >/dev/null 2>&1 || die "Docker engine is not reachable. Start it and retry."
}

write_resources() {
  mkdir -p config/data "$MODELS_DIR"

  local mem_kb ram_total docker_mem budget gpu_json="null"
  mem_kb="$(awk '/MemTotal/ {print $2}' /proc/meminfo)"
  ram_total=$((mem_kb * 1024))
  docker_mem="$(docker info --format '{{.MemTotal}}' 2>/dev/null || echo 0)"
  budget="$ram_total"
  if [[ "$docker_mem" -gt 0 ]]; then
    budget="$docker_mem"
  fi
  if [[ "$budget" -gt 2147483648 ]]; then
    budget=$((budget - 2147483648))
  else
    budget=0
  fi

  if command -v nvidia-smi >/dev/null 2>&1; then
    local line name total free
    line="$(nvidia-smi --query-gpu=name,memory.total,memory.free --format=csv,noheader,nounits 2>/dev/null | head -n1 || true)"
    if [[ -n "$line" ]]; then
      IFS=',' read -r name total free <<<"$line"
      name="$(echo "$name" | sed 's/^ *//;s/ *$//')"
      total=$(( ${total// /} * 1024 * 1024 ))
      free=$(( ${free// /} * 1024 * 1024 ))
      gpu_json=$(printf '{"vendor":"nvidia","name":"%s","memory_total_bytes":%s,"memory_free_bytes":%s}' \
        "$name" "$total" "$free")
    fi
  fi

  # AMD: amdgpu exposes VRAM through sysfs and needs no extra tools.
  if [[ "$gpu_json" == "null" ]]; then
    local card total used free name
    for card in /sys/class/drm/card*/device; do
      if [[ -r "$card/mem_info_vram_total" ]]; then
        total="$(cat "$card/mem_info_vram_total" 2>/dev/null || echo 0)"
        used="$(cat "$card/mem_info_vram_used" 2>/dev/null || echo 0)"
        if [[ "$total" -gt 0 ]]; then
          free=$((total - used))
          name="$(cat "$card/product_name" 2>/dev/null || echo 'AMD GPU')"
          gpu_json=$(printf '{"vendor":"amd","name":"%s","memory_total_bytes":%s,"memory_free_bytes":%s}' \
            "$name" "$total" "$free")
          break
        fi
      fi
    done
  fi

  cat > config/resources.json <<EOF
{
  "platform": "linux",
  "memory_model": "discrete",
  "system_memory_total_bytes": $ram_total,
  "system_memory_budget_bytes": $budget,
  "accelerator": $gpu_json
}
EOF

  mkdir -p core/monitoring/prometheus/targets
  cat > core/monitoring/prometheus/targets/host.yml <<'EOF'
- targets: ["host.docker.internal:9100"]
  labels:
    instance: linux-host
EOF

  printf '%s' "$API_KEY" > config/api_key

  log "resources: RAM budget $((budget / 1024 / 1024 / 1024)) GB, GPU $(if [[ "$gpu_json" != "null" ]]; then echo nvidia; else echo none; fi)"
}

wait_health() {
  local deadline=$((SECONDS + 120))
  while (( SECONDS < deadline )); do
    if curl -fsS "http://localhost:${LLAMA_SWAP_PORT}/health" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  die "llama-swap did not become healthy. Check: docker compose logs llama-swap"
}

start_stack() {
  ensure_docker
  write_resources
  compose build control
  compose run --rm --no-deps control python scan.py --once
  compose up -d --remove-orphans
  wait_health
  log "started"
  show_status
}

stop_stack() {
  if [[ -f .env ]]; then
    compose down --remove-orphans || true
  fi

  if [[ "$STOP_SCOPE" == "docker" || "$STOP_SCOPE" == "all" ]]; then
    log "stopping Docker Engine (STOP_SCOPE=$STOP_SCOPE)"
    if command -v systemctl >/dev/null 2>&1; then
      sudo systemctl stop docker.socket docker 2>/dev/null || true
    fi
  fi

  log "stopped (scope: $STOP_SCOPE)"
}

show_status() {
  compose ps || true
  local auth=()
  if [[ -n "$API_KEY" ]]; then
    auth=(-H "Authorization: Bearer $API_KEY")
  fi

  if command -v curl >/dev/null 2>&1; then
    local models running
    models="$(curl -fsS "${auth[@]}" "http://localhost:${LLAMA_SWAP_PORT}/v1/models" 2>/dev/null || true)"
    running="$(curl -fsS "${auth[@]}" "http://localhost:${LLAMA_SWAP_PORT}/running" 2>/dev/null || true)"
    if command -v python3 >/dev/null 2>&1; then
      python3 - "$models" "$running" <<'PY' || true
import json, sys
try:
    models = json.loads(sys.argv[1]).get("data", [])
    print(f"[model-depot] models ({len(models)}): " + ", ".join(m.get("id", "?") for m in models))
except Exception:
    print("[model-depot] models: endpoint not reachable")
try:
    running = json.loads(sys.argv[2]).get("running", [])
    ready = [m.get("model") for m in running if m.get("state") == "ready"]
    print("[model-depot] loaded: " + (", ".join(ready) if ready else "none"))
except Exception:
    pass
PY
    fi
  fi

  log "llama-swap UI: http://localhost:${LLAMA_SWAP_PORT}/ui"
  log "control:      http://localhost:${CONTROL_PORT}/"
  if [[ "$MONITORING" == "on" ]]; then
    log "grafana:      http://localhost:${GRAFANA_PORT:-3000}/"
    log "prometheus:   http://localhost:${PROMETHEUS_PORT:-9090}/"
  fi
}

refresh() {
  ensure_docker
  write_resources
  compose run --rm --no-deps control python scan.py --once
  log "refresh complete"
}

control_ready() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "  [WARN] python3 not found; cannot check /readyz"
    return 3
  fi
  python3 - "$CONTROL_PORT" <<'PY'
import json
import sys
import urllib.error
import urllib.request

port = sys.argv[1]
try:
    with urllib.request.urlopen(f"http://localhost:{port}/readyz", timeout=5) as response:
        status = response.status
        data = json.load(response)
except urllib.error.HTTPError as exc:
    status = exc.code
    try:
        data = json.loads(exc.read().decode())
    except Exception:
        data = {}
except Exception as exc:
    print(f"  [WARN] control unreachable on :{port} ({exc}); run start")
    sys.exit(3)

if status == 200 and data.get("ok"):
    print("  [ok] control ready (/readyz)")
    sys.exit(0)

print(f"  [FAIL] control not ready: {data.get('code', 'unknown')}")
for name, check in (data.get("checks") or {}).items():
    if isinstance(check, dict) and not check.get("ok"):
        print(f"         {name}: {check.get('error') or 'not ok'}")
sys.exit(1)
PY
}

doctor() {
  local fatal=0
  log "doctor"

  if [[ -f .env ]]; then
    echo "  [ok] .env present"
  else
    echo "  [FAIL] .env missing"
    fatal=$((fatal + 1))
  fi

  if command -v docker >/dev/null 2>&1; then
    if docker info >/dev/null 2>&1; then
      echo "  [ok] Docker engine reachable"
    else
      echo "  [FAIL] Docker engine not reachable"
      fatal=$((fatal + 1))
    fi
  else
    echo "  [FAIL] docker not installed"
    fatal=$((fatal + 1))
  fi

  if command -v nvidia-smi >/dev/null 2>&1; then
    echo "  [ok] GPU: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -n1)"
    if docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi >/dev/null 2>&1; then
      echo "  [ok] GPU passthrough works"
    else
      echo "  [FAIL] GPU is not available inside Docker"
      fatal=$((fatal + 1))
    fi
  else
    echo "  [WARN] nvidia-smi not found (CPU-only host?)"
  fi

  if ss -ltn 2>/dev/null | grep -q ":${LLAMA_SWAP_PORT} "; then
    echo "  [WARN] port ${LLAMA_SWAP_PORT} is already in use"
  else
    echo "  [ok] port ${LLAMA_SWAP_PORT} is free"
  fi

  local ready_rc=0
  control_ready || ready_rc=$?
  if [[ "$ready_rc" -eq 1 ]]; then
    fatal=$((fatal + 1))
  fi

  local foreign
  foreign="$(docker ps --format '{{.Names}}' 2>/dev/null | grep -v '^model-depot' || true)"
  if [[ -n "$foreign" && "$STOP_SCOPE" != "stack" ]]; then
    echo "  [WARN] other containers are running and STOP_SCOPE=$STOP_SCOPE"
    echo "         stop will affect: $(echo "$foreign" | tr '\n' ' ')"
  fi

  if [[ "$MONITORING" == "on" ]]; then
    if systemctl is-active --quiet node_exporter 2>/dev/null; then
      echo "  [ok] node_exporter service active"
    else
      echo "  [WARN] node_exporter not active; host metrics will be empty"
    fi
  fi

  if [[ "$fatal" -gt 0 ]]; then
    echo "doctor found $fatal fatal issue(s)"
    exit 1
  fi
  echo "doctor: no fatal issues"
}

preflight() {
  local model_id="${1:-}"
  local as_json="${2:-}"
  [[ -n "$model_id" ]] || die "usage: $0 preflight <model-id> [--json]"
  python3 - "$LLAMA_SWAP_PORT" "$API_KEY" "$model_id" "$as_json" <<'PY'
import json
import sys
import urllib.error
import urllib.parse
import urllib.request

port, api_key, model_id, as_json = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
base = f"http://localhost:{port}"
headers = {}
if api_key:
    headers["Authorization"] = f"Bearer {api_key}"
url = base + "/preflight/" + urllib.parse.quote(model_id, safe="")
try:
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        data = json.load(response)
except urllib.error.HTTPError as exc:
    data = json.loads(exc.read().decode())
except Exception as exc:
    print(f"preflight failed: {exc}", file=sys.stderr)
    sys.exit(1)

if as_json == "--json":
    print(json.dumps(data, indent=2, ensure_ascii=False))
elif data.get("ok"):
    print(f"  [ok] {data.get('model')}: {data.get('message')}")
else:
    print(f"  [FAIL] {data.get('model')}: {data.get('code')} - {data.get('message')}")
    for tip in data.get("suggestions") or []:
        print(f"         try: {tip}")
sys.exit(0 if data.get("ok") else 2)
PY
}

verify() {
  command -v python3 >/dev/null 2>&1 || die "python3 is required for verify"

  python3 - "$LLAMA_SWAP_PORT" "$API_KEY" "${SWAPS:-3}" <<'PY'
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

port, api_key, swaps = sys.argv[1], sys.argv[2], int(sys.argv[3])
base = f"http://localhost:{port}"
headers = {"Content-Type": "application/json"}
if api_key:
    headers["Authorization"] = f"Bearer {api_key}"

def call(method, path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)

print("[model-depot] verify")
try:
    models = call("GET", "/v1/models", timeout=30).get("data", [])
except Exception as exc:
    print(f"  [FAIL] cannot read /v1/models: {exc}")
    sys.exit(1)

ids = [model.get("id") for model in models if model.get("id")]
if not ids:
    print("  [FAIL] no models are listed")
    sys.exit(1)

failed = 0
print("[model-depot] preflight")
checked = []
for model_id in ids:
    path = "/preflight/" + urllib.parse.quote(model_id, safe="")
    try:
        preflight = call("GET", path, timeout=30)
    except urllib.error.HTTPError as exc:
        try:
            preflight = json.loads(exc.read().decode())
        except Exception:
            preflight = {"ok": False, "code": "preflight_error", "message": str(exc)}
    except Exception as exc:
        print(f"  [WARN] {model_id}: preflight unavailable: {exc}")
        checked.append(model_id)
        continue
    if not preflight.get("ok"):
        failed += 1
        print(f"  [FAIL] {model_id}: {preflight.get('code')} - {preflight.get('message')}")
        continue
    checked.append(model_id)

ids = checked
if not ids:
    print("  [FAIL] preflight rejected every model")
    sys.exit(1)
print(f"[model-depot] models: {len(ids)}")

for model_id in ids:
    started = time.time()
    try:
        call("POST", "/v1/chat/completions", {
            "model": model_id,
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 1,
            "stream": False,
        })
        print(f"  [ok] {model_id} cold start {time.time() - started:.1f}s")
    except Exception as exc:
        failed += 1
        print(f"  [FAIL] {model_id} after {time.time() - started:.1f}s: {exc}")

print(f"[model-depot] swap test ({swaps} rounds)")
for round_index in range(swaps):
    model_id = ids[round_index % len(ids)]
    try:
        call("POST", "/v1/chat/completions", {
            "model": model_id,
            "messages": [{"role": "user", "content": "Say OK"}],
            "max_tokens": 1,
            "stream": False,
        })
        print(f"  [ok] round {round_index + 1}: {model_id}")
    except Exception as exc:
        failed += 1
        print(f"  [FAIL] round {round_index + 1} {model_id}: {exc}")

try:
    call("POST", "/api/models/unload", timeout=60)
    time.sleep(3)
    running = call("GET", "/running", timeout=30).get("running", [])
    ready = [item.get("model") for item in running if item.get("state") == "ready"]
    if ready:
        failed += 1
        print(f"  [FAIL] still ready after unload: {', '.join(ready)}")
    else:
        print("  [ok] no model is ready after unload")
except Exception as exc:
    print(f"  [WARN] unload check failed: {exc}")

if failed:
    print(f"verify: {failed} failure(s)")
    sys.exit(1)
print("verify: ok")
PY
}

shortcuts() {
  local apps="$HOME/.local/share/applications"
  local desktop="$HOME/Desktop"
  mkdir -p "$apps" "$desktop"

  write_shortcut() {
    local command="$1" name="$2" terminal="$3"
    local file="$apps/model-depot-${command}.desktop"
    cat > "$file" <<EOF
[Desktop Entry]
Type=Application
Name=Model Depot — ${name}
Comment=${name} the local model depot
Exec=${REPO_ROOT}/platforms/linux/server.sh ${command}
Path=${REPO_ROOT}
Terminal=${terminal}
Icon=utilities-terminal
Categories=Utility;
EOF
    chmod +x "$file"
    cp "$file" "$desktop/" 2>/dev/null || true
    log "shortcut: $file"
  }

  write_shortcut start Start true
  write_shortcut stop Stop true
  write_shortcut refresh Refresh true
  write_shortcut open-ui "Open UI" false
}

open_ui() {
  xdg-open "http://localhost:${LLAMA_SWAP_PORT}/ui" >/dev/null 2>&1 || \
    log "open http://localhost:${LLAMA_SWAP_PORT}/ui"
}

install_service() {
  local service_user="${SUDO_USER:-$USER}"
  local service_home
  service_home="$(getent passwd "$service_user" | cut -d: -f6 || echo "$HOME")"
  local unit="/etc/systemd/system/model-depot.service"

  sudo tee "$unit" >/dev/null <<EOF
[Unit]
Description=Model Depot
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
User=${service_user}
Environment=HOME=${service_home}
WorkingDirectory=${REPO_ROOT}
ExecStart=${REPO_ROOT}/platforms/linux/server.sh start
ExecStop=${REPO_ROOT}/platforms/linux/server.sh stop
TimeoutStartSec=0

[Install]
WantedBy=multi-user.target
EOF

  sudo systemctl daemon-reload
  sudo systemctl enable --now model-depot.service
  log "systemd unit installed and started"
}

command="${1:-status}"
case "$command" in
  start) start_stack ;;
  stop) stop_stack ;;
  status) ensure_docker; show_status ;;
  refresh) refresh ;;
  doctor) doctor ;;
  preflight) preflight "${2:-}" "${3:-}" ;;
  verify) verify ;;
  shortcuts) shortcuts ;;
  open-ui) open_ui ;;
  logs) compose logs --tail 200 -f llama-swap control ;;
  install-service) install_service ;;
  *) die "usage: $0 {start|stop|status|refresh|doctor|preflight|verify|shortcuts|open-ui|logs|install-service}" ;;
esac
