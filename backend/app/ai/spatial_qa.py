"""P05 AI 空间问答：模型只做**受约束的意图解析**，事实由后端确定性生成。

为什么不让模型直接回答？
- 模型会补全"看起来合理"的门、坡道、米数，视障用户无法分辨真伪。
- 因此模型只被允许输出一组 id，且这些 id 必须来自后端下发的真实候选清单；
  任何命中不了的 id 都判为无效，直接拒答。
- 最终答复文本由 sensory.perceive / rehearse 生成，模型不参与措辞。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from ..spatial import sensory
from ..spatial.model import MapDocument


class QaIntent(str, Enum):
    DESCRIBE = "describe"          # 描述某个空间
    NEIGHBORS = "neighbors"        # 相邻/可通行空间
    DIRECTION = "direction"        # 某目标在什么方向
    PATH = "path"                  # 怎么走过去（任务预演）
    FACILITY = "facility"          # 某类设施在哪里
    CURRENT = "current"            # 我在哪里
    UNSUPPORTED = "unsupported"    # 数据无法回答


class QaIntentResult(BaseModel):
    """模型唯一允许输出的结构。字段全部是 id 或枚举，没有自由文本事实。"""

    model_config = ConfigDict(extra="forbid")

    intent: QaIntent
    space_id: str | None = Field(default=None, description="目标空间 id，必须来自候选清单")
    facility_id: str | None = Field(default=None, description="目标设施 id，必须来自候选清单")
    to_space_id: str | None = Field(default=None, description="路径终点空间 id")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    reason: str | None = Field(default=None, description="判定为 unsupported 的原因")


SYSTEM_PROMPT = """你是空间问答的意图解析器，不是回答者。

你只会做一件事：把用户问题映射成候选清单里**确实存在的** id。

