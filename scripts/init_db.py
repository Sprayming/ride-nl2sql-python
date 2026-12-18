"""初始化电商售后演示数仓（SQLite）。

建表语句来自 data/schema_sqlite.sql，数据来自 scripts/seed_ecommerce_db.py，
两者与语义层 semantic-model.json 口径一致。库已存在且有钱数据时只补建缺失表，不重建。
"""

import os
import sqlite3
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from app.db.connection import DB_PATH, init_db  # noqa: E402

from seed_ecommerce_db import build  # noqa: E402


def _row_count(conn: sqlite3.Connection) -> int:
    try:
        return int(conn.execute("SELECT COUNT(*) FROM ads_order_day_metric").fetchone()[0])
    except sqlite3.Error:
        return 0


def seed() -> None:
    init_db()
    conn = sqlite3.connect(str(DB_PATH))
    try:
        if _row_count(conn) > 0:
            print(f"演示库已有数据，跳过重建: {DB_PATH}")
            return
        counts = build(conn)
    finally:
        conn.close()
    print(f"SQLite 演示库已就绪: {DB_PATH}")
    for table, rows in counts.items():
        print(f"  {table}: {rows}")


if __name__ == "__main__":
    seed()
