"""RBAC 权限回归测试。

覆盖三层：
  1. 访问边界：未登录访问业务接口 → 401；白名单接口匿名可访问
  2. 角色拒绝：viewer 访问写/管理接口 → 403
  3. 角色层级：高角色自动覆盖低角色要求（operator 可过写入鉴权，analyst 可过多智能体）
"""
import pytest
import uuid
from unittest.mock import patch
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

ACCOUNTS = {
    "admin": "Admin@123",
    "analyst": "Analyst@123",
    "operator": "Operator@123",
    "viewer": "Viewer@123",
}


def _token(username: str) -> str:
    resp = client.post(
        "/api/auth/login",
        json={"username": username, "password": ACCOUNTS[username]},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(username: str) -> dict:
    return {"Authorization": "Bearer " + _token(username)}


class TestAccessBoundary:
    """未登录一律 401（全量隔离的核心）"""

    def test_no_token_agent_status_401(self):
        assert client.get("/api/query/agent-status").status_code == 401

    def test_no_token_query_401(self):
        assert client.post("/api/query/multi-agent", json={"question": "x"}).status_code == 401

    def test_no_token_users_401(self):
        assert client.get("/api/auth/users").status_code == 401

    def test_login_returns_token_and_role(self):
        resp = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "Admin@123"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["access_token"]
        assert body["role"] == "admin"

    def test_login_wrong_password_401(self):
        resp = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "nope"},
        )
        assert resp.status_code == 401


class TestAnonymousWhitelist:
    """白名单接口允许匿名访问"""

    def test_health_public(self):
        assert client.get("/health").status_code == 200

    def test_openapi_public(self):
        assert client.get("/openapi.json").status_code == 200

    def test_login_page_public(self):
        assert client.get("/login").status_code == 200

    def test_index_page_public(self):
        # 首页 HTML 可加载（页面内 API 调用会被 401 拦截，前端再跳登录）
        assert client.get("/").status_code == 200


class TestViewerReadOnly:
    """viewer 只能读，写/管理操作全部 403"""

    def test_viewer_can_read_agent_status(self):
        assert client.get("/api/query/agent-status", headers=_auth("viewer")).status_code == 200

    def test_viewer_cannot_list_users(self):
        assert client.get("/api/auth/users", headers=_auth("viewer")).status_code == 403

    def test_viewer_cannot_write_sql(self):
        resp = client.post(
            "/api/query/write",
            headers=_auth("viewer"),
            json={"sql": "SELECT 1", "confirm": True},
        )
        assert resp.status_code == 403

    def test_viewer_cannot_rollback(self):
        resp = client.post(
            "/api/query/write/rollback",
            headers=_auth("viewer"),
            json={"audit_id": 1, "confirm": True},
        )
        assert resp.status_code == 403

    def test_viewer_cannot_multi_agent(self):
        resp = client.post(
            "/api/query/multi-agent",
            headers=_auth("viewer"),
            json={"question": "测试"},
        )
        assert resp.status_code == 403

    def test_viewer_cannot_delete_history(self):
        resp = client.delete("/api/history/1", headers=_auth("viewer"))
        assert resp.status_code == 403

    def test_viewer_cannot_cancel_task(self):
        resp = client.delete("/api/tasks/any", headers=_auth("viewer"))
        assert resp.status_code == 403

    def test_viewer_cannot_cleanup_tasks(self):
        resp = client.post("/api/tasks/cleanup", headers=_auth("viewer"))
        assert resp.status_code == 403


class TestRoleHierarchy:
    """高角色自动覆盖低角色权限要求"""

    def test_operator_passes_write_auth(self):
        # operator ≥ 写入要求；写功能默认关闭会返回业务 400，但绝不能是 403
        resp = client.post(
            "/api/query/write",
            headers=_auth("operator"),
            json={"sql": "SELECT 1", "confirm": True},
        )
        assert resp.status_code != 403

    @patch(
        "app.agent.orchestrator.multi_agent_orchestrator.process",
        return_value={
            "result": {}, "shared_context": {}, "agent_trace": {},
            "agents_used": [], "steps": [], "stage": "done",
        },
    )
    def test_analyst_passes_multi_agent_auth(self, _mock):
        # analyst ≥ 多智能体要求；mock 掉编排器避免真实 LLM 调用，鉴权通过即 200
        resp = client.post(
            "/api/query/multi-agent",
            headers=_auth("analyst"),
            json={"question": "测试"},
        )
        assert resp.status_code == 200

    def test_analyst_cannot_list_users(self):
        # analyst 仍低于 admin，用户列表应被拒
        assert client.get("/api/auth/users", headers=_auth("analyst")).status_code == 403

    def test_operator_cannot_cleanup(self):
        # cleanup 要求 admin，operator 应被拒
        assert client.post("/api/tasks/cleanup", headers=_auth("operator")).status_code == 403


