"""S2-10 / S2-10B 检索编排：意图解析 → 本地空间库 → 多源有限并发检索 →
页面图纸提取 → 类型判定与 A/B/C 分组。

红线（与验收口径一致）：
- 事实来自检索服务与本地数据；模型只把用户话术转成检索词，不生成事实。
- 建筑 / 楼层 / 许可 / 格式无法确认时显式 unknown，绝不编造。
- 未找到图纸 ≠ 接口故障；但不相关图片不得算作有效图纸，也不得进入空间解析。
- 缺少几何依据时不生成二维/三维地图、拓扑关系与通行路径。
"""

from __future__ import annotations

import re
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

from ..config import Settings
from ..spatial import maps_store
from . import classify, domains, pageimages, providers
from .classify import GROUP_A, GROUP_B
from .download import _ALLOWED_MIMES
from .schemas import (
    InfoItem,
    IntentExtraction,
    LocalMatch,
    ProviderStat,
    SearchCandidate,
    SearchIntent,
    SearchResponse,
)

#: 意图解析的 max_tokens 预算。推理模型的 reasoning_content 也计入预算，
#: 实测 200 会被推理全部吃掉导致 content 为空，800 起可稳定返回 JSON。
#: S2-10B 要输出中英双维度检索词，输出更长，预算相应提高。
_AI_INTENT_MAX_TOKENS = 1600

#: 单个来源的调用超时（秒）。并发扇出下总耗时 ≈ 最慢来源，而非所有来源之和。
_PROVIDER_TIMEOUT = 18.0

#: 并发扇出的最大线程数（有限并发，避免对公共 API 造成压力）。
_PROVIDER_MAX_WORKERS = 4

#: 进页面提取：最多抓取几个页面、每页取几张图、总耗时预算。
_PAGE_EXTRACT_MAX_PAGES = 4
_PAGE_EXTRACT_MAX_IMAGES_PER_PAGE = 4
_PAGE_EXTRACT_BUDGET_SECONDS = 12.0

#: 返回给前端的候选上限。
_RESULT_LIMIT = 24

#: 楼层词（中文 + 英文 + 常见楼层记号），用于从标题/查询中识别楼层。
_FLOOR_CN = {
    "一层": 1, "1层": 1, "二层": 2, "2层": 2, "三层": 3, "3层": 3,
    "四层": 4, "4层": 4, "五层": 5, "5层": 5, "六层": 6, "6层": 6,
    "七层": 7, "7层": 7, "八层": 8, "8层": 8,
    "地面层": 0, "首层": 0, "一层平面": 1,
    "地下一层": -1, "地下二层": -2, "负一层": -1, "负二层": -2,
}

_FLOOR_RE_EN = re.compile(
    r"\b(?:floor|level|story|storey|flr|lvl)\s*[-#]?\s*(\d+)\b",
    re.IGNORECASE,
)
_FLOOR_RE_EN_SHORT = re.compile(r"\b(\d)(?:st|nd|rd|th)?\s*(?:floor|flr|fl)\b", re.IGNORECASE)
_FLOOR_RE_TAG = re.compile(r"\b(?:B|F|L)\s*[-]?\s*(\d+)\b", re.IGNORECASE)

#: 更可能命中真实平面图的关键词（用于相关度打分与检索词生成）。
_PLAN_KEYWORDS = ("floor plan", "floorplan", "plan", "layout", "map", "level", "楼层", "平面", "导览", "示意")
_BAD_KEYWORDS = ("photo", "render", "elevation", "facade", "aerial", "广告", "效果图", "外观", "实景")

#: 多语言检索维度（任务书第 2 节：站内平面图、楼层导览图、候车大厅布局、进出站示意图…）。
#: 这是**通用维度模板**，与用户输入的建筑名拼接使用，不含任何建筑专属结果。
_TERM_DIMENSIONS_ZH = ("平面图", "楼层导览图", "站内平面图", "布局图", "进出站示意图")
_TERM_DIMENSIONS_EN = (
    "floor plan",
    "level map",
    "wayfinding map",
    "concourse layout",
    "terminal layout",
)

#: 图库类来源（Wikimedia Commons / Openverse）的检索维度。
#: 实测这两个来源的搜索是**全词 AND**：`Hankou Railway Station floor plan`
#: 命中 0 页，而 `Hankou Railway Station` 命中 10 页、`"Wuhan Tianhe
#: International Airport" terminal` 命中 5 页。AI 扩展出的长词适合通用搜索引擎，
#: 但会把图库直接筛空，所以图库另用「短词优先」的一组检索词。
_IMAGE_DIMENSIONS_EN = ("floor plan", "map", "plan")
_IMAGE_DIMENSIONS_ZH = ("平面图", "导览图")
#: 图库检索词上限：每个检索词是一次 HTTP 请求，必须有限。
_IMAGE_TERM_LIMIT = 5

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

#: 告警文案里用的来源显示名（与既有告警措辞保持一致）。
_PROVIDER_LABEL = {
    "wikimedia": "Wikimedia",
    "openverse": "Openverse",
    "brave": "Brave",
    "tavily": "Tavily",
    "bocha": "博查",
    "deepseek": "DeepSeek Search",
    "deepseek_fetch": "DeepSeek Fetch",
    "page_extract": "页面图纸提取",
}

#: DeepSeek Search 单次检索最多发出的 search 调用次数（任务书第 3 节：
#: 限制单次用户查询的搜索与抓取次数，避免无意义地重复调用付费 API）。
_DEEPSEEK_MAX_SEARCH_CALLS = 2

#: DeepSeek Fetch 兜底读取网页的次数上限（同样受付费约束）。
_DEEPSEEK_MAX_FETCH_CALLS = 2


