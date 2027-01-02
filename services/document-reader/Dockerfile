# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# CPU-only reader for scanned and native documents (ADR-058). The image holds no model weights
# (OQ-018): the operator mounts a folder that `tools/fetch_document_models.py` filled, and the service
# starts only if every file has the SHA-256 that models.lock.json states.

ARG PYTHON_IMAGE=python:3.14.10-slim-trixie@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604

FROM ${PYTHON_IMAGE} AS packages
COPY services/document-reader/requirements.txt /tmp/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    python -m venv /opt/venv && \
    /opt/venv/bin/pip install --disable-pip-version-check --require-hashes --no-deps --only-binary :all: \
      -r /tmp/requirements.txt && \
    /opt/venv/bin/pip uninstall --yes pip
RUN --mount=type=bind,source=infra/docker/assert-cpu-only.sh,target=/tmp/assert-cpu-only.sh \
    sh /tmp/assert-cpu-only.sh /opt/venv

FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.title="ssra-document-reader" \
      org.opencontainers.image.description="CPU-only reader for scanned and native documents, without model weights" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX" \
      org.opencontainers.image.licenses="Apache-2.0"

RUN groupadd --gid 10001 ssra && \
    useradd --uid 10001 --gid 10001 --shell /usr/sbin/nologin --no-create-home --no-log-init ssra && \
    install -d -m 0750 -o 10001 -g 10001 /models

COPY --from=packages /opt/venv /opt/venv
COPY --chmod=0444 libs/ssra_documents/src/ssra_documents/models.lock.json /srv/models.lock.json
COPY --chmod=0444 services/document-reader/server.py services/document-reader/link.py \
     services/document-reader/open_pages.py /srv/
COPY --chmod=0444 services/document-reader/reader/__init__.py services/document-reader/reader/assemble.py \
     services/document-reader/reader/engine.py services/document-reader/reader/layout.py \
     services/document-reader/reader/lock.py services/document-reader/reader/pages.py \
     services/document-reader/reader/plain.py services/document-reader/reader/stated.py \
     services/document-reader/reader/word.py /srv/reader/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONFAULTHANDLER=1 \
    OPENBLAS_NUM_THREADS=1 \
    ORT_DISABLE_TELEMETRY=1 \
    SSRA_DOCUMENT_MODELS_DIR=/models \
    SSRA_DOCUMENT_READER_HOST=0.0.0.0 \
    SSRA_DOCUMENT_READER_PORT=8004

WORKDIR /srv
EXPOSE 8004
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=15s --timeout=5s --start-period=30s --retries=5 \
  CMD ["/opt/venv/bin/python", "/srv/link.py", "health"]
USER 10001:10001
CMD ["/opt/venv/bin/python", "/srv/server.py"]
