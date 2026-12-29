FROM python:3.12-slim

ARG EXTRAS=""
WORKDIR /app

COPY pyproject.toml ./
COPY job_agent ./job_agent

RUN pip install --no-cache-dir --upgrade pip \
    && if [ -n "$EXTRAS" ]; then pip install --no-cache-dir ".[${EXTRAS}]"; else pip install --no-cache-dir .; fi

RUN useradd -m -u 1000 user \
    && mkdir -p /app/data \
    && chown -R user:user /app

USER user

ENV PYTHONUNBUFFERED=1 \
    PORT=7860

EXPOSE 7860

CMD ["sh", "-c", "uvicorn job_agent.main:create_app --factory --host 0.0.0.0 --port ${PORT:-7860}"]
