import pytest
from unittest.mock import patch, MagicMock
from app.nlsql.schema_parser import describe_tables
from app.nlsql.sql_executor import validate_sql, run_sql

class TestSchemaParser:
    """测试Schema解析器"""

    def test_schema_parser(self):
        """测试Schema解析器"""
        schema = describe_tables()
        # 测试返回的是字符串
        assert isinstance(schema, str)
        # 测试包含表信息
        assert "ads_order_day_metric" in schema or "after_sales" in schema or "buyers" in schema

class TestSQLValidator:
    """测试SQL验证器"""
    
    def test_validate_select_query(self):
        """测试验证SELECT查询"""
        sql = "SELECT * FROM ads_order_day_metric"
        assert validate_sql(sql) is True
    
    def test_validate_complex_select(self):
        """测试验证复杂SELECT查询"""
        sql = """
        SELECT b.city_name, COUNT(a.refund_orders) as refund_count
        FROM ads_buyer_day_metric b
        JOIN ads_order_day_metric a ON a.city_name = b.city_name
        WHERE a.dt >= DATE_SUB(NOW(), INTERVAL 30 DAY)
        GROUP BY b.city_name
        ORDER BY refund_count DESC
        LIMIT 10
        """
        assert validate_sql(sql) is True
    
    def test_reject_insert(self):
        """测试拒绝INSERT语句"""
        sql = "INSERT INTO buyers (buyer_level) VALUES ('test')"
        assert validate_sql(sql) is False
    
    def test_reject_update(self):
        """测试拒绝UPDATE语句"""
        sql = "UPDATE buyers SET buyer_level = 'test'"
        assert validate_sql(sql) is False
    
    def test_reject_delete(self):
        """测试拒绝DELETE语句"""
        sql = "DELETE FROM orders WHERE id = 1"
        assert validate_sql(sql) is False
    
    def test_reject_drop(self):
        """测试拒绝DROP语句"""
        sql = "DROP TABLE orders"
        assert validate_sql(sql) is False
    
    def test_reject_alter(self):
        """测试拒绝ALTER语句"""
        sql = "ALTER TABLE orders ADD COLUMN test VARCHAR(100)"
        assert validate_sql(sql) is False
    
    def test_reject_truncate(self):
        """测试拒绝TRUNCATE语句"""
        sql = "TRUNCATE TABLE orders"
        assert validate_sql(sql) is False
    
    def test_reject_create(self):
        """测试拒绝CREATE语句"""
        sql = "CREATE TABLE test (id INT)"
        assert validate_sql(sql) is False
    
    def test_case_insensitive(self):
        """测试大小写不敏感"""
        sql = "select * from ads_order_day_metric"
        assert validate_sql(sql) is True
        
        sql = "SELECT * FROM ads_order_day_metric"
        assert validate_sql(sql) is True
    
    def test_empty_sql(self):
        """测试空SQL"""
        sql = ""
        assert validate_sql(sql) is False
    
    def test_whitespace_only(self):
        """测试仅空白字符"""
        sql = "   \n\t  "
        assert validate_sql(sql) is False