"""测试数据工厂：人工构造（SYNTHETIC）的 USSM 文档，不依赖真实场所数据。"""

from __future__ import annotations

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


def make_provenance() -> Provenance:
    return Provenance(kind=SourceKind.SYNTHETIC, note="人工构造测试数据（非真实场所）")


def make_point(x: float, y: float) -> Point:
    return Point(x=x, y=y)


def make_floor(floor_id: str, level: int = 0, name: str | None = None) -> Floor:
    return Floor(
        id=floor_id,
        name=name or f"楼层 {floor_id}",
        level=level,
        provenance=make_provenance(),
        verification=VerificationStatus.VERIFIED,
    )


def make_space(
    space_id: str,
    points: list[tuple[float, float]],
    floor_id: str = "f1",
    kind: SpaceKind = SpaceKind.ROOM,
    name: str | None = None,
    verification: VerificationStatus = VerificationStatus.VERIFIED,
) -> SpaceUnit:
    return SpaceUnit(
        id=space_id,
        name=name,
        kind=kind,
        floor_id=floor_id,
        geometry=Geometry(
            kind=GeometryKind.POLYGON,
            points=[make_point(x, y) for x, y in points],
        ),
        provenance=make_provenance(),
        verification=verification,
    )


def make_connector(
    conn_id: str,
    from_id: str,
    to_id: str,
    kind: ConnectorKind = ConnectorKind.DOOR,
    floor_id: str = "f1",
    traversable: bool | None = True,
    accessible: bool | None = None,
    verification: VerificationStatus = VerificationStatus.VERIFIED,
) -> Connector:
    return Connector(
        id=conn_id,
        kind=kind,
        floor_id=floor_id,
        from_space_id=from_id,
        to_space_id=to_id,
        traversable=traversable,
        accessible=accessible,
        provenance=make_provenance(),
        verification=verification,
    )


def make_facility(
    fac_id: str,
    x: float,
    y: float,
    kind: FacilityKind = FacilityKind.UNKNOWN,
    floor_id: str = "f1",
    accessible: bool | None = None,
    verification: VerificationStatus = VerificationStatus.VERIFIED,
    space_id: str | None = None,
) -> Facility:
    return Facility(
        id=fac_id,
        kind=kind,
        floor_id=floor_id,
        position=make_point(x, y),
        accessible=accessible,
        space_id=space_id,
        provenance=make_provenance(),
        verification=verification,
    )


def make_doc(
    floors: list[Floor] | None = None,
    spaces: list[SpaceUnit] | None = None,
    facilities: list[Facility] | None = None,
    connectors: list[Connector] | None = None,
    meters_per_unit: float | None = 0.5,
    y_axis: str = "down",
    north_reference: str = "unknown",
) -> MapDocument:
    return MapDocument(
        id="doc-test",
        name="测试文档",
        is_real_place=False,
        coordinate_system=CoordinateSystem(
            kind="image_pixel",
            unit="px",
            meters_per_unit=meters_per_unit,
            y_axis=y_axis,  # type: ignore[arg-type]
            north_reference=north_reference,  # type: ignore[arg-type]
        ),
        floors=floors if floors is not None else [make_floor("f1"), make_floor("f2", level=1)],
        spaces=spaces or [],
        facilities=facilities or [],
        connectors=connectors or [],
        provenance=make_provenance(),
    )
