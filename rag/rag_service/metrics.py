"""Prometheus metrics of rag-api (one module so they are registered exactly once)."""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram

ASK_REQUESTS = Counter("ask_requests_total", "POST /ask requests", ["version", "status"])
ASK_LATENCY = Histogram(
    "ask_latency_seconds", "End-to-end latency of POST /ask", ["version"],
    buckets=(0.1, 0.5, 1, 2, 5, 10, 20, 30, 45, 60, 90, 120, 180, 240, 300),
)
ASK_INFLIGHT = Gauge("ask_inflight", "POST /ask requests being processed by this API replica")
ASK_ABSTENTIONS = Counter(
    "ask_abstentions_total", "Answers that abstained", ["version", "reason"],
)
RETRIEVAL_TOP_SCORE = Histogram(
    "retrieval_top_score", "Cosine similarity of the best retrieved chunk", ["version"],
    buckets=(0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.9),
)
OLLAMA_BUSY = Counter("ollama_backend_busy_total", "503 answers from an Ollama replica gate", ["replica"])
OLLAMA_ERRORS = Counter("ollama_backend_errors_total", "Connection or HTTP errors talking to Ollama", ["replica"])
OLLAMA_INFLIGHT = Gauge("ollama_backend_inflight", "Chat calls in flight per replica (this API pod)", ["replica"])
OLLAMA_REPLICAS = Gauge("ollama_backend_replicas", "Ollama replicas known by this API pod")
ACTIVE_VERSION = Gauge("rag_active_version_info", "Active version loaded by this API pod", ["version", "name"])
DB_WRITE_ERRORS = Counter("rag_db_write_errors_total", "Failed asynchronous writes to PostgreSQL")
