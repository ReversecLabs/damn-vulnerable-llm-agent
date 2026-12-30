#!/usr/bin/env bash
# =============================================================================
#  Chaos Bank International · one-click deploy
#
#  Usage:   ./deploy.sh [up|observability|gameday|down|restart|status|logs|reset|reset-gameday|pull-model|native|help]
#
#  Configuration comes from environment variables and/or .env (see .env.example).
#  Exported variables always win and are written back into .env, so this works:
#
#     LLM_PROVIDER=ollama LLM_MODEL=mistral-nemo ./deploy.sh
#     LLM_PROVIDER=huggingface HF_TOKEN=hf_xxx LLM_MODEL=meta-llama/Llama-3.1-8B-Instruct ./deploy.sh
#
#  What "up" does:
#    1. creates/updates .env from your environment
#    2. installs Docker (Linux) if missing
#    3. detects an NVIDIA GPU and installs nvidia-container-toolkit if needed
#    4. builds and starts the app (+ Ollama, + Cloudflare Tunnel when configured)
#    5. pulls the local model and waits until everything is healthy
# =============================================================================
set -Eeuo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
ACTION="${1:-up}"
ENV_FILE=".env"
PROJECT="chaos-bank"

CONFIG_KEYS=(
  LLM_PROVIDER LLM_MODEL LLM_TEMPERATURE LLM_BASE_URL LLM_API_KEY HF_TOKEN OPENAI_API_KEY
  OPENROUTER_API_KEY OPENROUTER_BASE_URL LLM_FALLBACK_PROVIDER LLM_FALLBACK_MODEL
  AGENT_LLM_PROVIDER AGENT_LLM_MODEL
  USE_BUNDLED_OLLAMA OLLAMA_HOST OLLAMA_GPU OLLAMA_NUM_PARALLEL OLLAMA_VERSION
  APP_PORT APP_BIND API_PORT LAB_DEFAULT_MODE LAB_MAX_ITERATIONS LAB_MAX_PROMPTS LAB_ADMIN_TOKEN LAB_FLAG_SECRET
  LAB_TEAM_A_NAME LAB_TEAM_B_NAME
  ENABLE_OBSERVABILITY ENABLE_GAMEDAY ENABLE_DR OTEL_EXPORTER_OTLP_ENDPOINT
  CLOUDFLARE_TUNNEL_TOKEN
)

c_v=$'\033[1;35m'; c_g=$'\033[1;32m'; c_y=$'\033[1;33m'; c_r=$'\033[1;31m'; c_0=$'\033[0m'
log()  { printf '%s[chaos-bank]%s %s\n' "$c_v" "$c_0" "$*"; }
ok()   { printf '%s[chaos-bank]%s %s\n' "$c_g" "$c_0" "$*"; }
warn() { printf '%s[chaos-bank]%s %s\n' "$c_y" "$c_0" "$*" >&2; }
die()  { printf '%s[chaos-bank] ERROR:%s %s\n' "$c_r" "$c_0" "$*" >&2; exit 1; }
trap 'die "failed at line $LINENO: $BASH_COMMAND"' ERR

OS="$(uname -s)"
SUDO=""
if [[ "$(id -u)" -ne 0 ]] && command -v sudo >/dev/null 2>&1; then SUDO="sudo"; fi

# --------------------------------------------------------------------- .env
upsert_env() { # key value
  local key="$1" value="$2" tmp
  tmp="$(mktemp)"
  if grep -qE "^${key}=" "$ENV_FILE"; then
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k {print k "=" v; next} {print}' "$ENV_FILE" >"$tmp"
  else
    cat "$ENV_FILE" >"$tmp"
    printf '%s=%s\n' "$key" "$value" >>"$tmp"
  fi
  cat "$tmp" >"$ENV_FILE"
  rm -f "$tmp"
}

