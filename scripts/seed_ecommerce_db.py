"""生成电商退款运营演示数仓（SQLite）：data/ecommerce_ops.db。

六张 ADS 宽表，口径与 app/nlsql/semantic/resources/semantic-model.json 完全一致：
  ads_order_day_metric      城市 × 渠道 × 日：成交单、成交额、退款单、退款额、下单买家
  ads_after_sale_day_metric 售后原因 × 城市 × 日：售后单量、审批通过量、退款金额
  ads_buyer_day_metric      买家 × 日：下单笔数、支付金额、退款金额、售后单量
  ads_goods_day_metric      城市 × 品类 × 运费区 × 日：实物/权益卡单量、商品金额、运费、GMV、退款
  ads_mall_category_day     城市 × 品类 × 日：品类 GMV、商城 GMV、单量、退款金额
  ads_card_refund_day_metric 城市 × 日：权益卡退款申请量、通过量、核销后拒退量、退款金额

两条业务规则在造数阶段就写死，并被 validate() 兜底校验：
1. 实物运费：江浙沪（上海/江苏/浙江，按收货省份判定）包邮，运费恒为 0；
   偏远地区（新疆/西藏/青海/内蒙古/宁夏/甘肃/海南）首重 18 元、续重 8 元/kg；
   其余地区首重 6 元、续重 2 元/kg；续重整公斤向上取整，所以非包邮区运费必 > 0。
2. 权益卡核销后不可退款：通过量只来自「未核销」的申请，已核销申请一律被拒
   （reject_reason=CARD_REDEEMED_NOT_REFUNDABLE），对应量记在 redeemed_reject_cnt。

数据范围固定 2026-08-01 ~ 2026-10-08，随机数用 md5 摘要做种子，保证每次重建一致。

用法（项目根目录）：
    python scripts/seed_ecommerce_db.py            # 重建
    python scripts/seed_ecommerce_db.py --keep     # 已存在则跳过
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "ecommerce_ops.db"

START = date(2026, 8, 1)
END = date(2026, 10, 8)

CITIES = ["北京市", "上海市", "天津市", "重庆市", "成都市", "杭州市", "临沂市", "深圳市"]
CHANNELS = ["APP", "小程序", "H5"]
AFTER_SALE_REASONS = ["质量问题", "发货延迟", "不想要了", "少件漏发", "空包裹"]
BUYER_LEVELS = ["普通", "银卡", "金卡", "黑卡"]

# 商城品类：virtual=虚拟权益（免佣卡、飞涨卡），physical=汽车周边实物（玻璃水、毛巾、支架、机油）
CATEGORIES = ["virtual", "physical"]
# 运费区：free=江浙沪包邮，normal=其余地区，remote=偏远地区
FREIGHT_ZONES = ["free", "normal", "remote"]
# 运费价目：首重价 + 续重价（元/kg）；包邮区一律 0，非包邮区续重整公斤向上取整
FREIGHT_PRICE = {
    "free": (0.0, 0.0),
    "normal": (6.0, 2.0),
    "remote": (18.0, 8.0),
}
FREE_PROVINCES = {"上海市", "江苏省", "浙江省"}
REMOTE_PROVINCES = {"新疆维吾尔自治区", "西藏自治区", "青海省", "内蒙古自治区", "宁夏回族自治区", "甘肃省", "海南省"}
# 城市 → 收货省份（判定包邮/偏远用省份，不用城市名本身）
CITY_PROVINCE = {
    "北京市": "北京市",
    "上海市": "上海市",
    "天津市": "天津市",
    "重庆市": "重庆市",
    "成都市": "四川省",
    "杭州市": "浙江省",
    "临沂市": "山东省",
    "深圳市": "广东省",
}
# 各城市订单落到三个运费区的比例（free, normal, remote）：
# 江浙沪城市包邮占比高，其余城市以普通区为主，偏远区只占小头但必须真实出单。
CITY_ZONE_MIX = {
    "上海市": (0.62, 0.32, 0.06),
    "杭州市": (0.66, 0.28, 0.06),
    "深圳市": (0.22, 0.70, 0.08),
    "北京市": (0.20, 0.72, 0.08),
    "天津市": (0.24, 0.68, 0.08),
    "临沂市": (0.30, 0.60, 0.10),
    "成都市": (0.16, 0.74, 0.10),
    "重庆市": (0.18, 0.72, 0.10),
}


# 城市规模系数：一线城市单量大、退款率相近，用来让各城市数据有区分度
CITY_WEIGHT = {
    "北京市": 1.35,
    "上海市": 1.30,
    "深圳市": 1.20,
    "杭州市": 1.05,
    "成都市": 0.95,
    "天津市": 0.80,
    "重庆市": 0.85,
    "临沂市": 0.55,
}

SCHEMA_SQL = """
DROP TABLE IF EXISTS ads_order_day_metric;
DROP TABLE IF EXISTS ads_after_sale_day_metric;
DROP TABLE IF EXISTS ads_buyer_day_metric;
DROP TABLE IF EXISTS ads_goods_day_metric;
DROP TABLE IF EXISTS ads_mall_category_day;
DROP TABLE IF EXISTS ads_card_refund_day_metric;

