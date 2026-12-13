"""cubi-bim 结构化输出 → USSM MapDocument 转换器。

输入：research/runs/A01_cubi_bim/a01_structured.json（已人工视觉审查的解析成果）。
输出：统一坐标系（原图像素坐标）下的 MapDocument。

数据真实性红线：
- 坐标一律使用 polygon_orig（原图坐标），512 模型坐标仅用于溯源。
- 无比例尺 → meters_per_unit=None，禁止输出米制距离。
- 所有对象保留 provenance / verification，AI 结果标记 ai_proposed。
- 不修改原始预测数据，本转换器只读。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..connectivity import derive_connectors
from ..model import (
    CoordinateSystem,
    Facility,
    FacilityKind,
    Floor,
    Geometry,
    GeometryKind,
    MapDocument,
    Opening,
    OpeningKind,
    Point,
    Provenance,
    SourceKind,
    SpaceKind,
    SpaceUnit,
    VerificationStatus,
    Wall,
)

# cubi-bim 类别编号 → 语义（与 A01 解析结果一致）
ROOM_CLASS_TO_KIND: dict[int, SpaceKind] = {
    1: SpaceKind.OUTDOOR,
    3: SpaceKind.ROOM,      # Kitchen
    4: SpaceKind.ROOM,      # Living Room
    5: SpaceKind.ROOM,      # Bedroom
    6: SpaceKind.RESTROOM,  # Bath
    7: SpaceKind.CORRIDOR,  # Hallway
    9: SpaceKind.ROOM,      # Storage
    11: SpaceKind.ROOM,    # Other
}

OPENING_CLASS_TO_KIND: dict[int, OpeningKind] = {
    1: OpeningKind.WINDOW,
    2: OpeningKind.DOOR,
}

FACILITY_CLASS_TO_KIND: dict[int, FacilityKind] = {
    5: FacilityKind.TOILET,
    7: FacilityKind.SEAT,  # Sauna Bench
}

# 开口中心落入墙体包围盒的容差（原图像素）
WALL_ASSIGN_TOL = 10.0


def _pts(raw: list[list[float]]) -> list[Point]:
    return [Point(x=float(p[0]), y=float(p[1])) for p in raw]


def _polygon(raw: list[list[float]]) -> Geometry:
    return Geometry(kind=GeometryKind.POLYGON, points=_pts(raw))


def _bbox(points: list[Point]) -> tuple[float, float, float, float]:
    xs = [p.x for p in points]
    ys = [p.y for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _centroid(points: list[Point]) -> Point:
    n = len(points)
    return Point(x=sum(p.x for p in points) / n, y=sum(p.y for p in points) / n)


def _verification(raw: str) -> VerificationStatus:
    try:
        return VerificationStatus(raw)
    except ValueError:
        return VerificationStatus.UNKNOWN


def _provenance(raw: dict[str, Any] | None) -> Provenance:
    """对象级溯源：保留引擎输出中的 provenance 字符串。"""
    kind_str = (raw or {}).get("provenance", "ai_inference")
    try:
        kind = SourceKind(kind_str)
    except ValueError:
        kind = SourceKind.AI_INFERENCE
    return Provenance(kind=kind, note="cubi-bim 解析输出（A01 开发测试数据）")


def assign_wall_ids(
    openings: list[Opening], walls: list[Wall]
) -> None:
    """把开口挂到所属墙体：中心落入墙体包围盒（±容差）且长轴方向一致。

    无法判定时 wall_id 保持 None（不猜测）。
    """
    for o in openings:
        if o.geometry.kind != GeometryKind.POLYGON or len(o.geometry.points) < 3:
            continue
        c = _centroid(o.geometry.points)
        ox0, oy0, ox1, oy1 = _bbox(o.geometry.points)
        o_long = (ox1 - ox0) >= (oy1 - oy0)  # True=水平开口
        best: Wall | None = None
        best_area = float("inf")
        for w in walls:
            if w.geometry.kind != GeometryKind.POLYGON or len(w.geometry.points) < 3:
                continue
            wx0, wy0, wx1, wy1 = _bbox(w.geometry.points)
            if not (
                wx0 - WALL_ASSIGN_TOL <= c.x <= wx1 + WALL_ASSIGN_TOL
                and wy0 - WALL_ASSIGN_TOL <= c.y <= wy1 + WALL_ASSIGN_TOL
            ):
                continue
            w_long = (wx1 - wx0) >= (wy1 - wy0)
            if w_long != o_long:
                continue
            area = (wx1 - wx0) * (wy1 - wy0)
            if area < best_area:
                best, best_area = w, area
        if best is not None:
            o.wall_id = best.id


def convert_a01(source_path: str | Path) -> MapDocument:
    """把 a01_structured.json 转换为 MapDocument（统一坐标系=原图像素）。"""
    path = Path(source_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    cs = raw["coordinate_system"]

    floor = Floor(
        id="f1",
        name="首层",
        level=0,
        provenance=Provenance(
            kind=SourceKind.AI_INFERENCE,
            note="cubi-bim 单层解析输出",
        ),
        verification=VerificationStatus.AI_PROPOSED,
    )

    spaces: list[SpaceUnit] = []
    for r in raw["rooms"]:
        spaces.append(
            SpaceUnit(
                id=r["id"],
                name=r.get("name"),
                kind=ROOM_CLASS_TO_KIND.get(r["class"], SpaceKind.UNKNOWN),
                floor_id="f1",
                geometry=_polygon(r["polygon_orig"]),
                provenance=_provenance(r),
                verification=_verification(r.get("verification", "unknown")),
            )
        )

    walls: list[Wall] = []
    for w in raw["walls"]:
        walls.append(
            Wall(
                id=w["id"],
                name=w.get("name"),
                floor_id="f1",
                geometry=_polygon(w["polygon_orig"]),
                provenance=_provenance(w),
                verification=_verification(w.get("verification", "unknown")),
            )
        )

    openings: list[Opening] = []
    for o in raw["openings"]:
        openings.append(
            Opening(
                id=o["id"],
                name=o.get("name"),
                kind=OPENING_CLASS_TO_KIND.get(o["class"], OpeningKind.UNKNOWN),
                floor_id="f1",
                geometry=_polygon(o["polygon_orig"]),
                provenance=_provenance(o),
                verification=_verification(o.get("verification", "unknown")),
            )
        )
    assign_wall_ids(openings, walls)

    facilities: list[Facility] = []
    for i in raw["icons"]:
        poly = _pts(i["polygon_orig"])
        facilities.append(
            Facility(
                id=i["id"],
                name=i.get("name"),
                kind=FACILITY_CLASS_TO_KIND.get(i["class"], FacilityKind.UNKNOWN),
                floor_id="f1",
                position=_centroid(poly),
                provenance=_provenance(i),
                verification=_verification(i.get("verification", "unknown")),
            )
        )

    doc = MapDocument(
        id="a01",
        name="A01 测试平面图（cubi-bim 解析，开发测试数据）",
        is_real_place=False,
        coordinate_system=CoordinateSystem(
            kind="image_pixel",
            unit="px",
            meters_per_unit=None,  # 无比例尺，禁止米制距离
            y_axis="down",
            origin_note=(
                f"统一坐标系=原图像素（{cs['original_size']['width']}x"
                f"{cs['original_size']['height']}，y 向下）；"
                f"orig = model * (longest_side/512) = model * {cs['scale_512_to_orig']}"
            ),
        ),
        floors=[floor],
        spaces=spaces,
        walls=walls,
        openings=openings,
        facilities=facilities,
        connectors=[],
        provenance=Provenance(
            kind=SourceKind.THIRD_PARTY,
            # F11：官方仓库是 CubiCasa/CubiCasa5k；官方 LICENSE 为 CC BY-NC 4.0（无 SA）
            source_url="https://github.com/CubiCasa/CubiCasa5k",
            retrieved_at="2026-11-30",
            license="CC BY-NC 4.0",
            note=(
                "A01 为 CubiCasa5k 数据集开发测试数据，官方 LICENSE 为 CC BY-NC 4.0"
                "（不含 SA，见 https://github.com/CubiCasa/CubiCasa5k/blob/master/LICENSE）；"
                "cubi-bim 引擎权重许可未核实（unknown），不被数据许可覆盖；"
                "解析结果仅作开发测试用途，非真实场所"
            ),
        ),
    )

    # P03：从 Door 类开口推导拓扑连接体。窗户一律排除；
    # 判定不出两侧空间的开口不生成边，只留诊断（见 connectivity 模块）。
    doc.connectors = derive_connectors(doc).connectors
    return doc
