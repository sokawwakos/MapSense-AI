"""触觉地图导出：可交付的 SVG 设计文件与（条件性）STL 实体模型。

设计约束
--------
* SVG 以 **毫米** 为 viewBox 单位，1:1 打印即可作为触觉制版底图。
* 凸线用线宽分级 + 填充纹理 + 盲文点位三重编码，不依赖颜色。
* 图例、比例尺声明、核验状态与数据来源必须随图导出，
  否则脱离软件后无法判断可信度。
* STL 只在**坐标系有比例尺**时才输出真实尺寸；无比例尺时输出
  「等比缩放示意模型」，并在文件名与注释中明确标注，绝不伪装成真实尺寸模型。
"""

from __future__ import annotations

import math
from typing import Any

from shapely.geometry import Polygon

from .accessible import AccessiblePlan
from .mesh_repair import (
    VALIDITY_RULES,
    HeightField,
    disc_footprint,
    line_footprint,
    mesh_stats,
    mesh_validity,
)

# 触觉图配色（导出文件为单色，白底黑线，便于热敏/UV 凸起打印）
_INK = "#000000"
_PAPER = "#FFFFFF"
_FONT = "Arial, Helvetica, sans-serif"


def _fmt(v: float) -> str:
    return f"{v:.2f}".rstrip("0").rstrip(".")


def _points_str(pts: list[dict[str, float]], ox: float, oy: float, s: float) -> str:
    return " ".join(f"{_fmt(ox + p['x'] * s)},{_fmt(oy + p['y'] * s)}" for p in pts)


def _braille_cell_svg(
    x: float, y: float, text: str, dot_d: float, dot_gap: float, cell_gap: float
) -> tuple[str, float]:
    """把盲文文本画成**真实凸点圆**（不是字体，字体在无字库环境中不可靠）。

    返回 (svg 片段, 占用宽度 mm)。不可转写的文本返回空片段。
    """
    from .braille import text_to_braille

    res = text_to_braille(text)
    if not res["supported"]:
        return "", 0.0
    r = dot_d / 2
    parts: list[str] = []
    cx = x
    for cell in res["cells"]:  # type: ignore[union-attr]
        dots: list[int] = cell["dots"]  # type: ignore[assignment]
        for d in dots:
            col = 0 if d in (1, 2, 3) else 1
            row = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2}[d]
            parts.append(
                f'<circle cx="{_fmt(cx + col * dot_gap + r)}" '
                f'cy="{_fmt(y + row * dot_gap + r)}" r="{_fmt(r)}" fill="{_INK}"/>'
            )
        cx += cell_gap
    return "".join(parts), cx - x


