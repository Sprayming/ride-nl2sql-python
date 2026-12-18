import pytest
import os
import sys
from pathlib import Path

# 添加项目根目录到Python路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from app.config import Settings


@pytest.fixture(autouse=True)
def _disable_rate_limit(monkeypatch):
    """测试用 TestClient 同 IP 密集调用，关闭全局限流避免互相误伤（生产默认开启）。

    限流的核心逻辑由 tests/test_ratelimit.py 直接测 _allow 覆盖，不依赖本开关。
    """
    monkeypatch.setattr("app.config.settings.rate_limit_enabled", False)

@pytest.fixture(scope="session")
def test_settings():
    """测试配置"""
    return Settings(
        db_host="127.0.0.1",
        db_port=3306,
        db_name="test_ecommerce_ops",
        db_user="root",
        db_password="",
        llm_api_key="test-key",
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-chat",
        llm_temperature=0.05,
        debug=True
    )

@pytest.fixture(scope="session")
def sample_question():
    """示例问题"""
    return "2026 年 9 月各售后原因的退款完成率是多少？"

@pytest.fixture(scope="session")
def sample_sql():
    """示例SQL"""
    return """
    SELECT 
        after_sale_reason,
        SUM(after_sale_orders) as after_sale_orders,
        SUM(approved_orders) as approved_orders,
        ROUND(SUM(approved_orders) * 1.0 / NULLIF(SUM(after_sale_orders), 0), 4) as refund_completion_rate
    FROM ads_after_sale_day_metric
    WHERE dt >= '2026-09-01' AND dt < '2026-10-01'
    GROUP BY after_sale_reason
    ORDER BY refund_completion_rate DESC
    """

@pytest.fixture(scope="session")
def sample_data():
    """示例数据"""
    return [
        {"after_sale_reason": "质量问题", "after_sale_orders": 1200, "approved_orders": 960, "refund_completion_rate": 0.8},
        {"after_sale_reason": "发货延迟", "after_sale_orders": 1100, "approved_orders": 825, "refund_completion_rate": 0.75},
        {"after_sale_reason": "不想要了", "after_sale_orders": 1000, "approved_orders": 700, "refund_completion_rate": 0.7},
    ]