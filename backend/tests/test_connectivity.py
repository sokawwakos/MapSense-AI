"""P03 连接体推导、邻接关系与路径查询的回归测试。

红线口径（与 ACCEPTANCE_CRITERIA 一致）：
- 几何相邻不等于可通行；
- 窗户不得成为通行连接；
- 无比例尺不得输出真实米制；
- 判定不出的连接必须显式暴露，不得猜测。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend.app.spatial.connectivity import (
    adjacency_report,
    derive_connectors,
    path_report,
    topology_payload,
)
from backend.app.spatial.model import (
    CoordinateSystem,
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
from backend.app.spatial.topology import build_topology, check_consistency, find_path

ROOT = Path(__file__).resolve().parents[2]
A01_SOURCE = ROOT / "research" / "runs" / "A01_cubi_bim" / "a01_structured.json"

_PROV = Provenance(kind=SourceKind.SYNTHETIC, note="人工构造测试数据（非真实场所）")


def _poly(x0: float, y0: float, x1: float, y1: float) -> Geometry:
    return Geometry(
        kind=GeometryKind.POLYGON,
        points=[
            Point(x=x0, y=y0),
            Point(x=x1, y=y0),
            Point(x=x1, y=y1),
            Point(x=x0, y=y1),
        ],
    )


def _slab(cx: float, cy: float, along: str, length: float, thick: float = 6.0) -> Geometry:
    """以 (cx, cy) 为中心、沿 along 方向长 length 的细长矩形（门洞/墙）。"""
    if along == "H":
        return _poly(cx - length / 2, cy - thick / 2, cx + length / 2, cy + thick / 2)
    return _poly(cx - thick / 2, cy - length / 2, cx + thick / 2, cy + length / 2)


def _space(sid: str, name: str, kind: SpaceKind, x0, y0, x1, y1) -> SpaceUnit:
    return SpaceUnit(
        id=sid,
        name=name,
        kind=kind,
        floor_id="f1",
        geometry=_poly(x0, y0, x1, y1),
        provenance=_PROV,
        verification=VerificationStatus.AI_PROPOSED,
    )


def _wall(wid: str, cx: float, cy: float, along: str, length: float) -> Wall:
    return Wall(
        id=wid,
        floor_id="f1",
        geometry=_slab(cx, cy, along, length),
        provenance=_PROV,
        verification=VerificationStatus.AI_PROPOSED,
    )


def _opening(
    oid: str, kind: OpeningKind, wall_id: str | None, cx, cy, along, length
) -> Opening:
    return Opening(
        id=oid,
        kind=kind,
        floor_id="f1",
        wall_id=wall_id,
        geometry=_slab(cx, cy, along, length),
        provenance=_PROV,
        verification=VerificationStatus.AI_PROPOSED,
    )


@pytest.fixture
def unit_doc() -> MapDocument:
    """房间A ─门→ 走廊 ─窗→ 房间B（无比例尺）。

    A (0,0)-(100,100) / C (0,100)-(100,160) / B (0,160)-(100,200)
    W1 在 y=100（A 与 C 之间），W2 在 y=160（C 与 B 之间）
    D1 是 W1 上的门，WD 是 W2 上的窗
    """
    return MapDocument(
        id="doc-conn",
        name="连接体推导测试文档",
        is_real_place=False,
        coordinate_system=CoordinateSystem(
            kind="image_pixel", unit="px", y_axis="down"
        ),
        floors=[Floor(id="f1", name="一层", level=0, provenance=_PROV)],
        spaces=[
            _space("A", "房间A", SpaceKind.ROOM, 0, 0, 100, 100),
            _space("C", "走廊", SpaceKind.CORRIDOR, 0, 100, 100, 160),
            _space("B", "房间B", SpaceKind.ROOM, 0, 160, 100, 200),
        ],
        walls=[_wall("W1", 50, 100, "H", 100), _wall("W2", 50, 160, "H", 100)],
        openings=[
            _opening("D1", OpeningKind.DOOR, "W1", 30, 100, "H", 16),
            _opening("WD", OpeningKind.WINDOW, "W2", 70, 160, "H", 16),
        ],
        provenance=_PROV,
    )


@pytest.fixture
def scaled_doc(unit_doc: MapDocument) -> MapDocument:
    doc = unit_doc.model_copy(deep=True)
    doc.coordinate_system.meters_per_unit = 0.1
    return doc


# ---------------------------------------------------------------------------
# 连接体推导
# ---------------------------------------------------------------------------


def test_door_generates_one_connector_with_both_sides(unit_doc: MapDocument) -> None:
    res = derive_connectors(unit_doc)
    assert len(res.connectors) == 1
    c = res.connectors[0]
    assert (c.from_space_id, c.to_space_id) == ("A", "C")
    assert c.kind.value == "door"
    # S2-06 复验 F02：门洞几何只能得出"图纸候选连通"，真实通行属性必须保持未知
    assert c.candidate_connected is True
    assert c.traversable is None, "真实通行属性不得由门洞几何推导为 True"
    assert c.accessible is None, "无障碍净宽未知，不得推断为 True"
    assert c.position is not None


def test_window_never_becomes_traversable_connector(unit_doc: MapDocument) -> None:
    res = derive_connectors(unit_doc)
    assert all("B" not in (c.from_space_id, c.to_space_id) for c in res.connectors)
    diag = {d.opening_id: d.code for d in res.diagnoses}
    assert diag.get("WD") == "WINDOW_EXCLUDED"


def test_no_scale_leaves_door_width_unknown(unit_doc: MapDocument) -> None:
    res = derive_connectors(unit_doc)
    assert res.connectors and all(c.width_m is None for c in res.connectors)
    assert "不等于米" in res.connectors[0].provenance.note


def test_door_width_in_meters_only_when_scale_known(scaled_doc: MapDocument) -> None:
    res = derive_connectors(scaled_doc)
    assert res.connectors[0].width_m == pytest.approx(1.6)


def test_unresolvable_opening_is_reported_not_guessed(unit_doc: MapDocument) -> None:
    unit_doc.openings[0].geometry = _slab(30, -40, "H", 16)  # 门挪到建筑外
    res = derive_connectors(unit_doc)
    assert res.connectors == []
    assert any(d.opening_id == "D1" and d.code == "SIDE_UNKNOWN" for d in res.diagnoses)


def test_opening_without_wall_is_reported(unit_doc: MapDocument) -> None:
    unit_doc.openings[0].wall_id = None
    res = derive_connectors(unit_doc)
    assert res.connectors == []
    assert any(d.code == "NO_WALL" for d in res.diagnoses)


def test_derivation_is_deterministic(unit_doc: MapDocument) -> None:
    a = derive_connectors(unit_doc).connectors
    b = derive_connectors(unit_doc).connectors
    assert [(c.id, c.from_space_id, c.to_space_id) for c in a] == [
        (c.id, c.from_space_id, c.to_space_id) for c in b
    ]


def test_connector_id_stable_after_rederivation(unit_doc: MapDocument) -> None:
    """人工纠错按 connector id 记录，几何纠错后重推导必须仍能对应上。"""
    first = derive_connectors(unit_doc).connectors
    unit_doc.connectors = first
    second = derive_connectors(unit_doc).connectors
    assert {c.id for c in first} == {c.id for c in second}


# ---------------------------------------------------------------------------
# 邻接关系图
# ---------------------------------------------------------------------------


def test_adjacency_distinguishes_connected_from_adjacent_only(
    unit_doc: MapDocument,
) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    pairs = {(p.from_id, p.to_id): p for p in adjacency_report(unit_doc)[0].pairs}

    ac = pairs[("A", "C")]
    assert ac.relation == "connected"
    # 图纸上有门洞 → 候选连通；真实通行属性未核验 → 保持 None（S2-06 复验 F02）
    assert ac.candidate_connected is True
    assert ac.traversable is None
    assert "未经人工核验" in (ac.note or "")

    bc = pairs[("B", "C")]
    assert bc.relation == "adjacent_only"
    assert bc.adjacent is True
    assert bc.traversable is False, "共墙无门必须判为不可通行"
    assert "不可通行" in (bc.note or "")

    assert pairs[("A", "B")].relation == "separated"


def test_adjacency_summary_counts(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    summary = adjacency_report(unit_doc)[0].summary()
    assert summary == {"connected": 1, "adjacent_only": 1, "separated": 1, "unverified": 1}


def test_adjacency_without_connectors_has_no_connected_pair(unit_doc: MapDocument) -> None:
    summary = adjacency_report(unit_doc)[0].summary()
    assert summary["connected"] == 0
    assert summary["adjacent_only"] == 2


# ---------------------------------------------------------------------------
# 路径查询
# ---------------------------------------------------------------------------


def test_path_refuses_to_route_through_window_only_boundary(
    unit_doc: MapDocument,
) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    res = find_path(build_topology(unit_doc), "A", "B")
    assert not res.found
    assert res.reason


def test_path_reports_unverified_confidence(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    rep = path_report(unit_doc, "A", "C")
    assert rep["found"] is True
    assert rep["confidence"] == "unverified"
    assert rep["hops"] == 1
    assert "人工核验" in str(rep["note"])
    assert rep["steps"][1]["via_verification"] == "ai_proposed"


def test_path_verified_when_all_connectors_verified(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    for c in unit_doc.connectors:
        # 人工核验必须落到真实通行属性本身，只改对象级状态不算已核验
        c.traversable = True
        c.verification = VerificationStatus.VERIFIED
    assert path_report(unit_doc, "A", "C")["confidence"] == "verified"


def test_object_level_verification_alone_does_not_claim_traversable(
    unit_doc: MapDocument,
) -> None:
    """只把对象级状态改成 verified、真实通行属性仍为 None → 仍须判为未核验。"""
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    for c in unit_doc.connectors:
        c.verification = VerificationStatus.VERIFIED
    rep = path_report(unit_doc, "A", "C")
    assert rep["confidence"] == "unverified"
    assert rep["verified_hops"] == 0


def test_path_never_states_meters_without_scale(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    rep = path_report(unit_doc, "A", "C")
    assert "跳数" in str(rep["note"])
    assert rep["steps"][0]["space_id"] == "A"


def test_path_missing_space_is_not_found_with_reason(unit_doc: MapDocument) -> None:
    rep = path_report(unit_doc, "A", "NOPE")
    assert rep["found"] is False
    assert rep["confidence"] == "none"
    assert "不存在" in str(rep["reason"])


def test_accessible_path_excluded_when_width_unknown(unit_doc: MapDocument) -> None:
    """accessible=None（净宽未测）不得被当作无障碍通道。"""
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    rep = path_report(unit_doc, "A", "C", require_accessible=True)
    assert rep["found"] is False


# ---------------------------------------------------------------------------
# 拓扑导出与一致性
# ---------------------------------------------------------------------------


def test_topology_payload_marks_isolated_space(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    payload = topology_payload(unit_doc)
    assert len(payload["nodes"]) == 3
    assert len(payload["edges"]) == 1
    assert [s["id"] for s in payload["isolated_spaces"]] == ["B"]
    assert payload["has_scale"] is False
    assert [a["floor_id"] for a in payload["adjacency"]] == ["f1"]


def test_unverified_traversable_connector_is_flagged(unit_doc: MapDocument) -> None:
    """真实通行属性被写成 True 但没有人工核验记录 → 必须报警（S2-06 复验 F02）。"""
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    assert "UNVERIFIED_TRAVERSABLE" not in {i.code for i in check_consistency(unit_doc)}, (
        "推导出的候选连通真实通行属性为 None，不属于未核验可通行"
    )
    for c in unit_doc.connectors:
        c.traversable = True
    assert "UNVERIFIED_TRAVERSABLE" in {i.code for i in check_consistency(unit_doc)}


def test_manually_verified_connector_clears_the_warning(unit_doc: MapDocument) -> None:
    unit_doc.connectors = derive_connectors(unit_doc).connectors
    for c in unit_doc.connectors:
        c.traversable = True
        c.verification = VerificationStatus.VERIFIED
    assert "UNVERIFIED_TRAVERSABLE" not in {i.code for i in check_consistency(unit_doc)}


# ---------------------------------------------------------------------------
# A01 真实样例基线：固定数字，防止改动悄悄改变拓扑
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not A01_SOURCE.exists(), reason="A01 解析输出未入库")
def test_a01_baseline_topology() -> None:
    from backend.app.spatial.converters.cubi_bim import convert_a01

    doc = convert_a01(A01_SOURCE)
    assert len(doc.connectors) == 5
    assert sorted((c.from_space_id, c.to_space_id) for c in doc.connectors) == [
        ("room_00", "room_03"),
        ("room_02", "room_07"),
        ("room_03", "room_06"),
        ("room_04", "room_05"),
        ("room_04", "room_07"),
    ]
    assert all(c.width_m is None for c in doc.connectors), "A01 无比例尺，净宽必须为 None"

    payload = topology_payload(doc)
    assert "room_01" in {s["id"] for s in payload["isolated_spaces"]}, (
        "Kitchen 侧向未判定，必须暴露为孤立空间而不是静默丢弃"
    )

    rep = path_report(doc, "room_01", "room_04")
    assert rep["found"] is False
    assert rep["confidence"] == "none"
    assert rep["reason"]

    summary = adjacency_report(doc, "f1")[0].summary()
    assert summary["connected"] == 5
    assert summary["adjacent_only"] == 6