def export_tactile_svg(plan: AccessiblePlan) -> str:
    """把 tactile 表达的 AccessiblePlan 渲染为毫米制 SVG 设计文件。"""
    if plan.profile != "tactile" or plan.tactile is None:
        raise ValueError("只有 tactile 表达可以导出触觉 SVG")

    spec = plan.tactile
    sheet = spec["sheet"]
    w_mm, h_mm, margin = sheet["width_mm"], sheet["height_mm"], sheet["margin_mm"]
    s = spec["scale_mm_per_unit"]
    bb = plan.bbox

    # 图头占位，地图区在图头之下
    header_h = 26.0
    footer_h = 30.0
    map_w = w_mm - 2 * margin
    map_h = h_mm - header_h - footer_h - margin
    # 地图区重新计算缩放，保证不越界
    bw = max(bb["x1"] - bb["x0"], 1e-9)
    bh = max(bb["y1"] - bb["y0"], 1e-9)
    s = min(map_w / bw, map_h / bh)
    ox = margin + (map_w - bw * s) / 2 - bb["x0"] * s
    oy = margin + header_h + (map_h - bh * s) / 2 - bb["y0"] * s

    dot_d = spec["min_feature"]["braille_dot_diameter_mm"]
    dot_gap = spec["min_feature"]["braille_dot_spacing_mm"]
    cell_gap = spec["min_feature"]["braille_cell_spacing_mm"]

    body: list[str] = []

    # --- defs：触觉纹理 ---------------------------------------------------
    body.append(
        "<defs>"
        f'<pattern id="hatch_h" width="2" height="2" patternUnits="userSpaceOnUse">'
        f'<line x1="0" y1="1" x2="2" y2="1" stroke="{_INK}" stroke-width="0.35"/></pattern>'
        f'<pattern id="hatch_v" width="2" height="2" patternUnits="userSpaceOnUse">'
        f'<line x1="1" y1="0" x2="1" y2="2" stroke="{_INK}" stroke-width="0.35"/></pattern>'
        f'<pattern id="dots" width="2.5" height="2.5" patternUnits="userSpaceOnUse">'
        f'<circle cx="1.25" cy="1.25" r="0.35" fill="{_INK}"/></pattern>'
        f'<pattern id="cross" width="2.4" height="2.4" patternUnits="userSpaceOnUse">'
        f'<path d="M0 0 L2.4 2.4 M2.4 0 L0 2.4" stroke="{_INK}" stroke-width="0.3"/></pattern>'
        "</defs>"
    )
    body.append(f'<rect width="{_fmt(w_mm)}" height="{_fmt(h_mm)}" fill="{_PAPER}"/>')
    body.append(
        f'<rect x="{_fmt(margin)}" y="{_fmt(margin)}" '
        f'width="{_fmt(w_mm - 2 * margin)}" height="{_fmt(h_mm - 2 * margin)}" '
        f'fill="none" stroke="{_INK}" stroke-width="0.3"/>'
    )

    # --- 图头 -------------------------------------------------------------
    y = margin + 6
    body.append(
        f'<text x="{_fmt(margin + 3)}" y="{_fmt(y)}" font-family="{_FONT}" '
        f'font-size="6" font-weight="bold" fill="{_INK}">MapSense AI 触觉地图 / '
        f'{_esc(plan.map_name)}</text>'
    )
    body.append(
        f'<text x="{_fmt(margin + 3)}" y="{_fmt(y + 6)}" font-family="{_FONT}" '
        f'font-size="3.4" fill="{_INK}">{_esc(_scale_line(plan))}</text>'
    )

    # --- 空间块（纹理填充 + 凸线边界）--------------------------------------
    for e in plan.elements:
        if e["type"] != "space":
            continue
        fill = e.get("hatch") or "none"
        fill_attr = f"url(#{fill})" if fill != "none" else "none"
        body.append(
            f'<polygon points="{_points_str(e["points"], ox, oy, s)}" '
            f'fill="{fill_attr}" stroke="{_INK}" '
            f'stroke-width="{_fmt(e.get("tactile_line_mm") or 0.5)}" stroke-linejoin="round"/>'
        )

    # --- 墙体（粗凸线）-----------------------------------------------------
    for e in plan.elements:
        if e["type"] != "wall":
            continue
        body.append(
            f'<polyline points="{_points_str(e["points"], ox, oy, s)}" fill="none" '
            f'stroke="{_INK}" stroke-width="{_fmt(e.get("tactile_line_mm") or 0.9)}" '
            f'stroke-linecap="round"/>'
        )

    # --- 门洞（凸圆点，指尖可寻）-------------------------------------------
    for e in plan.elements:
        if e["type"] != "opening":
            continue
        c = e["center"]
        r = max(1.1, (e["size_ratio"] or 0.015) * bw * s * 0.6)
        body.append(
            f'<circle cx="{_fmt(ox + c["x"] * s)}" cy="{_fmt(oy + c["y"] * s)}" '
            f'r="{_fmt(r)}" fill="{_PAPER}" stroke="{_INK}" stroke-width="0.6"/>'
        )

    # --- 连接体（实线=已核验，虚线=未核验，点线=未知）----------------------
    for e in plan.elements:
        if e["type"] != "connector" or not e.get("center"):
            continue
        a = next((x for x in plan.elements if x["type"] == "space" and x["id"] == e["from"]), None)
        b = next((x for x in plan.elements if x["type"] == "space" and x["id"] == e["to"]), None)
        if not a or not b:
            continue
        dash = {"verified": "none", "unverified": "2.2,1.6", "unknown": "0.8,1.4"}[e["state"]]
        body.append(
            f'<line x1="{_fmt(ox + a["centroid"]["x"] * s)}" '
            f'y1="{_fmt(oy + a["centroid"]["y"] * s)}" '
            f'x2="{_fmt(ox + b["centroid"]["x"] * s)}" '
            f'y2="{_fmt(oy + b["centroid"]["y"] * s)}" '
            f'stroke="{_INK}" stroke-width="0.45" stroke-dasharray="{dash}"/>'
        )

    # --- 盲文标签（真实凸点）----------------------------------------------
    for e in plan.elements:
        if e["type"] != "label":
            continue
        cx, cy = ox + e["x"] * s, oy + e["y"] * s
        total = wdt_placeholder(e["text"], cell_gap)
        frag, _used = _braille_cell_svg(cx - total / 2, cy + 2.0, e["text"], dot_d, dot_gap, cell_gap)
        if frag:
            body.append(frag)
        else:
            body.append(
                f'<text x="{_fmt(cx)}" y="{_fmt(cy + 3)}" font-family="{_FONT}" '
                f'font-size="3" fill="{_INK}" text-anchor="middle">'
                f'{_esc(e["text"])}（盲文未转写）</text>'
            )

    # --- 图例 -------------------------------------------------------------
    ly = h_mm - margin - footer_h + 6
    body.append(
        f'<text x="{_fmt(margin + 3)}" y="{_fmt(ly)}" font-family="{_FONT}" '
        f'font-size="3.6" font-weight="bold" fill="{_INK}">触觉图例</text>'
    )
    for i, item in enumerate(plan.legend[:7]):
        ix = margin + 3 + (i % 3) * 62
        iy = ly + 5 + (i // 3) * 5
        body.append(_legend_mark(item["symbol"], ix, iy))
        body.append(
            f'<text x="{_fmt(ix + 6)}" y="{_fmt(iy + 1.2)}" font-family="{_FONT}" '
            f'font-size="2.9" fill="{_INK}">{_esc(item["text"])}</text>'
        )

    # --- 页脚：可靠性声明（导出文件必须自带）--------------------------------
    fy = h_mm - margin - 1
    body.append(
        f'<text x="{_fmt(margin + 3)}" y="{_fmt(fy)}" font-family="{_FONT}" '
        f'font-size="2.8" fill="{_INK}">{_esc(_reliability_line(plan))}</text>'
    )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_fmt(w_mm)}mm" '
        f'height="{_fmt(h_mm)}mm" viewBox="0 0 {_fmt(w_mm)} {_fmt(h_mm)}">'
        f"<title>MapSense AI 触觉地图 · {_esc(plan.map_name)}</title>"
        + "".join(body)
        + "</svg>"
    )