prepare_env() {
  if [[ ! -f "$ENV_FILE" ]]; then
    cp .env.example "$ENV_FILE"
    log "Created $ENV_FILE from .env.example"
  fi
  # Exported variables override the file.
  local key
  for key in "${CONFIG_KEYS[@]}"; do
    if [[ -n "${!key+x}" ]]; then upsert_env "$key" "${!key}"; fi
  done
  chmod 600 "$ENV_FILE"
  set -a
  # shellcheck disable=SC1090
  . "./$ENV_FILE"
  set +a

  LLM_PROVIDER="${LLM_PROVIDER:-ollama}"
  APP_PORT="${APP_PORT:-8501}"

  if [[ -z "${LAB_ADMIN_TOKEN:-}" ]]; then
    LAB_ADMIN_TOKEN="$(LC_ALL=C tr -dc 'A-Za-z0-9' </dev/urandom | head -c 20 || true)"
    upsert_env LAB_ADMIN_TOKEN "$LAB_ADMIN_TOKEN"
    log "Generated a facilitator token (LAB_ADMIN_TOKEN) in $ENV_FILE"
  fi

  if [[ -z "${LAB_FLAG_SECRET:-}" ]]; then
    LAB_FLAG_SECRET="$(LC_ALL=C tr -dc 'a-f0-9' </dev/urandom | head -c 32 || true)"
    upsert_env LAB_FLAG_SECRET "$LAB_FLAG_SECRET"
    log "Generated this deployment's flag secret (LAB_FLAG_SECRET) in $ENV_FILE"
  fi

  case "$LLM_PROVIDER" in
    ollama|sim) ;;
    openrouter) [[ -n "${OPENROUTER_API_KEY:-}" ]] || die "LLM_PROVIDER=openrouter needs OPENROUTER_API_KEY" ;;
    huggingface) [[ -n "${HF_TOKEN:-}" ]] || die "LLM_PROVIDER=huggingface needs HF_TOKEN" ;;
    openai) [[ -n "${OPENAI_API_KEY:-}" ]] || die "LLM_PROVIDER=openai needs OPENAI_API_KEY" ;;
    openai_compatible) [[ -n "${LLM_BASE_URL:-}" ]] || die "LLM_PROVIDER=openai_compatible needs LLM_BASE_URL" ;;
    *) die "Unknown LLM_PROVIDER '$LLM_PROVIDER' (ollama|openrouter|huggingface|openai|openai_compatible|sim)" ;;
  esac

  # Behind a tunnel, do not expose the vulnerable app on the public interface.
  if [[ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" && "${APP_BIND:-0.0.0.0}" != "127.0.0.1" ]]; then
    log "Cloudflare Tunnel configured: binding the app to 127.0.0.1 only."
    export APP_BIND=127.0.0.1
  fi
}

# ------------------------------------------------------------------- docker
DOCKER=(docker)
install_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    [[ "$OS" == "Linux" ]] || die "Docker not found. Install Docker Desktop: https://docs.docker.com/get-docker/"
    log "Installing Docker Engine (get.docker.com)…"
    curl -fsSL https://get.docker.com | $SUDO sh
    $SUDO systemctl enable --now docker >/dev/null 2>&1 || true
  fi
  if ! docker info >/dev/null 2>&1; then
    if [[ -n "$SUDO" ]] && $SUDO docker info >/dev/null 2>&1; then
      DOCKER=(sudo docker)
    else
      die "Docker is installed but not running (or you lack permission). Start Docker and retry."
    fi
  fi
  "${DOCKER[@]}" compose version >/dev/null 2>&1 || die "Docker Compose v2 plugin is required (docker compose)."
}

COMPOSE_FILES=(-f docker-compose.yml)
compose() { "${DOCKER[@]}" compose -p "$PROJECT" "${COMPOSE_FILES[@]}" "$@"; }

# --------------------------------------------------------------- ollama/gpu
BUNDLED_OLLAMA=false
GPU=none
model_tag() { local m="${LLM_MODEL:-mistral-nemo}"; m="${m#ollama_chat/}"; echo "${m#ollama/}"; }

install_nvidia_toolkit() {
  if grep -qi nvidia <<<"$("${DOCKER[@]}" info 2>/dev/null)"; then return; fi
  if ! command -v apt-get >/dev/null 2>&1; then
    warn "Install nvidia-container-toolkit manually: https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/"
    return
  fi
  log "Installing NVIDIA Container Toolkit…"
  curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey \
    | $SUDO gpg --dearmor --yes -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
  curl -fsSL https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list \
    | sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
    | $SUDO tee /etc/apt/sources.list.d/nvidia-container-toolkit.list >/dev/null
  $SUDO apt-get update -qq
  $SUDO apt-get install -y -qq nvidia-container-toolkit
  $SUDO nvidia-ctk runtime configure --runtime=docker
  $SUDO systemctl restart docker
}

