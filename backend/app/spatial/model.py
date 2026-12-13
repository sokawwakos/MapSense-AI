"""统一空间语义模型（Unified Spatial Semantic Model, USSM）。

设计原则（对应任务书 3.3 / 9）：
1. 一切空间对象都带 `provenance`（来源）与 `verification`（核验状态），
   不允许出现"来源不明"的几何或设施。
2. 缺失信息一律用 `None` / `UNKNOWN`，绝不用 AI 推测值填充。
3. 坐标系必须显式声明；无比例尺时 `meters_per_unit` 为 None，
   此时禁止输出米制距离（由 geometry 模块强制检查）。
4. 拓扑（门、通道、连通关系）是独立的一等公民，不与几何混在一起，
   因为"几何相邻"不等于"可通行"。
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class VerificationStatus(str, Enum):
    """数据核验状态。任何未核验数据都不得用于对外导航结论。"""

    VERIFIED = "verified"          # 人工逐项核对过
    AI_PROPOSED = "ai_proposed"    # AI 识别产出，未经人工确认
    MANUAL = "manual"              # 人工绘制/录入
    UNKNOWN = "unknown"            # 来源不明，禁止使用


class SourceKind(str, Enum):
    """数据来源类型。"""

    OFFICIAL_DOCUMENT = "official_document"  # 官方公开平面图/指南
    THIRD_PARTY = "third_party"              # 第三方转载，许可需核实
    SYNTHETIC = "synthetic"                  # 人工构造测试数据（非真实场所）
    AI_INFERENCE = "ai_inference"            # 模型推断
    FIELD_SURVEY = "field_survey"            # 实地测量


class Provenance(BaseModel):
    """数据溯源信息。真实数据必须填写 source_url / retrieved_at / license。"""

    model_config = ConfigDict(extra="forbid")

    kind: SourceKind
    source_url: str | None = None
    retrieved_at: str | None = Field(
        default=None, description="ISO 8601 日期，如 2026-11-27"
    )
    license: str | None = Field(default=None, description="许可名称或 'unknown'")
    note: str | None = None


class Point(BaseModel):
    """平面坐标点。单位由所属 MapDocument.coordinate_system 决定。"""

    model_config = ConfigDict(extra="forbid")

    x: float
    y: float


class CoordinateSystem(BaseModel):
    """坐标系与比例尺声明。

    `meters_per_unit` 为 None 表示"无比例尺"，此时所有米制距离计算必须失败，
    而不是给出一个看似合理的数字。
    """

    model_config = ConfigDict(extra="forbid")

    kind: Literal["image_pixel", "local_cartesian", "geographic"] = "image_pixel"
    unit: Literal["px", "m", "deg"] = "px"
    meters_per_unit: float | None = Field(
        default=None,
        description="1 个坐标单位等于多少米；None 表示比例尺未知",
    )
    y_axis: Literal["up", "down"] = Field(
        default="up",
        description="y 轴朝向。图像像素坐标 y 向下，数学坐标 y 向上；方位角计算依赖此项",
    )
    origin_note: str | None = None
    north_reference: Literal["true_north", "map_up", "unknown"] = Field(
        default="unknown",
        description=(
            "方位基准：true_north = 坐标已对齐地理北向；"
            "map_up = 仅表示图纸上方（不代表地理北）；"
            "unknown = 北向未知，禁止使用东南西北等地理方位词"
        ),
    )

    @property
    def has_scale(self) -> bool:
        return self.meters_per_unit is not None and self.meters_per_unit > 0

    @property
    def has_north(self) -> bool:
        """坐标是否真的对应地理北向。未知或仅图纸方向时不得使用罗盘方位词。"""
        return self.north_reference == "true_north"


class Floor(BaseModel):
    """楼层。level 用整数，0 为首层，负数地下。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str
    level: int
    elevation_m: float | None = Field(
        default=None, description="层高/标高，未知则为 None（不得假设）"
    )
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN


class GeometryKind(str, Enum):
    POLYGON = "polygon"
    POLYLINE = "polyline"
    POINT = "point"


class Geometry(BaseModel):
    """几何体。polygon 用闭合环（首尾不重复），polyline 用折线点列。"""

    model_config = ConfigDict(extra="forbid")

    kind: GeometryKind
    points: list[Point] = Field(min_length=1)

    @model_validator(mode="after")
    def _check_min_points(self) -> "Geometry":
        need = {GeometryKind.POLYGON: 3, GeometryKind.POLYLINE: 2, GeometryKind.POINT: 1}
        if len(self.points) < need[self.kind]:
            raise ValueError(
                f"{self.kind.value} 至少需要 {need[self.kind]} 个点，实际 {len(self.points)}"
            )
        return self


