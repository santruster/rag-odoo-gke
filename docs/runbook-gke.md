# Runbook de las sesiones en GKE

Variables en cada terminal nueva:
```bash
cd /mnt/c/Users/Nextbyn/Documents/TFCurso2/rag-odoo-gke
export PROJECT_ID=unlu-ia-castillo-elias IMAGE_TAG=$(git rev-parse HEAD)
```
`IMAGE_TAG` tiene que ser un commit con el CI en verde (`gh run list --limit 3`).

## Comunes: abrir y cerrar
```bash
gh workflow run deploy.yml -f image_tag=$IMAGE_TAG -f ollama_replicas=3 -f monitoring=true && sleep 5 && gh run watch
gcloud container clusters get-credentials infra-cloud-dev-gke --zone us-central1-a --project $PROJECT_ID
kubectl -n rag get pods -o wide
```
El deploy restaura la base desde `backups/latest.sql`: la versión activa de la sesión anterior vuelve a servir.

Cierre (siempre): `gh workflow run destroy.yml && sleep 5 && gh run watch`, y después
`gcloud container clusters list; gcloud compute disks list` → las dos vacías.

## Miércoles: evaluación oficial + alerta de abstención (~3,5 h)
1. Deploy con **3 réplicas** (arriba). Las 3 arrancan en frío (PVC nuevos); anotar en la bitácora su timeline:
   `for p in ollama-0 ollama-1 ollama-2; do echo $p; kubectl -n rag get pod $p -o jsonpath='{.metadata.creationTimestamp}{"\n"}{range .status.conditions[*]}{.type}={.lastTransitionTime}{"\n"}{end}'; done`
2. Corpus e índice: no hace falta re-correrlos (están en GCS y el hash no cambia). Para el ciclo completo:
   `bash scripts/run-job.sh ingest` (cambios desde el domingo: `same_as_previous`).
3. **Evaluación:** `RUNS=3 bash scripts/eval_parallel.sh` → ~1 h. Anotar los 3 version ids.
4. **Alerta de abstención** (mientras corre la evaluación no; después):
   ```bash
   helm upgrade rag-api helm/charts/rag-api -n rag --reuse-values --set monitoring.abstentionFor=5m
   python3 scripts/load_matrix.py --abstention-demo
   kubectl -n observability port-forward svc/kube-prom-kube-prometheus-prometheus 9090:9090
   ```
   En http://localhost:9090/alerts: `RagHighAbstentionRate` pasa a *pending* y a los 5 min a *firing* → **captura**.
   Grafana (opcional, dashboard rag-odoo-gke): `kubectl -n observability port-forward svc/kube-prom-grafana 3000:80`,
   usuario `admin`, contraseña:
   `kubectl -n observability get secret kube-prom-grafana -o jsonpath='{.data.admin-password}' | base64 -d`.
   Volver al valor del informe: `--set monitoring.abstentionFor=30m`.
5. Destroy (con backup).

## Jueves: calificación y elección (sin clúster)
```bash
gcloud auth application-default login          # una vez: gcsfs lee el bucket con tu usuario
make rag-grade VERSIONS="<baseline> <rag-v1> <rag-v2>"
make rag-finalize VERSIONS="<baseline> <rag-v1> <rag-v2>"
```
La base se sincroniza y la ganadora se activa el viernes (paso 2).

## Viernes: matriz de carga + arranques (~3,5 h)
1. Deploy con **1 réplica**.
2. Sincronizar la base y activar la ganadora:
   `bash scripts/run-job.sh finalize --versions <baseline> <rag-v1> <rag-v2> --activate`
3. **Matriz:** `python3 scripts/load_matrix.py` → 12 celdas de 5 min, escala 1 → 2 → 3 sola
   (los arranques en frío de las réplicas nuevas, nodo spot incluido, quedan en `arranques_*.csv`). ~1 h 30 min.
   Si Google se lleva un nodo spot en medio de una celda: `python3 scripts/load_matrix.py --replicas N --concurrency C`.
4. **Arranque en tibio:** `python3 scripts/load_matrix.py --scale-only 1`, esperar ~15 min a que el autoscaler
   saque los nodos vacíos (`kubectl get nodes`), y después `python3 scripts/load_matrix.py --scale-only 3 --start-kind warm`
   (los PVC se conservan: sin descarga de modelos). Variante sin nodo nuevo:
   `kubectl -n rag delete pod ollama-1` y tomar el timeline del pod que se recrea.
5. **Destroy final** y verificar que no queden discos ni clústeres.
