"""触觉凸台的共面重叠消除与网格有效性检查（F07 修复）。

问题背景
--------
旧实现把底板、空间轮廓线、墙体、门点、盲文点各自当成**独立棱柱**写进同一个
STL。这些棱柱两两之间存在共面重合：

1. 所有凸台都从底板顶面 ``z = base_t`` 起算，底面与底板顶面整片重合；
2. 折线被切成多段小棱柱，段与段按线宽半长互相搭接，顶/底面成对重复；
3. 相邻空间共用同一条墙线，同一段墙在同一高度被挤出两次；
4. 圆点落在底板顶面上，底面与底板顶面共面。

结果就是评审报告的 ``edge_incidence = {2: 23304, 4: 147}``：147 条无向边被 4 个
三角形共用（非二流形边），切片器无法把它当成单一可打印实体。

修复策略
--------
不再"堆棱柱"，而是构造**单一阶梯高度场实体**（stepped height-field solid）。
设各 footprint 的顶面高度升序为 ``h_1 < ... < h_n``，高度 z 处的横截面是
``V(z) = union(top >= z 的 footprint)``，于是只需三类面：

* 底盖：``V_1``（全部 footprint 的并集）在 ``z0``，法向 -z；
* 侧壁：第 i 层带 ``(h_{i-1}, h_i)`` 的横截面恒为 ``V_i``，用 ``V_i`` 的外环/洞环挤出；
* 朝上台阶面：``V_i - V_{i+1}`` 在 ``h_i``（最高层顶盖 = ``V_n``）。

同一高度的共面重叠在 :func:`shapely.ops.unary_union` 中被合并掉；内部面一条都不
输出，因此每条无向边恰好被 2 个三角形共用。为保证顶盖与侧壁**共用同一批顶点**
（否则出现 T 形接缝 → 单边），每层环会被相邻层环的顶点切分（``_refine``）。

高度层次（信息量）保持不变：底板 < 空间轮廓线 < 墙体 < 门点 < 盲文点。

诚实性约束
----------
本模块只判定**拓扑/几何自洽性**（坐标有限、无退化三角形、二流形边、孤立顶点、
连通分量）。它**不**做自交检测、**不**做切片器验证，因此任何函数都不给出
"可打印""水密"结论；非二流形边数量必须如实上报，未检测项一律记 ``unknown``。
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from shapely.geometry import LineString, Point, Polygon
from shapely.geometry.polygon import orient
from shapely.ops import unary_union

__all__ = [
    "Footprint",
    "HeightField",
    "disc_footprint",
    "line_footprint",
    "merge_coplanar",
    "mesh_stats",
]

#: 顶点坐标量化位数（mm）。1e-6 mm 远小于 FDM 精度，只用于让顶盖与侧壁共用顶点索引。
COORD_DECIMALS = 6

#: 圆点离散化边数
DISC_SEGMENTS = 12

#: 面积/叉积小于该值的三角形视为退化（零面积）
DEGENERATE_EPS = 1e-9

#: 判断"顶点落在另一层某条边上"的容差（mm）
SNAP_TOL = 1e-7


# ---------------------------------------------------------------------------
# footprint 构造
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Footprint:
    """一个待挤出的平面轮廓及其**顶面高度**（mm，制版尺寸）。

    ``kind`` 仅用于统计与调试，方便回答"某类凸台是否因合并而消失"。
    """

    geom: Polygon
    top: float
    kind: str = ""

    def __post_init__(self) -> None:
        if self.geom is None or self.geom.is_empty:
            raise ValueError(f"footprint({self.kind}) 轮廓为空")
        if not math.isfinite(self.top):
            raise ValueError(f"footprint({self.kind}) 顶面高度非有限值")


def line_footprint(
    points: Sequence[Sequence[float]],
    width_mm: float,
    *,
    min_width_mm: float = 0.05,
) -> Polygon | None:
    """把点列（开放折线或闭合环）缓冲成宽度 ``width_mm`` 的凸线 footprint。

    * 首尾重合的点列视为闭合环 → 缓冲成**闭合凸线带**（中间留空，这样"空间
      轮廓线"仍是可触摸的空间边界，而不是将房间填实的实心块）；
    * 开放折线按折线缓冲，端点平头（flat）、拐角直角（mitre），避免圆角互相吞并；
    * 退化输入（点数不足、零宽度）返回 ``None``，由调用方如实计数，不静默丢弃。
    """
    pts = [(float(p[0]), float(p[1])) for p in points if p is not None and len(p) >= 2]
    if len(pts) < 2:
        return None
    hw = max(float(width_mm), min_width_mm) / 2.0
    if not math.isfinite(hw) or hw <= 0:
        return None
    closed = len(pts) >= 4 and _dist(pts[0], pts[-1]) <= 1e-9
    ring = _dedupe_ring(pts[:-1] if closed else pts)
    if len(ring) < 2:
        return None

    if closed:
        if len(ring) < 3:
            return None
        poly = Polygon(ring)
        if not poly.is_valid:
            fixed = poly.buffer(0)
            polys = _as_polygons(fixed)
            if not polys:
                return None
            poly = max(polys, key=lambda p: p.area)
        outer = poly.buffer(hw, cap_style=2, join_style=2)
        inner = poly.buffer(-hw, join_style=2)
        band = outer.difference(inner) if (inner is not None and not inner.is_empty) else outer
    else:
        band = LineString(ring).buffer(hw, cap_style=2, join_style=2)

    if band is None or band.is_empty:
        return None
    polys = [p for p in _as_polygons(band) if p.area > DEGENERATE_EPS]
    if not polys:
        return None
    return max(polys, key=lambda p: p.area)


def disc_footprint(
    cx: float,
    cy: float,
    radius_mm: float,
    *,
    segments: int = DISC_SEGMENTS,
) -> Polygon | None:
    """圆点 footprint（正多边形近似，顶点确定、可完全复现）。"""
    try:
        x, y, r = float(cx), float(cy), float(radius_mm)
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(x) and math.isfinite(y)) or not math.isfinite(r) or r <= 0:
        return None
    n = max(6, int(segments))
    coords = [
        (x + r * math.cos(2 * math.pi * k / n), y + r * math.sin(2 * math.pi * k / n))
        for k in range(n)
    ]
    poly = Polygon(coords)
    return poly if (poly.is_valid and poly.area > DEGENERATE_EPS) else None


# ---------------------------------------------------------------------------
# 阶梯高度场实体
# ---------------------------------------------------------------------------


@dataclass
class HeightField:
    """若干 footprint 叠加成的单一阶梯实体；``top`` 即该凸台的触觉高度。

    ``envelope`` 是底板轮廓。给出后所有 footprint 会被裁剪到 envelope 之内，
    从而结构性保证嵌套关系 ``V_0 ⊇ V_1 ⊇ ...``。缺少该保证时，高出底板的凸台
    会在台阶面上留下越界开边（非二流形），这是 S2-04 审查报告 F07 的残余根因。
    """

    footprints: list[Footprint] = field(default_factory=list)
    z0: float = 0.0
    envelope: Any = None
    skipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    clipped: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def set_envelope(self, geom: Any) -> None:
        """设定底板轮廓，并把已加入的 footprint 全部裁剪进去。"""
        self.envelope = geom
        kept: list[Footprint] = []
        for f in self.footprints:
            cut = self._clip(f.geom, f.kind)
            if cut is None:
                continue
            f.geom = cut
            kept.append(f)
        self.footprints = kept

    def _clip(self, geom: Any, kind: str) -> Any:
        """把 geom 裁到 envelope 内；返回 None 表示完全落在 envelope 之外。"""
        if self.envelope is None or self.envelope.is_empty:
            return geom
        try:
            cut = self.envelope.intersection(geom)
        except Exception:
            return geom
        if cut.is_empty or not _as_polygons(cut):
            self.clipped[kind] += 1
            return None
        if abs(cut.area - geom.area) > max(geom.area * 1e-9, 1e-12):
            self.clipped[kind] += 1
        return cut

    def add(self, geom: Any, top: float, kind: str) -> bool:
        """加入一个 footprint；空/无效轮廓计入 ``skipped`` 并返回 ``False``。"""
        if geom is None or geom.is_empty:
            self.skipped[kind] += 1
            return False
        try:
            tf = float(top)
        except (TypeError, ValueError):
            self.skipped[kind] += 1
            return False
        # 顶面不高于底面 → 没有可触摸高度，如实计数而不是静默丢弃
        if not math.isfinite(tf) or tf <= self.z0:
            self.skipped[kind] += 1
            return False
        geom = self._clip(geom, kind)
        if geom is None:
            self.skipped[kind] += 1
            return False
        polys = [p for p in _as_polygons(geom) if p.area > DEGENERATE_EPS]
        if not polys:
            self.skipped[kind] += 1
            return False
        for p in polys:
            self.footprints.append(Footprint(geom=p, top=tf, kind=kind))
        return True

    def add_layer(self, geoms: Iterable[Any], top: float, kind: str) -> int:
        """加入同一高度的一批轮廓（同层共面重叠由并集消除）。返回成功数量。"""
        return sum(1 for g in geoms if self.add(g, top, kind))

    def counts(self) -> dict[str, int]:
        """各 ``kind`` 的有效 footprint 数；``<kind>_skipped`` 是被丢弃的数量。"""
        out: dict[str, int] = defaultdict(int)
        for f in self.footprints:
            out[f.kind] += 1
        for k, v in self.skipped.items():
            out[f"{k}_skipped"] += v
        for k, v in self.clipped.items():
            out[f"{k}_clipped"] += v
        return dict(sorted(out.items()))

    @property
    def top_height(self) -> float:
        return max((f.top for f in self.footprints), default=self.z0)

    def layers(self) -> list[dict[str, Any]]:
        """按顶面高度升序返回各层横截面 ``V_i = union(top >= h_i 的 footprint)``。

        嵌套关系 ``V_0 ⊇ V_1 ⊇ ... ⊇ V_n`` 由 envelope 裁剪与定义共同保证。
        每层环会被相邻层环的顶点**以及相邻层边界的交点**切分（:func:`_refine`），
        使顶盖三角化与侧壁使用完全相同的顶点集。

        交点不可省略：台阶面是 ``V_i - V_{i+1}``，其边界由两层的边界弧段拼成，
        交界处会产生一个既不属于 ``V_i`` 顶点、也不属于 ``V_{i+1}`` 顶点的新顶点。
        若侧壁环不在该点切分，顶盖把一条边拆成两段而侧壁仍是一条整边 →
        出现 T 形接缝与开边（S2-04 审查报告 F07 的残余根因）。
        """
        by_top: dict[float, list[Polygon]] = defaultdict(list)
        for f in self.footprints:
            by_top[round(f.top, 9)].append(f.geom)
        tops = sorted(by_top)
        raw: list[dict[str, Any]] = []
        for i, top in enumerate(tops):
            higher = [g for t in tops[i:] for g in by_top[t]]
            raw.append({"top": top, "section": unary_union(higher)})
        layers: list[dict[str, Any]] = []
        for i, item in enumerate(raw):
            points: list[tuple[float, float]] = []
            for j in (i - 1, i + 1):
                if not (0 <= j < len(raw)):
                    continue
                # 相邻层截面顶点
                for poly in _as_polygons(raw[j]["section"]):
                    for ring in _rings(poly):
                        points.extend(ring)
                # 相邻层边界交点
                points.extend(_boundary_crossings(item["section"], raw[j]["section"]))
            layers.append({"top": item["top"], "section": _refine(item["section"], points)})
        return layers

    def to_mesh(self) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
        """生成单一阶梯实体的顶点表与三角形表（法向朝外，右手定则）。"""
        layers = self.layers()
        if not layers:
            return [], []

        verts: list[tuple[float, float, float]] = []
        tris: list[tuple[int, int, int]] = []
        vidx: dict[tuple[float, float, float], int] = {}

        def vid(x: float, y: float, z: float) -> int:
            key = (
                round(float(x), COORD_DECIMALS),
                round(float(y), COORD_DECIMALS),
                round(float(z), COORD_DECIMALS),
            )
            got = vidx.get(key)
            if got is None:
                got = len(verts)
                vidx[key] = got
                verts.append((float(x), float(y), float(z)))
            return got

        def cap(geom: Any, z: float, *, up: bool) -> None:
            for poly in _as_polygons(geom):
                for tri in _triangles(poly):
                    pts = _dedupe_ring(tri.exterior.coords)
                    if len(pts) != 3:
                        continue
                    a, b, c = (vid(*p, z) for p in pts)
                    # 三角形自身绕向决定法向符号，按需翻转
                    ccw = _signed_area(pts) > 0
                    tris.append((a, b, c) if ccw == up else (a, c, b))

        def wall(ring: Sequence[tuple[float, float]], z_lo: float, z_hi: float) -> None:
            if z_hi - z_lo <= 0 or len(ring) < 3:
                return
            n = len(ring)
            for k in range(n):
                x0, y0 = ring[k]
                x1, y1 = ring[(k + 1) % n]
                if _dist((x0, y0), (x1, y1)) <= 0:
                    continue
                a = vid(x0, y0, z_lo)
                b = vid(x1, y1, z_lo)
                c = vid(x1, y1, z_hi)
                d = vid(x0, y0, z_hi)
                tris.append((a, b, c))
                tris.append((a, c, d))

        for i, layer in enumerate(layers):
            section = layer["section"]
            z_lo = self.z0 if i == 0 else layers[i - 1]["top"]
            z_hi = layer["top"]
            for poly in _as_polygons(section):
                # wall() 依赖外环逆时针（法向朝外）。unary_union 不保证绕向，
                # 必须在此显式定向，否则侧壁法向随机翻转 → 绕向不一致。
                for ring in _rings(_orient(poly)):
                    wall(ring, z_lo, z_hi)
            if i + 1 < len(layers):
                face = _difference(section, layers[i + 1]["section"])
            else:
                face = section
            cap(face, z_hi, up=True)

        # 底盖：最底层横截面在 z0，法向 -z
        cap(layers[0]["section"], self.z0, up=False)

        clean = [t for t in tris if not _degenerate(verts[t[0]], verts[t[1]], verts[t[2]])]
        return verts, clean


# ---------------------------------------------------------------------------
# 网格有效性检查
# ---------------------------------------------------------------------------


def mesh_stats(
    verts: Sequence[tuple[float, float, float]],
    tris: Sequence[tuple[int, int, int]],
) -> dict[str, Any]:
    """网格自洽性检查，只报告**可证明**的指标。

    包含：顶点/三角形数、坐标有限性、退化三角形数、无向边共用次数直方图、
    二流形边数、非二流形边数、孤立顶点数、连通分量数。

    自交检测与切片器验证**未实现**，相应字段固定为 ``unknown`` / ``False``；
    ``printable`` 与 ``watertight`` 同样保持 ``unknown`` —— 不得由"导出/下载成功"
    推断"可打印实体"。
    """
    n_v = len(verts)
    all_finite = all(math.isfinite(x) and math.isfinite(y) and math.isfinite(z) for (x, y, z) in verts)

    parent = list(range(n_v))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    degenerate = 0
    incidence: Counter[tuple[int, int]] = Counter()
    directed: Counter[tuple[int, int]] = Counter()
    used: set[int] = set()
    for p, q, r in tris:
        if not (0 <= p < n_v and 0 <= q < n_v and 0 <= r < n_v):
            raise IndexError("三角形引用了越界顶点索引")
        if _degenerate(verts[p], verts[q], verts[r]):
            degenerate += 1
        for a, b in ((p, q), (q, r), (r, p)):
            incidence[(a, b) if a < b else (b, a)] += 1
            directed[(a, b)] += 1
        used.update((p, q, r))
        union(p, q)
        union(p, r)

    hist = Counter(int(v) for v in incidence.values())
    open_edges = int(hist.get(1, 0))
    over_shared = int(sum(c for k, c in hist.items() if k >= 3))
    # 绕向一致性：恰好被 2 个面片共用的无向边，两条三角形的有向使用必须相反。
    # 开边（1 个面片）与多边共用边（≥3）不参与该判定。
    reversed_pairs = 0
    manifold_pairs = 0
    for (a, b), cnt in incidence.items():
        if cnt != 2:
            continue
        manifold_pairs += 1
        if directed.get((a, b), 0) == 1 and directed.get((b, a), 0) == 1:
            reversed_pairs += 1
    winding_consistent = bool(manifold_pairs and reversed_pairs == manifold_pairs)
    return {
        "vertex_count": int(n_v),
        "triangle_count": int(len(tris)),
        "all_finite": bool(all_finite),
        "degenerate_triangles": int(degenerate),
        "edge_count": int(len(incidence)),
        "edge_incidence": {str(k): int(v) for k, v in sorted(hist.items())},
        "two_manifold_edges": int(hist.get(2, 0)),
        "non_manifold_edges": int(open_edges + over_shared),
        # F07：开边（只被 1 个面片使用 → 表面有洞）与多边共用（≥3 → 非流形）
        # 是两类不同缺陷，必须分开上报，不能只报一个总数。
        "open_edges": open_edges,
        "over_shared_edges": over_shared,
        "winding_consistent": winding_consistent,
        "winding_checked_edges": int(manifold_pairs),
        "isolated_vertices": int(n_v - len(used)),
        "connected_components": int(len({find(i) for i in used}) if used else 0),
        "self_intersection_checked": False,
        "self_intersection": "unknown",
        "slicer_verified": False,
        "printable": "unknown",
        # 封闭性可由开边数直接证明：开边为 0 且绕向一致才算封闭。
        "watertight": (
            "yes" if (open_edges == 0 and winding_consistent) else
            ("no" if open_edges > 0 else "unknown")
        ),
    }


#: 判定 STL 可作为有效实体模型交付的硬性条件（不含切片器/自交等未实现检查）
VALIDITY_RULES: tuple[str, ...] = (
    "all_finite",
    "degenerate_triangles==0",
    "open_edges==0",
    "over_shared_edges==0",
    "winding_consistent",
    "isolated_vertices==0",
    "connected_components==1",
)


def mesh_validity(stats: dict[str, Any]) -> tuple[bool, list[str]]:
    """由 :func:`mesh_stats` 推导模型是否可作为有效实体交付，并列出未达标项。

    只覆盖可证明的几何条件。自交与切片器验证未实现，因此 ``mesh_valid`` 为真
    **不等于**可打印或可触读——那两个字段仍是 ``unknown``，必须另行验证。
    """
    blockers: list[str] = []
    if not stats.get("all_finite"):
        blockers.append("存在非有限坐标顶点")
    if stats.get("degenerate_triangles", 0):
        blockers.append(f"退化三角形 {stats['degenerate_triangles']} 个")
    if stats.get("open_edges", 0):
        blockers.append(f"开边 {stats['open_edges']} 条（表面不封闭）")
    if stats.get("over_shared_edges", 0):
        blockers.append(f"多边共用边 {stats['over_shared_edges']} 条（非二流形）")
    if not stats.get("winding_consistent"):
        blockers.append("面片绕向不一致")
    if stats.get("isolated_vertices", 0):
        blockers.append(f"孤立顶点 {stats['isolated_vertices']} 个")
    if stats.get("connected_components") != 1:
        blockers.append(f"连通分量 {stats.get('connected_components')} 个（应为 1）")
    return (not blockers), blockers


def merge_coplanar(footprints: Sequence[Footprint]) -> list[Footprint]:
    """把**同一顶面高度**上重叠/接触的 footprint 合并成尽量少的多边形。

    F07 的核心修复：共面重叠多边形在挤出前先做布尔并集，挤出后不再产生重合表面。
    不同高度的 footprint **不**合并 —— 高度层次是触觉信息的一部分。
    """
    by_top: dict[float, list[Footprint]] = defaultdict(list)
    for f in footprints:
        by_top[round(f.top, 9)].append(f)
    out: list[Footprint] = []
    for top, group in sorted(by_top.items()):
        merged = unary_union([f.geom for f in group])
        kinds = sorted({f.kind for f in group})
        kind = kinds[0] if len(kinds) == 1 else "merged"
        for poly in _as_polygons(merged):
            if poly.area > DEGENERATE_EPS:
                out.append(Footprint(geom=poly, top=top, kind=kind))
    return out


# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _signed_area(pts: Sequence[tuple[float, float]]) -> float:
    s = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        s += x0 * y1 - x1 * y0
    return s / 2.0


def _as_polygons(geom: Any) -> list[Polygon]:
    if geom is None:
        return []
    if isinstance(geom, Polygon):
        return [geom] if not geom.is_empty else []
    out: list[Polygon] = []
    for g in getattr(geom, "geoms", []):
        out.extend(_as_polygons(g))
    return out


def _difference(a: Any, b: Any) -> Any:
    try:
        return a.difference(b)
    except Exception:
        # GEOS 偶发拓扑异常时的保守回退：保留本层截面（宁可多一面也不丢触觉信息）
        return a


def _dedupe_ring(coords: Iterable[Sequence[float]]) -> list[tuple[float, float]]:
    pts = [(float(c[0]), float(c[1])) for c in coords]
    out: list[tuple[float, float]] = []
    for p in pts:
        if not out or _dist(out[-1], p) > 0:
            out.append(p)
    while len(out) > 2 and _dist(out[0], out[-1]) <= 0:
        out.pop()
    return out


def _degenerate(
    a: tuple[float, float, float],
    b: tuple[float, float, float],
    c: tuple[float, float, float],
) -> bool:
    ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
    vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
    nx = uy * vz - uz * vy
    ny = uz * vx - ux * vz
    nz = ux * vy - uy * vx
    return (nx * nx + ny * ny + nz * nz) <= DEGENERATE_EPS * DEGENERATE_EPS


def _orient(poly: Polygon) -> Polygon:
    """外环逆时针、洞顺时针（保证侧壁法向朝外、朝上面法向朝 +z）。"""
    try:
        return orient(poly, sign=1.0)
    except Exception:
        return poly


def _rings(poly: Polygon) -> list[list[tuple[float, float]]]:
    out = [_dedupe_ring(poly.exterior.coords)]
    out.extend(_dedupe_ring(h.coords) for h in poly.interiors)
    return [r for r in out if len(r) >= 3]


def _boundary_crossings(a: Any, b: Any) -> list[tuple[float, float]]:
    """两个几何体边界的全部交点（含相切点），供 :func:`_refine` 切分环。"""
    if a is None or b is None or a.is_empty or b.is_empty:
        return []
    try:
        inter = a.boundary.intersection(b.boundary)
    except Exception:
        return []
    if inter.is_empty:
        return []
    out: list[tuple[float, float]] = []
    if inter.geom_type == "Point":
        out.append((inter.x, inter.y))
    else:
        for g in getattr(inter, "geoms", []):
            if g.geom_type == "Point":
                out.append((g.x, g.y))
            elif g.geom_type == "LineString":
                out.extend((float(p[0]), float(p[1])) for p in g.coords)
    return out


def _refine(geom: Any, points: Sequence[tuple[float, float]]) -> Any:
    """用相邻层环上的顶点与边界交点切分本层环的边，消除顶盖/侧壁间的 T 形接缝。

    相邻两层横截面是嵌套关系，但会出现"一个顶点正好落在另一层某条边中间"，
    以及"两层边界相交产生双方都没有的新顶点"两种贴合情形。若不切分，顶盖里的
    那条边只被 1 个三角形使用、侧壁的对应边也只被 1 个三角形使用 → 开边。
    """
    polys = _as_polygons(geom)
    if not polys:
        return geom
    if not points:
        return unary_union([_orient(p) for p in polys])
    out: list[Polygon] = []
    for poly in polys:
        rings = _rings(poly)
        if not rings:
            continue
        new_rings: list[list[tuple[float, float]]] = []
        changed = False
        for ring in rings:
            refined, did = _split_ring(ring, points)
            new_rings.append(refined)
            changed = changed or did
        if not changed:
            out.append(_orient(poly))
            continue
        try:
            rebuilt = Polygon(new_rings[0], new_rings[1:])
        except Exception:
            rebuilt = None
        out.append(_orient(rebuilt) if (rebuilt is not None and rebuilt.is_valid) else _orient(poly))
    return unary_union(out) if out else geom


def _split_ring(
    ring: Sequence[tuple[float, float]],
    points: Sequence[tuple[float, float]],
) -> tuple[list[tuple[float, float]], bool]:
    """把严格落在 ring 某条边内部的点插入该边（按沿边方向排序）。"""
    n = len(ring)
    if n < 3 or not points:
        return list(ring), False
    grid, cell = _edge_grid(ring)
    inserts: list[list[tuple[tuple[float, float], tuple[float, float]]]] = [[] for _ in range(n)]
    seen: set[tuple[tuple[float, float], tuple[float, float]]] = set()
    hit = False
    for px, py in points:
        key = (round(px, COORD_DECIMALS), round(py, COORD_DECIMALS))
        k = _nearest_edge(ring, grid, cell, px, py)
        if k < 0:
            continue
        ident = (key, (round(ring[k][0], COORD_DECIMALS), round(ring[k][1], COORD_DECIMALS)))
        if ident in seen:
            continue
        seen.add(ident)
        inserts[k].append((key, (px, py)))
        hit = True
    if not hit:
        return list(ring), False
    out: list[tuple[float, float]] = []
    for k in range(n):
        out.append(ring[k])
        nxt = ring[(k + 1) % n]
        for _, p in sorted(inserts[k], key=lambda item: _along(ring[k], nxt, item[1])):
            out.append(p)
    return out, True


def _edge_grid(ring: Sequence[tuple[float, float]]) -> tuple[dict[tuple[int, int], list[int]], float]:
    """把 ring 的边按包围盒装入均匀网格，供 :func:`_nearest_edge` 做候选筛选。"""
    n = len(ring)
    extent = 0.0
    for k in range(n):
        x0, y0 = ring[k]
        x1, y1 = ring[(k + 1) % n]
        extent = max(extent, abs(x1 - x0), abs(y1 - y0))
    cell = max(extent, 1e-3)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    for k in range(n):
        x0, y0 = ring[k]
        x1, y1 = ring[(k + 1) % n]
        for cx in range(int(math.floor(min(x0, x1) / cell)), int(math.floor(max(x0, x1) / cell)) + 1):
            for cy in range(int(math.floor(min(y0, y1) / cell)), int(math.floor(max(y0, y1) / cell)) + 1):
                grid[(cx, cy)].append(k)
    return grid, cell


def _nearest_edge(
    ring: Sequence[tuple[float, float]],
    grid: dict[tuple[int, int], list[int]],
    cell: float,
    px: float,
    py: float,
) -> int:
    """返回点 (px,py) 严格落在其内部的边下标；落在顶点上或不在任何边上时返回 -1。"""
    n = len(ring)
    cx, cy = int(math.floor(px / cell)), int(math.floor(py / cell))
    candidates: set[int] = set()
    for dx in (-1, 0, 1):
        for dy in (-1, 0, 1):
            candidates.update(grid.get((cx + dx, cy + dy), ()))
    best_k, best_d = -1, SNAP_TOL + 1.0
    for k in candidates:
        x0, y0 = ring[k]
        x1, y1 = ring[(k + 1) % n]
        ex, ey = x1 - x0, y1 - y0
        seg2 = ex * ex + ey * ey
        if seg2 <= 0:
            continue
        d = abs(ex * (py - y0) - ey * (px - x0)) / math.sqrt(seg2)
        if d > SNAP_TOL:
            continue
        t = ((px - x0) * ex + (py - y0) * ey) / seg2
        if t <= SNAP_TOL / math.sqrt(seg2) or t >= 1 - SNAP_TOL / math.sqrt(seg2):
            continue  # 与端点重合，不算切分
        if d < best_d:
            best_k, best_d = k, d
    return best_k


def _along(a: tuple[float, float], b: tuple[float, float], p: tuple[float, float]) -> float:
    ex, ey = b[0] - a[0], b[1] - a[1]
    seg2 = ex * ex + ey * ey
    return ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / seg2 if seg2 > 0 else 0.0


def _triangles(poly: Polygon) -> list[Polygon]:
    """多边形（含洞）→ 三角形。优先 GEOS 约束三角剖分；不合格时退回耳切。

    合格的判据是三条同时成立（:func:`_triangulation_ok`）。任一条不满足就整体
    弃用 GEOS 结果改用耳切 —— 顶盖少一块三角就会留下开边（非二流形），宁可慢
    也不能给出破面。
    """
    # 布尔运算（difference/union）输出的绕向不做保证，而耳切与凸凹判定都假设
    # 外环逆时针；绕向反了会导致所有耳都被判成凹角、一片都切不出来。
    poly = _orient(poly)
    tris: list[Polygon] = []
    try:
        from shapely import constrained_delaunay_triangles

        for t in constrained_delaunay_triangles(poly).geoms:
            if isinstance(t, Polygon) and t.area > DEGENERATE_EPS:
                tris.append(t)
    except Exception:
        tris = []
    if _triangulation_ok(tris, poly):
        return tris
    return _ear_clip(poly)


def _triangulation_ok(tris: Sequence[Polygon], poly: Polygon) -> bool:
    """三角剖分必须：顶点全在环上、每片落在面内、面积完整覆盖本面。

    只校验顶点是不够的：GEOS 的 ``triangulate`` 在 ``edges=False`` 下不遵守环
    约束，会产出跨越洞口的三角形，顶点合法但面片跑到洞里面去，结果整个洞周边
    的顶盖大面积丢失 → 大量开边。面积和包含性两项检查能把这类结果整体拦下。
    """
    if not tris:
        return False
    allowed = {
        (round(x, COORD_DECIMALS), round(y, COORD_DECIMALS)) for ring in _rings(poly) for (x, y) in ring
    }
    total = 0.0
    for t in tris:
        pts = _dedupe_ring(t.exterior.coords)
        if len(pts) != 3:
            return False
        for x, y in pts:
            if (round(x, COORD_DECIMALS), round(y, COORD_DECIMALS)) not in allowed:
                return False
        cx = sum(p[0] for p in pts) / 3.0
        cy = sum(p[1] for p in pts) / 3.0
        if not poly.contains(Point(cx, cy)):
            return False
        total += t.area
    return abs(total - poly.area) <= max(1e-6, 1e-9 * poly.area)


def _ear_clip(poly: Polygon) -> list[Polygon]:
    """确定性耳切三角剖分（洞先桥接成简单多边形）。GEOS 三角剖分不可用时的后备。"""
    ring = _bridge(poly)
    if len(ring) < 3:
        return []
    idx = list(range(len(ring)))
    tris: list[Polygon] = []
    guard = 0
    limit = 10 * len(ring) + 100
    while len(idx) > 3 and guard < limit:
        guard += 1
        ear = -1
        for i in range(len(idx)):
            a, b, c = idx[i - 1], idx[i], idx[(i + 1) % len(idx)]
            pa, pb, pc = ring[a], ring[b], ring[c]
            if _signed_area([pa, pb, pc]) <= DEGENERATE_EPS:
                continue
            if any(_point_strictly_in_tri(ring[j], pa, pb, pc) for j in idx if j not in (a, b, c)):
                continue
            ear = i
            break
        if ear < 0:
            break
        a, b, c = idx[ear - 1], idx[ear], idx[(ear + 1) % len(idx)]
        tris.append(Polygon([ring[a], ring[b], ring[c], ring[a]]))
        idx.pop(ear)
    if len(idx) == 3:
        tris.append(Polygon([ring[idx[0]], ring[idx[1]], ring[idx[2]], ring[idx[0]]]))
    return [t for t in tris if t.area > DEGENERATE_EPS]


def _bridge(poly: Polygon) -> list[tuple[float, float]]:
    """把每个洞桥接到外环，得到可直接耳切的简单多边形（桥边成对出现、内部相消）。"""
    rings = _rings(poly)
    if not rings:
        return []
    main = list(rings[0])
    for hole in rings[1:]:
        h = list(hole)
        if len(h) < 3:
            continue
        best: tuple[int | None, int | None, float] = (None, None, math.inf)
        for i, p in enumerate(main):
            for j, q in enumerate(h):
                d = _dist(p, q)
                if d < best[2]:
                    best = (i, j, d)
        i, j, _ = best
        if i is None or j is None:
            continue
        main = main[: i + 1] + h[j:] + h[: j + 1] + [main[i]] + main[i + 1 :]
    return main


def _point_strictly_in_tri(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float], c: tuple[float, float]
) -> bool:
    """点是否**严格**落在三角形内部（落在边或顶点上不算）。

    桥接后的简单多边形必然出现重合顶点（桥边两端各出现两次），它们恰好落在候选
    耳的边界上。若按"边上也算在内"判定，所有耳都会被这些重合点挡掉，一片三角都
    切不出来 —— 顶盖大面积缺失，正是评审报告里非二流形边的来源。
    """

    def side(u: tuple[float, float], v: tuple[float, float]) -> float:
        return (v[0] - u[0]) * (p[1] - u[1]) - (v[1] - u[1]) * (p[0] - u[0])

    d1, d2, d3 = side(a, b), side(b, c), side(c, a)
    return (d1 > 0 and d2 > 0 and d3 > 0) or (d1 < 0 and d2 < 0 and d3 < 0)
