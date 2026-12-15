# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Multi-Stage Container for SSRA Assist Unified Space Runtime (CIS Docker Benchmark v1.7)
# CPU image for the Hugging Face Space (ADR-0031). Alongside the API, runtime and web BFF it runs the
# default text model, Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit, on CPU via `transformers serve` on
# 127.0.0.1:8002 (bitsandbytes 0.50 ships native CPU NF4 kernels). The pinned weights are embedded
# at build time so a Space restart does not re-download 7.9 GB. Set the Space variable
# SSRA_SUNFLOWER_ENABLED=0 to skip starting the model (it needs ~10 GB of the Space's 16 GB RAM).
ARG SUNFLOWER_REPO=Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit
ARG SUNFLOWER_REVISION=37246b26caf4e8ed8f883fbff1e51dbf00815104
# Primary speech-to-text (ADR-0033): Sunbird faster-whisper (CTranslate2), CPU int8, 4 threads.
# The repo is gated: the HF_TOKEN build secret must belong to an account that accepted its terms.
ARG ASR_REPO=Sunbird/faster-whisper-51-african-languages
ARG ASR_REVISION=fcb165d5fa98b771e745ffcb0b8c886771038da9

FROM node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143 AS node_runtime
RUN mkdir -p /opt/node-libs && cp -a /usr/lib/*/libstdc++.so.6* /opt/node-libs/

# Hash-locked model-server virtualenv, isolated from the application's own Python packages.
FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS llm_deps
COPY services/llm-sunflower/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/llm-venv && \
    /opt/llm-venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps -r /tmp/requirements.txt
# CPU-only image: the bitsandbytes wheel ships GPU builds of its kernels (CUDA 11.8-13.2, ROCm,
# Intel XPU; about 170 MB). Keep only libbitsandbytes_cpu.so, then fail on any GPU library left.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    find /opt/llm-venv -path '*/site-packages/bitsandbytes/libbitsandbytes_*.so' \
      ! -name 'libbitsandbytes_cpu.so' -delete && \
    test -s "$(find /opt/llm-venv -path '*/site-packages/bitsandbytes/libbitsandbytes_cpu.so')" && \
    sh /tmp/assert-cpu-only.sh /opt/llm-venv && \
    /opt/llm-venv/bin/python -c "import torch, bitsandbytes; assert not torch.cuda.is_available(); print('bitsandbytes', bitsandbytes.__version__, 'on torch', torch.__version__)"

# Pinned Sunflower weights (public repo; an optional HF_TOKEN build secret only lifts rate limits).
# huggingface-hub 2.x keeps Xet-backed files in a shared blob store outside the repo folder and
# links to it, so the stages below turn that store off, copy blobs as real files (cp -L), and fail
# the build on any broken link or missing weights.
FROM llm_deps AS llm_model
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
RUN --mount=type=secret,id=HF_TOKEN,required=false \
    --mount=type=cache,target=/root/.cache/huggingface,sharing=locked \
    set -eu; \
    export HF_HUB_DISABLE_SHARED_BLOBS=1; \
    if [ -s /run/secrets/HF_TOKEN ]; then HF_TOKEN="$(cat /run/secrets/HF_TOKEN)"; export HF_TOKEN; fi; \
    repo_dir="models--$(echo "${SUNFLOWER_REPO}" | sed 's#/#--#g')"; \
    /opt/llm-venv/bin/hf download "${SUNFLOWER_REPO}" --revision "${SUNFLOWER_REVISION}" \
      --cache-dir /root/.cache/huggingface/hub --exclude ".gitattributes"; \
    src="/root/.cache/huggingface/hub/${repo_dir}"; dst="/opt/models/hub/${repo_dir}"; \
    mkdir -p "${dst}"; \
    for d in refs snapshots; do if [ -e "${src}/${d}" ]; then cp -a "${src}/${d}" "${dst}/"; fi; done; \
    cp -aL "${src}/blobs" "${dst}/"; \
    if [ -n "$(find "${dst}" -xtype l)" ]; then \
      echo "ERROR: broken links in ${dst}:" >&2; find "${dst}" -xtype l >&2; exit 1; \
    fi; \
    test -s "${dst}/snapshots/${SUNFLOWER_REVISION}/config.json"; \
    test -n "$(find -L "${dst}/snapshots/${SUNFLOWER_REVISION}" -name '*.safetensors' -size +1M)"
