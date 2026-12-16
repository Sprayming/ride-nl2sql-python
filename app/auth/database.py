import sqlite3
from pathlib import Path
from datetime import datetime
from typing import Optional, List
from loguru import logger
import hashlib
import secrets

from app.auth.models import ROLE_ADMIN, ROLE_ANALYST, ROLE_OPERATOR, ROLE_VIEWER


DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "users.db"

# 预置演示账号：老师/评审打开系统可直接登录
# 账号 / 密码 / 角色
DEFAULT_USERS = [
    ("admin", "admin@local", "Admin@123", "管理员", ROLE_ADMIN),
    ("analyst", "analyst@local", "Analyst@123", "分析师", ROLE_ANALYST),
    ("operator", "operator@local", "Operator@123", "运营", ROLE_OPERATOR),
    ("viewer", "viewer@local", "Viewer@123", "只读查看者", ROLE_VIEWER),
]


def get_user_db():
    """获取用户数据库连接"""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _row_to_user(row: sqlite3.Row) -> dict:
    """把数据库行转成用户字典（统一处理 role，兼容老数据）"""
    keys = set(row.keys())
    if "role" in keys and row["role"]:
        role = row["role"]
    else:
        # 老数据没有 role 列时，用 is_admin 兜底
        role = ROLE_ADMIN if row["is_admin"] else ROLE_VIEWER
    return {
        "id": row["id"],
        "username": row["username"],
        "email": row["email"],
        "full_name": row["full_name"],
        "role": role,
        "is_active": bool(row["is_active"]),
        "is_admin": bool(row["is_admin"]),
        "created_at": row["created_at"],
        "last_login": row["last_login"],
    }


def init_user_db():
    """初始化用户数据库表"""
    conn = get_user_db()
    cursor = conn.cursor()

    # 创建用户表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            email TEXT UNIQUE NOT NULL,
            hashed_password TEXT NOT NULL,
            full_name TEXT,
            role TEXT DEFAULT 'viewer',
            is_active BOOLEAN DEFAULT 1,
            is_admin BOOLEAN DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login TIMESTAMP
        )
    """)

    # 老库迁移：补 role 列（已存在会报错，捕获忽略）
    try:
        cursor.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'viewer'")
    except sqlite3.OperationalError:
        pass

    # 老数据兜底：把 is_admin=1 但 role 为空的账号标成 admin
    cursor.execute("UPDATE users SET role = 'admin' WHERE is_admin = 1 AND (role IS NULL OR role = '' OR role = 'viewer')")

    # 创建API密钥表
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS api_keys (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            api_key TEXT UNIQUE NOT NULL,
            name TEXT,
            is_active BOOLEAN DEFAULT 1,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_used TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users (id)
        )
    """)

    conn.commit()
    conn.close()
    seed_default_users()
    logger.info("用户数据库初始化完成")


def seed_default_users():
    """幂等创建预置演示账号：已存在则只补齐 role，不改密码"""
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        for username, email, pwd, full, role in DEFAULT_USERS:
            cursor.execute("SELECT id FROM users WHERE username = ?", (username,))
            if cursor.fetchone():
                # 已存在：只对齐 role 和 is_admin，密码不动（避免覆盖用户改过的密码）
                cursor.execute(
                    "UPDATE users SET role = ?, is_admin = ? WHERE username = ?",
                    (role, 1 if role == ROLE_ADMIN else 0, username),
                )
                continue
            hashed = hash_password(pwd)
            cursor.execute(
                "INSERT INTO users (username, email, hashed_password, full_name, is_active, is_admin, role) "
                "VALUES (?, ?, ?, ?, 1, ?, ?)",
                (username, email, hashed, full, 1 if role == ROLE_ADMIN else 0, role),
            )
        conn.commit()
        logger.info("预置账号初始化完成: {}", [u[0] for u in DEFAULT_USERS])
    except Exception as e:
        logger.error("预置账号初始化失败: {}", e)
        conn.rollback()
    finally:
        conn.close()


def hash_password(password: str) -> str:
    """哈希密码"""
    salt = secrets.token_hex(16)
    password_hash = hashlib.sha256((password + salt).encode()).hexdigest()
    return f"{salt}:{password_hash}"


def verify_password(password: str, hashed_password: str) -> bool:
    """验证密码"""
    try:
        salt, password_hash = hashed_password.split(":")
        return hashlib.sha256((password + salt).encode()).hexdigest() == password_hash
    except Exception:
        return False


def create_user(username: str, email: str, password: str, full_name: str = None, role: str = ROLE_VIEWER) -> Optional[dict]:
    """创建用户"""
    conn = get_user_db()
    cursor = conn.cursor()

    try:
        # 检查用户名是否已存在
        cursor.execute("SELECT id FROM users WHERE username = ?", (username,))
        if cursor.fetchone():
            return None

        # 检查邮箱是否已存在
        cursor.execute("SELECT id FROM users WHERE email = ?", (email,))
        if cursor.fetchone():
            return None

        # 创建用户
        hashed_password = hash_password(password)
        is_admin = 1 if role == ROLE_ADMIN else 0
        cursor.execute(
            "INSERT INTO users (username, email, hashed_password, full_name, is_active, is_admin, role) VALUES (?, ?, ?, ?, 1, ?, ?)",
            (username, email, hashed_password, full_name, is_admin, role)
        )
        conn.commit()

        user_id = cursor.lastrowid
        return {
            "id": user_id,
            "username": username,
            "email": email,
            "full_name": full_name,
            "role": role,
            "is_active": True,
            "is_admin": bool(is_admin),
            "created_at": datetime.now(),
            "last_login": None
        }
    except Exception as e:
        logger.error("创建用户失败: {}", e)
        conn.rollback()
        return None
    finally:
        conn.close()


