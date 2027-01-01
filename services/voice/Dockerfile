# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Multi-Stage Python 3.14 Container for SSRA Assist Voice Pipeline (CIS Docker Benchmark v1.7)
FROM python:3.14.11-slim-trixie@sha256:6d1ef73b35eb9aa9e2e268517bc82e2e8ec7a74dbac397b46c70b020331084d0 AS runtime

LABEL org.opencontainers.image.title="ssra-voice" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1 \
    PORT=8004 \
    PYTHONPATH="/app/libs/ssra_core/src:/app/libs/ssra_security/src:/app/libs/ssra_rules/src:/app/services/voice/src"

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home ssra && \
    pip install --disable-pip-version-check "pydantic==2.14.4" "pydantic-settings==2.16.4" "pyyaml==6.0.4" "structlog==26.1.0" "stamina==26.2.0" "tenacity==9.2.1" "cryptography==50.0.2"

WORKDIR /app
COPY --chown=10001:10001 pyproject.toml uv.lock ./
COPY --chown=10001:10001 ai ./ai
COPY --chown=10001:10001 libs ./libs
COPY --chown=10001:10001 services/voice ./services/voice

USER 10001:10001
EXPOSE 8004
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python3", "-m", "ssra_voice"]
CMD ["python3", "-m", "ssra_voice"]
