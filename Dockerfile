FROM node:24-bookworm-slim AS frontend
WORKDIR /build
COPY frontend/lab2/package*.json ./
RUN npm ci
COPY frontend/lab2/ ./
RUN npm run build

FROM ghcr.io/astral-sh/uv:0.8.13 AS uv

FROM python:3.13-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    WORKBENCH_AUTH_MODE=google
COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --only-group workbench --no-install-project --no-cache
COPY backend/__init__.py ./backend/
COPY backend/app ./backend/app
COPY configs/models.yaml configs/settings.example.yaml ./configs/
COPY gee_rag_data/gee_datasets_catalog.txt ./gee_rag_data/
COPY --from=frontend /build/dist ./frontend/lab2/dist
RUN install -d -o 10001 -g 10001 /app/data
USER 10001:10001
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port \"${PORT:-8080}\""]
