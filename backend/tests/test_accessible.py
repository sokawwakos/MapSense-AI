"""P04 无障碍表达转换与触觉导出的回归测试。

红线口径（与 ACCEPTANCE_CRITERIA 第 13 条一致）：
- 无障碍表达必须真正改变信息组织，不得只是换背景色；
- 窗户不得作为通行连接出现在无障碍表达中；
- 无比例尺不得输出真实米制尺寸；
- 未核验连接必须显式区分，不得被读成可通行；
- 触觉地图必须提供可导出的设计成果。
"""

from __future__ import annotations

import pytest

from backend.app.spatial.accessible import (
    PROFILES,
    PROFILE_LABELS,
    simplify_polygon,
    transform_map,
)
from backend.app.spatial.braille import text_to_braille
from backend.app.spatial.geometry import polygon_area, ring_max_deviation
from backend.app.spatial.model import Point
from backend.app.spatial.tactile_export import export_tactile_stl, export_tactile_svg


def _pts(*xy: tuple[float, float]) -> list[Point]:
    return [Point(x=float(x), y=float(y)) for x, y in xy]


@pytest.fixture(scope="module")
def a01():
    from backend.app.spatial import maps_store

    if not any(m["id"] == "a01" for m in maps_store.list_maps()):
        pytest.skip("公开版不含 A01 原始案例")
    return maps_store.get_map("a01")


def _types(plan) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in plan.elements:
        out[e["type"]] = out.get(e["type"], 0) + 1
    return out


# ---------------------------------------------------------------------------
# 盲文转写
# ---------------------------------------------------------------------------


def test_braille_latin_and_digits():
    r = text_to_braille("Kitchen")
    assert r["supported"] and r["braille"] == "⠅⠊⠞⠉⠓⠑⠝"
    d = text_to_braille("Hallway 2")
    assert d["supported"] and "⠼⠃" in d["braille"]


def test_braille_chinese_is_not_fabricated():
    r = text_to_braille("阅览区")
    assert not r["supported"]
    assert not r["braille"]
    assert r["note"]


# ---------------------------------------------------------------------------
# 五种表达：信息组织真的不同
# ---------------------------------------------------------------------------


def test_all_profiles_build(a01):
    for p in PROFILES:
        plan = transform_map(a01, p)
        assert plan.label == PROFILE_LABELS[p]
        assert plan.counts["spaces"] == 8
        assert plan.elements


def test_profiles_differ_in_element_sets(a01):
    std = _types(transform_map(a01, "standard"))
    simp = _types(transform_map(a01, "simplified"))
    tact = _types(transform_map(a01, "tactile"))
    # 简化表达丢弃全部墙体
    assert std.get("wall", 0) > 0 and simp.get("wall", 0) == 0
    # 触觉表达丢弃设施点（指尖无法分辨小符号）
    assert std.get("facility", 0) > 0 and tact.get("facility", 0) == 0
    # 非标准表达剔除窗户
    assert std["opening"] > simp["opening"]


def test_windows_are_not_passable_connections(a01):
    for p in PROFILES:
        plan = transform_map(a01, p)
        for e in plan.elements:
            if e["type"] == "connector":
                assert e["kind"] != "window"


def test_connector_states_are_explicit(a01):
    """A01 的连接体全部来自 AI 且未人工核验，必须标为 unverified 而非 verified。"""
    plan = transform_map(a01, "standard")
    conns = [e for e in plan.elements if e["type"] == "connector"]
    assert conns
    assert {e["state"] for e in conns} == {"unverified"}
    for e in conns:
        assert e["symbol"]


def test_large_print_hides_unknown_connections(a01):
    plan = transform_map(a01, "large_print")
    for e in plan.elements:
        if e["type"] == "connector":
            assert e["state"] != "unknown"


def test_large_print_font_is_materially_larger(a01):
    def max_font(profile: str) -> float:
        plan = transform_map(a01, profile)
        return max((e["font_size"] for e in plan.elements if e["type"] == "label"), default=0.0)

    assert max_font("large_print") > max_font("standard") * 1.5


def test_no_scale_means_no_metric_values(a01):
    for p in PROFILES:
        plan = transform_map(a01, p)
        assert not plan.has_scale
        assert plan.meters_per_unit is None
        for item in plan.nonvisual:
            assert item.get("area_m2") is None


def test_tactile_spec_present(a01):
    plan = transform_map(a01, "tactile")
    assert plan.tactile is not None
    assert plan.tactile["scale_is_real"] is False
    assert plan.tactile["min_feature"]["raised_line_height_mm"] >= 0.3
    assert plan.legend


