FROM node:22-bookworm-slim AS frontend
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 RELAY_STATIC_DIR=/app/static
WORKDIR /app
COPY backend/requirements.txt backend/constraints.txt ./
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 relay
COPY backend/relay ./relay
COPY backend/migrations ./migrations
COPY backend/alembic.ini ./alembic.ini
COPY --from=frontend /ui/dist ./static
USER relay
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "relay.api:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]

