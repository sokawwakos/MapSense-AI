"""S2-10B 来源域名优先级：官方 / 政务 / 场馆 / 建筑设计 / 新闻媒体 / 开放图片库。

用途有两个，且都**不针对具体建筑名硬编码结果**：
1. 给通用搜索引擎（博查 include / exclude）提供站点范围偏好；
2. 给统一相关性打分提供来源可信度权重。

红线：优先级只影响排序与「来源类别」标签，不改变事实内容；
无法判定类别时返回 unknown，不猜测为官方。
"""

from __future__ import annotations

from urllib.parse import urlparse

#: 来源类别（按可信度/用途从高到低）。
CATEGORY_OFFICIAL = "official"          # 建筑/运营方官方网站
CATEGORY_GOVERNMENT = "government"      # 政府与公共服务机构
CATEGORY_VENUE = "venue"                # 场馆导览、交通枢纽信息服务
CATEGORY_DESIGN = "design"              # 建筑设计、学术与专业资料
CATEGORY_NEWS = "news"                  # 新闻媒体
CATEGORY_OPEN_MEDIA = "open_media"      # 开放图片资源库
CATEGORY_UNKNOWN = "unknown"

#: 判定顺序敏感：先具体（政务/开放图库/媒体），后宽泛（官网兜底）。
#: 只登记域名后缀（小写，不含协议与路径），按后缀匹配。
CATEGORY_DOMAINS: dict[str, tuple[str, ...]] = {
    CATEGORY_GOVERNMENT: (
        ".gov.cn",
        ".gov",
        ".org.cn",
        ".edu.cn",
        ".edu",
        ".ac.cn",
        "www.gov.uk",
        "europa.eu",
        ".go.jp",
        ".go.kr",
    ),
    CATEGORY_OPEN_MEDIA: (
        "wikimedia.org",
        "wikipedia.org",
        "wikidata.org",
        "openverse.org",
        "flickr.com",
        "openclipart.org",
        "archive.org",
    ),
    CATEGORY_NEWS: (
        "people.com.cn",
        "xinhuanet.com",
        "chinadaily.com.cn",
        "globaltimes.cn",
        "cctv.com",
        "thepaper.cn",
        "bjnews.com.cn",
        "chinanews.com",
        "cri.cn",
        "bbc.com",
        "bbc.co.uk",
        "reuters.com",
        "apnews.com",
        "theguardian.com",
    ),
    CATEGORY_VENUE: (
        # 交通枢纽 / 机场 / 铁路 / 地铁 / 展馆等公共服务运营方
        "12306.cn",
        "airports.org",
        "shanghaiairport.com",
        "baiyunport.com",
        "visitbeijing.com.cn",
        "visitshanghai.com",
        "smartshanghai.com",
        "tripadvisor.com",
        "ctrip.com",
    ),
    CATEGORY_DESIGN: (
        "archdaily.com",
        "gooood.cn",
        "gooood.hk",
        "divisare.com",
        "architizer.com",
        "dezeen.com",
        "researchgate.net",
        "core.ac.uk",
        "cnki.net",
        "wanfangdata.com.cn",
        "doc88.com",
        "docin.com",
        "book118.com",
        "renrendoc.com",
        "slideshare.net",
    ),
}

#: 明确不适合做空间解析来源的站点（内容农场/素材图库/社交流）。
#: 只用于降权与博查 exclude，不做整源丢弃（仍可作为 C 类资料）。
LOW_VALUE_DOMAINS: tuple[str, ...] = (
    "zhidao.baidu.com",
    "wenku.baidu.com",
    "tieba.baidu.com",
    "aiqicha.baidu.com",
    "baidu.com",
    "zhihu.com",
    "douban.com",
    "weibo.com",
    "xiaohongshu.com",
    "douyin.com",
    "kuaishou.com",
    "bilibili.com",
    "360doc.com",
    "meipian.cn",
    "pinterest.com",
    "instagram.com",
    "facebook.com",
    "twitter.com",
    "pexels.com",
    "pixabay.com",
    "unsplash.com",
    "freepik.com",
    "vecteezy.com",
    "dreamstime.com",
    "shutterstock.com",
    "gettyimages.com",
    "alamy.com",
    "123rf.com",
    "stock.adobe.com",
    "istockphoto.com",
)

