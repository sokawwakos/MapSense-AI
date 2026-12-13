"""固定第 12 条：确定性工具结果回传模型，做**有限**的下一步/退出决策。

链路（可复现，四段）：
    ① 模型解析意图（spatial_qa.QaIntentResult，只出 id）
    ② 后端确定性工具执行（sensory.perceive / rehearse / spatial_qa.answer）
    ③ 工具结果 + unknown 状态原样回传模型（本模块 build_feedback_prompt）
    ④ 模型再决策（本模块 ToolDecision：交付 / 换目标重试一次 / 退出拒答）

硬性约束（与 V1.0 数据真实性红线一致）：
- 模型再决策**只能选动作和候选清单里的 id**，永远不能写事实文案；
  最终 speech 始终来自确定性工具，模型不参与措辞。
- 再决策最多一轮（retry 只允许一次），避免开放式智能体循环。
- 再决策提出的 id 若不在候选清单，直接判为无效并退出，不做猜测。
- 再决策调用失败不影响已得到的确定性答案：记录 unavailable，交付确定性结果。
"""

from __future__ import annotations

import json
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .client import AIClient, AIError
from .spatial_qa import QaIntentResult


class DecisionAction(str, Enum):
    DELIVER = "deliver"                  # 确定性结果足以回答，直接交付
    RETRY_OTHER_SPACE = "retry_other_space"  # 结果指向错误/不确定，换一个候选空间重跑同一工具
    EXIT_NO_ANSWER = "exit_no_answer"    # 数据不足，退出并如实拒答


class ToolDecision(BaseModel):
    """模型在看到确定性工具结果后唯一允许输出的结构。"""

    model_config = ConfigDict(extra="forbid")

    action: DecisionAction
    space_id: str | None = Field(default=None, description="retry 时的目标空间 id，必须来自候选清单")
    reason: str = Field(default="", description="选择该动作的依据，必须引用工具结果中的字段")
    unknown_fields: list[str] = Field(
        default_factory=list,
        description="工具结果中仍为 unknown/null 的关键字段名",
    )


DECISION_SYSTEM_PROMPT = """你在审查一次「确定性空间工具」的执行结果，决定下一步动作。

你不是回答者，也不生成任何面向用户的事实文案。你只能三选一：
1. deliver：工具结果确实回答了用户问题（允许结果里含 unknown，只要如实保留 unknown）。
2. retry_other_space：工具结果指向的空间明显不是用户问的那个，或结果为空/不可达，
   而候选清单里存在更合适的空间；此时 space_id 必须来自候选清单。
3. exit_no_answer：候选清单与工具结果都不足以回答（例如没有该类设施、信息未核验到可用程度），
   必须如实退出，绝不换一种说法硬答。

硬性规则：
- 工具结果里 traversable=null、accessible=null、has_scale=false、verification=ai_proposed
  这类 unknown/未核验状态**不得被当作已知**，也不得因为想回答用户就把它解释成确定值。
- 不得因为工具结果里没有就编造。
- 只输出 JSON，不要解释文字，不要 Markdown 代码块。"""


def _compact_tool_result(tool_result: dict[str, Any]) -> dict[str, Any]:
    """只回传决策需要的字段，避免把整份图纸塞回模型。"""
    keep = (
        "grounded",
        "intent",
        "reason",
        "focus_space_id",
        "focus_connector_ids",
        "path_space_ids",
        "possible",
        "confidence",
        "hops",
        "verified_hops",
        "unverified_hops",
        "edge_states",
        "unreachable_label",
        "space_ids",
        "connector_ids",
    )
    out: dict[str, Any] = {k: tool_result[k] for k in keep if k in tool_result}
    out["speech"] = tool_result.get("speech")
    p = tool_result.get("perception") or {}
    if p:
        out["perception_summary"] = {
            "space_id": (p.get("observer") or {}).get("space_id"),
            "space_name": (p.get("observer") or {}).get("space_name"),
            "facilities": [
                {
                    "id": f.get("id"),
                    "name": f.get("name"),
                    "accessible": f.get("accessible"),
                }
                for f in (p.get("facilities") or [])
            ],
            "landmarks": [
                {
                    "space_id": l.get("space_id"),
                    "name": l.get("name"),
                    "connection_state": l.get("connection_state"),
                    "candidate_connected": l.get("candidate_connected"),
                    "traversable": l.get("traversable"),
                    "verification": l.get("verification"),
                    "movable": l.get("movable"),
                }
                for l in (p.get("landmarks") or [])
            ],
        }
    rep = tool_result.get("rehearsal") or {}
    if rep:
        out["rehearsal_summary"] = {
            "possible": rep.get("possible"),
            "confidence": rep.get("confidence"),
            "hops": rep.get("hops"),
            "verified_hops": rep.get("verified_hops"),
            "unverified_hops": rep.get("unverified_hops"),
            "space_ids": rep.get("space_ids"),
            "goal_name": rep.get("goal_name"),
            "reason": rep.get("reason"),
        }
    return out