硬性规则：
1. 只能使用候选清单中出现的 space_id / facility_id / to_space_id。清单里没有的，一律填 null 并把 intent 设为 unsupported。
2. 绝不输出任何关于距离、米数、门宽、无障碍条件、设施存在与否的事实性描述——那不是你的职责。
3. 清单里没有无障碍设施（电梯/坡道/无障碍卫生间）信息时，不得凭空选一个 id 顶上，必须 unsupported。
4. 用户问现场实时情况（现在有没有人、灯亮不亮、有没有障碍）时，必须 unsupported。
5. 用户问"某个空间里有哪些设施"这类清单式问题（不指定单一设施）时：intent 用 facility，facility_id 填 null，space_id 填那个空间的 id（问"我这里/本房间"就填观察者当前 space_id）。
6. 只输出 JSON，不要解释文字，不要 Markdown 代码块。"""


def build_user_prompt(
    index: dict[str, Any],
    perception: dict[str, Any],
    question: str,
) -> str:
    import json

    return "\n\n".join(
        [
            "候选清单（唯一可用数据来源）：",
            json.dumps(index, ensure_ascii=False),
            "观察者当前状态：",
            json.dumps(
                {
                    "space_id": perception["observer"]["space_id"],
                    "space_name": perception["observer"]["space_name"],
                    "reachable_space_ids": [
                        l["space_id"] for l in perception["landmarks"] if l["movable"]
                    ],
                },
                ensure_ascii=False,
            ),
            "输出 JSON Schema：",
            str(QaIntentResult.model_json_schema()),
            f"用户问题：{question}",
        ]
    )


def _resolve_space(doc: MapDocument, space_id: str | None, fallback: str) -> str | None:
    if not space_id:
        return fallback
    return space_id if doc.space_by_id(space_id) is not None else None


def _view_of(
    doc: MapDocument,
    sid: str,
    perception: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """返回 (被查询空间的感知结果, 播报视角)。

    查询目标 ≠ 观察者位置（S2-04 审查报告 F01）：
    当 `sid` 不是观察者所在空间时，感知结果只是"以目标空间为中心"的**数据视图**，
    观察者并没有在那里。此时把观察者真实名字写入 `here_space_name`，
    并以 `perspective="target"` 播报，杜绝「你现在位于目标空间」这类错误。
    """
    here = perception["observer"]["space_id"]
    if sid == here:
        return perception, "self"
    p = sensory.perceive(
        doc,
        sensory.Observer(space_id=sid, heading=perception["observer"]["heading_deg"]),
    )
    p = dict(p)
    p["here_space_id"] = here
    p["here_space_name"] = perception["observer"]["space_name"]
    return p, "target"


def answer(
    doc: MapDocument,
    intent: QaIntentResult,
    perception: dict[str, Any],
    question: str,
) -> dict[str, Any]:
    """把已校验的意图变成基于真实数据的答复。

    返回 `grounded=True` 表示答复内容全部来自真实数据；
    `grounded=False` 时 `speech` 是拒答文案，不含任何推测。
    """
    index = sensory.answerable_index(doc)
    by_id = {s["id"]: s for s in index["spaces"]}
    fac_by_id = {f["id"]: f for f in index["facilities"]}
    here = perception["observer"]["space_id"]

    def refuse(reason: str) -> dict[str, Any]:
        tail = reason if reason.endswith(("。", "；", "，")) else reason + "。"
        return {
            "grounded": False,
            "intent": intent.intent.value,
            "speech": (
                f"根据当前地图数据无法回答这个问题：{tail}"
                "我不会推测建筑设施、通行条件或距离。"
                f" {sensory.DISCLAIMER}"
            ),
            "reason": reason,
            "focus_space_id": None,
            "focus_connector_ids": [],
            "path_space_ids": [],
        }

    if intent.intent == QaIntent.UNSUPPORTED:
        return refuse(intent.reason or "问题超出已核验地图数据的范围")

    # 模型给的 id 必须真实存在，否则视为幻觉 → 拒答
    if intent.space_id and intent.space_id not in by_id:
        return refuse(f"空间标识 {intent.space_id} 不在地图数据中")
    if intent.to_space_id and intent.to_space_id not in by_id:
        return refuse(f"空间标识 {intent.to_space_id} 不在地图数据中")
    if intent.facility_id and intent.facility_id not in fac_by_id:
        return refuse(f"设施标识 {intent.facility_id} 不在地图数据中")

    if intent.intent == QaIntent.CURRENT:
        return {
            "grounded": True,
            "intent": intent.intent.value,
            "speech": sensory.narrate(perception, "full") + " " + sensory.DISCLAIMER,
            "focus_space_id": here,
            "focus_connector_ids": [l["connector_id"] for l in perception["landmarks"]],
            "path_space_ids": [],
            "perception": perception,
        }

    if intent.intent == QaIntent.DESCRIBE:
        sid = _resolve_space(doc, intent.space_id, here)
        if sid is None:
            return refuse("目标空间不存在")
        p, perspective = _view_of(doc, sid, perception)
        return {
            "grounded": True,
            "intent": intent.intent.value,
            "speech": sensory.narrate(p, "full", perspective) + " " + sensory.DISCLAIMER,
            "focus_space_id": sid,
            "focus_connector_ids": [l["connector_id"] for l in p["landmarks"]],
            "path_space_ids": [],
            "perspective": perspective,
            "observer_space_id": here,
            "perception": p if sid != here else None,
        }

    if intent.intent == QaIntent.NEIGHBORS:
        sid = _resolve_space(doc, intent.space_id, here)
        if sid is None:
            return refuse("目标空间不存在")
        p, perspective = _view_of(doc, sid, perception)
        movable = [l for l in p["landmarks"] if l["movable"]]
        blocked = [l for l in p["landmarks"] if not l["movable"]]
        parts = []
        if perspective == "target":
            parts.append(
                f"以下是目标空间{p['observer']['space_name']}的连通情况，"
                f"你当前所在位置是{perception['observer']['space_name']}。"
            )
        if movable:
            parts.append(
                "从"
                + p["observer"]["space_name"]
                + "可以走："
                + "；".join(
                    f"{l['space_name']}（{l['connector_kind_label']}，{l['statement']}）"
                    for l in movable
                )
                + "。"
            )
        if blocked:
            parts.append(
                "不能走："
                + "；".join(f"{l['space_name']}（{l['statement']}）" for l in blocked)
                + "。"
            )
        if p["adjacent_not_traversable"]:
            parts.append(
                "另外，与"
                + "、".join(a["space_name"] for a in p["adjacent_not_traversable"])
                + "共墙相邻但没有门洞，按红线视为不可通行。"
            )
        if not parts:
            parts.append("该空间没有任何连接体，也没有共墙相邻空间。")
        return {
            "grounded": True,
            "intent": intent.intent.value,
            "speech": "".join(parts) + " " + sensory.DISCLAIMER,
            "focus_space_id": sid,
            "focus_connector_ids": [l["connector_id"] for l in p["landmarks"]],
            "path_space_ids": [],
            "perspective": perspective,
            "observer_space_id": here,
        }

    if intent.intent == QaIntent.DIRECTION:
        sid = _resolve_space(doc, intent.space_id, here)
        if sid is None or sid == here:
            return refuse("需要一个不同于当前所在的目标空间")
        lm = next((l for l in perception["landmarks"] if l["space_id"] == sid), None)
        if lm:
            dir_text = (
                f"{lm['compass']}方向"
                if lm.get("direction_reference") == "true_north"
                else lm["compass"]
            )
            speech = (
                f"{lm['space_name']}通过{lm['connector_kind_label']}连接，位于你的"
                f"{lm['sector']}（{dir_text}），图上距离 {lm['distance_units']} 单位"
                + (
                    f"，约 {lm['distance_m']} 米。"
                    if lm["distance_m"] is not None
                    else "（无比例尺，不是米）。"
                )
                + lm["statement"]
                + "。 "
                + sensory.DISCLAIMER
            )
            return {
                "grounded": True,
                "intent": intent.intent.value,
                "speech": speech,
                "focus_space_id": sid,
                "focus_connector_ids": [lm["connector_id"]],
                "path_space_ids": [here, sid],
            }
        # 没有直接连接：只说图上方位，不编造可达性
        from ..spatial.geometry import bearing_degrees, bearing_label, geometry_centroid

        a = doc.space_by_id(here)
        b = doc.space_by_id(sid)
        assert a is not None and b is not None
        bearing = bearing_degrees(
            geometry_centroid(a.geometry), geometry_centroid(b.geometry), doc.coordinate_system
        )
        dir_text, ref = bearing_label(bearing, doc.coordinate_system)
        dir_phrase = f"{dir_text}方向" if ref == "true_north" else f"在{dir_text}"
        return {
            "grounded": True,
            "intent": intent.intent.value,
            "speech": (
                f"{b.name or sid}位于{dir_phrase}，"
                "但当前空间与它之间没有登记的连接体，不能直接过去；"
                "需要路径请换种问法。 " + sensory.DISCLAIMER
            ),
            "focus_space_id": sid,
            "focus_connector_ids": [],
            "path_space_ids": [here, sid],
        }

    if intent.intent == QaIntent.PATH:
        to_id = intent.to_space_id or intent.space_id
        if not to_id:
            return refuse("没有识别出目的地")
        rep = sensory.rehearse(doc, here, to_id)
        if not rep["possible"]:
            # F02：不可达原因必须与实际核验状态一致。已核验连接为 0 条时，
            # 绝不能说成「在已核验可通行的拓扑中不可达」。
            states = rep.get("edge_states") or {}
            state_text = (
                f"当前登记连接体：已核验 {states.get('verified', 0)} 条、"
                f"候选未核验 {states.get('candidate_only', 0)} 条、"
                f"通行条件未知 {states.get('unknown', 0)} 条、"
                f"明确不可通行 {states.get('impassable', 0)} 条。"
            )
            return {
                "grounded": True,
                "intent": intent.intent.value,
                "speech": (
                    f"从{perception['observer']['space_name']}到{rep['goal_name']}不可达"
                    f"（{rep.get('unreachable_label') or '原因未分类'}，即没有可行路径）。"
                    f"原因：{rep['reason']}。{state_text}"
                    "我不会编造一条路线。 " + sensory.DISCLAIMER
                ),
                "focus_space_id": to_id,
                "focus_connector_ids": [],
                "path_space_ids": [],
                "rehearsal": rep,
            }
        return {
            "grounded": True,
            "intent": intent.intent.value,
            "speech": rep["speech"] + " " + (rep["note"] or "") + " " + sensory.DISCLAIMER,
            "focus_space_id": to_id,
            "focus_connector_ids": rep["connector_ids"],
            "path_space_ids": rep["space_ids"],
            "rehearsal": rep,
        }

    # FACILITY
    if not intent.facility_id:
        # 没有指定具体设施：若指向某个空间，就如实列出该空间登记的设施（不猜）
        sid = _resolve_space(doc, intent.space_id, here)
        if sid is not None:
            p, perspective = _view_of(doc, sid, perception)
            if p["facilities"]:
                return {
                    "grounded": True,
                    "intent": intent.intent.value,
                    "speech": (
                        f"{p['observer']['space_name']}内登记的设施共 {len(p['facilities'])} 项："
                        + "；".join(
                            f"{f['name']}（{f['sector']}，无障碍条件"
                            + (
                                "未知"
                                if f["accessible"] is None
                                else ("已标注无障碍" if f["accessible"] else "未标注无障碍")
                            )
                            + "）"
                            for f in p["facilities"]
                        )
                        + "。清单外没有登记的设施，我不推测未登记的设施。 "
                        + sensory.DISCLAIMER
                    ),
                    "focus_space_id": sid,
                    "focus_connector_ids": [],
                    "path_space_ids": [],
                    "perception": p if sid != here else None,
                }
            return refuse(
                f"{p['observer']['space_name']}没有登记到任何设施，无法确认存在哪些设施"
            )
        return refuse("没有识别出具体设施")
    fac = fac_by_id[intent.facility_id]
    owner = fac.get("space_id")
    if owner is None:
        # 用几何包含反查所属空间
        f = next(x for x in doc.facilities if x.id == fac["id"])
        for s in doc.spaces:
            if s.floor_id != f.floor_id:
                continue
            p = sensory.perceive(doc, sensory.Observer(space_id=s.id))
            if any(x["id"] == fac["id"] for x in p["facilities"]):
                owner = s.id
                break
    if owner is None:
        return refuse("该设施没有可归属的空间")
    p = sensory.perceive(doc, sensory.Observer(space_id=owner))
    item = next((x for x in p["facilities"] if x["id"] == fac["id"]), None)
    acc = (
        "无障碍条件未知"
        if (item is None or item["accessible"] is None)
        else ("已标注无障碍" if item["accessible"] else "未标注无障碍")
    )
    return {
        "grounded": True,
        "intent": intent.intent.value,
        "speech": (
            f"{fac['name']}登记在{p['observer']['space_name']}内，"
            + (
                f"位于该空间{item['compass']}方向、图上 {item['distance_units']} 单位处。"
                if item
                else ""
            )
            + f"该设施{acc}，核验状态：{'已人工核验' if fac['verification'] == 'verified' else 'AI 解析，未人工核验'}。"
            + " "
            + sensory.DISCLAIMER
        ),
        "focus_space_id": owner,
        "focus_connector_ids": [],
        "path_space_ids": [],
    }