def get_user_by_username(username: str) -> Optional[dict]:
    """根据用户名获取用户"""
    conn = get_user_db()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT * FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        return _row_to_user(row) if row else None
    finally:
        conn.close()


def get_user_by_id(user_id: int) -> Optional[dict]:
    """根据用户ID获取用户"""
    conn = get_user_db()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return _row_to_user(row) if row else None
    finally:
        conn.close()


def list_all_users() -> List[dict]:
    """列出所有用户（不含密码哈希）—— 管理员接口用"""
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT * FROM users ORDER BY id")
        return [_row_to_user(r) for r in cursor.fetchall()]
    finally:
        conn.close()


def count_active_admins(exclude_user_id: Optional[int] = None) -> int:
    """统计启用中的管理员数量，用于防止把最后一个 admin 降级/禁用/删除"""
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        if exclude_user_id is None:
            cursor.execute(
                "SELECT COUNT(*) FROM users WHERE role = ? AND is_active = 1",
                (ROLE_ADMIN,),
            )
        else:
            cursor.execute(
                "SELECT COUNT(*) FROM users WHERE role = ? AND is_active = 1 AND id != ?",
                (ROLE_ADMIN, exclude_user_id),
            )
        return int(cursor.fetchone()[0])
    finally:
        conn.close()


def update_user(
    user_id: int,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    full_name: Optional[str] = None,
) -> Optional[dict]:
    """更新用户角色 / 启停 / 姓名（None 表示不改），返回更新后的用户"""
    fields, params = [], []
    if role is not None:
        fields.append("role = ?")
        params.append(role)
        # role 是唯一权限来源，is_admin 只做兼容同步
        fields.append("is_admin = ?")
        params.append(1 if role == ROLE_ADMIN else 0)
    if is_active is not None:
        fields.append("is_active = ?")
        params.append(1 if is_active else 0)
    if full_name is not None:
        fields.append("full_name = ?")
        params.append(full_name)

    if not fields:
        return get_user_by_id(user_id)

    conn = get_user_db()
    cursor = conn.cursor()
    try:
        params.append(user_id)
        cursor.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", params)
        conn.commit()
        cursor.execute("SELECT * FROM users WHERE id = ?", (user_id,))
        row = cursor.fetchone()
        return _row_to_user(row) if row else None
    finally:
        conn.close()


def set_user_password(user_id: int, new_password: str) -> bool:
    """直接设置新密码（管理员重置用，不校验旧密码）"""
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE users SET hashed_password = ? WHERE id = ?",
            (hash_password(new_password), user_id),
        )
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        logger.error("重置密码失败: {}", e)
        conn.rollback()
        return False
    finally:
        conn.close()


def delete_user(user_id: int) -> bool:
    """删除用户及其 API 密钥"""
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM api_keys WHERE user_id = ?", (user_id,))
        cursor.execute("DELETE FROM users WHERE id = ?", (user_id,))
        conn.commit()
        return cursor.rowcount > 0
    except Exception as e:
        logger.error("删除用户失败: {}", e)
        conn.rollback()
        return False
    finally:
        conn.close()


def authenticate_user(username: str, password: str) -> Optional[dict]:
    """验证用户身份"""
    user = get_user_by_username(username)

    if not user:
        return None

    # 获取密码哈希
    conn = get_user_db()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT hashed_password FROM users WHERE username = ?", (username,))
        row = cursor.fetchone()
        if not row:
            return None

        if verify_password(password, row["hashed_password"]):
            # 更新最后登录时间
            cursor.execute(
                "UPDATE users SET last_login = CURRENT_TIMESTAMP WHERE username = ?",
                (username,)
            )
            conn.commit()
            return user
        return None
    finally:
        conn.close()


def create_api_key(user_id: int, name: str = None) -> Optional[str]:
    """创建API密钥"""
    conn = get_user_db()
    cursor = conn.cursor()

    try:
        api_key = f"rh_{secrets.token_hex(32)}"
        cursor.execute(
            "INSERT INTO api_keys (user_id, api_key, name) VALUES (?, ?, ?)",
            (user_id, api_key, name)
        )
        conn.commit()
        return api_key
    except Exception as e:
        logger.error("创建API密钥失败: {}", e)
        return None
    finally:
        conn.close()


def validate_api_key(api_key: str) -> Optional[int]:
    """验证API密钥，返回用户ID"""
    conn = get_user_db()
    cursor = conn.cursor()

    try:
        cursor.execute(
            "SELECT user_id FROM api_keys WHERE api_key = ? AND is_active = 1",
            (api_key,)
        )
        row = cursor.fetchone()

        if row:
            # 更新最后使用时间
            cursor.execute(
                "UPDATE api_keys SET last_used = CURRENT_TIMESTAMP WHERE api_key = ?",
                (api_key,)
            )
            conn.commit()
            return row["user_id"]
        return None
    finally:
        conn.close()


# 初始化数据库（模块加载时执行）
init_user_db()