class SpaceKind(str, Enum):
    """空间单元类型。"""

    ROOM = "room"
    CORRIDOR = "corridor"
    STAIRWELL = "stairwell"
    ELEVATOR = "elevator"
    ENTRANCE_HALL = "entrance_hall"
    RESTROOM = "restroom"
    OUTDOOR = "outdoor"  # 室外候选空间（如解析结果中的 Outdoor 区域）
    UNKNOWN = "unknown"


class VerifiedFieldsMixin(BaseModel):
    """字段级人工核验记录。

    `verification` 是对象级汇总状态：只有全部可编辑字段都经人工核验
    （或整体来源为人工绘制/已逐项核对）才是 manual/verified。
    只改名称不会让整个空间变成"人工确认"——已核验字段逐项记在这里，
    其余字段仍是 AI 提议。
    """

    verified_fields: list[str] = Field(
        default_factory=list,
        description="已人工核验的字段名（name/kind/geometry/traversable/accessible）",
    )


class SpaceUnit(VerifiedFieldsMixin):
    """空间单元（房间/走廊/楼梯间等）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None
    kind: SpaceKind = SpaceKind.UNKNOWN
    floor_id: str
    suppressed: bool = False
    """S2-05 F09：人工判定为伪空间（图标/文字色块被误识别为房间）后隐藏。

    只有人工纠错可以置为 true，解析引擎一律输出 false。被抑制的空间不参与
    拓扑推导、路径规划、感官探索与 AI 问答（见 `MapDocument.active_spaces`）。
    记录本身保留在文档中以便追溯与撤销，不做物理删除。
    """
    geometry: Geometry
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN

    @property
    def is_active(self) -> bool:
        return not self.suppressed


class FacilityKind(str, Enum):
    """设施类型。未知一律 UNKNOWN，不得猜测。"""

    ELEVATOR = "elevator"
    STAIR = "stair"
    RAMP = "ramp"
    TOILET = "toilet"
    ACCESSIBLE_TOILET = "accessible_toilet"
    SERVICE_DESK = "service_desk"
    ENTRANCE = "entrance"
    EXIT = "exit"
    SEAT = "seat"
    UNKNOWN = "unknown"


class Facility(VerifiedFieldsMixin):
    """设施点。`accessible` 为 None 表示无障碍条件未知（不是"不可用"）。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None
    kind: FacilityKind = FacilityKind.UNKNOWN
    floor_id: str
    position: Point
    accessible: bool | None = Field(
        default=None, description="None = 未知；不得由 AI 推断为 True"
    )
    space_id: str | None = Field(default=None, description="所属空间单元 id")
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN


class ConnectorKind(str, Enum):
    """连接体类型：门、开口、楼梯、电梯、坡道。"""

    DOOR = "door"
    OPENING = "opening"
    STAIR = "stair"
    ELEVATOR = "elevator"
    RAMP = "ramp"


class Connector(VerifiedFieldsMixin):
    """连接体。连接两个空间单元，是拓扑图的边来源。

    **两层语义必须严格分开（S2-06 复验 F02）**

    - `candidate_connected`：**候选模拟连通**。图纸上确实画出了门洞/开口，
      几何推导认为两侧空间之间存在连接。它只支撑"标识明确的模拟探索"，
      不是对现场通行能力的任何断言。
    - `traversable`：**真实通行属性**。只有人工现场核验（或权威资料）才能写
      True/False；由门洞几何推导出来的连接体一律是 None（未知）。
      任何下游（路径查询、播报、三维、AI 问答）都不得把候选连通读成 True。

    历史缺陷：`derive_connectors` 曾直接写 `traversable=True`，导致
    "图纸上有个门" 被下游一路读成 "可以通行"，即使整条链路只是 AI 解析结果。
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    kind: ConnectorKind
    floor_id: str
    from_space_id: str
    to_space_id: str
    position: Point | None = None
    width_m: float | None = Field(default=None, description="净宽，未知为 None")
    candidate_connected: bool = Field(
        default=False,
        description="图纸候选连通（门洞几何推导），仅用于模拟探索，不代表真实可通行",
    )
    traversable: bool | None = Field(
        default=None,
        description="真实通行属性：None = 未核验（未知）；只有人工核验才写 True/False",
    )
    accessible: bool | None = None
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN

    @property
    def traversable_confirmed(self) -> bool:
        """真实通行属性是否为**经人工核验的** True（S2-06 复验 F02）。

        推导引擎一律输出 `traversable=None`，因此 `traversable` 为 True
        本身就意味着人工判定；这里再核对对象级/字段级核验记录，
        防止历史数据或第三方文档把未核验的 True 冒充成已核验。
        """
        if self.traversable is not True:
            return False
        if self.verification in (VerificationStatus.VERIFIED, VerificationStatus.MANUAL):
            return True
        return "traversable" in self.verified_fields


class OpeningKind(str, Enum):
    """开口类型：门、窗、其他开口。"""

    DOOR = "door"
    WINDOW = "window"
    OPENING = "opening"
    UNKNOWN = "unknown"


class Wall(VerifiedFieldsMixin):
    """墙体段（几何墙体）。

    与 Connector 的区别：墙是几何实体，用于二维矢量地图与三维墙体生成；
    门/窗是几何开口（Opening），不是拓扑连接体。
    房间语义边界不直接等同于真实墙体，二者分开建模。
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None
    floor_id: str
    geometry: Geometry
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN


