"""
专业Agent实现

包括：
- SQLAgent: 自主决策SQL生成和优化
- AnalysisAgent: 自主决策分析角度和方法
- ReportAgent: 自主决策报告结构和重点
"""

from typing import Optional, Dict, Any, List
import json
import os
import time
import uuid
from loguru import logger
from openai import OpenAI

from app import llm_usage
from app.agent.base import BaseAgent, AgentRole, Message, MessageType, SharedMemory
from app.config import settings
from app.monitoring.metrics import record_llm_call
from app.nlsql.schema_parser import describe_tables
from app.nlsql.sql_executor import run_sql
from app.security.validators import validate_question
from app.agent.approval import (
    assess_risk,
    approval_store,
    audit_policy_decision,
    sql_fingerprint,
)


class PlanClarificationNeeded(Exception):
    """Planner 判定口径不明确：交回前端澄清卡，而不是猜一条 SQL 去跑。"""

    def __init__(self, reason: str, missing_fields: Optional[list] = None,
                 plan: Optional[dict] = None) -> None:
        super().__init__(reason or "口径不明确")
        self.reason = reason or "口径不明确"
        self.missing_fields = list(missing_fields or [])
        self.plan = plan


class PlanNotSupported(Exception):
    """Planner 明确判定问题不在支持范围内：业务性拒绝，不是系统故障。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason or "这个问题暂不支持")
        self.reason = reason or "这个问题暂不支持"


def _plan_and_compile(question: str) -> tuple[str, list, str, dict]:
    """受控链路：LLM 只输出 plan JSON → compiler 确定性编译。

    只走 plan，不再回退到「让模型自由写 SQL」——那样产出的 SQL 不经模板约束，
    曾因模型输出被截断而频繁产生残缺语句。

    **只返回 SQL + params，不执行** —— 调用方统一在 approval_gate 之后执行。

    返回 (sql, params, explanation, plan_dict)。
    - params 由 compiler 以 ? 参数化，调用方需绑定；
    - planner 判定口径不明确时抛 PlanClarificationNeeded，由前端澄清卡补齐；
    - planner 判定不支持时抛 PlanNotSupported。
    """
    from app.nlsql.semantic.planner import PLANNER_UNAVAILABLE as _PLANNER_UNAVAILABLE
    from app.nlsql.semantic.planner import safe_interpret
    from app.nlsql.semantic import query_rules, compiler
    from app.nlsql.semantic.types import Session as SemanticSession

    # ---- 受控链路（唯一链路：不再回退到自由 SQL）----
    session = SemanticSession(id=uuid.uuid4().hex, messages=[question])
    decision = safe_interpret(session)

    if decision.status == "clarify":
        raise PlanClarificationNeeded(
            decision.reason or "这个问题还需要补充口径才能查询。",
            decision.missing_fields,
            decision.plan.model_dump() if decision.plan else None,
        )

    if decision.status == "reject":
        reason = decision.reason or "这个问题暂不支持查询。"
        # planner 侧技术性失败（模型未配置 / 输出不合法）不是业务不支持，按故障上报
        if reason.startswith(_PLANNER_UNAVAILABLE):
            raise RuntimeError(reason)
        raise PlanNotSupported(reason)

    if decision.plan is None:
        raise RuntimeError("Planner 未返回可执行计划")

    session.decision = decision
    query_rules.check(session)
    sql_obj = compiler.compile_plan(decision.plan)
    plan = decision.plan.model_dump()
    explanation = (
        f"Planner 确定指标={plan.get('metric')} "
        f"维度={plan.get('dimensions')} "
        f"日期={plan.get('start')}~{plan.get('end')} → "
        f"Compiler 模板化编译 SQL，参数化执行。"
    )
    return sql_obj.text, list(sql_obj.params), explanation, plan


# ========== AnalysisAgent LLM 辅助（P0：深度分析 + 洞察生成） ==========

DEEP_ANALYSIS_SYSTEM = """
你是出行平台的数据分析专家。根据输入的统计数据和数据样本做深入解读。
只输出 JSON 对象，包含三个字段：
- correlation: 字段之间的关系解读（字符串；没有依据时写"数据不足以判断相关性"）
- trend: 数据反映的趋势（字符串）
- anomalies: 异常点列表（数组，没有则为空数组）
要求：只能基于输入中的数字和事实，禁止编造数字。
""".strip()

INSIGHTS_SYSTEM = """
你是出行平台的业务分析专家。根据用户问题和统计分析结果，生成业务洞察。
只输出 JSON 对象：{"insights": [{"type": "...", "content": "...", "importance": "high|medium|low"}]}
要求：
1. 最多 5 条，按业务价值排序
2. content 中只能使用输入里出现的数字，禁止编造或估算新数字
3. type 可取 data_summary / statistical / anomaly / business
""".strip()

RECOMMENDATIONS_SYSTEM = """
你是出行平台的运营专家。根据用户问题、报告重点和分析洞察，给出可执行的运营建议。
只输出 JSON 对象：{"recommendations": [{"category": "...", "action": "...", "priority": "high|medium|low", "basis": "..."}]}
要求：
1. 每条建议必须针对一条具体洞察，basis 里引用该洞察的内容
2. action 要具体可执行，禁止"加强管理""持续优化"这类空话
3. action 中的数字只能来自输入，禁止编造
4. 输出 3~5 条；洞察不足时，可基于统计数据补充建议
""".strip()

SUMMARY_SYSTEM = """
你是出行平台的数据报告撰写人。根据用户问题、数据规模和分析洞察写一段摘要。
要求：
1. 3~5 句话，直接回答用户问题，给出结论
2. 必须包含输入中的关键数字，禁止编造新数字
3. 不要写"分析了N条数据"这类过程描述，只写结论
4. 只输出 JSON 对象：{"summary": "..."}
""".strip()


def _parse_json_text(text: str) -> Any:
    """从模型输出中解析 JSON：容忍 ```json 包裹和前后多余文字。"""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1] if "\n" in cleaned else cleaned[3:]
        if cleaned.endswith("```"):
            cleaned = cleaned.rsplit("```", 1)[0]
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end <= start:
        raise ValueError(f"输出中未找到 JSON 对象: {cleaned[:80]}")
    return json.loads(cleaned[start : end + 1])


