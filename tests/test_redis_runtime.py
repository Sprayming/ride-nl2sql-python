"""Redis 运行时集成测试：checkpoint 跨实例恢复 + 分布式锁互斥。

Redis 不可用时自动跳过，不影响本地回退场景。
"""

from __future__ import annotations

import uuid
from typing import TypedDict

import pytest
from langgraph.graph import END, StateGraph

from app.config import settings
from app.nlsql.semantic import redis_runtime
from app.nlsql.semantic.errors import SessionLockTimeout, SessionUnavailableError


@pytest.fixture()
def client():
    redis = redis_runtime.get_redis()
    if redis is None:
        pytest.skip("Redis 不可用")
    return redis


class State(TypedDict):
    count: int


def _graph(saver):
    builder = StateGraph(State)
    builder.add_node("bump", lambda state: {"count": state.get("count", 0) + 1})
    builder.set_entry_point("bump")
    builder.add_edge("bump", END)
    return builder.compile(checkpointer=saver)


def test_checkpoint_survives_new_saver(client):
    thread_id = f"test-{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}
    try:
        first = _graph(redis_runtime.RedisSessionSaver(client))
        first.invoke({"count": 0}, config)

        # 新的 saver 相当于另一个进程/重启后的实例
        second = _graph(redis_runtime.RedisSessionSaver(client))
        assert second.get_state(config).values == {"count": 1}
    finally:
        client.delete(redis_runtime.CHECKPOINT_PREFIX + thread_id)


def test_checkpoint_refreshes_stale_local_cache(client):
    thread_id = f"test-{uuid.uuid4().hex}"
    config = {"configurable": {"thread_id": thread_id}}
    try:
        saver_a = redis_runtime.RedisSessionSaver(client)
        saver_b = redis_runtime.RedisSessionSaver(client)
        graph_a = _graph(saver_a)
        graph_b = _graph(saver_b)

        graph_a.invoke({"count": 0}, config)
        assert graph_b.get_state(config).values == {"count": 1}

        graph_b.invoke({"count": 10}, config)
        # 锁外写者更新后，A 需要显式 refresh 才能看到最新 checkpoint
        saver_a.refresh(thread_id)
        assert graph_a.get_state(config).values == {"count": 11}
    finally:
        client.delete(redis_runtime.CHECKPOINT_PREFIX + thread_id)


def test_redis_lock_is_mutually_exclusive(client):
    key = redis_runtime.LOCK_PREFIX + f"test-{uuid.uuid4().hex}"
    first = redis_runtime._RedisSessionLock(client, key, ttl_ms=5000, wait_seconds=0.2)
    second = redis_runtime._RedisSessionLock(client, key, ttl_ms=5000, wait_seconds=0.2)
    first.acquire()
    try:
        with pytest.raises(SessionLockTimeout):
            second.acquire()
    finally:
        first.release()
    assert client.get(key) is None

    # 释放后可以正常获取
    third = redis_runtime._RedisSessionLock(client, key, ttl_ms=5000, wait_seconds=0.2)
    third.acquire()
    third.release()


def test_redis_fail_closed_when_required(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:6399/0")
    monkeypatch.setattr(settings, "redis_allow_local_fallback", False)
    monkeypatch.setattr(redis_runtime, "get_redis", lambda: None)
    with pytest.raises(SessionUnavailableError):
        with redis_runtime.session_lock("fail-closed"):
            pass


def test_redis_local_fallback_when_allowed(monkeypatch):
    monkeypatch.setattr(settings, "redis_url", "redis://127.0.0.1:6399/0")
    monkeypatch.setattr(settings, "redis_allow_local_fallback", True)
    monkeypatch.setattr(redis_runtime, "get_redis", lambda: None)
    with redis_runtime.session_lock("local-fallback"):
        pass
