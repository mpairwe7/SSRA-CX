# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# CPU-only Sunflower GGUF server. The llama.cpp runtime archive and its CPU shared libraries are
# pinned by SLSA provenance and immutable digests; only the server and required CPU libraries are
# copied into slim Python. Python is retained only for the stdlib HTTP health probe.
# There are no Torch, CUDA, cuDNN, NCCL, Triton, Transformers, bitsandbytes, or vision wheels.
#
# Targets:
#   runtime   (default) - native CPU server; the operator supplies a verified read-only model file.
#   embedded            - same runtime with the SHA-256-pinned GGUF baked into /opt/models.
#
# The model was too large for the Hugging Face Space's 1 GB storage cap, so the build uses the
# separate public model repository and immutable commit below.

ARG PYTHON_IMAGE=python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
ARG LLAMA_CPP_IMAGE=ghcr.io/ggml-org/llama.cpp:server-b12464@sha256:5b43086e3ba7ea5794d72904654f6cd41224a9b1c6ac0398f4940ee380d30f23
ARG SUNFLOWER_REPO=landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m
ARG SUNFLOWER_REVISION=d35ef9911900abbdd8890598148cc4bc8638ddc8
ARG SUNFLOWER_SHA256=ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc

# Extract only the pinned server and CPU backend libraries. No Python model dependencies are installed.
FROM ${PYTHON_IMAGE} AS llama_unpack
ADD --checksum=sha256:7dd1899af7f0ddda42920d383b7dcda7097c1e5e45fcef582b68ea66badb46de \
    https://github.com/ggml-org/llama.cpp/releases/download/b12464/llama-b12464-bin-ubuntu-x64.tar.gz \
    /tmp/llama-b12464-bin-ubuntu-x64.tar.gz
COPY services/llm-sunflower/extract-runtime.sh /tmp/extract-runtime.sh
RUN /bin/sh /tmp/extract-runtime.sh /tmp/llama-b12464-bin-ubuntu-x64.tar.gz /opt/llama-cpp

FROM ${LLAMA_CPP_IMAGE} AS llama_cpu_runtime

FROM node:24.23.0-trixie-slim@sha256:83079001d4ca6bf276035aa1c7b819b9542fc87a858a4fdc52ccc014bbf92143 AS native_libs
RUN mkdir -p /opt/native-libs && \
    cp -a /usr/lib/*/libstdc++.so.6* /opt/native-libs/ && \
    cp -a /usr/lib/*/libgcc_s.so.1* /opt/native-libs/

# This stage is skipped for the volume-mounted runtime target; embedded builds verify the file
# against its locally computed SHA-256 as BuildKit fetches the immutable Hub revision.
FROM scratch AS model
ADD --checksum=sha256:ab91ba1bdc43f24c768b1269ee48a2ca8e5942e328a7826534a0deae456143fc \
    https://huggingface.co/landwind22/ssra-assist-sunflower-qwen3.5-9b-q4-k-m/resolve/d35ef9911900abbdd8890598148cc4bc8638ddc8/Sunflower-Qwen3.5-9B-Q4_K_M.gguf \
    /Sunflower-Qwen3.5-9B-Q4_K_M.gguf

FROM ${PYTHON_IMAGE} AS base
ARG SUNFLOWER_REPO
ARG SUNFLOWER_REVISION
ARG SUNFLOWER_SHA256
ARG LLAMA_CPP_IMAGE

LABEL org.opencontainers.image.title="ssra-sunflower-llm" \
      org.opencontainers.image.description="Sunflower Q4_K_M GGUF served by pinned CPU-only llama.cpp" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX" \
      org.opencontainers.image.licenses="NOASSERTION" \
      ai.ssra.model.repo="${SUNFLOWER_REPO}" \
      ai.ssra.model.revision="${SUNFLOWER_REVISION}" \
      ai.ssra.model.sha256="${SUNFLOWER_SHA256}" \
      ai.ssra.llama.cpp.image="${LLAMA_CPP_IMAGE}"

RUN groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home --no-log-init ssra && \
    install -d -m 0750 -o 10001 -g 10001 /models /opt/llama-cpp /opt/models /tmp /opt/native-libs

COPY --from=llama_unpack /opt/llama-cpp/ /opt/llama-cpp/
COPY --from=llama_cpu_runtime /usr/lib/*/libgomp.so.1* /opt/llama-cpp/
COPY --from=native_libs /opt/native-libs/ /opt/native-libs/
COPY --chmod=0555 services/llm-sunflower/entrypoint.sh /usr/local/bin/sunflower-serve

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    LD_LIBRARY_PATH="/opt/llama-cpp:/opt/native-libs:/usr/local/lib" \
    GGML_BACKEND_PATH="/opt/llama-cpp" \
    SUNFLOWER_REPO="${SUNFLOWER_REPO}" \
    SUNFLOWER_REVISION="${SUNFLOWER_REVISION}" \
    SUNFLOWER_SHA256="${SUNFLOWER_SHA256}" \
    SUNFLOWER_MODEL="ssra-sovereign/sunflower-qwen3.5-9b" \
    SUNFLOWER_MODEL_PATH="/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf" \
    SUNFLOWER_SERVER_BIN="/opt/llama-cpp/llama-server" \
    SUNFLOWER_HOST="0.0.0.0" \
    SUNFLOWER_PORT=8001 \
    SUNFLOWER_MAX_MODEL_LEN=8192 \
    SUNFLOWER_REASONING=off

RUN LD_LIBRARY_PATH=/opt/llama-cpp:/opt/native-libs:/usr/local/lib ldd /opt/llama-cpp/llama-server > /tmp/llama-ldd.txt && \
    ! grep -q 'not found' /tmp/llama-ldd.txt
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt /usr/local /usr/lib

WORKDIR /srv
EXPOSE 8001
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=300s --retries=5 \
  CMD ["python", "-c", "import os,sys,urllib.request;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('SUNFLOWER_PORT','8001'), timeout=4).status == 200 else 1)"]
USER 10001:10001
CMD ["/usr/local/bin/sunflower-serve"]

FROM base AS embedded
COPY --link --from=model --chown=10001:10001 /Sunflower-Qwen3.5-9B-Q4_K_M.gguf /opt/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf
ENV SUNFLOWER_MODEL_PATH="/opt/models/Sunflower-Qwen3.5-9B-Q4_K_M.gguf"

FROM base AS runtime
