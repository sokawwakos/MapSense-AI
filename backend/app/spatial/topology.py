"""空间拓扑网络：图构建、路径查询、一致性检查。

核心思想
--------
几何相邻 ≠ 可通行。两个房间共用一堵墙，不代表人能过去。
因此拓扑图**只**由 `Connector`（门/开口/楼梯/电梯/坡道）生成边。

边分两层语义（S2-06 复验 F02）：
  - **候选连通** `candidate`：图纸上有门洞/开口（`candidate_connected`），
    或已人工确认可通行。只支撑标识明确的模拟探索。
  - **真实通行** `traversable`：None = 未核验。只有人工核验写入 True 的边
    才允许对外表述为"可通行"；`traversable is None` 一律不得被读成可通行。
"""

from __future__ import annotations

import heapq
from dataclasses import dataclass, field

from .geometry import (
    ScaleUnknownError,
    euclidean_distance,
    geometry_centroid,
    shared_boundary_length,
)
from .model import (
    Connector,
    ConnectorKind,
    GeometryKind,
    MapDocument,
    Point,
    SpaceUnit,
    VerificationStatus,
)


@dataclass
class TopologyEdge:
    """拓扑图的一条边，对应一个连接体。

    两层语义必须分开（S2-04 审查报告 F02，S2-06 复验 F02 收紧）：
      - **候选连通** `candidate`：图纸上有门洞/开口（`candidate_connected`），
        或真实通行属性已人工核验为 True。只支撑标识明确的模拟探索。
      - **已核验通行** `verified`：`traversable` 为经人工核验的 True，
        才允许对外表述为"已核验可通行"。
    """

    connector_id: str
    from_space_id: str
    to_space_id: str
    kind: ConnectorKind
    candidate_connected: bool
    traversable: bool | None
    accessible: bool | None
    verification: VerificationStatus
    traversable_confirmed: bool = False
    weight: float = 1.0

    @property
    def candidate(self) -> bool:
        """候选连通：图纸上有门洞/开口，且没有被人工判定为不可通行。

        真实通行属性未知（`traversable is None`）同样算候选——这正是
        "标识明确的模拟探索"与"已核验通行"的分界（S2-06 复验 F02）。
        """
        if self.traversable is False:
            return False
        return self.candidate_connected or self.traversable is True

    @property
    def verified(self) -> bool:
        """已人工核验的可通行边（字段级核验也算，见 `Connector.traversable_confirmed`）。"""
        return self.traversable_confirmed

    @property
    def real_state(self) -> str:
        """真实通行属性的三态：confirmed / denied / unknown。

        与候选连通无关——图纸上有门不代表可通行（S2-06 复验 F02）。
        """
        if self.traversable_confirmed:
            return "confirmed"
        if self.traversable is False:
            return "denied"
        return "unknown"


@dataclass
class TopologyGraph:
    """空间拓扑图。节点为空间单元 id，边为连接体。"""

    nodes: dict[str, SpaceUnit] = field(default_factory=dict)
    edges: list[TopologyEdge] = field(default_factory=list)
    _adj: dict[str, list[tuple[str, TopologyEdge]]] = field(default_factory=dict)

    def add_node(self, space: SpaceUnit) -> None:
        self.nodes[space.id] = space
        self._adj.setdefault(space.id, [])

    def add_edge(self, edge: TopologyEdge) -> None:
        self.edges.append(edge)
        self._adj.setdefault(edge.from_space_id, []).append((edge.to_space_id, edge))
        self._adj.setdefault(edge.to_space_id, []).append((edge.from_space_id, edge))

    def neighbors(self, space_id: str, only_traversable: bool = True) -> list[str]:
        """邻接空间。`only_traversable=True` 时只返回**候选连通**的邻居。

        注意：候选连通只表示图纸上有门洞/开口，**不等于**真实可通行；
        需要严格核验口径请用 `verified_neighbors`。
        """
        out: list[str] = []
        for nid, e in self._adj.get(space_id, []):
            if only_traversable and not e.candidate:
                continue
            out.append(nid)
        return out

    def verified_neighbors(self, space_id: str) -> list[str]:
        """只返回已人工核验可通行的邻居（S2-04 审查报告 F02）。"""
        return [nid for nid, e in self._adj.get(space_id, []) if e.verified]

    def edge_count_by_state(self) -> dict[str, int]:
        """按语义统计边数：verified / candidate_only / unknown / impassable。"""
        counts = {"verified": 0, "candidate_only": 0, "unknown": 0, "impassable": 0}
        for e in self.edges:
            if e.verified:
                counts["verified"] += 1
            elif e.candidate:
                counts["candidate_only"] += 1
            elif e.traversable is False:
                counts["impassable"] += 1
            else:
                counts["unknown"] += 1
        return counts


