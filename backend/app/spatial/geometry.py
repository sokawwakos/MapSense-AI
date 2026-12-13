"""确定性空间几何计算（纯 Python，无外部依赖）。

为什么自己写而不用现成库？
- 这些公式是 GIS 的基础，逻辑简单、可完全测试，避免引入黑盒。
- 关键约束：**没有比例尺就不许算米制距离**。这里用异常强制这一点，
  而不是返回一个"看起来合理"的数字。

坐标约定
--------
- 平面直角坐标 (x, y)，x 向东为正。
- `y_axis="up"`：数学坐标，y 向北为正。
- `y_axis="down"`：图像像素坐标，y 向南为正（屏幕向下）。
- 方位角（bearing）以正北为 0°，顺时针增大，范围 [0, 360)。
"""

from __future__ import annotations

import math

from .model import CoordinateSystem, Geometry, GeometryKind, Point


class ScaleUnknownError(ValueError):
    """比例尺未知时尝试计算米制距离。"""


def euclidean_distance(a: Point, b: Point) -> float:
    """两点直线距离，单位 = 坐标系单位（px 或 m）。"""
    return math.hypot(b.x - a.x, b.y - a.y)


def distance_meters(a: Point, b: Point, cs: CoordinateSystem) -> float:
    """米制直线距离。比例尺未知时抛 ScaleUnknownError。"""
    if not cs.has_scale:
        raise ScaleUnknownError(
            "坐标系未声明 meters_per_unit，禁止计算米制距离（任务书第 9 节）"
        )
    assert cs.meters_per_unit is not None
    return euclidean_distance(a, b) * cs.meters_per_unit


def bearing_degrees(a: Point, b: Point, cs: CoordinateSystem) -> float:
    """从 a 指向 b 的方位角，正北 0°，顺时针，[0, 360)。"""
    dx = b.x - a.x
    dy = b.y - a.y
    north = dy if cs.y_axis == "up" else -dy
    deg = math.degrees(math.atan2(dx, north))
    return (deg + 360.0) % 360.0


_COMPASS_16 = [
    "北", "北东北", "东北", "东东北",
    "东", "东东南", "东南", "南东南",
    "南", "南西南", "西南", "西西南",
    "西", "西西北", "西北", "北西北",
]


def bearing_to_compass(bearing: float) -> str:
    """方位角转 16 方位中文名，便于语音播报。

    只有坐标系声明 `north_reference="true_north"` 时才允许使用本函数的结果
    对外表述方向；北向未知时必须改用 `bearing_to_map_direction`。
    """
    idx = int((bearing % 360.0) / 22.5 + 0.5) % 16
    return _COMPASS_16[idx]


#: 图上八方位（以"图纸上方"为基准，不含任何地理北向含义）
_MAP_DIRECTION_8 = [
    "图的上方", "图的右上方", "图的右方", "图的右下方",
    "图的下方", "图的左下方", "图的左方", "图的左上方",
]


def bearing_to_map_direction(bearing: float) -> str:
    """方位角转"图上相对方位"（八方位）。

    对应 2026-12-01 体验审查 F04：地图没有对齐地理北向时，"西南/东北"这类
    罗盘词会让视障用户以为可以据此判断真实朝向，属于误导。这里只描述
    要素在图纸上的相对位置，不宣称任何地理方向。
    """
    idx = int((bearing % 360.0) / 45.0 + 0.5) % 8
    return _MAP_DIRECTION_8[idx]


def bearing_label(bearing: float, cs: CoordinateSystem) -> tuple[str, str]:
    """按坐标系的北向声明选择方向措辞。

    返回 (方向文本, 基准标识)。基准标识：
      - "true_north"  地理罗盘方位，可用于对外表述
      - "map_up"      仅图纸相对方位（含 north_reference="map_up" 与 unknown）
    """
    if cs.has_north:
        return bearing_to_compass(bearing), "true_north"
    return bearing_to_map_direction(bearing), "map_up"


def polygon_area(points: list[Point]) -> float:
    """鞋带公式求多边形面积（坐标单位平方）。点序顺/逆时针均可。"""
    if len(points) < 3:
        return 0.0
    s = 0.0
    n = len(points)
    for i in range(n):
        p, q = points[i], points[(i + 1) % n]
        s += p.x * q.y - q.x * p.y
    return abs(s) / 2.0