CREATE TABLE ads_order_day_metric (
    dt            TEXT NOT NULL,
    city_name     TEXT NOT NULL,
    channel       TEXT NOT NULL,
    order_count   INTEGER NOT NULL,
    gmv           REAL NOT NULL,
    avg_order_amount REAL NOT NULL,
    refund_orders INTEGER NOT NULL,
    refund_amount REAL NOT NULL,
    active_buyers INTEGER NOT NULL,
    PRIMARY KEY (dt, city_name, channel)
);

CREATE TABLE ads_after_sale_day_metric (
    dt                TEXT NOT NULL,
    city_name         TEXT NOT NULL,
    after_sale_reason TEXT NOT NULL,
    after_sale_orders INTEGER NOT NULL,
    approved_orders   INTEGER NOT NULL,
    refund_amount     REAL NOT NULL,
    PRIMARY KEY (dt, city_name, after_sale_reason)
);

CREATE TABLE ads_buyer_day_metric (
    dt               TEXT NOT NULL,
    buyer_id         TEXT NOT NULL,
    city_name        TEXT NOT NULL,
    buyer_level      TEXT NOT NULL,
    order_count      INTEGER NOT NULL,
    pay_amount       REAL NOT NULL,
    refund_amount    REAL NOT NULL,
    after_sale_orders INTEGER NOT NULL,
    PRIMARY KEY (dt, buyer_id)
);

-- 品类 × 运费区 × 城市 × 日：实物与权益卡的成交、运费、退款拆分
CREATE TABLE ads_goods_day_metric (
    dt             TEXT NOT NULL,
    city_name      TEXT NOT NULL,
    category       TEXT NOT NULL,
    freight_zone   TEXT NOT NULL,
    order_count    INTEGER NOT NULL,
    goods_amount   REAL NOT NULL,
    freight_income REAL NOT NULL,
    gmv            REAL NOT NULL,
    refund_orders  INTEGER NOT NULL,
    refund_amount  REAL NOT NULL,
    PRIMARY KEY (dt, city_name, category, freight_zone)
);

-- 品类 × 城市 × 日：同一城市日各品类 gmv 之和 = mall_gmv
CREATE TABLE ads_mall_category_day (
    dt            TEXT NOT NULL,
    city_name     TEXT NOT NULL,
    category      TEXT NOT NULL,
    gmv           REAL NOT NULL,
    mall_gmv      REAL NOT NULL,
    order_count   INTEGER NOT NULL,
    refund_amount REAL NOT NULL,
    PRIMARY KEY (dt, city_name, category)
);

-- 城市 × 日：权益卡退款申请（已核销必须被拒，不计入通过量）
CREATE TABLE ads_card_refund_day_metric (
    dt                  TEXT NOT NULL,
    city_name           TEXT NOT NULL,
    apply_cnt           INTEGER NOT NULL,
    approved_cnt        INTEGER NOT NULL,
    redeemed_reject_cnt INTEGER NOT NULL,
    refund_amount       REAL NOT NULL,
    apply_amount        REAL NOT NULL,
    PRIMARY KEY (dt, city_name)
);

