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
        assert "drivers" in schema or "coupon_types" in schema or "ads_city_day_metric" in schema

class TestSQLValidator:
    """测试SQL验证器"""
    
    def test_validate_select_query(self):
        """测试验证SELECT查询"""
        sql = "SELECT * FROM drivers"
        assert validate_sql(sql) is True
    
    def test_validate_complex_select(self):
        """测试验证复杂SELECT查询"""
        sql = """
        SELECT d.name, COUNT(o.id) as order_count
        FROM drivers d
        JOIN orders o ON o.driver_id = d.id
        WHERE o.created_at >= DATE_SUB(NOW(), INTERVAL 30 DAY)
        GROUP BY d.id, d.name
        ORDER BY order_count DESC
        LIMIT 10
        """
        assert validate_sql(sql) is True
    
    def test_reject_insert(self):
        """测试拒绝INSERT语句"""
        sql = "INSERT INTO drivers (name) VALUES ('test')"
        assert validate_sql(sql) is False
    
    def test_reject_update(self):
        """测试拒绝UPDATE语句"""
        sql = "UPDATE drivers SET name = 'test'"
        assert validate_sql(sql) is False
    
    def test_reject_delete(self):
        """测试拒绝DELETE语句"""
        sql = "DELETE FROM drivers WHERE id = 1"
        assert validate_sql(sql) is False
    
    def test_reject_drop(self):
        """测试拒绝DROP语句"""
        sql = "DROP TABLE drivers"
        assert validate_sql(sql) is False
    
    def test_reject_alter(self):
        """测试拒绝ALTER语句"""
        sql = "ALTER TABLE drivers ADD COLUMN test VARCHAR(100)"
        assert validate_sql(sql) is False
    
    def test_reject_truncate(self):
        """测试拒绝TRUNCATE语句"""
        sql = "TRUNCATE TABLE drivers"
        assert validate_sql(sql) is False
    
    def test_reject_create(self):
        """测试拒绝CREATE语句"""
        sql = "CREATE TABLE test (id INT)"
        assert validate_sql(sql) is False
    
    def test_case_insensitive(self):
        """测试大小写不敏感"""
        sql = "select * from drivers"
        assert validate_sql(sql) is True
        
        sql = "SELECT * FROM drivers"
        assert validate_sql(sql) is True
    
    def test_empty_sql(self):
        """测试空SQL"""
        sql = ""
        assert validate_sql(sql) is False
    
    def test_whitespace_only(self):
        """测试仅空白字符"""
        sql = "   \n\t  "
        assert validate_sql(sql) is False