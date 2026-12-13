"""从门洞几何推导拓扑连接体（Connector），并输出邻接关系图。

核心红线（与 ACCEPTANCE_CRITERIA 一致）
--------------------------------------
1. **几何相邻 ≠ 可通行**。"共墙相邻"与"有连接体连通"是两套独立结论，
   本模块分别输出，绝不合并；仅相邻而无门洞的空间对一律标记为不可通行。
2. **窗户永远不是通行连接**。窗与类型未判定（`unknown`）的开口只输出诊断，
   不生成边。
3. **推导不出两侧空间的开口不生成连接体**，只输出 unresolved 诊断，
   交人工核验补齐，绝不猜测。
4. **无比例尺 → 门宽、米制距离一律 None**。

推导方法（确定性、可复现）
--------------------------
门洞是贴在墙上的细长多边形。取墙走向为参考方向，
垂直于墙走向、从门洞中心向两侧各做一组探针（多个距离），
落在哪个空间多边形内即该侧空间。要求所有距离的探针结果一致且唯一，
才认定该侧空间；否则判为 unresolved。

两类开口的墙走向取法不同（各有依据）：
- `door`（CAD 图纸的门洞，墙体已按构件分段）：用所属墙体的整体长轴，
  与 S1/S2 既有行为完全一致，不做任何改变。
- `opening`（色块地图解析出的"分隔带断开"，所属分隔带是整张连通的网）：
  整体长轴没有意义，改用**离门洞最近且足够长的墙边**作为局部走向；
  找不到合格边时退回整体长轴。
  这类连接体 `kind=opening`、`verification` 跟随开口（默认 `ai_proposed`），
  由 `check_consistency` 产出 `UNVERIFIED_TRAVERSABLE` 警告并在 UI 显式提示，
  表示"图纸所示连通"，不是真实建筑通行承诺。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .geometry import (
    bounding_box,
    point_in_polygon,
    point_to_segment_distance,
    polygon_area,
    polygon_centroid,
    shared_boundary_length,
)
from .model import (
    Connector,
    ConnectorKind,
    GeometryKind,
    MapDocument,
    Opening,
    OpeningKind,
    Point,
    Provenance,
    SourceKind,
    SpaceUnit,
    VerificationStatus,
)

# 垂直于墙走向的探针距离（坐标单位）。多距离交叉验证，避免探针落进隔壁。
PROBE_DISTANCES: tuple[float, ...] = (4.0, 8.0, 14.0, 22.0)


@dataclass
class ConnectorDiagnosis:
    """一条"没能生成连接体"的诊断。

    code:
      - WINDOW_EXCLUDED   窗户，按红线不作为通行连接
      - NOT_A_DOOR        开口类型未判定为门，不作为通行依据
      - NO_WALL           开口未归属任何墙体，无法确定墙走向
      - SIDE_AMBIGUOUS    某一侧探针结果不一致或同时命中多个空间
      - SIDE_UNKNOWN      某一侧探针没有命中任何空间
      - SELF_LOOP         两侧是同一空间
    """

    opening_id: str
    code: str
    message: str
    from_space_id: str | None = None
    to_space_id: str | None = None


@dataclass
class DerivationResult:
    connectors: list[Connector] = field(default_factory=list)
    diagnoses: list[ConnectorDiagnosis] = field(default_factory=list)


def _axis_of(points: list[Point]) -> str:
    """长轴方向：'H' 水平墙，'V' 垂直墙。"""
    x0, y0, x1, y1 = bounding_box(points)
    return "H" if (x1 - x0) >= (y1 - y0) else "V"


#: 局部墙走向候选边的最小长度（坐标单位）
MIN_LOCAL_EDGE_LEN = 12.0


def _local_axis_of(opening_points: list[Point], wall_points: list[Point]) -> str | None:
    """离开口最近且足够长的墙边方向，作为该开口处的局部墙走向。

    用于"整张连通分隔带"这类墙：它的整体长轴没有物理意义，
    只有开口附近那段边的方向才是墙的真实走向。找不到合格边时返回 None。
    """
    if len(wall_points) < 3:
        return None
    center = polygon_centroid(opening_points)
    best: tuple[float, str] | None = None
    n = len(wall_points)
    for i in range(n):
        a, b = wall_points[i], wall_points[(i + 1) % n]
        dx, dy = b.x - a.x, b.y - a.y
        length = math.hypot(dx, dy)
        if length < MIN_LOCAL_EDGE_LEN:
            continue
        d = point_to_segment_distance(center, a, b)
        axis = "H" if abs(dx) >= abs(dy) else "V"
        if best is None or d < best[0]:
            best = (d, axis)
    return best[1] if best else None


def _probe(polygons: list[tuple[str, list[Point]]], pt: Point) -> list[str]:
    return [sid for sid, pts in polygons if point_in_polygon(pt, pts)]


def _side_spaces(
    polygons: list[tuple[str, list[Point]]],
    center: Point,
    axis: str,
    sign: int,
) -> tuple[list[str], list[str]]:
    """返回 (各距离探针命中的空间列表, 该侧结论空间列表)。

    结论空间列表：所有距离都命中同一个空间时为该单元素列表，否则为空。
    """
    hits_per_distance: list[list[str]] = []
    for d in PROBE_DISTANCES:
        pt = Point(
            x=center.x + (sign * d if axis == "V" else 0.0),
            y=center.y + (sign * d if axis == "H" else 0.0),
        )
        hits_per_distance.append(_probe(polygons, pt))

    consistent: list[str] = []
    first = hits_per_distance[0]
    if len(first) == 1 and all(h == first for h in hits_per_distance):
        consistent = list(first)
    return hits_per_distance, consistent


def derive_connectors(doc: MapDocument) -> DerivationResult:
    """从 Door 类开口推导连接体。窗户与无法判定者只出诊断，不生成边。"""
    result = DerivationResult()

    polygons: list[tuple[str, list[Point]]] = [
        (s.id, s.geometry.points)
        for s in doc.spaces
        if s.geometry.kind == GeometryKind.POLYGON
    ]
    wall_axis: dict[str, str] = {}
    wall_points: dict[str, list[Point]] = {}
    for w in doc.walls:
        if w.geometry.kind == GeometryKind.POLYGON:
            wall_axis[w.id] = _axis_of(w.geometry.points)
            wall_points[w.id] = w.geometry.points

    for op in doc.openings:
        if op.geometry.kind != GeometryKind.POLYGON:
            continue

        if op.kind == OpeningKind.WINDOW:
            result.diagnoses.append(
                ConnectorDiagnosis(
                    opening_id=op.id,
                    code="WINDOW_EXCLUDED",
                    message="窗户不是通行连接，未生成拓扑边（验收红线）",
                )
            )
            continue
        if op.kind not in (OpeningKind.DOOR, OpeningKind.OPENING):
            result.diagnoses.append(
                ConnectorDiagnosis(
                    opening_id=op.id,
                    code="NOT_A_DOOR",
                    message=(
                        f"开口类型为 {op.kind.value}，未判定为门或开口，不作为通行依据"
                    ),
                )
            )
            continue
        if op.wall_id is None or op.wall_id not in wall_axis:
            result.diagnoses.append(
                ConnectorDiagnosis(
                    opening_id=op.id,
                    code="NO_WALL",
                    message="开口未归属任何墙体，无法确定墙走向，未生成拓扑边",
                )
            )
            continue

        center = polygon_centroid(op.geometry.points)
        axis_basis = "墙体整体长轴"
        axis = wall_axis[op.wall_id]
        if op.kind == OpeningKind.OPENING:
            local = _local_axis_of(op.geometry.points, wall_points[op.wall_id])
            if local is not None:
                axis, axis_basis = local, "开口处局部墙边走向"

        neg_hits, neg = _side_spaces(polygons, center, axis, -1)
        pos_hits, pos = _side_spaces(polygons, center, axis, +1)

        def diagnose(hits: list[list[str]]) -> str:
            flat = {h for row in hits for h in row}
            return "SIDE_AMBIGUOUS" if len(flat) > 1 else "SIDE_UNKNOWN"

        if not neg or not pos:
            code = diagnose(neg_hits) if not neg else diagnose(pos_hits)
            side_desc = (
                f"负侧 {neg_hits}、正侧 {pos_hits}"
            )
            result.diagnoses.append(
                ConnectorDiagnosis(
                    opening_id=op.id,
                    code=code,
                    message=(
                        f"门洞 {op.id} 沿墙 {op.wall_id}（{axis} 向）两侧探针为 "
                        f"{side_desc}，无法确定两侧空间，未生成拓扑边"
                    ),
                    from_space_id=neg[0] if neg else None,
                    to_space_id=pos[0] if pos else None,
                )
            )
            continue

        if neg[0] == pos[0]:
            result.diagnoses.append(
                ConnectorDiagnosis(
                    opening_id=op.id,
                    code="SELF_LOOP",
                    message=f"门洞 {op.id} 两侧均为 {neg[0]}，不构成空间间连接",
                    from_space_id=neg[0],
                    to_space_id=pos[0],
                )
            )
            continue

        a, b = sorted((neg[0], pos[0]))
        x0, y0, x1, y1 = bounding_box(op.geometry.points)
        width_units = max(x1 - x0, y1 - y0)
        cs = doc.coordinate_system
        # 无比例尺时净宽必须为 None，不得由像素值臆造米制
        width_m = width_units * cs.meters_per_unit if cs.has_scale else None

        result.connectors.append(
            Connector(
                id=f"conn_{op.id}",
                kind=(
                    ConnectorKind.DOOR
                    if op.kind == OpeningKind.DOOR
                    else ConnectorKind.OPENING
                ),
                floor_id=op.floor_id,
                from_space_id=a,
                to_space_id=b,
                position=Point(x=center.x, y=center.y),
                width_m=width_m,
                # S2-06 复验 F02：门洞几何只能证明"图纸上画了个门"，
                # 不能证明现场真的可通行。因此这里只置候选连通标记，
                # 真实通行属性一律 None（未知），由人工核验后写入。
                candidate_connected=True,
                traversable=None,
                accessible=None,  # 无障碍宽度未知，不得推断
                provenance=Provenance(
                    kind=SourceKind.AI_INFERENCE,
                    note=(
                        f"由{('门洞' if op.kind == OpeningKind.DOOR else '开口')} {op.id} 推导："
                        f"所属墙 {op.wall_id}（{axis} 向，{axis_basis}），"
                        f"两侧探针距离 {list(PROBE_DISTANCES)} 结果一致 → "
                        f"{a} / {b}；开口长度 {width_units:.1f} 坐标单位"
                        + (
                            f" = {width_m:.2f} m"
                            if width_m is not None
                            else "（无比例尺，不等于米）"
                        )
                        + (
                            ""
                            if op.kind == OpeningKind.DOOR
                            else "；依据是图纸上分隔带断开，非实地核验的通行条件"
                        )
                    ),
                ),
                verification=op.verification,
            )
        )

    return result


# ---------------------------------------------------------------------------
# 邻接关系图（与连通性严格分离）
# ---------------------------------------------------------------------------


@dataclass
class AdjacencyPair:
    """同一楼层两个空间的关系分类结论。

    relation:
      - connected       图纸上存在连接体（门洞），候选连通；真实通行看 `traversable`
      - adjacent_only   共墙相邻但没有任何门洞 → **不可通行**
      - separated       既不相邻也无连接体

    两层语义（S2-06 复验 F02）：
      - `candidate_connected`：图纸上有门洞/开口，可用于标识明确的模拟探索。
      - `traversable`：真实通行结论。True = 已人工核验可通行；
        False = 明确不可通行，或根本没有连接体；
        None = 有候选连接但真实通行条件尚未人工核验。
    """

    from_id: str
    to_id: str
    floor_id: str
    shared_boundary: float
    adjacent: bool
    connector_ids: list[str]
    relation: str
    traversable: bool | None
    candidate_connected: bool = False
    note: str | None = None


@dataclass
class AdjacencyReport:
    floor_id: str
    pairs: list[AdjacencyPair] = field(default_factory=list)

    def summary(self) -> dict[str, int]:
        out = {"connected": 0, "adjacent_only": 0, "separated": 0, "unverified": 0}
        for p in self.pairs:
            out[p.relation] = out.get(p.relation, 0) + 1
        out["unverified"] = sum(
            1 for p in self.pairs if p.relation == "connected" and p.traversable is None
        )
        return out


def adjacency_report(doc: MapDocument, floor_id: str | None = None) -> list[AdjacencyReport]:
    """按楼层输出邻接关系图。共墙即相邻；有连接体才连通。"""
    floors = [f.id for f in doc.floors] if floor_id is None else [floor_id]
    reports: list[AdjacencyReport] = []

    for fid in floors:
        spaces: list[SpaceUnit] = [
            s
            for s in doc.spaces
            if s.floor_id == fid and s.geometry.kind == GeometryKind.POLYGON
        ]
        conn_by_pair: dict[tuple[str, str], list[Connector]] = {}
        for c in doc.connectors:
            if c.floor_id != fid:
                continue
            key = tuple(sorted((c.from_space_id, c.to_space_id)))
            conn_by_pair.setdefault(key, []).append(c)  # type: ignore[arg-type]

        report = AdjacencyReport(floor_id=fid)
        for i in range(len(spaces)):
            for j in range(i + 1, len(spaces)):
                a, b = spaces[i], spaces[j]
                key = tuple(sorted((a.id, b.id)))  # type: ignore[arg-type]
                shared = shared_boundary_length(a.geometry.points, b.geometry.points)
                conns = conn_by_pair.get(key, [])  # type: ignore[arg-type]
                if conns:
                    relation = "connected"
                    candidate = any(c.candidate_connected for c in conns)
                    vals = [c.traversable for c in conns]
                    if any(v is True for v in vals):
                        traversable: bool | None = True
                        note = None
                    elif any(v is False for v in vals):
                        traversable = False
                        note = "连接体已人工判定为不可通行"
                    else:
                        traversable = None
                        note = "图纸上有连接体，但真实通行条件未经人工核验，路径查询已排除"
                elif shared > 0:
                    relation = "adjacent_only"
                    candidate = False
                    traversable = False
                    note = "共墙相邻但未发现门洞，按红线视为不可通行"
                else:
                    relation = "separated"
                    candidate = False
                    traversable = False
                    note = None
                report.pairs.append(
                    AdjacencyPair(
                        from_id=key[0],
                        to_id=key[1],
                        floor_id=fid,
                        shared_boundary=shared,
                        adjacent=shared > 0,
                        connector_ids=[c.id for c in conns],
                        relation=relation,
                        traversable=traversable,
                        candidate_connected=candidate,
                        note=note,
                    )
                )
        report.pairs.sort(key=lambda p: (-p.shared_boundary, p.from_id, p.to_id))
        reports.append(report)
    return reports


# ---------------------------------------------------------------------------
# 路径查询（带逐跳核验状态）
# ---------------------------------------------------------------------------


def path_report(
    doc: MapDocument,
    start_id: str,
    goal_id: str,
    require_accessible: bool = False,
    require_verified: bool = False,
) -> dict[str, object]:
    """有依据的路径计算：只走连接体，并逐跳标注核验状态。

    返回 `confidence`：
      - verified    全部跳次均人工核验
      - unverified  路径存在，但含未人工核验的连接体（不得对外承诺）
      - none        不可达，`reason` 说明原因
    另外返回（S2-04 审查报告 F02）：
      - `verified_hops` / `unverified_hops`：逐跳核验计数，避免"路径可走"被读成"已核验"
      - `unreachable_kind`：不可达原因分类（没有已核验路径 / 候选图未找到路径 /
        确认不可通行 / 无登记连接体）
      - `edge_states`：整层连接体语义统计（verified / candidate_only / unknown / impassable）
    - `require_verified=True`：改用严格口径，只走已人工核验可通行的边
    """
    from .topology import UNREACHABLE_LABELS, build_topology, find_path

    graph = build_topology(doc)
    res = find_path(
        graph,
        start_id,
        goal_id,
        require_accessible=require_accessible,
        require_verified=require_verified,
    )
    by_id = {c.id: c for c in doc.connectors}

    steps: list[dict[str, object]] = []
    unverified = 0
    for i, sid in enumerate(res.space_ids):
        space = doc.space_by_id(sid)
        step: dict[str, object] = {
            "space_id": sid,
            "space_name": space.name if space else None,
            "space_kind": space.kind.value if space else None,
        }
        if i > 0:
            cid = res.connector_ids[i - 1]
            c = by_id.get(cid)
            # 逐跳"未核验"以真实通行属性是否经人工核验为准（S2-06 复验 F02）：
            # 候选连通（traversable=None）一律算未核验，即使对象级状态被改成 verified。
            if c is not None and not c.traversable_confirmed:
                unverified += 1
            step["via_connector_id"] = cid
            step["via_kind"] = c.kind.value if c else None
            # 真实通行属性与图纸候选连通分开输出（S2-06 复验 F02）
            step["via_traversable"] = c.traversable if c else None
            step["via_candidate_connected"] = bool(c.candidate_connected) if c else False
            step["via_traversable_confirmed"] = bool(c.traversable_confirmed) if c else False
            step["via_accessible"] = c.accessible if c else None
            step["via_verification"] = c.verification.value if c else None
            step["via_position"] = (
                {"x": c.position.x, "y": c.position.y}
                if c and c.position
                else None
            )
        steps.append(step)

    if not res.found:
        confidence = "none"
    elif unverified:
        confidence = "unverified"
    else:
        confidence = "verified"

    note: str | None = None
    if confidence == "unverified":
        note = (
            f"路径含 {unverified} 段未经人工核验的连接体，"
            "结果仅供开发验证，不得作为真实通行承诺"
        )
    if not doc.coordinate_system.has_scale:
        note = (
            (note + "；" if note else "")
            + "坐标系无比例尺，路径长度以跳数表示，不提供米制距离"
        )

    return {
        "found": res.found,
        "confidence": confidence,
        "start_id": start_id,
        "goal_id": goal_id,
        "hops": res.hops,
        "verified_hops": res.verified_hops,
        "unverified_hops": max(res.hops - res.verified_hops, 0),
        "space_ids": res.space_ids,
        "connector_ids": res.connector_ids,
        "steps": steps,
        "reason": res.reason,
        "unreachable_kind": res.unreachable_kind,
        "unreachable_label": (
            UNREACHABLE_LABELS.get(res.unreachable_kind, res.unreachable_kind)
            if res.unreachable_kind
            else None
        ),
        "edge_states": graph.edge_count_by_state(),
        "note": note,
        "require_accessible": require_accessible,
        "require_verified": require_verified,
    }


# ---------------------------------------------------------------------------
# 拓扑图导出（供前端二维↔拓扑联动）
# ---------------------------------------------------------------------------


def topology_payload(doc: MapDocument) -> dict[str, object]:
    """把拓扑图导出为前端可直接渲染的节点/边数据。

    节点带质心与面积（坐标单位），边带门洞位置——
    前端据此把拓扑节点与二维地图上的房间/门洞一一对应联动。
    """
    nodes: list[dict[str, object]] = []
    for s in doc.spaces:
        c = polygon_centroid(s.geometry.points)
        nodes.append(
            {
                "id": s.id,
                "name": s.name,
                "kind": s.kind.value,
                "floor_id": s.floor_id,
                "verification": s.verification.value,
                "centroid": {"x": c.x, "y": c.y},
                "area_units": round(polygon_area(s.geometry.points), 2),
                "degree": 0,
            }
        )
    degree: dict[str, int] = {}
    edges: list[dict[str, object]] = []
    for c in doc.connectors:
        degree[c.from_space_id] = degree.get(c.from_space_id, 0) + 1
        degree[c.to_space_id] = degree.get(c.to_space_id, 0) + 1
        edges.append(
            {
                "id": c.id,
                "kind": c.kind.value,
                "floor_id": c.floor_id,
                "from": c.from_space_id,
                "to": c.to_space_id,
                "position": (
                    {"x": c.position.x, "y": c.position.y} if c.position else None
                ),
                "traversable": c.traversable,
                "candidate_connected": c.candidate_connected,
                "traversable_confirmed": c.traversable_confirmed,
                "accessible": c.accessible,
                "verification": c.verification.value,
                "width_m": c.width_m,
                "note": c.provenance.note,
            }
        )
    for n in nodes:
        n["degree"] = degree.get(str(n["id"]), 0)

    # 孤立空间：没有任何连接体端点的空间。它们无法参与路径查询，
    # 必须显式提示人工核验，而不是让路径查询静默返回"不可达"。
    isolated = [
        {"id": s.id, "name": s.name, "floor_id": s.floor_id}
        for s in doc.spaces
        if degree.get(s.id, 0) == 0
    ]

    return {
        "nodes": nodes,
        "edges": edges,
        "isolated_spaces": isolated,
        "has_scale": doc.coordinate_system.has_scale,
        "adjacency": [
            {
                "floor_id": r.floor_id,
                "summary": r.summary(),
                "pairs": [
                    {
                        "from": p.from_id,
                        "to": p.to_id,
                        "shared_boundary": round(p.shared_boundary, 2),
                        "adjacent": p.adjacent,
                        "connector_ids": p.connector_ids,
                        "relation": p.relation,
                        "traversable": p.traversable,
                        "candidate_connected": p.candidate_connected,
                        "note": p.note,
                    }
                    for p in r.pairs
                    if p.relation != "separated"
                ],
            }
            for r in adjacency_report(doc)
        ],
    }
