# One image for the API, the worker and the one-shot migrate step. The API also serves the React app.
FROM node:22-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web ./
RUN npm run build

FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 CLERK_WEB_DIR=/app/web
WORKDIR /app
COPY pyproject.toml README.md ./
COPY clerk ./clerk
RUN pip install --no-cache-dir . && useradd --create-home app && mkdir -p /app/data && chown app /app/data
COPY --from=web /web/dist ./web
USER app
EXPOSE 8000
# A host may choose the port (PORT); docker-compose uses 8000.
CMD ["sh", "-c", "exec uvicorn clerk.api:app --host 0.0.0.0 --port ${PORT:-8000}"]
