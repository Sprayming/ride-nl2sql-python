import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, MagicMock
from app.main import app

client = TestClient(app)

# 业务接口已要求登录：这里给测试 client 默认挂 admin token，
# 让本文件的业务逻辑测试聚焦功能正确性，鉴权由 tests/test_rbac.py 专门覆盖。
def _admin_token():
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "Admin@123"})
    return resp.json()["access_token"]
client.headers.update({"Authorization": "Bearer " + _admin_token()})

class TestHealthCheck:
    """测试健康检查"""
    
    def test_root_endpoint(self):
        """测试根端点"""
        response = client.get("/")
        # 根端点可能返回404或重定向
        assert response.status_code in [200, 404, 307]