def _agent_llm_json(system_prompt: str, user_prompt: str, *, switch: str = "ANALYSIS_USE_LLM") -> Any:
    """调用 LLM 并返回解析后的 JSON；任何失败都抛异常，由调用方降级。

    switch：各 Agent 独立的 LLM 开关环境变量，置 0 时走规则兜底。
    """
    if not settings.llm_api_key or os.getenv(switch, "1") == "0":
        raise RuntimeError(f"LLM 未启用（无 Key 或 {switch}=0）")

    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
    kwargs: Dict[str, Any] = {}
    if settings.llm_json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    started = time.perf_counter()
    try:
        response = client.chat.completions.create(
            model=settings.llm_model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=settings.llm_temperature,
            max_tokens=800,
            timeout=15,
            **kwargs,
        )
    except Exception:
        if not kwargs:
            record_llm_call("error", time.perf_counter() - started)
            raise
        # 平台不支持 response_format 时，去掉该参数重试一次
        try:
            response = client.chat.completions.create(
                model=settings.llm_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=settings.llm_temperature,
                max_tokens=800,
                timeout=15,
            )
        except Exception:
            record_llm_call("error", time.perf_counter() - started)
            raise
    usage = getattr(response, "usage", None)
    llm_usage.record(usage)
    record_llm_call(
        "success",
        time.perf_counter() - started,
        int(getattr(usage, "prompt_tokens", 0) or 0),
        int(getattr(usage, "completion_tokens", 0) or 0),
    )
    return _parse_json_text(response.choices[0].message.content or "")


