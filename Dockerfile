# Stage 1: Build React + Vite SPA
FROM node:22-alpine AS frontend-builder
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci || npm install
COPY frontend/ ./
RUN npm run build

# Stage 2: Lean Python 3.12 + uv production runtime
FROM python:3.12-slim AS runtime
WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

COPY pyproject.toml uv.lock README.md alembic.ini ./
COPY alembic/ ./alembic/
COPY src/ ./src/
COPY --from=frontend-builder /app/frontend/dist ./frontend/dist

RUN uv sync --frozen --no-dev

ENV APP_ENV=production
ENV APP_HOST=0.0.0.0
ENV APP_PORT=8000
EXPOSE 8000

CMD ["sh", "-c", "uv run alembic upgrade head && uv run uvicorn cryptoagent.main:app --host 0.0.0.0 --port 8000"]
