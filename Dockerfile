FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    JOBPILOT_HOME=/app

WORKDIR /app

# This network drops IPv6. apt and PyPI then sit on a dead route and retry the same file.
RUN printf '\nprecedence ::ffff:0:0/96 100\n' >> /etc/gai.conf \
    && printf 'Acquire::ForceIPv4 "true";\nAcquire::Retries "5";\nAcquire::http::Timeout "30";\n' > /etc/apt/apt.conf.d/80-ipv4 \
    && apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates git \
    # Patchright/Chromium deps
    libnss3 libnspr4 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 \
    libxkbcommon0 libxcomposite1 libxdamage1 libxfixes3 libxrandr2 \
    libgbm1 libasound2 libpango-1.0-0 libcairo2 libx11-6 libx11-xcb1 \
    libxcb1 libxext6 libxshmfence1 fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Slow links time out at uv's 30s default while extracting wheels (uvicorn, tokenizers).
ENV UV_HTTP_TIMEOUT=600 \
    UV_HTTP_RETRIES=10 \
    UV_CONCURRENT_DOWNLOADS=2 \
    PLAYWRIGHT_DOWNLOAD_CONNECTION_TIMEOUT=600000

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN --mount=type=cache,target=/root/.cache/uv \
    echo "uv timeout=${UV_HTTP_TIMEOUT}s" \
    && i=0; until uv sync --frozen --no-dev; do \
      i=$((i+1)); \
      if [ "$i" -ge 4 ]; then exit 1; fi; \
      echo "uv sync failed (attempt $i), retrying..."; \
      sleep 20; \
    done \
    && uv run patchright install chromium \
    && mkdir -p /app/data/screenshots /app/data/browser_profile

COPY config ./config
COPY scripts ./scripts

COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 8080

ENTRYPOINT ["/entrypoint.sh"]
CMD ["dashboard"]
