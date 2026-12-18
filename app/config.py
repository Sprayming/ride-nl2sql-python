from __future__ import annotations
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    # 数仓连接：默认读本地电商演示库 data/ecommerce_ops.db（sqlite）；
    # 需要连线上数仓时把 db_driver 改成 mysql 并配好账号
    db_driver: str = "sqlite"
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    db_name: str = "ecommerce_ops"
    db_user: str = "nl2sql_ro"
    db_password: str = "nl2sql_ro123"
    # 写入账号：仅授予 INSERT / UPDATE / DELETE，DDL 在数据库层也没有权限
    db_write_user: str = "nl2sql_rw"
    db_write_password: str = "nl2sql_rw123"

    # Redis：留空则回退本地锁 + SQLite checkpoint；配置后用于分布式锁与会话 checkpoint
    redis_url: str = ""
    redis_lock_ttl_ms: int = 30000
    redis_lock_wait_seconds: float = 3.0
    # 配置了 REDIS_URL 时是否允许 Redis 故障后降级到本地锁；生产建议 false（fail closed）
    redis_allow_local_fallback: bool = False
    # checkpoint 保留时间；0 表示不过期
    redis_checkpoint_ttl_seconds: int = 0
    # 执行/规划阶段卡住多久后判定为超时
    session_stale_seconds: float = 120.0

    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_model: str = "deepseek-chat"
    llm_temperature: float = 0.05
    # 用 response_format=json_object 约束模型输出；不支持时自动回退普通模式
    llm_json_mode: bool = True

    # NL2SQL 执行护栏：结果行数上限 + 单条查询超时（秒）
    sql_max_rows: int = 200
    sql_timeout_seconds: float = 5.0
    # 写入默认关闭；开启后仍需接口显式传 confirm=true，单次影响行数超限自动回滚
    sql_write_enabled: bool = False
    sql_write_max_affected_rows: int = 1000

    # 身份令牌：签名密钥只从环境变量注入，源码内不保留可用默认值
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 60
    # 浏览器跨域白名单，逗号分隔；只放行明确列出的来源
    cors_origins: str = "http://localhost:8001,http://127.0.0.1:8001"

    # 限流开关：生产默认开启；测试环境关闭，避免 TestClient 同 IP 密集调用被误限流
    rate_limit_enabled: bool = True

    debug: bool = True

    model_config = SettingsConfigDict(
        env_file=str(ENV_FILE),
        env_file_encoding="utf-8",
        extra="ignore",
    )


settings = Settings()
