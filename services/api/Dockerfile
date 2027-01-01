# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Multi-Stage Python 3.14 Container for SSRA Assist Core API (CIS Docker Benchmark v1.7)
FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime

LABEL org.opencontainers.image.title="ssra-api" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    PORT=8000 \
    PYTHONPATH="/app/libs/ssra_core/src:/app/libs/ssra_documents/src:/app/libs/ssra_security/src:/app/libs/ssra_rules/src:/app/libs/ssra_llm/src:/app/libs/ssra_mcp/src:/app/libs/ssra_adapters/src:/app/libs/ssra_testing/src:/app/services/api/src"

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home ssra && \
    pip install --disable-pip-version-check "fastapi==0.168.0" "uvicorn==0.56.0" "pydantic==2.14.4" "pydantic-settings==2.16.4" "pyyaml==6.0.4" "httpx==0.29.0" "jsonschema==4.26.0" "sqlalchemy==2.1.10" "structlog==26.1.0" "stamina==26.2.0" "tenacity==9.2.1" "cryptography==50.0.2"

WORKDIR /app
COPY --chown=10001:10001 pyproject.toml uv.lock ./
COPY --chown=10001:10001 ai ./ai
COPY --chown=10001:10001 knowledge ./knowledge
COPY --chown=10001:10001 libs ./libs
COPY --chown=10001:10001 services/api ./services/api

USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=5s --start-period=5s --retries=5 \
  CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz')"]
CMD ["uvicorn", "ssra_api.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