def polygon_centroid(points: list[Point]) -> Point:
    """多边形形心。退化（面积为 0）时回退为顶点平均。"""
    if len(points) < 3:
        return _mean_point(points)
    area2 = 0.0
    cx = 0.0
    cy = 0.0
    n = len(points)
    for i in range(n):
        p, q = points[i], points[(i + 1) % n]
        cross = p.x * q.y - q.x * p.y
        area2 += cross
        cx += (p.x + q.x) * cross
        cy += (p.y + q.y) * cross
    if abs(area2) < 1e-12:
        return _mean_point(points)
    return Point(x=cx / (3.0 * area2), y=cy / (3.0 * area2))


def _mean_point(points: list[Point]) -> Point:
    if not points:
        raise ValueError("空点集无法求中心")
    return Point(
        x=sum(p.x for p in points) / len(points),
        y=sum(p.y for p in points) / len(points),
    )


def point_in_polygon(pt: Point, poly: list[Point]) -> bool:
    """射线法判断点是否在多边形内部（边界情况不保证）。"""
    if len(poly) < 3:
        return False
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        pi, pj = poly[i], poly[j]
        if (pi.y > pt.y) != (pj.y > pt.y):
            x_cross = (pj.x - pi.x) * (pt.y - pi.y) / (pj.y - pi.y) + pi.x
            if pt.x < x_cross:
                inside = not inside
        j = i
    return inside


def geometry_centroid(geom: Geometry) -> Point:
    """任意几何体的代表点：多边形取形心，折线/点取平均。"""
    if geom.kind == GeometryKind.POLYGON:
        return polygon_centroid(geom.points)
    return _mean_point(geom.points)


def representative_point(points: list[Point]) -> Point:
    """保证落在多边形内部的代表点（S2-06 复验 P05 步骤/点位）。

    形心（鞋带公式）对 L 形、C 形等凹多边形可能落在空间之外，
    顶点均值更不代表任何几何中心，因此这里在形心越界时改用扫描线：
    依次在若干归一化高度上取「最长内部水平段」的中点。
    找不到内部点时退回形心（调用方仍可判断）。
    它只是渲染与播报用的落点，不宣称是「真实质心」，也不代表可站立位置。

    与前端 `lib/route.ts` 的 `representativePoint` 为同一契约。
    """
    if len(points) < 3:
        return _mean_point(points)
    c = polygon_centroid(points)
    if point_in_polygon(c, points):
        return c

    min_x, min_y, max_x, max_y = bounding_box(points)
    height = max_y - min_y
    if height <= 0 or max_x <= min_x:
        return c

    best: Point | None = None
    best_len = -1.0
    for k in range(1, 12):
        y = min_y + height * k / 12.0
        xs: list[float] = []
        n = len(points)
        for i in range(n):
            p, q = points[i], points[(i - 1) % n]
            if (p.y > y) != (q.y > y):
                xs.append(p.x + (q.x - p.x) * (y - p.y) / (q.y - p.y))
        xs.sort()
        for a, b in zip(xs[0::2], xs[1::2]):
            seg = b - a
            if seg > best_len:
                best_len = seg
                best = Point(x=(a + b) / 2.0, y=y)
    return best if best is not None else c


def bounding_box(points: list[Point]) -> tuple[float, float, float, float]:
    """返回 (min_x, min_y, max_x, max_y)。"""
    if not points:
        raise ValueError("空点集无包围盒")
    xs = [p.x for p in points]
    ys = [p.y for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def bbox_overlap(a: list[Point], b: list[Point], tol: float = 0.0) -> bool:
    """包围盒是否相交（含容差）。用于快速排除不可能相邻的空间。"""
    ax0, ay0, ax1, ay1 = bounding_box(a)
    bx0, by0, bx1, by1 = bounding_box(b)
    return not (
        ax1 + tol < bx0 or bx1 + tol < ax0 or ay1 + tol < by0 or by1 + tol < ay0
    )


def _segments_intersect(p1: Point, p2: Point, p3: Point, p4: Point) -> bool:
    """线段相交判定（含端点接触）。"""
    def orient(a: Point, b: Point, c: Point) -> float:
        return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)

    d1 = orient(p3, p4, p1)
    d2 = orient(p3, p4, p2)
    d3 = orient(p1, p2, p3)
    d4 = orient(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True
    return False


def point_to_segment_distance(p: Point, a: Point, b: Point) -> float:
    """点到线段 ab 的最短距离（坐标单位）。"""
    dx, dy = b.x - a.x, b.y - a.y
    seg2 = dx * dx + dy * dy
    if seg2 <= 1e-18:
        return math.hypot(p.x - a.x, p.y - a.y)
    t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / seg2
    t = max(0.0, min(1.0, t))
    return math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy))


