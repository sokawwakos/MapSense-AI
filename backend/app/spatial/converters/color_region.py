"""色块地图解析引擎（P01 地图解析工作台的几何引擎）。

设计原则
--------
1. **确定性、可复现**：只做颜色分类 + 连通域 + 形态学 + 多边形逼近，
   不引入任何第三方权重、不训练模型、不使用随机数。同一张图永远得到同一结果。
2. **几何保真**：多边形逼近带容差上限，超过容差立即回退更小容差；
   逼近结果必须无自交、面积非零，否则判定为几何非法并记入问题清单。
3. **数据真实性**：
   - 无比例尺 ⇒ `meters_per_unit = None`，绝不输出米制距离；
   - 无指北针 ⇒ `north_reference = unknown`；
   - 颜色区域只能证明"存在一块同色区域"，不能证明房间用途，
     因此 `name = None`、`kind = unknown`，用途由语义层（AI）作为**提案**给出，
     核验状态一律 `ai_proposed`，等待人工确认。
4. **开口不猜类型**：色块之间的白色分隔带是"墙"，分隔带断开处是"开口"。
   图上没有门的符号证据，因此开口 `kind = unknown`，绝不标 `door`。
   为让拓扑链路可运行，`connectivity.derive_connectors` 的"非门"分支被扩展为
   "按几何证据推导、但核验状态保持未核验"（见 connectivity.py 说明）。

输入：一张彩色平面图（PNG/JPEG）。
输出：`ParseResult`（MapDocument + 统计 + 问题清单 + 调试栅格）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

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

# ---------------------------------------------------------------------------
# 参数（全部显式，便于复现与调参）
# ---------------------------------------------------------------------------

#: 参与调色板的最小像素占比
MIN_PALETTE_SHARE = 0.0015
#: 调色板颜色上限
MAX_PALETTE_COLORS = 12
#: 调色板去重：Lab 距离小于该值视为同一色
PALETTE_DEDUPE_DIST = 18.0
#: 像素归类到调色板色的最大 Lab 距离，超过即"未分类"
CLASSIFY_MAX_DIST = 22.0
#: 色块最小面积（像素），小于该值不作为空间
MIN_REGION_AREA = 700
#: 色块取块时**不做闭运算**：实测分隔带只有 1~2px 厚，任何 3x3 闭运算
#: 都会跨过墙把两侧房间粘成一块（实测：闭运算后 40389px 单块 vs 不闭运算
#: 17451 + 17078 两块）。因此色块只做"有界填孔"。
#: 色块内部允许填掉的最大孔洞面积（像素）——文字、图标造成的孤立空洞
REGION_HOLE_MAX_AREA = 500
#: 色块边界必须与分隔带贴合的最小像素数。0 表示这块颜色没有被任何墙围合
#: （例如图纸里画在广场内部的装饰性深浅色块），不能当作房间
MIN_BAND_EDGE_PX = 5
#: 墙带最小面积（像素）
MIN_WALL_AREA = 60
#: 多边形逼近容差（像素）与最大允许偏差
APPROX_EPSILONS = (1.2, 0.8, 0.5, 0.0)
MAX_APPROX_DEVIATION = 1.6
#: 开口最小面积（像素）
MIN_OPENING_AREA = 6
#: 开口沿墙方向的最大跨度（像素），超过视为"墙带断裂"而非开口
MAX_OPENING_SPAN = 46.0
#: 搜索两色块之间"无墙缺口"时的膨胀半径（像素）。
#: 必须与分隔带厚度同量级（实测中位厚度 1.9px）：太小找不到缺口，
#: 太大则两个房间之间的整条墙都被算进"无墙区"，把墙误判成开口。
OPENING_ZONE_DILATE = 2
#: 开口两端"被分隔带包围"的判定半径与最少像素数。
#: 真正的门洞是"墙断了"，两端必然还有墙；整片没有墙的是两块颜色直接相邻
#: （如图纸里画在广场上的色块），不是开口。
OPENING_FLANK_RADIUS = 7.0
OPENING_FLANK_MIN_PX = 3
#: 开口去重距离（像素）
OPENING_DEDUPE_DIST = 14.0
#: 建筑范围推断：彩色像素闭运算核 / 最小连通域面积
PAGE_CLOSE = 9
MIN_PAGE_COMPONENT = 3000
#: 结构色（图外底色/纸色）判据：该色像素中"属于接触图像边框的连通域"的比例下限。
#: 图外底色必然与图像四边连通；房间填充色被墙围在建筑内部，不会通到图外。
BORDER_STRUCTURE_SHARE = 0.5
#: 墨色（文字、图标、墙线）判据：无彩色（最大最小通道差）且暗。
#: 色块地图的语义由**彩色**承载；纯黑/近黑且无彩度的色只可能是文字、图标符号
#: 与墙线，不可能是房间填充色。这类色若被当作空间输出，会出现"图标多边形套在
#: 房间多边形里"的重叠：房间的外轮廓必然覆盖自己掩膜上的图标孔洞，于是任何贴着
#: 图标的探针同时命中两个空间 ⇒ SIDE_AMBIGUOUS ⇒ 拓扑边消失。
#: 实测分离：B02 墨色 #000000(max=0,spread=0) 与 #181810(max=24,spread=8)；
#: B02 最暗的房间填充色 #203048(max=72,spread=40) 必须留在阈值之外；
#: BLG01 最暗的色 max=160，不受该规则影响。
INK_MAX_CHANNEL_SPREAD = 24
INK_MAX_BRIGHTNESS = 32
#: 轮廓闭合笔画判据：区域多边形面积 / 区域实际像素面积 的上限。
#: 一圈闭合的描边（建筑外框、楼层轮廓线）其外轮廓逼近后会得到"整栋楼"大小的
#: 实心多边形，面积可达自身像素的数十倍。这样的多边形不是房间，若作为空间输出，
#: 会与楼内所有真实房间重叠，使任何开口两侧都命中多个空间 ⇒ 拓扑全灭。
#: 实测分离清晰：武大 B02 各层外框 5.6~73.7，真实房间最大 2.9，BLG01 最大 1.08。
OUTLINE_POLY_FIDELITY_MAX = 4.0
#: 同时要求"多边形比自身像素多吞掉的面积"下限，避免把小面积噪声误判为轮廓。
OUTLINE_EXCESS_MIN_PX = 20000
#: 斜纹（楼梯）检测参数
HATCH_MIN_AREA = 250
HATCH_MIN_STROKE_RATIO = 0.22
HATCH_MIN_ANGLE_SPREAD = 12.0


# ---------------------------------------------------------------------------
# 结果容器
# ---------------------------------------------------------------------------


@dataclass
class RegionInfo:
    """一个色块区域（候选空间）。"""

    id: str
    comp_id: int
    palette_index: int
    color_hex: str
    area_px: float
    bbox: tuple[int, int, int, int]  # x, y, w, h
    centroid: tuple[float, float]
    ring: list[Point]
    deviation: float
    epsilon: float
    mask: np.ndarray
    #: 与分隔带贴合的边界像素数（0 = 没有被任何墙围合，不是房间）
    band_edge_px: int = 0
    is_page: bool = False

    @property
    def width(self) -> int:
        return self.bbox[2]

    @property
    def height(self) -> int:
        return self.bbox[3]


@dataclass
class WallInfo:
    """一条分隔带（候选墙）。"""

    id: str
    comp_id: int
    area_px: float
    bbox: tuple[int, int, int, int]
    ring: list[Point]
    deviation: float
    mask: np.ndarray


@dataclass
class OpeningInfo:
    """两个色块之间、分隔带断开处形成的开口。"""

    id: str
    space_a: str
    space_b: str
    wall_id: str | None
    centroid: tuple[float, float]
    area_px: float
    span_px: float
    ring: list[Point]
    evidence: str
    #: 开口同时归属的全部墙体 id（按贴合像素数从多到少）。
    #: 分隔带在图上常连成一整片，一个门洞会同时贴住多片墙；
    #: 拓扑推导只需要"其中一片墙能定出走向"，因此保留全部候选而不是猜一片。
    wall_ids: list[str] = field(default_factory=list)


@dataclass
class ParseIssue:
    code: str
    message: str
    refs: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "refs": self.refs}


@dataclass
class ParseResult:
    """解析结果：文档 + 统计 + 问题清单 + 调试栅格。"""

    document: MapDocument | None
    width: int
    height: int
    palette: list[dict[str, Any]]
    regions: list[RegionInfo]
    walls: list[WallInfo]
    openings: list[OpeningInfo]
    stats: dict[str, Any]
    issues: list[ParseIssue]
    debug: dict[str, np.ndarray] = field(default_factory=dict)

    def problem_dict(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "stats": self.stats,
            "palette": self.palette,
            "problems": [i.to_dict() for i in self.issues],
        }


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------


def _hex(bgr: np.ndarray) -> str:
    return "#{:02X}{:02X}{:02X}".format(int(bgr[2]), int(bgr[1]), int(bgr[0]))


def _fill_holes(mask: np.ndarray) -> np.ndarray:
    """填充孔洞（保留外轮廓内部全部为前景）。"""
    h, w = mask.shape
    flood = mask.copy()
    cv2.floodFill(flood, None, (0, 0), 255)
    inv = cv2.bitwise_not(flood)
    return cv2.bitwise_or(mask, inv)


def _close(mask: np.ndarray, ksize: int = 3) -> np.ndarray:
    if ksize <= 1:
        return mask
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (ksize, ksize))
    return cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel)


def _dilate(mask: np.ndarray, ksize: int) -> np.ndarray:
    if ksize <= 0:
        return mask
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (ksize, ksize))
    return cv2.dilate(mask, kernel)


def _ring_to_mask(ring: list[Point], shape: tuple[int, int]) -> np.ndarray:
    """把多边形环栅格化为掩膜（用于把矢量结果与栅格证据对齐）。"""
    mask = np.zeros(shape, dtype=np.uint8)
    if len(ring) < 3:
        return mask
    pts = np.array(
        [[round(p.x), round(p.y)] for p in ring],
        dtype=np.int32,
    ).reshape(-1, 1, 2)
    cv2.fillPoly(mask, [pts], 255)
    return mask


def _contour_to_ring(contour: np.ndarray) -> list[Point]:
    return [Point(x=float(p[0]), y=float(p[1])) for p in contour.reshape(-1, 2)]


def _approx_ring(
    contour: np.ndarray,
    *,
    epsilons: tuple[float, ...] = APPROX_EPSILONS,
    max_deviation: float = MAX_APPROX_DEVIATION,
) -> tuple[list[Point], float, float]:
    """多边形逼近：在偏差容差内取最少顶点。

    返回 (环, 实际最大偏差, 使用的容差)。找不到合法结果时抛 ValueError。
    """
    original = _contour_to_ring(contour)
    if len(original) < 3:
        raise ValueError("轮廓顶点不足")
    last_err: Exception | None = None
    for eps in epsilons:
        if eps <= 0:
            approx = original
        else:
            approx = _contour_to_ring(cv2.approxPolyDP(contour, eps, True))
        ring = _dedupe(approx)
        if len(ring) < 3:
            last_err = ValueError("退化多边形（顶点 < 3）")
            continue
        if _area(ring) <= 0:
            last_err = ValueError("退化多边形（面积为 0）")
            continue
        if _self_intersects(ring):
            last_err = ValueError("自交多边形")
            continue
        dev = _max_deviation(original, ring)
        if dev > max_deviation:
            last_err = ValueError(f"逼近偏差 {dev:.2f}px 超过容差 {max_deviation}px")
            continue
        return ring, dev, eps
    raise ValueError(last_err.args[0] if last_err else "逼近失败")


def _dedupe(points: list[Point], tol: float = 0.5) -> list[Point]:
    out: list[Point] = []
    for p in points:
        if out and math.hypot(p.x - out[-1].x, p.y - out[-1].y) <= tol:
            continue
        out.append(Point(x=p.x, y=p.y))
    while len(out) > 1 and math.hypot(out[0].x - out[-1].x, out[0].y - out[-1].y) <= tol:
        out.pop()
    return out


def _area(points: list[Point]) -> float:
    n = len(points)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        p, q = points[i], points[(i + 1) % n]
        s += p.x * q.y - q.x * p.y
    return abs(s) / 2.0


def _centroid(points: list[Point]) -> tuple[float, float]:
    n = len(points)
    if n < 3:
        return (
            sum(p.x for p in points) / max(n, 1),
            sum(p.y for p in points) / max(n, 1),
        )
    a2 = cx = cy = 0.0
    for i in range(n):
        p, q = points[i], points[(i + 1) % n]
        cross = p.x * q.y - q.x * p.y
        a2 += cross
        cx += (p.x + q.x) * cross
        cy += (p.y + q.y) * cross
    if abs(a2) < 1e-12:
        return (sum(p.x for p in points) / n, sum(p.y for p in points) / n)
    return (cx / (3.0 * a2), cy / (3.0 * a2))


def _seg_point_distance(p: Point, a: Point, b: Point) -> float:
    vx, vy = b.x - a.x, b.y - a.y
    wx, wy = p.x - a.x, p.y - a.y
    len2 = vx * vx + vy * vy
    if len2 <= 1e-12:
        return math.hypot(wx, wy)
    t = max(0.0, min(1.0, (wx * vx + wy * vy) / len2))
    return math.hypot(p.x - (a.x + t * vx), p.y - (a.y + t * vy))


def _max_deviation(a: list[Point], b: list[Point]) -> float:
    """两个闭合环之间的最大边界偏差（顶点到对方边界的最大距离）。

    必须按"点到边"计算：轮廓点密集时，若按"点到对方每条边"取最大，
    会把远离某条长边的顶点也算进来，得到与形状无关的巨大假偏差。
    """
    return max(
        _ring_point_distance(a, b),
        _ring_point_distance(b, a),
    )


def _ring_point_distance(ring: list[Point], pts: list[Point]) -> float:
    n = len(ring)
    if n < 2:
        return math.inf
    closed = n >= 3
    edges = n if closed else n - 1
    return max(
        min(
            _seg_point_distance(p, ring[i], ring[(i + 1) % n])
            for i in range(edges)
        )
        for p in pts
    )


def _orient(a: Point, b: Point, c: Point) -> float:
    return (b.x - a.x) * (c.y - a.y) - (b.y - a.y) * (c.x - a.x)


def _seg_intersect(p1: Point, p2: Point, p3: Point, p4: Point) -> bool:
    d1, d2 = _orient(p3, p4, p1), _orient(p3, p4, p2)
    d3, d4 = _orient(p1, p2, p3), _orient(p1, p2, p4)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return True
    return False


def _self_intersects(ring: list[Point]) -> bool:
    n = len(ring)
    if n < 4:
        return False
    for i in range(n):
        a1, a2 = ring[i], ring[(i + 1) % n]
        for j in range(i + 1, n):
            if j == i or (j + 1) % n == i or (i + 1) % n == j:
                continue
            if _seg_intersect(a1, a2, ring[j], ring[(j + 1) % n]):
                return True
    return False


# ---------------------------------------------------------------------------
# 第 1 步：调色板与像素分类
# ---------------------------------------------------------------------------


def build_palette(img: np.ndarray) -> list[dict[str, Any]]:
    """从图像直方图取主色，并在 Lab 空间去重。"""
    total = img.shape[0] * img.shape[1]
    q = (img // 8 * 8).astype(np.uint8)
    keys = (q[:, :, 0].astype(np.int32) | (q[:, :, 1].astype(np.int32) << 8)
            | (q[:, :, 2].astype(np.int32) << 16))
    flat = keys.reshape(-1)
    values, counts = np.unique(flat, return_counts=True)
    order = np.argsort(-counts)

    palette: list[dict[str, Any]] = []
    lab_cache: list[np.ndarray] = []
    for idx in order:
        share = counts[idx] / total
        if share < MIN_PALETTE_SHARE:
            break
        key = int(values[idx])
        bgr = np.array([key & 0xFF, (key >> 8) & 0xFF, (key >> 16) & 0xFF], dtype=np.uint8)
        lab = cv2.cvtColor(bgr.reshape(1, 1, 3), cv2.COLOR_BGR2LAB).reshape(3).astype(np.float64)
        if any(float(np.linalg.norm(lab - c)) < PALETTE_DEDUPE_DIST for c in lab_cache):
            continue
        lab_cache.append(lab)
        palette.append(
            {
                "index": len(palette),
                "hex": _hex(bgr),
                "bgr": [int(bgr[0]), int(bgr[1]), int(bgr[2])],
                "share": round(share, 5),
            }
        )
        if len(palette) >= MAX_PALETTE_COLORS:
            break
    return palette


def classify(img: np.ndarray, palette: list[dict[str, Any]]) -> np.ndarray:
    """每个像素归到最近的调色板色；距离超限记为 -1（未分类）。"""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB).astype(np.float32)
    refs = np.array(
        [
            cv2.cvtColor(
                np.array(c["bgr"], dtype=np.uint8).reshape(1, 1, 3), cv2.COLOR_BGR2LAB
            ).reshape(3)
            for c in palette
        ],
        dtype=np.float32,
    )
    h, w = lab.shape[:2]
    flat = lab.reshape(-1, 3)
    out = np.full(flat.shape[0], -1, dtype=np.int16)
    for k, ref in enumerate(refs):
        d = np.linalg.norm(flat - ref, axis=1)
        m = d <= CLASSIFY_MAX_DIST
        out[m & (out < 0)] = k
    return out.reshape(h, w)


# ---------------------------------------------------------------------------
# 第 2 步：底图（建筑范围）与色块区域
# ---------------------------------------------------------------------------


def is_ink_color(bgr: tuple[int, int, int]) -> bool:
    """该调色板色是否为「墨色」（文字、图标符号、墙线）。

    色块地图的语义由**彩色**承载：暗且无彩度的色只可能是印刷墨。
    单独抽出这个判据，是因为墨色在两处都要用到——既不能当空间
    （`detect_structure_indices`），也不能当墙（`extract_regions` 直接认领像素）。
    """
    b, g, r = bgr
    return max(b, g, r) <= INK_MAX_BRIGHTNESS and (max(b, g, r) - min(b, g, r)) <= INK_MAX_CHANNEL_SPREAD


def detect_structure_indices(
    idx: np.ndarray,
    palette: list[dict[str, Any]],
    *,
    band_px: int = 4,
) -> tuple[tuple[int, ...], list[ParseIssue]]:
    """判定哪些调色板色是"结构色"（图外底色 / 纸色 / 分隔带），不参与取块。

    早期实现直接写死"调色板前两位 = 结构色"，这在武大图书馆 B02 一层上彻底失败：
    该图最深的主色（深蓝 #203048，占 21%）恰好排在第 0 位，而它是**办公区、
    密集书库、E1 会议室等房间的填充色**，不是底色。被当成底色剔除后，整半层楼
    粘连成一块巨型"墙"，所有开口判为 SIDE_AMBIGUOUS，连通器为 0。

    改为按**几何证据**判定，与颜色深浅、出现顺序无关：

    1. **图外底色**：该色像素中，属于"接触图像边框的连通域"的比例 ≥ 阈值。
       图外底色必然与四边连通；房间填充色被墙围在建筑内部，不通到图外。
    2. **纸色/分隔带**：近白且无彩度的色永远是结构色——本引擎的整个模型
       就是"白色分隔带是墙"（见模块 docstring 第 4 条），白色不能当房间。
    3. **墨色**：暗且无彩度的色（纯黑/近黑）只能是文字、图标符号与墙线。
       色块地图的语义由**彩色**承载。这类色若被当作空间输出，会出现"图标
       多边形套在房间多边形里"的重叠（房间外轮廓必然覆盖自己掩膜上的图标
       孔洞），于是贴着图标的探针同时命中两个空间 ⇒ SIDE_AMBIGUOUS ⇒ 拓扑
       边全部消失。武大 B02 各层的 33x33 黑色图标圆盘即此情形。

    两种判据都落空时（例如边框全是未分类像素的异常输入），退回"最主色 +
    次主色"的旧假设，并把这一退化写进问题清单，不静默吞掉。
    """
    issues: list[ParseIssue] = []
    if len(palette) < 2:
        raise ValueError("调色板颜色不足，无法区分建筑范围与背景")

    band = max(1, band_px)
    border = np.zeros(idx.shape, dtype=bool)
    border[:band, :] = True
    border[-band:, :] = True
    border[:, :band] = True
    border[:, -band:] = True

    structure: list[int] = []
    evidence: dict[int, float] = {}
    for k in range(len(palette)):
        mask = (idx == k).astype(np.uint8) * 255
        area = int(cv2.countNonZero(mask))
        if area == 0:
            continue
        n, labels, _, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
        outside = np.zeros(idx.shape, dtype=bool)
        for i in range(1, n):
            comp = labels == i
            if np.count_nonzero(comp & border):
                outside |= comp
        share = int(np.count_nonzero(mask[outside])) / area
        evidence[k] = share
        if share >= BORDER_STRUCTURE_SHARE:
            structure.append(k)

    # 纸色/分隔带：近白 + 无彩度
    for k, c in enumerate(palette):
        if k in structure:
            continue
        b, g, r = c["bgr"]
        if min(b, g, r) >= 235 and (max(b, g, r) - min(b, g, r)) <= 10:
            structure.append(k)

    # 墨色：暗 + 无彩度 ⇒ 文字/图标/墙线，不可能是房间填充色
    for k, c in enumerate(palette):
        if k in structure:
            continue
        if is_ink_color(c["bgr"]):
            structure.append(k)

    if not structure:
        structure = [0, 1]
        summary = "、".join(
            f"{palette[k]['hex']}={evidence[k]:.3f}" for k in sorted(evidence)
        )
        issues.append(
            ParseIssue(
                code="STRUCTURE_COLORS_ASSUMED",
                message=(
                    "没有任何主色与图像边框连通，无法用几何证据区分图外底色与房间填充色；"
                    "已退回「最主色 + 次主色为结构色」的默认假设，需人工核验解析结果"
                    f"（各色边框连通占比：{summary}）"
                ),
            )
        )
    return tuple(sorted(structure)), issues


def compute_page(
    idx: np.ndarray,
    palette: list[dict[str, Any]],
    structure_indices: tuple[int, ...] | None = None,
) -> tuple[np.ndarray, int, int]:
    """推断建筑范围。

    做法：把"有颜色的像素"（既不是图外底色、也不是白色分隔带的像素）
    闭运算后填孔，再丢弃小块（图外文字、指北针等），得到建筑范围。

    结构色由 `detect_structure_indices` 按证据给出，而不是写死调色板序号：
    底色排第几完全取决于这张图哪种颜色最多，写死会把填充色误当底色。
    """
    if len(palette) < 2:
        raise ValueError("调色板颜色不足，无法区分建筑范围与背景")
    if structure_indices is None:
        structure_indices, _ = detect_structure_indices(idx, palette)
    structure = set(structure_indices)
    colored = np.zeros(idx.shape, dtype=bool)
    for k in range(len(palette)):
        if k not in structure:
            colored |= idx == k
    page = _fill_holes(_close(colored.astype(np.uint8) * 255, PAGE_CLOSE))
    n, labels, stats, _ = cv2.connectedComponentsWithStats(page, connectivity=8)
    keep = np.zeros_like(page)
    for i in range(1, n):
        if stats[i, cv2.CC_STAT_AREA] >= MIN_PAGE_COMPONENT:
            keep[labels == i] = 255
    page = _fill_holes(_close(keep, 3))
    bg = idx < 0
    for k in structure:
        bg = bg | (idx == k)
    return page, int(cv2.countNonZero(bg)), int(cv2.countNonZero(page))


def fill_small_holes(mask: np.ndarray, max_area: int) -> np.ndarray:
    """只填掉面积不超过 `max_area` 且完全被前景包围的孔洞。

    色块内部有文字、图标，需要填平才能形成完整多边形；但整片填孔
    （`_fill_holes`）会把色块"漏"进相邻房间，因此必须限制孔洞大小。
    """
    h, w = mask.shape
    inv = cv2.bitwise_not(mask)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(inv, connectivity=4)
    out = mask.copy()
    for i in range(1, n):
        x, y = int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP])
        bw, bh, area = (
            int(stats[i, cv2.CC_STAT_WIDTH]),
            int(stats[i, cv2.CC_STAT_HEIGHT]),
            int(stats[i, cv2.CC_STAT_AREA]),
        )
        if area > max_area:
            continue
        if x <= 0 or y <= 0 or x + bw >= w or y + bh >= h:
            continue  # 触及图像边缘 ⇒ 不是内部孔洞
        out[labels == i] = 255
    return out


def extract_regions(
    idx: np.ndarray,
    palette: list[dict[str, Any]],
    page: np.ndarray,
    *,
    min_area: int = MIN_REGION_AREA,
    structure_indices: tuple[int, ...] | None = None,
) -> tuple[list[RegionInfo], np.ndarray, list[ParseIssue]]:
    """按调色板色提取色块区域（候选空间）。

    `structure_indices` 中的调色板色不参与取块：它们是结构色（图外底色与
    白色分隔带/纸色）。白色分隔带本身是墙，若当成色块取走，整张连通的白网
    会把整个建筑范围吞掉。判定依据见 `detect_structure_indices`。

    墨色（`is_ink_color`）额外处理：既不作为空间，也**不作为墙**，而是直接
    认领。若只从取块中剔除，图标圆点会落进分隔带，变成 33x33 的"幽灵墙"
    （实测武大 B02 一层凭空多出 8 段 877px 的假墙），既污染墙集合又可能
    被选作开口的所属墙。

    取块时**不做闭运算**：分隔带只有 1~2px 厚，任何 3x3 闭运算都会跨过墙
    把两侧房间粘成一块（实测：闭运算后粘成 40434px 单块，不闭运算则是
    17451 + 17078 两块），直接毁掉几何保真度。
    """
    issues: list[ParseIssue] = []
    regions: list[RegionInfo] = []
    if structure_indices is None:
        structure_indices, _ = detect_structure_indices(idx, palette)
    claimed = np.zeros(idx.shape, dtype=np.uint8)
    ink_mask = np.zeros(idx.shape, dtype=bool)
    for k, c in enumerate(palette):
        if is_ink_color(c["bgr"]):
            ink_mask |= idx == k
    if ink_mask.any():
        ink_px = cv2.bitwise_and((ink_mask.astype(np.uint8)) * 255, page)
        claimed = cv2.bitwise_or(claimed, ink_px)
    for k in range(len(palette)):
        if k in structure_indices:
            continue
        mask = ((idx == k).astype(np.uint8)) * 255
        mask = fill_small_holes(mask, REGION_HOLE_MAX_AREA)
        mask = cv2.bitwise_and(mask, page)
        mask = cv2.bitwise_and(mask, cv2.bitwise_not(claimed))
        n, labels, stats, cents = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            area = int(stats[i, cv2.CC_STAT_AREA])
            if area < min_area:
                continue
            comp = ((labels == i).astype(np.uint8)) * 255
            contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if not contours:
                continue
            contour = max(contours, key=cv2.contourArea)
            try:
                ring, dev, eps = _approx_ring(contour)
            except ValueError as exc:
                issues.append(
                    ParseIssue(
                        code="GEOMETRY_REJECTED",
                        message=f"色块 {palette[k]['hex']} 连通域（{area}px）几何逼近失败：{exc}",
                        refs=[f"{palette[k]['hex']}-{i}"],
                    )
                )
                continue
            rid = f"r{len(regions):03d}"
            poly_area = abs(
                float(cv2.contourArea(np.array([[pt.x, pt.y] for pt in ring], dtype=np.int32)))
            )
            excess = poly_area - float(area)
            if (
                poly_area > OUTLINE_POLY_FIDELITY_MAX * float(area)
                and excess >= OUTLINE_EXCESS_MIN_PX
            ):
                # 闭合描边（建筑外框/楼层轮廓线）：外轮廓逼近后得到远大于自身
                # 像素的实心多边形。它不是房间——作为空间输出会与楼内所有房间
                # 重叠，使每个开口两侧都命中多个空间，拓扑全灭。
                # 但它的像素仍要"认领"：否则外框落入分隔带，与内部所有墙粘成
                # 一整片连通分隔带，墙的整体/局部走向都失去意义。
                # 因此：认领像素（不进分隔带）+ 不输出为空间。
                issues.append(
                    ParseIssue(
                        code="OUTLINE_STROKE_REJECTED",
                        message=(
                            f"色块 {palette[k]['hex']} 连通域（{area}px）多边形面积 "
                            f"{int(poly_area)}px 为自身像素的 "
                            f"{poly_area / max(1.0, float(area)):.1f} 倍，"
                            "判定为闭合描边（建筑外框），不作为空间输出"
                        ),
                        refs=[f"{palette[k]['hex']}-{i}"],
                    )
                )
                claimed = cv2.bitwise_or(claimed, comp)
                continue
            regions.append(
                RegionInfo(
                    id=rid,
                    comp_id=i,
                    palette_index=k,
                    color_hex=palette[k]["hex"],
                    area_px=float(area),
                    bbox=(
                        int(stats[i, cv2.CC_STAT_LEFT]),
                        int(stats[i, cv2.CC_STAT_TOP]),
                        int(stats[i, cv2.CC_STAT_WIDTH]),
                        int(stats[i, cv2.CC_STAT_HEIGHT]),
                    ),
                    centroid=(float(cents[i][0]), float(cents[i][1])),
                    ring=ring,
                    deviation=dev,
                    epsilon=eps,
                    mask=comp,
                )
            )
            claimed = cv2.bitwise_or(claimed, comp)
    regions.sort(key=lambda r: -r.area_px)
    for new_id, r in enumerate(regions):
        r.id = f"r{new_id:03d}"
    return regions, claimed, issues


# ---------------------------------------------------------------------------
# 第 3 步：分隔带（墙）与开口
# ---------------------------------------------------------------------------


def extract_walls(
    idx: np.ndarray,
    page: np.ndarray,
    claimed: np.ndarray,
    *,
    min_area: int = MIN_WALL_AREA,
) -> tuple[list[WallInfo], np.ndarray, list[ParseIssue]]:
    """建筑范围内、未被色块占据的像素即分隔带；按连通域成墙。

    返回的分隔带掩膜是**未经闭运算**的原始证据：开口判据要找的正是
    "分隔带在这里断开"，用闭运算后的掩膜会把断口补上而找不到开口。
    """
    issues: list[ParseIssue] = []
    sep = cv2.bitwise_and(cv2.bitwise_not(claimed), page)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(sep, connectivity=8)
    walls: list[WallInfo] = []
    wall_mask = np.zeros(idx.shape, dtype=np.uint8)
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < min_area:
            continue
        comp = ((labels == i).astype(np.uint8)) * 255
        contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not contours:
            continue
        contour = max(contours, key=cv2.contourArea)
        try:
            ring, dev, _eps = _approx_ring(contour, epsilons=(1.5, 1.0, 0.0), max_deviation=2.2)
        except ValueError as exc:
            issues.append(
                ParseIssue(
                    code="WALL_GEOMETRY_REJECTED",
                    message=f"分隔带连通域（{area}px）几何逼近失败：{exc}",
                    refs=[f"sep-{i}"],
                )
            )
            continue
        walls.append(
            WallInfo(
                id=f"w{len(walls):03d}",
                comp_id=i,
                area_px=float(area),
                bbox=(
                    int(stats[i, cv2.CC_STAT_LEFT]),
                    int(stats[i, cv2.CC_STAT_TOP]),
                    int(stats[i, cv2.CC_STAT_WIDTH]),
                    int(stats[i, cv2.CC_STAT_HEIGHT]),
                ),
                ring=ring,
                deviation=dev,
                mask=comp,
            )
        )
        wall_mask = cv2.bitwise_or(wall_mask, comp)
    return walls, wall_mask, issues


def _wall_label_map(walls: list[WallInfo], shape: tuple[int, int]) -> np.ndarray:
    """墙体连通域标号图；同时把标号向外扩 2px。

    缺口本身不含分隔带像素，只有将标号一起膨胀，
    才能判断"缺口边缘贴着哪一片墙"。
    """
    m = np.zeros(shape, dtype=np.int16)
    for wi, w in enumerate(walls, start=1):
        m[w.mask > 0] = wi
    grown = m.copy()
    for wi in range(1, len(walls) + 1):
        d = _dilate(((m == wi).astype(np.uint8)) * 255, 5)
        grown[(d > 0) & (grown == 0)] = wi
    return grown


def _band_flank_counts(
    sep: np.ndarray,
    pts: np.ndarray,
    radius: float,
) -> list[int]:
    """点集 `pts`（[x, y] 浮点）各自周围 `radius` 像素内的分隔带像素数。

    只在点的外接窗口内计算，避免对整幅图做距离变换。
    """
    h, w = sep.shape
    r = int(math.ceil(radius))
    out: list[int] = []
    for px, py in pts:
        x0, x1 = max(int(px) - r, 0), min(int(px) + r + 1, w)
        y0, y1 = max(int(py) - r, 0), min(int(py) + r + 1, h)
        if x1 <= x0 or y1 <= y0:
            out.append(0)
            continue
        win = np.nonzero(sep[y0:y1, x0:x1])
        if win[0].size == 0:
            out.append(0)
            continue
        dx = (win[1] + x0) - px
        dy = (win[0] + y0) - py
        out.append(int(np.count_nonzero((dx * dx + dy * dy) <= radius * radius)))
    return out


def _extremes(pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """点集沿主轴（SVD 第一主成分）的两个端点。"""
    if len(pts) <= 1:
        return pts[0], pts[-1]
    cen = pts - pts.mean(axis=0)
    _, _, vt = np.linalg.svd(cen, full_matrices=False)
    t = cen @ vt[0]
    return pts[int(np.argmin(t))], pts[int(np.argmax(t))]


def extract_openings(
    regions: list[RegionInfo],
    walls: list[WallInfo],
    sep: np.ndarray,
    *,
    zone_dilate: int = OPENING_ZONE_DILATE,
) -> tuple[list[OpeningInfo], list[ParseIssue]]:
    """开口 = 两个色块之间的分隔带在这里断开，且断口两端仍被分隔带包围。

    判据（全部由实测确定，见 docs/PROGRESS.md 的 S2-03 记录）：
    1. 候选区 = 两侧色块各膨胀 `zone_dilate` 后的交集，再扣掉分隔带
       ⇒ 只剩"这里没有墙"的缺口。膨胀半径必须与墙厚同量级（实测 1.9px），
       取 3~4 会把整条墙都算进无墙区，真实开口反而被跨度规则否掉。
    2. 缺口跨度 ≤ `MAX_OPENING_SPAN`：更长的无墙带是图纸断裂/装饰，不是开口。
    3. 缺口沿主轴的两个端点，各自周围 `OPENING_FLANK_RADIUS` 内都要有
       ≥ `OPENING_FLANK_MIN_PX` 个分隔带像素 ⇒ 墙确实只是"断了一小段"。
       两端都没有墙的是两块颜色直接相邻（例如图纸上画在广场里的色块），
       不能当作开口，否则就是凭空编造通行关系。
    """
    issues: list[ParseIssue] = []
    shape = sep.shape
    nsep = cv2.bitwise_not(sep)
    wall_lab = _wall_label_map(walls, shape)

    # _dilate 的入参是核尺寸（不是半径），2*K+1 才是向两侧各扩 K 像素
    dilated = {r.id: _dilate(r.mask, 2 * zone_dilate + 1) for r in regions}

    raw: list[OpeningInfo] = []
    rejected_span = 0
    rejected_flank = 0
    for ia in range(len(regions)):
        for ib in range(ia + 1, len(regions)):
            a, b = regions[ia], regions[ib]
            if not _bbox_near(a.bbox, b.bbox, zone_dilate + 2):
                continue
            zone = cv2.bitwise_and(dilated[a.id], dilated[b.id])
            if cv2.countNonZero(zone) == 0:
                continue
            gap = cv2.bitwise_and(zone, nsep)
            if cv2.countNonZero(gap) == 0:
                continue
            n, labels, stats, cents = cv2.connectedComponentsWithStats(gap, connectivity=8)
            for i in range(1, n):
                area = int(stats[i, cv2.CC_STAT_AREA])
                if area < MIN_OPENING_AREA:
                    continue
                x, y = int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP])
                bw, bh = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
                span = float(max(bw, bh))
                if span > MAX_OPENING_SPAN:
                    rejected_span += 1
                    continue
                comp = ((labels == i).astype(np.uint8)) * 255
                pts = np.column_stack(np.nonzero(comp))[:, ::-1].astype(float)  # -> x, y
                p1, p2 = _extremes(pts)
                f1, f2 = _band_flank_counts(sep, np.array([p1, p2]), OPENING_FLANK_RADIUS)
                if f1 < OPENING_FLANK_MIN_PX or f2 < OPENING_FLANK_MIN_PX:
                    rejected_flank += 1
                    continue
                contours, _ = cv2.findContours(comp, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                if not contours:
                    continue
                try:
                    ring, _dev, _eps = _approx_ring(
                        max(contours, key=cv2.contourArea),
                        epsilons=(1.0, 0.0),
                        max_deviation=2.0,
                    )
                except ValueError:
                    ring = [
                        Point(x=float(x), y=float(y)),
                        Point(x=float(x + bw), y=float(y)),
                        Point(x=float(x + bw), y=float(y + bh)),
                        Point(x=float(x), y=float(y + bh)),
                    ]
                # 开口贴住的分隔带连通域都算候选墙（一片断口常同时贴住多片墙）
                labs = np.unique(wall_lab[comp > 0])
                wall_ids = [
                    walls[k - 1].id
                    for k in sorted(
                        (int(k) for k in labs if k > 0),
                        key=lambda k: -int(
                            np.count_nonzero((wall_lab[comp > 0] == k))
                        ),
                    )
                    if 0 < k <= len(walls)
                ]
                raw.append(
                    OpeningInfo(
                        id="",
                        space_a=a.id,
                        space_b=b.id,
                        wall_id=(wall_ids[0] if wall_ids else None),
                        wall_ids=wall_ids,
                        centroid=(float(cents[i][0]), float(cents[i][1])),
                        area_px=float(area),
                        span_px=span,
                        ring=ring,
                        evidence=(
                            f"色块 {a.id} 与 {b.id} 之间的分隔带在此断开"
                            f"（缺口 {area}px，跨度 {span:.0f}px，两端墙像素 {f1}/{f2}）"
                            + (
                                f"，所属分隔带 {'、'.join(wall_ids)}"
                                if wall_ids
                                else "，未归属到任何分隔带连通域"
                            )
                        ),
                    )
                )

    if rejected_span:
        issues.append(
            ParseIssue(
                code="OPENING_REJECTED_SPAN",
                message=(
                    f"{rejected_span} 处色块间无墙带跨度超过 {MAX_OPENING_SPAN:.0f}px，"
                    "判定为分隔带断裂或装饰留白而非开口，已丢弃"
                ),
            )
        )
    if rejected_flank:
        issues.append(
            ParseIssue(
                code="OPENING_REJECTED_NO_FLANK",
                message=(
                    f"{rejected_flank} 处色块直接接触处两端没有分隔带，"
                    "判定为两块颜色直接相邻（如广场内色块）而非开口，已丢弃"
                ),
            )
        )

    openings = _dedupe_openings(raw)
    for new_id, o in enumerate(openings):
        o.id = f"o{new_id:03d}"
    return openings, issues


def _bbox_near(
    a: tuple[int, int, int, int], b: tuple[int, int, int, int], pad: int
) -> bool:
    return not (
        a[0] + a[2] + pad < b[0]
        or b[0] + b[2] + pad < a[0]
        or a[1] + a[3] + pad < b[1]
        or b[1] + b[3] + pad < a[1]
    )


def _dedupe_openings(openings: list[OpeningInfo]) -> list[OpeningInfo]:
    """同一对空间之间、质心距离过近的候选合并（保留证据面积最大的）。"""
    kept: list[OpeningInfo] = []
    for o in sorted(openings, key=lambda x: -x.area_px):
        dup = False
        for k in kept:
            if {k.space_a, k.space_b} != {o.space_a, o.space_b}:
                continue
            if math.hypot(k.centroid[0] - o.centroid[0], k.centroid[1] - o.centroid[1]) < OPENING_DEDUPE_DIST:
                for wid in o.wall_ids:
                    if wid not in k.wall_ids:
                        k.wall_ids.append(wid)
                dup = True
                break
        if not dup:
            kept.append(o)
    kept.sort(key=lambda o: (o.space_a, o.space_b, o.centroid[1], o.centroid[0]))
    return kept


# ---------------------------------------------------------------------------
# 第 4 步：斜纹区域（楼梯候选）
# ---------------------------------------------------------------------------


def detect_hatch_regions(page: np.ndarray, claimed: np.ndarray) -> list[dict[str, Any]]:
    """检测"平行斜纹填充"的矩形区域（平面图惯例：楼梯）。

    判据：区域内部由多条平行短笔画构成 ⇒ 笔画像素占比高、方向集中、
    且整体外接矩形是实心矩形。只报告几何证据，不断定一定是楼梯。
    """
    unclaimed = cv2.bitwise_and(cv2.bitwise_not(claimed), page)
    strokes = cv2.morphologyEx(unclaimed, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    if cv2.countNonZero(strokes) == 0:
        return []
    closed = _close(strokes, 7)
    closed = _fill_holes(closed)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(closed, connectivity=8)
    results: list[dict[str, Any]] = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < HATCH_MIN_AREA:
            continue
        w, h = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
        if w < 12 or h < 12:
            continue
        fill_ratio = area / float(w * h)
        if fill_ratio < 0.82:
            continue
        comp = (labels == i).astype(np.uint8) * 255
        inner = cv2.bitwise_and(strokes, comp)
        stroke_ratio = cv2.countNonZero(inner) / float(area)
        if stroke_ratio < HATCH_MIN_STROKE_RATIO:
            continue
        angles = _stroke_angles(inner)
        if angles is None or angles["spread"] > HATCH_MIN_ANGLE_SPREAD or angles["count"] < 4:
            continue
        results.append(
            {
                "bbox": [int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP]), w, h],
                "area_px": area,
                "stroke_ratio": round(stroke_ratio, 3),
                "fill_ratio": round(fill_ratio, 3),
                "stroke_count": angles["count"],
                "dominant_angle_deg": angles["mean"],
                "angle_spread_deg": angles["spread"],
            }
        )
    results.sort(key=lambda r: -r["area_px"])
    return results


def _stroke_angles(stroke_mask: np.ndarray) -> dict[str, float] | None:
    """用一阶矩求各笔画的主方向；返回笔画数、方向均值与离散度。"""
    contours, _ = cv2.findContours(stroke_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    angles: list[float] = []
    for c in contours:
        if cv2.contourArea(c) < 3 and cv2.arcLength(c, False) < 5:
            continue
        pts = c.reshape(-1, 2).astype(np.float64)
        if len(pts) < 3:
            continue
        pts = pts - pts.mean(axis=0)
        cov = pts.T @ pts / max(len(pts), 1)
        evals, evecs = np.linalg.eigh(cov)
        major = evecs[:, int(np.argmax(evals))]
        if float(evals.max()) <= 1e-6:
            continue
        ang = math.degrees(math.atan2(float(major[1]), float(major[0]))) % 180.0
        angles.append(ang)
    if len(angles) < 2:
        return None if not angles else {"count": len(angles), "mean": angles[0], "spread": 0.0}
    arr = np.array(angles)
    # 方向是 180° 周期的：用双倍角映射到圆上求均值与离散度
    doubled = np.deg2rad(arr * 2.0)
    mean_vec = np.array([np.cos(doubled).mean(), np.sin(doubled).mean()])
    r = float(np.linalg.norm(mean_vec))
    mean_ang = math.degrees(math.atan2(float(mean_vec[1]), float(mean_vec[0]))) / 2.0 % 180.0
    spread = math.degrees(math.acos(max(-1.0, min(1.0, r)))) * 2.0 if r > 0 else 180.0
    return {"count": len(angles), "mean": round(mean_ang, 1), "spread": round(spread, 1)}


# ---------------------------------------------------------------------------
# 第 5 步：组装 MapDocument
# ---------------------------------------------------------------------------


def build_document(
    result: "ParseResult",
    *,
    map_id: str,
    title: str,
    is_real_place: bool,
    source_kind: SourceKind,
    source_url: str | None,
    license_name: str | None,
    retrieved_at: str | None,
    note: str,
) -> MapDocument:
    """把解析结果装配为统一空间数据模型（全系统单一来源）。

    几何阶段一律 `name=None` / `kind=unknown` / `verification=ai_proposed`：
    一块同色区域只能证明"图上有一块同色区域"，不能证明房间用途，
    用途由语义层作为提案给出、再由人工逐项确认。
    """
    floor_id = f"{map_id}-f1"
    prov_note = "由色块地图解析引擎（确定性、无第三方权重）从原图色块与分隔带推导"

    def prov(extra: str) -> Provenance:
        return Provenance(
            kind=SourceKind.AI_INFERENCE,
            source_url=source_url,
            retrieved_at=retrieved_at,
            license=license_name,
            note=f"{prov_note}；{extra}",
        )

    doc = MapDocument(
        id=map_id,
        name=title,
        is_real_place=is_real_place,
        coordinate_system=CoordinateSystem(
            kind="image_pixel",
            unit="px",
            meters_per_unit=None,  # 图上无比例尺 ⇒ 禁止米制距离
            y_axis="down",
            north_reference="unknown",  # 图上无指北针 ⇒ 禁止地理方位词
            origin_note=f"统一坐标系=原图像素（{result.width}x{result.height}，y 向下）",
        ),
        floors=[
            Floor(
                id=floor_id,
                name="图纸所示楼层",
                level=0,
                provenance=Provenance(
                    kind=source_kind,
                    source_url=source_url,
                    retrieved_at=retrieved_at,
                    license=license_name,
                    note="单张平面图对应单个楼层",
                ),
                verification=VerificationStatus.AI_PROPOSED,
            )
        ],
        provenance=Provenance(
            kind=source_kind,
            source_url=source_url,
            retrieved_at=retrieved_at,
            license=license_name,
            note=note,
        ),
    )

    for r in result.regions:
        doc.spaces.append(
            SpaceUnit(
                id=f"{map_id}-sp-{r.id}",
                floor_id=floor_id,
                name=None,  # 用途由语义层提案 + 人工确认，几何阶段不得命名
                kind=SpaceKind.UNKNOWN,
                geometry=Geometry(kind=GeometryKind.POLYGON, points=r.ring),
                verification=VerificationStatus.AI_PROPOSED,
                provenance=prov(
                    f"色块 {r.color_hex}，面积 {r.area_px:.0f}px²，"
                    f"多边形逼近偏差 {r.deviation:.2f}px（容差 {MAX_APPROX_DEVIATION}px）"
                ),
            )
        )
    for w in result.walls:
        doc.walls.append(
            Wall(
                id=f"{map_id}-w-{w.id}",
                floor_id=floor_id,
                geometry=Geometry(kind=GeometryKind.POLYGON, points=w.ring),
                verification=VerificationStatus.AI_PROPOSED,
                provenance=prov(
                    f"分隔带面积 {w.area_px:.0f}px²，逼近偏差 {w.deviation:.2f}px"
                    "（图上无比例尺，不给出米制厚度）"
                ),
            )
        )
    for o in result.openings:
        doc.openings.append(
            Opening(
                id=f"{map_id}-op-{o.id}",
                floor_id=floor_id,
                # 图上没有门扇/窗户符号，只有分隔带断开 ⇒ 判为"开口"，不谎称门
                kind=OpeningKind.OPENING,
                wall_id=(f"{map_id}-w-{o.wall_id}" if o.wall_id else None),
                geometry=Geometry(kind=GeometryKind.POLYGON, points=o.ring),
                verification=VerificationStatus.AI_PROPOSED,
                provenance=prov(o.evidence),
            )
        )
    for i, hatch in enumerate(result.stats.get("hatch_candidates") or []):
        x, y, bw, bh = hatch["bbox"]
        doc.facilities.append(
            Facility(
                id=f"{map_id}-f-{i:03d}",
                floor_id=floor_id,
                name=None,
                kind=FacilityKind.UNKNOWN,  # 斜纹是楼梯的图纸惯例，需人工确认
                position=Point(x=x + bw / 2.0, y=y + bh / 2.0),
                accessible=None,  # 无障碍条件未知，不得推断为 True
                verification=VerificationStatus.AI_PROPOSED,
                provenance=prov(
                    f"检测到平行斜纹填充矩形（{hatch['stroke_count']} 条笔画，"
                    f"主方向 {hatch['dominant_angle_deg']}°，笔画占比 "
                    f"{hatch['stroke_ratio']}）——平面图惯例表示楼梯，需人工确认"
                ),
            )
        )

    conn = derive_connectors(doc)
    doc.connectors = conn.connectors
    result.stats["connector_diagnoses"] = [
        {"opening_id": d.opening_id, "code": d.code, "message": d.message}
        for d in conn.diagnoses
    ]
    return doc


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------


def parse_image(
    path: str | Path,
    *,
    with_hatch: bool = True,
    doc_meta: dict[str, Any] | None = None,
) -> ParseResult:
    """解析一张彩色平面图，返回几何结果与 MapDocument。

    `doc_meta` 提供 `build_document` 的关键字参数时同时装配 MapDocument；
    不提供时只做几何解析（P01 的"解析中/几何预览"阶段）。
    """
    p = Path(path)
    img = cv2.imdecode(np.fromfile(str(p), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法读取图片：{p}")
    h, w = img.shape[:2]

    palette = build_palette(img)
    if not palette:
        raise ValueError("未能从图像中提取主色，无法解析")
    idx = classify(img, palette)
    unclassified = int(np.count_nonzero(idx < 0))

    structure_indices, structure_issues = detect_structure_indices(idx, palette)
    page, bg_px, page_px = compute_page(idx, palette, structure_indices)
    regions, claimed, issues = extract_regions(
        idx, palette, page, structure_indices=structure_indices
    )
    issues = structure_issues + issues
    walls, wall_mask, wall_issues = extract_walls(idx, page, claimed)
    issues.extend(wall_issues)

    # 分隔带的原始证据（未闭运算）：开口判据依赖"墙在这里断开"
    sep = cv2.bitwise_and(cv2.bitwise_not(claimed), page)
    sep_dilated = _dilate(sep, 3)
    unenclosed: list[str] = []
    for r in regions:
        edge = cv2.morphologyEx(r.mask, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
        r.band_edge_px = int(cv2.countNonZero(cv2.bitwise_and(edge, sep_dilated)))
        if r.band_edge_px < MIN_BAND_EDGE_PX:
            unenclosed.append(r.id)
    if unenclosed:
        issues.append(
            ParseIssue(
                code="REGION_NOT_ENCLOSED",
                message=(
                    f"{len(unenclosed)} 块同色区域（{'、'.join(unenclosed)}）与任何分隔带都不贴合，"
                    "图上没有任何墙把它们围成空间（例如图纸上画在广场内部的装饰色块），"
                    "因此不作为空间单元输出"
                ),
                refs=unenclosed,
            )
        )
        regions = [r for r in regions if r.id not in unenclosed]
        claimed = np.zeros(idx.shape, dtype=np.uint8)
        for r in regions:
            claimed = cv2.bitwise_or(claimed, r.mask)
        for new_id, r in enumerate(regions):
            r.id = f"r{new_id:03d}"
        walls, wall_mask, wall_issues = extract_walls(idx, page, claimed)
        issues.extend(wall_issues)
        sep = cv2.bitwise_and(cv2.bitwise_not(claimed), page)

    openings, open_issues = extract_openings(regions, walls, sep)
    issues.extend(open_issues)

    linked = {o.space_a for o in openings} | {o.space_b for o in openings}
    isolated = [r.id for r in regions if r.id not in linked]
    if isolated:
        issues.append(
            ParseIssue(
                code="SPACE_UNCONNECTED",
                message=(
                    f"{len(isolated)} 个空间（{'、'.join(isolated)}）在图上找不到任何"
                    "被分隔带包围的开口，无法证明它与其它空间连通；"
                    "按红线不虚构通行关系，这些空间在拓扑中保持孤立"
                ),
                refs=isolated,
            )
        )

    hatch: list[dict[str, Any]] = detect_hatch_regions(page, claimed) if with_hatch else []

    if len(regions) < 2:
        issues.append(ParseIssue("TOO_FEW_REGIONS", f"仅识别到 {len(regions)} 个色块区域，无法构成空间拓扑"))

    stats: dict[str, Any] = {
        "palette_colors": len(palette),
        "structure_indices": list(structure_indices),
        "unclassified_px": unclassified,
        "unclassified_ratio": round(unclassified / (w * h), 5),
        "background_px": bg_px,
        "page_px": page_px,
        "region_count": len(regions),
        "region_area_px": int(cv2.countNonZero(claimed)),
        "separator_area_px": int(cv2.countNonZero(sep)),
        "wall_count": len(walls),
        "wall_area_px": int(cv2.countNonZero(wall_mask)),
        "opening_count": len(openings),
        "isolated_space_ids": isolated,
        "unenclosed_region_ids": unenclosed,
        "hatch_candidate_count": len(hatch),
        "max_approx_deviation_px": round(max((r.deviation for r in regions), default=0.0), 3),
        "rejected_geometry": sum(1 for i in issues if i.code.endswith("GEOMETRY_REJECTED")),
        "rejected_openings": sum(1 for i in issues if i.code.startswith("OPENING_REJECTED")),
        "hatch_candidates": hatch,
    }

    result = ParseResult(
        document=None,
        width=w,
        height=h,
        palette=palette,
        regions=regions,
        walls=walls,
        openings=openings,
        stats=stats,
        issues=issues,
    )

    # 调试栅格（供 P01 展示"几何结果预览"，不参与业务判定）
    overlay = np.full((h, w, 3), 255, dtype=np.uint8)
    for r in regions:
        overlay[r.mask > 0] = (200, 200, 200)
    overlay[wall_mask > 0] = (60, 60, 60)
    for o in openings:
        overlay[_ring_to_mask(o.ring, (h, w)) > 0] = (0, 0, 230)
    for hatch_item in hatch:
        x, y, bw, bh = hatch_item["bbox"]
        cv2.rectangle(overlay, (x, y), (x + bw, y + bh), (0, 200, 0), 2)
    result.debug = {
        "page": page,
        "regions": overlay,
        "separators": cv2.bitwise_not(wall_mask),
    }

    if doc_meta is not None:
        result.document = build_document(result, **doc_meta)
        stats["space_count"] = len(result.document.spaces)
        stats["connector_count"] = len(result.document.connectors)
        stats["facility_count"] = len(result.document.facilities)
    return result