def build_topology(doc: MapDocument) -> TopologyGraph:
    """由 MapDocument 构建拓扑图。"""
    g = TopologyGraph()
    for s in doc.spaces:
        g.add_node(s)
    for c in doc.connectors:
        g.add_edge(
            TopologyEdge(
                connector_id=c.id,
                from_space_id=c.from_space_id,
                to_space_id=c.to_space_id,
                kind=c.kind,
                candidate_connected=c.candidate_connected,
                traversable=c.traversable,
                accessible=c.accessible,
                verification=c.verification,
                traversable_confirmed=c.traversable_confirmed,
            )
        )
    return g


#: 不可达原因分类（S2-04 审查报告 F02：不得把三种情况混成一句"已验证拓扑不可达"）
#:   no_verified_path     候选图里有路，但按"已人工核验可通行"口径没有路
#:   no_candidate_path    候选连通图（图纸上有门洞/开口的边）里就找不到路
#:   confirmed_impassable 候选图无路，但登记连接体存在，且路径被明确不可通行的边阻断
#:   no_connector_link    两空间之间连登记连接体都不构成通路（结构分离）
#:   missing_node         起点或终点不存在
UNREACHABLE_LABELS: dict[str, str] = {
    "no_verified_path": "没有已核验路径",
    "no_candidate_path": "候选连通图中未找到路径",
    "confirmed_impassable": "存在明确不可通行的连接体阻断",
    "no_connector_link": "两空间之间没有任何登记连接体",
    "missing_node": "起点或终点不存在",
}


@dataclass
class PathResult:
    """路径查询结果。`found=False` 时 `reason` 说明为什么找不到。

    `unreachable_kind` 给出可判定的分类，`verified_hops` 给出路径中
    已人工核验的跳数（found=True 时才有意义）。
    """

    found: bool
    space_ids: list[str] = field(default_factory=list)
    connector_ids: list[str] = field(default_factory=list)
    hops: int = 0
    reason: str | None = None
    unreachable_kind: str | None = None
    verified_hops: int = 0


def _bfs(
    graph: TopologyGraph,
    start_id: str,
    goal_id: str,
    edge_ok,
) -> tuple[list[str], list[TopologyEdge]] | None:
    """最短跳数 BFS；返回 (空间序列, 边序列)，不可达返回 None。"""
    prev: dict[str, tuple[str, TopologyEdge]] = {}
    visited = {start_id}
    queue = [start_id]
    while queue:
        cur = queue.pop(0)
        for nid, e in graph._adj.get(cur, []):
            if nid in visited or not edge_ok(e):
                continue
            visited.add(nid)
            prev[nid] = (cur, e)
            if nid == goal_id:
                spaces = [goal_id]
                edges: list[TopologyEdge] = []
                node = goal_id
                while node != start_id:
                    parent, edge = prev[node]
                    edges.append(edge)
                    spaces.append(parent)
                    node = parent
                spaces.reverse()
                edges.reverse()
                return spaces, edges
            queue.append(nid)
    return None