# `transformers serve` loads the model's processor before its weights, and Qwen3.5 ships a multimodal
# processor (tokenizer, image and video) even for text-only chat. Load it here, offline, so a missing
# dependency fails the build instead of killing the model server when it starts (issue #211).
RUN HF_HUB_OFFLINE=1 HF_HUB_CACHE=/opt/models/hub /opt/llm-venv/bin/python -c "import os; from transformers import AutoProcessor; \
p = AutoProcessor.from_pretrained(os.environ['SUNFLOWER_REPO'], revision=os.environ['SUNFLOWER_REVISION']); \
print('Sunflower processor loads:', type(p).__name__, {a: type(getattr(p, a, None)).__name__ for a in ('tokenizer', 'image_processor', 'video_processor')})"

# Hash-locked CPU ASR virtualenv (faster-whisper + CTranslate2; no torch/CUDA), isolated like the LLM.
FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS asr_deps
COPY services/asr-whisper/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/asr-venv && \
    /opt/asr-venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps -r /tmp/requirements.txt
# CTranslate2 bundles no CUDA libraries (it would dlopen libcublas only on a GPU host); keep it that way.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/asr-venv

# Pinned ASR weights (gated repo). Without a token (pull-request builds) the image is built without
# them and the runtime falls back to the next ASR tier; with a token the download must succeed.
# ASR_REQUIRE_WEIGHTS=1 (set by docker-publish on pushes) makes a missing token fail the build, and
# because the RUN step references it, a weightless cache layer from a 0-build is never reused.
FROM asr_deps AS asr_model
ARG ASR_REPO
ARG ASR_REVISION
ARG ASR_REQUIRE_WEIGHTS=0
RUN --mount=type=secret,id=HF_TOKEN,required=false \
    --mount=type=cache,target=/root/.cache/huggingface,sharing=locked \
    set -eu; \
    mkdir -p /opt/models/hub; \
    if [ ! -s /run/secrets/HF_TOKEN ]; then \
      if [ "${ASR_REQUIRE_WEIGHTS}" = "1" ]; then \
        echo "ERROR: ASR_REQUIRE_WEIGHTS=1 but no HF_TOKEN build secret for gated ${ASR_REPO}" >&2; \
        exit 1; \
      fi; \
      echo "WARNING: no HF_TOKEN build secret; ${ASR_REPO} is gated and is NOT embedded" >&2; \
      exit 0; \
    fi; \
    HF_TOKEN="$(cat /run/secrets/HF_TOKEN)"; export HF_TOKEN; \
    export HF_HUB_DISABLE_SHARED_BLOBS=1; \
    repo_dir="models--$(echo "${ASR_REPO}" | sed 's#/#--#g')"; \
    /opt/asr-venv/bin/hf download "${ASR_REPO}" --revision "${ASR_REVISION}" \
      --cache-dir /root/.cache/huggingface/hub; \
    src="/root/.cache/huggingface/hub/${repo_dir}"; dst="/opt/models/hub/${repo_dir}"; \
    mkdir -p "${dst}"; \
    for d in refs snapshots; do if [ -e "${src}/${d}" ]; then cp -a "${src}/${d}" "${dst}/"; fi; done; \
    cp -aL "${src}/blobs" "${dst}/"; \
    if [ -n "$(find "${dst}" -xtype l)" ]; then \
      echo "ERROR: broken links in ${dst}:" >&2; find "${dst}" -xtype l >&2; exit 1; \
    fi; \
    test -s "${dst}/snapshots/${ASR_REVISION}/model.bin"

FROM python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS runtime
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
ARG ASR_REPO
ARG ASR_REVISION

LABEL org.opencontainers.image.title="ssra-cx-space" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

