FROM node:22-slim AS web
WORKDIR /web
COPY web/package*.json ./
RUN npm ci --no-audit --no-fund
COPY web .
RUN npm run build -- --outDir dist

# One image for both the API and the worker; compose picks the command.
FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml ./
COPY agents agents
COPY app app
COPY --from=web /web/dist app/static
COPY evals evals
COPY mcp_server mcp_server
RUN pip install --no-cache-dir -e .
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
