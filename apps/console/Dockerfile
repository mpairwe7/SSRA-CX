# syntax=docker/dockerfile:1.29.0@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
# Hardened Node 24 Alpine Container for SSRA Assist Staff Console (CIS Docker Benchmark v1.7)
FROM node:24.23.0-alpine3.24@sha256:da569d43a16b0fb87cfd57abdbf55e8bf7175a19683ebca4328bbddb68061a4c AS runtime

LABEL org.opencontainers.image.title="ssra-console" \
      org.opencontainers.image.vendor="South Sudan Revenue Authority (SSRA)" \
      org.opencontainers.image.source="https://github.com/mpairwe7/SSRA-CX"

ARG INTERNAL_API_URL=http://ssra-api:8000

ENV NODE_ENV=production \
    HOSTNAME="0.0.0.0" \
    PORT=3001 \
    INTERNAL_API_URL=$INTERNAL_API_URL

RUN addgroup -g 10001 -S ssra && \
    adduser -u 10001 -S ssra -G ssra && \
    mkdir -p /var/run/ssra-revocations && \
    chown 10001:10001 /var/run/ssra-revocations && \
    chmod 0700 /var/run/ssra-revocations

WORKDIR /app
COPY --chown=10001:10001 package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY --chown=10001:10001 packages ./packages
COPY --chown=10001:10001 apps/console ./apps/console
COPY --chown=10001:10001 evals/reports/latest-eval-report.json ./evals/reports/latest-eval-report.json
COPY --chown=10001:10001 evals/rubrics/launch-gates.yaml ./evals/rubrics/launch-gates.yaml

USER 10001:10001
EXPOSE 3001
HEALTHCHECK --interval=15s --timeout=5s --start-period=5s --retries=3 \
  CMD ["node", "-e", "fetch('http://127.0.0.1:3001/healthz').then(r => process.exit(r.ok ? 0 : 1)).catch(() => process.exit(1))"]
CMD ["node", "apps/console/server.js"]
