"""Artifact storage on top of fsspec: the same code reads file:///... locally and gs://... in GCP.

Layout under ARTIFACTS_URI:
  corpus/<corpus_hash>/{pages.jsonl, manifest.json}
  corpus/latest.json                         -> pointer to the newest corpus
  indexes/<corpus_hash>__sections__<model>/{index.npy, chunks.jsonl, metadata.json}
  indexes/latest.json                        -> pointer to the newest index
  versions/vYYYYMMDD_HHMMSS/{config.json, index.npy, chunks.jsonl, manifest.json,
                             eval_runs.csv, metadata.json}
"""

from __future__ import annotations

import io
import json
import posixpath

import fsspec
import numpy as np


def join(base: str, *parts: str) -> str:
    return posixpath.join(base.rstrip("/"), *parts)


def _fs(uri: str):
    fs, path = fsspec.core.url_to_fs(uri)
    return fs, path


def exists(uri: str) -> bool:
    fs, path = _fs(uri)
    return fs.exists(path)


def _is_local(fs) -> bool:
    protocols = fs.protocol if isinstance(fs.protocol, (tuple, list)) else (fs.protocol,)
    return "file" in protocols or "local" in protocols


def write_bytes(uri: str, data: bytes) -> None:
    fs, path = _fs(uri)
    parent = posixpath.dirname(path)
    # Object stores have no directories: makedirs there only checks the bucket, which needs
    # storage.buckets.get (objectAdmin alone answers 403 and gcsfs reports "bucket does not exist").
    if parent and _is_local(fs):
        fs.makedirs(parent, exist_ok=True)
    with fs.open(path, "wb") as fh:
        fh.write(data)


def read_bytes(uri: str) -> bytes:
    fs, path = _fs(uri)
    with fs.open(path, "rb") as fh:
        return fh.read()


def write_text(uri: str, text: str) -> None:
    write_bytes(uri, text.encode("utf-8"))


def read_text(uri: str) -> str:
    return read_bytes(uri).decode("utf-8")


def write_json(uri: str, data) -> None:
    write_text(uri, json.dumps(data, ensure_ascii=False, indent=2))


def read_json(uri: str):
    return json.loads(read_text(uri))


def read_json_or_none(uri: str):
    if not exists(uri):
        return None
    return read_json(uri)


def write_jsonl(uri: str, rows: list[dict]) -> None:
    write_text(uri, "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def read_jsonl(uri: str) -> list[dict]:
    return [json.loads(line) for line in read_text(uri).splitlines() if line.strip()]


def write_npy(uri: str, array: np.ndarray) -> None:
    buffer = io.BytesIO()
    np.save(buffer, array)
    write_bytes(uri, buffer.getvalue())


def read_npy(uri: str) -> np.ndarray:
    return np.load(io.BytesIO(read_bytes(uri)))


def copy(src: str, dst: str) -> None:
    write_bytes(dst, read_bytes(src))
