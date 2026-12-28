FROM node:24-bookworm-slim AS pi
WORKDIR /pi
COPY durable/package*.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /usr/local/bin/uv
COPY --from=pi /usr/local/bin/node /usr/local/bin/node

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TEAMS_DATA=/app/data \
    PORT=8000

# git：簡報工作區的版本控制；curl：建置時下載 Reveal.js
RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates libstdc++6 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -r appuser \
 && useradd -r -g appuser -d /app appuser

WORKDIR /app

COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --locked --no-dev --no-cache --no-python-downloads --no-install-project
ENV PATH="/app/.venv/bin:$PATH"

COPY src/ ./src/
RUN uv sync --locked --no-dev --no-cache --no-python-downloads --no-editable
COPY --from=pi /pi/node_modules ./durable/node_modules
COPY durable/run.mjs ./durable/

# 建置時安裝 Reveal.js 5.2.1（install_reveal.py 會驗證 SHA-256 後萃取至 $TEAMS_DATA/reveal）
RUN curl -fsSL -o /tmp/reveal.js.tgz https://registry.npmjs.org/reveal.js/-/reveal.js-5.2.1.tgz \
 && python -m revealjs_teams.install_reveal /tmp/reveal.js.tgz \
 && rm /tmp/reveal.js.tgz

RUN mkdir -p /app/data && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4)"

CMD ["sh", "-c", "exec python -m uvicorn revealjs_teams.app:app --host 0.0.0.0 --port ${PORT:-8000}"]