def point_to_ring_distance(p: Point, ring: list[Point]) -> float:
    """点到闭合环边界的最短距离。环退化（<2 点）时退化为到点集的距离。"""
    if len(ring) < 2:
        return min((math.hypot(p.x - q.x, p.y - q.y) for q in ring), default=math.inf)
    n = len(ring)
    closed = n >= 3
    edges = n if closed else n - 1
    return min(
        point_to_segment_distance(p, ring[i], ring[(i + 1) % n])
        for i in range(edges)
    )


def ring_max_deviation(a: list[Point], b: list[Point]) -> float:
    """两个闭合环之间的最大边界偏差（顶点到对方边界的最大距离，取两侧较大值）。

    用于证明"简化后的形状没有偏离原多边形超过给定容差"。
    """
    if not a or not b:
        return math.inf
    d1 = max(point_to_ring_distance(p, b) for p in a)
    d2 = max(point_to_ring_distance(p, a) for p in b)
    return max(d1, d2)


def ring_self_intersects(points: list[Point]) -> bool:
    """闭合环是否存在非相邻边相交（自交即几何非法）。"""
    n = len(points)
    if n < 4:
        return False
    for i in range(n):
        a1, a2 = points[i], points[(i + 1) % n]
        for j in range(i + 1, n):
            # 跳过相邻边与首尾相接边
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue
            if _segments_intersect(a1, a2, points[j], points[(j + 1) % n]):
                return True
    return False


def dedupe_ring(points: list[Point], tol: float = 1e-9) -> list[Point]:
    """规范化闭合环：去掉重复的闭合点与相邻重复点。"""
    out: list[Point] = []
    for p in points:
        if out and math.hypot(p.x - out[-1].x, p.y - out[-1].y) <= tol:
            continue
        out.append(Point(x=p.x, y=p.y))
    while len(out) > 1 and math.hypot(out[0].x - out[-1].x, out[0].y - out[-1].y) <= tol:
        out.pop()
    return out


def polygons_intersect(a: list[Point], b: list[Point]) -> bool:
    """两个多边形边界是否相交。用于检测空间重叠矛盾。"""
    if not bbox_overlap(a, b):
        return False
    na, nb = len(a), len(b)
    for i in range(na):
        a1, a2 = a[i], a[(i + 1) % na]
        for j in range(nb):
            b1, b2 = b[j], b[(j + 1) % nb]
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def shared_boundary_length(a: list[Point], b: list[Point], tol: float = 1e-6) -> float:
    """两个多边形共边总长度（坐标单位）。

    做法：对 a 的每条边，检查 b 的每条边是否与之共线且重叠，
    累加重叠段长度。这是"几何相邻"的量化依据。
    """
    if not a or not b or not bbox_overlap(a, b, tol=tol):
        return 0.0
    # Broad-phase segment boxes reject pairs which cannot share a boundary.
    # Exact collinearity/overlap and tolerance remain in the original narrow phase.
    import numpy as np
    na, nb = len(a), len(b)
    bx = np.asarray([p.x for p in b], dtype=float)
    by = np.asarray([p.y for p in b], dtype=float)
    ex, ey = np.roll(bx, -1), np.roll(by, -1)
    xmin, xmax = np.minimum(bx, ex), np.maximum(bx, ex)
    ymin, ymax = np.minimum(by, ey), np.maximum(by, ey)
    total = 0.0
    for i in range(na):
        a1, a2 = a[i], a[(i + 1) % na]
        candidates = np.flatnonzero(
            (xmax >= min(a1.x, a2.x) - tol)
            & (xmin <= max(a1.x, a2.x) + tol)
            & (ymax >= min(a1.y, a2.y) - tol)
            & (ymin <= max(a1.y, a2.y) + tol)
        )
        for j in candidates:
            total += _collinear_overlap(a1, a2, b[int(j)], b[(int(j) + 1) % nb], tol)

    return total


def _collinear_overlap(
    a1: Point, a2: Point, b1: Point, b2: Point, tol: float
) -> float:
    """两条线段若共线则返回重叠长度，否则 0。"""
    dx, dy = a2.x - a1.x, a2.y - a1.y
    length = math.hypot(dx, dy)
    if length < tol:
        return 0.0
    ux, uy = dx / length, dy / length

    def project(p: Point) -> tuple[float, float]:
        t = (p.x - a1.x) * ux + (p.y - a1.y) * uy
        perp = abs(-(p.x - a1.x) * uy + (p.y - a1.y) * ux)
        return t, perp

    t1, p1 = project(b1)
    t2, p2 = project(b2)
    if p1 > tol or p2 > tol:
        return 0.0
    lo = max(0.0, min(t1, t2))
    hi = min(length, max(t1, t2))
    return max(0.0, hi - lo)
