"""P05 多感官空间探索的红线测试。

关注点不是"函数能跑"，而是数据真实性红线是否真的守住了：
- 不能沿窗户/未知连接体移动
- 无比例尺不得出现米
- 未核验连接体必须显式声明
- AI 幻觉 id 必须被拒答
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from app.ai.spatial_qa import QaIntent, QaIntentResult  # noqa: E402
from app.ai import spatial_qa  # noqa: E402
from app.spatial import maps_store, sensory  # noqa: E402
from app.spatial.model import (  # noqa: E402
    Connector,
    ConnectorKind,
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


def _prov() -> Provenance:
    return Provenance(kind=SourceKind.SYNTHETIC, license="unknown")


def _rect(x0: float, y0: float, x1: float, y1: float) -> Geometry:
    return Geometry(
        kind=GeometryKind.POLYGON,
        points=[
            Point(x=x0, y=y0),
            Point(x=x1, y=y0),
            Point(x=x1, y=y1),
            Point(x=x0, y=y1),
        ],
    )


def _space(sid: str, x0: float, x1: float, kind: SpaceKind = SpaceKind.ROOM) -> SpaceUnit:
    return SpaceUnit(
        id=sid,
        name=sid,
        kind=kind,
        floor_id="f1",
        geometry=_rect(x0, 0.0, x1, 100.0),
        provenance=_prov(),
        verification=VerificationStatus.AI_PROPOSED,
    )


def _connector(
    cid: str,
    a: str,
    b: str,
    traversable: bool | None,
    verification: VerificationStatus = VerificationStatus.AI_PROPOSED,
    position: Point | None = None,
) -> Connector:
    return Connector(
        id=cid,
        kind=ConnectorKind.DOOR,
        floor_id="f1",
        from_space_id=a,
        to_space_id=b,
        position=position,
        traversable=traversable,
        provenance=_prov(),
        verification=verification,
    )


def _doc(connectors: list[Connector], has_scale: bool = False) -> MapDocument:
    return MapDocument(
        id="T01",
        name="测试合成地图",
        is_real_place=False,
        coordinate_system={
            "kind": "image_pixel",
            "unit": "px",
            "meters_per_unit": 0.1 if has_scale else None,
            "y_axis": "down",
        },  # type: ignore[arg-type]
        floors=[
            Floor(
                id="f1",
                name="首层",
                level=0,
                provenance=_prov(),
                verification=VerificationStatus.MANUAL,
            )
        ],
        spaces=[
            _space("A", 0.0, 100.0, SpaceKind.CORRIDOR),
            _space("B", 100.0, 200.0),
            _space("C", 200.0, 300.0),
        ],
        facilities=[
            Facility(
                id="fac1",
                name="坐便器",
                kind=FacilityKind.TOILET,
                floor_id="f1",
                position=Point(x=150.0, y=50.0),
                space_id="B",
                provenance=_prov(),
                verification=VerificationStatus.AI_PROPOSED,
            )
        ],
        connectors=connectors,
        provenance=_prov(),
    )


@pytest.fixture()
def doc() -> MapDocument:
    return _doc(
        [
            _connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0)),
            _connector("cBC", "B", "C", None, position=Point(x=200.0, y=50.0)),
        ]
    )


# ---------------------------------------------------------------------------
# 感知
# ---------------------------------------------------------------------------


def test_default_observer_prefers_corridor(doc: MapDocument) -> None:
    assert sensory.default_observer(doc).space_id == "A"


def test_perceive_reports_unverified_state(doc: MapDocument) -> None:
    p = sensory.perceive(doc, sensory.Observer(space_id="A", heading=0.0))
    lm = p["landmarks"][0]
    assert lm["connection_state"] == "unverified"
    assert "未" in lm["statement"]
    assert p["warnings"], "未核验数据必须给出告警"


def test_perceive_no_meters_without_scale(doc: MapDocument) -> None:
    p = sensory.perceive(doc, sensory.Observer(space_id="A"))
    assert p["has_scale"] is False
    for lm in p["landmarks"]:
        assert lm["distance_m"] is None
        assert lm["distance_units"] > 0
    assert "不是米" in sensory.narrate(p, "full")


def test_perceive_gives_meters_with_scale() -> None:
    d = _doc(
        [_connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0))],
        has_scale=True,
    )
    p = sensory.perceive(d, sensory.Observer(space_id="A"))
    assert p["landmarks"][0]["distance_m"] == pytest.approx(5.0, abs=0.2)


def test_adjacent_without_connector_is_not_movable(doc: MapDocument) -> None:
    """B 与 C 共墙相邻，但 cBC 通行条件未知 → 不得出现在可通行方向。"""
    p = sensory.perceive(doc, sensory.Observer(space_id="B"))
    assert [l["space_id"] for l in p["landmarks"] if l["movable"]] == ["A"]
    blocked = [l for l in p["landmarks"] if l["space_id"] == "C"]
    assert blocked and blocked[0]["connection_state"] == "unknown"
    assert "禁止" in blocked[0]["statement"]
    assert "存在通行条件未知的连接体" in " ".join(p["warnings"])


# ---------------------------------------------------------------------------
# 移动
# ---------------------------------------------------------------------------


def test_move_blocked_by_unknown_traversable(doc: MapDocument) -> None:
    ob = sensory.Observer(space_id="B", heading=90.0)
    nxt, _, act = sensory.move(doc, ob, "forward")
    assert act["moved"] is False
    assert nxt.space_id == "B"
    assert "禁止" in act["reason"] or "未移动" in act["reason"]


def test_move_along_unverified_connector_is_announced(doc: MapDocument) -> None:
    ob = sensory.Observer(space_id="A", heading=90.0)
    nxt, _, act = sensory.move(doc, ob, "forward")
    assert act["moved"] is True
    assert nxt.space_id == "B"
    assert act["connection_state"] == "unverified"
    assert "未" in act["statement"]


def test_move_updates_heading_to_bearing(doc: MapDocument) -> None:
    ob = sensory.Observer(space_id="A", heading=0.0)
    nxt, _, act = sensory.move(doc, ob, "forward")
    assert act["moved"] is True
    assert nxt.heading == pytest.approx(act["bearing_deg"])


def test_goto_rejects_non_adjacent(doc: MapDocument) -> None:
    ob = sensory.Observer(space_id="A")
    nxt, _, act = sensory.goto_space(doc, ob, "C")
    assert act["moved"] is False
    assert nxt.space_id == "A"


def test_turn_does_not_change_space(doc: MapDocument) -> None:
    ob = sensory.Observer(space_id="A", heading=0.0)
    assert sensory.turn(ob, "right").heading == 45.0
    assert sensory.turn(ob, "left").heading == 315.0
    assert sensory.turn(ob, "back").heading == 180.0
    assert sensory.turn(ob, "right").space_id == "A"


def test_narrate_brief_has_no_facility_section(doc: MapDocument) -> None:
    p = sensory.perceive(doc, sensory.Observer(space_id="B"))
    assert "登记设施" not in sensory.narrate(p, "brief")
    assert "登记设施" in sensory.narrate(p, "full")


def test_narrate_without_north_never_uses_compass_words(doc: MapDocument) -> None:
    """F04：north_reference 未知时，播报里不能出现东南西北等地理罗盘词。"""
    for heading in (0.0, 45.0, 90.0, 135.0, 180.0, 225.0, 270.0, 315.0):
        p = sensory.perceive(doc, sensory.Observer(space_id="A", heading=heading))
        text = sensory.narrate(p, "full")
        assert p["has_north"] is False
        assert not any(w in text for w in ("东南", "西北", "东北", "西南")), text
        assert "图的" in text
        assert "未对齐地理北向" in text


def test_narrate_with_true_north_uses_compass_words(doc: MapDocument) -> None:
    """只有坐标系声明真实北向时才允许恢复罗盘方位。"""
    doc.coordinate_system.north_reference = "true_north"
    p = sensory.perceive(doc, sensory.Observer(space_id="A", heading=90.0))
    text = sensory.narrate(p, "full")
    assert p["has_north"] is True
    assert p["observer"]["heading_compass"] == "东"
    assert "未对齐地理北向" not in text


def test_narrate_unverified_caveat_precedes_action_list(doc: MapDocument) -> None:
    """F03：未核验告警必须在可探索方向清单之前，且措辞为"候选"。"""
    p = sensory.perceive(doc, sensory.Observer(space_id="A", heading=90.0))
    text = sensory.narrate(p, "full")
    assert "候选可探索方向" in text
    assert text.index("未经人工核验") < text.index("候选可探索方向")
    assert "不能确认现场实际可通行" in text


# ---------------------------------------------------------------------------
# 任务预演
# ---------------------------------------------------------------------------


def test_rehearse_refuses_when_unreachable(doc: MapDocument) -> None:
    """C 只与 B 有未知连接体 → 不可达，必须如实拒绝而不是编路线。"""
    rep = sensory.rehearse(doc, "A", "C")
    assert rep["possible"] is False
    assert rep["script"] == []
    assert rep["speech"] == ""
    assert rep["reason"]


def test_rehearse_marks_every_unverified_hop() -> None:
    d = _doc(
        [
            _connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0)),
            _connector("cBC", "B", "C", True, position=Point(x=200.0, y=50.0)),
        ]
    )
    rep = sensory.rehearse(d, "A", "C")
    assert rep["possible"] is True
    assert rep["confidence"] == "unverified"
    moves = [s for s in rep["script"] if s["kind"] == "move"]
    assert len(moves) == 2
    assert all("未经人工核验" in s["text"] for s in moves)
    assert "不代表现场可通行" in (rep["note"] or "")


def test_rehearse_verified_path(doc: MapDocument) -> None:
    d = _doc(
        [
            _connector(
                "cAB",
                "A",
                "B",
                True,
                VerificationStatus.VERIFIED,
                position=Point(x=100.0, y=50.0),
            )
        ]
    )
    rep = sensory.rehearse(d, "A", "B")
    assert rep["confidence"] == "verified"
    assert rep["script"][-1]["kind"] == "arrive"


# ---------------------------------------------------------------------------
# AI 问答：只接受真实 id
# ---------------------------------------------------------------------------


def _perception(doc: MapDocument):
    return sensory.perceive(doc, sensory.Observer(space_id="A", heading=90.0))


def test_qa_rejects_hallucinated_space_id(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.DESCRIBE, space_id="room_999")
    out = spatial_qa.answer(doc, intent, _perception(doc), "介绍一下不存在的房间")
    assert out["grounded"] is False
    assert "不在地图数据中" in out["reason"]


def test_qa_rejects_hallucinated_facility_id(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.FACILITY, facility_id="fac_999")
    out = spatial_qa.answer(doc, intent, _perception(doc), "无障碍电梯在哪")
    assert out["grounded"] is False


def test_qa_unsupported_is_refused(doc: MapDocument) -> None:
    intent = QaIntentResult(
        intent=QaIntent.UNSUPPORTED, reason="问题涉及现场实时情况"
    )
    out = spatial_qa.answer(doc, intent, _perception(doc), "现在灯亮着吗")
    assert out["grounded"] is False
    assert "不会推测" in out["speech"]


def test_qa_direction_uses_real_bearing(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.DIRECTION, space_id="B")
    out = spatial_qa.answer(doc, intent, _perception(doc), "B 在什么方向")
    assert out["grounded"] is True
    assert "图上" in out["speech"] or "方向" in out["speech"]
    assert out["focus_connector_ids"] == ["cAB"]


def test_qa_direction_without_connector_does_not_claim_reachable(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.DIRECTION, space_id="C")
    out = spatial_qa.answer(doc, intent, _perception(doc), "C 在什么方向")
    assert out["grounded"] is True
    assert "没有登记的连接体" in out["speech"]


def test_qa_path_unreachable_does_not_invent_route(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.PATH, to_space_id="C")
    out = spatial_qa.answer(doc, intent, _perception(doc), "怎么走到 C")
    assert out["grounded"] is True
    assert "不可达" in out["speech"]
    assert out["path_space_ids"] == []


def test_qa_facility_reports_unknown_accessibility(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.FACILITY, facility_id="fac1")
    out = spatial_qa.answer(doc, intent, _perception(doc), "厕所在哪")
    assert out["grounded"] is True
    assert "无障碍条件未知" in out["speech"]
    assert out["focus_space_id"] == "B"


def test_qa_current_includes_disclaimer(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.CURRENT)
    out = spatial_qa.answer(doc, intent, _perception(doc), "我在哪里")
    assert out["grounded"] is True
    assert "不能用于真实现场安全导航" in out["speech"]


# ---------------------------------------------------------------------------
# F01（S2-04 审查报告）：查询目标不得冒充观察者当前位置
# ---------------------------------------------------------------------------


def test_describe_other_space_never_says_you_are_there(doc: MapDocument) -> None:
    """观察者站在 A，问「B 在哪里」→ 答复不得出现「你现在位于B」。"""
    intent = QaIntentResult(intent=QaIntent.DESCRIBE, space_id="B")
    out = spatial_qa.answer(doc, intent, _perception(doc), "B 在哪里")
    assert out["grounded"] is True
    assert out["perspective"] == "target"
    assert out["observer_space_id"] == "A"
    assert "你现在位于B" not in out["speech"]
    assert out["speech"].startswith("目标空间为B")
    # 必须同时说明观察者真实位置
    assert "你当前所在位置是A" in out["speech"]


def test_describe_own_space_keeps_second_person(doc: MapDocument) -> None:
    """问的就是自己所在空间时，仍然用第二人称「你现在位于」。"""
    intent = QaIntentResult(intent=QaIntent.DESCRIBE, space_id="A")
    out = spatial_qa.answer(doc, intent, _perception(doc), "我这边是什么地方")
    assert out["grounded"] is True
    assert out["perspective"] == "self"
    assert out["speech"].startswith("你现在位于A")


def test_narrate_target_perspective_requires_here_name() -> None:
    """target 视角必须显式给出观察者真实位置，否则不得输出「你现在位于」。"""
    d = _doc([_connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0))])
    p = dict(sensory.perceive(d, sensory.Observer(space_id="B", heading=0.0)))
    p["here_space_name"] = "A"
    text = sensory.narrate(p, "full", "target")
    assert text.startswith("目标空间为B")
    assert "你当前所在位置是A" in text
    assert "你现在位于" not in text


def test_qa_neighbors_of_other_space_states_perspective(doc: MapDocument) -> None:
    intent = QaIntentResult(intent=QaIntent.NEIGHBORS, space_id="B")
    out = spatial_qa.answer(doc, intent, _perception(doc), "B 旁边能去哪")
    assert out["grounded"] is True
    assert out["perspective"] == "target"
    assert "你当前所在位置是A" in out["speech"]


def test_qa_facility_list_of_other_space_states_perspective(doc: MapDocument) -> None:
    """「B 里有哪些设施」不得把 B 说成观察者所在位置。"""
    intent = QaIntentResult(intent=QaIntent.FACILITY, facility_id=None, space_id="B")
    out = spatial_qa.answer(doc, intent, _perception(doc), "B 里有哪些设施")
    assert out["grounded"] is True
    assert "你现在位于" not in out["speech"]
    assert "坐便器" in out["speech"]


# ---------------------------------------------------------------------------
# F02（S2-04 审查报告）：候选连通 ≠ 已核验通行；不可达原因必须分类
# ---------------------------------------------------------------------------


def test_path_unreachable_kind_is_candidate_gap(doc: MapDocument) -> None:
    """C 只与 B 有 traversable=None 的连接体 → 候选图未找到路径，不是"已核验拓扑不可达"。"""
    rep = sensory.rehearse(doc, "A", "C")
    assert rep["possible"] is False
    assert rep["unreachable_kind"] == "no_candidate_path"
    assert "已核验可通行的拓扑" not in rep["reason"]
    assert rep["edge_states"]["verified"] == 0
    assert rep["edge_states"]["candidate_only"] == 1
    assert rep["edge_states"]["unknown"] == 1


def test_path_unreachable_kind_is_no_connector_link() -> None:
    """两个空间之间连登记连接体都没有 → 结构分离，原因必须与"不可通行"区分。"""
    d = _doc([_connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0))])
    rep = sensory.rehearse(d, "A", "C")
    assert rep["unreachable_kind"] == "no_connector_link"


def test_path_unreachable_kind_is_confirmed_impassable() -> None:
    """路径被明确 traversable=False 的连接体阻断 → 确认不可通行。"""
    d = _doc(
        [
            _connector("cAB", "A", "B", True, position=Point(x=100.0, y=50.0)),
            _connector("cBC", "B", "C", False, position=Point(x=200.0, y=50.0)),
        ]
    )
    rep = sensory.rehearse(d, "A", "C")
    assert rep["unreachable_kind"] == "confirmed_impassable"
    assert rep["edge_states"]["impassable"] == 1


def test_path_reports_verified_and_unverified_hops_separately() -> None:
    """混合路径：一段已核验、一段未核验 → 必须逐跳区分，不得整体称已核验。"""
    d = _doc(
        [
            _connector(
                "cAB", "A", "B", True, VerificationStatus.VERIFIED,
                position=Point(x=100.0, y=50.0),
            ),
            _connector("cBC", "B", "C", True, position=Point(x=200.0, y=50.0)),
        ]
    )
    rep = sensory.rehearse(d, "A", "C")
    assert rep["possible"] is True
    assert rep["confidence"] == "unverified"
    assert rep["hops"] == 2
    assert rep["verified_hops"] == 1
    assert rep["unverified_hops"] == 1


def test_qa_path_unreachable_speech_states_edge_counts(doc: MapDocument) -> None:
    """已核验连接为 0 条时，答复不得声称"在已核验可通行的拓扑中不可达"。"""
    intent = QaIntentResult(intent=QaIntent.PATH, to_space_id="C")
    out = spatial_qa.answer(doc, intent, _perception(doc), "怎么走到 C")
    assert out["grounded"] is True
    assert "已核验可通行的拓扑" not in out["speech"]
    assert "已核验 0 条" in out["speech"]
    assert "候选未核验 1 条" in out["speech"]


# ---------------------------------------------------------------------------
# 真实数据（a01）回归
# ---------------------------------------------------------------------------


def test_a01_windows_are_never_movable() -> None:
    if not any(m["id"] == "a01" for m in maps_store.list_maps()):
        pytest.skip("公开版不含 A01 原始案例")
    doc = maps_store.get_map("a01")
    window_ids = {"poly_040", "poly_043", "poly_046"}
    connector_ids = {c.id for c in doc.connectors}
    assert not (window_ids & connector_ids), "窗户绝不能成为连接体"
    for s in doc.spaces:
        p = sensory.perceive(doc, sensory.Observer(space_id=s.id))
        for lm in p["landmarks"]:
            assert not any(w in lm["connector_id"] for w in window_ids)


def test_a01_isolated_room_has_no_exits() -> None:
    if not any(m["id"] == "a01" for m in maps_store.list_maps()):
        pytest.skip("公开版不含 A01 原始案例")
    doc = maps_store.get_map("a01")
    p = sensory.perceive(doc, sensory.Observer(space_id="room_01"))
    assert p["landmarks"] == []
    assert p["available_directions"] == {
        "forward": None,
        "right": None,
        "back": None,
        "left": None,
    }
    assert "无法从这里移动" in sensory.narrate(p, "full") or "没有" in sensory.narrate(p, "full")


def test_a01_no_meters_anywhere() -> None:
    if not any(m["id"] == "a01" for m in maps_store.list_maps()):
        pytest.skip("公开版不含 A01 原始案例")
    doc = maps_store.get_map("a01")
    for s in doc.spaces:
        p = sensory.perceive(doc, sensory.Observer(space_id=s.id))
        assert p["has_scale"] is False
        assert all(lm["distance_m"] is None for lm in p["landmarks"])
        assert all(f["distance_m"] is None for f in p["facilities"])
        assert "米" not in sensory.narrate(p, "full").replace("不是米", "")
