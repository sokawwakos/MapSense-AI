"""空间拓扑模块（backend/app/spatial/topology.py）自动化测试。

覆盖：拓扑图构建、BFS 路径查询（traversable=None 排除、无障碍过滤）、
一致性检查（重叠/自环/跨层/未核验）、空间关系描述（距离/方位/相邻/连通）。
"""

from __future__ import annotations

import pytest

from backend.app.spatial.model import ConnectorKind, VerificationStatus
from backend.app.spatial.topology import (
    build_topology,
    check_consistency,
    describe_relation,
    find_path,
)
from testdata import make_connector, make_doc, make_facility, make_floor, make_space


# ---------- 拓扑图构建 ----------

def test_build_topology_nodes_and_edges(base_doc):
    g = build_topology(base_doc)
    assert set(g.nodes) == {"s_a", "s_b", "s_c", "s_d"}
    assert len(g.edges) == 3
    assert g.neighbors("s_a") == ["s_b", "s_c"]  # c3 的 s_b→s_d 不可用（traversable=None）
    assert g.neighbors("s_b") == ["s_a"]
    assert g.neighbors("s_b", only_traversable=False) == ["s_a", "s_d"]


# ---------- 路径查询 ----------

def test_find_path_basic(base_doc):
    g = build_topology(base_doc)
    r = find_path(g, "s_a", "s_c")
    assert r.found is True
    assert r.space_ids == ["s_a", "s_c"]
    assert r.connector_ids == ["c2"]
    assert r.hops == 1


def test_find_path_excludes_unknown_traversable(base_doc):
    g = build_topology(base_doc)
    r = find_path(g, "s_a", "s_d")
    assert r.found is False
    assert "不可达" in (r.reason or "")


def test_find_path_same_node(base_doc):
    g = build_topology(base_doc)
    r = find_path(g, "s_a", "s_a")
    assert r.found is True and r.hops == 0 and r.space_ids == ["s_a"]


def test_find_path_missing_node(base_doc):
    g = build_topology(base_doc)
    r = find_path(g, "s_a", "nope")
    assert r.found is False
    assert "不存在" in (r.reason or "")


def test_find_path_require_accessible(base_doc):
    g = build_topology(base_doc)
    # s_a→s_c 的 c2 无障碍未知，要求无障碍时应不可达
    r = find_path(g, "s_a", "s_c", require_accessible=True)
    assert r.found is False
    # s_a→s_b 的 c1 无障碍已核验
    r2 = find_path(g, "s_a", "s_b", require_accessible=True)
    assert r2.found is True and r2.connector_ids == ["c1"]


# ---------- 一致性检查 ----------

def test_check_consistency_flags_unverified_facility(base_doc):
    issues = check_consistency(base_doc)
    codes = {i.code for i in issues}
    assert "UNVERIFIED_ACCESSIBLE" in codes  # f2：accessible=True 但 AI_PROPOSED
    assert "UNVERIFIED_TRAVERSABLE" not in codes  # c1/c2 已核验
    assert "SPACE_OVERLAP" not in codes
    assert "CONNECTOR_SELF_LOOP" not in codes


def test_check_consistency_detects_overlap():
    doc = make_doc(
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s2", [(2, 2), (6, 2), (6, 6), (2, 6)]),  # 与 s1 重叠
        ],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "SPACE_OVERLAP" in codes


def test_check_consistency_ignores_shared_wall():
    doc = make_doc(
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s2", [(4, 0), (8, 0), (8, 4), (4, 4)]),  # 共墙，正常
        ],
    )
    assert check_consistency(doc) == []


def test_check_consistency_detects_self_loop():
    doc = make_doc(
        spaces=[make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)])],
        connectors=[make_connector("c1", "s1", "s1")],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "CONNECTOR_SELF_LOOP" in codes


def test_check_consistency_detects_cross_floor_door():
    doc = make_doc(
        floors=[make_floor("f1"), make_floor("f2", level=1)],
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)], floor_id="f1"),
            make_space("s2", [(0, 0), (4, 0), (4, 4), (0, 4)], floor_id="f2"),
        ],
        connectors=[make_connector("c1", "s1", "s2", kind=ConnectorKind.DOOR, floor_id="f1")],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "CROSS_FLOOR_CONNECTOR" in codes


def test_check_consistency_allows_cross_floor_stair():
    doc = make_doc(
        floors=[make_floor("f1"), make_floor("f2", level=1)],
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)], floor_id="f1"),
            make_space("s2", [(0, 0), (4, 0), (4, 4), (0, 4)], floor_id="f2"),
        ],
        connectors=[make_connector("c1", "s1", "s2", kind=ConnectorKind.STAIR, floor_id="f1")],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "CROSS_FLOOR_CONNECTOR" not in codes


def test_check_consistency_flags_unverified_traversable():
    doc = make_doc(
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s2", [(4, 0), (8, 0), (8, 4), (4, 4)]),
        ],
        connectors=[
            make_connector(
                "c1", "s1", "s2",
                traversable=True,
                verification=VerificationStatus.AI_PROPOSED,
            )
        ],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "UNVERIFIED_TRAVERSABLE" in codes


def test_check_consistency_flags_degenerate_geometry():
    doc = make_doc(
        spaces=[
            make_space("s1", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s2", [(0, 0), (1, 0), (2, 0)]),  # 面积 0
        ],
    )
    codes = {i.code for i in check_consistency(doc)}
    assert "DEGENERATE_GEOMETRY" in codes


# ---------- 空间关系描述 ----------

def test_describe_relation_adjacent_and_connected(base_doc):
    rel = describe_relation(base_doc, "s_a", "s_b")
    assert rel.adjacent is True
    assert rel.shared_boundary == pytest.approx(4.0)
    assert rel.connected is True
    assert rel.path_hops == 1
    # 形心 (2,2)→(6,2)：4 px × 0.5 m/px
    assert rel.straight_distance == pytest.approx(4.0)
    assert rel.straight_distance_m == pytest.approx(2.0)
    assert rel.bearing == pytest.approx(90.0)  # y 向下时 +x 仍是东
    # F04：北向未声明时不得输出罗盘方位，只能给图纸相对方位
    assert rel.compass == "图的右方"
    assert rel.direction_reference == "map_up"
    assert rel.note is not None and "北向" in rel.note


def test_describe_relation_compass_only_with_true_north():
    doc = make_doc(
        spaces=[
            make_space("s_a", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s_b", [(4, 0), (8, 0), (8, 4), (4, 4)]),
        ],
        connectors=[make_connector("c_ab", "s_a", "s_b")],
        north_reference="true_north",
    )
    rel = describe_relation(doc, "s_a", "s_b")
    assert rel.compass == "东"
    assert rel.direction_reference == "true_north"
    assert rel.note is None


def test_describe_relation_without_scale(base_doc):
    doc = make_doc(
        spaces=base_doc.spaces,
        connectors=base_doc.connectors,
        meters_per_unit=None,
    )
    rel = describe_relation(doc, "s_a", "s_b")
    assert rel.straight_distance_m is None
    assert rel.straight_distance == pytest.approx(4.0)
    assert rel.note is not None and "比例尺" in rel.note


def test_describe_relation_disconnected(base_doc):
    rel = describe_relation(base_doc, "s_a", "s_d")
    assert rel.connected is False
    assert rel.path_hops is None
    assert rel.adjacent is False


def test_describe_relation_missing_space_raises(base_doc):
    with pytest.raises(ValueError, match="空间不存在"):
        describe_relation(base_doc, "s_a", "nope")