class SQLAgent(BaseAgent):
    """SQL专家Agent - 自主决策SQL生成和优化"""
    
    def __init__(self, shared_memory: SharedMemory):
        super().__init__(
            name="SQLAgent",
            role=AgentRole.SQL,
            description="SQL专家，负责理解业务问题、生成SQL查询、优化查询性能",
            shared_memory=shared_memory
        )
        self.tools = [
            {"name": "compile_plan", "description": "按受控计划编译SQL"},
            {"name": "validate_sql", "description": "验证SQL安全性"},
            {"name": "optimize_sql", "description": "优化SQL性能"},
        ]
    
    async def process(self, message: Message) -> Optional[Message]:
        """处理SQL生成任务"""
        task = message.content.get("task", "")
        context = message.content.get("context", {})
        question = context.get("current_plan", {}).get("question", task)
        # 审批闸参数由端点经 orchestrator 透传；confirm 为指纹时表示「确认执行」
        approval = message.content.get("approval", {}) or {}
        approval_confirm = approval.get("confirm")
        actor = str(approval.get("actor") or "anonymous")

        self.log(f"开始处理SQL任务: {question[:50]}...")

        try:
            self.begin_step("validate_question")
            is_valid, error_msg = validate_question(question)
            # 安全问题被拒绝是预期结果，标记 blocked 而不是 error，避免节点误报告警。
            self.end_step("validate_question", "ok" if is_valid else "blocked", "" if is_valid else error_msg)
            if not is_valid:
                return self._create_error_response(message, error_msg)

            sql = ""
            explanation = ""
            params: list = []
            strategy: Dict = {"approach": "direct"}
            optimized = False
            rows: list[dict] = []
            columns: list[str] = []
            plan_dict: dict = {}

            if approval_confirm:
                # ===== 确认请求：执行冻结计划，跳过重新生成 =====
                self.begin_step("approval_gate")
                frozen = approval_store.fetch(approval_confirm)
                if not frozen:
                    self.end_step("approval_gate", "error", "approval_expired")
                    audit_policy_decision(
                        actor=actor, sql="", decision="rejected",
                        reason="approval_expired", fingerprint=approval_confirm,
                        detail="审批计划不存在或已过期",
                    )
                    return self._create_error_response(message, "审批计划不存在或已过期，请重新生成查询")
                if sql_fingerprint(frozen.get("sql", "")) != approval_confirm:
                    self.end_step("approval_gate", "error", "fingerprint_mismatch")
                    audit_policy_decision(
                        actor=actor, sql=frozen.get("sql", ""), decision="rejected",
                        reason="fingerprint_mismatch", fingerprint=approval_confirm,
                        detail="审批指纹校验失败，计划可能被篡改",
                    )
                    return self._create_error_response(message, "审批指纹校验失败，计划可能被篡改")
                # 执行冻结的 SQL：不信任本次重新生成的结果，保证展示与执行一致
                sql = frozen["sql"]
                explanation = frozen.get("explanation", "")
                approval_store.consume(approval_confirm)
                audit_policy_decision(
                    actor=actor, sql=sql, decision="approved",
                    reason=frozen.get("reason", ""), fingerprint=approval_confirm,
                )
                self.end_step("approval_gate")
                self.log(f"执行已确认的审批计划 [{frozen.get('reason', '')}]")

                self.begin_step("execute_sql")
                frozen_params = frozen.get("params") or []
                if frozen_params:
                    # 编译产物是 `?` 参数化 SQL：必须绑定冻结时保存的 params
                    from app.db.connection import execute_warehouse_sql
                    rows_raw, columns = execute_warehouse_sql(sql, frozen_params)
                    rows = [dict(zip(columns, r)) for r in rows_raw]
                else:
                    rows, columns = run_sql(sql, strict=True)
                self.end_step("execute_sql")
            else:
                # ===== 首次请求：planner → compiler → approval_gate → execute =====
                self.begin_step("plan_and_compile")
                try:
                    sql, params, explanation, plan_dict = _plan_and_compile(question)
                    self.end_step("plan_and_compile", "ok", "")
                    from loguru import logger as _lg
                    _lg.info(
                        "[{}] plan: metric={} dims={} params={}",
                        self.name, plan_dict.get("metric"),
                        plan_dict.get("dimensions"), params,
                    )
                except PlanClarificationNeeded as need:
                    # 口径不明确：停下等用户澄清，不猜 SQL
                    self.end_step("plan_and_compile", "blocked", need.reason[:120])
                    self.log(f"口径不明确，等待澄清：{need.reason[:80]}")
                    return Message(
                        sender=self.name,
                        receiver=message.sender,
                        msg_type=MessageType.STATUS,
                        content={
                            "stage": "clarify",
                            "needs_clarification": True,
                            "reason": need.reason,
                            "missing_fields": need.missing_fields,
                            "plan": need.plan,
                            "question": question,
                        },
                        conversation_id=message.conversation_id,
                    )
                except PlanNotSupported as unsupported:
                    # 业务性拒绝：口径不支持，明确告知而不是伪装成系统故障
                    self.end_step("plan_and_compile", "blocked", unsupported.reason[:120])
                    self.log(f"问题不在支持范围：{unsupported.reason[:80]}")
                    return Message(
                        sender=self.name,
                        receiver=message.sender,
                        msg_type=MessageType.STATUS,
                        content={
                            "stage": "rejected",
                            "not_supported": True,
                            "reason": unsupported.reason,
                            "question": question,
                        },
                        conversation_id=message.conversation_id,
                    )
                except Exception as exc:
                    self.end_step("plan_and_compile", "error", str(exc)[:120])
                    return self._create_error_response(message, f"查询计划生成失败: {exc}")

                # 统一审批闸：编译产物同样要过一遍 assess_risk
                self.begin_step("approval_gate")
                verdict = assess_risk(sql)
                if verdict.decision == "rejected":
                    self.end_step("approval_gate", "error", verdict.reason)
                    audit_policy_decision(
                        actor=actor, sql=sql, decision="rejected",
                        reason=verdict.reason, detail=verdict.detail,
                    )
                    return self._create_error_response(message, verdict.detail or "SQL 被拒绝")
                if verdict.decision == "needs_approval":
                    fp = approval_store.freeze(
                        question, sql, explanation, verdict.reason, params=params
                    )
                    audit_policy_decision(
                        actor=actor, sql=sql, decision="needs_approval",
                        reason=verdict.reason, fingerprint=fp, detail=verdict.detail,
                    )
                    self.end_step("approval_gate", "blocked", verdict.reason)
                    self.log(f"查询需人工确认 [{verdict.reason}]，已冻结计划")
                    return Message(
                        sender=self.name,
                        receiver=message.sender,
                        msg_type=MessageType.STATUS,
                        content={
                            "approval_required": True,
                            "stage": "needs_approval",
                            "sql": sql,
                            "explanation": explanation,
                            "fingerprint": fp,
                            "approval_reason": verdict.reason,
                            "approval_detail": verdict.detail,
                            "question": question,
                        },
                        conversation_id=message.conversation_id,
                    )
                audit_policy_decision(
                    actor=actor, sql=sql, decision="allow",
                    reason=verdict.reason, fingerprint=sql_fingerprint(sql),
                )
                self.end_step("approval_gate")

                self.begin_step("execute_sql")
                if params:
                    # 受控链路：compiler 出的参数化 SQL，用 execute_warehouse_sql 绑定 params
                    from app.db.connection import execute_warehouse_sql
                    rows_raw, columns = execute_warehouse_sql(sql, params)
                    rows = [dict(zip(columns, r)) for r in rows_raw]
                else:
                    # 无参数计划（理论兜底）：直接过闸执行
                    rows, columns = run_sql(sql, strict=True)
                self.end_step("execute_sql")

            original_count = len(rows)
            sampled = original_count > 100
            if sampled:
                self.begin_step("sample")
                rows = rows[:100]
                self.end_step("sample")
                self.log(f"结果采样: {original_count} -> {len(rows)} 条")

            result = {
                "sql": sql,
                "explanation": explanation,
                "data": rows,
                "columns": columns,
                "row_count": len(rows),
                "original_row_count": original_count,
                "sampled": sampled,
                "plan": plan_dict,
            }

            self.shared_memory.set("sql_result", result)

            return Message(
                sender=self.name,
                receiver=message.sender,
                msg_type=MessageType.RESULT,
                content=result,
                conversation_id=message.conversation_id,
            )

        except Exception as e:
            self.fail_open_steps(str(e))
            self.log(f"SQL处理失败: {e}", "error")
            return self._create_error_response(message, str(e))

    def _analyze_query_strategy(self, question: str) -> Dict:
        """自主分析查询策略"""
        question_lower = question.lower()
        
        strategy = {
            "approach": "direct",
            "needs_optimization": False,
            "expected_complexity": "simple"
        }
        
        # 自主决策：判断查询复杂度
        if any(kw in question_lower for kw in ["对比", "比较", "趋势", "变化"]):
            strategy["approach"] = "comparative"
            strategy["expected_complexity"] = "complex"
        
        if any(kw in question_lower for kw in ["最多", "最少", "排名", "top"]):
            strategy["approach"] = "ranking"
            strategy["needs_optimization"] = True
        
        if any(kw in question_lower for kw in ["平均", "总计", "汇总", "统计"]):
            strategy["approach"] = "aggregation"
        
        return strategy
    
    def _should_optimize(self, sql: str) -> bool:
        """自主决策是否需要优化"""
        # 简单规则：如果SQL很长或包含子查询，可能需要优化
        return len(sql) > 200 or sql.upper().count("SELECT") > 1
    
    def _optimize_sql(self, sql: str) -> str:
        """优化SQL"""
        # 基础优化：确保有LIMIT
        if "LIMIT" not in sql.upper():
            sql = sql.rstrip(";") + " LIMIT 1000;"
        return sql
    
    def _create_error_response(self, message: Message, error: str) -> Message:
        """创建错误响应"""
        return Message(
            sender=self.name,
            receiver=message.sender,
            msg_type=MessageType.ERROR,
            content={"error": error, "agent": self.name},
            conversation_id=message.conversation_id
        )


