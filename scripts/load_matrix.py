#!/usr/bin/env python3
"""Load-test matrix in GKE: Ollama replicas x concurrency, with k6 running INSIDE the cluster.

  python3 scripts/load_matrix.py                                  # full matrix: 1,2,3 x 1,2,5,10, 5 min cells
  python3 scripts/load_matrix.py --replicas 2 --concurrency 5     # one cell (repeat after a spot preemption)
  python3 scripts/load_matrix.py --scale-only 3                   # only scale and time the start (cold/warm)
  python3 scripts/load_matrix.py --abstention-demo                # out-of-scope traffic to fire the alert

Per cell: k6 Job (constant VUs, 503 -> wait RETRY_SLEEP), `kubectl top` sampled every 20 s.
Per scale-up: timeline of every NEW Ollama pod (created -> scheduled -> init done -> ready) and the node it got.
Results (appended as they come, so a crash keeps what was measured):
  docs/informe/data/carga_<ts>.csv   and   docs/informe/data/arranques_<ts>.csv
Stdlib only; needs kubectl pointed at the cluster.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NS = "rag"
K6_IMAGE = "grafana/k6:2.3.0"
OUT = ROOT / "docs" / "informe" / "data"
OUT_OF_SCOPE = [
    "¿Cómo liquido los sueldos de los empleados?",
    "¿Cómo cargo las vacaciones de un empleado?",
    "¿Cómo publico una vacante de empleo en el sitio web?",
    "¿Cómo creo una campaña de email marketing?",
    "¿Cómo reservo una sala de reuniones para mi equipo?",
]


def kubectl(*args: str, check: bool = True, input_text: str | None = None) -> str:
    proc = subprocess.run(["kubectl", "-n", NS, *args], capture_output=True, text=True, input=input_text)
    if check and proc.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    return datetime.fromisoformat(ts.replace("Z", "+00:00"))


def append_csv(path: Path, row: dict) -> None:
    new = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(row))
        if new:
            writer.writeheader()
        writer.writerow(row)


# --- guards -----------------------------------------------------------------------------
def require_cluster() -> None:
    try:
        kubectl("get", "deploy/rag-api")
    except RuntimeError as exc:
        sys.exit(f"cluster not reachable or rag-api missing: {exc}")
    ready = kubectl("get", "deploy/rag-api", "-o", "jsonpath={.status.readyReplicas}").strip()
    if ready in ("", "0"):
        sys.exit("rag-api has no Ready replica (no active version?): not measuring")


# --- scaling + start timeline --------------------------------------------------------------
def ollama_pods() -> dict[str, dict]:
    data = json.loads(kubectl("get", "pods", "-l", "app.kubernetes.io/name=ollama", "-o", "json"))
    return {p["metadata"]["name"]: p for p in data["items"]}


def timeline(pod: dict) -> dict:
    conditions = {c["type"]: iso(c.get("lastTransitionTime")) for c in pod["status"].get("conditions", [])}
    created = iso(pod["metadata"]["creationTimestamp"])

    def secs(key: str) -> float | None:
        moment = conditions.get(key)
        return None if moment is None or created is None else round((moment - created).total_seconds(), 1)

    return {
        "pod": pod["metadata"]["name"], "node": pod["spec"].get("nodeName", ""),
        "created": pod["metadata"]["creationTimestamp"],
        "scheduled_s": secs("PodScheduled"), "initialized_s": secs("Initialized"), "ready_s": secs("Ready"),
    }


def scale(replicas: int, starts_csv: Path, kind: str) -> None:
    before = set(ollama_pods())
    current = int(kubectl("get", "sts/ollama", "-o", "jsonpath={.spec.replicas}").strip() or 0)
    if current == replicas:
        print(f"ollama already at {replicas} replicas")
        return
    print(f"scaling ollama {current} -> {replicas} ...")
    started = time.monotonic()
    kubectl("scale", "sts/ollama", f"--replicas={replicas}")
    kubectl("rollout", "status", "sts/ollama", "--timeout=40m")
    print(f"  ready after {time.monotonic() - started:.0f} s")
    for name, pod in ollama_pods().items():
        if name in before:
            continue
        row = {"kind": kind, "from_replicas": current, "to_replicas": replicas, **timeline(pod)}
        append_csv(starts_csv, row)
        print(f"  {row['pod']} on {row['node']}: scheduled {row['scheduled_s']} s, "
              f"init {row['initialized_s']} s, ready {row['ready_s']} s")
    time.sleep(25)  # rag-api re-resolves the headless Service every 15 s


# --- monitoring during a cell ----------------------------------------------------------------
UNITS = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024}


def parse_top(text: str) -> list[tuple[str, str, float, float]]:
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 4:
            continue
        pod, container, cpu, mem = parts[:4]
        cpu_cores = float(cpu[:-1]) / 1000 if cpu.endswith("m") else float(cpu)
        match = re.match(r"(\d+)(Ki|Mi|Gi)", mem)
        mem_mib = float(match.group(1)) * UNITS[match.group(2)] if match else 0.0
        rows.append((pod, container, cpu_cores, mem_mib))
    return rows


class TopSampler(threading.Thread):
    def __init__(self, period: float = 20):
        super().__init__(daemon=True)
        self.period = period
        self.stop = threading.Event()
        self.max = {"ollama_cpu": 0.0, "ollama_mem_mib": 0.0, "api_cpu": 0.0, "api_mem_mib": 0.0}

    def run(self) -> None:
        while not self.stop.wait(self.period):
            text = kubectl("top", "pod", "--containers", check=False)
            for pod, container, cpu, mem in parse_top(text):
                prefix = "ollama" if container == "ollama" else "api" if container == "rag-api" else None
                if prefix is None:
                    continue
                self.max[f"{prefix}_cpu"] = max(self.max[f"{prefix}_cpu"], cpu)
                self.max[f"{prefix}_mem_mib"] = max(self.max[f"{prefix}_mem_mib"], mem)


# --- one k6 cell -------------------------------------------------------------------------------
def ensure_configmap(questions: list[str], name: str) -> None:
    script = (ROOT / "loadtest" / "k6-rag.js").read_text(encoding="utf-8")
    manifest = {
        "apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name},
        "data": {"k6-rag.js": script, "questions.json": json.dumps(questions, ensure_ascii=False)},
    }
    kubectl("apply", "-f", "-", input_text=json.dumps(manifest))


def job_manifest(name: str, configmap: str, vus: int, duration: str, retry_sleep: float, think: float) -> dict:
    env = {"VUS": str(vus), "DURATION": duration, "RETRY_SLEEP": str(retry_sleep), "THINK": str(think),
           "QUESTIONS": "/scripts/questions.json"}
    return {
        "apiVersion": "batch/v1", "kind": "Job", "metadata": {"name": name, "labels": {"app": "k6"}},
        "spec": {
            "backoffLimit": 0, "ttlSecondsAfterFinished": 3600,
            "template": {"spec": {
                "restartPolicy": "Never",
                "nodeSelector": {"pool": "system"},
                "containers": [{
                    "name": "k6", "image": K6_IMAGE,
                    "args": ["run", "--quiet", "/scripts/k6-rag.js"],
                    "env": [{"name": k, "value": v} for k, v in env.items()],
                    "volumeMounts": [{"name": "scripts", "mountPath": "/scripts"}],
                    "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"memory": "512Mi"}},
                }],
                "volumes": [{"name": "scripts", "configMap": {"name": configmap}}],
            }},
        },
    }


def run_cell(replicas: int, vus: int, duration: str, retry_sleep: float, configmap: str, think: float = 0) -> dict:
    name = f"k6-r{replicas}-c{vus}-{datetime.now():%H%M%S}"
    kubectl("apply", "-f", "-", input_text=json.dumps(job_manifest(name, configmap, vus, duration, retry_sleep, think)))
    sampler = TopSampler()
    sampler.start()
    print(f"  {name}: running ({duration} + drain) ...")
    proc = subprocess.run(["kubectl", "-n", NS, "wait", f"job/{name}", "--for=condition=complete",
                           "--timeout=20m"], capture_output=True, text=True)
    sampler.stop.set()
    logs = kubectl("logs", f"job/{name}", check=False)
    line = next((l for l in logs.splitlines() if l.startswith("K6_SUMMARY_JSON ")), None)
    if proc.returncode != 0 or line is None:
        print(logs[-2000:])
        raise RuntimeError(f"{name} did not finish cleanly")
    summary = json.loads(line.removeprefix("K6_SUMMARY_JSON "))
    total = summary["ok"] + summary["busy_503"] + summary["errors"]
    lat = summary["latency_ms"]
    minutes = summary["test_seconds"] / 60
    return {
        "replicas": replicas, "concurrency": vus, "duration": duration, "test_seconds": round(summary["test_seconds"]),
        "requests": total, "ok": summary["ok"], "busy_503": summary["busy_503"], "errors": summary["errors"],
        "pct_503": round(100 * summary["busy_503"] / total, 1) if total else 0.0,
        "pct_errors": round(100 * summary["errors"] / total, 1) if total else 0.0,
        "throughput_ok_per_min": round(summary["ok"] / minutes, 2) if minutes else 0.0,
        "lat_mean_s": round((lat.get("avg") or 0) / 1000, 1), "lat_p50_s": round((lat.get("med") or 0) / 1000, 1),
        "lat_p95_s": round((lat.get("p95") or 0) / 1000, 1), "lat_max_s": round((lat.get("max") or 0) / 1000, 1),
        "abstained": summary["abstained"],
        "max_ollama_cpu": round(sampler.max["ollama_cpu"], 2), "max_ollama_mem_mib": round(sampler.max["ollama_mem_mib"]),
        "max_api_cpu": round(sampler.max["api_cpu"], 2), "max_api_mem_mib": round(sampler.max["api_mem_mib"]),
        "job": name,
    }


def load_questions() -> list[str]:
    path = ROOT / "rag" / "rag_service" / "eval" / "preguntas.csv"
    with path.open(encoding="utf-8") as fh:
        # Valid + nearby only: out-of-scope answers are instant (threshold) and would hide the real latency.
        return [r["pregunta"] for r in csv.DictReader(fh) if r["tipo"] in ("valida", "cercana")]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--replicas", type=int, nargs="+", default=[1, 2, 3])
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 2, 5, 10])
    parser.add_argument("--duration", default="5m")
    parser.add_argument("--retry-sleep", type=float, default=5)
    parser.add_argument("--scale-only", type=int, help="only scale Ollama to N and record the start timeline")
    parser.add_argument("--start-kind", default="cold", help="label for the start rows: cold | warm")
    parser.add_argument("--abstention-demo", action="store_true", help="10 min of out-of-scope questions")
    args = parser.parse_args()

    require_cluster()
    OUT.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    starts_csv = OUT / f"arranques_{stamp}.csv"
    load_csv = OUT / f"carga_{stamp}.csv"

    if args.scale_only:
        scale(args.scale_only, starts_csv, args.start_kind)
        print(f"start timeline: {starts_csv}")
        return

    if args.abstention_demo:
        ensure_configmap(OUT_OF_SCOPE, "k6-abstention")
        print("out-of-scope traffic for 10 min (2 VUs, 1 req/s each): the alert goes pending, then firing")
        row = run_cell(0, 2, "10m", 1, "k6-abstention", think=1)
        print(json.dumps(row, indent=2, ensure_ascii=False))
        return

    ensure_configmap(load_questions(), "k6-rag")
    for replicas in args.replicas:
        scale(replicas, starts_csv, args.start_kind)
        for vus in args.concurrency:
            print(f"cell replicas={replicas} concurrency={vus}")
            try:
                row = run_cell(replicas, vus, args.duration, args.retry_sleep, "k6-rag")
            except RuntimeError as exc:
                print(f"  ! {exc}: repeat it later with --replicas {replicas} --concurrency {vus}")
                continue
            append_csv(load_csv, row)
            print(f"  ok={row['ok']} 503={row['pct_503']}% p50={row['lat_p50_s']}s p95={row['lat_p95_s']}s "
                  f"thr={row['throughput_ok_per_min']}/min mem={row['max_ollama_mem_mib']}Mi")
            time.sleep(30)
    print(f"\nresults: {load_csv}\nstarts:  {starts_csv}")


if __name__ == "__main__":
    main()