class TestAdminFullAccess:
    def test_admin_can_list_users(self):
        resp = client.get("/api/auth/users", headers=_auth("admin"))
        assert resp.status_code == 200
        names = {u["username"] for u in resp.json()}
        assert {"admin", "analyst", "operator", "viewer"} <= names


class TestAdminUserManagement:
    """管理者后台接口：只有 admin 能建号/改角色/重置密码/删除"""

    @staticmethod
    def _payload(**overrides) -> dict:
        name = "t_user_" + uuid.uuid4().hex[:8]
        data = {
            "username": name,
            "email": name + "@example.com",
            "password": "Test@123",
            "full_name": "测试账号",
            "role": "viewer",
        }
        data.update(overrides)
        return data

    def test_non_admin_cannot_create_user(self):
        for username in ("analyst", "operator", "viewer"):
            resp = client.post("/api/auth/users", headers=_auth(username), json=self._payload())
            assert resp.status_code == 403, username
            assert "权限不足" in resp.json()["message"]

    def test_non_admin_cannot_patch_or_delete_user(self):
        users = client.get("/api/auth/users", headers=_auth("admin")).json()
        target_id = next(u["id"] for u in users if u["username"] == "viewer")

        for username in ("analyst", "operator", "viewer"):
            auth = _auth(username)
            assert client.patch(
                f"/api/auth/users/{target_id}", headers=auth, json={"role": "viewer"}
            ).status_code == 403
            assert client.post(
                f"/api/auth/users/{target_id}/password", headers=auth, json={"new_password": "Hack@123"}
            ).status_code == 403
            assert client.delete(f"/api/auth/users/{target_id}", headers=auth).status_code == 403

    def test_admin_roles_dictionary(self):
        resp = client.get("/api/auth/roles", headers=_auth("admin"))
        assert resp.status_code == 200
        values = {r["value"] for r in resp.json()}
        assert values == {"admin", "analyst", "operator", "viewer"}
        assert client.get("/api/auth/roles", headers=_auth("viewer")).status_code == 403

    def test_admin_full_user_lifecycle(self):
        admin = _auth("admin")
        payload = self._payload(role="viewer")
        created = client.post("/api/auth/users", headers=admin, json=payload)
        assert created.status_code == 201, created.text
        user_id = created.json()["id"]

        try:
            assert created.json()["role"] == "viewer"

            # 改角色：viewer → operator
            patched = client.patch(
                f"/api/auth/users/{user_id}", headers=admin, json={"role": "operator"}
            )
            assert patched.status_code == 200
            assert patched.json()["role"] == "operator"

            # 禁用后无法登录
            disabled = client.patch(
                f"/api/auth/users/{user_id}", headers=admin, json={"is_active": False}
            )
            assert disabled.status_code == 200
            assert disabled.json()["is_active"] is False
            assert client.post(
                "/api/auth/login",
                json={"username": payload["username"], "password": payload["password"]},
            ).status_code == 403

            # 重新启用 + 重置密码，新密码可登录
            assert client.patch(
                f"/api/auth/users/{user_id}", headers=admin, json={"is_active": True}
            ).status_code == 200
            reset = client.post(
                f"/api/auth/users/{user_id}/password",
                headers=admin,
                json={"new_password": "NewPass@123"},
            )
            assert reset.status_code == 200
            assert client.post(
                "/api/auth/login",
                json={"username": payload["username"], "password": "NewPass@123"},
            ).status_code == 200

            # 非法角色被拒
            assert client.patch(
                f"/api/auth/users/{user_id}", headers=admin, json={"role": "root"}
            ).status_code == 400
        finally:
            assert client.delete(f"/api/auth/users/{user_id}", headers=admin).status_code == 200

        names = {u["username"] for u in client.get("/api/auth/users", headers=admin).json()}
        assert payload["username"] not in names

    def test_cannot_modify_or_delete_self(self):
        admin = _auth("admin")
        users = client.get("/api/auth/users", headers=admin).json()
        admin_id = next(u["id"] for u in users if u["username"] == "admin")

        # 改自己的角色/状态会被拒，保证不会当场把自己锁在门外
        assert client.patch(
            f"/api/auth/users/{admin_id}", headers=admin, json={"role": "viewer"}
        ).status_code == 400
        assert client.delete(f"/api/auth/users/{admin_id}", headers=admin).status_code == 400

        # 只改姓名是允许的
        assert client.patch(
            f"/api/auth/users/{admin_id}", headers=admin, json={"full_name": "管理员"}
        ).status_code == 200

        # 改完 admin 仍在，管理员权限未受影响
        assert client.get("/api/auth/users", headers=admin).status_code == 200

    def test_duplicate_username_rejected(self):
        admin = _auth("admin")
        assert client.post(
            "/api/auth/users", headers=admin, json=self._payload(username="viewer", email="dup@example.com")
        ).status_code == 400