def _detect_floor(text: str) -> tuple[str | None, int | None]:
    """从任意文本识别楼层标签与序号；无法确定返回 (None, None)。"""
    if not text:
        return None, None
    # 长词优先：否则"地下一层"会先命中"一层"而被判成地上 1 层。
    for word in sorted(_FLOOR_CN, key=len, reverse=True):
        if word in text:
            return word, _FLOOR_CN[word]
    low = text.lower()
    m = _FLOOR_RE_EN.search(low)
    if m:
        return f"level {m.group(1)}", int(m.group(1))
    m = _FLOOR_RE_EN_SHORT.search(low)
    if m:
        return f"floor {m.group(1)}", int(m.group(1))
    m = _FLOOR_RE_TAG.search(low)
    if m:
        return f"level {m.group(1)}", int(m.group(1))
    return None, None


def _dedupe_terms(terms: list[str]) -> list[str]:
    """保序去重（大小写与空白归一）。"""
    seen: set[str] = set()
    out: list[str] = []
    for t in terms:
        t = (t or "").strip()
        if not t:
            continue
        key = t.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


def _expand_terms(base: str, zh: list[str] | None = None, en: list[str] | None = None) -> list[str]:
    """把建筑名展开成中英双维度检索词。

    例：「汉口火车站」→
      中文：汉口火车站 站内平面图 / 楼层导览图 / 布局图 / 进出站示意图
      英文：汉口火车站 floor plan / level map / wayfinding map / concourse layout
    维度模板是通用的，建筑名来自用户输入或 AI 解析，**不含任何建筑专属检索结果**。

    `zh` / `en` 是 AI 已经给出的**完整检索词**（不是维度词），直接采用；
    只有 AI 没给词时才用通用维度模板，否则会出现「汉口火车站 汉口火车站 floor plan」
    这种重复前缀的废词。
    """
    base = (base or "").strip()
    zh = [t for t in (zh or []) if (t or "").strip()]
    en = [t for t in (en or []) if (t or "").strip()]
    if zh or en:
        return _dedupe_terms([*zh, *en, base])
    if not base:
        return []
    zh_terms = [f"{base} {d}" for d in _TERM_DIMENSIONS_ZH]
    en_terms = [f"{base} {d}" for d in _TERM_DIMENSIONS_EN]
    # 建筑名是中文时中文维度优先，是英文时英文维度优先：
    # 第一个检索词会决定各来源的首轮查询方向（既有测试也依赖英文名的英文优先）。
    if _CJK_RE.search(base):
        return _dedupe_terms([*zh_terms, *en_terms, base])
    return _dedupe_terms([*en_terms, *zh_terms, base])


def _image_terms(building: str | None, building_en: str | None) -> list[str]:
    """图库类来源（Wikimedia Commons / Openverse）专用的短检索词。

    图库搜索是**全词 AND**，AI 扩展出的长句（如
    `Hankou Railway Station departure and arrival map`）会命中 0 条；
    这里只下发「建筑名」与「建筑名 + 单个维度词」，短词优先，并限制条数
    （每个检索词对应一次 HTTP 请求）。建筑名来自用户输入或 AI 解析，
    维度词是通用模板，**不含任何建筑专属检索结果**。
    """
    en = (building_en or "").strip()
    zh = (building or "").strip()
    terms: list[str] = []
    if en:
        terms.append(en)
        terms += [f"{en} {d}" for d in _IMAGE_DIMENSIONS_EN]
    if zh:
        terms.append(zh)
        terms += [f"{zh} {d}" for d in _IMAGE_DIMENSIONS_ZH]
    return _dedupe_terms(terms)[:_IMAGE_TERM_LIMIT]


def _derive_en_name(terms_en: list[str] | None) -> str | None:
    """AI 没直接给 `building_en` 时，从英文检索词里剥掉维度词反推建筑英文名。

    例：`Hankou Railway Station floor plan` → `Hankou Railway Station`。
    剥完为空（说明该词本身就是维度词）就返回 None，不硬造名字。
    """
    drop = {d.lower() for d in (*_TERM_DIMENSIONS_EN, *_IMAGE_DIMENSIONS_EN)}
    best = ""
    for term in terms_en or []:
        t = (term or "").strip()
        if not t or _CJK_RE.search(t):
            continue
        if t.lower().strip(' "') in drop:
            continue  # 整条就是维度词，推不出建筑名
        for dim in sorted(drop, key=len, reverse=True):
            if t.lower().endswith(f" {dim}"):
                t = t[: -len(dim)].strip()
                break
        else:
            t = t.strip(' "')
        if not t or t.lower() in drop:
            continue  # 剥完只剩维度词，说明推不出建筑名
        if len(t) > len(best):
            best = t
    return best or None


def _heuristic_intent(query: str) -> IntentExtraction:
    """无 AI 时的意图解析：只做楼层识别与多语言检索词生成，建筑名尽量保留。"""
    floor, level = _detect_floor(query)
    building = query.strip()
    # 去掉楼层词，剩下更可能是建筑名
    for word in _FLOOR_CN:
        building = building.replace(word, "")
    building = re.sub(r"\b(?:floor|level)\s*\d+\b", "", building, flags=re.IGNORECASE)
    building = building.strip(" ，,。.、-_") or None

    terms = _expand_terms(building or query.strip())
    return IntentExtraction(
        building=building,
        floor=floor,
        floor_level=level,
        search_terms=terms,
        terms_zh=[t for t in terms if _CJK_RE.search(t)],
        terms_en=[t for t in terms if not _CJK_RE.search(t)],
        # 用户直接用英文提问时，建筑名本身就是英文名。
        building_en=building if building and not _CJK_RE.search(building) else None,
    )


