# Slim API image: no torch or embedding model (questions are embedded in the browser).
# Runs as a non-root user, applies migrations on start (Render's free plan has no pre-deploy
# step), and listens on $PORT (Render sets it; 8000 locally).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PORT=8000

WORKDIR /app
COPY pyproject.toml ./
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./
RUN pip install . \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
    && chown -R root:root /app && chmod -R a-w /app

USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ[\"PORT\"]}/api/v1/health', timeout=4)"

# One worker: the free instance has 512 MB. Client IPs come from X-Forwarded-For via
# TRUSTED_PROXY_HOPS in the app, so uvicorn's own proxy-header handling is not used.
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn app.api.main:app --host 0.0.0.0 --port \"$PORT\" --workers 1 --no-server-header --no-proxy-headers --timeout-keep-alive 5"]
