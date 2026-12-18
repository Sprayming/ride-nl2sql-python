import sqlite3
from pathlib import Path
from datetime import datetime, timedelta
from typing import List, Dict, Optional
from loguru import logger
from enum import Enum


class AnomalyLevel(str, Enum):
    """异常级别"""
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class AnomalyType(str, Enum):
    """异常类型"""
    ORDER_DROP = "order_drop"                # 订单量下降
    AMOUNT_DROP = "amount_drop"              # 成交额下降
    REFUND_SPIKE = "refund_spike"            # 退款率激增
    BUYER_DROP = "buyer_drop"                # 下单买家数下降
    UNUSUAL_SPIKE = "usual_spike"            # 异常激增
    LOW_COMPLETION = "low_completion"        # 退款完成率过低
    SUSPICIOUS_PATTERN = "suspicious"        # 可疑模式


class AnomalyDetector:
    """异常检测器：基于电商售后演示数仓的三张 ADS 宽表"""
    
    def __init__(self):
        self.db_path = Path(__file__).resolve().parent.parent.parent / "data" / "ecommerce_ops.db"
        # 阈值配置
        self.thresholds = {
            "order_drop_percent": 20,        # 订单下降超过20%告警
            "amount_drop_percent": 25,       # 成交额下降超过25%告警
            "refund_spike_percent": 30,      # 退款率上升超过30%告警
            "buyer_drop_percent": 15,        # 下单买家数下降超过15%告警
            "spike_percent": 50,             # 异常激增超过50%告警
            "low_completion_percent": 70,    # 退款完成率低于70%告警
        }
    
    def _get_connection(self):
        """获取数据库连接"""
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _anchor_day(self, cursor) -> str:
        """业务基准日：取数仓最后一天，避免演示库与系统当天错位导致空结果。"""
        try:
            row = cursor.execute("SELECT MAX(dt) FROM ads_order_day_metric").fetchone()
            if row and row[0]:
                return str(row[0])[:10]
        except sqlite3.Error:
            pass
        return datetime.now().strftime("%Y-%m-%d")

    @staticmethod
    def _prev_day(day: str) -> str:
        return (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    
    def detect_all(self) -> List[Dict]:
        """检测所有异常"""
        anomalies = []
        
        # 检测各项指标
        anomalies.extend(self._detect_order_anomaly())
        anomalies.extend(self._detect_amount_anomaly())
        anomalies.extend(self._detect_buyer_anomaly())
        anomalies.extend(self._detect_refund_anomaly())
        anomalies.extend(self._detect_low_completion())
        
        # 按严重程度排序
        level_order = {AnomalyLevel.CRITICAL: 0, AnomalyLevel.WARNING: 1, AnomalyLevel.INFO: 2}
        anomalies.sort(key=lambda x: level_order.get(x["level"], 3))
        
        logger.info("异常检测完成，发现 {} 个异常", len(anomalies))
        return anomalies
    
    def _detect_order_anomaly(self) -> List[Dict]:
        """检测订单量异常"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            anomalies = []
            today = self._anchor_day(cursor)
            yesterday = self._prev_day(today)
            
            cursor.execute(
                "SELECT COALESCE(SUM(order_count), 0) FROM ads_order_day_metric WHERE dt = ?",
                (today,),
            )
            today_orders = cursor.fetchone()[0]
            
            cursor.execute(
                "SELECT COALESCE(SUM(order_count), 0) FROM ads_order_day_metric WHERE dt = ?",
                (yesterday,),
            )
            yesterday_orders = cursor.fetchone()[0]
            
            if yesterday_orders > 0:
                change_percent = (today_orders - yesterday_orders) / yesterday_orders * 100
                
                # 检测下降
                if change_percent < -self.thresholds["order_drop_percent"]:
                    level = AnomalyLevel.CRITICAL if change_percent < -40 else AnomalyLevel.WARNING
                    anomalies.append({
                        "type": AnomalyType.ORDER_DROP,
                        "level": level,
                        "message": f"订单量异常下降 {abs(change_percent):.1f}%（昨日 {yesterday_orders}，今日 {today_orders}）",
                        "metric": "order_count",
                        "today_value": today_orders,
                        "yesterday_value": yesterday_orders,
                        "change_percent": round(change_percent, 1),
                        "detected_at": datetime.now().isoformat(),
                    })
                
                # 检测激增
                elif change_percent > self.thresholds["spike_percent"]:
                    anomalies.append({
                        "type": AnomalyType.UNUSUAL_SPIKE,
                        "level": AnomalyLevel.INFO,
                        "message": f"订单量异常激增 {change_percent:.1f}%（昨日 {yesterday_orders}，今日 {today_orders}）",
                        "metric": "order_count",
                        "today_value": today_orders,
                        "yesterday_value": yesterday_orders,
                        "change_percent": round(change_percent, 1),
                        "detected_at": datetime.now().isoformat(),
                    })
            
            return anomalies
        finally:
            conn.close()
    
    def _detect_amount_anomaly(self) -> List[Dict]:
        """检测成交额异常"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            anomalies = []
            today = self._anchor_day(cursor)
            yesterday = self._prev_day(today)
            
            cursor.execute(
                "SELECT COALESCE(SUM(gmv), 0) FROM ads_order_day_metric WHERE dt = ?",
                (today,),
            )
            today_amount = cursor.fetchone()[0] or 0
            
            cursor.execute(
                "SELECT COALESCE(SUM(gmv), 0) FROM ads_order_day_metric WHERE dt = ?",
                (yesterday,),
            )
            yesterday_amount = cursor.fetchone()[0] or 0
            
            if yesterday_amount > 0:
                change_percent = (today_amount - yesterday_amount) / yesterday_amount * 100
                
                if change_percent < -self.thresholds["amount_drop_percent"]:
                    level = AnomalyLevel.CRITICAL if change_percent < -50 else AnomalyLevel.WARNING
                    anomalies.append({
                        "type": AnomalyType.AMOUNT_DROP,
                        "level": level,
                        "message": f"成交额异常下降 {abs(change_percent):.1f}%（昨日 ¥{yesterday_amount:,.2f}，今日 ¥{today_amount:,.2f}）",
                        "metric": "gmv",
                        "today_value": round(today_amount, 2),
                        "yesterday_value": round(yesterday_amount, 2),
                        "change_percent": round(change_percent, 1),
                        "detected_at": datetime.now().isoformat(),
                    })
            
            return anomalies
        finally:
            conn.close()
    
    def _detect_buyer_anomaly(self) -> List[Dict]:
        """检测下单买家异常"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            anomalies = []
            today = self._anchor_day(cursor)
            yesterday = self._prev_day(today)
            
            cursor.execute(
                "SELECT COUNT(DISTINCT buyer_id) FROM ads_buyer_day_metric WHERE dt = ?",
                (today,),
            )
            today_buyers = cursor.fetchone()[0]
            
            cursor.execute(
                "SELECT COUNT(DISTINCT buyer_id) FROM ads_buyer_day_metric WHERE dt = ?",
                (yesterday,),
            )
            yesterday_buyers = cursor.fetchone()[0]
            
            if yesterday_buyers > 0:
                change_percent = (today_buyers - yesterday_buyers) / yesterday_buyers * 100
                
                if change_percent < -self.thresholds["buyer_drop_percent"]:
                    anomalies.append({
                        "type": AnomalyType.BUYER_DROP,
                        "level": AnomalyLevel.WARNING,
                        "message": f"下单买家数异常下降 {abs(change_percent):.1f}%（昨日 {yesterday_buyers}，今日 {today_buyers}）",
                        "metric": "active_buyers",
                        "today_value": today_buyers,
                        "yesterday_value": yesterday_buyers,
                        "change_percent": round(change_percent, 1),
                        "detected_at": datetime.now().isoformat(),
                    })
            
            return anomalies
        finally:
            conn.close()
    
    def _detect_refund_anomaly(self) -> List[Dict]:
        """检测退款率异常"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            anomalies = []
            today = self._anchor_day(cursor)
            yesterday = self._prev_day(today)
            
            cursor.execute("""
                SELECT ROUND(SUM(refund_orders) * 1.0 / NULLIF(SUM(order_count), 0), 4),
                       COALESCE(SUM(refund_orders), 0),
                       COALESCE(SUM(refund_amount), 0)
                FROM ads_order_day_metric
                WHERE dt = ?
            """, (today,))
            today_rate, today_refunds, today_refund_amount = cursor.fetchone()
            
            cursor.execute("""
                SELECT ROUND(SUM(refund_orders) * 1.0 / NULLIF(SUM(order_count), 0), 4)
                FROM ads_order_day_metric
                WHERE dt = ?
            """, (yesterday,))
            yesterday_rate = cursor.fetchone()[0]
            
            if yesterday_rate and today_rate is not None:
                change_percent = (today_rate - yesterday_rate) / yesterday_rate * 100
                
                if change_percent > self.thresholds["refund_spike_percent"]:
                    anomalies.append({
                        "type": AnomalyType.REFUND_SPIKE,
                        "level": AnomalyLevel.CRITICAL if change_percent > 60 else AnomalyLevel.WARNING,
                        "message": f"退款率异常上升 {change_percent:.1f}%（昨日 {yesterday_rate:.2%}，今日 {today_rate:.2%}）",
                        "metric": "refund_rate",
                        "today_value": today_rate,
                        "yesterday_value": yesterday_rate,
                        "change_percent": round(change_percent, 1),
                        "today_refund_orders": today_refunds,
                        "today_refund_amount": round(today_refund_amount, 2),
                        "detected_at": datetime.now().isoformat(),
                    })
            
            return anomalies
        finally:
            conn.close()
    
    def _detect_low_completion(self) -> List[Dict]:
        """检测售后原因维度的低退款完成率"""
        conn = self._get_connection()
        cursor = conn.cursor()
        
        try:
            anomalies = []
            today = self._anchor_day(cursor)
            week_ago = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
            
            cursor.execute("""
                SELECT after_sale_reason,
                       COALESCE(SUM(after_sale_orders), 0) AS total,
                       COALESCE(SUM(approved_orders), 0) AS approved,
                       ROUND(SUM(approved_orders) * 1.0 / NULLIF(SUM(after_sale_orders), 0), 4) AS completion_rate
                FROM ads_after_sale_day_metric
                WHERE dt > ? AND dt <= ?
                GROUP BY after_sale_reason
            """, (week_ago, today))
            
            for row in cursor.fetchall():
                reason, total, approved, completion_rate = row
                if total > 0 and completion_rate is not None:
                    rate_percent = completion_rate * 100
                    if rate_percent < self.thresholds["low_completion_percent"]:
                        anomalies.append({
                            "type": AnomalyType.LOW_COMPLETION,
                            "level": AnomalyLevel.WARNING,
                            "message": f"{reason}退款完成率过低：{rate_percent:.1f}%（{approved}/{total}）",
                            "metric": "refund_completion_rate",
                            "after_sale_reason": reason,
                            "completion_rate": round(rate_percent, 1),
                            "after_sale_orders": total,
                            "approved_orders": approved,
                            "detected_at": datetime.now().isoformat(),
                        })
            
            return anomalies
        finally:
            conn.close()
    
    def get_anomaly_summary(self) -> Dict:
        """获取异常摘要"""
        anomalies = self.detect_all()
        
        summary = {
            "total": len(anomalies),
            "critical": len([a for a in anomalies if a["level"] == AnomalyLevel.CRITICAL]),
            "warning": len([a for a in anomalies if a["level"] == AnomalyLevel.WARNING]),
            "info": len([a for a in anomalies if a["level"] == AnomalyLevel.INFO]),
            "by_type": {},
            "anomalies": anomalies,
        }
        
        # 按类型统计
        for anomaly in anomalies:
            anomaly_type = anomaly["type"]
            if anomaly_type not in summary["by_type"]:
                summary["by_type"][anomaly_type] = 0
            summary["by_type"][anomaly_type] += 1
        
        return summary


# 全局异常检测器实例
anomaly_detector = AnomalyDetector()