def _ai_intent(client: Any, query: str) -> tuple[IntentExtraction | None, str | None]:
    """用 WHU MaaS 把话术转成检索意图；失败返回 (None, 原因) 供上层如实上报。

    注意：deepseek-flash / qwen-flash 都是推理模型，`reasoning_content` 会占用
    max_tokens 预算。预算给小了会出现 finish_reason=length 且 content 为空
    （实测 200 tokens 全被推理消耗，800 以上才能稳定拿到 JSON），
    因此这里必须给足预算，而不是换模型。
    """
    from ..ai.client import AIError  # 局部导入，避免搜索模块强依赖 AI

    try:
        intent, _res = client.chat_structured(
            [
                {
                    "role": "system",
                    "content": (
                        "你是检索意图解析器。只把用户对陌生建筑/楼层平面图的需求转成结构化检索字段，"
                        "绝不编造事实（不编造楼层、不编造地址、不编造开放时间）。\n"
                        "字段：\n"
                        "building：建筑名称（保留用户使用的名称），无法确定填 null；\n"
                        "floor：楼层标签（如「二层」），无法确定填 null；\n"
                        "floor_level：楼层序号（地下为负），无法确定填 null；\n"
                        "building_en：该建筑的通行官方英文名，用于英文图库检索；"
                        "不确定时填 null，不要用拼音硬凑；\n"
                        "terms_zh：中文检索词 3~5 条，按该建筑类型最可能出现图纸的说法扩展。"
                        "交通枢纽可用「站内平面图」「楼层导览图」「候车大厅布局」「进出站示意图」，"
                        "场馆可用「楼层平面图」「功能分区图」「导览图」，每条都必须包含建筑名；\n"
                        "terms_en：对应英文检索词 3~5 条，如 floor plan、level map、"
                        "wayfinding map、concourse layout，每条都必须包含建筑名的英文译名；\n"
                        "search_terms：terms_zh 与 terms_en 合并后的列表。\n"
                        "若建筑名是中文且你知道其通行英文译名，可给出译名用于 terms_en；"
                        "不确定译名时 terms_en 可留空，不要用拼音硬凑。"
                    ),
                },
                {"role": "user", "content": query},
            ],
            IntentExtraction,
            max_tokens=_AI_INTENT_MAX_TOKENS,
        )
        return intent, None
    except AIError as exc:
        return None, str(exc)
    except Exception as exc:  # noqa: BLE001 —— 结构化解析之外的意外也要如实上报
        return None, f"{type(exc).__name__}: {exc}"


def _local_matches(intent: IntentExtraction) -> list[LocalMatch]:
    """本地空间库检索：按建筑名 / 标题 / 楼层匹配。"""
    out: list[LocalMatch] = []
    needle = (intent.building or "").strip().lower()
    for m in maps_store.list_maps():
        title = (m.get("title") or "").lower()
        building = (m.get("building") or "").lower()
        floor = (m.get("floor_name") or "").lower()
        if needle and (needle in title or needle in building):
            out.append(
                LocalMatch(
                    map_id=m["id"],
                    title=m["title"],
                    building=m.get("building"),
                    floor_name=m.get("floor_name"),
                    level=m.get("level"),
                )
            )
            continue
        if intent.floor and floor and intent.floor in floor:
            out.append(
                LocalMatch(
                    map_id=m["id"],
                    title=m["title"],
                    building=m.get("building"),
                    floor_name=m.get("floor_name"),
                    level=m.get("level"),
                )
            )
    return out


def _score(
    title: str,
    mime: str | None,
    *,
    source_url: str | None = None,
    snippet: str | None = None,
    hit_kind: str = "image",
    rerank_score: float | None = None,
) -> float:
    """相关度打分：平面图关键词加分、排除词减分、来源可信度加权。

    来源类别权重（`domains.CATEGORY_WEIGHT`）只影响排序，不进入任何事实字段。
    页面类结果（无图片地址）额外轻微降权，因为要二次提取才能用于解析。

    `rerank_score` 是 DeepSeek 官方给出的 0~3 相关性分，这里按官方档位线性折算成
    最多 +1.5 的**排序权重**（与来源类别权重同量级），只影响排序，
    不写进任何事实字段，也不作为「这是平面图」的结论依据。
    """
    t = " ".join(x for x in (title, snippet) if x).lower()
    score = 0.0
    for kw in _PLAN_KEYWORDS:
        if kw.lower() in t:
            score += 2.0
    for kw in _BAD_KEYWORDS:
        if kw.lower() in t:
            score -= 3.0
    if mime and mime in _ALLOWED_MIMES:
        score += 0.5
    score += domains.category_weight(source_url)
    if domains.is_low_value(source_url):
        score -= 1.5
    if hit_kind == "page":
        score -= 0.5
    if isinstance(rerank_score, (int, float)):
        score += max(0.0, min(1.0, float(rerank_score) / 3.0)) * 1.5
    return score


#: 来源站点名 → provider 标识（RawHit 未显式带 provider 时兜底）。
_PROVIDER_BY_SITE = {
    "Wikimedia Commons": "wikimedia",
    "Openverse": "openverse",
    "Brave Search": "brave",
    "Tavily": "tavily",
    "博查 Web Search": "bocha",
    "DeepSeek Search": "deepseek",
}


def _guess_provider(source_site: str) -> str:
    return _PROVIDER_BY_SITE.get(source_site, "unknown")


