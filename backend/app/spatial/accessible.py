"""P04 无障碍地图转换：把同一份 MapDocument 转成五种**信息组织方式不同**的表达。

五种表达（与 PRODUCT_BASELINE P04 一致）
--------------------------------------
1. ``standard``      标准地图：完整几何 + 门窗 + 设施 + 注记。
2. ``high_contrast`` 高对比地图：纯黑/白/黄三色，形状与线宽同时编码语义，
                     删除网格、删除依赖颜色深浅的弱区分。
3. ``large_print``   低视力大字号地图：注记按重要度**裁剪**并放大，
                     要素分层合并，另附逐段空间说明文本。
4. ``simplified``    简化空间地图：**丢掉墙体**，只保留空间块与门洞连接，
                     信息组织从"几何"改为"可达关系"。
5. ``tactile``       触觉地图：单色凸线，线宽/线型/填充纹理三重编码，
                     附盲文点位、触觉图例与物理尺寸约束。

红线
----
- **不得只改颜色**：每种表达都会改变要素集合、注记密度、符号体系与信息层级，
  并在 ``dropped`` / ``notes`` 中说明丢掉了什么、为什么。
- **无比例尺不编造米制**：``has_scale`` 为 False 时米制字段一律 None，
  触觉图只声明"等比缩放示意"，不声明真实尺寸。
- **未核验连接体不得画成可通行**：三态（verified / unverified / unknown）
  在符号上必须可区分。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Literal

from .braille import text_to_braille
from .geometry import (
    bounding_box,
    dedupe_ring,
    geometry_centroid,
    point_to_ring_distance,
    polygon_area,
    polygon_centroid,
    ring_max_deviation,
    ring_self_intersects,
)
from .model import (
    Connector,
    Facility,
    FacilityKind,
    GeometryKind,
    MapDocument,
    Opening,
    OpeningKind,
    Point,
    SpaceKind,
    SpaceUnit,
    VerificationStatus,
    Wall,
)

Profile = Literal["standard", "high_contrast", "large_print", "simplified", "tactile"]

PROFILES: tuple[Profile, ...] = (
    "standard",
    "high_contrast",
    "large_print",
    "simplified",
    "tactile",
)

PROFILE_LABELS: dict[str, str] = {
    "standard": "标准地图",
    "high_contrast": "高对比地图",
    "large_print": "低视力大字号地图",
    "simplified": "简化空间地图",
    "tactile": "触觉地图",
}

# 每种表达「真正改变了什么」，前端展示，避免被误解为只换配色
PROFILE_DESCRIPTIONS: dict[str, str] = {
    "standard": "保留全部要素：空间、墙体、门窗、连接体、设施与注记，作为其它表达的基准。",
    "high_contrast": "极端对比配色 + 形状编码；剔除窗户与低优先设施，连接体用实心/空心符号区分核验状态。",
    "large_print": "字号放大至基准的 2.25 倍并裁剪注记密度；只画已核验/未核验连接体，未知连接一律不显示。",
    "simplified": "丢弃全部墙体，只保留空间色块、主通道与高优先设施；注记按重要度裁剪，突出空间关系而非构件。",
    "tactile": "单色凸线体系：三级线宽、空间纹理编码、门洞圆点、连接体虚线分级、盲文真实凸点与触觉图例。",
}

# 注记重要度：数字越小越优先保留（大字号/简化表达要裁剪注记）
_KIND_PRIORITY: dict[str, int] = {
    SpaceKind.ENTRANCE_HALL.value: 0,
    SpaceKind.ELEVATOR.value: 1,
    SpaceKind.STAIRWELL.value: 2,
    SpaceKind.RESTROOM.value: 3,
    SpaceKind.CORRIDOR.value: 4,
    SpaceKind.OUTDOOR.value: 5,
    SpaceKind.ROOM.value: 6,
    SpaceKind.UNKNOWN.value: 7,
}
_FACILITY_PRIORITY: dict[str, int] = {
    FacilityKind.ENTRANCE.value: 0,
    FacilityKind.ACCESSIBLE_TOILET.value: 1,
    FacilityKind.ELEVATOR.value: 2,
    FacilityKind.RAMP.value: 3,
    FacilityKind.STAIR.value: 4,
    FacilityKind.TOILET.value: 5,
    FacilityKind.SERVICE_DESK.value: 6,
    FacilityKind.EXIT.value: 7,
    FacilityKind.SEAT.value: 8,
    FacilityKind.UNKNOWN.value: 9,
}

# 触觉纹理：同一空间类别固定使用同一纹理，触觉可辨
_TACTILE_HATCH: dict[str, str] = {
    SpaceKind.CORRIDOR.value: "hatch_h",
    SpaceKind.ENTRANCE_HALL.value: "hatch_h",
    SpaceKind.ROOM.value: "dots",
    SpaceKind.RESTROOM.value: "cross",
    SpaceKind.STAIRWELL.value: "hatch_v",
    SpaceKind.ELEVATOR.value: "solid",
    SpaceKind.OUTDOOR.value: "none",
    SpaceKind.UNKNOWN.value: "none",
}
# 触觉线宽（mm）：凸线高度/宽度分级，指尖可辨
_TACTILE_LINE_MM = {"primary": 0.9, "secondary": 0.55, "tertiary": 0.35}


@dataclass
class AccessiblePlan:
    """一种无障碍表达的完整渲染载荷。"""

    profile: str
    label: str
    map_id: str
    map_name: str
    is_real_place: bool
    has_scale: bool
    meters_per_unit: float | None
    bbox: dict[str, float]
    elements: list[dict[str, Any]] = field(default_factory=list)
    legend: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    nonvisual: list[dict[str, Any]] = field(default_factory=list)
    tactile: dict[str, Any] | None = None
    simplification: dict[str, Any] | None = None
    counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "label": self.label,
            "map_id": self.map_id,
            "map_name": self.map_name,
            "is_real_place": self.is_real_place,
            "has_scale": self.has_scale,
            "meters_per_unit": self.meters_per_unit,
            "bbox": self.bbox,
            "elements": self.elements,
            "legend": self.legend,
            "notes": self.notes,
            "dropped": self.dropped,
            "nonvisual": self.nonvisual,
            "tactile": self.tactile,
            "simplification": self.simplification,
            "counts": self.counts,
        }


# ---------------------------------------------------------------------------
# 调色板：高对比/大字号只用可分辨的极端对比色；触觉只用单色
# ---------------------------------------------------------------------------
PALETTES: dict[str, dict[str, str]] = {
    "standard": {
        "bg": "#0b1220",
        "space_fill": "kind",  # 按空间类别着色
        "space_stroke": "#7f95b5",
        "wall": "#cfe0f5",
        "door": "#57dfc2",
        "window": "#6f8fb8",
        "connector_verified": "#57dfc2",
        "connector_unverified": "#ffc861",
        "connector_unknown": "#8aa0bf",
        "label": "#f2f7ff",
        "facility": "#9fd0ff",
    },
    "high_contrast": {
        "bg": "#000000",
        "space_fill": "#000000",
        "space_stroke": "#ffffff",
        "wall": "#ffffff",
        "door": "#ffff00",
        "window": "#ffffff",
        "connector_verified": "#00ffff",
        "connector_unverified": "#ffff00",
        "connector_unknown": "#ffffff",
        "label": "#ffffff",
        "facility": "#ffff00",
    },
    "large_print": {
        "bg": "#ffffff",
        "space_fill": "#ffffff",
        "space_stroke": "#000000",
        "wall": "#000000",
        "door": "#0057b8",
        "window": "#767676",
        "connector_verified": "#0057b8",
        "connector_unverified": "#b05a00",
        "connector_unknown": "#555555",
        "label": "#000000",
        "facility": "#000000",
    },
    "simplified": {
        "bg": "#0b1220",
        "space_fill": "#172337",
        "space_stroke": "#57dfc2",
        "wall": "#172337",
        "door": "#ffe500",
        "window": "#172337",
        "connector_verified": "#57dfc2",
        "connector_unverified": "#ffc861",
        "connector_unknown": "#8aa0bf",
        "label": "#ffffff",
        "facility": "#ffe500",
    },
    "tactile": {
        "bg": "#ffffff",
        "space_fill": "#ffffff",
        "space_stroke": "#000000",
        "wall": "#000000",
        "door": "#000000",
        "window": "#000000",
        "connector_verified": "#000000",
        "connector_unverified": "#000000",
        "connector_unknown": "#000000",
        "label": "#000000",
        "facility": "#000000",
    },
}

# 高对比/大字号下，空间类别用"形状"而不是颜色区分（形状 + 纹理双重编码）
_HC_SHAPE: dict[str, str] = {
    SpaceKind.CORRIDOR.value: "band",
    SpaceKind.ENTRANCE_HALL.value: "band",
    SpaceKind.ROOM.value: "block",
    SpaceKind.RESTROOM.value: "block_cross",
    SpaceKind.STAIRWELL.value: "block_striped",
    SpaceKind.ELEVATOR.value: "block_solid",
    SpaceKind.OUTDOOR.value: "block_open",
    SpaceKind.UNKNOWN.value: "block_open",
}


def _bbox_of(doc: MapDocument) -> dict[str, float]:
    pts: list[Point] = []
    for s in doc.spaces:
        pts.extend(s.geometry.points)
    for w in doc.walls:
        pts.extend(w.geometry.points)
    for f in doc.facilities:
        pts.append(f.position)
    for c in doc.connectors:
        if c.position:
            pts.append(c.position)
    if not pts:
        return {"x0": 0.0, "y0": 0.0, "x1": 1.0, "y1": 1.0}
    x0, y0, x1, y1 = bounding_box(pts)
    return {"x0": x0, "y0": y0, "x1": x1, "y1": y1}


def _space_label(s: SpaceUnit) -> str:
    return s.name or s.id


def _importance(s: SpaceUnit) -> tuple[int, float]:
    return (_KIND_PRIORITY.get(s.kind.value, 9), -polygon_area(s.geometry.points))


def _opening_midpoint(o: Opening) -> Point:
    x0, y0, x1, y1 = bounding_box(o.geometry.points)
    return Point(x=(x0 + x1) / 2, y=(y0 + y1) / 2)


def _connector_state(c: Connector) -> str:
    """连接体三态：verified / unverified / unknown（S2-06 复验 F02 收紧）。

    - `verified` 真实通行属性经人工核验为 True；
    - `unverified` 图纸候选连通（有门洞/开口），真实通行条件尚未人工核验；
    - `unknown` 无候选连通且真实通行属性未判定（含明确不可通行）。

    `traversable is None` 一律不得画成"可通行"；候选连通只以"未核验"符号出现。
    """
    if c.traversable_confirmed:
        return "verified"
    if c.candidate_connected or c.traversable is True:
        return "unverified"
    return "unknown"


def _turn_deviation(prev: Point, p: Point, nxt: Point) -> float:
    """顶点 p 相对 prev-nxt 弦的偏离距离（= 删掉 p 后引入的最大边界偏差）。"""
    seg = math.hypot(nxt.x - prev.x, nxt.y - prev.y)
    if seg <= 1e-12:
        return math.hypot(p.x - prev.x, p.y - prev.y)
    return abs((p.x - prev.x) * (nxt.y - prev.y) - (p.y - prev.y) * (nxt.x - prev.x)) / seg


def _corner_indices(ring: list[Point], corner_ratio: float) -> set[int]:
    """转角明显（偏离共线超过容差）的顶点下标：这些是"关键角点"，不得删除。

    用相对包围盒对角线的比例定义容差，避免依赖绝对单位。
    """
    out: set[int] = set()
    n = len(ring)
    for i in range(n):
        if _turn_deviation(ring[i - 1], ring[i], ring[(i + 1) % n]) > corner_ratio:
            out.add(i)
    return out


def _anchor_protected(ring: list[Point], anchors: list[Point], tol: float) -> set[int]:
    """门洞等锚点所在边界位置及其相邻顶点下标：删掉它们会让门洞脱离边界。"""
    out: set[int] = set()
    n = len(ring)
    for a in anchors:
        best, best_d = 0, math.inf
        for i, p in enumerate(ring):
            d = math.hypot(p.x - a.x, p.y - a.y)
            if d < best_d:
                best, best_d = i, d
        if best_d <= max(tol, 1e-9):
            out.update({best, (best - 1) % n, (best + 1) % n})
    return out


def simplify_polygon(
    points: list[Point],
    tol_ratio: float,
    anchors: list[Point] | None = None,
    max_area_change: float = 0.05,
) -> tuple[list[Point], dict[str, Any]]:
    """受容差约束的闭合环简化：只丢"信息量低且丢了不改变形状结论"的顶点。

    与旧实现的区别（对应 2026-12-01 体验审查 F01）：
    1. 先规范化闭合环（去掉重复闭合点/相邻重复点），不再逐点独立判定；
    2. 关键角点与门洞邻接顶点受保护，不会被抹掉；
    3. 每次删除都必须同时满足：偏差 ≤ 容差、不自交、面积变化 ≤ 上限、
       门洞锚点仍落在边界容差内；任一条不满足就放弃该次删除。

    返回 (简化后的环, 简化报告)。报告含 fallback 标记，供前端如实展示。
    """
    ring = dedupe_ring(points)
    orig_area = polygon_area(ring)
    if len(ring) < 3:
        return [p.model_copy() for p in points], {
            "vertices_before": len(points),
            "vertices_after": len(ring),
            "max_deviation_units": None,
            "area_change_pct": None,
            "fallback": True,
            "reason": "顶点不足，未简化",
        }

    x0, y0, x1, y1 = bounding_box(ring)
    diag = max(math.hypot(x1 - x0, y1 - y0), 1e-9)
    tol = diag * tol_ratio
    corner_tol = diag * max(tol_ratio, 0.004)
    # 只保留落在本空间边界附近的锚点（门洞属于两侧空间，全图锚点需按距离过滤）
    ring_anchors = [a for a in (anchors or []) if point_to_ring_distance(a, ring) <= tol]

    if len(ring) <= 4:
        simplified: list[Point] = [p.model_copy() for p in ring]
        reason = "顶点数已最少，未简化"
    else:
        protected = _corner_indices(ring, corner_tol)
        protected |= _anchor_protected(ring, ring_anchors, tol)
        cur = [p.model_copy() for p in ring]
        # 每轮删掉"当前偏差最小"的可删顶点，删完再重算，保证每次删除都合法
        while len(cur) > 3:
            m = len(cur)
            cand: list[tuple[float, int]] = []
            for i in range(m):
                if i in protected:
                    continue
                cand.append((_turn_deviation(cur[i - 1], cur[i], cur[(i + 1) % m]), i))
            if not cand:
                break
            cand.sort()
            dev, idx = cand[0]
            if dev > tol:
                break
            trial = cur[:idx] + cur[idx + 1 :]
            # 下标随删除平移，保护集合同步重建（角点判定基于当前环）
            if ring_max_deviation(trial, ring) > tol:
                protected.add(idx)
                continue
            if ring_self_intersects(trial):
                protected.add(idx)
                continue
            # 面积变化按"相对原始环"累计判定，而不是只看单步
            if orig_area > 1e-12 and abs(polygon_area(trial) - orig_area) / orig_area > max_area_change:
                protected.add(idx)
                continue
            if any(point_to_ring_distance(a, trial) > tol for a in ring_anchors):
                protected.add(idx)
                continue
            cur = trial
            protected = {p if p < idx else p - 1 for p in protected if p != idx}
            protected |= _corner_indices(cur, corner_tol)
            protected |= _anchor_protected(cur, ring_anchors, tol)
        simplified = cur
        reason = ""

    dev = ring_max_deviation(simplified, ring)
    area_after = polygon_area(simplified)
    area_change_pct = (
        round((area_after - orig_area) / orig_area * 100.0, 2) if orig_area > 1e-12 else None
    )
    fallback = len(simplified) < 3 or dev > tol * 1.0001 or (
        area_change_pct is not None and abs(area_change_pct) > max_area_change * 100.0 + 1e-6
    )
    if fallback:
        simplified = [p.model_copy() for p in ring]
        dev = 0.0
        area_change_pct = 0.0
        reason = reason or "简化后几何误差超限，已回退原多边形"

    report: dict[str, Any] = {
        "vertices_before": len(ring),
        "vertices_after": len(simplified),
        "tolerance_units": round(tol, 3),
        "max_deviation_units": round(dev, 3),
        "area_change_pct": area_change_pct,
        "fallback": fallback,
    }
    if reason:
        report["reason"] = reason
    return [p.model_copy() for p in simplified], report


# ---------------------------------------------------------------------------
# 主转换
# ---------------------------------------------------------------------------


def transform_map(
    doc: MapDocument,
    profile: str,
    floor_id: str | None = None,
    reference_space_id: str | None = None,
) -> AccessiblePlan:
    if profile not in PROFILES:
        raise ValueError(f"未知表达：{profile}，可选 {', '.join(PROFILES)}")

    fid = floor_id or (doc.floors[0].id if doc.floors else "")
    pal = PALETTES[profile]
    bbox = _bbox_of(doc)
    plan = AccessiblePlan(
        profile=profile,
        label=PROFILE_LABELS[profile],
        map_id=doc.id,
        map_name=doc.name,
        is_real_place=doc.is_real_place,
        has_scale=doc.coordinate_system.has_scale,
        meters_per_unit=doc.coordinate_system.meters_per_unit,
        bbox={k: round(v, 2) for k, v in bbox.items()},
    )

    spaces = [
        s
        for s in doc.spaces
        if s.floor_id == fid and s.geometry.kind == GeometryKind.POLYGON
    ]
    walls = [w for w in doc.walls if w.floor_id == fid]
    openings = [o for o in doc.openings if o.floor_id == fid]
    connectors = [c for c in doc.connectors if c.floor_id == fid]
    facilities = [f for f in doc.facilities if f.floor_id == fid]

    diag = max((bbox["x1"] - bbox["x0"]) ** 2 + (bbox["y1"] - bbox["y0"]) ** 2, 1e-9) ** 0.5

    # --- 注记裁剪（信息层级的核心差异）------------------------------------
    label_limit: dict[str, int | None] = {
        "standard": None,
        "high_contrast": None,
        "large_print": 6,
        "simplified": 8,
        "tactile": 8,
    }[profile]
    label_font_ratio: dict[str, float] = {
        "standard": 0.020,
        "high_contrast": 0.026,
        "large_print": 0.045,
        "simplified": 0.030,
        "tactile": 0.022,
    }[profile]

    ranked = sorted(spaces, key=_importance)
    keep_ids = {s.id for s in ranked[: label_limit]} if label_limit else None

    # --- 要素集合裁剪（"不只是改颜色"的硬证据）------------------------------
    show_walls = profile not in ("simplified",)
    show_windows = profile in ("standard",)
    show_facilities = profile != "tactile"
    facility_limit: dict[str, int | None] = {
        "standard": None,
        "high_contrast": 6,
        "large_print": 5,
        "simplified": 4,
        "tactile": None,
    }[profile]

    if profile == "simplified":
        plan.dropped.append("本表达隐藏墙体；连接均为图纸候选，现场通行未核验。")
    if not show_windows:
        n_windows = sum(1 for o in openings if o.kind == OpeningKind.WINDOW)
        if n_windows:
            plan.dropped.append(f"已隐藏 {n_windows} 处窗户，避免与连接混淆")
    if profile in ("large_print", "simplified", "high_contrast"):
        plan.dropped.append("已隐藏背景网格与刻度。")
    if profile == "tactile":
        plan.dropped.append("触觉图以凸线纹理区分空间，未叠加设施点符号。")

    # --- 空间块 -----------------------------------------------------------
    # 简化/触觉表达会抽稀顶点：必须保住角点与门洞，且误差、面积变化受容差约束，
    # 否则触觉文件就是失真的空间成果（2026-12-01 体验审查 F01）。
    # 开口挂在墙上、同时属于两侧空间，因此所有门端点都作为锚点保护。
    door_anchors = [
        p for o in openings if o.kind != OpeningKind.WINDOW for p in o.geometry.points
    ]
    simplify_reports: dict[str, dict[str, Any]] = {}
    for s in spaces:
        pts = s.geometry.points
        if profile in ("simplified", "tactile"):
            pts, report = simplify_polygon(
                pts,
                0.02 if profile == "simplified" else 0.012,
                anchors=door_anchors,
            )
            simplify_reports[s.id] = report
        c = geometry_centroid(s.geometry)
        area = polygon_area(s.geometry.points)
        el: dict[str, Any] = {
            "type": "space",
            "id": s.id,
            "name": _space_label(s),
            "kind": s.kind.value,
            "verification": s.verification.value,
            "points": [{"x": round(p.x, 2), "y": round(p.y, 2)} for p in pts],
            "centroid": {"x": round(c.x, 2), "y": round(c.y, 2)},
            "area_units": round(area, 2),
            "area_m2": (
                round(area * (doc.coordinate_system.meters_per_unit or 0) ** 2, 2)
                if doc.coordinate_system.has_scale
                else None
            ),
            "fill": pal["space_fill"] if pal["space_fill"] != "kind" else None,
            "stroke": pal["space_stroke"],
            "stroke_width": {
                "standard": 1.2,
                "high_contrast": 3.0,
                "large_print": 3.5,
                "simplified": 2.2,
                "tactile": 2.0,
            }[profile],
            "shape": _HC_SHAPE.get(s.kind.value, "block")
            if profile in ("high_contrast", "large_print", "tactile")
            else "block",
            "hatch": _TACTILE_HATCH.get(s.kind.value, "none") if profile == "tactile" else None,
            "tactile_line_mm": _TACTILE_LINE_MM["primary"] if profile == "tactile" else None,
        }
        if profile == "standard":
            el["fill"] = None  # 前端按空间实例配色（P02 已建立的独立配色）
        plan.elements.append(el)

    # --- 墙体 -------------------------------------------------------------
    if show_walls:
        for w in walls:
            plan.elements.append(
                {
                    "type": "wall",
                    "id": w.id,
                    "verification": w.verification.value,
                    "points": [
                        {"x": round(p.x, 2), "y": round(p.y, 2)} for p in w.geometry.points
                    ],
                    "stroke": pal["wall"],
                    "stroke_width": {
                        "standard": 2.4,
                        "high_contrast": 5.0,
                        "large_print": 5.5,
                        "tactile": 3.0,
                    }[profile],
                    "tactile_line_mm": _TACTILE_LINE_MM["primary"] if profile == "tactile" else None,
                }
            )

    # --- 开口（门用缺口+符号，窗只在标准图出现）------------------------------
    for o in openings:
        if o.kind == OpeningKind.WINDOW and not show_windows:
            continue
        m = _opening_midpoint(o)
        is_door = o.kind in (OpeningKind.DOOR, OpeningKind.OPENING)
        plan.elements.append(
            {
                "type": "opening",
                "id": o.id,
                "kind": o.kind.value,
                "verification": o.verification.value,
                "center": {"x": round(m.x, 2), "y": round(m.y, 2)},
                "points": [
                    {"x": round(p.x, 2), "y": round(p.y, 2)} for p in o.geometry.points
                ],
                "symbol": "door_gap" if is_door else "window_hatch",
                "color": pal["door"] if is_door else pal["window"],
                "size_ratio": {"standard": 0.012, "high_contrast": 0.02,
                               "large_print": 0.024, "simplified": 0.018,
                               "tactile": 0.016}[profile],
                "tactile_line_mm": _TACTILE_LINE_MM["secondary"] if profile == "tactile" else None,
            }
        )

    # --- 连接体（三态符号必须可区分）---------------------------------------
    for c in connectors:
        state = _connector_state(c)
        if profile in ("large_print", "simplified") and state == "unknown":
            # 大字号/简化图不展示"未知"连接，避免被误读为可通行
            continue
        pos = c.position
        plan.elements.append(
            {
                "type": "connector",
                "id": c.id,
                "kind": c.kind.value,
                "from": c.from_space_id,
                "to": c.to_space_id,
                "state": state,
                "traversable": c.traversable,
                "candidate_connected": c.candidate_connected,
                "accessible": c.accessible,
                "verification": c.verification.value,
                "width_m": c.width_m,
                "center": (
                    {"x": round(pos.x, 2), "y": round(pos.y, 2)} if pos else None
                ),
                "color": pal[f"connector_{state}"],
                "symbol": {
                    "verified": "diamond_solid",
                    "unverified": "diamond_open",
                    "unknown": "circle_dash",
                }[state],
                "size_ratio": {"standard": 0.014, "high_contrast": 0.022,
                               "large_print": 0.028, "simplified": 0.02,
                               "tactile": 0.018}[profile],
            }
        )

    # --- 设施 -------------------------------------------------------------
    if show_facilities:
        fac_ranked = sorted(
            facilities,
            key=lambda f: (_FACILITY_PRIORITY.get(f.kind.value, 9), f.id),
        )
        kept = fac_ranked[:facility_limit] if facility_limit else fac_ranked
        if facility_limit and len(fac_ranked) > len(kept):
            plan.dropped.append(
                f"设施注记按重要度裁剪：保留 {len(kept)} / {len(fac_ranked)} 个"
                "（入口、无障碍卫生间、电梯、坡道优先）"
            )
        for f in kept:
            plan.elements.append(
                {
                    "type": "facility",
                    "id": f.id,
                    "kind": f.kind.value,
                    "name": f.name or f.id,
                    "verification": f.verification.value,
                    "accessible": f.accessible,
                    "center": {"x": round(f.position.x, 2), "y": round(f.position.y, 2)},
                    "color": pal["facility"],
                    "size_ratio": {"standard": 0.013, "high_contrast": 0.02,
                                   "large_print": 0.026, "simplified": 0.018}[profile],
                }
            )

    # --- 注记 -------------------------------------------------------------
    font = round(diag * label_font_ratio, 1)
    for s in ranked:
        if keep_ids is not None and s.id not in keep_ids:
            continue
        c = polygon_centroid(s.geometry.points)
        name = _space_label(s)
        el: dict[str, Any] = {
            "type": "label",
            "id": f"lbl_{s.id}",
            "target_id": s.id,
            "text": name,
            "x": round(c.x, 2),
            "y": round(c.y, 2),
            "font_size": font,
            "color": pal["label"],
            "weight": 700 if profile in ("high_contrast", "large_print") else 500,
        }
        if profile == "tactile":
            br = text_to_braille(name)
            el["braille"] = br["braille"]
            el["braille_supported"] = br["supported"]
            el["braille_note"] = br["note"]
        plan.elements.append(el)

    # --- 图例（每种表达的图例条目不同，因为要素集合不同）--------------------
    plan.legend = _build_legend(profile, pal, plan)

    # --- 非视觉空间描述（结构化文本，供屏幕阅读器/语音播报）-----------------
    plan.nonvisual = _nonvisual_description(doc, fid, reference_space_id)

    # --- 触觉专属：物理尺寸、盲文、纹理定义 ---------------------------------
    if profile == "tactile":
        plan.tactile = _tactile_spec(doc, plan, bbox)

    # --- 说明 -------------------------------------------------------------
    plan.notes.append(f"表达：{plan.label}（{profile}）· 楼层 {fid}")
    if not doc.is_real_place:
        plan.notes.append("数据来源为开发测试数据，非真实场所，不得用于现场导航")
    if not doc.coordinate_system.has_scale:
        plan.notes.append(
            "坐标系无比例尺：不输出真实米制尺寸与距离，面积/宽度字段为 null"
        )
    unknown = sum(1 for c in connectors if _connector_state(c) == "unknown")
    unverified = sum(1 for c in connectors if _connector_state(c) == "unverified")
    if unknown or unverified:
        plan.notes.append(
            f"连接体三态：已核验 {sum(1 for c in connectors if _connector_state(c) == 'verified')} · "
            f"未核验 {unverified} · 未知/不可通行 {unknown}；"
            "未核验连接不得作为通行承诺"
        )
    if keep_ids is not None:
        plan.notes.append(
            f"注记按重要度裁剪：保留 {len(keep_ids)} / {len(spaces)} 个空间名称"
        )

    if simplify_reports:
        fallback_ids = sorted(sid for sid, r in simplify_reports.items() if r["fallback"])
        worst_dev = max(
            (r["max_deviation_units"] or 0.0 for r in simplify_reports.values()), default=0.0
        )
        worst_area = max(
            (abs(r["area_change_pct"] or 0.0) for r in simplify_reports.values()), default=0.0
        )
        plan.simplification = {
            "method": "tolerance_bounded_vertex_drop",
            "protected": ["corner_vertices", "door_endpoints"],
            "max_boundary_deviation_units": round(worst_dev, 3),
            "max_area_change_pct": round(worst_area, 2),
            "per_space": simplify_reports,
            "fallback_spaces": fallback_ids,
        }
        plan.notes.append(
            f"顶点抽稀受容差约束：最大边界偏差 {worst_dev:.3g} 坐标单位、"
            f"最大面积变化 {worst_area:.2f}%；角点与门洞端点受保护"
            + (
                f"；{len(fallback_ids)} 个空间误差超限已回退原多边形"
                if fallback_ids
                else ""
            )
        )

    plan.counts = {
        "spaces": len(spaces),
        "walls": len(walls) if show_walls else 0,
        "openings": sum(1 for e in plan.elements if e["type"] == "opening"),
        "connectors": sum(1 for e in plan.elements if e["type"] == "connector"),
        "facilities": sum(1 for e in plan.elements if e["type"] == "facility"),
        "labels": sum(1 for e in plan.elements if e["type"] == "label"),
    }
    return plan


def _build_legend(profile: str, pal: dict[str, str], plan: AccessiblePlan) -> list[dict[str, Any]]:
    legend: list[dict[str, Any]] = [
        {
            "key": "connector_verified",
            "text": "已人工核验的可通行连接",
            "color": pal["connector_verified"],
            "symbol": "diamond_solid",
        },
        {
            "key": "connector_unverified",
            "text": "图纸上有连接体、真实通行未核验（不得据此通行）",
            "color": pal["connector_unverified"],
            "symbol": "diamond_open",
        },
    ]
    if profile == "tactile":
        legend = [
            {"key": "wall", "text": "凸实线（粗）：墙体/空间边界", "color": "#000", "symbol": "line_thick"},
            {"key": "door", "text": "线段缺口 + 圆点：门洞", "color": "#000", "symbol": "dot"},
            {"key": "conn", "text": "凸虚线：连接关系（未核验为点线）", "color": "#000", "symbol": "line_dash"},
            {"key": "hatch_h", "text": "横向纹理：走廊/门厅", "color": "#000", "symbol": "hatch_h"},
            {"key": "dots", "text": "点状纹理：房间", "color": "#000", "symbol": "dots"},
            {"key": "cross", "text": "交叉纹理：卫生间", "color": "#000", "symbol": "cross"},
            {"key": "braille", "text": "盲文点位：空间名称（国际盲文，仅拉丁字母/数字）", "color": "#000", "symbol": "braille"},
        ]
    if profile in ("high_contrast", "large_print"):
        legend.insert(
            0,
            {"key": "shape", "text": "空间类别用形状+纹理编码，不依赖颜色", "color": pal["label"], "symbol": "shape"},
        )
    if profile == "simplified":
        legend.insert(
            0,
            {"key": "no_wall", "text": "隐藏墙体，仅显示空间与候选连接", "color": pal["label"], "symbol": "block"},
        )
    if any(e["type"] == "opening" and e["kind"] == "window" for e in plan.elements):
        legend.append(
            {"key": "window", "text": "窗户（仅标准图显示，不作为通行连接）", "color": pal["window"], "symbol": "window_hatch"}
        )
    return legend


def _nonvisual_description(
    doc: MapDocument, floor_id: str, reference_space_id: str | None
) -> list[dict[str, Any]]:
    """结构化非视觉描述：位置、方位、相邻、可达、设施、核验状态。

    无比例尺时不给米制；未知值保持 null。
    """
    from .geometry import bearing_degrees, bearing_label

    spaces = [s for s in doc.spaces if s.floor_id == floor_id]
    if not spaces:
        return []
    ref = doc.space_by_id(reference_space_id) if reference_space_id else None
    if ref is not None and ref.floor_id != floor_id:
        ref = None
    ref_c = geometry_centroid(ref.geometry) if ref else None

    conn_by_space: dict[str, list[Connector]] = {}
    for c in doc.connectors:
        if c.floor_id != floor_id:
            continue
        conn_by_space.setdefault(c.from_space_id, []).append(c)
        conn_by_space.setdefault(c.to_space_id, []).append(c)

    fac_by_space: dict[str, list[Facility]] = {}
    for f in doc.facilities:
        if f.floor_id == floor_id:
            fac_by_space.setdefault(f.space_id or "", []).append(f)

    out: list[dict[str, Any]] = []
    for s in sorted(spaces, key=_importance):
        c = geometry_centroid(s.geometry)
        bearing = compass = direction_reference = None
        if ref_c is not None and (abs(c.x - ref_c.x) > 1e-9 or abs(c.y - ref_c.y) > 1e-9):
            bearing = round(bearing_degrees(ref_c, c, doc.coordinate_system), 1)
            compass, direction_reference = bearing_label(bearing, doc.coordinate_system)

        links: list[dict[str, Any]] = []
        for cn in conn_by_space.get(s.id, []):
            other_id = cn.to_space_id if cn.from_space_id == s.id else cn.from_space_id
            other = doc.space_by_id(other_id)
            links.append(
                {
                    "connector_id": cn.id,
                    "other_space_id": other_id,
                    "other_space_name": other.name if other else None,
                    "kind": cn.kind.value,
                    "traversable": cn.traversable,
                    "candidate_connected": cn.candidate_connected,
                    "accessible": cn.accessible,
                    "verification": cn.verification.value,
                    "width_m": cn.width_m,
                    "statement": (
                        "已核验可通行"
                        if _connector_state(cn) == "verified"
                        else "候选连接，现场通行未核验"
                        if _connector_state(cn) == "unverified"
                        else "通行条件未知"
                    ),
                }
            )

        out.append(
            {
                "space_id": s.id,
                "name": _space_label(s),
                "kind": s.kind.value,
                "verification": s.verification.value,
                "statement": (
                    "已人工核验"
                    if s.verification == VerificationStatus.VERIFIED
                    else "AI 解析，未人工核验"
                ),
                "area_units": round(polygon_area(s.geometry.points), 2),
                "area_m2": None,
                "bearing_from_reference": bearing,
                "compass_from_reference": compass,
                "direction_reference": direction_reference,
                "reference_space_id": ref.id if ref else None,
                "reference_space_name": ref.name if ref else None,
                "connections": links,
                "isolated": not links,
                "facilities": [
                    {
                        "id": f.id,
                        "kind": f.kind.value,
                        "name": f.name,
                        "accessible": f.accessible,
                        "verification": f.verification.value,
                    }
                    for f in fac_by_space.get(s.id, [])
                ],
            }
        )
    return out


def _tactile_spec(
    doc: MapDocument, plan: AccessiblePlan, bbox: dict[str, float]
) -> dict[str, Any]:
    """触觉图物理约束与盲文汇总。

    无比例尺 → 只声明"等比缩放示意"，不声明真实尺寸。
    """
    # 触觉可辨下限（经验值：凸线高 ≥0.3mm、线间距 ≥1.5mm、盲文点距 ≥2.5mm）
    sheet = {"width_mm": 210.0, "height_mm": 297.0, "margin_mm": 12.0}
    w = bbox["x1"] - bbox["x0"]
    h = bbox["y1"] - bbox["y0"]
    # 与 export_tactile_svg 保持一致：图头 26mm、页脚 30mm 不参与地图区缩放
    avail_w = sheet["width_mm"] - 2 * sheet["margin_mm"]
    avail_h = sheet["height_mm"] - 26.0 - 30.0 - sheet["margin_mm"]
    scale = min(avail_w / max(w, 1e-9), avail_h / max(h, 1e-9))

    braille_cells: list[dict[str, Any]] = []
    unsupported: list[str] = []
    for e in plan.elements:
        if e["type"] != "label":
            continue
        if e.get("braille_supported"):
            braille_cells.append(
                {"space_id": e["target_id"], "text": e["text"], "braille": e["braille"]}
            )
        else:
            unsupported.append(e["text"])

    return {
        "sheet": sheet,
        "units": "mm",
        "scale_mm_per_unit": round(scale, 5),
        "scale_is_real": doc.coordinate_system.has_scale,
        "scale_note": (
            "坐标系已声明比例尺，凸线尺寸可按真实尺寸换算"
            if doc.coordinate_system.has_scale
            else "坐标系无比例尺：本图为等比缩放示意触觉图，"
                 "不得标注真实米制尺寸，不得用于现场施工或现场导航"
        ),
        "min_feature": {
            "raised_line_height_mm": 0.3,
            "line_spacing_mm": 1.5,
            "braille_dot_diameter_mm": 1.4,
            "braille_dot_spacing_mm": 2.5,
            "braille_cell_spacing_mm": 6.0,
            "note": "触觉可辨下限为通用经验值，未经目标用户可用性验证",
        },
        "line_weights_mm": _TACTILE_LINE_MM,
        "hatch_patterns": sorted({str(e.get("hatch")) for e in plan.elements if e["type"] == "space"}),
        "braille_cells": braille_cells,
        "braille_unsupported_labels": unsupported,
        "braille_note": (
            "仅实现国际通用盲文（Grade 1）对拉丁字母/数字的转写；"
            "中文名称需按《汉语盲文方案》逐音节转写，当前未实现，"
            f"以下名称未生成盲文：{('、'.join(unsupported)) if unsupported else '无'}"
        ),
    }