COPY --from=node_runtime /usr/local/bin/node /usr/local/bin/node
COPY --from=node_runtime /opt/node-libs/ /usr/local/lib/
# Weights first (rarely change), then the model-server venv, so app edits reuse both layers.
COPY --link --from=llm_model --chown=10001:10001 /opt/models/hub /opt/models/hub
COPY --link --from=llm_deps /opt/llm-venv /opt/llm-venv
COPY --link --from=asr_model --chown=10001:10001 /opt/models/hub /opt/models/hub
COPY --link --from=asr_deps /opt/asr-venv /opt/asr-venv
COPY --chmod=0555 services/llm-sunflower/entrypoint.sh /usr/local/bin/sunflower-serve
COPY --chmod=0555 infra/space/start.sh /usr/local/bin/ssra-space-start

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
    LLM_MODEL="${SUNFLOWER_REPO}@${SUNFLOWER_REVISION}" \
    SSRA_SUNFLOWER_ENABLED=1 \
    SSRA_VLLM_SUNFLOWER_URL="http://127.0.0.1:8002/v1" \
    SUNFLOWER_MODEL="${SUNFLOWER_REPO}@${SUNFLOWER_REVISION}" \
    SUNFLOWER_PORT=8002 \
    SUNFLOWER_PRELOAD=1 \
    SSRA_LLM_GATEWAY_URL="http://127.0.0.1:8090/v1" \
    SSRA_LLM_UPSTREAM_URL="http://127.0.0.1:8002/v1" \
    SSRA_LLM_MODEL="${SUNFLOWER_REPO}@${SUNFLOWER_REVISION}" \
    SSRA_LLM_COMPOSE_MODE=off \
    SSRA_LLM_TIMEOUT_SECONDS=9 \
    SSRA_LLM_UPSTREAM_TIMEOUT_SECONDS=10 \
    SSRA_LLM_MAX_TOKENS=160 \
    SSRA_LLM_MAX_TOKENS_CAP=512 \
    SUNFLOWER_DTYPE=bfloat16 \
    SSRA_ASR_ENABLED=1 \
    SSRA_ASR_MODEL="${ASR_REPO}" \
    SSRA_ASR_REVISION="${ASR_REVISION}" \
    SSRA_ASR_DEVICE=cpu \
    SSRA_ASR_COMPUTE_TYPE=int8 \
    SSRA_ASR_CPU_THREADS=auto \
    SSRA_ASR_BEAM_SIZE=5 \
    SSRA_ASR_PORT=8003 \
    SSRA_LOCAL_ASR_URL="http://127.0.0.1:8003" \
    SSRA_LOCAL_ASR_TIMEOUT_SECONDS=8 \
    SUNFLOWER_MAX_MODEL_LEN=4096 \
    SUNFLOWER_REASONING=off \
    HF_HUB_CACHE=/opt/models/hub \
    HF_HOME=/tmp/hf_home \
    HF_HUB_DISABLE_TELEMETRY=1 \
    MALLOC_ARENA_MAX=2 \
    PYTHONPATH="/app/libs/ssra_core/src:/app/libs/ssra_security/src:/app/libs/ssra_rules/src:/app/libs/ssra_llm/src:/app/libs/ssra_mcp/src:/app/libs/ssra_adapters/src:/app/libs/ssra_testing/src:/app/mcp-servers/knowledge/src:/app/mcp-servers/tax-facts/src:/app/mcp-servers/official-channels/src:/app/mcp-servers/taxpayer/src:/app/mcp-servers/ledger/src:/app/mcp-servers/payments-info/src:/app/mcp-servers/tcc/src:/app/mcp-servers/customs/src:/app/mcp-servers/cases/src:/app/mcp-servers/appointments/src:/app/mcp-servers/notifications/src:/app/services/api/src:/app/services/agent-runtime/src:/app/services/channel-gateway/src:/app/services/voice/src:/app/services/workers/src"

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    ldconfig && \
    node --version && \
    groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home ssra && \
    pip install --disable-pip-version-check "fastapi==0.139.2" "uvicorn==0.54.0" "pydantic==2.14.0" "pydantic-settings==2.15.0" "pyyaml==6.0.2" "langgraph==1.2.14" "httpx==0.28.1" "jsonschema==4.25.1" "sqlalchemy==2.1.4" "structlog==26.1.0" "stamina==26.1.0" "tenacity==9.2.1" "orjson==3.13.0" "cryptography==50.0.2"

# The whole image is CPU-only: no CUDA/ROCm/XPU/Triton library in any virtualenv or system path.
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt /usr/local /usr/lib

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
CMD ["/usr/local/bin/ssra-space-start"]