def _to_candidate(
    hit: providers.RawHit,
    building: str | None,
    idx: int,
    *,
    provider: str | None = None,
    building_en: str | None = None,
) -> SearchCandidate:
    """把来源原始命中转成候选项，并做类型判定 / 相关性核实 / A-B-C 分组。"""
    floor, level = _detect_floor(hit.title)
    mime = hit.mime
    # 来源声明了真实 MIME：直接判定（format_confirmed=True）。
    # 来源未声明（Openverse 部分来源 filetype 为空）：只按链接后缀给出「可导入」提示，
    # 并显式标记 format_confirmed=False —— 下载环节仍按真实 Content-Type 二次校验。
    hint_ext = str(hit.extra.get("mime_hint_ext") or "").strip().lower() or None
    hint_mime = providers._OPENVERSE_MIME.get(hint_ext or "")
    if mime:
        supported = mime in _ALLOWED_MIMES
        confirmed = True
    else:
        supported = bool(hint_mime and hint_mime in _ALLOWED_MIMES)
        confirmed = False

    provider_name = provider or str(hit.extra.get("provider") or _guess_provider(hit.source_site))
    source_url = hit.page_url or hit.original_url or ""
    category = domains.classify_host(source_url)
    judgement = classify.classify_image_type(
        hit.title,
        alt=str(hit.extra.get("alt") or "") or None,
        context=str(hit.extra.get("context") or "") or None,
        url=hit.original_url or hit.thumb_url,
        page_title=str(hit.extra.get("page_title") or "") or None,
    )
    relevant, basis = classify.classify_relevance(
        " ".join(x for x in (hit.title, hit.snippet, hit.page_url, hit.original_url) if x),
        building,
        building_en,
    )
    has_image = hit.hit_kind == "image" and bool(hit.original_url)
    group = classify.group_of(
        image_type=judgement.image_type,
        has_image=has_image,
        relevant=relevant,
        format_supported=supported,
    )

    note: str | None = None
    if hit.hit_kind == "page":
        note = "来源给出的是网页地址，需进页面提取图片后才能用于空间解析"
    elif judgement.confidence == "unknown" and has_image:
        note = "来源未提供可判定的类型线索，未进入可解析候选，需人工核查"

    return SearchCandidate(
        id=f"c{idx}",
        title=hit.title[:200],
        building=building,
        floor=floor,
        floor_level=level,
        thumb_url=hit.thumb_url,
        original_url=hit.original_url or hit.page_url,
        source_site=hit.source_site,
        license=hit.license,
        license_url=hit.license_url,
        license_known=bool(hit.license),
        mime=mime,
        original_mime=hit.original_mime,
        format_supported=supported,
        format_confirmed=confirmed,
        format_hint=hint_ext if not mime else None,
        width=hit.width,
        height=hit.height,
        size_bytes=hit.size_bytes,
        relevance=_score(
            hit.title,
            mime,
            source_url=source_url,
            snippet=hit.snippet,
            hit_kind=hit.hit_kind,
            rerank_score=hit.extra.get("rerank_score"),
        ),
        note=note,
        provider=provider_name,
        page_url=hit.page_url or None,
        hit_kind=hit.hit_kind,
        source_category=category,
        image_type=judgement.image_type,
        image_type_confidence=judgement.confidence,
        image_type_matched=judgement.matched,
        relevance_verified=relevant,
        relevance_basis=basis,
        group=group,
        snippet=hit.snippet,
        published=hit.published,
        from_page_extraction=bool(hit.extra.get("from_page_extraction")),
        extracted_from=str(hit.extra.get("extracted_from") or "") or None,
    )


def capabilities(settings: Settings) -> dict[str, bool]:
    """各检索来源是否可用（供前端展示，不含任何密钥值）。"""
    return {
        "wikimedia": True,
        "openverse": True,
        "deepseek": settings.has_deepseek_key,
        "bocha": settings.has_bocha_key,
        "brave": settings.has_brave_key,
        "tavily": settings.has_tavily_key,
        "ai_intent": settings.has_api_key,
    }


def _deepseek_terms(terms_zh: list[str], terms_en: list[str]) -> list[str]:
    """DeepSeek Search 的检索词：中文维度词优先，英文维度词兜底。

    官方 query 上限 128 字符、且每次调用是一次付费请求，因此只取前
    `_DEEPSEEK_MAX_SEARCH_CALLS` 条。中文优先是因为 DeepSeek 自研引擎对
    中文官网/政务/场馆页面覆盖最好，英文维度词交给 Brave / Tavily。
    """
    return _dedupe_terms([*terms_zh, *terms_en])[:_DEEPSEEK_MAX_SEARCH_CALLS]


def _provider_jobs(
    settings: Settings,
    terms_zh: list[str],
    terms_en: list[str],
    limit: int,
    image_terms: list[str] | None = None,
    ori_question: str | None = None,
) -> list[tuple[str, bool, Callable[[], list[providers.RawHit]]]]:
    """构造本次要调用的来源任务：(名称, 是否启用, 调用闭包)。

    检索词按来源特性分别下发：
    - 图库（Wikimedia / Openverse）全词 AND，只吃 `_image_terms` 的短词；
    - DeepSeek Search（主要通用互联网来源）拿中文优先的维度词，并带上用户原话
      作为 `ori_question`；
    - 中文通用搜索引擎（博查）拿中文维度词；
    - 英文通用引擎（Brave / Tavily）拿英文维度词。
    这样长词用于网页检索、短词用于图库检索，避免「长词搜图库」空转。

    未配置密钥的来源仍然登记（enabled=False），统计表因此能如实反映
    「哪些来源没启用、为什么没启用」，而不是悄悄少一列。
    """
    proxy = settings.httpx_proxy
    wm_terms = image_terms or terms_en
    jobs: list[tuple[str, bool, Callable[[], list[providers.RawHit]]]] = [
        (
            "wikimedia",
            True,
            lambda: providers.search_wikimedia(
                wm_terms, limit=limit, timeout=_PROVIDER_TIMEOUT, proxy=proxy
            ),
        ),
        (
            "openverse",
            True,
            lambda: providers.search_openverse(
                wm_terms, limit=limit, timeout=_PROVIDER_TIMEOUT, proxy=proxy
            ),
        ),
    ]

    # DeepSeek 官方 Search API：主要通用互联网检索来源（官网/政务/场馆导览覆盖最好）。
    # 官方暂不支持图片检索，因此它只贡献网页命中，图纸由页面提取环节产出。
    ds_key = settings.search_provider_key("deepseek")
    ds_terms = _deepseek_terms(terms_zh, terms_en)
    jobs.append(
        (
            "deepseek",
            bool(ds_key),
            lambda: providers.search_deepseek(
                ds_terms,
                ds_key or "",
                limit=limit,
                timeout=_PROVIDER_TIMEOUT,
                proxy=proxy,
                ori_question=ori_question,
            ),
        )
    )

    bocha_key = settings.search_provider_key("bocha")
    jobs.append(
        (
            "bocha",
            bool(bocha_key),
            lambda: providers.search_bocha(
                terms_zh,
                bocha_key or "",
                limit=limit,
                timeout=_PROVIDER_TIMEOUT,
                proxy=proxy,
                exclude=",".join(domains.exclude_domains(20)),
            ),
        )
    )

    brave_key = settings.search_provider_key("brave")
    jobs.append(
        (
            "brave",
            bool(brave_key),
            lambda: providers.search_brave(
                terms_en, brave_key or "", limit=limit, timeout=_PROVIDER_TIMEOUT, proxy=proxy
            ),
        )
    )

    tavily_key = settings.search_provider_key("tavily")
    jobs.append(
        (
            "tavily",
            bool(tavily_key),
            lambda: providers.search_tavily(
                terms_en, tavily_key or "", limit=limit, timeout=_PROVIDER_TIMEOUT, proxy=proxy
            ),
        )
    )
    return jobs


