from fastapi.testclient import TestClient

from rag_service.api import create_app
from fakes import REPLICAS, FakeOllama, FakeStore, rag_version, settings


def make_client(fake: FakeOllama, store: FakeStore) -> TestClient:
    app = create_app(settings(), store=store, router=fake.router())
    return TestClient(app)


def preloaded_store(version):
    store = FakeStore({version.id: version}, active=version.id)
    return store


def test_livez_always_ok():
    with make_client(FakeOllama(), FakeStore()) as client:
        assert client.get("/livez").status_code == 200


def test_healthz_503_without_active_version():
    with make_client(FakeOllama(), FakeStore()) as client:
        assert client.get("/healthz").status_code == 503
        resp = client.post("/ask", json={"question": "¿Cómo cobro un anticipo?"})
        assert resp.status_code == 503
        assert resp.headers["Retry-After"] == "30"


def test_ask_answers_with_sources(monkeypatch):
    version = rag_version()
    monkeypatch.setattr("rag_service.api.LoadedVersion.load", lambda *a: version)
    fake = FakeOllama(answer="Usá Crear factura [1].")
    store = preloaded_store(version)
    with make_client(fake, store) as client:
        assert client.get("/healthz").status_code == 200
        resp = client.post("/ask", json={"question": "¿Cómo cobro un anticipo del 30%?"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["abstained"] is False
    assert body["sources"][0]["cited"] is True
    assert body["sources"][0]["url"].endswith("applications/sales/a.html#crear")
    assert body["version"]["id"] == version.id
    assert store.logged


def test_low_similarity_abstains_without_calling_the_llm(monkeypatch):
    version = rag_version()
    monkeypatch.setattr("rag_service.api.LoadedVersion.load", lambda *a: version)
    fake = FakeOllama(embedding=(0.3, -0.95))  # cosine < 0.5 with every chunk
    with make_client(fake, preloaded_store(version)) as client:
        body = client.post("/ask", json={"question": "¿Cómo liquido sueldos?"}).json()
    assert body["abstained"] is True
    assert body["abstain_reason"] == "threshold"
    assert fake.chat_calls == []


def test_all_replicas_busy_returns_503(monkeypatch):
    version = rag_version()
    monkeypatch.setattr("rag_service.api.LoadedVersion.load", lambda *a: version)
    fake = FakeOllama(busy=set(REPLICAS))
    with make_client(fake, preloaded_store(version)) as client:
        resp = client.post("/ask", json={"question": "¿Cómo cobro un anticipo?"})
    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "30"


def test_activate_unknown_version_is_404():
    with make_client(FakeOllama(), FakeStore()) as client:
        assert client.put("/versions/active", json={"version": "nope"}).status_code == 404


def test_validation_rejects_empty_question():
    with make_client(FakeOllama(), FakeStore()) as client:
        assert client.post("/ask", json={"question": ""}).status_code == 422
