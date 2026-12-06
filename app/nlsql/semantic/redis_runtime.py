"""Redis 运行时：分布式会话锁 + LangGraph checkpoint 持久化。

不依赖 RedisJSON / RediSearch，普通 Redis 即可：
- 锁：SET NX PX + 后台续期 + Lua 校验 token 释放；
- checkpoint：复用 LangGraph InMemorySaver 的序列化结果，按 thread 存一份 JSON 到 Redis。

Redis 不可用时自动回退本地锁与 SQLite checkpoint。
"""

from __future__ import annotations

import base64
import json
import threading
import time
import uuid
import weakref
from typing import Any, Dict, Optional

from langgraph.checkpoint.memory import InMemorySaver
from loguru import logger

from app.config import settings
from app.nlsql.semantic.errors import SessionLockTimeout, SessionUnavailableError

LOCK_PREFIX = "ride:nlsql:lock:"
CHECKPOINT_PREFIX = "ride:nlsql:checkpoint:"

_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('pexpire', KEYS[1], ARGV[2])
end
return 0
"""

_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""

_REDIS_CLIENT: Optional[Any] = None
_REDIS_CHECKED = False
_REDIS_GUARD = threading.Lock()
_REDIS_NEXT_RETRY = 0.0
_REDIS_LAST_WARNING = 0.0
_REDIS_RETRY_SECONDS = 5.0

_LOCAL_LOCKS: "weakref.WeakValueDictionary[str, threading.Lock]" = weakref.WeakValueDictionary()
_LOCAL_LOCKS_GUARD = threading.Lock()


def redis_required() -> bool:
    """配置了 Redis 且不允许本地降级时，故障必须 fail closed。"""
    return bool(settings.redis_url.strip()) and not settings.redis_allow_local_fallback


def get_redis():
    """惰性连接 Redis；失败后按 5 秒间隔重试，避免一次性关闭后永久不恢复。"""
    global _REDIS_CLIENT, _REDIS_CHECKED, _REDIS_NEXT_RETRY, _REDIS_LAST_WARNING
    url = settings.redis_url.strip()
    if not url:
        if not _REDIS_CHECKED:
            logger.info("未配置 REDIS_URL，使用本地会话锁与 SQLite checkpoint")
            _REDIS_CHECKED = True
        return None

    with _REDIS_GUARD:
        now = time.monotonic()
        if _REDIS_CLIENT is not None:
            return _REDIS_CLIENT
        if now < _REDIS_NEXT_RETRY:
            return None
        _REDIS_CHECKED = True
        try:
            import redis

            client = redis.Redis.from_url(
                url,
                decode_responses=True,
                socket_connect_timeout=1,
                socket_timeout=2,
                health_check_interval=30,
            )
            client.ping()
            _REDIS_CLIENT = client
            logger.info("Redis 已连接，分布式锁与 checkpoint 生效: {}", url)
            return _REDIS_CLIENT
        except Exception as exc:  # noqa: BLE001 —— 连接失败不阻断启动
            _REDIS_NEXT_RETRY = now + _REDIS_RETRY_SECONDS
            if now - _REDIS_LAST_WARNING > 30:
                _REDIS_LAST_WARNING = now
                logger.warning("Redis 不可用，{} 秒后重试: {}", int(_REDIS_RETRY_SECONDS), exc)
            _REDIS_CLIENT = None
            return None


def redis_available() -> bool:
    return get_redis() is not None


def _local_lock(session_id: str) -> threading.Lock:
    with _LOCAL_LOCKS_GUARD:
        lock = _LOCAL_LOCKS.get(session_id)
        if lock is None:
            lock = threading.Lock()
            _LOCAL_LOCKS[session_id] = lock
        return lock


class _RedisSessionLock:
    """Redis 会话锁：30 秒租约 + 10 秒续期，释放时校验 token。"""

    def __init__(self, client, key: str, ttl_ms: int, wait_seconds: float):
        self.client = client
        self.key = key
        self.token = uuid.uuid4().hex
        self.ttl_ms = ttl_ms
        self.wait_seconds = wait_seconds
        self._stop: Optional[threading.Event] = None
        self._renewer: Optional[threading.Thread] = None

    def acquire(self) -> None:
        deadline = time.monotonic() + self.wait_seconds
        while True:
            if self.client.set(self.key, self.token, nx=True, px=self.ttl_ms):
                break
            if time.monotonic() >= deadline:
                raise SessionLockTimeout("会话正在处理中，请稍后重试")
            time.sleep(0.05)

        self._stop = threading.Event()
        self._renewer = threading.Thread(target=self._renew, daemon=True)
        self._renewer.start()

    def _renew(self) -> None:
        interval = max(1.0, self.ttl_ms / 3000)
        while self._stop is not None and not self._stop.wait(interval):
            try:
                renewed = self.client.eval(
                    _RENEW_SCRIPT, 1, self.key, self.token, self.ttl_ms
                )
                if not renewed:
                    logger.warning("Redis 会话锁已被接管: {}", self.key)
                    self._stop.set()
            except Exception as exc:  # noqa: BLE001 —— 续期失败不抛给业务线程
                logger.warning("Redis 会话锁续期失败: {}", exc)

    def release(self) -> None:
        if self._stop is not None:
            self._stop.set()
        if self._renewer is not None:
            self._renewer.join(timeout=1)
        try:
            self.client.eval(_RELEASE_SCRIPT, 1, self.key, self.token)
        except Exception as exc:  # noqa: BLE001 —— 释放失败交给 TTL 兜底
            logger.warning("Redis 会话锁释放失败，等待 TTL 过期: {}", exc)


class _HybridSessionLock:
    """优先 Redis 分布式锁；连接异常时回退本地锁（锁超时不回退）。"""

    def __init__(self, session_id: str):
        self.session_id = session_id
        self._redis_lock: Optional[_RedisSessionLock] = None
        self._local: Optional[threading.Lock] = None

    def __enter__(self):
        client = get_redis()
        if client is None:
            if redis_required():
                raise SessionUnavailableError("Redis 不可用，已拒绝降级到本地锁")
            self._local = _local_lock(self.session_id)
            self._local.acquire()
            return self
        try:
            lock = _RedisSessionLock(
                client,
                f"{LOCK_PREFIX}{self.session_id}",
                settings.redis_lock_ttl_ms,
                settings.redis_lock_wait_seconds,
            )
            lock.acquire()
            self._redis_lock = lock
            return self
        except SessionLockTimeout:
            raise
        except Exception as exc:  # noqa: BLE001 —— Redis 掉线时按配置决定是否降级
            if redis_required():
                raise SessionUnavailableError(f"Redis 会话锁不可用：{exc}") from exc
            logger.warning("Redis 锁不可用，回退本地锁: {}", exc)
        self._local = _local_lock(self.session_id)
        self._local.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._redis_lock is not None:
            self._redis_lock.release()
        elif self._local is not None:
            self._local.release()
        return None


def session_lock(session_id: str) -> _HybridSessionLock:
    return _HybridSessionLock(session_id)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


class RedisSessionSaver(InMemorySaver):
    """把 InMemorySaver 的 checkpoint 按 thread 同步到普通 Redis。

    存取的都是 LangGraph serde 已经序列化好的 (type, bytes)，这里只负责
    用 JSON + base64 转成 Redis 可存的文本，避免 pickle 的安全风险。
    """

    def __init__(self, client):
        super().__init__()
        self.client = client
        # 按 thread 加锁，避免不同会话的 checkpoint 读写互相阻塞
        self._locks: "weakref.WeakValueDictionary[str, threading.RLock]" = weakref.WeakValueDictionary()
        self._locks_guard = threading.Lock()

    def _key(self, thread_id: str) -> str:
        return f"{CHECKPOINT_PREFIX}{thread_id}"

    def _thread_lock(self, thread_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(thread_id)
            if lock is None:
                lock = threading.RLock()
                self._locks[thread_id] = lock
            return lock

    def _load_thread(self, thread_id: str) -> None:
        try:
            raw = self.client.get(self._key(thread_id))
        except Exception as exc:  # noqa: BLE001 —— Redis 故障时明确拒绝服务
            raise SessionUnavailableError(f"Redis checkpoint 读取失败：{exc}") from exc
        if not raw:
            return
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError) as exc:
            logger.warning("Redis checkpoint 解析失败，忽略 {}: {}", thread_id, exc)
            return

        # 每次读取都以 Redis 为准，保证多实例之间不会读到本地旧缓存。
        self.storage.pop(thread_id, None)
        for key in [key for key in self.writes if key[0] == thread_id]:
            self.writes.pop(key, None)
        for key in [key for key in self.blobs if key[0] == thread_id]:
            self.blobs.pop(key, None)

        for namespace, checkpoint_id, checkpoint, metadata, parent in payload.get("storage", []):
            self.storage[thread_id][namespace][checkpoint_id] = (
                (checkpoint[0], _unb64(checkpoint[1])),
                (metadata[0], _unb64(metadata[1])),
                parent,
            )
        for namespace, checkpoint_id, task_id, idx, channel, value, path in payload.get("writes", []):
            outer = (thread_id, namespace, checkpoint_id)
            self.writes.setdefault(outer, {})[(task_id, idx)] = (
                task_id,
                channel,
                (value[0], _unb64(value[1])),
                path,
            )
        for namespace, name, version, kind, data in payload.get("blobs", []):
            self.blobs[(thread_id, namespace, name, version)] = (kind, _unb64(data))

    def _save_thread(self, thread_id: str) -> None:
        storage = []
        for namespace, checkpoints in self.storage.get(thread_id, {}).items():
            for checkpoint_id, (checkpoint, metadata, parent) in checkpoints.items():
                storage.append([
                    namespace,
                    checkpoint_id,
                    [checkpoint[0], _b64(checkpoint[1])],
                    [metadata[0], _b64(metadata[1])],
                    parent,
                ])
        writes = []
        for (owner, namespace, checkpoint_id), inner in self.writes.items():
            if owner != thread_id:
                continue
            for (task_id, idx), (task, channel, value, path) in inner.items():
                writes.append([
                    namespace,
                    checkpoint_id,
                    task_id,
                    idx,
                    channel,
                    [value[0], _b64(value[1])],
                    path,
                ])
        blobs = []
        for (owner, namespace, name, version), (kind, data) in self.blobs.items():
            if owner != thread_id:
                continue
            blobs.append([namespace, name, version, kind, _b64(data)])

        payload = json.dumps(
            {"storage": storage, "writes": writes, "blobs": blobs},
            ensure_ascii=False,
        )
        try:
            ttl = settings.redis_checkpoint_ttl_seconds
            if ttl and ttl > 0:
                self.client.set(self._key(thread_id), payload, ex=ttl)
            else:
                self.client.set(self._key(thread_id), payload)
        except Exception as exc:  # noqa: BLE001 —— 写入失败必须让请求失败，不能静默丢状态
            raise SessionUnavailableError(f"Redis checkpoint 写入失败：{exc}") from exc

    def refresh(self, thread_id: str) -> None:
        """从 Redis 强制刷新某个会话，用于会话锁获取后和 GET 读取。"""
        with self._thread_lock(thread_id):
            self._load_thread(thread_id)

    def get_tuple(self, config):
        thread_id = config["configurable"]["thread_id"]
        with self._thread_lock(thread_id):
            # 锁获取时会显式 refresh；正常图执行期间不重复做全量反序列化
            if thread_id not in self.storage:
                self._load_thread(thread_id)
            return super().get_tuple(config)

    def put(self, config, checkpoint, metadata, new_versions):
        thread_id = config["configurable"]["thread_id"]
        with self._thread_lock(thread_id):
            result = super().put(config, checkpoint, metadata, new_versions)
            self._save_thread(thread_id)
            return result

    def put_writes(self, config, writes, task_id, task_path=""):
        thread_id = config["configurable"]["thread_id"]
        with self._thread_lock(thread_id):
            super().put_writes(config, writes, task_id, task_path)
            self._save_thread(thread_id)

    def delete_thread(self, thread_id: str) -> None:
        with self._thread_lock(thread_id):
            super().delete_thread(thread_id)
            try:
                self.client.delete(self._key(thread_id))
            except Exception as exc:  # noqa: BLE001 —— 删除失败不影响业务
                logger.warning("Redis checkpoint 删除失败: {}", exc)