def _run_providers(
    settings: Settings,
    terms_zh: list[str],
    terms_en: list[str],
    limit: int,
    stats: dict[str, ProviderStat],
    image_terms: list[str] | None = None,
    ori_question: str | None = None,
) -> tuple[list[providers.RawHit], list[str]]:
    """有限并发调用各来源，返回 (命中列表, 告警列表)。

    - 并发上限 `_PROVIDER_MAX_WORKERS`，单来源超时 `_PROVIDER_TIMEOUT`；
    - 任一来源失败只记录该来源的 error，不影响其他来源（部分成功仍可用）；
    - 每个来源的耗时/命中数/实际请求次数/失败原因都进 `stats`，
      供交付统计与界面展示（付费来源的成本口径 = `calls`）。
    """
    hits: list[providers.RawHit] = []
    warnings: list[str] = []
    jobs = _provider_jobs(settings, terms_zh, terms_en, limit, image_terms, ori_question)
    for name, enabled, _fn in jobs:
        stats[name] = ProviderStat(
            provider=name,
            enabled=enabled,
            queried=False,
            note=None if enabled else "未配置密钥，本次未调用",
        )
    active = [(name, fn) for name, enabled, fn in jobs if enabled]
    if not active:
        return hits, warnings

    started_at: dict[str, float] = {}
    _CALL_COUNTS: dict[str, int] = {}
    # 每个任务绑定自己的名字，供包装函数回写请求次数（线程局部计数 → 来源名）。
    named: list[tuple[str, Callable[[], list[providers.RawHit]]]] = []
    for name, fn in active:
        stats[name].calls = 0

        def _make(nm: str, f: Callable[[], list[providers.RawHit]]):
            def run() -> list[providers.RawHit]:
                providers.reset_call_count()
                try:
                    return f()
                finally:
                    _CALL_COUNTS[nm] = providers.call_count()

            return run

        named.append((name, _make(name, fn)))
    with ThreadPoolExecutor(max_workers=min(_PROVIDER_MAX_WORKERS, len(named))) as pool:
        futures = {}
        for name, fn in named:
            started_at[name] = time.monotonic()
            futures[pool.submit(fn)] = name
        for fut in as_completed(futures):
            name = futures[fut]
            label = _PROVIDER_LABEL.get(name, name)
            stats[name].queried = True
            stats[name].calls = _CALL_COUNTS.get(name, 0)
            try:
                part = fut.result()
            except providers.ProviderError as exc:
                stats[name].elapsed_ms = int((time.monotonic() - started_at[name]) * 1000)
                stats[name].error = str(exc)[:300]
                warnings.append(f"{label}: {exc}")
                continue
            except Exception as exc:  # noqa: BLE001 —— 单来源异常不得中断整次检索
                stats[name].elapsed_ms = int((time.monotonic() - started_at[name]) * 1000)
                stats[name].error = f"{type(exc).__name__}: {exc}"[:300]
                warnings.append(f"{label}: 未预期错误 {type(exc).__name__}: {exc}")
                continue
            stats[name].elapsed_ms = int((time.monotonic() - started_at[name]) * 1000)
            stats[name].succeeded = True
            stats[name].hits = len(part)
            for h in part:
                h.extra.setdefault("provider", name)
                h.extra.setdefault("result_kind", h.hit_kind)
            hits.extend(part)
    return hits, warnings


def _dedupe_key(url: str | None) -> str:
    """按「资源本体」去重：同一张图经不同来源返回时地址只差跟踪参数。

    实测同一张 Commons 图片，Wikimedia 接口给
    `.../1/1d/Hankou_Railway_Station.jpg?utm_source=...`，
    Openverse 给 `.../1/1d/Hankou_Railway_Station.jpg`，
    按整串比较会被当成两条结果。这里去掉查询串与片段标识并统一小写主机名。
    """
    u = (url or "").strip()
    if not u:
        return ""
    u = u.split("#", 1)[0].split("?", 1)[0]
    scheme, sep, rest = u.partition("://")
    if sep != "://" or scheme.lower() not in ("http", "https"):
        return u
    # 只有协议与主机名大小写不敏感；路径（Commons 文件名）大小写敏感，不能整体小写。
    host, slash, path = rest.partition("/")
    return f"{scheme.lower()}://{host.lower()}{slash}{path}"


def _ext_from_url(url: str) -> str | None:
    path = url.split("?")[0].split("#")[0].lower()
    for ext in ("png", "jpg", "jpeg", "bmp", "webp", "gif", "tif", "tiff", "svg", "pdf"):
        if path.endswith(f".{ext}"):
            return ext
    return None


def _page_priority(hit: providers.RawHit) -> tuple[int, float]:
    """页面提取顺序：DeepSeek 官方高相关页优先，其次按来源类别权威度。

    `rerank_score` 是 DeepSeek 官方给出的 0~3 相关性分，≥1.5 官方口径为「高质量」，
    这里只把它当作**排序信号**原样使用，不参与打分换算、不写进结论。
    """
    high = 0 if (
        hit.extra.get("provider") == "deepseek"
        and isinstance(hit.extra.get("rerank_score"), (int, float))
        and hit.extra["rerank_score"] >= 1.5
    ) else 1
    return (high, -domains.category_weight(hit.page_url))


