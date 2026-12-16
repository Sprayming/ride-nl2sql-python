from pydantic import BaseModel, Field, EmailStr
from typing import Optional, List
from datetime import datetime


# ===== 角色定义（RBAC）=====
# 权限从高到低：admin > analyst > operator > viewer
ROLE_ADMIN = "admin"
ROLE_ANALYST = "analyst"
ROLE_OPERATOR = "operator"
ROLE_VIEWER = "viewer"
ROLES = [ROLE_ADMIN, ROLE_ANALYST, ROLE_OPERATOR, ROLE_VIEWER]
# 角色层级：高角色自动拥有低角色的权限
ROLE_LEVEL = {ROLE_VIEWER: 1, ROLE_OPERATOR: 2, ROLE_ANALYST: 3, ROLE_ADMIN: 4}
ROLE_LABELS = {
    ROLE_ADMIN: "管理员",
    ROLE_ANALYST: "分析师",
    ROLE_OPERATOR: "运营",
    ROLE_VIEWER: "只读查看者",
}


class UserCreate(BaseModel):
    """用户创建模型"""
    username: str = Field(..., min_length=3, max_length=50, description="用户名")
    email: EmailStr = Field(..., description="邮箱地址")
    password: str = Field(..., min_length=6, max_length=100, description="密码")
    full_name: Optional[str] = Field(None, max_length=100, description="全名")
    role: str = Field(ROLE_VIEWER, description=f"角色: {', '.join(ROLES)}")


class UserLogin(BaseModel):
    """用户登录模型"""
    username: str = Field(..., description="用户名")
    password: str = Field(..., description="密码")


class UserResponse(BaseModel):
    """用户响应模型"""
    id: int
    username: str
    email: str
    full_name: Optional[str]
    role: str
    is_active: bool
    is_admin: bool
    created_at: datetime
    last_login: Optional[datetime]


class UserPublic(BaseModel):
    """用户公开信息（列表展示用，不含敏感字段）"""
    id: int
    username: str
    email: str
    full_name: Optional[str]
    role: str
    is_active: bool
    created_at: Optional[datetime] = None
    last_login: Optional[datetime] = None


class Token(BaseModel):
    """JWT Token模型"""
    access_token: str
    token_type: str = "bearer"
    expires_in: int = 3600  # 1小时
    role: Optional[str] = None


class TokenData(BaseModel):
    """Token数据模型"""
    user_id: Optional[int] = None
    username: Optional[str] = None
    role: Optional[str] = None


class PasswordChange(BaseModel):
    """密码修改模型"""
    old_password: str = Field(..., description="旧密码")
    new_password: str = Field(..., min_length=6, max_length=100, description="新密码")


class UserUpdate(BaseModel):
    """管理员修改用户信息（字段为 None 表示不改）"""
    role: Optional[str] = Field(None, description=f"角色: {', '.join(ROLES)}")
    is_active: Optional[bool] = Field(None, description="是否启用")
    full_name: Optional[str] = Field(None, max_length=100, description="全名")


class PasswordReset(BaseModel):
    """管理员重置他人密码"""
    new_password: str = Field(..., min_length=6, max_length=100, description="新密码")
