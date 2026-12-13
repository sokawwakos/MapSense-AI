"""地图理解：让多模态模型输出**受约束**的空间语义 JSON。

关键设计：模型只被允许"描述它看到的"，不允许"补全它没看到的"。
- 每个识别项必须带 `confidence`（0~1）与 `evidence`（图上依据）。
- 无法确定的内容必须放进 `unknowns`，而不是猜一个值。
- 输出结构由 Pydantic 强校验，字段缺失或类型错误即判失败。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class MapElementKind(str, Enum):
    """模型可识别的元素类型。"""

    WALL = "wall"
    DOOR = "door"
    WINDOW = "window"
    CORRIDOR = "corridor"
    ROOM = "room"
    STAIR = "stair"
    ELEVATOR = "elevator"
    TOILET = "toilet"
    ENTRANCE = "entrance"
    TEXT_LABEL = "text_label"
    OTHER = "other"


class MapElement(BaseModel):
    """单个识别元素。"""

    model_config = ConfigDict(extra="forbid")

    kind: MapElementKind
    label: str | None = Field(default=None, description="图上中文注记原文，无则 null")
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: str = Field(description="判断依据，如'图例中蓝色双线'")
    bbox: list[float] | None = Field(
        default=None,
        description="归一化包围盒 [x0,y0,x1,y1]，取值 0~1；无法定位则 null",
    )


class MapUnderstanding(BaseModel):
    """一次地图理解的完整结构化结果。"""

    model_config = ConfigDict(extra="forbid")

    summary: str = Field(description="对整张图的客观描述，不超过 200 字")
    elements: list[MapElement] = Field(default_factory=list)
    text_labels: list[str] = Field(
        default_factory=list, description="图上可读的中文注记原文"
    )
    has_scale_bar: bool | None = Field(
        default=None, description="图上是否有比例尺；无法判断为 null"
    )
    has_north_arrow: bool | None = Field(
        default=None, description="图上是否有指北针；无法判断为 null"
    )
    floor_hint: str | None = Field(default=None, description="楼层提示，如'3F'")
    unknowns: list[str] = Field(
        default_factory=list, description="无法确定的信息，必须显式列出"
    )


SYSTEM_PROMPT = """你是建筑平面图分析助手。你的唯一任务是客观描述图像中**确实可见**的内容。

严格遵守：
1. 只描述你能在图上看到的元素。看不到就写进 unknowns，绝不推测。
2. 不要编造房间用途、入口位置、无障碍设施、尺寸或比例。
3. 每个元素必须给出 confidence（0~1）和 evidence（图上依据）。
4. 如果图像不是建筑平面图，elements 留空，并在 summary 中说明。
5. 只输出 JSON，不要输出任何解释文字或 Markdown 代码块。"""


def build_user_prompt(extra_instruction: str | None = None) -> str:
    """构造用户提示词，附带 JSON Schema 说明。"""
    schema_hint = MapUnderstanding.model_json_schema()
    parts = [
        "请分析这张建筑平面图，按以下 JSON Schema 输出结果：",
        str(schema_hint),
        "注意：bbox 使用归一化坐标 [x0,y0,x1,y1]，原点在左上角，取值 0~1。",
    ]
    if extra_instruction:
        parts.append(extra_instruction)
    return "\n\n".join(parts)