def _image_hit(img: pageimages.PageImage, page_hit: providers.RawHit) -> providers.RawHit:
    """把页面里提取到的一张图转成统一命中（图片地址只是**候选**，许可一律留空）。"""
    return providers.RawHit(
        title=(img.alt or page_hit.title or img.url)[:200],
        page_url=page_hit.page_url,
        thumb_url=img.url,
        original_url=img.url,
        mime=None,
        original_mime=None,
        width=img.width,
        height=img.height,
        size_bytes=None,
        license=None,
        license_url=None,
        source_site=page_hit.source_site,
        extra={
            "provider": "page_extract",
            "result_kind": "image",
            "alt": img.alt,
            "context": img.context,
            "page_title": page_hit.title,
            "from_page_extraction": True,
            "extracted_from": page_hit.page_url,
            "mime_hint_ext": _ext_from_url(img.url),
            # 图纸只能由本进程直连 HTML 提取（DeepSeek Fetch 正文不含图片）
            "page_reader": "direct",
        },
        hit_kind="image",
        snippet=img.context or img.alt,
    )


def _extract_from_pages(
    settings: Settings,
    page_hits: list[providers.RawHit],
    building: str | None,
    stats: dict[str, ProviderStat],
) -> list[providers.RawHit]:
    """进页面提取真实图纸（任务书第 3 节）。

    只抓取**与目标建筑相关且来源未给图片**的页面，最多 `_PAGE_EXTRACT_MAX_PAGES` 页，
    并受总耗时预算约束；抓取失败的原因如实记录，不静默当成「没有图」。

    注意：这里**只用本进程直连**读取 HTML。实测（research/runs/s210c/fetch_probe.txt）
    DeepSeek Fetch 返回的是**纯文本 Markdown**，图片语法与图片地址全部被剥离
    （三个页面 `![` / `<img>` / `http` 计数均为 0），因此 Fetch 无法用于图纸提取，
    它的用途是正文资料，见 `_enrich_info_content`。
    """
    out: list[providers.RawHit] = []
    if not page_hits:
        return out
    stat = stats.setdefault(
        "page_extract", ProviderStat(provider="page_extract", enabled=True, queried=False)
    )
    started = time.monotonic()
    candidates: list[providers.RawHit] = []
    for hit in page_hits:
        text = " ".join(x for x in (hit.title, hit.snippet, hit.page_url) if x)
        relevant, _basis = classify.classify_relevance(text, building)
        if relevant:
            candidates.append(hit)
    # 优先抓权威来源页面（政务/场馆/设计/媒体在前），DeepSeek 官方高相关页再优先。
    candidates.sort(key=_page_priority)

    proxy = settings.httpx_proxy
    fake_ip = settings.fake_ip_cidrs
    stat.queried = True
    calls = 0
    errors: list[str] = []
    for hit in candidates[:_PAGE_EXTRACT_MAX_PAGES]:
        if time.monotonic() - started > _PAGE_EXTRACT_BUDGET_SECONDS:
            stat.note = "达到页面提取耗时预算，剩余页面未抓取"
            break
        calls += 1
        images, err = pageimages.extract_page_images(
            hit.page_url, timeout=10.0, proxy=proxy, fake_ip_cidrs=fake_ip
        )
        if err:
            errors.append(f"{domains.host_of(hit.page_url)}: {err}")
            continue
        for img in pageimages.rank_page_images(images)[:_PAGE_EXTRACT_MAX_IMAGES_PER_PAGE]:
            out.append(_image_hit(img, hit))
    stat.calls = calls
    stat.extracted_hits = len(out)
    stat.hits = len(out)
    stat.elapsed_ms = int((time.monotonic() - started) * 1000)
    if errors:
        stat.error = "; ".join(errors)[:300]
    if not out and not errors:
        stat.note = "相关页面未提取到可用图片"
    return out


def _enrich_info_content(
    settings: Settings,
    page_hits: list[providers.RawHit],
    building: str | None,
    stats: dict[str, ProviderStat],
) -> dict[str, tuple[str, str]]:
    """用 DeepSeek 官方 Fetch 取回正文，作为「有来源依据的场所信息」素材。

    实测 DeepSeek Fetch 返回**纯文本 Markdown（图片被剥离）**，所以它的正确用途是
    资料正文，而不是图纸来源。这里对相关性最高、且搜索片段太短的少数页面
    （最多 `_DEEPSEEK_MAX_FETCH_CALLS` 次，付费接口严格限量）读取正文，
    截断后作为 C 组信息条目与语音播报的素材。

    返回 `{页面URL: (标题, 正文摘要)}`。失败只记录原因，不影响其它环节。
    正文是**第三方网页原文**，只作转述素材并保留原链接，不标注为官方文档。
    """
    out: dict[str, tuple[str, str]] = {}
    key = settings.search_provider_key("deepseek")
    if not key or not page_hits:
        return out
    stat = stats.setdefault(
        "deepseek_fetch", ProviderStat(provider="deepseek_fetch", enabled=True, queried=False)
    )
    started = time.monotonic()
    candidates: list[providers.RawHit] = []
    for hit in page_hits:
        if not hit.page_url:
            continue
        text = " ".join(x for x in (hit.title, hit.snippet, hit.page_url) if x)
        relevant, _basis = classify.classify_relevance(text, building)
        if relevant:
            candidates.append(hit)
    # 片段本来就长的条目不必再花钱读正文；优先读权威来源里片段短的。
    candidates.sort(
        key=lambda h: (
            0 if len(h.snippet or "") < 120 else 1,
            -domains.category_weight(h.page_url),
        )
    )
    stat.queried = True
    errors: list[str] = []
    # 真实出站请求计数（含网络重试）：本函数在调用方线程同步执行，
    # 因此清零后读取线程局部计数即可得到本环节的实际成本。
    providers.reset_call_count()
    tried: set[str] = set()
    for hit in candidates:
        if len(out) >= _DEEPSEEK_MAX_FETCH_CALLS:
            break
        url = _canonical_page_url(hit.page_url)
        if url in tried:
            continue
        tried.add(url)
        try:
            title, markdown = providers.fetch_deepseek_page(
                url, key, timeout=_PROVIDER_TIMEOUT, proxy=settings.httpx_proxy
            )
        except providers.ProviderError as exc:
            errors.append(f"{domains.host_of(url)}: {exc}")
            continue
        body = _compact_markdown(markdown)
        if len(body) < 40:
            errors.append(f"{domains.host_of(url)}: 正文过短，未采用")
            continue
        out[hit.page_url] = ((title or hit.title)[:200], body[:_INFO_CONTENT_CHARS])
    stat.calls = providers.call_count()
    stat.hits = len(out)
    stat.elapsed_ms = int((time.monotonic() - started) * 1000)
    if errors:
        stat.error = "; ".join(errors)[:300]
    if not out and not errors:
        stat.note = "未选取到需要读取正文的页面"
    return out


