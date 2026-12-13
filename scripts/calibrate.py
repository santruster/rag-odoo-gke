#!/usr/bin/env python3
"""Calibration on the real node (teacher's questions 3 and 5). Stdlib only: runs on the laptop.

Needs two port-forwards (in other terminals):
  kubectl -n rag port-forward svc/rag-api 18000:80
  kubectl -n rag port-forward pod/ollama-0 18080:8080

  python3 scripts/calibrate.py --version rag-v1 [--threads 2 4]

Part A: 5 valid questions, ONE at a time, through POST /ask (end-to-end latency of the version).
Part B: generation speed of qwen2.5:3b straight on Ollama with the default num_thread vs each --threads value
        (same 3 prompts, num_predict 128, temperature 0, seed 42).
Part C: real memory of the Ollama container (kubectl top) before and after.
Results: docs/informe/data/calibracion_<timestamp>.csv + a summary on stdout.
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

QUESTIONS = [
    "¿Cómo cobro un anticipo del 30% al confirmar una orden de venta?",
    "¿Cómo hago para facturar solo lo que ya entregué y no lo que pidió el cliente?",
    "¿Cómo configuro el almacén para que las entregas se hagan en dos pasos?",
    "¿Cómo le pongo fecha de vencimiento a una cotización?",
    "¿Cómo aplico un descuento a una línea de una cotización?",
]
SYSTEM = "Sos un asistente de soporte de Odoo 18 para usuarios finales. Respondé en español, en no más de 6 oraciones."


def post(url: str, payload: dict, timeout: float = 600) -> tuple[int, dict, float]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read()), time.perf_counter() - started
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode("utf-8", "replace")}, time.perf_counter() - started


def answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            return resp.status == 200
    except (urllib.error.URLError, OSError):
        return False


def kubectl_top() -> str:
    proc = subprocess.run(["kubectl", "-n", "rag", "top", "pod", "ollama-0", "--containers"],
                          capture_output=True, text=True)
    return proc.stdout.strip() or proc.stderr.strip()


def part_a(api: str, version: str) -> list[dict]:
    rows = []
    for i, question in enumerate(QUESTIONS, start=1):
        status, body, wall = post(f"{api}/ask", {"question": question, "version": version})
        tokens = body.get("tokens", {})
        rows.append({"part": "A_ask", "item": f"q{i}", "status": status, "wall_s": round(wall, 2),
                     "server_latency_s": round(body.get("latency_ms", 0) / 1000, 2),
                     "prompt_tokens": tokens.get("prompt"), "completion_tokens": tokens.get("completion"),
                     "abstained": body.get("abstained"), "num_thread": "default"})
        print(f"  A {i}/5 status={status} {wall:.1f}s completion={tokens.get('completion')}")
    return rows


def part_b(ollama: str, threads: list[int]) -> list[dict]:
    rows = []
    for setting in [None, *threads]:
        for i, question in enumerate(QUESTIONS[:3], start=1):
            options = {"temperature": 0, "seed": 42, "num_ctx": 4096, "num_predict": 128}
            if setting is not None:
                options["num_thread"] = setting
            payload = {"model": "qwen2.5:3b", "stream": False, "keep_alive": -1, "options": options,
                       "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]}
            status, body, wall = post(f"{ollama}/api/chat", payload)
            ns = 1e9
            gen_s = body.get("eval_duration", 0) / ns
            prompt_s = body.get("prompt_eval_duration", 0) / ns
            row = {"part": "B_threads", "item": f"p{i}", "status": status, "wall_s": round(wall, 2),
                   "prompt_tokens": body.get("prompt_eval_count"), "completion_tokens": body.get("eval_count"),
                   "gen_tok_s": round(body.get("eval_count", 0) / gen_s, 2) if gen_s else None,
                   "prompt_tok_s": round(body.get("prompt_eval_count", 0) / prompt_s, 2) if prompt_s else None,
                   "num_thread": "default" if setting is None else setting}
            rows.append(row)
            print(f"  B num_thread={row['num_thread']} p{i} {wall:.1f}s gen={row['gen_tok_s']} tok/s")
    return rows


def summarize(rows: list[dict]) -> None:
    ask = [r["wall_s"] for r in rows if r["part"] == "A_ask" and r["status"] == 200]
    if ask:
        print(f"\nA) /ask de a una: media {statistics.mean(ask):.1f} s, máx {max(ask):.1f} s, "
              f"mín {min(ask):.1f} s (n={len(ask)})")
    print("B) generación por num_thread:")
    for setting in dict.fromkeys(r["num_thread"] for r in rows if r["part"] == "B_threads"):
        sub = [r for r in rows if r["part"] == "B_threads" and r["num_thread"] == setting and r["gen_tok_s"]]
        if not sub:
            continue
        print(f"   {str(setting):>8}: {statistics.mean(r['gen_tok_s'] for r in sub):.1f} tok/s generación, "
              f"{statistics.mean(r['prompt_tok_s'] for r in sub if r['prompt_tok_s']):.1f} tok/s prompt, "
              f"{statistics.mean(r['wall_s'] for r in sub):.1f} s por respuesta")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--api", default="http://127.0.0.1:18000")
    parser.add_argument("--ollama", default="http://127.0.0.1:18080")
    parser.add_argument("--version", default="rag-v1")
    parser.add_argument("--threads", type=int, nargs="*", default=[2, 4])
    args = parser.parse_args()

    # Guard clauses: never measure against something that is not answering.
    if not answers(f"{args.api}/livez"):
        sys.exit(f"rag-api does not answer on {args.api}: run `kubectl -n rag port-forward svc/rag-api 18000:80`")
    if not answers(f"{args.ollama}/api/tags"):
        sys.exit(f"Ollama does not answer on {args.ollama}: run `kubectl -n rag port-forward pod/ollama-0 18080:8080`")

    print("C) memoria antes:\n" + kubectl_top())
    print("\nParte A (/ask, de a una consulta):")
    rows = part_a(args.api, args.version)
    print("\nC) memoria después de la parte A:\n" + kubectl_top())
    print("\nParte B (num_thread):")
    rows += part_b(args.ollama, args.threads)

    out = Path(__file__).resolve().parents[1] / "docs" / "informe" / "data"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"calibracion_{datetime.now():%Y%m%d_%H%M%S}.csv"
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    summarize(rows)
    print(f"\nCSV: {path}")


if __name__ == "__main__":
    main()
