import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional, Dict, List
from loguru import logger
from openai import OpenAI
from app.config import settings


class ReportGenerator:
    """电商订单售后（退款）运营报告生成器，数据源为 data/ecommerce_ops.db 的三张 ADS 宽表"""
    
    def __init__(self):
        self.db_path = Path(__file__).resolve().parent.parent.parent / "data" / "ecommerce_ops.db"
    
    def _get_connection(self):
        """获取数据库连接"""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _window(self, cursor, days: int = 7) -> tuple[str, str]:
        """统计窗口：以数仓最后一天为基准日，保证演示库与系统当天错位时仍有数据。"""
        row = cursor.execute("SELECT MAX(dt) FROM ads_order_day_metric").fetchone()
        anchor = str(row[0])[:10] if row and row[0] else datetime.now().strftime("%Y-%m-%d")
        start = (datetime.strptime(anchor, "%Y-%m-%d") - timedelta(days=days - 1)).strftime("%Y-%m-%d")
        return start, anchor
    
    def get_core_metrics(self, days: int = 7) -> Dict:
        """获取核心指标"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            metrics = {}
            start_date, end_date = self._window(cursor, days)

            # 成交额与订单量
            cursor.execute("""
                SELECT COALESCE(SUM(order_count), 0), COALESCE(SUM(gmv), 0)
                FROM ads_order_day_metric
                WHERE dt >= ? AND dt <= ?
            """, (start_date, end_date))
            metrics["order_count"], metrics["total_gmv"] = cursor.fetchone()

            # 客单价
            metrics["avg_order_amount"] = (
                round(metrics["total_gmv"] / metrics["order_count"], 2)
                if metrics["order_count"] > 0 else 0
            )

            # 退款单量 / 退款率
            cursor.execute("""
                SELECT COALESCE(SUM(refund_orders), 0)
                FROM ads_order_day_metric
                WHERE dt >= ? AND dt <= ?
            """, (start_date, end_date))
            metrics["refund_orders"] = cursor.fetchone()[0]
            metrics["refund_rate"] = (
                round(metrics["refund_orders"] / metrics["order_count"], 4)
                if metrics["order_count"] > 0 else 0
            )

            # 售后单量 / 退款金额 / 退款完成率
            cursor.execute("""
                SELECT COALESCE(SUM(after_sale_orders), 0),
                       COALESCE(SUM(approved_orders), 0),
                       COALESCE(SUM(refund_amount), 0)
                FROM ads_after_sale_day_metric
                WHERE dt >= ? AND dt <= ?
            """, (start_date, end_date))
            metrics["after_sale_orders"], approved, metrics["refund_amount"] = cursor.fetchone()
            metrics["refund_completion_rate"] = (
                round(approved / metrics["after_sale_orders"], 4)
                if metrics["after_sale_orders"] > 0 else 0
            )

            # 下单买家数
            cursor.execute("""
                SELECT COUNT(DISTINCT buyer_id) FROM ads_buyer_day_metric
                WHERE dt >= ? AND dt <= ?
            """, (start_date, end_date))
            metrics["active_buyers"] = cursor.fetchone()[0]

            metrics["start_date"] = start_date
            metrics["end_date"] = end_date
            return metrics
        finally:
            conn.close()
    
    def get_trend_data(self, days: int = 7) -> List[Dict]:
        """获取按天的成交与退款趋势"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            trend = []
            start_date, end_date = self._window(cursor, days)

            cursor.execute("""
                SELECT dt,
                       COALESCE(SUM(order_count), 0) AS orders,
                       COALESCE(SUM(gmv), 0) AS gmv,
                       COALESCE(SUM(refund_orders), 0) AS refund_orders,
                       COALESCE(SUM(refund_amount), 0) AS refund_amount
                FROM ads_order_day_metric
                WHERE dt >= ? AND dt <= ?
                GROUP BY dt
                ORDER BY dt
            """, (start_date, end_date))
            for row in cursor.fetchall():
                trend.append({
                    "date": row["dt"],
                    "orders": row["orders"],
                    "gmv": round(row["gmv"], 2),
                    "refund_orders": row["refund_orders"],
                    "refund_amount": round(row["refund_amount"], 2),
                })

            return trend
        finally:
            conn.close()
    
    def get_after_sale_analysis(self) -> List[Dict]:
        """获取售后原因分析（近 30 天）"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            start_date, end_date = self._window(cursor, 30)
            cursor.execute("""
                SELECT
                    after_sale_reason,
                    COALESCE(SUM(after_sale_orders), 0) AS after_sale_orders,
                    COALESCE(SUM(approved_orders), 0) AS approved_orders,
                    ROUND(COALESCE(SUM(refund_amount), 0), 2) AS refund_amount,
                    ROUND(SUM(approved_orders) * 100.0 / NULLIF(SUM(after_sale_orders), 0), 2) AS completion_rate
                FROM ads_after_sale_day_metric
                WHERE dt >= ? AND dt <= ?
                GROUP BY after_sale_reason
                ORDER BY after_sale_orders DESC
            """, (start_date, end_date))
            
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()
    
    def get_top_buyers(self, limit: int = 10) -> List[Dict]:
        """获取TOP买家（近 30 天支付金额）"""
        conn = self._get_connection()
        cursor = conn.cursor()

        try:
            start_date, end_date = self._window(cursor, 30)
            cursor.execute("""
                SELECT
                    buyer_id,
                    city_name,
                    buyer_level,
                    SUM(order_count) AS order_count,
                    ROUND(SUM(pay_amount), 2) AS pay_amount,
                    ROUND(SUM(refund_amount), 2) AS refund_amount
                FROM ads_buyer_day_metric
                WHERE dt >= ? AND dt <= ?
                GROUP BY buyer_id, city_name, buyer_level
                ORDER BY pay_amount DESC
                LIMIT ?
            """, (start_date, end_date, limit))

            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()
    
    def get_channel_distribution(self) -> List[Dict]:
        """获取下单渠道分布（近 30 天）"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            start_date, end_date = self._window(cursor, 30)
            cursor.execute("""
                SELECT
                    channel,
                    COALESCE(SUM(order_count), 0) AS order_count,
                    ROUND(COALESCE(SUM(gmv), 0), 2) AS gmv,
                    COALESCE(SUM(refund_orders), 0) AS refund_orders
                FROM ads_order_day_metric
                WHERE dt >= ? AND dt <= ?
                GROUP BY channel
                ORDER BY gmv DESC
            """, (start_date, end_date))
            
            return [dict(row) for row in cursor.fetchall()]
        finally:
            conn.close()
    
    def generate_report(self, period: str = "week") -> str:
        """
        生成运营报告
        
        Args:
            period: 报告周期（week/month）
        
        Returns:
            报告内容（Markdown格式）
        """
        # 确定时间范围
        if period == "week":
            days = 7
            period_name = "周"
        else:
            days = 30
            period_name = "月"
        
        # 获取数据
        metrics = self.get_core_metrics(days)
        trend = self.get_trend_data(days)
        after_sale_analysis = self.get_after_sale_analysis()
        top_buyers = self.get_top_buyers(5)
        channel_dist = self.get_channel_distribution()
        
        # 生成报告
        report = self._build_report(
            period_name=period_name,
            metrics=metrics,
            trend=trend,
            after_sale_analysis=after_sale_analysis,
            top_buyers=top_buyers,
            channel_dist=channel_dist
        )
        
        return report
    
    def _build_report(self, period_name: str, metrics: Dict, trend: List[Dict],
                      after_sale_analysis: List[Dict], top_buyers: List[Dict],
                      channel_dist: List[Dict]) -> str:
        """构建报告内容"""
        
        # 计算趋势
        if len(trend) >= 2:
            orders_trend = trend[-1]["orders"] - trend[-2]["orders"]
            gmv_trend = trend[-1]["gmv"] - trend[-2]["gmv"]
        else:
            orders_trend = 0
            gmv_trend = 0
        
        report = f"""# 电商订单售后运营{period_name}报

**报告周期**：{metrics.get('start_date', '')} 至 {metrics.get('end_date', '')}
**生成时间**：{datetime.now().strftime('%Y-%m-%d %H:%M')}

---

## 一、核心指标

| 指标 | 数值 | 趋势 |
|------|------|------|
| 成交单量 | {metrics['order_count']:,} | {'↑' if orders_trend > 0 else '↓'} {abs(orders_trend)} |
| 成交额 | ¥{metrics['total_gmv']:,.2f} | {'↑' if gmv_trend > 0 else '↓'} ¥{abs(gmv_trend):,.2f} |
| 客单价 | ¥{metrics['avg_order_amount']:.2f} | - |
| 退款单量 | {metrics['refund_orders']:,} | - |
| 退款率 | {metrics['refund_rate']:.2%} | - |
| 售后单量 | {metrics['after_sale_orders']:,} | - |
| 退款金额 | ¥{metrics['refund_amount']:,.2f} | - |
| 退款完成率 | {metrics['refund_completion_rate']:.2%} | - |
| 下单买家数 | {metrics['active_buyers']:,} | - |

---

## 二、趋势分析

### 近期成交与退款趋势

| 日期 | 成交单量 | 成交额 | 退款单量 | 退款金额 |
|------|----------|--------|----------|----------|
"""
        
        for day in trend:
            report += f"| {day['date']} | {day['orders']:,} | ¥{day['gmv']:,.2f} | {day['refund_orders']:,} | ¥{day['refund_amount']:,.2f} |\n"
        
        report += """
---

## 三、售后原因分析

| 售后原因 | 售后单量 | 审批通过量 | 退款金额 | 退款完成率 |
|----------|----------|------------|----------|------------|
"""
        
        for item in after_sale_analysis:
            report += (
                f"| {item['after_sale_reason']} | {item['after_sale_orders']:,} | "
                f"{item['approved_orders']:,} | ¥{item['refund_amount']:,.2f} | {item['completion_rate']}% |\n"
            )
        
        report += """
---

## 四、TOP买家

| 排名 | 买家 | 城市 | 买家分层 | 下单笔数 | 支付金额 | 退款金额 |
|------|------|------|----------|----------|----------|----------|
"""
        
        for i, buyer in enumerate(top_buyers, 1):
            report += (
                f"| {i} | {buyer['buyer_id']} | {buyer['city_name']} | {buyer['buyer_level']} | "
                f"{buyer['order_count']:,} | ¥{buyer['pay_amount']:,.2f} | ¥{buyer['refund_amount']:,.2f} |\n"
            )
        
        report += """
---

## 五、渠道分布

| 渠道 | 成交单量 | 成交额 | 退款单量 |
|------|----------|--------|----------|
"""
        
        for channel in channel_dist:
            report += (
                f"| {channel['channel']} | {channel['order_count']:,} | "
                f"¥{channel['gmv']:,.2f} | {channel['refund_orders']:,} |\n"
            )
        
        report += f"""
---

## 六、运营建议

基于本{period_name}数据分析，提出以下建议：

1. **售后原因治理**
   - 退款完成率偏低的售后原因需排查审批时效与资料要求
   - 退款金额占比高的售后原因优先做质量与发货环节整改

2. **买家运营**
   - 对高支付、低退款的核心买家提供专属权益，稳住复购
   - 关注买家分层结构变化，避免高价值买家流失

3. **渠道运营**
   - 成交额贡献高的渠道可加大投放，退款率高的渠道优先排查履约问题

4. **风险提示**
   - 关注订单与成交额的异常波动，及时排查活动或系统问题
   - 监控退款率与售后单量突增，防止批量退款和恶意售后

---

**报告说明**：本报告由系统自动生成，数据来源为电商订单售后演示数仓 data/ecommerce_ops.db。
"""
        
        return report


# 便捷函数
def get_after_sale_analysis() -> List[Dict]:
    """获取售后原因分析"""
    return report_generator.get_after_sale_analysis()


def get_top_buyers(limit: int = 10) -> List[Dict]:
    """获取TOP买家"""
    return report_generator.get_top_buyers(limit)


def get_channel_distribution() -> List[Dict]:
    """获取下单渠道分布"""
    return report_generator.get_channel_distribution()


# 全局报告生成器实例
report_generator = ReportGenerator()
