FROM python:3.12-slim

ARG EXTRAS="stealth"
WORKDIR /app

COPY pyproject.toml ./
COPY job_agent ./job_agent

RUN pip install --no-cache-dir --upgrade pip \
    && if [ -n "$EXTRAS" ]; then pip install --no-cache-dir ".[${EXTRAS}]"; else pip install --no-cache-dir .; fi

RUN mkdir -p /app/data

ENV PYTHONUNBUFFERED=1 \
    PORT=8000 \
    AGENT_FETCH_BACKEND=curl_cffi

EXPOSE 8000

CMD ["sh", "-c", "uvicorn job_agent.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8000}"]