#: 正文摘要进入信息条目的长度上限（前端展示与语音播报都够用，且避免整页原文外泄）。
_INFO_CONTENT_CHARS = 900


def _canonical_page_url(url: str) -> str:
    """把移动版页面地址还原为桌面版，降低 Fetch 取不到内容的概率。

    实测：搜索引擎常返回 `zh.m.wikipedia.org` 这类移动页，DeepSeek Fetch 对其
    返回 HTTP 404，而同一内容的桌面地址可正常读取。只做主机名还原，
    不改协议、路径或查询串，因此不会扩大可访问范围（SSRF 校验仍在下游进行）。
    """
    try:
        parsed = urlsplit(url)
    except ValueError:
        return url
    host = parsed.hostname or ""
    labels = host.split(".")
    if len(labels) < 3 or labels[-3] != "m":
        return url
    new_host = ".".join(labels[: -3] + labels[-2:])
    netloc = parsed.netloc.replace(host, new_host, 1)
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, ""))


def _compact_markdown(markdown: str) -> str:
    """把 Fetch 回来的 Markdown 收成纯文本摘要素材。

    只做**格式清理**（去 Markdown 标记、合并空白），不改写、不概括、不补全事实；
    截断由调用方负责。
    """
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", markdown or "")
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[#>*_`|-]{1,}", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _build_broadcast(
    building: str | None,
    a_items: list[SearchCandidate],
    info_items: list[InfoItem],
) -> tuple[str | None, str, bool]:
    """拼播报文本与几何结论。

    红线：播报只复述来源真实提供的标题/摘要，不推断事实；
    没有 A 类（几何依据）时必须明确说明「不生成二维/三维地图、拓扑与通行路径」。
    """
    name = building or "该场所"
    geometry_available = bool(a_items)
    if geometry_available:
        note = (
            f"找到 {len(a_items)} 张可作为空间解析输入的候选平面图，"
            "导入后可生成二维/三维地图、拓扑与通行路径。"
        )
    else:
        note = (
            "未找到可核实、可用于空间解析的平面图几何依据，"
            "因此不生成二维/三维地图、拓扑关系与通行路径。"
        )

    parts: list[str] = []
    if geometry_available:
        first = a_items[0]
        parts.append(
            f"已找到{name}的候选平面图，共 {len(a_items)} 张，"
            f"首选来自{first.source_site}：{first.title}"
        )
    if info_items:
        parts.append(f"另有 {len(info_items)} 条有来源依据的{name}资料")
        for item in info_items[:3]:
            # 优先用搜索片段；片段缺失但已用 DeepSeek Fetch 取回正文时，转述正文开头。
            snippet = (item.snippet or item.content or "").strip()
            if snippet:
                parts.append(f"{item.source_site}：{snippet[:120]}")
    if not parts:
        return None, note, geometry_available
    return "。".join(parts) + "。", note, geometry_available


