"""限流迁 Redis 的测试。

覆盖三条路径：
1. 内存降级（无 Redis / Redis 出错）——行为与原实现一致
2. Redis 固定窗口计数与限流
3. 多实例共享同一 Redis 计数（P2 的核心价值：集群限流才生效）
"""

import asyncio
import time
from unittest.mock import patch

from app.security.middleware import RateLimitMiddleware

_GET_REDIS = "app.nlsql.semantic.redis_runtime.get_redis"


class FakeRedis:
    """最小可用的 Redis 计数替身：只实现 incr / expire。"""

    def __init__(self):
        self.store = {}
        self.expirations = {}

    def incr(self, key):
        self.store[key] = self.store.get(key, 0) + 1
        return self.store[key]

    def expire(self, key, ttl):
        self.expirations[key] = ttl
        return True


def _mw(limit=3):
    return RateLimitMiddleware(app=None, requests_per_minute=limit)


class TestMemoryFallback:
    def test_no_redis_uses_memory(self):
        mw = _mw(limit=3)
        now = time.time()
        with patch(_GET_REDIS, return_value=None):
            assert mw._allow("1.1.1.1", now) is True
            assert mw._allow("1.1.1.1", now) is True
            assert mw._allow("1.1.1.1", now) is True
            assert mw._allow("1.1.1.1", now) is False  # 第 4 次超限

    def test_memory_window_expires(self):
        mw = _mw(limit=2)
        t0 = time.time()
        with patch(_GET_REDIS, return_value=None):
            assert mw._allow("2.2.2.2", t0) is True
            assert mw._allow("2.2.2.2", t0) is True
            assert mw._allow("2.2.2.2", t0) is False
            # 61 秒后窗口过期，重新放行
            assert mw._allow("2.2.2.2", t0 + 61) is True


class TestRedisPath:
    def test_redis_counts_and_limits(self):
        mw = _mw(limit=3)
        fake = FakeRedis()
        now = time.time()
        with patch(_GET_REDIS, return_value=fake):
            assert mw._allow("3.3.3.3", now) is True
            assert mw._allow("3.3.3.3", now) is True
            assert mw._allow("3.3.3.3", now) is True
            assert mw._allow("3.3.3.3", now) is False
        # 首次写入设置了 60s 过期
        assert any(ttl == 60 for ttl in fake.expirations.values())

    def test_redis_shared_across_instances(self):
        # 两个中间件实例共享同一 Redis → 计数叠加（集群限流生效的关键）
        fake = FakeRedis()
        now = time.time()
        mw1, mw2 = _mw(limit=3), _mw(limit=3)
        with patch(_GET_REDIS, return_value=fake):
            assert mw1._allow("4.4.4.4", now) is True
            assert mw1._allow("4.4.4.4", now) is True
            assert mw2._allow("4.4.4.4", now) is True   # 另一实例也计入同一桶
            assert mw2._allow("4.4.4.4", now) is False  # 共享计数，第 4 次被拒

    def test_redis_error_falls_back_to_memory(self):
        class BoomRedis:
            def incr(self, key):
                raise ConnectionError("redis down")

        mw = _mw(limit=2)
        now = time.time()
        with patch(_GET_REDIS, return_value=BoomRedis()):
            # Redis 报错 → 降级内存，不抛异常、正常限流
            assert mw._allow("5.5.5.5", now) is True
            assert mw._allow("5.5.5.5", now) is True
            assert mw._allow("5.5.5.5", now) is False


class _Req:
    def __init__(self, ip):
        self.client = type("C", (), {"host": ip})()


async def _ok(request):
    return "ok"


class TestDispatchSwitch:
    def test_dispatch_disabled_passthrough(self, monkeypatch):
        monkeypatch.setattr("app.config.settings.rate_limit_enabled", False)
        mw = _mw(limit=1)
        req = _Req("9.9.9.9")
        # 限流关闭：连续多次都直通，不计数
        assert asyncio.run(mw.dispatch(req, _ok)) == "ok"
        assert asyncio.run(mw.dispatch(req, _ok)) == "ok"

    def test_dispatch_enabled_limits(self, monkeypatch):
        monkeypatch.setattr("app.config.settings.rate_limit_enabled", True)
        mw = _mw(limit=1)
        req = _Req("8.8.8.8")
        with patch(_GET_REDIS, return_value=None):  # 走内存，结果确定
            assert asyncio.run(mw.dispatch(req, _ok)) == "ok"      # 第 1 次放行
            r2 = asyncio.run(mw.dispatch(req, _ok))                 # 第 2 次超限
            assert r2.status_code == 429