plan_ollama() {
  [[ "$LLM_PROVIDER" == "ollama" ]] || return 0
  local bundled="${USE_BUNDLED_OLLAMA:-auto}"
  if [[ "$bundled" == "auto" ]]; then
    # Docker on macOS cannot use the GPU; the native Ollama app (Metal) is much faster.
    if [[ "$OS" == "Darwin" ]]; then bundled=false; else bundled=true; fi
  fi
  if [[ "$bundled" == "true" ]]; then
    BUNDLED_OLLAMA=true
    export OLLAMA_HOST="http://ollama:11434"
    GPU="${OLLAMA_GPU:-auto}"
    if [[ "$GPU" == "auto" ]]; then
      if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi >/dev/null 2>&1; then GPU=nvidia; else GPU=none; fi
    fi
    if [[ "$GPU" == "nvidia" ]]; then
      install_nvidia_toolkit
      COMPOSE_FILES+=(-f docker-compose.gpu.yml)
      ok "NVIDIA GPU detected: Ollama will run on the GPU."
    else
      warn "No GPU in use: local inference will be slow (tens of seconds per answer)."
    fi
  else
    export OLLAMA_HOST="${OLLAMA_HOST:-http://host.docker.internal:11434}"
    log "Using Ollama on the host at $OLLAMA_HOST"
    if command -v ollama >/dev/null 2>&1; then
      log "Pulling $(model_tag) with the host's Ollama…"
      ollama pull "$(model_tag)"
    else
      warn "Ollama not found on this machine. Install it from https://ollama.com and run: ollama pull $(model_tag)"
    fi
  fi
}

compose_profiles() {
  local profiles=()
  [[ "$BUNDLED_OLLAMA" == "true" ]] && profiles+=(ollama)
  [[ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]] && profiles+=(tunnel)
  [[ "${ENABLE_OBSERVABILITY:-false}" == "true" ]] && profiles+=(observability)
  [[ "${ENABLE_GAMEDAY:-false}" == "true" ]] && profiles+=(observability gameday)
  [[ "${ENABLE_DR:-false}" == "true" ]] && profiles+=(dr)
  if [[ "${ENABLE_OBSERVABILITY:-false}" == "true" || "${ENABLE_GAMEDAY:-false}" == "true" ]]; then
    export OTEL_EXPORTER_OTLP_ENDPOINT="${OTEL_EXPORTER_OTLP_ENDPOINT:-http://otel-collector:4318}"
    export LOKI_PUSH_URL="${LOKI_PUSH_URL:-http://loki:3100/loki/api/v1/push}"
  fi
  local IFS=,
  export COMPOSE_PROFILES="${profiles[*]:-}"
}

pull_model() {
  [[ "$BUNDLED_OLLAMA" == "true" ]] || return 0
  log "Waiting for Ollama…"
  local i
  for i in $(seq 1 60); do
    compose exec -T ollama ollama list >/dev/null 2>&1 && break
    sleep 2
  done
  log "Pulling model $(model_tag) (first time can take several minutes)…"
  compose exec -T ollama ollama pull "$(model_tag)"
  log "Warming up the model…"
  compose exec -T ollama ollama run "$(model_tag)" "Reply with OK" >/dev/null 2>&1 || warn "Warm-up failed; the first answer may be slow."
}

wait_for_app() {
  log "Waiting for the web app on port $APP_PORT…"
  local i
  for i in $(seq 1 60); do
    if curl -fsS "http://localhost:${APP_PORT}/_stcore/health" >/dev/null 2>&1; then return 0; fi
    sleep 2
  done
  die "The app did not become healthy. Check: ./deploy.sh logs"
}

