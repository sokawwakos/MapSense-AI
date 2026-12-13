"""空间语义模型（backend/app/spatial/model.py，USSM）自动化测试。

覆盖：几何最小点数约束、坐标系比例尺语义、引用完整性校验、
extra=forbid 严格模式、核验状态默认值、文档查询方法。
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.app.spatial.model import (
    Connector,
    ConnectorKind,
    CoordinateSystem,
    Facility,
    FacilityKind,
    Floor,
    Geometry,
    GeometryKind,
    MapDocument,
    Point,
    Provenance,
    SourceKind,
    SpaceKind,
    SpaceUnit,
    VerificationStatus,
)
from testdata import make_connector, make_doc, make_floor, make_point, make_provenance, make_space


# ---------- 几何约束 ----------

def test_geometry_polygon_requires_three_points():
    with pytest.raises(ValidationError):
        Geometry(kind=GeometryKind.POLYGON, points=[make_point(0, 0), make_point(1, 0)])


def test_geometry_polyline_requires_two_points():
    with pytest.raises(ValidationError):
        Geometry(kind=GeometryKind.POLYLINE, points=[make_point(0, 0)])


def test_geometry_point_ok_with_one_point():
    g = Geometry(kind=GeometryKind.POINT, points=[make_point(1, 2)])
    assert g.points[0] == Point(x=1, y=2)


# ---------- 坐标系 ----------

def test_coordinate_system_has_scale():
    assert CoordinateSystem(meters_per_unit=0.5).has_scale is True
    assert CoordinateSystem(meters_per_unit=None).has_scale is False
    assert CoordinateSystem(meters_per_unit=0).has_scale is False


# ---------- 严格模式 ----------

def test_models_forbid_extra_fields():
    with pytest.raises(ValidationError):
        Point(x=1, y=2, z=3)
    with pytest.raises(ValidationError):
        Provenance(kind=SourceKind.SYNTHETIC, unexpected="x")


# ---------- 默认值语义 ----------

def test_facility_accessible_defaults_to_unknown():
    f = Facility(
        id="f1",
        floor_id="f1",
        position=make_point(0, 0),
        provenance=make_provenance(),
    )
    assert f.accessible is None  # None = 未知，不是 False


def test_connector_traversable_defaults_to_unknown():
    c = Connector(
        id="c1",
        kind=ConnectorKind.DOOR,
        floor_id="f1",
        from_space_id="a",
        to_space_id="b",
        provenance=make_provenance(),
    )
    assert c.traversable is None
    assert c.verification == VerificationStatus.UNKNOWN


# ---------- MapDocument 引用完整性 ----------

def test_map_document_rejects_unknown_floor_reference():
    with pytest.raises(ValidationError, match="不存在的楼层"):
        make_doc(
            floors=[make_floor("f1")],
            spaces=[make_space("s1", [(0, 0), (1, 0), (1, 1)], floor_id="f_missing")],
        )


def test_map_document_rejects_unknown_space_reference():
    with pytest.raises(ValidationError, match="不存在的空间"):
        make_doc(
            spaces=[make_space("s1", [(0, 0), (1, 0), (1, 1)])],
            facilities=[
                Facility(
                    id="f1",
                    floor_id="f1",
                    position=make_point(0, 0),
                    space_id="s_missing",
                    provenance=make_provenance(),
                )
            ],
        )


def test_map_document_rejects_connector_to_missing_space():
    with pytest.raises(ValidationError):
        make_doc(
            spaces=[make_space("s1", [(0, 0), (1, 0), (1, 1)])],
            connectors=[
                make_connector("c1", "s1", "s_missing"),
            ],
        )


def test_map_document_valid_document_passes(base_doc):
    assert base_doc.id == "doc-test"
    assert base_doc.is_real_place is False
    assert base_doc.coordinate_system.has_scale is True


# ---------- 查询方法 ----------

def test_floor_and_space_lookup(base_doc):
    assert base_doc.floor_by_id("f1") is not None
    assert base_doc.floor_by_id("nope") is None
    assert base_doc.space_by_id("s_a").id == "s_a"
    assert base_doc.space_by_id("nope") is None


# ---------- 枚举 ----------

def test_verification_status_values():
    assert VerificationStatus.VERIFIED.value == "verified"
    assert VerificationStatus.AI_PROPOSED.value == "ai_proposed"
    assert VerificationStatus.UNKNOWN.value == "unknown"


def test_space_and_facility_kinds():
    assert SpaceKind.ROOM.value == "room"
    assert FacilityKind.ACCESSIBLE_TOILET.value == "accessible_toilet"
