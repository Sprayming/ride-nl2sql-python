from fastapi import APIRouter, HTTPException, Depends, status
from loguru import logger

from app.auth.models import (
    UserCreate, UserLogin, UserResponse, UserPublic, Token, PasswordChange,
    UserUpdate, PasswordReset,
    ROLE_ADMIN, ROLES, ROLE_LABELS,
)
from app.auth.database import (
    create_user, get_user_by_username, get_user_by_id, authenticate_user,
    create_api_key, list_all_users, update_user, set_user_password,
    delete_user, count_active_admins,
)
from app.auth.jwt_handler import create_access_token
from app.auth.dependencies import get_current_user, get_current_active_user, require_roles
from app.security.validators import validate_api_key

router = APIRouter(prefix="/api/auth", tags=["Authentication"])


@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register_user(user: UserCreate):
    """用户注册"""
    try:
        # 创建用户
        new_user = create_user(
            username=user.username,
            email=user.email,
            password=user.password,
            full_name=user.full_name
        )
        
        if new_user is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="用户名或邮箱已存在"
            )
        
        return new_user
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error("用户注册失败: {}", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="注册失败，请稍后重试"
        )


@router.post("/login", response_model=Token)
async def login_user(user: UserLogin):
    """用户登录"""
    try:
        # 验证用户
        authenticated_user = authenticate_user(user.username, user.password)
        
        if authenticated_user is None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="用户名或密码错误",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # 被管理员禁用的账号不能登录（否则拿到 token 也只会处处 403）
        if not authenticated_user.get("is_active", False):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="账号已被禁用，请联系管理员",
            )
        
        # 创建访问令牌（把 role 也放进 payload，前端可直接读取）
        access_token = create_access_token(
            data={
                "sub": str(authenticated_user["id"]),
                "username": authenticated_user["username"],
                "role": authenticated_user.get("role"),
            }
        )

        return {
            "access_token": access_token,
            "token_type": "bearer",
            "expires_in": 3600,
            "role": authenticated_user.get("role"),
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error("用户登录失败: {}", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="登录失败，请稍后重试"
        )


@router.get("/me", response_model=UserResponse)
async def get_current_user_info(current_user: dict = Depends(get_current_user)):
    """获取当前用户信息"""
    return current_user


@router.post("/api-key", response_model=dict)
async def create_new_api_key(
    name: str = None,
    current_user: dict = Depends(get_current_active_user)
):
    """创建API密钥"""
    try:
        api_key = create_api_key(current_user["id"], name)
        
        if api_key is None:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="创建API密钥失败"
            )
        
        return {
            "api_key": api_key,
            "name": name,
            "message": "API密钥创建成功，请妥善保管"
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error("创建API密钥失败: {}", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="创建API密钥失败"
        )


@router.post("/change-password")
async def change_password(
    password_change: PasswordChange,
    current_user: dict = Depends(get_current_active_user)
):
    """修改密码"""
    from app.auth.database import verify_password, hash_password
    import sqlite3
    from pathlib import Path
    
    try:
        # 验证旧密码
        conn = sqlite3.connect(str(Path(__file__).resolve().parent.parent.parent / "data" / "users.db"))
        cursor = conn.cursor()
        
        cursor.execute(
            "SELECT hashed_password FROM users WHERE id = ?",
            (current_user["id"],)
        )
        row = cursor.fetchone()
        
        if not row or not verify_password(password_change.old_password, row[0]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="旧密码错误"
            )
        
        # 更新密码
        new_hashed_password = hash_password(password_change.new_password)
        cursor.execute(
            "UPDATE users SET hashed_password = ? WHERE id = ?",
            (new_hashed_password, current_user["id"])
        )
        conn.commit()
        conn.close()
        
        return {"message": "密码修改成功"}
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error("修改密码失败: {}", e)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="修改密码失败"
        )


@router.get("/users", response_model=list)
async def list_users(current_user: dict = Depends(require_roles(ROLE_ADMIN))):
    """列出所有用户（仅管理员）—— RBAC 权限演示接口。

    admin 登录可拿到完整用户列表；viewer / analyst 调用会返回 403。
    """
    return list_all_users()


# ===== 管理者后台：账号与权限管理（全部仅 admin）=====

@router.get("/roles")
async def list_roles(current_user: dict = Depends(require_roles(ROLE_ADMIN))):
    """角色字典，供管理后台渲染下拉框"""
    return [{"value": r, "label": ROLE_LABELS.get(r, r)} for r in ROLES]


@router.post("/users", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def admin_create_user(
    user: UserCreate,
    current_user: dict = Depends(require_roles(ROLE_ADMIN)),
):
    """管理员创建账号并直接指定角色"""
    if user.role not in ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"角色不合法，可选：{', '.join(ROLES)}",
        )

    new_user = create_user(
        username=user.username,
        email=user.email,
        password=user.password,
        full_name=user.full_name,
        role=user.role,
    )
    if new_user is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="用户名或邮箱已存在",
        )
    logger.info("管理员 {} 创建账号 {}（角色 {}）", current_user["username"], user.username, user.role)
    return new_user


@router.patch("/users/{user_id}", response_model=UserResponse)
async def admin_update_user(
    user_id: int,
    payload: UserUpdate,
    current_user: dict = Depends(require_roles(ROLE_ADMIN)),
):
    """管理员修改账号角色 / 启停状态 / 姓名"""
    target = get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    if payload.role is not None and payload.role not in ROLES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"角色不合法，可选：{', '.join(ROLES)}",
        )

    # 改自己会导致当前会话权限立刻变化，统一禁止，避免把自己锁在门外
    if user_id == current_user["id"] and (
        payload.role is not None or payload.is_active is not None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能修改当前登录账号的角色或状态",
        )

    demote = payload.role is not None and payload.role != ROLE_ADMIN
    deactivate = payload.is_active is False
    if target["role"] == ROLE_ADMIN and (demote or deactivate):
        if count_active_admins(exclude_user_id=user_id) == 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="至少要保留一个启用的管理员账号",
            )

    updated = update_user(
        user_id,
        role=payload.role,
        is_active=payload.is_active,
        full_name=payload.full_name,
    )
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    logger.info(
        "管理员 {} 修改账号 {}：role={} is_active={}",
        current_user["username"], target["username"], payload.role, payload.is_active,
    )
    return updated


@router.post("/users/{user_id}/password")
async def admin_reset_password(
    user_id: int,
    payload: PasswordReset,
    current_user: dict = Depends(require_roles(ROLE_ADMIN)),
):
    """管理员重置指定账号的密码（无需旧密码）"""
    target = get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    if not set_user_password(user_id, payload.new_password):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="密码重置失败，请稍后重试",
        )

    logger.info("管理员 {} 重置了账号 {} 的密码", current_user["username"], target["username"])
    return {"message": f"账号 {target['username']} 的密码已重置"}


@router.delete("/users/{user_id}")
async def admin_delete_user(
    user_id: int,
    current_user: dict = Depends(require_roles(ROLE_ADMIN)),
):
    """管理员删除账号"""
    if user_id == current_user["id"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能删除当前登录账号",
        )

    target = get_user_by_id(user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在")

    if target["role"] == ROLE_ADMIN and count_active_admins(exclude_user_id=user_id) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="至少要保留一个启用的管理员账号",
        )

    if not delete_user(user_id):
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="删除失败，请稍后重试",
        )

    logger.info("管理员 {} 删除了账号 {}", current_user["username"], target["username"])
    return {"message": f"账号 {target['username']} 已删除"}