# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Multi-Stage Container for SSRA Assist Unified Space Runtime (CIS Docker Benchmark v1.7)
# CPU image (Hugging Face Space). It names the default text model (LLM_MODEL) but does not embed it:
# bitsandbytes 4-bit inference needs CUDA, so the weights ship in services/llm-sunflower (ADR-0031).
FROM node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143 AS node_runtime
RUN mkdir -p /opt/node-libs && cp -a /usr/lib/*/libstdc++.so.6* /opt/node-libs/

FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime

LABEL org.opencontainers.image.title="ssra-cx-space" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

COPY --from=node_runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node_runtime /opt/node-libs/ /usr/local/lib/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    SSRA_RUNTIME_MODE=production \
    NODE_ENV=production \
    HOSTNAME="0.0.0.0" \
    PORT=7860 \
    INTERNAL_API_URL="http://127.0.0.1:8000" \
    INTERNAL_RUNTIME_URL="http://127.0.0.1:8001" \
    LLM_MODEL="Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit@37246b26caf4e8ed8f883fbff1e51dbf00815104" \
    PYTHONPATH="/app/libs/ssra_core/src:/app/libs/ssra_security/src:/app/libs/ssra_rules/src:/app/libs/ssra_llm/src:/app/libs/ssra_mcp/src:/app/libs/ssra_adapters/src:/app/libs/ssra_testing/src:/app/mcp-servers/knowledge/src:/app/mcp-servers/tax-facts/src:/app/mcp-servers/official-channels/src:/app/mcp-servers/taxpayer/src:/app/mcp-servers/ledger/src:/app/mcp-servers/payments-info/src:/app/mcp-servers/tcc/src:/app/mcp-servers/customs/src:/app/mcp-servers/cases/src:/app/mcp-servers/appointments/src:/app/mcp-servers/notifications/src:/app/services/api/src:/app/services/agent-runtime/src:/app/services/channel-gateway/src:/app/services/voice/src:/app/services/workers/src"

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    ldconfig && \
    node --version && \
    groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home ssra && \
    pip install --disable-pip-version-check "fastapi==0.139.2" "uvicorn==0.54.0" "pydantic==2.14.0" "pydantic-settings==2.15.0" "pyyaml==6.0.2" "langgraph==1.2.14" "httpx==0.28.1" "jsonschema==4.25.1" "sqlalchemy==2.1.4" "structlog==26.1.0" "stamina==26.1.0" "tenacity==9.2.1" "orjson==3.13.0" "cryptography==50.0.2"

WORKDIR /app
COPY --chown=10001:10001 package.json pnpm-lock.yaml pnpm-workspace.yaml pyproject.toml uv.lock ./
COPY --chown=10001:10001 ai ./ai
COPY --chown=10001:10001 knowledge ./knowledge
COPY --chown=10001:10001 libs ./libs
COPY --chown=10001:10001 mcp-servers ./mcp-servers
COPY --chown=10001:10001 services ./services
COPY --chown=10001:10001 packages ./packages
COPY --chown=10001:10001 apps/web ./apps/web
COPY --chown=10001:10001 apps/console ./apps/console

USER 10001:10001
EXPOSE 7860
HEALTHCHECK --interval=15s --timeout=5s --start-period=10s --retries=5 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:7860/healthz')"]
CMD ["sh", "-c", "uvicorn ssra_api.main:app --host 127.0.0.1 --port 8000 --no-access-log & API_PID=$!; uvicorn ssra_runtime.main:app --host 127.0.0.1 --port 8001 --no-access-log & RT_PID=$!; node apps/web/server.js & WEB_PID=$!; trap 'kill -TERM $API_PID $RT_PID $WEB_PID 2>/dev/null || true; wait $API_PID $RT_PID $WEB_PID 2>/dev/null || true; exit 0' TERM INT; wait $WEB_PID; STATUS=$?; kill -TERM $API_PID $RT_PID 2>/dev/null || true; wait $API_PID $RT_PID 2>/dev/null || true; exit $STATUS"]
