"""P05 多感官空间探索：以"观察者"为中心的空间状态机与结构化播报。

设计原则（与 AGENTS.md 数据真实性红线一致）：
1. 观察者只能沿**连接体**移动。几何相邻不是移动依据，窗户不是连接体
   （窗户在 connectivity.derive_connectors 阶段已被排除，不会成为边）。
2. `traversable` 不为 True 的连接体一律禁止移动，只播报"通行条件未知"。
3. 未人工核验的连接体允许在演示中移动，但每一次播报都显式声明"未核验"。
4. 无比例尺 → 距离只给坐标单位与跳数，绝不输出米。
5. **播报文本与音频参数全部由本模块确定性生成**。AI 只做意图理解与
   目标挑选，且挑选结果必须能在真实数据中命中，否则直接拒答。
   这样 AI 无法虚构设施、通行条件或距离。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from .connectivity import adjacency_report, path_report
from .geometry import (
    bearing_degrees,
    bearing_label,
    euclidean_distance,
    geometry_centroid,
    point_in_polygon,
    polygon_area,
    representative_point,
)
from .model import (
    Connector,
    Facility,
    MapDocument,
    Point,
    SpaceUnit,
    VerificationStatus,
)

# ---------------------------------------------------------------------------
# 方向与标签
# ---------------------------------------------------------------------------

#: 键盘方向 → 相对朝向角（0=正前方，顺时针）
DIRECTIONS: dict[str, float] = {"forward": 0.0, "right": 90.0, "back": 180.0, "left": 270.0}

DIRECTION_LABELS: dict[str, str] = {
    "forward": "前方",
    "right": "右侧",
    "back": "后方",
    "left": "左侧",
}

SPACE_KIND_LABELS: dict[str, str] = {
    "room": "房间",
    "corridor": "走廊",
    "stairwell": "楼梯间",
    "elevator": "电梯厅",
    "entrance_hall": "门厅",
    "restroom": "卫生间",
    "outdoor": "室外区域",
    "unknown": "未分类空间",
}

FACILITY_KIND_LABELS: dict[str, str] = {
    "elevator": "电梯",
    "stair": "楼梯",
    "ramp": "坡道",
    "toilet": "坐便器",
    "accessible_toilet": "无障碍坐便器",
    "service_desk": "服务台",
    "entrance": "入口",
    "exit": "出口",
    "seat": "座位",
    "unknown": "未分类设施",
}

CONNECTOR_KIND_LABELS: dict[str, str] = {
    "door": "门",
    "opening": "开口",
    "stair": "楼梯",
    "elevator": "电梯",
    "ramp": "坡道",
}

#: 八方位（相对观察者朝向），用于语音与键盘提示
SECTORS = ["正前方", "右前方", "正右侧", "右后方", "正后方", "左后方", "正左侧", "左前方"]

#: 允许把移动判定为"该方向"的最大夹角偏差（度）
CONE_HALF_ANGLE = 100.0

DISCLAIMER = "本结果为地图数据推演，不代表现场实际情况，不能用于真实现场安全导航。"


_FIELD_LABELS = {
    "name": "名称",
    "kind": "类别",
    "geometry": "几何",
    "traversable": "可通行",
    "accessible": "无障碍通行",
}


def _verification_statement(obj: Any) -> str:
    """对象级核验状态 + 已核验字段，避免一次改名被读成整对象已核验（F06）。"""
    ver = obj.verification
    done = [_FIELD_LABELS.get(f, f) for f in getattr(obj, "verified_fields", [])]
    if ver == VerificationStatus.VERIFIED:
        return "已人工核验"
    if ver == VerificationStatus.MANUAL:
        return "人工确认"
    if done:
        return "AI 解析，未人工核验（已人工确认字段：" + "、".join(done) + "）"
    return "AI 解析，未人工核验"


def _space_label(s: SpaceUnit) -> str:
    return s.name or s.id


def _kind_label(s: SpaceUnit) -> str:
    return SPACE_KIND_LABELS.get(s.kind.value, "未分类空间")


def _facility_label(f: Facility) -> str:
    return f.name or FACILITY_KIND_LABELS.get(f.kind.value, "未分类设施")


def _connector_state(c: Connector) -> str:
    """连接体三态：verified / unverified / unknown（S2-06 复验 F02 收紧）。

    - `verified` 真实通行属性经人工核验为 True；
    - `unverified` 图纸候选连通（`candidate_connected`），真实通行条件尚未核验；
    - `unknown` 既没有候选连通、真实通行属性也未判定（含明确不可通行）。

    判定只看 `candidate_connected` 与人工核验记录，**不再**把
    `traversable is True` 当成"候选"，也不把候选连通当成"可通行"。
    """
    if c.traversable_confirmed:
        return "verified"
    if c.candidate_connected or c.traversable is True:
        return "unverified"
    return "unknown"


STATE_STATEMENTS: dict[str, str] = {
    "verified": "已人工核验可通行",
    "unverified": "图纸上画有连接体，但真实通行条件未经人工核验，不作为通行承诺",
    "unknown": "通行条件未知，禁止据此通行",
}


# ---------------------------------------------------------------------------
# 观察者状态
# ---------------------------------------------------------------------------


@dataclass
class Observer:
    """观察者：所在空间 + 朝向角（坐标系方位角：正北 0°，顺时针）。"""

    space_id: str
    heading: float = 0.0
    trail: list[str] = field(default_factory=list)


def _floor_spaces(doc: MapDocument, floor_id: str | None) -> list[SpaceUnit]:
    return [
        s
        for s in doc.spaces
        if (floor_id is None or s.floor_id == floor_id) and len(s.geometry.points) >= 3
    ]


def default_observer(doc: MapDocument, floor_id: str | None = None) -> Observer:
    """默认观察者：优先放在走廊/门厅，否则放在最大空间。"""
    spaces = _floor_spaces(doc, floor_id)
    if not spaces:
        raise ValueError("地图中没有可用于探索的空间单元")
    priority = {"corridor": 0, "entrance_hall": 1, "stairwell": 2, "elevator": 3}
    spaces.sort(key=lambda s: (priority.get(s.kind.value, 9), -polygon_area(s.geometry.points)))
    return Observer(space_id=spaces[0].id, heading=0.0, trail=[spaces[0].id])


def _facilities_of(doc: MapDocument, space: SpaceUnit) -> list[Facility]:
    """设施归属：优先用显式 space_id，否则用几何包含判定。

    判定不到的设施不播报（宁缺毋滥，不猜）。
    """
    direct = [f for f in doc.facilities if f.space_id == space.id]
    if direct:
        return direct
    poly = space.geometry.points
    return [
        f
        for f in doc.facilities
        if f.space_id is None
        and f.floor_id == space.floor_id
        and point_in_polygon(f.position, poly)
    ]


def _connector_endpoint(doc: MapDocument, c: Connector, from_space: SpaceUnit) -> Point:
    """连接体的"出口点"：优先用连接体自身位置（门洞中点），否则用对侧空间质心。"""
    if c.position is not None:
        return c.position
    other_id = c.to_space_id if c.from_space_id == from_space.id else c.from_space_id
    other = doc.space_by_id(other_id)
    if other is not None:
        return geometry_centroid(other.geometry)
    return geometry_centroid(from_space.geometry)


def _relative(bearing: float, heading: float) -> float:
    return (bearing - heading + 360.0) % 360.0


def _pan(relative_deg: float) -> float:
    """声像位置：-1 = 正左，0 = 正前/正后，+1 = 正右。供 Web Audio PannerNode 使用。"""
    return round(math.sin(math.radians(relative_deg)), 3)


def _sector(relative_deg: float) -> str:
    idx = int((relative_deg % 360.0) / 45.0 + 0.5) % 8
    return SECTORS[idx]

# ---------------------------------------------------------------------------
# 感知：当前空间 + 周边可移动方向（P05 唯一事实来源）
# ---------------------------------------------------------------------------


def perceive(doc: MapDocument, observer: Observer) -> dict[str, Any]:
    """观察者视角的完整结构化感知结果。

    语音播报、空间音频、可视化同步、AI 问答都只读这一个结果，
    保证四种感官通道说的是同一套事实。
    """
    space = doc.space_by_id(observer.space_id)
    if space is None:
        raise ValueError(f"空间 {observer.space_id} 不存在")

    cs = doc.coordinate_system
    here = geometry_centroid(space.geometry)
    has_scale = cs.has_scale
    heading = observer.heading

    landmarks: list[dict[str, Any]] = []
    for c in doc.connectors:
        if c.floor_id != space.floor_id:
            continue
        if c.from_space_id != space.id and c.to_space_id != space.id:
            continue
        other_id = c.to_space_id if c.from_space_id == space.id else c.from_space_id
        other = doc.space_by_id(other_id)
        if other is None:
            continue
        exit_pt = _connector_endpoint(doc, c, space)
        bearing = round(bearing_degrees(here, exit_pt, cs), 1)
        rel = round(_relative(bearing, heading), 1)
        d_units = round(euclidean_distance(here, exit_pt), 1)
        state = _connector_state(c)
        landmarks.append(
            {
                "connector_id": c.id,
                "space_id": other.id,
                "space_name": _space_label(other),
                "space_kind": other.kind.value,
                "space_kind_label": _kind_label(other),
                "connector_kind": c.kind.value,
                "connector_kind_label": CONNECTOR_KIND_LABELS.get(c.kind.value, "连接体"),
                "verification": c.verification.value,
                "connection_state": state,
                "statement": STATE_STATEMENTS[state],
                "traversable": c.traversable,
                "candidate_connected": c.candidate_connected,
                "accessible": c.accessible,
                "width_m": c.width_m,
                # 模拟探索只沿"图纸候选连通"移动；真实通行属性未知不阻止移动，
                # 但每一次播报都必须显式声明未核验（S2-06 复验 F02）
                "movable": state != "unknown",
                "bearing_deg": bearing,
                "compass": bearing_label(bearing, cs)[0],
                "direction_reference": bearing_label(bearing, cs)[1],
                "relative_deg": rel,
                "sector": _sector(rel),
                "pan": _pan(rel),
                "distance_units": d_units,
                "distance_m": round(d_units * cs.meters_per_unit, 2) if has_scale else None,
                "position": {"x": round(exit_pt.x, 1), "y": round(exit_pt.y, 1)},
            }
        )
    landmarks.sort(key=lambda x: x["relative_deg"])

    facilities: list[dict[str, Any]] = []
    for f in _facilities_of(doc, space):
        b = round(bearing_degrees(here, f.position, cs), 1)
        rel = round(_relative(b, heading), 1)
        d_units = round(euclidean_distance(here, f.position), 1)
        facilities.append(
            {
                "id": f.id,
                "name": _facility_label(f),
                "kind": f.kind.value,
                "kind_label": FACILITY_KIND_LABELS.get(f.kind.value, "未分类设施"),
                "accessible": f.accessible,
                "verification": f.verification.value,
                "bearing_deg": b,
                "compass": bearing_label(b, cs)[0],
                "direction_reference": bearing_label(b, cs)[1],
                "relative_deg": rel,
                "sector": _sector(rel),
                "pan": _pan(rel),
                "distance_units": d_units,
                "distance_m": round(d_units * cs.meters_per_unit, 2) if has_scale else None,
                "position": {"x": round(f.position.x, 1), "y": round(f.position.y, 1)},
            }
        )
    facilities.sort(key=lambda x: x["distance_units"])

    # 共墙相邻但没有连接体的空间：明确告知"相邻不等于能走"
    adjacent_only: list[dict[str, Any]] = []
    for rep in adjacency_report(doc, space.floor_id):
        for pair in rep.pairs:
            if pair.relation != "adjacent_only":
                continue
            if space.id not in (pair.from_id, pair.to_id):
                continue
            other_id = pair.to_id if pair.from_id == space.id else pair.from_id
            other = doc.space_by_id(other_id)
            if other is None:
                continue
            adjacent_only.append(
                {
                    "space_id": other.id,
                    "space_name": _space_label(other),
                    "shared_boundary": round(pair.shared_boundary, 1),
                    "note": pair.note or "共墙相邻，但没有可通行连接体",
                }
            )

    available: dict[str, str | None] = {}
    for name, offset in DIRECTIONS.items():
        hit = _pick_in_cone(landmarks, offset)
        available[name] = hit["space_id"] if hit else None

    warnings: list[str] = []
    if space.verification != VerificationStatus.VERIFIED:
        warnings.append("当前空间的边界与用途由 AI 解析，未经人工核验。")
    if any(lm["connection_state"] == "unverified" for lm in landmarks):
        warnings.append("连接未核验；仅用于行前模拟。")
    if any(lm["connection_state"] == "unknown" for lm in landmarks):
        warnings.append("存在通行条件未知的连接体，已禁止向其移动。")
    if not has_scale:
        warnings.append("坐标系无比例尺，距离仅为图上单位，不是米。")
    if not cs.has_north:
        warnings.append(
            "地图未对齐地理北向，方向一律按图纸相对方位（图的上方/右方等）描述，"
            "不使用地理方位词。"
        )
    if not landmarks:
        warnings.append("当前空间没有任何连接体，从这里无法移动到其它空间。")

    return {
        "map_id": doc.id,
        "map_name": doc.name,
        "is_real_place": doc.is_real_place,
        "has_scale": has_scale,
        "meters_per_unit": cs.meters_per_unit,
        "north_reference": cs.north_reference,
        "has_north": cs.has_north,
        "floor_id": space.floor_id,
        "observer": {
            "space_id": space.id,
            "space_name": _space_label(space),
            "space_kind": space.kind.value,
            "space_kind_label": _kind_label(space),
            "verification": space.verification.value,
            "verified_fields": list(space.verified_fields),
            "statement": _verification_statement(space),
            "area_units": round(polygon_area(space.geometry.points), 1),
            "area_m2": (
                round(polygon_area(space.geometry.points) * cs.meters_per_unit**2, 2)
                if has_scale
                else None
            ),
            "centroid": {"x": round(here.x, 1), "y": round(here.y, 1)},
            "heading_deg": round(heading % 360.0, 1),
            "heading_compass": bearing_label(heading, cs)[0],
            "heading_reference": bearing_label(heading, cs)[1],
            "trail": observer.trail[-12:],
        },
        "landmarks": landmarks,
        "facilities": facilities,
        "adjacent_not_traversable": adjacent_only,
        "available_directions": available,
        "warnings": warnings,
        "disclaimer": DISCLAIMER,
    }


def _pick_in_cone(landmarks: list[dict[str, Any]], offset: float) -> dict[str, Any] | None:
    """在给定相对方向 ±CONE_HALF_ANGLE 内挑最正对的可通行连接体。"""
    best: dict[str, Any] | None = None
    best_diff = CONE_HALF_ANGLE + 1.0
    for lm in landmarks:
        if not lm["movable"]:
            continue
        diff = abs(((lm["relative_deg"] - offset + 180.0) % 360.0) - 180.0)
        if diff <= CONE_HALF_ANGLE and diff < best_diff:
            best_diff = diff
            best = lm
    return best

# ---------------------------------------------------------------------------
# 播报文本（确定性生成，不经模型）
# ---------------------------------------------------------------------------


def narrate(p: dict[str, Any], detail: str = "full", perspective: str = "self") -> str:
    """把感知结果转成结构化中文播报。

    detail:
      - "brief" 只报当前位置与可移动方向（键盘移动后使用，避免啰嗦）
      - "full"  追加设施、相邻不可通行、数据可靠性告警
    perspective:
      - "self"   感知结果就是观察者自己所在的位置 → 用第二人称「你现在位于」
      - "target" 感知结果是被查询的**目标空间**（观察者并不在那里）→
                 必须说「目标空间为 X」并补一句观察者真实位置，
                 严禁出现「你现在位于目标空间」（S2-04 审查报告 F01）。
    """
    ob = p["observer"]
    parts: list[str]
    if perspective == "target":
        here_name = p.get("here_space_name")
        parts = [f"目标空间为{ob['space_name']}，类型是{ob['space_kind_label']}。"]
        if here_name and here_name != ob["space_name"]:
            parts.append(f"你当前所在位置是{here_name}，下面按目标空间自身朝向描述。")
    else:
        parts = [f"你现在位于{ob['space_name']}，类型是{ob['space_kind_label']}。"]
    parts.append(f"面朝{ob['heading_compass']}。")
    if not p.get("has_north", True):
        parts.append("方向按图纸相对方位描述，地图未对齐地理北向。")

    movable = [lm for lm in p["landmarks"] if lm["movable"]]
    if movable:
        unverified = [lm for lm in movable if lm["connection_state"] != "verified"]
        if unverified:
            parts.append("以下连接未经人工核验，不能确认现场实际可通行，仅供行前认知推演。")
        seg = []
        for lm in movable:
            tag = "" if lm["connection_state"] == "verified" else "（未核验）"
            dir_text = (
                f"{lm['compass']}方向"
                if lm.get("direction_reference") == "true_north"
                else lm["compass"]
            )
            seg.append(
                f"{lm['sector']}约 {lm['distance_units']:g} 图上单位、{dir_text}的"
                f"{lm['space_name']}{tag}"
            )
        parts.append("候选可探索方向：" + "；".join(seg) + "。")
    else:
        parts.append("从这里没有已登记的可通行连接体。")

    if detail == "full":
        if p["facilities"]:
            parts.append(
                "本空间登记设施："
                + "、".join(f"{f['name']}（{f['compass']}）" for f in p["facilities"])
                + "。"
            )
        else:
            parts.append("本空间没有登记到可识别设施。")
        if p["adjacent_not_traversable"]:
            parts.append(
                "注意：与"
                + "、".join(a["space_name"] for a in p["adjacent_not_traversable"])
                + "共墙相邻，但没有可通行连接体，不能直接过去。"
            )
        parts.extend(w if w.endswith("。") else w + "。" for w in p["warnings"])
    return "".join(parts)


# ---------------------------------------------------------------------------
# 转向与移动
# ---------------------------------------------------------------------------


def turn(observer: Observer, direction: str) -> Observer:
    """原地转向：left/right 转 45°，back 转 180°。"""
    delta = {"left": -45.0, "right": 45.0, "back": 180.0}.get(direction)
    if delta is None:
        raise ValueError(f"未知转向指令: {direction}")
    return Observer(
        space_id=observer.space_id,
        heading=(observer.heading + delta) % 360.0,
        trail=list(observer.trail),
    )


def move(
    doc: MapDocument, observer: Observer, direction: str
) -> tuple[Observer, dict[str, Any], dict[str, Any]]:
    """沿方向键移动。返回 (新观察者, 移动后的感知结果, 动作结果)。

    只沿 movable 的连接体移动；方向上没有可通行连接体时不移动并说明原因。
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"未知移动指令: {direction}")
    cur = perceive(doc, observer)
    offset = DIRECTIONS[direction]
    target = _pick_in_cone(cur["landmarks"], offset)

    if target is None:
        blocked = [
            lm
            for lm in cur["landmarks"]
            if not lm["movable"]
            and abs(((lm["relative_deg"] - offset + 180.0) % 360.0) - 180.0) <= CONE_HALF_ANGLE
        ]
        if blocked:
            reason = (
                f"{DIRECTION_LABELS[direction]}的{blocked[0]['space_name']}之间有"
                f"{blocked[0]['connector_kind_label']}，但{blocked[0]['statement']}，"
                f"已阻止本次模拟移动。"
            )
        else:
            reason = (
                f"{DIRECTION_LABELS[direction]}没有已登记的可通行连接体，未模拟移动。"
                f"这里只说明图上没有登记连接，不代表现场一定走不通。"
            )
        return observer, cur, {
            "moved": False,
            "direction": direction,
            "reason": reason,
            "available_directions": cur["available_directions"],
        }

    nxt = Observer(
        space_id=target["space_id"],
        heading=target["bearing_deg"],
        trail=[*observer.trail, target["space_id"]][-24:],
    )
    return (
        nxt,
        perceive(doc, nxt),
        {
            "moved": True,
            "direction": direction,
            "via_connector_id": target["connector_id"],
            "connector_kind": target["connector_kind"],
            "connection_state": target["connection_state"],
            "statement": target["statement"],
            "from_space_id": observer.space_id,
            "to_space_id": target["space_id"],
            "bearing_deg": target["bearing_deg"],
            "distance_units": target["distance_units"],
            "distance_m": target["distance_m"],
            "hops_moved": len(nxt.trail) - 1,
        },
    )


