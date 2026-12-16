"""RBAC 权限回归测试。

覆盖三层：
  1. 访问边界：未登录访问业务接口 → 401；白名单接口匿名可访问
  2. 角色拒绝：viewer 访问写/管理接口 → 403
  3. 角色层级：高角色自动覆盖低角色要求（operator 可过写入鉴权，analyst 可过多智能体）
"""
import pytest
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
