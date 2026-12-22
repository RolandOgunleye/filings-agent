# One image for both the API and the worker; compose picks the command.
FROM python:3.11-slim
WORKDIR /app
COPY pyproject.toml ./
COPY agents agents
COPY app app
COPY evals evals
COPY mcp_server mcp_server
RUN pip install --no-cache-dir -e .
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