def find_path(
    graph: TopologyGraph,
    start_id: str,
    goal_id: str,
    require_accessible: bool = False,
    require_verified: bool = False,
) -> PathResult:
    """在拓扑上做最短跳数路径查询（BFS）。

    默认口径是**候选连通图**：走 `candidate` 为真的边（图纸上有门洞/开口，
    或已人工确认可通行），真实通行属性未知的边同样可走，但会在
    `verified_hops` 中如实反映为"未核验"，调用方不得对外承诺可通行。

    - `require_accessible=True`：额外要求 `accessible is True`。
    - `require_verified=True`：只走已人工核验可通行的边（严格口径）。
    - 不可达时 `unreachable_kind` 区分"没有已核验路径 / 候选图未找到路径 /
      确认不可通行 / 无登记连接体"，绝不笼统声称"已验证拓扑不可达"。
    """
    if start_id not in graph.nodes:
        return PathResult(
            False, reason=f"起点空间 {start_id} 不存在", unreachable_kind="missing_node"
        )
    if goal_id not in graph.nodes:
        return PathResult(
            False, reason=f"终点空间 {goal_id} 不存在", unreachable_kind="missing_node"
        )
    if start_id == goal_id:
        return PathResult(True, space_ids=[start_id], hops=0, verified_hops=0)

    def candidate_ok(e: TopologyEdge) -> bool:
        if require_verified and not e.verified:
            return False
        if not e.candidate:
            return False
        if require_accessible and e.accessible is not True:
            return False
        return True

    hit = _bfs(graph, start_id, goal_id, candidate_ok)
    if hit is not None:
        spaces, edges = hit
        return PathResult(
            found=True,
            space_ids=spaces,
            connector_ids=[e.connector_id for e in edges],
            hops=len(edges),
            verified_hops=sum(1 for e in edges if e.verified),
        )

    # 不可达：分类原因，措辞必须与实际核验状态一致
    hint = "（要求无障碍通行条件）" if require_accessible else ""
    verified_hint = "（要求已人工核验可通行）" if require_verified else ""

    if require_verified:
        loose = _bfs(
            graph,
            start_id,
            goal_id,
            lambda e: e.candidate and (not require_accessible or e.accessible is True),
        )
        if loose is not None:
            return PathResult(
                False,
                reason=(
                    f"候选连通图中有 {len(loose[1])} 跳候选连接可走，但没有一条经人工核验可通行的连接体，"
                    f"按严格口径 {start_id} 到 {goal_id} 没有已核验路径{hint}"
                ),
                unreachable_kind="no_verified_path",
            )

    any_link = _bfs(graph, start_id, goal_id, lambda e: True)
    if any_link is None:
        return PathResult(
            False,
            reason=(
                f"{start_id} 与 {goal_id} 之间没有任何登记连接体（含通行条件未知与"
                f"明确不可通行的连接体），结构上不连通{hint}"
            ),
            unreachable_kind="no_connector_link",
        )
    if any(e.traversable is False for e in any_link[1]):
        return PathResult(
            False,
            reason=(
                f"{start_id} 到 {goal_id} 的登记连接体中存在明确标记为不可通行的边，"
                f"确认不可通行{hint}"
            ),
            unreachable_kind="confirmed_impassable",
        )
    return PathResult(
        False,
        reason=(
            f"候选连通图（图纸上有门洞/开口的连接体）中，{start_id} 到 {goal_id} 不可达"
            f"（未找到路径）；相关连接体真实通行条件为未知，不能视为可通行{hint}{verified_hint}"
        ),
        unreachable_kind="no_candidate_path",
    )


@dataclass
class Issue:
    """一条数据质量问题。severity: error 阻断使用，warning 需人工确认。"""

    code: str
    severity: str
    message: str
    refs: list[str] = field(default_factory=list)


def check_consistency(doc: MapDocument) -> list[Issue]:
    """检查空间几何与拓扑矛盾。返回问题列表（空 = 未发现问题）。

    检查项：
    1. 空间多边形自重叠（同层两个空间边界相交）
    2. 连接体两端在同一空间（自环）
    3. 连接体两端不在同一楼层（跨层必须用楼梯/电梯）
    4. 连接体 traversable=True 但没有人工核验记录（S2-06 复验 F02：
       推导引擎一律输出 None，因此 True 必须来自人工判定并留有核验记录）
    5. 设施 accessible=True 但 verification 未核验
    6. 空间几何退化（面积为 0）
    """
    issues: list[Issue] = []

    by_floor: dict[str, list[SpaceUnit]] = {}
    for s in doc.spaces:
        by_floor.setdefault(s.floor_id, []).append(s)

    for floor_id, spaces in by_floor.items():
        polys = [
            s for s in spaces if s.geometry.kind == GeometryKind.POLYGON
        ]
        for i in range(len(polys)):
            for j in range(i + 1, len(polys)):
                a, b = polys[i], polys[j]
                if shared_boundary_length(a.geometry.points, b.geometry.points) > 0:
                    continue  # 共墙是正常的
                from .geometry import polygons_intersect

                if polygons_intersect(a.geometry.points, b.geometry.points):
                    issues.append(
                        Issue(
                            code="SPACE_OVERLAP",
                            severity="error",
                            message=f"楼层 {floor_id} 的空间 {a.id} 与 {b.id} 边界相交（可能重叠）",
                            refs=[a.id, b.id],
                        )
                    )

    for s in doc.spaces:
        if s.geometry.kind == GeometryKind.POLYGON:
            from .geometry import polygon_area

            if polygon_area(s.geometry.points) <= 0:
                issues.append(
                    Issue(
                        code="DEGENERATE_GEOMETRY",
                        severity="error",
                        message=f"空间 {s.id} 多边形面积为 0",
                        refs=[s.id],
                    )
                )

    for c in doc.connectors:
        if c.from_space_id == c.to_space_id:
            issues.append(
                Issue(
                    code="CONNECTOR_SELF_LOOP",
                    severity="error",
                    message=f"连接体 {c.id} 两端是同一空间 {c.from_space_id}",
                    refs=[c.id],
                )
            )
        a = doc.space_by_id(c.from_space_id)
        b = doc.space_by_id(c.to_space_id)
        if a and b and a.floor_id != b.floor_id:
            if c.kind not in (ConnectorKind.STAIR, ConnectorKind.ELEVATOR, ConnectorKind.RAMP):
                issues.append(
                    Issue(
                        code="CROSS_FLOOR_CONNECTOR",
                        severity="error",
                        message=(
                            f"连接体 {c.id} 跨楼层（{a.floor_id}→{b.floor_id}）"
                            f"但类型为 {c.kind.value}，跨层必须为楼梯/电梯/坡道"
                        ),
                        refs=[c.id],
                    )
                )
        if c.traversable is True and not c.traversable_confirmed:
            issues.append(
                Issue(
                    code="UNVERIFIED_TRAVERSABLE",
                    severity="warning",
                    message=(
                        f"连接体 {c.id} 的真实通行属性被写成 True，但没有人工核验记录"
                        f"（核验状态 {c.verification.value}，已核验字段 "
                        f"{c.verified_fields or '无'}），路径查询结果不可对外承诺"
                    ),
                    refs=[c.id],
                )
            )

    for f in doc.facilities:
        if f.accessible is True and f.verification != VerificationStatus.VERIFIED:
            issues.append(
                Issue(
                    code="UNVERIFIED_ACCESSIBLE",
                    severity="warning",
                    message=(
                        f"设施 {f.id} 标记为无障碍可用，但核验状态为 "
                        f"{f.verification.value}"
                    ),
                    refs=[f.id],
                )
            )

    return issues