# ---------------------------------------------------------------------------
# 触觉导出
# ---------------------------------------------------------------------------


def test_tactile_svg_is_mm_sheet_with_braille_dots(a01):
    plan = transform_map(a01, "tactile")
    svg = export_tactile_svg(plan)
    assert svg.startswith("<svg")
    assert 'width="210mm"' in svg and 'height="297mm"' in svg
    assert "<circle" in svg  # 盲文画成真实凸点，不依赖字体
    assert "不得用于现场施工或导航" in svg


def test_only_tactile_profile_exports_svg(a01):
    plan = transform_map(a01, "standard")
    with pytest.raises(ValueError):
        export_tactile_svg(plan)


def test_tactile_stl_is_closed_ascii_solid(a01):
    plan = transform_map(a01, "tactile")
    stl, meta = export_tactile_stl(plan)
    text = stl.decode("ascii")
    name = text.split()[1]
    assert text.startswith("solid ")
    assert text.rstrip().endswith(f"endsolid {name}")
    assert text.count("facet normal") == meta["triangle_count"]
    assert meta["scale_is_real"] is False
    assert meta["bounding_box_mm"][2] > 0


# ---------------------------------------------------------------------------
# 简化：受容差约束，不得改变形状结论（2026-12-01 体验审查 F01）
# ---------------------------------------------------------------------------


def test_simplify_drops_collinear_midpoint_only():
    """长直边上的冗余中点可以删，矩形四角必须保留。"""
    ring = _pts(
        (0, 0), (50, 0), (100, 0), (100, 100), (50, 100), (0, 100)
    )
    out, rep = simplify_polygon(ring, 0.02)
    assert len(out) == 4
    assert rep["fallback"] is False
    assert abs(rep["area_change_pct"]) <= 5.0
    assert set((p.x, p.y) for p in out) == {(0, 0), (100, 0), (100, 100), (0, 100)}


def test_simplify_keeps_l_shaped_corner():
    """L 形的凹角是形状结论，删掉就会把两个房间读成一个。"""
    ring = _pts((0, 0), (100, 0), (100, 40), (60, 40), (60, 100), (0, 100))
    out, rep = simplify_polygon(ring, 0.02)
    assert (60, 40) in {(p.x, p.y) for p in out}
    assert (60, 100) in {(p.x, p.y) for p in out}
    assert rep["fallback"] is False
    assert abs(polygon_area(out) - polygon_area(ring)) / polygon_area(ring) <= 0.05


def test_simplify_respects_area_and_deviation_bounds():
    """任何简化都必须落在声明的容差与面积上限内。"""
    ring = _pts(
        (0, 0), (40, 0), (80, 0), (120, 0), (120, 30), (120, 90),
        (80, 90), (30, 90), (0, 90), (0, 45),
    )
    out, rep = simplify_polygon(ring, 0.02, max_area_change=0.05)
    assert rep["fallback"] is False
    assert rep["max_deviation_units"] <= rep["tolerance_units"] + 1e-6
    assert abs(rep["area_change_pct"]) <= 5.0
    assert ring_max_deviation(out, ring) <= rep["tolerance_units"] + 1e-6


def test_simplify_protects_door_anchor():
    """门洞端点附近的顶点不得被抹掉，否则触觉图上门会消失或移位。"""
    ring = _pts((0, 0), (50, 0), (100, 0), (100, 100), (0, 100))
    anchor = Point(x=50.0, y=0.0)
    out, rep = simplify_polygon(ring, 0.02, anchors=[anchor])
    assert anchor in out
    assert rep["fallback"] is False


def test_a01_simplified_and_tactile_are_within_tolerance(a01):
    """A01 全图：简化/触觉表达不得再出现两位数百分比的面积失真。"""
    for profile in ("simplified", "tactile"):
        plan = transform_map(a01, profile)
        simp = plan.simplification
        assert simp is not None, profile
        assert simp["method"] == "tolerance_bounded_vertex_drop"
        assert simp["max_area_change_pct"] <= 5.0, profile
        assert simp["fallback_spaces"] == [], profile
        for sid, rep in simp["per_space"].items():
            assert rep["max_deviation_units"] <= rep["tolerance_units"] + 1e-6, (profile, sid)
        # 简化必须真的减少顶点，否则"简化表达"名不副实
        assert sum(r["vertices_before"] for r in simp["per_space"].values()) > sum(
            r["vertices_after"] for r in simp["per_space"].values()
        ), profile
        assert any("顶点抽稀受容差约束" in n for n in plan.notes)


def test_standard_profile_has_no_simplification(a01):
    plan = transform_map(a01, "standard")
    assert plan.simplification is None
