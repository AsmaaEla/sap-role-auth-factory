# Role & Auth Factory web interface: one sandbox per visitor, invented SAP data.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.10 /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy PYTHONUNBUFFERED=1
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev --no-install-project
COPY src ./src
COPY seed ./seed
COPY factory ./factory
RUN uv sync --frozen --no-dev

RUN useradd --create-home --uid 10001 raf && chown -R raf /app
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
# Starts as root only to make the data volume writable, then runs the app as user raf.
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]

ENV RAF_HOME=/app HOST=0.0.0.0 PORT=8000 RAF_LOG_LEVEL=INFO
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request,os; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/healthz')"
CMD ["/app/.venv/bin/raf", "web"]
