from __future__ import annotations
from openai import OpenAI
from app import llm_usage
from app.config import settings
from app.nlsql.schema_parser import describe_tables


SYSTEM_PROMPT = """
你是一个专业的 SQL 分析师。根据数据库 Schema 和用户问题，生成对应的 SQL 查询语句。

数据库表结构：
{table_schema}

规则：
1. 只生成 SELECT 查询，不生成 INSERT/UPDATE/DELETE
2. 中文别名加引号（MySQL 用反引号，SQLite 用双引号）
3. 涉及金额时保留两位小数
4. 涉及时间范围时优先使用最近30天
5. 返回格式：SQL + 一句话解释这个 SQL 在查什么
6. 只能使用上方实际 Schema 中存在的表和字段，不得沿用其他数据库的表名
7. 列别名禁止包含 `%` 与括号
8. **必须输出一条完整 SQL**，CTE/WITH 子句头部不能省略；外层 SELECT 引用的别名必须是内层 SELECT 真实定义过的
9. 一次只生成一条 SQL，不要把 WITH 子句头部留空或截断
""".strip()


def _dialect_rules() -> str:
    from app.db.connection import IS_PLATFORM_DB, is_mysql

    if is_mysql() or IS_PLATFORM_DB:
        # 真实数仓（MySQL 直连或本地只读快照）：方言不同，ADS 口径一致
        dialect_tip = (
            "当前数据库是 MySQL 8，使用 MySQL 语法，禁止 SQLite 的 date('now') 等写法。"
            if is_mysql()
            else "当前数据库是 SQLite，使用 SQLite 语法，禁止 CURDATE()、DATE_SUB()、NOW() 等 MySQL 函数。"
        )
        quote_tip = "反引号" if is_mysql() else "双引号"
        return f"""
{dialect_tip}
- ADS 表是预聚合宽表：完成订单量用 SUM(order_count)，成交额用 SUM(gmv)，不要假设存在 orders/drivers 等明细表。
- 城市字段是 city_name，券类型字段是 coupon_type，日期字段是 dt。
- 核销率用 SUM(coupon_used) / NULLIF(SUM(coupon_issued), 0)，客单价用 SUM(gmv) / NULLIF(SUM(order_count), 0)。
- 数据只覆盖 2026-08-01 至 2026-10-08，“最近 N 天”以 2026-10-08 为基准并包含首尾，不使用当前系统日期。
- 中文别名使用{quote_tip}；聚合查询必须带正确的 GROUP BY。
""".strip()
    return """
当前数据库是 SQLite，使用 SQLite 语法，禁止 CURDATE()、DATE_SUB()、NOW() 等 MySQL 函数。
订单状态字段 status 使用 completed/cancelled/refunded；中文别名使用单引号。
""".strip()


def generate_sql(question: str) -> tuple[str, str]:
    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
    table_schema = describe_tables()
    
    prompt = SYSTEM_PROMPT.format(table_schema=table_schema) + "\n\n" + _dialect_rules()
    
    response = client.chat.completions.create(
        model=settings.llm_model,
        messages=[
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"用户问题：{question}\n请生成 SQL 并解释。"},
        ],
        temperature=settings.llm_temperature,
    )
    llm_usage.record(getattr(response, "usage", None))
    
    content = response.choices[0].message.content
    lines = content.strip().split("\n")
    
    sql_lines = []
    explanation_lines = []
    in_sql = False
    for line in lines:
        if line.strip().upper().startswith("SELECT"):
            in_sql = True
        if in_sql and not line.strip().startswith("`"):
            sql_lines.append(line)
        elif not in_sql and not line.strip().startswith("`"):
            explanation_lines.append(line)
    
    sql = " ".join(sql_lines).strip()
    # 去掉模型附在 SQL 后的解释文字（分号 / ** 标记 / 中文"解释"字样之后全部丢弃）
    for marker in (";", "**", "解释", "说明", "注："):
        if marker in sql:
            sql = sql.split(marker)[0].strip()
    sql = sql.strip("`").strip()
    explanation = "\n".join(explanation_lines).strip()

    return sql, explanation