def search(
    query: str,
    settings: Settings,
    web: bool = True,
    limit: int = 8,
    *,
    extract_pages: bool = True,
) -> SearchResponse:
    """一次检索：意图 → 本地 → 多源有限并发检索 → 页面提取 → 分类分组。"""
    t0 = time.monotonic()
    query = (query or "").strip()
    intent = _heuristic_intent(query)
    intent_warnings: list[str] = []

    # AI 意图解析（可选，失败回退启发式并把原因如实写进 warnings，不静默降级）
    intent_source = "heuristic"
    if web and settings.has_api_key:
        try:
            from ..ai.client import AIClient

            ai, reason = _ai_intent(AIClient(settings), query)
            if ai and (ai.search_terms or ai.building):
                intent = ai
                intent_source = "ai"
            else:
                intent_warnings.append(
                    f"AI 意图解析未采用，已改用关键词解析：{reason or '结果为空'}"
                )
        except Exception as exc:  # noqa: BLE001 —— 意图解析失败不阻断检索
            intent_warnings.append(
                f"AI 意图解析失败，已改用关键词解析：{type(exc).__name__}: {exc}"
            )

    # 多语言关键词扩展：AI 给的词 + 通用维度模板，保证「AI 只给一条词」时也有覆盖面。
    expanded = _expand_terms(intent.building or query, intent.terms_zh, intent.terms_en)
    terms = _dedupe_terms([*(intent.search_terms or []), *expanded]) or [query]
    # 英文名：AI 直接给的优先，否则从英文检索词反推；两者都没有就留 None，
    # 绝不硬造（英文名同时决定图库短检索词与跨语言相关性判定）。
    building_en = (getattr(intent, "building_en", None) or "").strip() or _derive_en_name(
        intent.terms_en
    )
    image_terms = _image_terms(intent.building, building_en)

    resp = SearchResponse(
        query=query,
        intent=SearchIntent(
            building=intent.building,
            floor=intent.floor,
            floor_level=intent.floor_level,
            search_terms=terms,
            terms_zh=intent.terms_zh
            or [t for t in terms if _CJK_RE.search(t)],
            terms_en=intent.terms_en
            or [t for t in terms if not _CJK_RE.search(t)],
            building_en=intent.building_en,
            source=intent_source,
        ),
        providers_available=capabilities(settings),
        terms_used=terms,
    )

    resp.local_matches = _local_matches(intent)

    if not web:
        resp.warnings = intent_warnings
        resp.elapsed_ms = int((time.monotonic() - t0) * 1000)
        resp.geometry_note = "未启用联网检索，除本地空间库已有结果外不生成任何几何结论。"
        return resp

    stats: dict[str, ProviderStat] = {}
    hits, warnings = _run_providers(
        settings,
        resp.intent.terms_zh,
        resp.intent.terms_en,
        max(limit, 8),
        stats,
        image_terms,
        ori_question=query,
    )
    warnings = [*intent_warnings, *warnings]
    page_hits = [h for h in hits if h.hit_kind == "page" and h.page_url]
    if extract_pages:
        hits.extend(_extract_from_pages(settings, page_hits, intent.building, stats))

    # 去重 + 打分 + 排序
    best: dict[str, providers.RawHit] = {}
    order: list[str] = []
    for hit in hits:
        key = _dedupe_key(hit.original_url or hit.page_url)
        if not key:
            continue
        prev = best.get(key)
        if prev is None:
            best[key] = hit
            order.append(key)
        elif not (prev.snippet or "").strip() and (hit.snippet or "").strip():
            # 同一资源被多个来源返回时，保留带来源文本的那条（C 类信息条目要用）。
            best[key] = hit
    candidates: list[SearchCandidate] = []
    for idx, key in enumerate(order):
        candidates.append(
            _to_candidate(best[key], intent.building, idx, building_en=building_en)
        )

    candidates.sort(key=lambda c: c.relevance, reverse=True)
    resp.results = candidates[:_RESULT_LIMIT]
    resp.warnings = warnings
    # providers_queried 表示「成功返回」的来源；调用过但失败的来源只出现在
    # provider_stats（含 error），避免把失败来源算作已查询。
    resp.providers_queried = [s.provider for s in stats.values() if s.succeeded]

    # C 组资料增强：对相关性最高、片段偏短的少数页面用 DeepSeek Fetch 取回正文
    # （付费接口，最多 _DEEPSEEK_MAX_FETCH_CALLS 次）。正文只作转述素材并保留原链接。
    enriched = (
        _enrich_info_content(settings, page_hits, intent.building, stats)
        if extract_pages
        else {}
    )

    # 每个来源的图纸命中数 / 可下载数 / 可解析数（交付要求的对比口径）。
    for stat in stats.values():
        mine = [c for c in resp.results if c.provider == stat.provider]
        stat.image_hits = sum(1 for c in mine if c.hit_kind == "image")
        stat.page_hits = sum(1 for c in mine if c.hit_kind == "page")
        stat.downloadable = sum(
            1 for c in mine if c.hit_kind == "image" and c.format_supported
        )
        stat.usable_for_parse = sum(1 for c in mine if c.group == GROUP_A)
    resp.provider_stats = sorted(stats.values(), key=lambda s: (not s.queried, s.provider))

    a_items = [c for c in resp.results if c.group == GROUP_A]
    b_items = [c for c in resp.results if c.group == GROUP_B]
    info_items: list[InfoItem] = []
    info_seen: set[str] = set()
    for c in resp.results:
        if c.group == GROUP_A or not c.page_url or c.page_url in info_seen:
            continue
        extra_title, extra_body = enriched.get(c.page_url, (None, None))
        if not (c.snippet or "").strip() and not extra_body:
            continue  # 没有来源文本的纯图片不作为「信息介绍」条目
        info_seen.add(c.page_url)
        info_items.append(
            InfoItem(
                title=c.title,
                url=c.page_url,
                source_site=c.source_site,
                source_category=c.source_category,
                snippet=c.snippet,
                published=c.published,
                provider=c.provider,
                content=extra_body,
                content_title=extra_title,
                content_reader="deepseek_fetch" if extra_body else None,
            )
        )
    resp.info_items = info_items[:12]
    broadcast, note, geometry_available = _build_broadcast(
        intent.building, a_items, resp.info_items
    )
    resp.broadcast_text = broadcast
    resp.geometry_available = geometry_available
    resp.geometry_note = note
    resp.elapsed_ms = int((time.monotonic() - t0) * 1000)

    if not resp.providers_queried:
        resp.error = (
            "没有任何可用的互联网检索来源（Wikimedia / Openverse 均不可达，"
            "且未配置 DeepSeek / 博查 / Brave / Tavily 密钥）"
        )
    elif not candidates:
        resp.error = "互联网检索无结果：未找到匹配的公开平面图，请调整关键词或手动上传"
    elif not a_items:
        resp.error = (
            "未找到可核实的平面图几何依据，不生成二维/三维地图、拓扑与通行路径；"
            f"已提供 {len(resp.info_items)} 条有来源依据的场所信息，"
            f"待核查导览图 {len(b_items)} 项。"
        )
    return resp


def import_candidate(
    *,
    download_url: str,
    title: str,
    building: str | None,
    floor: str | None,
    floor_level: int | None,
    license_name: str | None,
    source_url: str,
    source_site: str,
    source_kind: str,
    proxy: str | None = None,
    fake_ip_cidrs: list[str] | None = None,
) -> dict[str, Any]:
    """下载选定候选图并送入已有 P01 解析链路（不重写解析算法）。"""
    from ..spatial import parse_service
    from .download import DownloadError, download_image

    try:
        content, mime, suffix = download_image(
            download_url, proxy=proxy, fake_ip_cidrs=fake_ip_cidrs
        )
    except DownloadError as exc:
        raise ValueError(str(exc)) from exc

    filename = f"remote-{uuid.uuid4().hex[:8]}.{suffix}"
    # 许可明确 + 有来源 URL 时按官方文档登记，否则第三方。
    kind = source_kind or "third_party"
    if license_name and source_url and kind == "third_party":
        kind = "official_document"
    try:
        job = parse_service.create_job(
            title=title or "互联网检索平面图",
            map_id=None,
            is_real_place=True,
            source_kind=kind,
            source_url=source_url or None,
            license_name=license_name,
            retrieved_at=None,
            note=(
                f"来自互联网检索（{source_site}）。建筑/楼层/许可以来源元数据为准，"
                "未经人工核对的部分保持 unknown。"
            ),
            content=content,
            filename=filename,
            level=floor_level,
            floor_name=floor,
            building=building,
        )
    except parse_service.ParseError as exc:
        raise ValueError(str(exc)) from exc

    return parse_service.start_parse(job["map_id"])
