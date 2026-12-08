from datetime import datetime, timedelta
from typing import Optional
import secrets
from jose import JWTError, jwt
from passlib.context import CryptContext
from loguru import logger

from app.config import settings

# 密码上下文
pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")

# JWT 配置：签名密钥来自环境变量，缺失时生成本次进程的临时密钥
_secret = (settings.jwt_secret or "").strip()
if not _secret:
    _secret = secrets.token_urlsafe(48)
    logger.warning(
        "未配置 JWT_SECRET，已生成本次进程的临时密钥：服务重启后既有令牌全部失效，部署前请写入 .env"
    )
SECRET_KEY = _secret
ALGORITHM = settings.jwt_algorithm
ACCESS_TOKEN_EXPIRE_MINUTES = settings.jwt_expire_minutes


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    """创建访问令牌"""
    to_encode = data.copy()
    
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    
    to_encode.update({"exp": expire})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    
    return encoded_jwt


def verify_token(token: str) -> Optional[dict]:
    """验证令牌"""
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except JWTError as e:
        logger.warning("Token验证失败: {}", e)
        return None


def get_token_data(token: str) -> Optional[dict]:
    """获取令牌数据"""
    payload = verify_token(token)
    if payload is None:
        return None
    
    user_id = payload.get("sub")
    username = payload.get("username")
    
    if user_id is None:
        return None
    
    return {
        "user_id": int(user_id),
        "username": username
    }


def hash_password(password: str) -> str:
    """哈希密码"""
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    """验证密码"""
    return pwd_context.verify(plain_password, hashed_password)