class AnalysisAgent(BaseAgent):
    """分析专家Agent - 自主决策分析角度和方法"""
    
    def __init__(self, shared_memory: SharedMemory):
        super().__init__(
            name="AnalysisAgent",
            role=AgentRole.ANALYSIS,
            description="分析专家，负责解读数据、发现模式、生成业务洞察",
            shared_memory=shared_memory
        )
        self.tools = [
            {"name": "interpret_data", "description": "解读数据含义"},
            {"name": "find_patterns", "description": "发现数据模式"},
            {"name": "detect_anomalies", "description": "检测异常数据"},
        ]
    
    async def process(self, message: Message) -> Optional[Message]:
        """处理分析任务"""
        task = message.content.get("task", "")
        context = message.content.get("context", {})
        
        # 获取SQL结果
        self.begin_step("load_data")
        sql_result = self.shared_memory.get("sql_result", {})
        data = sql_result.get("data", [])
        question = context.get("current_plan", {}).get("question", "")
        self.end_step("load_data")
        
        self.log(f"开始分析数据: {len(data)} 条记录")
        
        try:
            # 1. 自主决策：选择分析方法
            self.begin_step("select_method")
            analysis_method = self._select_analysis_method(question, data)
            self.end_step("select_method")
            self.log(f"分析方法: {analysis_method}")
            
            # 2. 执行分析
            self.begin_step("perform_analysis")
            analysis = await self._perform_analysis(data, question, analysis_method)
            self.end_step("perform_analysis")
            
            # 3. 自主决策：是否需要深入分析
            if self._needs_deep_analysis(analysis):
                self.begin_step("deep_analysis")
                deep_insights = await self._deep_analysis(data, analysis)
                analysis["deep_insights"] = deep_insights
                self.end_step("deep_analysis")
            
            # 4. 生成业务洞察
            self.begin_step("insights")
            insights = self._generate_insights(analysis, question)
            self.end_step("insights")
            
            result = {
                "analysis": analysis.get("summary", ""),
                "details": analysis,
                "insights": insights,
                "method_used": analysis_method,
                "data_quality": self._assess_data_quality(data)
            }
            
            self.shared_memory.set("analysis_result", result)
            
            return Message(
                sender=self.name,
                receiver=message.sender,
                msg_type=MessageType.RESULT,
                content=result,
                conversation_id=message.conversation_id
            )
            
        except Exception as e:
            self.fail_open_steps(str(e))
            self.log(f"分析失败: {e}", "error")
            return Message(
                sender=self.name,
                receiver=message.sender,
                msg_type=MessageType.ERROR,
                content={"error": str(e), "agent": self.name},
                conversation_id=message.conversation_id
            )
    
    def _select_analysis_method(self, question: str, data: List[Dict]) -> str:
        """自主选择分析方法"""
        if not data:
            return "empty"
        
        question_lower = question.lower()
        
        # 自主决策：根据问题类型选择方法
        if any(kw in question_lower for kw in ["趋势", "变化", "对比"]):
            return "trend_analysis"
        elif any(kw in question_lower for kw in ["分布", "比例", "占比"]):
            return "distribution_analysis"
        elif any(kw in question_lower for kw in ["异常", "问题", "风险"]):
            return "anomaly_detection"
        elif any(kw in question_lower for kw in ["排名", "top", "最好", "最差"]):
            return "ranking_analysis"
        else:
            return "summary_analysis"
    
    async def _perform_analysis(
        self, data: List[Dict], question: str, method: str
    ) -> Dict:
        """执行分析"""
        analysis = {"method": method, "data_points": len(data)}
        
        if method == "empty":
            analysis["summary"] = "没有数据可供分析"
            return analysis
        
        # 基础统计分析
        if data and isinstance(data[0], dict):
            numeric_fields = [
                k for k, v in data[0].items() 
                if isinstance(v, (int, float))
            ]
            
            for field in numeric_fields:
                values = [d.get(field, 0) for d in data if d.get(field) is not None]
                if values:
                    analysis[f"{field}_stats"] = {
                        "mean": sum(values) / len(values),
                        "min": min(values),
                        "max": max(values),
                        "count": len(values)
                    }
        
        analysis["summary"] = f"基于{method}方法，分析了{len(data)}条数据"
        
        return analysis
    
    def _needs_deep_analysis(self, analysis: Dict) -> bool:
        """自主决策是否需要深入分析"""
        # 如果数据量大或有异常值，需要深入分析
        data_points = analysis.get("data_points", 0)
        return data_points > 50
    
    async def _deep_analysis(self, data: List[Dict], basic_analysis: Dict) -> Dict:
        """深入分析：优先 LLM 解读，失败时回退原占位实现。"""
        fallback = {
            "correlation": "需要更多数据进行相关性分析",
            "trend": "数据呈现一定趋势",
            "anomalies": [],
            "source": "rule",
        }
        try:
            payload = _agent_llm_json(
                DEEP_ANALYSIS_SYSTEM,
                json.dumps(
                    {"statistics": basic_analysis, "sample": data[:10]},
                    ensure_ascii=False,
                    default=str,
                ),
            )
            result = {
                "correlation": str(payload.get("correlation") or ""),
                "trend": str(payload.get("trend") or ""),
                "anomalies": payload.get("anomalies")
                if isinstance(payload.get("anomalies"), list)
                else [],
                "source": "llm",
            }
            if not result["correlation"] and not result["trend"]:
                raise ValueError("LLM 返回的深度分析为空")
            return result
        except Exception as exc:  # noqa: BLE001 —— 分析增强失败不影响主流程
            self.log(f"深度分析 LLM 失败，回退占位实现: {exc}", "warning")
            return fallback

    def _generate_insights(self, analysis: Dict, question: str) -> List[Dict]:
        """生成业务洞察：优先 LLM，校验失败时回退模板实现。"""
        try:
            payload = _agent_llm_json(
                INSIGHTS_SYSTEM,
                json.dumps(
                    {"question": question, "analysis": analysis},
                    ensure_ascii=False,
                    default=str,
                ),
            )
            raw = payload.get("insights")
            if not isinstance(raw, list):
                raise ValueError("insights 字段不是数组")
            insights: List[Dict] = []
            for item in raw[:5]:
                if not isinstance(item, dict):
                    continue
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                importance = item.get("importance")
                if importance not in ("high", "medium", "low"):
                    importance = "medium"
                insights.append({
                    "type": str(item.get("type") or "llm"),
                    "content": content,
                    "importance": importance,
                })
            if not insights:
                raise ValueError("LLM 未生成有效洞察")
            return insights
        except Exception as exc:  # noqa: BLE001
            self.log(f"洞察生成 LLM 失败，回退模板实现: {exc}", "warning")
            return self._template_insights(analysis)

    def _template_insights(self, analysis: Dict) -> List[Dict]:
        """原模板洞察：LLM 不可用时的兜底，保证输出结构稳定。"""
        insights = []

        # 基于分析结果生成洞察
        if analysis.get("data_points", 0) > 0:
            insights.append({
                "type": "data_summary",
                "content": f"共分析了 {analysis['data_points']} 条数据",
                "importance": "medium"
            })

        # 检查是否有统计数据
        for key, value in analysis.items():
            if isinstance(value, dict) and "mean" in value:
                insights.append({
                    "type": "statistical",
                    "content": f"{key} 平均值为 {value['mean']:.2f}",
                    "importance": "high"
                })

        return insights
    
    def _assess_data_quality(self, data: List[Dict]) -> Dict:
        """评估数据质量"""
        if not data:
            return {"quality": "no_data", "score": 0}
        
        total_fields = 0
        null_fields = 0
        
        for row in data:
            for key, value in row.items():
                total_fields += 1
                if value is None:
                    null_fields += 1
        
        completeness = (total_fields - null_fields) / total_fields if total_fields > 0 else 0
        
        return {
            "quality": "good" if completeness > 0.9 else "fair" if completeness > 0.7 else "poor",
            "score": round(completeness * 100, 1),
            "total_fields": total_fields,
            "null_fields": null_fields
        }


