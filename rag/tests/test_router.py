import asyncio

import pytest

from rag_service.ollama import BackendsUnavailable
from fakes import REPLICAS, FakeOllama


def test_busy_replica_is_skipped():
    fake = FakeOllama(busy={REPLICAS[0]})
    router = fake.router()
    reply = asyncio.run(router.chat("m", [], {}))
    assert reply.replica == REPLICAS[1]


def test_all_busy_raises_with_flag():
    fake = FakeOllama(busy=set(REPLICAS))
    router = fake.router()
    with pytest.raises(BackendsUnavailable) as exc:
        asyncio.run(router.chat("m", [], {}))
    assert exc.value.all_busy
    assert sorted(fake.chat_calls) == sorted(REPLICAS)


def test_least_loaded_replica_goes_first():
    fake = FakeOllama()
    router = fake.router()
    router.inflight = {REPLICAS[0]: 3, REPLICAS[1]: 0}
    assert router.ordered(list(REPLICAS))[0] == REPLICAS[1]


def test_embed_returns_matrix():
    router = FakeOllama().router()
    vectors = asyncio.run(router.embed("e", ["a", "b", "c"], batch_size=2))
    assert vectors.shape == (3, 2)
