-- ============================================
-- 电商订单售后（退款）运营演示数仓表结构
-- 与 app/nlsql/semantic/resources/semantic-model.json 口径一致
-- ============================================

-- 城市 × 渠道 × 日订单宽表
CREATE TABLE ads_order_day_metric (
    dt DATE NOT NULL,                  -- 日期
    city_name VARCHAR(50) NOT NULL,    -- 城市
    channel VARCHAR(20) NOT NULL,      -- 下单渠道：APP/小程序/H5
    order_count INT NOT NULL,          -- 成交单数
    gmv DECIMAL(14,2) NOT NULL,        -- 成交额
    avg_order_amount DECIMAL(10,2) NOT NULL,  -- 客单价
    refund_orders INT NOT NULL,        -- 当日发起退款单数
    refund_amount DECIMAL(14,2) NOT NULL,     -- 当日退款金额
    active_buyers INT NOT NULL,        -- 下单买家数
    PRIMARY KEY (dt, city_name, channel)
);

-- 售后原因 × 城市 × 日售后宽表
CREATE TABLE ads_after_sale_day_metric (
    dt DATE NOT NULL,
    city_name VARCHAR(50) NOT NULL,
    after_sale_reason VARCHAR(50) NOT NULL,  -- 质量问题/发货延迟/不想要了/少件漏发/空包裹
    after_sale_orders INT NOT NULL,          -- 售后单量
    approved_orders INT NOT NULL,            -- 审批通过量
    refund_amount DECIMAL(14,2) NOT NULL,    -- 退款金额
    PRIMARY KEY (dt, city_name, after_sale_reason)
);

-- 买家 × 日消费宽表（仅覆盖当天下过单的买家）
CREATE TABLE ads_buyer_day_metric (
    dt DATE NOT NULL,
    buyer_id VARCHAR(32) NOT NULL,       -- 买家
    city_name VARCHAR(50) NOT NULL,
    buyer_level VARCHAR(20) NOT NULL,    -- 普通/银卡/金卡/黑卡
    order_count INT NOT NULL,            -- 下单笔数
    pay_amount DECIMAL(14,2) NOT NULL,   -- 支付金额
    refund_amount DECIMAL(14,2) NOT NULL,-- 退款金额
    after_sale_orders INT NOT NULL,      -- 售后单量
    PRIMARY KEY (dt, buyer_id)
);

-- 品类 × 运费区 × 城市 × 日：实物与权益卡的成交、运费、退款拆分
CREATE TABLE ads_goods_day_metric (
    dt DATE NOT NULL,                        -- 日期
    city_name VARCHAR(50) NOT NULL,          -- 城市
    category VARCHAR(20) NOT NULL,           -- virtual=虚拟权益卡 physical=汽车周边实物
    freight_zone VARCHAR(20) NOT NULL,       -- free=江浙沪包邮 normal=其余地区 remote=偏远地区
    order_count INT NOT NULL,                -- 成交单数
    goods_amount DECIMAL(14,2) NOT NULL,     -- 商品金额（不含运费）
    freight_income DECIMAL(14,2) NOT NULL,   -- 运费收入：包邮区恒 0，偏远/普通区 > 0
    gmv DECIMAL(14,2) NOT NULL,              -- 成交额 = 商品金额 + 运费收入
    refund_orders INT NOT NULL,              -- 退款单数
    refund_amount DECIMAL(14,2) NOT NULL,    -- 退款金额
    PRIMARY KEY (dt, city_name, category, freight_zone)
);

-- 品类 × 城市 × 日：同一城市日各品类 gmv 之和等于 mall_gmv
CREATE TABLE ads_mall_category_day (
    dt DATE NOT NULL,
    city_name VARCHAR(50) NOT NULL,
    category VARCHAR(20) NOT NULL,           -- virtual / physical
    gmv DECIMAL(14,2) NOT NULL,              -- 该品类成交额
    mall_gmv DECIMAL(14,2) NOT NULL,         -- 城市日商城成交额（各品类之和）
    order_count INT NOT NULL,                -- 该品类成交单数
    refund_amount DECIMAL(14,2) NOT NULL,    -- 该品类退款金额
    PRIMARY KEY (dt, city_name, category)
);

-- 城市 × 日：权益卡退款申请（核销后不可退款）
CREATE TABLE ads_card_refund_day_metric (
    dt DATE NOT NULL,
    city_name VARCHAR(50) NOT NULL,
    apply_cnt INT NOT NULL,                  -- 退款申请量
    approved_cnt INT NOT NULL,               -- 通过量（只含未核销申请）
    redeemed_reject_cnt INT NOT NULL,        -- 已核销被拒量（CARD_REDEEMED_NOT_REFUNDABLE）
    refund_amount DECIMAL(14,2) NOT NULL,    -- 实际退款金额（仅通过部分）
    apply_amount DECIMAL(14,2) NOT NULL,     -- 申请金额合计
    PRIMARY KEY (dt, city_name)
);