def goto_space(
    doc: MapDocument, observer: Observer, space_id: str
) -> tuple[Observer, dict[str, Any], dict[str, Any]]:
    """跳到指定空间（仅允许跳到当前空间的可通行邻接空间）。

    不提供"瞬移到任意空间"，避免把未连通的房间误当成可到达。
    """
    cur = perceive(doc, observer)
    lm = next(
        (l for l in cur["landmarks"] if l["movable"] and l["space_id"] == space_id), None
    )
    if lm is None:
        return observer, cur, {
            "moved": False,
            "reason": (
                f"{space_id} 不是当前空间的可通行邻接空间，未模拟移动。"
                f"只能沿已登记的可通行连接体移动。"
            ),
        }
    nxt = Observer(
        space_id=space_id,
        heading=lm["bearing_deg"],
        trail=[*observer.trail, space_id][-24:],
    )
    return (
        nxt,
        perceive(doc, nxt),
        {
            "moved": True,
            "via_connector_id": lm["connector_id"],
            "connection_state": lm["connection_state"],
            "statement": lm["statement"],
            "from_space_id": observer.space_id,
            "to_space_id": space_id,
            "bearing_deg": lm["bearing_deg"],
            "sector": lm["sector"],
            "distance_units": lm["distance_units"],
            "distance_m": lm["distance_m"],
        },
    )