CREATE INDEX idx_order_day_city ON ads_order_day_metric(city_name, dt);
CREATE INDEX idx_after_sale_day_city ON ads_after_sale_day_metric(city_name, dt);
CREATE INDEX idx_buyer_day_city ON ads_buyer_day_metric(city_name, dt);
CREATE INDEX idx_goods_day_city ON ads_goods_day_metric(city_name, dt);
CREATE INDEX idx_mall_category_day_city ON ads_mall_category_day(city_name, dt);
CREATE INDEX idx_card_refund_day_city ON ads_card_refund_day_metric(city_name, dt);
"""


def _rand(*parts: str) -> float:
    """0~1 之间的确定性伪随机数。"""
    digest = hashlib.md5("|".join(parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16) / 0xFFFFFFFF


def _dates(start: date = START, end: date = END):
    current = start
    while current <= end:
        yield current
        current += timedelta(days=1)


def freight_income(zone: str, order_count: int, parcel_kg: float) -> float:
    """按运费规则算运费：包邮区恒 0；其他区首重 + 续重（整公斤向上取整）。"""
    first_price, extra_price = FREIGHT_PRICE[zone]
    if first_price == 0 and extra_price == 0:
        return 0.0
    extra_kg = max(0, math.ceil(parcel_kg - 1))
    return round(order_count * (first_price + extra_kg * extra_price), 2)


def build(conn: sqlite3.Connection, *, start: date = START, end: date = END) -> dict[str, int]:
    conn.executescript(SCHEMA_SQL)

    order_rows = []
    after_sale_rows = []
    buyer_rows = []
    goods_rows = []
    mall_rows = []
    card_rows = []
    buyer_seq = 0

    for day in _dates(start, end):
        dt = day.isoformat()
        weekend_boost = 1.18 if day.weekday() >= 5 else 1.0
        for city in CITIES:
            weight = CITY_WEIGHT[city]
            for channel in CHANNELS:
                noise = _rand(dt, city, channel)
                channel_weight = {"APP": 1.0, "小程序": 0.72, "H5": 0.41}[channel]
                order_count = int(round(180 * weight * channel_weight * weekend_boost * (0.85 + noise * 0.3)))
                avg_amount = round(88 + _rand(dt, city, channel, "price") * 62, 2)
                gmv = round(order_count * avg_amount, 2)
                refund_ratio = 0.035 + _rand(dt, city, channel, "refund") * 0.05
                refund_orders = int(round(order_count * refund_ratio))
                refund_amount = round(refund_orders * avg_amount * 0.92, 2)
                active_buyers = max(1, int(round(order_count * (0.72 + _rand(dt, city, channel, "buyer") * 0.16))))
                order_rows.append(
                    (dt, city, channel, order_count, gmv, avg_amount, refund_orders, refund_amount, active_buyers)
                )

            # 售后表：城市场景按原因拆分
            total_refund_orders = sum(
                row[6] for row in order_rows if row[0] == dt and row[1] == city
            )
            total_refund_amount = sum(
                row[7] for row in order_rows if row[0] == dt and row[1] == city
            )
            weights = [
                0.30 + _rand(dt, city, reason) * 0.12 for reason in AFTER_SALE_REASONS
            ]
            weight_sum = sum(weights)
            for reason, reason_weight in zip(AFTER_SALE_REASONS, weights):
                after_sale_orders = max(0, int(round(total_refund_orders * reason_weight / weight_sum)))
                approved_orders = int(round(after_sale_orders * (0.62 + _rand(dt, city, reason, "ok") * 0.3)))
                reason_amount = round(total_refund_amount * reason_weight / weight_sum, 2)
                after_sale_rows.append(
                    (dt, city, reason, after_sale_orders, approved_orders, reason_amount)
                )

            # 买家表：每位城市每天 12 位买家，分层按消费额
            for index in range(12):
                buyer_seq += 1
                buyer_id = f"B{buyer_seq:07d}"
                order_cnt = 1 + int(_rand(dt, city, str(index), "cnt") * 3)
                pay_amount = round(order_cnt * (78 + _rand(dt, city, str(index), "amt") * 90), 2)
                level_index = int(_rand(dt, city, str(index), "lv") * len(BUYER_LEVELS))
                refund_amt = round(pay_amount * _rand(dt, city, str(index), "rf") * 0.08, 2)
                buyer_rows.append(
                    (dt, buyer_id, city, BUYER_LEVELS[level_index], order_cnt, pay_amount, refund_amt, order_cnt - 1 if order_cnt > 1 else 0)
                )

            # 品类 × 运费区：实物按收货省份落三个运费区，权益卡是虚拟商品只落包邮口径
            city_goods = []
            for category in CATEGORIES:
                zones = ["free"] if category == "virtual" else FREIGHT_ZONES
                for zone in zones:
                    noise = _rand(dt, city, category, zone)
                    base = 160.0 * weight * weekend_boost * (0.85 + noise * 0.3)
                    if category == "physical":
                        share = CITY_ZONE_MIX[city][FREIGHT_ZONES.index(zone)]
                        goods_orders = max(1, int(round(base * share)))
                        unit_price = round(18 + _rand(dt, city, category, zone, "price") * 62, 2)
                        parcel_kg = 1.0 + _rand(dt, city, category, zone, "kg") * 3.0
                        freight = freight_income(zone, goods_orders, parcel_kg)
                        refund_ratio = 0.045 + _rand(dt, city, category, zone, "refund") * 0.04
                    else:
                        goods_orders = max(1, int(round(base * 0.9)))
                        unit_price = round(30 + _rand(dt, city, category, zone, "price") * 170, 2)
                        freight = 0.0  # 虚拟权益卡没有实物运费
                        refund_ratio = 0.02 + _rand(dt, city, category, zone, "refund") * 0.03
                    goods_amount = round(goods_orders * unit_price, 2)
                    goods_gmv = round(goods_amount + freight, 2)
                    goods_refund_orders = int(round(goods_orders * refund_ratio))
                    goods_refund_amount = round(goods_refund_orders * unit_price * 0.9, 2)
                    row = (
                        dt, city, category, zone, goods_orders, goods_amount,
                        freight, goods_gmv, goods_refund_orders, goods_refund_amount,
                    )
                    goods_rows.append(row)
                    city_goods.append(row)

            # 品类日汇总：同一城市日各品类 gmv 之和严格等于 mall_gmv
            category_gmv = {
                category: round(sum(row[7] for row in city_goods if row[2] == category), 2)
                for category in CATEGORIES
            }
            mall_gmv = round(sum(category_gmv.values()), 2)
            for category in CATEGORIES:
                subset = [row for row in city_goods if row[2] == category]
                mall_rows.append(
                    (
                        dt, city, category, category_gmv[category], mall_gmv,
                        sum(row[4] for row in subset),
                        round(sum(row[9] for row in subset), 2),
                    )
                )

            # 权益卡退款：已核销的申请一律被拒，只有未核销的申请可能通过并产生退款金额
            card_orders = next(row[4] for row in city_goods if row[2] == "virtual")
            apply_cnt = max(1, int(round(card_orders * (0.05 + _rand(dt, city, "card", "apply") * 0.04))))
            card_price = round(45 + _rand(dt, city, "card", "price") * 120, 2)
            redeemed_reject = min(
                apply_cnt,
                int(round(apply_cnt * (0.15 + _rand(dt, city, "card", "reject") * 0.10))),
            )
            un_redeemed = apply_cnt - redeemed_reject
            approved = min(
                un_redeemed,
                int(round(un_redeemed * (0.55 + _rand(dt, city, "card", "approve") * 0.20))),
            )
            card_rows.append(
                (
                    dt, city, apply_cnt, approved, redeemed_reject,
                    round(approved * card_price, 2), round(apply_cnt * card_price, 2),
                )
            )

    conn.executemany(
        "INSERT INTO ads_order_day_metric VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", order_rows
    )
    conn.executemany(
        "INSERT INTO ads_after_sale_day_metric VALUES (?, ?, ?, ?, ?, ?)", after_sale_rows
    )
    conn.executemany(
        "INSERT INTO ads_buyer_day_metric VALUES (?, ?, ?, ?, ?, ?, ?, ?)", buyer_rows
    )
    conn.executemany(
        "INSERT INTO ads_goods_day_metric VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", goods_rows
    )
    conn.executemany(
        "INSERT INTO ads_mall_category_day VALUES (?, ?, ?, ?, ?, ?, ?)", mall_rows
    )
    conn.executemany(
        "INSERT INTO ads_card_refund_day_metric VALUES (?, ?, ?, ?, ?, ?, ?)", card_rows
    )
    conn.commit()
    validate(conn)
    return {
        "ads_order_day_metric": len(order_rows),
        "ads_after_sale_day_metric": len(after_sale_rows),
        "ads_buyer_day_metric": len(buyer_rows),
        "ads_goods_day_metric": len(goods_rows),
        "ads_mall_category_day": len(mall_rows),
        "ads_card_refund_day_metric": len(card_rows),
    }


def validate(conn: sqlite3.Connection) -> None:
    """两条业务规则与汇总自洽的兜底校验：不满足就抛错，避免脏数据进评测集。"""

    def count(sql: str, params: tuple = ()) -> int:
        return int(conn.execute(sql, params).fetchone()[0])

    problems: list[str] = []

    # 规则 1：包邮区运费恒为 0，非包邮区运费必须 > 0 且不低于首重价
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE freight_zone = 'free' AND freight_income <> 0"):
        problems.append("包邮区存在非零运费")
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE freight_zone <> 'free' AND freight_income <= 0"):
        problems.append("非包邮区存在零运费")
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE freight_zone = 'remote' AND freight_income < order_count * 18"):
        problems.append("偏远地区运费低于首重价")
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE freight_zone = 'normal' AND freight_income < order_count * 6"):
        problems.append("普通地区运费低于首重价")
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE ABS(gmv - goods_amount - freight_income) > 0.01"):
        problems.append("GMV 不等于商品金额加运费")
    if count("SELECT COUNT(*) FROM ads_goods_day_metric WHERE category = 'virtual' AND freight_income <> 0"):
        problems.append("权益卡出现运费")

    # 规则 2：已核销申请一律被拒，通过量只能来自未核销申请
    if count(
        "SELECT COUNT(*) FROM ads_card_refund_day_metric "
        "WHERE approved_cnt + redeemed_reject_cnt > apply_cnt"
    ):
        problems.append("通过量与核销后拒退量之和超过申请量")
    if count("SELECT COUNT(*) FROM ads_card_refund_day_metric WHERE refund_amount > apply_amount + 0.01"):
        problems.append("退款金额超过申请金额")
    if count("SELECT COUNT(*) FROM ads_card_refund_day_metric WHERE approved_cnt < 0 OR apply_cnt <= 0"):
        problems.append("权益卡申请量或通过量非法")
    if not count("SELECT COUNT(*) FROM ads_card_refund_day_metric WHERE redeemed_reject_cnt > 0"):
        problems.append("缺少核销后拒退样本")

    # 汇总自洽：同一城市日各品类 gmv 之和等于 mall_gmv，且与运费宽表口径一致
    mismatched = conn.execute(
        "SELECT m.dt, m.city_name FROM ads_mall_category_day m "
        "GROUP BY m.dt, m.city_name, m.mall_gmv "
        "HAVING ABS(SUM(m.gmv) - MAX(m.mall_gmv)) > 0.01"
    ).fetchall()
    if mismatched:
        problems.append(f"品类 GMV 加总与 mall_gmv 不一致：{mismatched[:3]}")
    mismatch_goods = conn.execute(
        "SELECT g.dt, g.city_name FROM ads_goods_day_metric g "
        "JOIN ads_mall_category_day m ON m.dt = g.dt AND m.city_name = g.city_name "
        "AND m.category = g.category "
        "GROUP BY g.dt, g.city_name, g.category "
        "HAVING ABS(SUM(g.gmv) - MAX(m.gmv)) > 0.01"
    ).fetchall()
    if mismatch_goods:
        problems.append(f"品类日汇总与运费宽表不一致：{mismatch_goods[:3]}")
    if count("SELECT COUNT(*) FROM ads_mall_category_day WHERE mall_gmv <= 0"):
        problems.append("商城 GMV 出现非正值")

    if problems:
        raise RuntimeError("造数校验失败：" + "；".join(problems))


def main(argv: list[str] | None = None) -> int:
    keep = "--keep" in (argv if argv is not None else sys.argv[1:])
    if keep and DB_PATH.is_file():
        print(f"skip: {DB_PATH} 已存在")
        return 0
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()
    conn = sqlite3.connect(DB_PATH)
    try:
        counts = build(conn)
    finally:
        conn.close()
    print(f"built {DB_PATH}")
    for table, rows in counts.items():
        print(f"  {table}: {rows}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