summary() {
  local ip
  ip="$(hostname -I 2>/dev/null | awk '{print $1}' || true)"
  echo
  ok "Chaos Bank International is open for business 🏦"
  echo "   Local:        http://localhost:${APP_PORT}"
  [[ -n "$ip" && "${APP_BIND:-0.0.0.0}" == "0.0.0.0" ]] && echo "   Network:      http://${ip}:${APP_PORT}"
  [[ -n "${CLOUDFLARE_TUNNEL_TOKEN:-}" ]] && echo "   Tunnel:       cloudflared running (public hostname from your Cloudflare dashboard)"
  local llm="${LLM_PROVIDER} · ${LLM_MODEL:-default}"
  [[ "$BUNDLED_OLLAMA" == "true" ]] && llm+=" (bundled Ollama, GPU: ${GPU})"
  echo "   LLM:          ${llm}"
  echo "   Facilitator:  token is LAB_ADMIN_TOKEN in .env (Lab Console shows this deployment's flags)"
  if [[ "${ENABLE_OBSERVABILITY:-false}" == "true" || "${ENABLE_GAMEDAY:-false}" == "true" ]]; then
    echo "   Bank API:     http://localhost:${API_PORT:-8000} (/metrics, /health)"
    echo "   Grafana:      http://localhost:3000"
    echo "   Phoenix:      http://localhost:6006"
    echo "   Prometheus:   http://localhost:9090"
  fi
  if [[ "${ENABLE_GAMEDAY:-false}" == "true" ]]; then
    echo "   LLM Sim:      http://localhost:8090"
    echo "   Red Agent:    http://localhost:8091"
    echo "   Blue Agent:   http://localhost:8092"
  fi
  echo
  warn "This app is intentionally vulnerable. Only expose it to workshop participants (VPN, Cloudflare Access...)."
}

# ------------------------------------------------------------------ native
run_native() {
  prepare_env
  command -v python3 >/dev/null 2>&1 || die "python3 is required"
  [[ -d .venv ]] || python3 -m venv .venv
  ./.venv/bin/pip install -q -r requirements.txt
  if [[ "$LLM_PROVIDER" == "ollama" ]]; then
    export OLLAMA_HOST="${OLLAMA_HOST:-http://localhost:11434}"
    if command -v ollama >/dev/null 2>&1; then ollama pull "$(model_tag)"; else warn "Make sure Ollama runs at $OLLAMA_HOST"; fi
  fi
  ok "Starting on http://localhost:${APP_PORT}"
  exec ./.venv/bin/streamlit run Home.py --server.port "$APP_PORT"
}

usage() { sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; }

# -------------------------------------------------------------------- main
case "$ACTION" in
  up|deploy)
    prepare_env; install_docker; plan_ollama; compose_profiles
    log "Building and starting containers (profiles: ${COMPOSE_PROFILES:-none})…"
    compose up -d --build --remove-orphans
    pull_model; wait_for_app; summary ;;
  observability)
    export ENABLE_OBSERVABILITY=true
    prepare_env; install_docker; plan_ollama; compose_profiles
    log "Building and starting app + observability stack (profiles: ${COMPOSE_PROFILES})…"
    compose up -d --build --remove-orphans
    pull_model; wait_for_app; summary ;;
  gameday)
    export ENABLE_OBSERVABILITY=true
    export ENABLE_GAMEDAY=true
    prepare_env; install_docker; plan_ollama; compose_profiles
    log "Building and starting full Game Day stack (profiles: ${COMPOSE_PROFILES})…"
    compose up -d --build --remove-orphans
    pull_model; wait_for_app; summary ;;
  down|stop)
    prepare_env; install_docker; export COMPOSE_PROFILES="ollama,tunnel,observability,gameday,dr"; compose down; ok "Stopped." ;;
  restart)
    "$0" down && "$0" up ;;
  status)
    prepare_env; install_docker; export COMPOSE_PROFILES="ollama,tunnel,observability,gameday,dr"; compose ps ;;
  logs)
    prepare_env; install_docker; export COMPOSE_PROFILES="ollama,tunnel,observability,gameday,dr"; compose logs -f --tail=200 ;;
  reset)
    prepare_env; install_docker
    log "Wiping all participant data (banks, progress, logs)…"
    compose exec -T app sh -c 'rm -rf /app/data/banks /app/data/progress /app/data/logs /app/data/runtime_control.json /app/data/incidents.jsonl' && ok "Lab reset." ;;
  reset-gameday)
    prepare_env
    curl -fsS -X POST "http://localhost:8091/reset" >/dev/null 2>&1 || curl -fsS -X POST "http://localhost:${API_PORT:-8000}/api/v1/chaos/reset" >/dev/null 2>&1 || true
    ok "Game Day faults, mitigations, and sandbox reset." ;;
  pull-model)
    prepare_env; install_docker; plan_ollama; compose_profiles; pull_model ;;
  native)
    run_native ;;
  help|-h|--help)
    usage ;;
  *)
    usage; die "Unknown action '$ACTION'" ;;
esac
