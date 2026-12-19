# rag-odoo-gke

Servicio RAG en producción sobre GKE: responde preguntas sobre la documentación de **Odoo 18 (es_419)**
con `qwen2.5:3b` + `bge-m3` en Ollama (CPU), cita la página de cada dato y se abstiene cuando la
pregunta no está cubierta. Trabajo final del Curso 2 (Infraestructura Tecnológica para IA) de la
Diplomatura en IA Generativa en la Nube (UNLu), creado desde la plantilla
[`dpetrocelli/infra-cloud-template`](https://github.com/dpetrocelli/infra-cloud-template)
(su README original quedó en [`docs/README-template.md`](docs/README-template.md)).

- **Versión en producción:** `rag-v1` (`v20261216_195659`): rúbrica 1,07/2 contra 0,07 del modelo sin RAG,
  5/5 preguntas fuera de alcance rechazadas, ~41 s por consulta en un e2-standard-4.
- **Informe:** PDF entregado aparte. Mediciones crudas en [`docs/informe/bitacora.md`](docs/informe/bitacora.md)
  y [`docs/informe/data/`](docs/informe/data/).

## Arquitectura

```
GitHub Actions ──OIDC──► Artifact Registry (imagen rag:<sha>)          Cloud Storage
      │ Terraform + Helm                                              (corpus, índices,
      ▼                                                                versiones, backups)
┌──────────────────── GKE zonal us-central1-a ───────────────────────────────▲──────────┐
│ pool system (1 × e2-standard-2)           pool ollama (1-3 × e2-standard-4 spot)│        │
│  rag-api (FastAPI) ──► ollama-N: nginx (1 en curso + 1 en espera, si no 503)    │        │
│  PostgreSQL (versiones, consultas)           └► Ollama qwen2.5:3b + bge-m3 + PVC│        │
│  Jobs: ingest, build_index, train, finalize, k6         Workload Identity ──────┘        │
│  kube-prometheus-stack (2 alertas, dashboard)                                           │
└─────────────────────────────────────────────────────────────────────────────────────────┘
```

## Estructura

| Carpeta | Qué hay |
|---|---|
| `rag/` | La API y los Jobs (`rag_service/`), el set de 25 preguntas, tests y Dockerfile |
| `helm/charts/` | `ollama` (StatefulSet + nginx), `postgres`, `rag-api` (+ alertas), `rag-job` |
| `terraform/` | Red, GKE con Workload Identity y dos node pools (`envs/dev`) |
| `.github/workflows/` | `ci.yml` (test, lint, build, publish), `deploy.yml`, `destroy.yml` |
| `scripts/` | `bootstrap-gcp.sh`, `run-job.sh`, `eval_parallel.sh`, `load_matrix.py`, `calibrate.py`, `analyze_runs.py` |
| `loadtest/k6-rag.js` | Prueba de carga dentro del clúster |
| `observability/` | Valores de kube-prometheus-stack y dashboard `rag.json` |
| `docs/` | Runbook de GKE, criterios de calificación, bitácora y datos del informe |

Las carpetas `app/`, `model/`, `pow/`, `contracts/` son de la plantilla y no forman parte del servicio.

## Requisitos

WSL2 o Linux con `docker`, `uv`, `gh`, `gcloud` (Linux, con `gke-gcloud-auth-plugin`), `kubectl`, `helm`
y `terraform`. `make doctor` revisa lo básico. Una cuenta de GCP con un proyecto y facturación.

## Desarrollo local (sin nube)

Necesita Ollama en el host con `qwen2.5:3b` y `bge-m3`.

```bash
make rag-test                      # 26 tests
make rag-up                        # PostgreSQL + nginx (:8080) + rag-api (:8000)
make rag-ingest && make rag-index  # corpus con hashes + embeddings (~7 min)
make rag-train NAME=rag-v1 RUNS=1  # crea, evalúa, registra y activa una versión
make rag-ask Q="¿Cómo cobro un anticipo del 30% al confirmar una orden de venta?"
make rag-down
```

## Despliegue en GCP desde cero

1. **Una sola vez** (buckets, registro, WIF para GitHub, cuentas de servicio y variables del repo):
   ```bash
   PROJECT_ID=<proyecto> REPO=<usuario>/<repo> bash scripts/bootstrap-gcp.sh
   ```
   Y una alerta de presupuesto en la consola (Facturación → Presupuestos).
2. **Push a `main`**: el CI testea y publica `rag:<sha>` por OIDC.
3. **Deploy** (≈18 min):
   ```bash
   gh workflow run deploy.yml -f image_tag=$(git rev-parse HEAD) -f ollama_replicas=1
   gcloud container clusters get-credentials infra-cloud-dev-gke --zone us-central1-a --project <proyecto>
   ```
4. **Primera vez: corpus, índice y versiones** (con `PROJECT_ID` e `IMAGE_TAG` exportados):
   ```bash
   bash scripts/run-job.sh ingest
   bash scripts/run-job.sh build_index
   bash scripts/run-job.sh train --name baseline --runs 3 --activate-if-none
   ```
   Evaluación completa de las 3 versiones en paralelo (3 réplicas): `RUNS=3 bash scripts/eval_parallel.sh`.
   Calificación y regla de reemplazo (sin clúster): `make rag-grade VERSIONS="…"` y `make rag-finalize VERSIONS="…"`.
5. **Destroy al terminar** (backup de la base, PVC, `terraform destroy`, control de discos):
   ```bash
   gh workflow run destroy.yml
   ```

El detalle de cada sesión (evaluación, alertas, matriz de carga, arranques) está en
[`docs/runbook-gke.md`](docs/runbook-gke.md).

## API

| Ruta | Qué hace |
|---|---|
| `POST /ask` | `{"question": "...", "version": opcional}` → respuesta, abstención, fuentes con URL y si fueron citadas, versión, latencia, tokens. 503 + `Retry-After` si todas las réplicas están llenas |
| `GET /healthz` | 200 con una versión activa y una réplica de Ollama alcanzable (readiness) |
| `GET /livez` | 200 mientras el proceso vive (liveness) |
| `GET /metrics` | Prometheus |
| `GET /versions`, `PUT /versions/active` | Listar versiones y cambiar la activa |

## Licencia del corpus

Documentación de Odoo, CC BY-SA 4.0. El repositorio no incluye el corpus: se descarga con el Job `ingest`.
