"""规划器：把一条用户消息变成结构化决策。

- 模型只加载 policy + 目录工具 + 输出 Schema；
- 通过 read_catalog 工具拿目录，看不到物理 schema；
- 输出必须是 Decision JSON，缺字段直接判为无效，不做宽容修补。
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List

from loguru import logger
from openai import OpenAI

from app import llm_usage
from app.config import settings
from app.nlsql.semantic.catalog import CATALOG, Catalog, load_resource
from app.nlsql.semantic.types import Decision, Session

_MAX_TOTAL_ROUNDS = 5
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)
_REJECT_HINT = re.compile(r"不支持|不受支持|超出支持范围|无法支持|故reject")

# planner 侧的技术性失败（模型未配置 / 输出不合法）不等于「问题不支持」，
# 调用方靠这个前缀区分「该告诉用户重试」还是「该告诉用户不支持」。
PLANNER_UNAVAILABLE = ("模型输出格式错误", "模型未配置")


def interpret(session: Session, catalog: Catalog = CATALOG) -> Decision:
    """调用模型生成决策；没有 API Key 时降级为明确拒绝。

    目录直接内联进 prompt，不走 tool_call 往返：当前模型在 tools 与
    response_format=json_object 同时开启时，会把工具调用或输入消息原样
    回显成文本（实测 6 次里 5 次），导致决策 JSON 始终解析失败。
    内联后单轮即可稳定产出决策。
    """
    if not settings.llm_api_key:
        return Decision(
            status="reject",
            reason="模型未配置：缺少 LLM_API_KEY，语义查询暂不可用",
            tables=[],
            evidence={},
        )

    client = OpenAI(api_key=settings.llm_api_key, base_url=settings.llm_base_url)
    messages: List[Dict[str, Any]] = [
        {"role": "system", "content": load_resource("policy.txt")},
        {
            "role": "system",
            "content": "可用目录（指标、维度、模型与口径，唯一依据）：\n" + catalog.read_catalog(),
        },
        {
            "role": "system",
            "content": "输出必须符合以下 JSON Schema，只输出 JSON：\n" + load_resource("decision-schema.json"),
        },
        {
            "role": "user",
            "content": json.dumps({"messages_oldest_first": session.messages}, ensure_ascii=False),
        },
    ]

    for attempt in range(_MAX_TOTAL_ROUNDS):
        response = _create_completion(client, messages)
        message = response.choices[0].message
        content = message.content or ""
        try:
            return parse_decision(content)
        except Exception as exc:  # noqa: BLE001 —— 格式错误先纠正重试，不直接判失败
            if attempt >= _MAX_TOTAL_ROUNDS - 1:
                raise
            logger.warning("模型输出不是合法 Decision，重试第 {} 次: {}", attempt + 1, exc)
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"上一条输出不合法：{exc}。请只输出符合 decision-schema.json 的 Decision JSON，"
                        "不要复述或回显输入消息，不要解释，不要 Markdown 代码块。"
                    ),
                }
            )

    raise ValueError("模型未在限定轮次内给出决策")


def _create_completion(client, messages):
    """优先用 response_format=json_object 约束输出；服务端不支持时自动回退。

    只做“尝试 → 识别明确报错 → 去掉 response_format 重试”，不吞其他异常。
    """
    kwargs: Dict[str, Any] = {
        "model": settings.llm_model,
        "messages": messages,
        "temperature": 0,
    }
    if settings.llm_json_mode:
        kwargs["response_format"] = {"type": "json_object"}
    try:
        response = client.chat.completions.create(**kwargs)
    except Exception as exc:  # noqa: BLE001 —— 只对 json mode 不兼容做回退
        text = str(exc).lower()
        unsupported = "response_format" in text or "json mode" in text or "json_object" in text
        if settings.llm_json_mode and unsupported:
            logger.warning("服务端不支持 response_format，回退普通输出: {}", exc)
            kwargs.pop("response_format", None)
            response = client.chat.completions.create(**kwargs)
        else:
            raise
    llm_usage.record(getattr(response, "usage", None))
    return response


def parse_decision(raw: str) -> Decision:
    """解析并做完整性检查；模型输出缺字段时视为无效。"""
    text = _FENCE_RE.sub("", raw.strip())
    payload = json.loads(text)

    decision = Decision.model_validate(payload)

    # 模型有时把「不支持」写成 query + 空 plan，这里改判 reject
    if (
        decision.status == "query"
        and decision.plan is None
        and decision.reason
        and _REJECT_HINT.search(decision.reason)
    ):
        decision.status = "reject"

    if not decision.status or not decision.reason:
        raise ValueError("incomplete structured decision")
    if decision.status != "reject" and decision.plan is None:
        raise ValueError("incomplete structured decision")
    return decision


def safe_interpret(session: Session, catalog: Catalog = CATALOG) -> Decision:
    """规划节点的容错包装：异常不抛给图，落成 error 阶段的决策。"""
    try:
        return interpret(session, catalog)
    except Exception as exc:  # noqa: BLE001 —— 模型输出、网络、配额都可能失败
        logger.warning("语义规划失败: {}", exc)
        return Decision(status="reject", reason=f"模型输出格式错误：{exc}", tables=[], evidence={})
