from __future__ import annotations
from fastapi import FastAPI, Depends
from fastapi.middleware.cors import CORSMiddleware
from contextlib import asynccontextmanager

from app.api import query, dashboard
from app.auth.dependencies import get_current_user
from app.config import settings

# 业务接口统一要求登录（RBAC 第一层：未登录 401）。
# 各 router 挂载时叠加此依赖；auth router 不挂（login/register 需匿名）。
_PROTECTED = dict(dependencies=[Depends(get_current_user)])
from app.security.middleware import (
    SecurityHeadersMiddleware,
    RequestSizeLimitMiddleware,
    RateLimitMiddleware,
    SQLInjectionMiddleware
)
from app.security.error_handlers import register_error_handlers
from app.monitoring.metrics import router as monitoring_router
from app.monitoring.middleware import MonitoringMiddleware, SlowRequestMiddleware, TraceMiddleware
from app.monitoring.trace import install_trace_logging


@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    # 启动时执行
    from app.db.connection import init_db
    init_db()
    from loguru import logger
    logger.info("应用启动完成")
    yield
    # 关闭时执行
    from loguru import logger
    logger.info("应用关闭")


app = FastAPI(
    title="Ride-Hailing Analytics System",
    version="0.5.0",
    description="基于多Agent协作的网约车智能数据分析系统",
    lifespan=lifespan,
    docs_url="/docs",
    redoc_url="/redoc",
    openapi_url="/openapi.json"
)

# 注册错误处理器
register_error_handlers(app)

# 日志带上请求级 trace id（未在请求内时为 "-"）
install_trace_logging()

# 添加监控中间件（最外层）
app.add_middleware(MonitoringMiddleware)
app.add_middleware(SlowRequestMiddleware, slow_threshold=2.0)

# 添加安全中间件
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RequestSizeLimitMiddleware, max_size=1024 * 1024)  # 1MB
app.add_middleware(RateLimitMiddleware, requests_per_minute=60)
app.add_middleware(SQLInjectionMiddleware)

# 添加CORS中间件：只放行白名单来源，避免 "*" 与 allow_credentials 同时开启
_cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 添加 trace 中间件（最后注册 = 最外层），让其余中间件的日志都带同一个 trace_id
app.add_middleware(TraceMiddleware)

# 注册路由
app.include_router(query.router, **_PROTECTED)
app.include_router(dashboard.router, **_PROTECTED)
app.include_router(monitoring_router, **_PROTECTED)

# 语义 NL2SQL 路由：受控计划 + 人工确认（失败不影响主链路）
try:
    from app.api import nlsql
    app.include_router(nlsql.router, **_PROTECTED)
except ImportError as exc:
    logger.warning("语义 NL2SQL 路由未启用: {}", exc)

# 查询历史路由（可选，根据需求启用）
try:
    from app.api import history
    app.include_router(history.router, **_PROTECTED)
except ImportError:
    pass

# 任务路由（可选，根据需求启用）
try:
    from app.api import tasks
    app.include_router(tasks.router, **_PROTECTED)
except ImportError:
    pass

# 认证路由（可选，根据需求启用）
try:
    from app.api import auth
    app.include_router(auth.router)
except ImportError:
    pass

# 报告路由（可选，根据需求启用）
try:
    from app.api import report
    app.include_router(report.router, **_PROTECTED)
except ImportError:
    pass

# 异常检测路由（可选，根据需求启用）
try:
    from app.api import anomaly
    app.include_router(anomaly.router, **_PROTECTED)
except ImportError:
    pass

# 静态文件服务
from fastapi.staticfiles import StaticFiles
import os

static_dir = os.path.join(os.path.dirname(__file__), "static")
if os.path.exists(static_dir):
    app.mount("/static", StaticFiles(directory=static_dir), name="static")


@app.get("/health", tags=["Root"])
async def health():
    """与 Java 版一致的存活探针；详细指标在 /api/monitoring/health。"""
    return {"status": "ok"}


@app.get("/", tags=["Root"])
async def root():
    """首页固定为分析与报告工作台；问数页在 /nlsql，仪表盘在 /dashboard。"""
    from fastapi.responses import FileResponse

    static_file = os.path.join(os.path.dirname(__file__), "static", "analysis.html")
    if os.path.exists(static_file):
        return FileResponse(
            static_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    return {
        "message": "Ride-Hailing Analytics System API",
        "version": "0.1.0",
        "docs": "/docs",
    }


@app.get("/login", tags=["Root"])
async def login_page():
    """登录页（预置管理员账号，评审/老师可直接登录）"""
    from fastapi.responses import FileResponse
    static_file = os.path.join(os.path.dirname(__file__), "static", "login.html")
    if os.path.exists(static_file):
        return FileResponse(static_file, headers={"Cache-Control": "no-cache, no-store, must-revalidate"})
    return {"message": "login.html not found"}


@app.get("/nlsql", tags=["Root"])
async def nlsql_page():
    """Java 风格问数工作台：语义计划 + 人工确认 + 结果下载。"""
    from fastapi.responses import FileResponse

    static_file = os.path.join(os.path.dirname(__file__), "static", "nlsql.html")
    if os.path.exists(static_file):
        return FileResponse(
            static_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return {"message": "nlsql.html not found"}


@app.get("/analysis", tags=["Root"])
async def analysis_page():
    """AnalysisAgent + ReportAgent 分析与报告工作台。"""
    from fastapi.responses import FileResponse

    static_file = os.path.join(os.path.dirname(__file__), "static", "analysis.html")
    if os.path.exists(static_file):
        return FileResponse(
            static_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return {"message": "analysis.html not found"}


@app.get("/dashboard", tags=["Root"])
async def dashboard_page():
    """数据分析仪表盘（次级页）"""
    from fastapi.responses import FileResponse

    static_file = os.path.join(os.path.dirname(__file__), "static", "index.html")
    if os.path.exists(static_file):
        return FileResponse(
            static_file,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )

    return {"message": "index.html not found"}


@app.get("/apiview", tags=["Root"])
async def api_view():
    """离线版 API 文档（不依赖外网 CDN，WorkBuddy 预览面板可用）"""
    from fastapi.responses import FileResponse
    f = os.path.join(os.path.dirname(__file__), "static", "apidocs.html")
    if os.path.exists(f):
        return FileResponse(
            f,
            headers={"Cache-Control": "no-cache, no-store, must-revalidate"},
        )
    return {"message": "apidocs.html not found"}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app.main:app", host="127.0.0.1", port=8001, reload=True)
