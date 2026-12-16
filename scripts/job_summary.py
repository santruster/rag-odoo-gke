#!/usr/bin/env python3
"""Reads the logs of a `train` Job on stdin and prints a one-line summary (version id first)."""

import json
import sys

text = sys.stdin.read()
start = text.rfind("\n{")
if start < 0:
    sys.exit("no JSON summary in these logs (did the job fail?)")
data = json.loads(text[start:])
t, m = data["timings"], data["metrics"]
print(f"{data['name']:<9} {data['version_id']}  eval {t['evaluation_seconds']} s  runs {t['run_seconds']}  "
      f"latency {m['latency_s']}  repeatable {m['repeatability']['questions_identical_all_runs']}")
