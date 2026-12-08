from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
import re
import time
from loguru import logger

from app.config import settings


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """安全头中间件"""
    
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        
        # 添加安全头
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        # 现有静态页使用内嵌 script/style 与 onclick；仅放行内联代码，其他资源仍限同源
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; img-src 'self' data:"
        )
        
        return response


class RequestSizeLimitMiddleware(BaseHTTPMiddleware):
    """请求大小限制中间件"""
    
    def __init__(self, app, max_size: int = 1024 * 1024):  # 1MB
        super().__init__(app)
        self.max_size = max_size
    
    async def dispatch(self, request: Request, call_next):
        # 检查内容长度
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > self.max_size:
            return JSONResponse(
                status_code=413,
                content={"detail": "请求体过大"}
            )
        
        return await call_next(request)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """速率限制中间件。

    优先用 Redis 做固定窗口计数：多实例/多 worker 共享同一份计数，
    限流阈值在集群内才真正生效（内存方案各进程各记各的，阈值会被放大 N 倍）。
    Redis 未配置或出错时降级为进程内存计数，单进程仍有效、不拒全站请求。
    """

    def __init__(self, app, requests_per_minute: int = 60):
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.requests = {}  # 内存降级：IP -> [timestamp, ...]

    def _allow(self, client_ip: str, current_time: float) -> bool:
        """判断该 IP 本次请求是否放行。Redis 可用走 Redis，否则走内存。"""
        from app.nlsql.semantic.redis_runtime import get_redis

        client = get_redis()
        if client is not None:
            try:
                # 固定窗口：每分钟一个桶，INCR 计数，首次写入时设过期
                window = int(current_time // 60)
                key = f"ride:ratelimit:{client_ip}:{window}"
                count = client.incr(key)
                if count == 1:
                    client.expire(key, 60)
                return count <= self.requests_per_minute
            except Exception as exc:  # noqa: BLE001 —— Redis 故障不该拒掉全站请求
                logger.warning("Redis 限流失败，降级为内存限流: {}", exc)

        # 内存降级：清理过期记录后按分钟窗口判定
        if client_ip in self.requests:
            self.requests[client_ip] = [
                t for t in self.requests[client_ip]
                if current_time - t < 60
            ]
        else:
            self.requests[client_ip] = []

        if len(self.requests[client_ip]) >= self.requests_per_minute:
            return False
        self.requests[client_ip].append(current_time)
        return True

    async def dispatch(self, request: Request, call_next):
        # 限流可开关：测试/演示环境可关闭，避免同 IP 密集调用被误限流
        if not settings.rate_limit_enabled:
            return await call_next(request)
        client_ip = request.client.host
        if not self._allow(client_ip, time.time()):
            return JSONResponse(
                status_code=429,
                content={"detail": "请求过于频繁，请稍后再试"}
            )

        return await call_next(request)


class SQLInjectionMiddleware(BaseHTTPMiddleware):
    """SQL注入检测中间件"""
    
    DANGEROUS_PATTERNS = [
        r";\s*(DROP|ALTER|TRUNCATE|CREATE)\s+",
        r"UNION\s+ALL\s+SELECT",
        r"INTO\s+(OUTFILE|DUMPFILE)",
        r"LOAD_FILE\s*\(",
        r"BENCHMARK\s*\(",
        r"SLEEP\s*\(",
        r"WAITFOR\s+DELAY",
    ]
    
    async def dispatch(self, request: Request, call_next):
        # 只检查POST请求的JSON体
        if request.method == "POST" and request.headers.get("content-type") == "application/json":
            try:
                body = await request.body()
                body_str = body.decode("utf-8")
                
                # 检查危险模式
                for pattern in self.DANGEROUS_PATTERNS:
                    if re.search(pattern, body_str, re.IGNORECASE):
                        logger.warning("检测到潜在SQL注入: {}", body_str[:200])
                        return JSONResponse(
                            status_code=400,
                            content={"detail": "检测到潜在的恶意请求"}
                        )
            except Exception:
                pass
        
        return await call_next(request)