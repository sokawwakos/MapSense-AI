"""S2-10B 图片类型判定与 A/B/C 结果分组。

任务书第 3、4 节要求：
- 区分「建筑外观照片 / 室内实景照片 / 地理位置地图 / 平面图 / 楼层导览图」；
- 结果分为 A（可用于空间解析的候选平面图）、B（需核查的场所导览图）、
  C（有可信来源的服务指南与场所信息）；
- **不得把不相关建筑图片当作空间解析输入**；
- 缺少几何依据时不生成二维/三维地图、拓扑与通行路径。

判定完全基于来源返回的标题、alt、图注、URL 等**已有文本线索**，
是启发式分类，不是事实结论：每条结果都带 `image_type_confidence`
（`keyword` = 有关键词依据 / `unknown` = 无法判定），
无法判定时归入 B 类（需人工核查），不进入 A 类，也不进入解析链路。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: 图片/资料类型。
TYPE_FLOOR_PLAN = "floor_plan"            # 楼层平面图（A 类首选）
TYPE_SITE_PLAN = "site_plan"              # 总平面图 / 区域平面
TYPE_GUIDE_MAP = "guide_map"              # 场馆导览图（B 类）
TYPE_LOCATION_MAP = "location_map"        # 地理位置地图（路网/卫星，非室内几何）
TYPE_EXTERIOR_PHOTO = "exterior_photo"    # 建筑外观照片
TYPE_INTERIOR_PHOTO = "interior_photo"    # 室内实景照片
TYPE_DOCUMENT = "document"                # 文字资料 / 服务指南（C 类）
TYPE_UNKNOWN = "unknown"

TYPE_LABELS: dict[str, str] = {
    TYPE_FLOOR_PLAN: "楼层平面图",
    TYPE_SITE_PLAN: "总平面图",
    TYPE_GUIDE_MAP: "场馆导览图",
    TYPE_LOCATION_MAP: "地理位置地图",
    TYPE_EXTERIOR_PHOTO: "建筑外观照片",
    TYPE_INTERIOR_PHOTO: "室内实景照片",
    TYPE_DOCUMENT: "文字资料",
    TYPE_UNKNOWN: "类型未判定",
}

#: 只有这两类可以作为空间解析输入（A 类）。
GEOMETRY_TYPES: frozenset[str] = frozenset({TYPE_FLOOR_PLAN, TYPE_SITE_PLAN})

# ---- 关键词表（中英） --------------------------------------------------------
# 强平面图线索：命中即判 floor_plan / site_plan。
_STRONG_PLAN = (
    "floor plan", "floorplan", "floor-plan", "plan of", "ground floor",
    "first floor", "second floor", "upper floor", "lower floor", "basement plan",
    "site plan", "block plan", "layout plan", "schematic plan", "escape plan",
    "平面图", "楼层平面", "楼层图", "平面布置图", "布局图", "功能分布图",
    "区域分布图", "疏散平面图", "总平面",
)
_STRONG_SITE = ("site plan", "master plan", "总平面", "区位图", "区域分布图")

# 导览图线索：判 guide_map（B 类，需核查）。
_GUIDE = (
    "guide map", "directory", "wayfinding", "visitor guide", "information board",
    "you are here", "floor directory", "store list", "tenant list",
    "导览图", "导览", "楼层索引", "楼层分布", "索引图", "指引图", "分布图",
    "服务指南", "功能分区",
)

# 地理位置地图线索。
_LOCATION = (
    "location map", "locator map", "map of", "street map", "road map",
    "satellite", "aerial view", "google maps", "baidu map", "amap",
    "位置图", "区位", "地图", "交通图", "地铁图", "公交图",
)

# 外观照片线索。
_EXTERIOR = (
    "facade", "exterior", "exteriors", "outside", "aerial", "skyline",
    "front elevation", "street view", "façade", "rendering", "ext. view",
    "外观", "外景", "正立面", "立面", "鸟瞰", "效果图", "夜景", "全景",
)

# 室内实景线索。
_INTERIOR = (
    "interior", "interiors", "inside", "lobby", "hall view", "waiting room",
    "concourse", "indoor photo", "interior view",
    "室内", "大厅", "候车厅", "候机楼", "实景", "内景", "装修", "实拍",
)

# 文字资料线索。
_DOCUMENT = (
    "notice", "announcement", "service guide", "faq", "how to", "tutorial",
    "攻略", "指南", "公告", "须知", "乘车指南", "进出站", "换乘", "预约",
    "开放时间", "服务时间", "介绍", "新闻",
)

#: 与「建筑本身无关」的强排除线索（素材图库/人物/食物/装饰画等）。
_IRRELEVANT = (
    "stock photo", "royalty free", "clipart", "vector set", "icon set",
    "wallpaper", "background texture", "portrait", "selfie", "food", "menu",
    "素材", "头像", "壁纸", "表情包",
)


def _norm(text: str | None) -> str:
    return (text or "").lower()


def _hit_any(text: str, words: tuple[str, ...]) -> str | None:
    for w in words:
        if w in text:
            return w
    return None


@dataclass
class TypeJudgement:
    image_type: str
    confidence: str          # keyword | unknown
    matched: str | None      # 命中的关键词（可解释性）

    @property
    def label(self) -> str:
        return TYPE_LABELS[self.image_type]


def classify_image_type(
    title: str | None,
    *,
    alt: str | None = None,
    context: str | None = None,
    url: str | None = None,
    page_title: str | None = None,
) -> TypeJudgement:
    """按文本线索判定图片类型；无线索时返回 unknown（不猜）。

    判定优先级（先强后弱）：无关素材 → 强平面图 → 导览图 → 位置地图 →
    室内实景 → 外观照片 → 文字资料 → unknown。
    平面图优先于照片，是因为「XX 站候车大厅平面图」同时含两类词，
    而它确实是可解析输入；照片优先于地图，是因为「位置图」常与实景混写。
    """
    text = " ".join(
        _norm(x) for x in (title, alt, context, page_title, url) if x
    )
    if not text.strip():
        return TypeJudgement(TYPE_UNKNOWN, "unknown", None)

    if (m := _hit_any(text, _IRRELEVANT)):
        return TypeJudgement(TYPE_UNKNOWN, "keyword", f"无关线索:{m}")
    if (m := _hit_any(text, _STRONG_PLAN)):
        itype = TYPE_SITE_PLAN if _hit_any(text, _STRONG_SITE) else TYPE_FLOOR_PLAN
        return TypeJudgement(itype, "keyword", m)
    if (m := _hit_any(text, _GUIDE)):
        return TypeJudgement(TYPE_GUIDE_MAP, "keyword", m)
    if (m := _hit_any(text, _LOCATION)):
        return TypeJudgement(TYPE_LOCATION_MAP, "keyword", m)
    if (m := _hit_any(text, _INTERIOR)):
        return TypeJudgement(TYPE_INTERIOR_PHOTO, "keyword", m)
    if (m := _hit_any(text, _EXTERIOR)):
        return TypeJudgement(TYPE_EXTERIOR_PHOTO, "keyword", m)
    if (m := _hit_any(text, _DOCUMENT)):
        return TypeJudgement(TYPE_DOCUMENT, "keyword", m)
    return TypeJudgement(TYPE_UNKNOWN, "unknown", None)


_NAME_SUFFIX_RE = re.compile(
    r"(火车站|高铁站|汽车站|客运站|地铁站|机场|图书馆|医院|博物馆|体育馆|体育场|大学|学院|中心|大厦|广场|站)$"
)


def _name_variants(name: str) -> list[str]:
    """建筑名的可匹配变体：全名 + 去后缀核心片段（「汉口火车站」→「汉口」）。"""
    out = [name]
    core = _NAME_SUFFIX_RE.sub("", name).strip()
    if len(core) >= 2 and core != name:
        out.append(core)
    return out


def classify_relevance(
    text: str | None, building: str | None, building_en: str | None = None
) -> tuple[bool, str | None]:
    """结果是否指向**目标建筑**（防止把别的建筑图纸当成输入）。

    返回 (是否相关, 依据)。判定方式：目标建筑名（或其核心片段）出现在
    标题/alt/URL 中即相关；建筑名过短（<2 字）无法判定时返回 False，
    由调用方按「未核实」处理，而不是默认放行。

    `building_en` 是建筑的英文名（来自 AI 译名）。用户用中文提问、而
    Wikimedia Commons / Openverse 的标题是英文时，只用中文名会永远匹配不上，
    导致所有真实图纸被压到 C 类；因此英文名与中文名一样参与判定，
    但**只在来源文本里真的出现该英文名时**才算相关，不做模糊放宽。
    """
    t = _norm(text)
    names = [n for n in (_norm(building), _norm(building_en)) if n]
    if not names:
        return False, "无建筑名，无法核实相关性"
    for name in names:
        if name in t:
            return True, "标题/来源含目标建筑名"
        for core in _name_variants(name)[1:]:
            if core in t:
                return True, f"标题/来源含建筑名核心片段「{core}」"
    return False, "标题/来源未出现目标建筑名，相关性未核实"


# ---- A/B/C 分组 --------------------------------------------------------------
GROUP_A = "A"  # 可用于空间解析的候选平面图
GROUP_B = "B"  # 需核查的场所导览图
GROUP_C = "C"  # 有可信来源的服务指南与场所信息

GROUP_LABELS: dict[str, str] = {
    GROUP_A: "A 可用于空间解析的候选平面图",
    GROUP_B: "B 需核查的场所导览图",
    GROUP_C: "C 有来源依据的场所信息",
}


def group_of(
    *,
    image_type: str,
    has_image: bool,
    relevant: bool,
    format_supported: bool,
) -> str:
    """把一条结果归入 A/B/C。

    A 类硬条件（缺一不可）：
      1. 类型是平面图/总平面（有几何依据）；
      2. 与目标建筑相关（`classify_relevance` 通过）；
      3. 有可下载的图片地址且格式受解析引擎支持。
    不满足 A 但确实是图纸/导览类 → B；其余（网页、文字资料、照片、
    位置地图、无法判定）→ C。
    """
    if image_type in GEOMETRY_TYPES and relevant and has_image and format_supported:
        return GROUP_A
    if image_type in GEOMETRY_TYPES or image_type == TYPE_GUIDE_MAP:
        return GROUP_B
    return GROUP_C