def wdt_placeholder(text: str, cell_gap: float) -> float:
    """盲文串宽度估计（用于居中）。"""
    from .braille import text_to_braille

    res = text_to_braille(text)
    n = len(res["cells"]) if res["supported"] else max(len(text), 1)
    return n * cell_gap


def _esc(s: str) -> str:
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def _scale_line(plan: AccessiblePlan) -> str:
    if plan.has_scale and plan.meters_per_unit:
        return (
            f"比例尺已声明：1 坐标单位 = {plan.meters_per_unit} m；"
            "本图凸线尺寸可按真实尺寸换算"
        )
    return (
        "坐标系无比例尺：本图为等比缩放示意触觉图，"
        "不标注真实米制尺寸，不得用于现场施工或导航"
    )


def _reliability_line(plan: AccessiblePlan) -> str:
    real = "真实场所" if plan.is_real_place else "开发测试数据（非真实场所）"
    return (
        f"来源：{real} · 空间 {plan.counts.get('spaces', 0)} · "
        f"连接体 {plan.counts.get('connectors', 0)} · "
        "未核验连接体以虚线/点线表示，不作为通行承诺 · "
        "盲文为国际盲文 Grade 1，中文名称未转写"
    )


def _legend_mark(symbol: str, x: float, y: float) -> str:
    if symbol == "line_thick":
        return f'<line x1="{_fmt(x)}" y1="{_fmt(y)}" x2="{_fmt(x + 5)}" y2="{_fmt(y)}" stroke="{_INK}" stroke-width="0.9"/>'
    if symbol == "line_dash":
        return f'<line x1="{_fmt(x)}" y1="{_fmt(y)}" x2="{_fmt(x + 5)}" y2="{_fmt(y)}" stroke="{_INK}" stroke-width="0.5" stroke-dasharray="1.2,0.9"/>'
    if symbol == "dot":
        return f'<circle cx="{_fmt(x + 2.5)}" cy="{_fmt(y)}" r="1.1" fill="{_PAPER}" stroke="{_INK}" stroke-width="0.6"/>'
    if symbol in ("hatch_h", "hatch_v", "dots", "cross"):
        return f'<rect x="{_fmt(x)}" y="{_fmt(y - 2)}" width="5" height="4" fill="url(#{symbol})" stroke="{_INK}" stroke-width="0.3"/>'
    if symbol == "braille":
        return (
            f'<circle cx="{_fmt(x + 1)}" cy="{_fmt(y - 1)}" r="0.5" fill="{_INK}"/>'
            f'<circle cx="{_fmt(x + 1)}" cy="{_fmt(y + 1)}" r="0.5" fill="{_INK}"/>'
            f'<circle cx="{_fmt(x + 4)}" cy="{_fmt(y - 1)}" r="0.5" fill="{_INK}"/>'
        )
    return f'<rect x="{_fmt(x)}" y="{_fmt(y - 2)}" width="5" height="4" fill="none" stroke="{_INK}" stroke-width="0.4"/>'