@dataclass
class SpatialRelation:
    """两个空间单元之间的确定性关系描述。"""

    from_id: str
    to_id: str
    straight_distance: float | None
    straight_distance_m: float | None
    bearing: float | None
    compass: str | None
    adjacent: bool
    shared_boundary: float
    connected: bool
    path_hops: int | None
    note: str | None = None
    direction_reference: str = "map_up"


def describe_relation(
    doc: MapDocument, from_id: str, to_id: str
) -> SpatialRelation:
    """计算两个空间的关系：直线距离、方位、是否相邻、是否连通。

    明确区分三种"距离"：
    - straight_distance：坐标单位直线距离（永远可算）
    - straight_distance_m：米制直线距离（无比例尺时为 None）
    - path_hops：网络路径跳数（不可达时为 None）
    """
    a = doc.space_by_id(from_id)
    b = doc.space_by_id(to_id)
    if a is None or b is None:
        raise ValueError(f"空间不存在：{from_id if a is None else to_id}")

    ca = geometry_centroid(a.geometry)
    cb = geometry_centroid(b.geometry)
    straight = euclidean_distance(ca, cb)

    straight_m: float | None = None
    note: str | None = None
    if doc.coordinate_system.has_scale:
        assert doc.coordinate_system.meters_per_unit is not None
        straight_m = straight * doc.coordinate_system.meters_per_unit
    else:
        note = "坐标系未声明比例尺，米制距离不可用"

    from .geometry import bearing_degrees, bearing_label

    bearing = bearing_degrees(ca, cb, doc.coordinate_system)
    compass, direction_reference = bearing_label(bearing, doc.coordinate_system)
    if direction_reference != "true_north":
        note = (
            (note + "；" if note else "")
            + "地图未对齐地理北向，方位为图纸相对方位，不是地理罗盘方向"
        )

    shared = 0.0
    if (
        a.geometry.kind == GeometryKind.POLYGON
        and b.geometry.kind == GeometryKind.POLYGON
        and a.floor_id == b.floor_id
    ):
        shared = shared_boundary_length(a.geometry.points, b.geometry.points)

    graph = build_topology(doc)
    path = find_path(graph, from_id, to_id)

    return SpatialRelation(
        from_id=from_id,
        to_id=to_id,
        straight_distance=straight,
        straight_distance_m=straight_m,
        bearing=bearing,
        compass=compass,
        adjacent=shared > 0,
        shared_boundary=shared,
        connected=path.found,
        path_hops=path.hops if path.found else None,
        note=note,
        direction_reference=direction_reference,
    )
