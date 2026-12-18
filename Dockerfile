FROM python:3.12-slim AS base

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# System deps:
#   - build-essential + libpq-dev for psycopg compile (we install psycopg[binary] anyway, but headers help if upgrading)
#   - ffmpeg in case any audio path needs decoding (kept lean; remove if not needed)
#   - curl for the HEALTHCHECK below
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        ffmpeg \
        curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
COPY call_service/requirements.txt call_service/requirements.txt
# One image, two entrypoints: the API (default CMD) and the call service.
RUN pip install --no-cache-dir -r call_service/requirements.txt

# Non-root user
RUN useradd --create-home --shell /bin/bash app
COPY --chown=app:app . .
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD curl -fsS http://localhost:8000/healthz || exit 1

# Call service (always-on host): override with  CMD ["python", "-m", "call_service.server"]  and PORT.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "2"]
