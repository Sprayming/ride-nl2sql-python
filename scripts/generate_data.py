#!/usr/bin/env python3
"""电商订单售后（退款）运营数据模拟生成器。

生成与 app/nlsql/semantic/resources/semantic-model.json 完全对齐的三张 ADS 宽表：
- ads_order_day_metric      城市 × 渠道 × 日：成交单、成交额、退款单、退款额、下单买家
- ads_after_sale_day_metric 售后原因 × 城市 × 日：售后单量、审批通过量、退款金额
- ads_buyer_day_metric      买家 × 日：下单笔数、支付金额、退款金额、售后单量

随机数用 md5 摘要做种子，同样的参数重复执行结果完全一致，方便评测复现。

使用方式：
    python scripts/generate_data.py                      # 默认 2026-08-01 ~ 2026-10-08
    python scripts/generate_data.py --days 30 --end 2026-10-08
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from loguru import logger

from seed_ecommerce_db import DB_PATH, build


def main() -> int:
    parser = argparse.ArgumentParser(description="生成电商售后 ADS 演示数仓")
    parser.add_argument("--days", type=int, default=69, help="覆盖天数，默认 69（2026-08-01 起）")
    parser.add_argument("--end", type=str, default="2026-10-08", help="数据结束日，默认 2026-10-08")
    parser.add_argument("--db", type=str, default=str(DB_PATH), help="SQLite 输出路径")
    args = parser.parse_args()

    end = date.fromisoformat(args.end)
    start = end - timedelta(days=max(args.days, 1) - 1)

    path = Path(args.db)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    try:
        counts = build(conn, start=start, end=end)
    finally:
        conn.close()

    logger.info("数据已生成：{}（{} ~ {}）", path, start, end)
    for table, rows in counts.items():
        logger.info("  {}: {}", table, rows)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
