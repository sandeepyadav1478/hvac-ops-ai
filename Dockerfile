# The API (FastAPI under uvicorn) and the `chs` command line, with the sample data baked in.
FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /bin/uv
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
# Dependencies first, so code changes do not reinstall them
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY . .
RUN uv sync --locked --no-dev \
 && useradd --uid 1000 --create-home app \
 && mkdir -p /data /app/cassettes && chown app /data /app/cassettes
ENV PATH=/opt/venv/bin:$PATH CHS_RUNS_DIR=/data/runs CHS_OUT_DIR=/data/out LLM_MODE=replay
USER app
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)"
CMD ["uvicorn", "chs.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
