# Agora app — FastAPI + uvicorn, built with uv.
# Build context is the repo root (see docker-compose.yml `build.context: .`).
FROM python:3.13-slim

# Bring in the uv binary from its official image.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# Install dependencies first for layer caching (needs pyproject + lockfile).
# --no-install-project: we run the app from source, not as an installed package.
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

# Application code.
COPY app ./app

ENV PATH="/app/.venv/bin:$PATH"
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
