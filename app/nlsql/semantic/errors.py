"""语义会话的共享异常，避免 Redis 锁与工作流之间循环依赖。"""


class SessionConflictError(RuntimeError):
    """确认卡已失效 / 会话正在处理或已结束（HTTP 409）。"""


class SessionLockTimeout(SessionConflictError):
    """等待会话锁超时；对外同样返回 409。"""


class SessionStateError(RuntimeError):
    """动作与当前卡片类型不匹配（HTTP 400）。"""


class SessionUnavailableError(RuntimeError):
    """Redis 等共享状态不可用；配置为 fail closed 时返回 503。"""