#: 打分权重（相对值，只用于排序，不进入任何事实字段）。
CATEGORY_WEIGHT: dict[str, float] = {
    CATEGORY_OFFICIAL: 3.0,
    CATEGORY_GOVERNMENT: 2.5,
    CATEGORY_VENUE: 2.0,
    CATEGORY_DESIGN: 1.5,
    CATEGORY_NEWS: 1.0,
    CATEGORY_OPEN_MEDIA: 0.8,
    CATEGORY_UNKNOWN: 0.0,
}


def host_of(url: str | None) -> str:
    """取小写主机名。"""
    if not url:
        return ""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return ""
    return host.strip(".").lower()


def _matches(host: str, suffix: str) -> bool:
    if not host or not suffix:
        return False
    s = suffix.lower().lstrip(".")
    return host == s or host.endswith("." + s)


def _looks_official(host: str) -> bool:
    """粗判自建域名是否像机构官网（含机构/场馆/交通语义词）。

    这是启发式提示，不是「已核实官方」的结论。
    """
    tokens = (
        "airport", "railway", "rail", "metro", "subway", "transit", "station",
        "library", "museum", "hospital", "univ", "civic", "center", "centre",
        "expo", "venue", "terminal", "auth",
    )
    if any(token in host for token in tokens):
        return True
    # 公共场馆常用 lib. 之类主机名；按标签匹配，避免 bilibili 等误判
    labels = host.split(".")
    return any(label in {"lib", "library", "museum", "museumcn"} for label in labels)


def classify_host(url: str | None) -> str:
    """把 URL 归入来源类别；判定不了返回 unknown（不猜官方）。

    判定顺序：政务/教育 → 开放图库 → 媒体 → 场馆/枢纽 → 设计学术 →
    低价值名单 → 含机构语义词的自建域名（official 候选）→ unknown。
    """
    host = host_of(url)
    if not host:
        return CATEGORY_UNKNOWN
    for category in (
        CATEGORY_GOVERNMENT,
        CATEGORY_OPEN_MEDIA,
        CATEGORY_NEWS,
        CATEGORY_VENUE,
        CATEGORY_DESIGN,
    ):
        for suffix in CATEGORY_DOMAINS[category]:
            if _matches(host, suffix):
                return category
    if any(_matches(host, low) for low in LOW_VALUE_DOMAINS):
        return CATEGORY_UNKNOWN
    if _looks_official(host):
        return CATEGORY_OFFICIAL
    return CATEGORY_UNKNOWN


def is_low_value(url: str | None) -> bool:
    host = host_of(url)
    return any(_matches(host, low) for low in LOW_VALUE_DOMAINS)


def category_weight(url: str | None) -> float:
    return CATEGORY_WEIGHT.get(classify_host(url), 0.0)


def preferred_include_domains(limit: int = 40) -> list[str]:
    """高优先域名（政务/场馆/设计/媒体），供「只看权威来源」的二次检索。

    首次检索**不使用 include**：博查 include 会把结果限制在白名单内，
    白名单不可能穷举所有机构官网，用了反而漏掉真正的官网。
    """
    out: list[str] = []
    for category in (
        CATEGORY_GOVERNMENT,
        CATEGORY_VENUE,
        CATEGORY_DESIGN,
        CATEGORY_NEWS,
    ):
        for suffix in CATEGORY_DOMAINS[category]:
            cleaned = suffix.lower().lstrip(".")
            if cleaned and cleaned not in out:
                out.append(cleaned)
    return out[:limit]


def exclude_domains(limit: int = 40) -> list[str]:
    """低价值域名（内容农场/素材图库/社交流），供博查 exclude 使用。"""
    return [d for d in LOW_VALUE_DOMAINS if "." in d][:limit]
