"""空间几何模块（backend/app/spatial/geometry.py）自动化测试。

覆盖：距离、比例尺约束、方位角、16 方位、多边形面积/形心、
点在多边形内、包围盒、相交判定、共边长度。
"""

from __future__ import annotations

import math

import pytest

from backend.app.spatial.geometry import (
    ScaleUnknownError,
    bearing_degrees,
    bearing_to_compass,
    bbox_overlap,
    bounding_box,
    distance_meters,
    euclidean_distance,
    geometry_centroid,
    point_in_polygon,
    polygon_area,
    polygon_centroid,
    polygons_intersect,
    shared_boundary_length,
)
from backend.app.spatial.model import (
    CoordinateSystem,
    Geometry,
    GeometryKind,
    Point,
)


def P(x: float, y: float) -> Point:
    return Point(x=x, y=y)


def cs(meters_per_unit: float | None = None, y_axis: str = "up") -> CoordinateSystem:
    return CoordinateSystem(
        kind="image_pixel", unit="px", meters_per_unit=meters_per_unit, y_axis=y_axis  # type: ignore[arg-type]
    )


# ---------- 距离 ----------

def test_euclidean_distance_basic():
    assert euclidean_distance(P(0, 0), P(3, 4)) == pytest.approx(5.0)
    assert euclidean_distance(P(1, 1), P(1, 1)) == 0.0


def test_distance_meters_with_scale():
    a, b = P(0, 0), P(3, 4)
    assert distance_meters(a, b, cs(0.5)) == pytest.approx(2.5)


def test_distance_meters_without_scale_raises():
    with pytest.raises(ScaleUnknownError):
        distance_meters(P(0, 0), P(3, 4), cs(None))


# ---------- 方位角 ----------

@pytest.mark.parametrize(
    ("y_axis", "target", "expected"),
    [
        ("up", (0, 10), 0.0),    # 正北
        ("up", (10, 0), 90.0),   # 正东
        ("up", (0, -10), 180.0), # 正南
        ("up", (-10, 0), 270.0), # 正西
        ("down", (0, 10), 180.0),  # 像素坐标 y 向下：+y 是南
        ("down", (10, 0), 90.0),  # 东不变
        ("down", (0, -10), 0.0),   # -y 是北
    ],
)
def test_bearing_degrees_cardinals(y_axis, target, expected):
    assert bearing_degrees(P(0, 0), P(*target), cs(y_axis=y_axis)) == pytest.approx(expected)


def test_bearing_degrees_range():
    b = bearing_degrees(P(1, 1), P(0, 0), cs())
    assert 0.0 <= b < 360.0
    assert b == pytest.approx(225.0)  # 西南


@pytest.mark.parametrize(
    ("bearing", "expected"),
    [
        (0.0, "北"),
        (22.5, "北东北"),
        (45.0, "东北"),
        (90.0, "东"),
        (180.0, "南"),
        (270.0, "西"),
        (359.9, "北"),
    ],
)
def test_bearing_to_compass(bearing, expected):
    assert bearing_to_compass(bearing) == expected


# ---------- 多边形 ----------

SQUARE = [P(0, 0), P(4, 0), P(4, 4), P(0, 4)]


def test_polygon_area_square():
    assert polygon_area(SQUARE) == pytest.approx(16.0)


def test_polygon_area_order_independent():
    assert polygon_area(list(reversed(SQUARE))) == pytest.approx(16.0)


def test_polygon_area_degenerate():
    assert polygon_area([P(0, 0), P(1, 0), P(2, 0)]) == pytest.approx(0.0)
    assert polygon_area([P(0, 0), P(1, 0)]) == 0.0


def test_polygon_centroid_square():
    c = polygon_centroid(SQUARE)
    assert (c.x, c.y) == pytest.approx((2.0, 2.0))


def test_polygon_centroid_degenerate_falls_back_to_mean():
    c = polygon_centroid([P(0, 0), P(1, 0), P(2, 0)])
    assert (c.x, c.y) == pytest.approx((1.0, 0.0))


def test_point_in_polygon():
    assert point_in_polygon(P(2, 2), SQUARE) is True
    assert point_in_polygon(P(5, 5), SQUARE) is False
    assert point_in_polygon(P(2, 2), [P(0, 0), P(1, 0)]) is False


def test_geometry_centroid_polygon_and_point():
    poly = Geometry(kind=GeometryKind.POLYGON, points=SQUARE)
    c = geometry_centroid(poly)
    assert (c.x, c.y) == pytest.approx((2.0, 2.0))
    pt = Geometry(kind=GeometryKind.POINT, points=[P(3, 5)])
    assert geometry_centroid(pt) == P(3, 5)


# ---------- 包围盒与相交 ----------

def test_bounding_box():
    assert bounding_box(SQUARE) == (0.0, 0.0, 4.0, 4.0)


def test_bounding_box_empty_raises():
    with pytest.raises(ValueError):
        bounding_box([])


def test_bbox_overlap():
    a = [P(0, 0), P(1, 0), P(1, 1), P(0, 1)]
    b = [P(2, 0), P(3, 0), P(3, 1), P(2, 1)]
    assert bbox_overlap(a, b) is False
    assert bbox_overlap(a, b, tol=1.0) is True  # 容差 1 个单位内视为相交
    c = [P(0.5, 0.5), P(1.5, 0.5), P(1.5, 1.5), P(0.5, 1.5)]
    assert bbox_overlap(a, c) is True


def test_polygons_intersect():
    a = SQUARE
    b = [P(4, 0), P(8, 0), P(8, 4), P(4, 4)]          # 共墙，不交叉
    assert polygons_intersect(a, b) is False
    c = [P(2, 2), P(6, 2), P(6, 6), P(2, 6)]          # 真正重叠
    assert polygons_intersect(a, c) is True
    d = [P(10, 10), P(12, 10), P(12, 12), P(10, 12)]  # 远离
    assert polygons_intersect(a, d) is False


def test_shared_boundary_length():
    a = SQUARE
    b = [P(4, 0), P(8, 0), P(8, 4), P(4, 4)]
    assert shared_boundary_length(a, b) == pytest.approx(4.0)
    c = [P(10, 10), P(12, 10), P(12, 12), P(10, 12)]
    assert shared_boundary_length(a, c) == pytest.approx(0.0)
