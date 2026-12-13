import numpy as np

from rag_service import artifacts
from rag_service.index import VectorIndex
from rag_service.textutil import Chunk


def test_index_roundtrip_on_local_files(tmp_path):
    base = f"file://{tmp_path}"
    chunks = [Chunk(0, "a.html", "A", "h", "x", "uno"), Chunk(1, "b.html", "B", "", "", "dos")]
    VectorIndex(chunks, np.array([[3.0, 4.0], [0.0, 2.0]])).save(artifacts.join(base, "idx"))
    loaded = VectorIndex.load(artifacts.join(base, "idx"))
    hits = loaded.search(np.array([0.6, 0.8]), k=2)
    assert hits[0].chunk.rel == "a.html"
    assert abs(hits[0].score - 1.0) < 1e-5


def test_json_helpers(tmp_path):
    uri = artifacts.join(f"file://{tmp_path}", "x", "y.json")
    assert artifacts.read_json_or_none(uri) is None
    artifacts.write_json(uri, {"á": 1})
    assert artifacts.read_json(uri) == {"á": 1}