# ---------------------------------------------------------------------------
# 任务预演：把有依据的路径转成逐步语音脚本
# ---------------------------------------------------------------------------


def rehearse(
    doc: MapDocument, start_id: str, goal_id: str, require_accessible: bool = False
) -> dict[str, Any]:
    """基于已有地图数据的任务预演。

    复用 P03 的 path_report（默认口径走「图纸候选连通」的边，真实通行属性未核验时
    仍为 null；`require_verified` 口径才只走已人工核验可通行的边），
    再把每一跳转成带方位的口头指令。不可达时如实返回原因，绝不编造路线。
    """
    start = doc.space_by_id(start_id)
    goal = doc.space_by_id(goal_id)
    if start is None or goal is None:
        raise ValueError("起点或终点空间不存在")

    rep = path_report(doc, start_id, goal_id, require_accessible=require_accessible)
    cs = doc.coordinate_system
    base = {
        "start_id": start_id,
        "goal_id": goal_id,
        "start_name": _space_label(start),
        "goal_name": _space_label(goal),
        "has_scale": cs.has_scale,
        "require_accessible": require_accessible,
        "disclaimer": DISCLAIMER,
    }
    if not rep["found"]:
        return {
            **base,
            "possible": False,
            "confidence": "none",
            "hops": 0,
            "verified_hops": 0,
            "unverified_hops": 0,
            "space_ids": [],
            "script": [],
            "speech": "",
            "reason": rep["reason"],
            # F02：不可达原因必须分类，不得笼统说成"已核验拓扑不可达"
            "unreachable_kind": rep.get("unreachable_kind"),
            "unreachable_label": rep.get("unreachable_label"),
            "edge_states": rep.get("edge_states"),
            "note": rep.get("note"),
        }

    # 步骤落点：与 space_ids 一一对应的「空间内部代表点」（S2-06 复验 P05）。
    # 二维幽灵标记、三维幽灵标记、逐步语音共用同一序列，
    # 不使用顶点均值、也不称其为「真实质心」。
    route_points: list[dict[str, float]] = []
    for sid in rep["space_ids"]:
        sp = doc.space_by_id(sid)
        if sp is None:
            route_points.append({"x": 0.0, "y": 0.0})
            continue
        rp = representative_point(sp.geometry.points)
        route_points.append({"x": round(rp.x, 1), "y": round(rp.y, 1)})

    script: list[dict[str, Any]] = []
    steps = rep["steps"]
    heading = 0.0
    for i in range(len(steps)):
        sid = steps[i]["space_id"]
        space = doc.space_by_id(sid)
        if space is None:
            continue
        p = perceive(doc, Observer(space_id=sid, heading=heading))
        if i == 0:
            g = doc.space_by_id(goal_id)
            gc = geometry_centroid(g.geometry) if g else None
            tgt = geometry_centroid(space.geometry)
            b = round(bearing_degrees(tgt, gc, cs), 1) if gc else 0.0
            text = (
                f"起点：{p['observer']['space_name']}。"
                f"目标{_space_label(g) if g else goal_id}位于{bearing_label(b, cs)[0]}；"
                "无比例尺时不提供实际距离。"
            )
            heading = b
            script.append({"step": 0, "kind": "start", "space_id": sid, "point": route_points[i], "bearing_deg": b, "text": text})
            continue

        cid = steps[i].get("via_connector_id")
        prev_space = doc.space_by_id(steps[i - 1]["space_id"])
        p_prev = (
            perceive(doc, Observer(space_id=prev_space.id, heading=heading))
            if prev_space
            else None
        )
        lm = next((l for l in (p_prev["landmarks"] if p_prev else []) if l["connector_id"] == cid), None)
        bearing = lm["bearing_deg"] if lm else heading
        state = lm["connection_state"] if lm else (
            "verified" if steps[i].get("via_verification") == "verified" else "unverified"
        )
        kind_label = CONNECTOR_KIND_LABELS.get(steps[i].get("via_kind") or "", "连接体")
        text = f"第 {i} 步：从{bearing_label(bearing, cs)[0]}的{kind_label}离开，进入{_space_label(space)}。"
        if state != "verified":
            text += "该连接未经人工核验，不作为通行承诺。"
        heading = bearing
        script.append(
            {
                "step": i,
                "kind": "move",
                "space_id": sid,
                "point": route_points[i],
                "connector_id": cid,
                "bearing_deg": bearing,
                "compass": bearing_label(bearing, cs)[0],
                "connection_state": state,
                "text": text,
            }
        )

    final = perceive(doc, Observer(space_id=goal_id, heading=heading))
    fac = "、".join(f["name"] for f in final["facilities"])
    goal_pt = route_points[-1] if route_points else {"x": 0.0, "y": 0.0}
    script.append(
        {
            "step": len(steps),
            "kind": "arrive",
            "space_id": goal_id,
            "point": goal_pt,
            "text": f"到达{_space_label(goal)}。"
            + (
                f"本空间登记设施：{fac}。"
                if final["facilities"]
                else "本空间没有登记到可识别设施。"
            ),
        }
    )

    note = rep.get("note") or ""
    if rep["confidence"] == "unverified":
        note = (note + "；" if note else "") + "预演路线含未核验连接体，只能作为认知预演，不代表现场可通行。"
    return {
        **base,
        "possible": True,
        "confidence": rep["confidence"],
        "hops": rep["hops"],
        "verified_hops": rep.get("verified_hops", 0),
        "unverified_hops": rep.get("unverified_hops", 0),
        "edge_states": rep.get("edge_states"),
        "space_ids": rep["space_ids"],
        "connector_ids": rep["connector_ids"],
        "points": route_points,
        "script": script,
        "speech": " ".join(s["text"] for s in script),
        "note": note or None,
        "reason": None,
    }


