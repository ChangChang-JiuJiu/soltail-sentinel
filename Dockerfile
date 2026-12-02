FROM python:3.12-slim

WORKDIR /app
RUN pip install --no-cache-dir uv

COPY pyproject.toml README.md ./
COPY src ./src
COPY static ./static

RUN uv sync --no-dev

EXPOSE 8080
CMD ["uv", "run", "uvicorn", "soltail.app:app", "--host", "0.0.0.0", "--port", "8080"]