# ---------------------------------------------------------------------------
# STL：把凸线挤出成实体
# ---------------------------------------------------------------------------


def export_tactile_stl(plan: AccessiblePlan) -> tuple[bytes, dict[str, Any]]:
    """生成 ASCII STL：底板 + 凸线墙 + 门洞凸点 + 盲文凸点。

    返回 (stl 字节, 元信息)。元信息中 ``scale_is_real`` 明确标注
    模型尺寸是否对应真实米制——无比例尺时为 False。
    """
    if plan.profile != "tactile" or plan.tactile is None:
        raise ValueError("只有 tactile 表达可以导出触觉 STL")

    spec = plan.tactile
    sheet = spec["sheet"]
    w_mm, h_mm, margin = sheet["width_mm"], sheet["height_mm"], sheet["margin_mm"]
    bb = plan.bbox
    header_h, footer_h = 26.0, 30.0
    map_w = w_mm - 2 * margin
    map_h = h_mm - header_h - footer_h - margin
    bw = max(bb["x1"] - bb["x0"], 1e-9)
    bh = max(bb["y1"] - bb["y0"], 1e-9)
    s = min(map_w / bw, map_h / bh)
    ox = margin + (map_w - bw * s) / 2 - bb["x0"] * s
    oy = margin + header_h + (map_h - bh * s) / 2 - bb["y0"] * s

    base_t = 1.2          # 底板厚 mm
    wall_h = 0.6          # 凸线高 mm
    z_line = base_t + wall_h          # 空间轮廓线 / 墙体凸线顶面
    z_open = z_line + 0.2             # 门洞凸点顶面
    z_braille = z_line + 0.3          # 盲文凸点顶面

    def mx(px: float) -> float:
        return ox + px * s

    def my(py_: float) -> float:
        return oy + py_ * s

    # F07：不再把底板/凸线/圆点当成互相穿插的独立棱柱，而是合成**单一阶梯高度场
    # 实体**。同一高度的共面重叠（相邻空间共用墙、折线分段搭接、凸台底面压在底板
    # 顶面上）在布尔并集里被合并掉，内部面一条都不输出，因此不再产生非二流形边。
    hf = HeightField(z0=0.0)

    # 底板
    base_rect = Polygon([(0, 0), (w_mm, 0), (w_mm, h_mm), (0, h_mm)])
    # F07：envelope = 底板矩形。所有凸台裁剪到制版范围内，既保证嵌套关系
    # V_0 ⊇ V_1 ⊇ ...（消除越界开边），也保证制版尺寸不超标。
    hf.set_envelope(base_rect)
    hf.add(base_rect, base_t, "base")

    # 空间边界凸线（闭合环 → 中空的边界带，不把房间填实）
    for e in plan.elements:
        if e["type"] != "space":
            continue
        pts = e["points"]
        if len(pts) < 3:
            continue
        ring = [(mx(p["x"]), my(p["y"])) for p in pts]
        ring.append(ring[0])
        hf.add(
            line_footprint(ring, e.get("tactile_line_mm") or 0.5),
            z_line,
            "space_line",
        )

    # 墙体凸线（整条折线一次缓冲，不做分段搭接）
    for e in plan.elements:
        if e["type"] != "wall":
            continue
        pts = e["points"]
        if len(pts) < 2:
            continue
        hf.add(
            line_footprint(
                [(mx(p["x"]), my(p["y"])) for p in pts],
                e.get("tactile_line_mm") or 0.9,
            ),
            z_line,
            "wall",
        )

    # F07：凸点圆心先夹到制版范围内，避免圆点被 envelope 裁成残缺形状
    # （裁剪是最后一道保险，正常标签布局本就不该越界）。
    def clamp_pt(px: float, py: float, rad: float) -> tuple[float, float]:
        return (
            min(max(px, margin + rad), w_mm - margin - rad),
            min(max(py, margin + rad), h_mm - margin - rad),
        )

    # 门洞凸点
    for e in plan.elements:
        if e["type"] != "opening":
            continue
        c = e["center"]
        dx, dy = clamp_pt(mx(c["x"]), my(c["y"]), 1.3)
        hf.add(disc_footprint(dx, dy, 1.3), z_open, "opening")

    # 盲文凸点
    mf = spec["min_feature"]
    r = mf["braille_dot_diameter_mm"] / 2
    from .braille import text_to_braille

    for e in plan.elements:
        if e["type"] != "label":
            continue
        res = text_to_braille(e["text"])
        if not res["supported"]:
            continue
        total = wdt_placeholder(e["text"], mf["braille_cell_spacing_mm"])
        # 整串盲文的实际占位：宽 total，高 2 行点位 + 一个点位直径
        block_w = total
        block_h = mf["braille_dot_spacing_mm"] * 2 + mf["braille_dot_diameter_mm"]
        cx = mx(e["x"]) - block_w / 2
        cy = my(e["y"]) + 2.0
        # 整串一起平移，不逐点裁剪，保证点位相对关系（读屏顺序）不失真
        cx = min(max(cx, margin + r), w_mm - margin - r - block_w)
        cy = min(max(cy, margin + r), h_mm - margin - r - block_h)
        for cell in res["cells"]:
            for d in cell["dots"]:
                col = 0 if d in (1, 2, 3) else 1
                row = {1: 0, 2: 1, 3: 2, 4: 0, 5: 1, 6: 2}[d]
                hf.add(
                    disc_footprint(
                        cx + col * mf["braille_dot_spacing_mm"] + r,
                        cy + row * mf["braille_dot_spacing_mm"] + r,
                        r,
                    ),
                    z_braille,
                    "braille",
                )
            cx += mf["braille_cell_spacing_mm"]

    verts, tris = hf.to_mesh()
    stats = mesh_stats(verts, tris)
    valid, blockers = mesh_validity(stats)

    lines = ["solid mapsense_tactile"]
    for a, b, c in tris:
        pa, pb, pc = verts[a], verts[b], verts[c]
        nrm = _normal([pa, pb, pc])
        lines.append(f" facet normal {nrm[0]:.5f} {nrm[1]:.5f} {nrm[2]:.5f}")
        lines.append("  outer loop")
        for q in (pa, pb, pc):
            # 顶点精度必须与网格焊接精度（COORD_DECIMALS）一致，
            # 否则下游读取器按坐标合并顶点时会得到不同的拓扑。
            lines.append(f"   vertex {q[0]:.6f} {q[1]:.6f} {q[2]:.6f}")
        lines.append("  endloop")
        lines.append(" endfacet")
    lines.append("endsolid mapsense_tactile")

    meta = {
        "units": "mm",
        "bounding_box_mm": [round(w_mm, 2), round(h_mm, 2), round(hf.top_height, 2)],
        "triangle_count": len(tris),
        "vertex_count": len(verts),
        "scale_mm_per_unit": round(s, 5),
        "scale_is_real": bool(spec["scale_is_real"]),
        # F07：几何自洽性指标如实上报。自交与切片器验证未实现，保持 unknown。
        "mesh_stats": stats,
        # F07：可证明的几何有效性判定。为 False 时不得作为有效实体模型交付。
        "mesh_valid": valid,
        "validity_blockers": blockers,
        "validity_rules": list(VALIDITY_RULES),
        "two_manifold_edges": stats["two_manifold_edges"],
        "non_manifold_edges": stats["non_manifold_edges"],
        "footprint_counts": hf.counts(),
        "note": (
            "模型尺寸可按真实米制换算"
            if spec["scale_is_real"]
            else "坐标系无比例尺：本 STL 为等比缩放示意模型，"
                 "毫米数值只是制版尺寸，不代表真实建筑尺寸"
        ),
        "braille_unsupported_labels": spec.get("braille_unsupported_labels", []),
    }
    return "\n".join(lines).encode("ascii"), meta


def _normal(pts: list[tuple[float, float, float]]) -> tuple[float, float, float]:
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = pts
    u = (bx - ax, by - ay, bz - az)
    v = (cx - ax, cy - ay, cz - az)
    n = (
        u[1] * v[2] - u[2] * v[1],
        u[2] * v[0] - u[0] * v[2],
        u[0] * v[1] - u[1] * v[0],
    )
    m = math.sqrt(sum(c * c for c in n)) or 1.0
    return (n[0] / m, n[1] / m, n[2] / m)