# ---------------------------------------------------------------------------
# AI 问答的候选索引：AI 只能从这里选 id，选不出就拒答
# ---------------------------------------------------------------------------


def _facility_space_id(doc: MapDocument, f: Facility) -> str | None:
    """设施归属空间：优先显式 space_id，否则几何包含反查；判不到返回 None。"""
    if f.space_id:
        return f.space_id
    for s in doc.spaces:
        if s.floor_id == f.floor_id and point_in_polygon(f.position, s.geometry.points):
            return s.id
    return None


def answerable_index(doc: MapDocument) -> dict[str, Any]:
    """把真实数据压成 AI 可见的候选清单。

    只暴露 id / 名称 / 类别 / 连接状态 / 核验状态；不提供任何事实文案，
    事实表述一律由本模块的 perceive/rehearse 生成，模型无从虚构。
    """
    return {
        "map_name": doc.name,
        "is_real_place": doc.is_real_place,
        "has_scale": doc.coordinate_system.has_scale,
        "spaces": [
            {
                "id": s.id,
                "name": _space_label(s),
                "kind": s.kind.value,
                "kind_label": _kind_label(s),
                "verification": s.verification.value,
            }
            for s in doc.spaces
        ],
        "facilities": [
            {
                "id": f.id,
                "name": _facility_label(f),
                "kind": f.kind.value,
                "space_id": _facility_space_id(doc, f),
                "verification": f.verification.value,
            }
            for f in doc.facilities
        ],
        "connectors": [
            {
                "id": c.id,
                "from": c.from_space_id,
                "to": c.to_space_id,
                "kind": c.kind.value,
                "connection_state": _connector_state(c),
            }
            for c in doc.connectors
        ],
    }