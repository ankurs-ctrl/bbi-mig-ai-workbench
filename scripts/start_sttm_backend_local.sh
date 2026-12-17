#!/bin/bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
SERVICE_DIR="${ROOT_DIR}/services/sttm-builder"
VENV_DIR="${SERVICE_DIR}/.venv"
ENV_FILE="${SERVICE_DIR}/.env.local"
EXTERNAL_ENV=false
if [[ "${1:-}" == "--env-file" ]]; then
  [[ $# -eq 2 && -f "$2" ]] || { echo "Usage: $0 [--env-file existing-config]" >&2; exit 1; }
  ENV_FILE="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
  EXTERNAL_ENV=true
elif [[ $# -gt 0 ]]; then
  echo "Usage: $0 [--env-file existing-config]" >&2; exit 1
fi
ENV_EXAMPLE="${SERVICE_DIR}/.env.example"
PORT="${PORT:-8000}"
HOST="${HOST:-0.0.0.0}"
RELOAD="${RELOAD:-true}"
SAFE_LOCAL_STARTUP="${SAFE_LOCAL_STARTUP:-false}"
if [[ "${SAFE_LOCAL_STARTUP}" != "true" && "${SAFE_LOCAL_STARTUP}" != "false" ]]; then
  printf '%s\n' 'SAFE_LOCAL_STARTUP must be true or false.' >&2; exit 1
fi
# Read the acknowledgement only from the launching process, never from dotenv.
SAFE_LOCAL_SHARED_DEV_ACK="${SAFE_LOCAL_SHARED_DEV_ACK:-}"
if [[ -n "${SAFE_LOCAL_SHARED_DEV_ACK}" ]]; then
  [[ "${SAFE_LOCAL_STARTUP}" == "true" && "${SAFE_LOCAL_SHARED_DEV_ACK}" == "deployed-matching-code-and-shared-queue-accepted" ]] || {
    printf '%s\n' 'Shared DEV requires SAFE_LOCAL_STARTUP=true and the explicit deployment/shared-queue acknowledgement.' >&2; exit 1;
  }
fi
# PAT is opt-in from the launching process only, never from dotenv.
SAFE_LOCAL_PAT_MODE="${SAFE_LOCAL_PAT_MODE:-false}"
case "${SAFE_LOCAL_PAT_MODE}" in
  true)
    [[ "${SAFE_LOCAL_STARTUP}" == "true" && -n "${SAFE_LOCAL_SHARED_DEV_ACK}" ]] || {
      printf '%s\n' 'PAT mode requires safe shared DEV startup with explicit acknowledgement.' >&2; exit 1;
    } ;;
  false) ;;
  *) printf '%s\n' 'SAFE_LOCAL_PAT_MODE must be true or false.' >&2; exit 1 ;;
esac
export SAFE_LOCAL_PAT_MODE
if [[ "${SAFE_LOCAL_STARTUP}" == "true" ]]; then
  [[ "${EXTERNAL_ENV}" == "true" ]] || { printf '%s\n' 'Safe local startup requires an external env file.' >&2; exit 1; }
  export HOST=127.0.0.1 RELOAD=false COCO_ENABLED=false
  export MIGRATION_AGENT_ENABLED=false DEV_SNAPSHOT_CACHE_MODE=off
  if [[ -n "${SAFE_LOCAL_SHARED_DEV_ACK}" ]]; then
    export APP_ENV=local MIGRATION_AGENT_ENABLED=true
    export AUTH_MODE=ingress_headers LOCAL_DEV_AUTH_ENABLED=true
    export SNOWFLAKE_AUTHENTICATOR=externalbrowser LOCAL_DEV_BYPASS_METADATA=false
    if [[ "${SAFE_LOCAL_PAT_MODE}" == "true" ]]; then
      export SNOWFLAKE_AUTHENTICATOR=PROGRAMMATIC_ACCESS_TOKEN
    fi
    export SPCS_EXECUTE_AS_CALLER_ENABLED=true
    # Diagnostic prefix only; it does not route or isolate shared queue claims.
    export MIGRATION_AGENT_WORKER_ID=local-dev
  fi
  PORT=8000
fi

log() {
  printf '[sttm-backend] %s\n' "$*"
}

die() {
  printf '[sttm-backend] ERROR: %s\n' "$*" >&2
  exit 1
}

find_python() {
  if venv_python_path >/dev/null 2>&1; then
    venv_python_path
    return 0
  fi

  if command -v python3 >/dev/null 2>&1; then
    command -v python3
    return 0
  fi

  if command -v python >/dev/null 2>&1; then
    command -v python
    return 0
  fi

  return 1
}

venv_python_path() {
  if [[ -x "${VENV_DIR}/bin/python" ]]; then
    printf '%s\n' "${VENV_DIR}/bin/python"
    return 0
  fi

  if [[ -x "${VENV_DIR}/Scripts/python.exe" ]]; then
    printf '%s\n' "${VENV_DIR}/Scripts/python.exe"
    return 0
  fi

  if [[ -x "${VENV_DIR}/Scripts/python" ]]; then
    printf '%s\n' "${VENV_DIR}/Scripts/python"
    return 0
  fi

  return 1
}

ensure_env_file() {
  if [[ "${EXTERNAL_ENV}" == "true" ]]; then
    [[ -f "${ENV_FILE}" ]] || die "Configured environment file is missing."
    log "Using existing external configuration without modifying it."
    return 0
  fi
  if [[ -f "${ENV_FILE}" ]]; then
    sync_env_file
    return 0
  fi

  if [[ ! -f "${ENV_EXAMPLE}" ]]; then
    die "Could not find ${ENV_EXAMPLE}"
  fi

  cp "${ENV_EXAMPLE}" "${ENV_FILE}"
  log "Created ${ENV_FILE} from .env.example"
  log "Update the Snowflake values in ${ENV_FILE} before using authenticated endpoints."
}

sync_env_file() {
  [[ -f "${ENV_EXAMPLE}" ]] || die "Could not find ${ENV_EXAMPLE}"
  [[ -f "${ENV_FILE}" ]] || return 0

  local additions=()
  while IFS= read -r line || [[ -n "${line}" ]]; do
    [[ "${line}" =~ ^[A-Z0-9_]+= ]] || continue
    local key="${line%%=*}"
    if ! grep -Eq "^${key}=" "${ENV_FILE}"; then
      additions+=("${line}")
    fi
  done < "${ENV_EXAMPLE}"

  if (( ${#additions[@]} == 0 )); then
    return 0
  fi

  {
    printf '\n# Added from .env.example by start_sttm_backend_local.sh\n'
    printf '%s\n' "${additions[@]}"
  } >> "${ENV_FILE}"

  log "Updated ${ENV_FILE} with missing keys from .env.example"
}

env_value() {
  local key="$1"
  # Match load_dotenv(override=False) and uvicorn's process-first precedence.
  if [[ -v "${key}" ]]; then
    printf '%s\n' "${!key}"
    return 0
  fi
  [[ -f "${ENV_FILE}" ]] || return 0

  local line
  line="$(grep -E "^${key}=" "${ENV_FILE}" | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%$'\r'}"
  printf '%s\n' "${line}"
}

to_lower() {
  printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

validate_local_auth_config() {
  local auth_mode
  local local_dev_auth_enabled
  local snowflake_authenticator
  local snowflake_account
  local snowflake_user
  local snowflake_password
  local snowflake_warehouse
  local oauth_client_id
  local oauth_client_secret
  local oauth_authorize_url
  local oauth_token_url
  local oauth_redirect_uri
  local auth_session_secret
  local auth_session_encryption_key

  auth_mode="$(env_value AUTH_MODE)"
  local_dev_auth_enabled="$(env_value LOCAL_DEV_AUTH_ENABLED)"
  snowflake_authenticator="$(env_value SNOWFLAKE_AUTHENTICATOR)"
  snowflake_account="$(env_value SNOWFLAKE_ACCOUNT)"
  snowflake_user="$(env_value SNOWFLAKE_USER)"
  snowflake_password="$(env_value SNOWFLAKE_PASSWORD)"
  snowflake_warehouse="$(env_value SNOWFLAKE_WAREHOUSE)"
  oauth_client_id="$(env_value SNOWFLAKE_OAUTH_CLIENT_ID)"
  oauth_client_secret="$(env_value SNOWFLAKE_OAUTH_CLIENT_SECRET)"
  oauth_authorize_url="$(env_value SNOWFLAKE_OAUTH_AUTHORIZE_URL)"
  oauth_token_url="$(env_value SNOWFLAKE_OAUTH_TOKEN_URL)"
  oauth_redirect_uri="$(env_value SNOWFLAKE_OAUTH_REDIRECT_URI)"
  auth_session_secret="$(env_value AUTH_SESSION_SECRET)"
  auth_session_encryption_key="$(env_value AUTH_SESSION_ENCRYPTION_KEY)"

  if [[ "$(to_lower "${auth_mode}")" == "custom_oauth" ]]; then
    local oauth_missing=()
    [[ -n "${oauth_client_id}" ]] || oauth_missing+=("SNOWFLAKE_OAUTH_CLIENT_ID")
    [[ -n "${oauth_client_secret}" ]] || oauth_missing+=("SNOWFLAKE_OAUTH_CLIENT_SECRET")
    [[ -n "${oauth_authorize_url}" ]] || oauth_missing+=("SNOWFLAKE_OAUTH_AUTHORIZE_URL")
    [[ -n "${oauth_token_url}" ]] || oauth_missing+=("SNOWFLAKE_OAUTH_TOKEN_URL")
    [[ -n "${oauth_redirect_uri}" ]] || oauth_missing+=("SNOWFLAKE_OAUTH_REDIRECT_URI")
    [[ -n "${auth_session_secret}" ]] || oauth_missing+=("AUTH_SESSION_SECRET")
    [[ -n "${auth_session_encryption_key}" ]] || oauth_missing+=("AUTH_SESSION_ENCRYPTION_KEY")

    if (( ${#oauth_missing[@]} > 0 )); then
      die "Missing required OAuth settings in ${ENV_FILE}: ${oauth_missing[*]}"
    fi

    return 0
  fi

  if [[ "$(to_lower "${local_dev_auth_enabled}")" != "true" ]]; then
    die "LOCAL_DEV_AUTH_ENABLED is not set to true in ${ENV_FILE}. Local STTM auth will fail without Snowflake ingress headers."
  fi

  local missing=()
  [[ -n "${snowflake_account}" ]] || missing+=("SNOWFLAKE_ACCOUNT")
  [[ -n "${snowflake_user}" ]] || missing+=("SNOWFLAKE_USER")
  [[ -n "${snowflake_warehouse}" ]] || missing+=("SNOWFLAKE_WAREHOUSE")

  if [[ "$(to_lower "${snowflake_authenticator}")" != "externalbrowser" ]]; then
    [[ -n "${snowflake_password}" ]] || missing+=("SNOWFLAKE_PASSWORD")
  fi

  if (( ${#missing[@]} > 0 )); then
    die "Missing required local Snowflake settings in ${ENV_FILE}: ${missing[*]}"
  fi
}

validate_safe_local_target() {
  [[ "${SAFE_LOCAL_STARTUP}" == "true" ]] || return 0
  local venv_python
  venv_python="$(venv_python_path)" || die "Prepare the isolated backend virtual environment first."
  "${venv_python}" - "${ENV_FILE}" <<'PY'
import os
import sys
from dotenv import dotenv_values
# Match dotenv's process-environment precedence without displaying credentials.
values = {**dotenv_values(sys.argv[1]), **os.environ}
expected = {
    "SNOWFLAKE_ACCOUNT": "MHSUEJT-GD01711",
    "SNOWFLAKE_DATABASE": "FFP_HDP_DLAB_DB_DEV",
    "SNOWFLAKE_SCHEMA": "SCH_STTM_METADATA",
}
if any(str(values.get(key, "")).upper() != value for key, value in expected.items()):
    sys.exit("Safe local startup refused: effective Snowflake target is not the approved DEV account/database/schema.")
if os.environ.get("SAFE_LOCAL_PAT_MODE") == "true":
    if any(not str(values.get(key) or "").strip() for key in
           ("SNOWFLAKE_USER", "SNOWFLAKE_ROLE", "SNOWFLAKE_PASSWORD")):
        sys.exit("PAT mode requires nonempty SNOWFLAKE_USER, SNOWFLAKE_ROLE and SNOWFLAKE_PASSWORD; no SSO fallback.")
PY
}

ensure_venv() {
  local bootstrap_python
  bootstrap_python="$(find_python)" || die "Python 3 is required but was not found."

  if venv_python_path >/dev/null 2>&1; then
    return 0
  fi

  log "Creating virtual environment at ${VENV_DIR}"
  "${bootstrap_python}" -m venv "${VENV_DIR}"
}

deps_installed() {
  local venv_python
  venv_python="$(venv_python_path)" || return 1

  "${venv_python}" - <<'PY' >/dev/null 2>&1
import fastapi  # noqa: F401
import uvicorn  # noqa: F401
import httpx  # noqa: F401
import pydantic  # noqa: F401
import pydantic_settings  # noqa: F401
import swagger_ui_bundle  # noqa: F401
import snowflake.connector  # noqa: F401
import snowflake.snowpark  # noqa: F401
PY
}

install_deps() {
  local venv_python
  venv_python="$(venv_python_path)" || die "Virtual environment Python was not found."

  if deps_installed; then
    log "Backend dependencies already available in ${VENV_DIR}"
    return 0
  fi

  [[ "${SAFE_LOCAL_STARTUP}" != "true" ]] || die "Prepare locked backend dependencies before safe startup."
  log "Installing backend dependencies"
  "${venv_python}" -m pip install --upgrade pip
  "${venv_python}" -m pip install -e "${SERVICE_DIR}"
}

start_backend() {
  local venv_python
  venv_python="$(venv_python_path)" || die "Virtual environment Python was not found."

  local reload_args=()
  if [[ "${RELOAD}" == "true" ]]; then
    reload_args+=(--reload)
  fi

  log "Starting STTM backend on http://127.0.0.1:${PORT}"
  log "Health check: http://127.0.0.1:${PORT}/health"
  log "Docs: http://127.0.0.1:${PORT}/docs"
  log "Local note: Snowflake ingress auth headers are not present on localhost."
  if [[ -n "${SAFE_LOCAL_SHARED_DEV_ACK}" ]]; then
    if [[ "${SAFE_LOCAL_PAT_MODE}" == "true" ]]; then
      log "Local auth mode: explicit Snowflake PAT as the configured real user; metadata bypass disabled; no SSO fallback."
    else
      log "Local auth mode: interactive Snowflake externalbrowser SSO as the configured real user; metadata bypass disabled."
    fi
  elif [[ "$(to_lower "$(env_value AUTH_MODE)")" == "custom_oauth" ]]; then
    log "Local auth mode: custom Snowflake OAuth."
    log "Use the frontend login button to start the OAuth flow."
  else
    log "Default mode still expects deployed SPCS ingress and caller context."
    log "For local frontend/API testing, set LOCAL_DEV_AUTH_ENABLED=true in ${ENV_FILE}"
    log "and provide either SNOWFLAKE_USER / SNOWFLAKE_PASSWORD"
    log "or SNOWFLAKE_USER with SNOWFLAKE_AUTHENTICATOR=externalbrowser"
    log "so the backend can connect as that developer's Snowflake identity."
  fi

  cd "${SERVICE_DIR}"
  # The Deep API only queues runs; its durable worker must also be present.
  # Load the same existing environment without copying or changing it.
  if [[ "${SAFE_LOCAL_STARTUP}" == "true" && -z "${SAFE_LOCAL_SHARED_DEV_ACK}" ]]; then
    log "Deep submissions and worker disabled: shared DEV queue is not isolated."
  else
    APP_ENV="${APP_ENV:-local}" "${venv_python}" -c 'import os,runpy,sys; from dotenv import load_dotenv; load_dotenv(sys.argv[1],override=False); runpy.run_module("app.agent_worker_main",run_name="__main__")' "${ENV_FILE}" &
    local deep_worker_pid=$!
    # Capture the numeric PID now; function locals are gone when EXIT runs.
    trap "kill ${deep_worker_pid} 2>/dev/null || true" EXIT
  fi
  if (( ${#reload_args[@]} > 0 )); then
    APP_ENV="${APP_ENV:-local}" \
    APP_NAME="${APP_NAME:-BBI AI Migration Workbench API}" \
    APP_VERSION="${APP_VERSION:-local}" \
    PORT="${PORT}" \
    "${venv_python}" -m uvicorn app.main:app --env-file "${ENV_FILE}" --host "${HOST}" --port "${PORT}" "${reload_args[@]}"
  else
    APP_ENV="${APP_ENV:-local}" \
    APP_NAME="${APP_NAME:-BBI AI Migration Workbench API}" \
    APP_VERSION="${APP_VERSION:-local}" \
    PORT="${PORT}" \
    "${venv_python}" -m uvicorn app.main:app --env-file "${ENV_FILE}" --host "${HOST}" --port "${PORT}"
  fi
}

main() {
  ensure_env_file
  validate_safe_local_target
  validate_local_auth_config
  if [[ -n "${SAFE_LOCAL_SHARED_DEV_ACK}" ]]; then
    log "Shared DEV Deep enabled by operator acknowledgement of successful matching-code deployment and shared-queue risk."
    if [[ "${SAFE_LOCAL_PAT_MODE}" == "true" ]]; then
      log "Explicit PAT mode; no SSO fallback; metadata authorization stays enabled. Use only authorized new drafts."
    else
      log "Interactive browser SSO required; metadata authorization stays enabled. Use only authorized new drafts."
    fi
    log "Local worker prefix: local-dev. Remote workers may claim runs; report actual execution worker evidence, never infer locality from localhost."
  fi
  if [[ "${STTM_PREFLIGHT_ONLY:-false}" == "true" ]]; then
    return 0
  fi
  ensure_venv
  install_deps
  start_backend
}

main "$@"
