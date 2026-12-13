FROM ghcr.io/astral-sh/uv:0.9.28 AS uv
FROM python:3.12-slim
COPY --from=uv /uv /usr/local/bin/uv
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 UV_COMPILE_BYTECODE=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev
COPY agent/ ./agent/
ENV PATH="/app/.venv/bin:$PATH"
CMD ["python", "-m", "uvicorn", "agent.web:app", "--host", "0.0.0.0", "--port", "8787"]
