#!/bin/sh
# Hugging Face Space entrypoint (ADR-0031): API (:8000), agent runtime (:8001), web BFF (:7860)
# and, unless SSRA_SUNFLOWER_ENABLED=0, the CPU Sunflower bnb-4bit text model (:8002, loopback).
# The web BFF is the Space's liveness anchor: if it exits, everything stops. The model loads in the
# background and may take several minutes on CPU; its failure is logged but never stops the app.
set -u

uvicorn ssra_api.main:app --host 127.0.0.1 --port 8000 --no-access-log &
API_PID=$!
uvicorn ssra_runtime.main:app --host 127.0.0.1 --port 8001 --no-access-log &
RT_PID=$!

LLM_PID=""
case "${SSRA_SUNFLOWER_ENABLED:-1}" in
  0|false|no|off)
    echo "Sunflower TTT model disabled (SSRA_SUNFLOWER_ENABLED=${SSRA_SUNFLOWER_ENABLED})" >&2
    ;;
  *)
    # Model server uses its own virtualenv; keep it a little nicer so the web stays responsive.
    PATH="/opt/llm-venv/bin:${PATH}" PYTHONPATH="" nice -n 5 /usr/local/bin/sunflower-serve &
    LLM_PID=$!
    ;;
esac

node apps/web/server.js &
WEB_PID=$!

stop_all() {
  # shellcheck disable=SC2086 # LLM_PID may be empty and must then expand to nothing
  kill -TERM "$API_PID" "$RT_PID" "$WEB_PID" $LLM_PID 2>/dev/null || true
  # shellcheck disable=SC2086
  wait "$API_PID" "$RT_PID" "$WEB_PID" $LLM_PID 2>/dev/null || true
}
trap 'stop_all; exit 0' TERM INT

wait "$WEB_PID"
STATUS=$?
stop_all
exit "$STATUS"