class Opening(VerifiedFieldsMixin):
    """开口（门/窗）。基于实际开口几何生成，三维预览中必须表现为真实缺口。"""

    model_config = ConfigDict(extra="forbid")

    id: str
    name: str | None = None
    kind: OpeningKind = OpeningKind.UNKNOWN
    floor_id: str
    geometry: Geometry
    wall_id: str | None = Field(default=None, description="所属墙体 id（可判定时填写）")
    provenance: Provenance
    verification: VerificationStatus = VerificationStatus.UNKNOWN


class MapDocument(BaseModel):
    """一份完整的地图文档：楼层 + 空间单元 + 墙体 + 开口 + 设施 + 连接体。

    这是整个系统的单一数据源（single source of truth）：
    二维矢量图、三维模型、无障碍地图、语音描述全部由它派生。
    """

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["0.1.0"] = "0.1.0"
    id: str
    name: str
    is_real_place: bool = Field(
        default=False,
        description="False 表示人工构造测试数据，UI 必须显著标注",
    )
    coordinate_system: CoordinateSystem
    floors: list[Floor] = Field(default_factory=list)
    spaces: list[SpaceUnit] = Field(default_factory=list)
    walls: list[Wall] = Field(default_factory=list)
    openings: list[Opening] = Field(default_factory=list)
    facilities: list[Facility] = Field(default_factory=list)
    connectors: list[Connector] = Field(default_factory=list)
    provenance: Provenance

    @model_validator(mode="after")
    def _check_references(self) -> "MapDocument":
        floor_ids = {f.id for f in self.floors}
        space_ids = {s.id for s in self.spaces}

        for s in self.spaces:
            if s.floor_id not in floor_ids:
                raise ValueError(f"空间 {s.id} 引用了不存在的楼层 {s.floor_id}")
        for f in self.facilities:
            if f.floor_id not in floor_ids:
                raise ValueError(f"设施 {f.id} 引用了不存在的楼层 {f.floor_id}")
            if f.space_id is not None and f.space_id not in space_ids:
                raise ValueError(f"设施 {f.id} 引用了不存在的空间 {f.space_id}")
        for c in self.connectors:
            if c.floor_id not in floor_ids:
                raise ValueError(f"连接体 {c.id} 引用了不存在的楼层 {c.floor_id}")
            for sid in (c.from_space_id, c.to_space_id):
                if sid not in space_ids:
                    raise ValueError(f"连接体 {c.id} 引用了不存在的空间 {sid}")
        wall_ids = {w.id for w in self.walls}
        for w in self.walls:
            if w.floor_id not in floor_ids:
                raise ValueError(f"墙体 {w.id} 引用了不存在的楼层 {w.floor_id}")
        for o in self.openings:
            if o.floor_id not in floor_ids:
                raise ValueError(f"开口 {o.id} 引用了不存在的楼层 {o.floor_id}")
            if o.wall_id is not None and o.wall_id not in wall_ids:
                raise ValueError(f"开口 {o.id} 引用了不存在的墙体 {o.wall_id}")
        return self

    def floor_by_id(self, floor_id: str) -> Floor | None:
        return next((f for f in self.floors if f.id == floor_id), None)

    def space_by_id(self, space_id: str) -> SpaceUnit | None:
        return next((s for s in self.spaces if s.id == space_id), None)