def collect_unknown_fields(
    tool_result: dict[str, Any],
    perception: dict[str, Any] | None = None,
) -> list[str]:
    """从确定性工具结果里如实抽出 unknown/null 字段，供模型与前端共同看见。"""
    unknown: list[str] = []
    if tool_result.get("grounded") is False:
        unknown.append("answer.grounded=false")
    if tool_result.get("focus_space_id") is None:
        unknown.append("answer.focus_space_id=null")

    if perception is not None and not perception.get("has_scale", True):
        unknown.append("coordinate.has_scale=false")

    rep = tool_result.get("rehearsal") or {}
    if rep:
        if rep.get("confidence") == "unverified":
            unknown.append("rehearsal.confidence=unverified")
        if not rep.get("has_scale", True):
            unknown.append("coordinate.has_scale=false")
        if (rep.get("verified_hops") or 0) == 0 and (rep.get("hops") or 0) > 0:
            unknown.append("rehearsal.verified_hops=0")

    for p in (perception, tool_result.get("perception")):
        if not p:
            continue
        for f in p.get("facilities") or []:
            if f.get("accessible") is None:
                unknown.append(f"facility.{f.get('id')}.accessible=null")
        for l in p.get("landmarks") or []:
            if l.get("traversable") is None:
                unknown.append(f"connector.{l.get('connector_id')}.traversable=null")
    return sorted(set(unknown))


def build_feedback_prompt(
    question: str,
    intent: QaIntentResult,
    tool_name: str,
    tool_result: dict[str, Any],
    index: dict[str, Any],
    unknown_fields: list[str],
) -> str:
    """把「问题 + 已解析意图 + 工具名 + 工具真实结果 + unknown 清单 + 候选清单」交给模型。"""
    candidates = [
        {"space_id": s["id"], "name": s["name"], "kind_label": s.get("kind_label")}
        for s in index.get("spaces", [])
    ]
    return "\n\n".join(
        [
            f"用户问题：{question}",
            "第一步模型解析出的意图：",
            json.dumps(intent.model_dump(mode="json"), ensure_ascii=False),
            f"确定性工具：{tool_name}",
            "工具真实执行结果（不得改写）：",
            json.dumps(_compact_tool_result(tool_result), ensure_ascii=False),
            "其中仍为 unknown/null 的字段：",
            json.dumps(unknown_fields, ensure_ascii=False),
            "候选空间清单（retry 只能从这里选 space_id）：",
            json.dumps(candidates, ensure_ascii=False),
            "输出 JSON Schema：",
            str(ToolDecision.model_json_schema()),
        ]
    )


def decide(
    client: AIClient,
    question: str,
    intent: QaIntentResult,
    tool_name: str,
    tool_result: dict[str, Any],
    index: dict[str, Any],
    unknown_fields: list[str],
) -> tuple[ToolDecision | None, dict[str, Any]]:
    """第二次模型调用：看到工具结果后再决策。

    返回 (决策或 None, 证据记录)。调用/解析失败时决策为 None，
    证据里写明 status，由调用方交付确定性结果并如实标注未再决策。
    """
    evidence: dict[str, Any] = {
        "stage": "model_redecision",
        "tool": tool_name,
        "prompt_tool_result": _compact_tool_result(tool_result),
        "unknown_fields": unknown_fields,
    }
    try:
        parsed, result = client.chat_structured(
            [
                {"role": "system", "content": DECISION_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": build_feedback_prompt(
                        question, intent, tool_name, tool_result, index, unknown_fields
                    ),
                },
            ],
            ToolDecision,
            max_tokens=600,
        )
    except AIError as exc:
        evidence["status"] = "unavailable"
        evidence["error"] = str(exc)
        return None, evidence

    evidence["status"] = "decided"
    evidence["model"] = result.model
    evidence["elapsed_ms"] = round(result.elapsed_ms, 1)
    evidence["decision"] = parsed.model_dump(mode="json")
    return parsed, evidence