class ReportAgent(BaseAgent):
    """报告专家Agent - 自主决策报告结构和重点"""
    
    def __init__(self, shared_memory: SharedMemory):
        super().__init__(
            name="ReportAgent",
            role=AgentRole.REPORT,
            description="报告专家，负责整合分析结果、生成运营建议、输出结构化报告",
            shared_memory=shared_memory
        )
        self.tools = [
            {"name": "generate_recommendations", "description": "生成运营建议"},
            {"name": "format_report", "description": "格式化报告"},
            {"name": "prioritize_insights", "description": "洞察优先级排序"},
        ]
    
    async def process(self, message: Message) -> Optional[Message]:
        """处理报告生成任务"""
        task = message.content.get("task", "")
        context = message.content.get("context", {})
        
        # 获取之前的分析结果
        sql_result = self.shared_memory.get("sql_result", {})
        analysis_result = self.shared_memory.get("analysis_result", {})
        question = context.get("current_plan", {}).get("question", "")
        
        self.log("开始生成报告...")
        
        try:
            # 1. 自主决策：确定报告重点
            self.begin_step("determine_focus")
            focus = self._determine_focus(question, sql_result, analysis_result)
            self.end_step("determine_focus")
            self.log(f"报告重点: {focus}")
            
            # 2. 生成运营建议
            self.begin_step("recommendations")
            recommendations = self._generate_recommendations(
                question, sql_result, analysis_result, focus
            )
            self.end_step("recommendations")
            
            # 3. 自主决策：建议优先级排序
            self.begin_step("prioritize")
            prioritized = self._prioritize_recommendations(recommendations)
            self.end_step("prioritize")
            
            # 4. 生成摘要
            self.begin_step("summary")
            summary = self._generate_summary(
                question, sql_result, analysis_result, prioritized
            )
            self.end_step("summary")
            
            # 5. 格式化输出
            self.begin_step("format")
            formatted = self._format_output(summary, prioritized, analysis_result)
            self.end_step("format")
            
            result = {
                "summary": summary,
                "recommendations": prioritized,
                "formatted_output": formatted,
                "focus_areas": focus,
                "confidence": self._calculate_confidence(analysis_result)
            }
            
            self.shared_memory.set("report_result", result)
            
            return Message(
                sender=self.name,
                receiver=message.sender,
                msg_type=MessageType.RESULT,
                content=result,
                conversation_id=message.conversation_id
            )
            
        except Exception as e:
            self.fail_open_steps(str(e))
            self.log(f"报告生成失败: {e}", "error")
            return Message(
                sender=self.name,
                receiver=message.sender,
                msg_type=MessageType.ERROR,
                content={"error": str(e), "agent": self.name},
                conversation_id=message.conversation_id
            )
    
    def _determine_focus(
        self, question: str, sql_result: Dict, analysis_result: Dict
    ) -> List[str]:
        """自主确定报告重点"""
        focus = []
        question_lower = question.lower()
        
        # 自主决策：根据问题和数据确定重点
        if any(kw in question_lower for kw in ["售后", "退款", "退货"]):
            focus.append("after_sale_performance")
        
        if any(kw in question_lower for kw in ["买家", "会员", "分层"]):
            focus.append("buyer_analysis")
        
        if any(kw in question_lower for kw in ["订单", "成交额", "收入", "金额"]):
            focus.append("order_analysis")
        
        if analysis_result.get("insights"):
            for insight in analysis_result["insights"]:
                if insight.get("importance") == "high":
                    focus.append("key_insight")
                    break
        
        if not focus:
            focus.append("general_overview")
        
        return focus
    
    def _generate_recommendations(
        self,
        question: str,
        sql_result: Dict,
        analysis_result: Dict,
        focus: List[str]
    ) -> List[Dict]:
        """生成运营建议：优先 LLM，校验失败时回退模板实现。"""
        insights = analysis_result.get("insights", [])
        try:
            payload = _agent_llm_json(
                RECOMMENDATIONS_SYSTEM,
                json.dumps({
                    "question": question,
                    "focus_areas": focus,
                    "insights": insights,
                    "statistics": analysis_result.get("details", {}),
                    "row_count": sql_result.get("row_count", 0),
                }, ensure_ascii=False, default=str),
                switch="REPORT_USE_LLM",
            )
            raw = payload.get("recommendations")
            if not isinstance(raw, list):
                raise ValueError("recommendations 字段不是数组")
            recommendations: List[Dict] = []
            for item in raw[:5]:
                if not isinstance(item, dict):
                    continue
                action = str(item.get("action") or "").strip()
                if not action:
                    continue
                priority = item.get("priority")
                if priority not in ("high", "medium", "low"):
                    priority = "low"
                # basis 缺失时用首条洞察补齐，保证每条建议有据可查
                basis = item.get("basis") or (insights[0].get("content") if insights else "")
                recommendations.append({
                    "category": str(item.get("category") or "llm"),
                    "action": action,
                    "priority": priority,
                    "basis": basis,
                })
            if not recommendations:
                raise ValueError("LLM 未生成有效建议")
            # LLM 条数不稳定：不足 3 条时用模板建议去重补齐，保证报告不单薄
            if len(recommendations) < 3:
                for extra in self._template_recommendations(sql_result, analysis_result, focus):
                    if len(recommendations) >= 3:
                        break
                    if all(extra["action"] != r["action"] for r in recommendations):
                        recommendations.append(extra)
            return recommendations
        except Exception as exc:  # noqa: BLE001 —— 报告增强失败不影响主流程
            self.log(f"建议生成 LLM 失败，回退模板实现: {exc}", "warning")
            return self._template_recommendations(sql_result, analysis_result, focus)

    def _template_recommendations(
        self, sql_result: Dict, analysis_result: Dict, focus: List[str]
    ) -> List[Dict]:
        """原模板建议：LLM 不可用时的兜底。"""
        recommendations = []

        # 基于分析结果生成建议
        insights = analysis_result.get("insights", [])

        for insight in insights:
            if insight.get("type") == "statistical":
                recommendations.append({
                    "category": "data_driven",
                    "action": f"关注 {insight['content']}",
                    "priority": "high" if insight.get("importance") == "high" else "medium",
                    "basis": insight
                })

        # 基于焦点生成建议
        if "after_sale_performance" in focus:
            recommendations.append({
                "category": "after_sale",
                "action": "分析各售后原因的退款结构与完成率，优化售后处理策略",
                "priority": "high",
                "basis": "退款率与售后原因分析"
            })

        if "buyer_analysis" in focus:
            recommendations.append({
                "category": "buyer",
                "action": "关注下单买家数与买家分层结构，制定复购激励措施",
                "priority": "medium",
                "basis": "买家分层分析"
            })

        # 通用建议
        if sql_result.get("row_count", 0) > 0:
            recommendations.append({
                "category": "general",
                "action": "数据已获取，建议深入分析具体维度",
                "priority": "low",
                "basis": "数据分析完成"
            })

        return recommendations
    
    def _prioritize_recommendations(self, recommendations: List[Dict]) -> List[Dict]:
        """自主决策：建议优先级排序"""
        priority_order = {"high": 0, "medium": 1, "low": 2}
        return sorted(
            recommendations,
            key=lambda x: priority_order.get(x.get("priority", "low"), 3)
        )
    
    def _generate_summary(
        self,
        question: str,
        sql_result: Dict,
        analysis_result: Dict,
        recommendations: List[Dict]
    ) -> str:
        """生成摘要：优先 LLM 写结论，失败时回退模板。"""
        try:
            payload = _agent_llm_json(
                SUMMARY_SYSTEM,
                json.dumps({
                    "question": question,
                    "row_count": sql_result.get("row_count", 0),
                    "insights": analysis_result.get("insights", []),
                    "recommendations": recommendations,
                }, ensure_ascii=False, default=str),
                switch="REPORT_USE_LLM",
            )
            summary = str(payload.get("summary") or "").strip()
            if not summary:
                raise ValueError("LLM 返回的摘要为空")
            return summary
        except Exception as exc:  # noqa: BLE001
            self.log(f"摘要生成 LLM 失败，回退模板实现: {exc}", "warning")
            return self._template_summary(question, sql_result, analysis_result, recommendations)

    def _template_summary(
        self,
        question: str,
        sql_result: Dict,
        analysis_result: Dict,
        recommendations: List[Dict]
    ) -> str:
        """原模板摘要：LLM 不可用时的兜底。"""
        data_count = sql_result.get("row_count", 0)
        insights_count = len(analysis_result.get("insights", []))
        recs_count = len(recommendations)

        summary = f"针对问题「{question}」，系统分析了 {data_count} 条数据，"
        summary += f"发现了 {insights_count} 个业务洞察，"
        summary += f"提出了 {recs_count} 条运营建议。"

        if recommendations:
            high_priority = [r for r in recommendations if r.get("priority") == "high"]
            if high_priority:
                summary += f"其中 {len(high_priority)} 条为高优先级建议，建议重点关注。"

        return summary
    
    def _format_output(
        self, summary: str, recommendations: List[Dict], analysis_result: Dict
    ) -> str:
        """格式化输出"""
        output = f"## 分析摘要\n\n{summary}\n\n"
        
        output += "## 运营建议\n\n"
        for i, rec in enumerate(recommendations, 1):
            priority_emoji = "🔴" if rec["priority"] == "high" else "🟡" if rec["priority"] == "medium" else "🟢"
            output += f"{i}. {priority_emoji} **{rec['category']}**: {rec['action']}\n"
        
        if analysis_result.get("insights"):
            output += "\n## 关键洞察\n\n"
            for insight in analysis_result["insights"][:3]:
                output += f"- {insight['content']}\n"
        
        return output
    
    def _calculate_confidence(self, analysis_result: Dict) -> float:
        """计算置信度"""
        # 基于数据质量和分析结果计算置信度
        data_quality = analysis_result.get("data_quality", {})
        quality_score = data_quality.get("score", 50)
        
        insights_count = len(analysis_result.get("insights", []))
        
        # 基础置信度
        confidence = 0.5
        
        # 数据质量加分
        confidence += (quality_score / 100) * 0.3
        
        # 洞察数量加分
        if insights_count > 0:
            confidence += min(insights_count * 0.05, 0.2)
        
        return round(min(confidence, 1.0), 2)