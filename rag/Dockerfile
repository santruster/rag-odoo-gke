# rag-api and its jobs (ingest, build_index, train) share this image:
# the Deployment runs uvicorn, the Jobs override the command.
FROM python:3.12-slim

# curl: the ingest job downloads with it (python-requests got read timeouts from odoo.com).
RUN apt-get update \
 && apt-get install -y --no-install-recommends curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY rag_service ./rag_service

# Non-root user. /artifacts is the local (Compose) artifact store; in GKE it is gs://.
RUN useradd --uid 10001 --create-home app && mkdir -p /artifacts && chown app:app /artifacts
USER 10001

ENV PYTHONUNBUFFERED=1 PORT=8080 ARTIFACTS_URI=file:///artifacts
EXPOSE 8080

# Liveness only: /healthz needs an active version and Ollama, which a bare `docker run` does not have.
HEALTHCHECK --interval=5s --timeout=3s --start-period=10s --retries=10 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen('http://localhost:%s/livez' % os.environ.get('PORT', '8080'), timeout=2)"]

CMD ["sh", "-c", "exec uvicorn rag_service.api:app --host 0.0.0.0 --port ${PORT} --timeout-keep-alive 75"]
