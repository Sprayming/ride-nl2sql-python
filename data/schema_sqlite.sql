-- ============================================
-- 电商订单售后（退款）运营演示数仓（SQLite）
-- 与 app/nlsql/semantic/resources/semantic-model.json 口径一致
-- 数据由 scripts/seed_ecommerce_db.py 生成，可重复执行且结果一致
-- ============================================

-- 城市 × 渠道 × 日订单宽表
CREATE TABLE IF NOT EXISTS ads_order_day_metric (
    dt               TEXT NOT NULL,           -- 日期 YYYY-MM-DD
    city_name        TEXT NOT NULL,           -- 城市
    channel          TEXT NOT NULL,           -- 下单渠道：APP/小程序/H5
    order_count      INTEGER NOT NULL,        -- 成交单数
    gmv              REAL NOT NULL,           -- 成交额
    avg_order_amount REAL NOT NULL,           -- 客单价
    refund_orders    INTEGER NOT NULL,        -- 当日发起退款单数
    refund_amount    REAL NOT NULL,           -- 当日退款金额
    active_buyers    INTEGER NOT NULL,        -- 下单买家数
    PRIMARY KEY (dt, city_name, channel)
);

-- 售后原因 × 城市 × 日售后宽表
CREATE TABLE IF NOT EXISTS ads_after_sale_day_metric (
    dt                TEXT NOT NULL,
    city_name         TEXT NOT NULL,
    after_sale_reason TEXT NOT NULL,          -- 质量问题/发货延迟/不想要了/少件漏发/空包裹
    after_sale_orders INTEGER NOT NULL,       -- 售后单量
    approved_orders   INTEGER NOT NULL,       -- 审批通过量
    refund_amount     REAL NOT NULL,          -- 退款金额
    PRIMARY KEY (dt, city_name, after_sale_reason)
);

-- 买家 × 日消费宽表
CREATE TABLE IF NOT EXISTS ads_buyer_day_metric (
    dt                TEXT NOT NULL,
    buyer_id          TEXT NOT NULL,
    city_name         TEXT NOT NULL,
    buyer_level       TEXT NOT NULL,          -- 普通/银卡/金卡/黑卡
    order_count       INTEGER NOT NULL,       -- 下单笔数
    pay_amount        REAL NOT NULL,          -- 支付金额
    refund_amount     REAL NOT NULL,          -- 退款金额
    after_sale_orders INTEGER NOT NULL,       -- 售后单量
    PRIMARY KEY (dt, buyer_id)
);

-- 品类 × 运费区 × 城市 × 日：实物与权益卡的成交、运费、退款拆分
CREATE TABLE IF NOT EXISTS ads_goods_day_metric (
    dt             TEXT NOT NULL,             -- 日期 YYYY-MM-DD
    city_name      TEXT NOT NULL,             -- 城市
    category       TEXT NOT NULL,             -- 品类：virtual=虚拟权益卡 physical=汽车周边实物
    freight_zone   TEXT NOT NULL,             -- 运费区：free=江浙沪包邮 normal=其余地区 remote=偏远地区
    order_count    INTEGER NOT NULL,          -- 成交单数
    goods_amount   REAL NOT NULL,             -- 商品金额（不含运费）
    freight_income REAL NOT NULL,             -- 运费收入：包邮区恒 0，偏远/普通区 > 0
    gmv            REAL NOT NULL,             -- 成交额 = 商品金额 + 运费收入
    refund_orders  INTEGER NOT NULL,          -- 退款单数
    refund_amount  REAL NOT NULL,             -- 退款金额
    PRIMARY KEY (dt, city_name, category, freight_zone)
);

-- 品类 × 城市 × 日：同一城市日各品类 gmv 之和等于 mall_gmv
CREATE TABLE IF NOT EXISTS ads_mall_category_day (
    dt            TEXT NOT NULL,
    city_name     TEXT NOT NULL,
    category      TEXT NOT NULL,              -- virtual / physical
    gmv           REAL NOT NULL,              -- 该品类成交额
    mall_gmv      REAL NOT NULL,              -- 城市日商城成交额（各品类之和）
    order_count   INTEGER NOT NULL,           -- 该品类成交单数
    refund_amount REAL NOT NULL,              -- 该品类退款金额
    PRIMARY KEY (dt, city_name, category)
);

-- 城市 × 日：权益卡退款申请（核销后不可退款）
CREATE TABLE IF NOT EXISTS ads_card_refund_day_metric (
    dt                  TEXT NOT NULL,
    city_name           TEXT NOT NULL,
    apply_cnt           INTEGER NOT NULL,     -- 退款申请量
    approved_cnt        INTEGER NOT NULL,     -- 通过量（只含未核销申请）
    redeemed_reject_cnt INTEGER NOT NULL,     -- 已核销被拒量（CARD_REDEEMED_NOT_REFUNDABLE）
    refund_amount       REAL NOT NULL,        -- 实际退款金额（仅通过部分）
    apply_amount        REAL NOT NULL,        -- 申请金额合计
    PRIMARY KEY (dt, city_name)
);

-- 退款申请登记表：自由 SQL 写入链路的示例业务表（审批通过后才落库）
CREATE TABLE IF NOT EXISTS refund_applications (
    application_id TEXT PRIMARY KEY,          -- 申请单号
    order_id       TEXT NOT NULL,             -- 订单号
    after_sale_id  TEXT,                      -- 售后单号
    buyer_id       TEXT NOT NULL,             -- 买家
    amount         REAL NOT NULL DEFAULT 0,   -- 申请退款金额
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending/approved/rejected
    created_at     TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_refund_app_order ON refund_applications(order_id);
CREATE INDEX IF NOT EXISTS idx_order_day_city ON ads_order_day_metric(city_name, dt);
CREATE INDEX IF NOT EXISTS idx_after_sale_day_city ON ads_after_sale_day_metric(city_name, dt);
CREATE INDEX IF NOT EXISTS idx_buyer_day_city ON ads_buyer_day_metric(city_name, dt);
CREATE INDEX IF NOT EXISTS idx_goods_day_city ON ads_goods_day_metric(city_name, dt);
CREATE INDEX IF NOT EXISTS idx_mall_category_day_city ON ads_mall_category_day(city_name, dt);
CREATE INDEX IF NOT EXISTS idx_card_refund_day_city ON ads_card_refund_day_metric(city_name, dt);
