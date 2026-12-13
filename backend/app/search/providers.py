"""S2-10 检索来源：Wikimedia Commons / Openverse / Brave / Tavily / 博查 / DeepSeek。

统一产出 RawHit（未做相关性过滤与排序），由 service 统一打分与去重。
Wikimedia Commons 与 Openverse 无需密钥即可使用；其余来源需在后端 .env 配置密钥。

来源能力差异（决定 service 如何分发检索词与如何处置命中）：
- Wikimedia / Openverse：图库，直接给图片地址（`hit_kind="image"`）与许可元数据。
- Brave / Tavily / 博查：通用网页搜索，给网页地址（`hit_kind="page"`），
  博查另给图片结果。
- DeepSeek Search：官方自研搜索引擎，**目前不支持图片检索**，只给网页结果，
  但带官方相关性分（rerank_score 0~3）与权威度（authority -1~4）；
  配套 DeepSeek Fetch 可读取网页正文（Markdown），用于提取页面内真实图纸地址。
"""

from __future__ import annotations

import html
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx

# 描述性 User-Agent（Wikimedia 机器人政策要求，不能伪装成浏览器）。
# 实测（2026-12 探针 probe_ua14/15/16，带 uuid 缓存穿透参数，各跑两轮）：
#   * `python-requests/*`、`curl/*`、`Mozilla/5.0` → 403；
#   * 联系邮箱使用 `@example.com` → 403（该占位域名在 Wikimedia 拒绝名单内），
#     换成 `@example.org` / `@example.net` / 真实邮箱 → 200；
#   * `thumb.wikimedia.org` 对合规 UA 一律 200。
# 因此默认 UA 用描述性文本 + 联系邮箱；部署时应通过 SEARCH_USER_AGENT 换成
# 团队真实联系方式（Wikimedia 政策要求可回拨到维护者）。
DEFAULT_USER_AGENT = (
    "MapSenseAI/0.1 (accessibility research tool; "
    "retrieves public floor plans; contact: mapsense-dev@example.org)"
)


def user_agent() -> str:
    """生效的出站 User-Agent：优先取配置 SEARCH_USER_AGENT，否则用内置默认值。"""
    from ..config import get_settings

    return (get_settings().search_user_agent or "").strip() or DEFAULT_USER_AGENT

WIKIMEDIA_API = "https://commons.wikimedia.org/w/api.php"
OPENVERSE_IMAGE_API = "https://api.openverse.org/v1/images/"
BRAVE_WEB_API = "https://api.search.brave.com/res/v1/web/search"
BRAVE_IMAGE_API = "https://api.search.brave.com/res/v1/images/search"
TAVILY_API = "https://api.tavily.com/search"
#: 博查 Web Search（通用互联网检索，中文覆盖好；官方文档 docs.bocha.cn/api/web-search）。
BOCHA_WEB_SEARCH_API = "https://api.bocha.cn/v1/web-search"
#: DeepSeek 官方 Tool APIs（自研搜索引擎 + 网页正文读取；
#: 官方文档 api-docs.deepseek.com/zh-cn/guides/search、/api/search、/guides/web_tools）。
#: 这两个常量只是**默认地址**；实际出站地址由配置 DEEPSEEK_BASE_URL 拼出
#: （见 `deepseek_search_api()` / `deepseek_fetch_api()`），基址只改前缀，
#: 不改鉴权方式、请求体字段、响应解析与任何安全校验。
DEEPSEEK_SEARCH_API = "https://api.deepseek.com/v1/tools/search"
DEEPSEEK_FETCH_API = "https://api.deepseek.com/v1/tools/fetch"

#: 下载用于解析时请求的栅格化缩略图宽度（保证 cv2 可读、体积可控）。
#: 实测（probe_ua10/11）Wikimedia 的 thumb 服务只接受特定档位：
#: 960 / 1280 / 1920 / 3840 返回 200，而 320/640/720/800/1024/1200/1600/2048/2560
#: 返回 400 Wikimedia Error。1600 是**无效档位**（会让 API 回落到
#: thumbnail_unscaled 的原图 URL，进而触发原图下载限制），故取 1280。
_THUMB_WIDTH = 1280

#: 网络类错误重试一次（实测该网络环境偶发 SSL EOF，重试即可恢复）。
#: 注意：出站代理在本项目里是「可达性」手段而非安全边界，因此重试会改用另一种
#: 出站方式（代理 ↔ 直连）；目标主机与校验逻辑不变，不放宽任何 SSRF 限制。
_RETRY_BACKOFF_SECONDS = 0.8

#: Openverse 的 extension 字段 → MIME（未知扩展名一律留 None，不猜）。
_OPENVERSE_MIME = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "bmp": "image/bmp",
}


@dataclass
class RawHit:
    title: str
    page_url: str
    thumb_url: str | None
    original_url: str | None
    mime: str | None
    original_mime: str | None
    width: int | None
    height: int | None
    size_bytes: int | None
    license: str | None
    license_url: str | None
    source_site: str
    extra: dict[str, Any] = field(default_factory=dict)
    #: 命中类型：`image` = 来源直接给出图片文件地址（original_url 可下载）；
    #: `page` = 来源只给出网页地址（需进页面提取图片，或作为资料类结果）。
    #: 通用搜索引擎（Brave / Tavily / 博查网页结果）只能给 `page`，
    #: 把它们当成图片下载会得到 HTML，因此必须区分。
    hit_kind: str = "image"
    #: 来源提供的摘要/片段（博查 summary、Brave description 等），
    #: 用于「有来源依据的信息介绍」；无则 None，不编造。
    snippet: str | None = None
    #: 来源声明的发布时间（原文格式，不做推断）。
    published: str | None = None


class ProviderError(RuntimeError):
    """单个检索来源失败（不阻断其它来源）。"""


#: 每个工作线程的实际出站请求计数（付费来源的调用成本口径）。
#: 来源任务在 `service._run_providers` 的线程池里各占一个线程，因此用线程局部
#: 变量即可把「本来源本次检索真实发了几个请求」如实带回，无需改动各 search 函数签名。
#: 计数包含网络错误后的重试（重试同样是一次真实请求）。
_CALL_LOCAL = threading.local()


def reset_call_count() -> None:
    """清零当前线程的出站请求计数（来源任务开跑前调用）。"""
    _CALL_LOCAL.n = 0


def call_count() -> int:
    """当前线程已发出的出站请求数。"""
    return int(getattr(_CALL_LOCAL, "n", 0))


def _count_call() -> None:
    _CALL_LOCAL.n = int(getattr(_CALL_LOCAL, "n", 0)) + 1


def _get_with_retry(
    url: str,
    *,
    params: dict[str, Any] | None,
    headers: dict[str, str],
    timeout: float,
    proxy: str | None,
    label: str,
) -> httpx.Response:
    """GET，网络类错误重试一次；HTTP 非 200 不重试（由调用方判定）。

    实测该网络环境经代理访问部分站点会偶发 SSL EOF，而同一时刻直连可用（反之亦然），
    因此重试时改用另一种出站方式（代理 ↔ 直连），而不是原样重复同一个失败请求。
    """
    attempts: list[str | None] = [proxy]
    if proxy:
        attempts.append(None)
    last: Exception | None = None
    for i, use_proxy in enumerate(attempts):
        try:
            _count_call()
            with httpx.Client(timeout=timeout, proxy=use_proxy) as client:
                return client.get(url, params=params, headers=headers)
        except httpx.HTTPError as exc:
            last = exc
            if i < len(attempts) - 1:
                time.sleep(_RETRY_BACKOFF_SECONDS)
    raise ProviderError(
        f"{label} 网络错误（已重试 {len(attempts) - 1} 次，代理与直连均失败）：{last}"
    )


def _strip_html(text: str | None) -> str | None:
    if not text:
        return None
    cleaned = re.sub(r"<[^>]+>", "", text)
    return html.unescape(cleaned).strip() or None


def _post_with_retry(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    proxy: str | None,
    label: str,
) -> httpx.Response:
    """POST JSON，网络类错误重试一次（代理 ↔ 直连互换），语义同 `_get_with_retry`。"""
    attempts: list[str | None] = [proxy]
    if proxy:
        attempts.append(None)
    last: Exception | None = None
    for i, use_proxy in enumerate(attempts):
        try:
            _count_call()
            with httpx.Client(timeout=timeout, proxy=use_proxy) as client:
                return client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            last = exc
            if i < len(attempts) - 1:
                time.sleep(_RETRY_BACKOFF_SECONDS)
    raise ProviderError(
        f"{label} 网络错误（已重试 {len(attempts) - 1} 次，代理与直连均失败）：{last}"
    )


def _json_or_error(resp: httpx.Response, label: str) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError as exc:
        raise ProviderError(f"{label} 响应不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ProviderError(f"{label} 响应结构异常（顶层不是对象）")
    return data


def _extract_license(meta: dict[str, Any]) -> tuple[str | None, str | None]:
    short = _strip_html((meta.get("LicenseShortName") or {}).get("value"))
    if short and short.lower() == "none":
        short = None
    lic = _strip_html((meta.get("License") or {}).get("value"))
    url = _strip_html((meta.get("LicenseUrl") or {}).get("value"))
    return short or lic, url


def search_wikimedia(
    terms: list[str],
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> list[RawHit]:
    """Wikimedia Commons 文件检索（generator=search，命名空间 6 = File）。"""
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms:
        if not term:
            continue
        params = {
            "action": "query",
            "generator": "search",
            "gsrsearch": term,
            "gsrnamespace": 6,
            "gsrlimit": str(limit),
            "prop": "imageinfo",
            "iiprop": "url|size|mime|extmetadata",
            "iiurlwidth": str(_THUMB_WIDTH),
            "format": "json",
            "formatversion": "2",
        }
        try:
            resp = _get_with_retry(
                WIKIMEDIA_API,
                params=params,
                headers={"User-Agent": user_agent()},
                timeout=timeout,
                proxy=proxy,
                label="Wikimedia",
            )
        except ProviderError:
            # 第一个检索词就彻底不可达时整源报错；已有结果则保留部分结果
            if hits:
                break
            raise
        if resp.status_code != 200:
            if hits:
                break
            raise ProviderError(f"Wikimedia HTTP {resp.status_code}: {resp.text[:200]}")

        pages = (resp.json().get("query") or {}).get("pages") or []
        for page in pages:
            if page.get("missing") or page.get("invalid"):
                continue
            title = str(page.get("title") or "").replace("File:", "", 1).strip()
            ii = (page.get("imageinfo") or [{}])[0]
            mime = ii.get("mime")
            if not mime or not mime.startswith("image/"):
                continue
            thumb = ii.get("thumburl") or ii.get("url")
            page_url = ii.get("descriptionurl") or ""
            if not thumb or not page_url:
                continue
            meta = ii.get("extmetadata") or {}
            lic, lic_url = _extract_license(meta)
            key = page_url or thumb
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                RawHit(
                    title=title,
                    page_url=page_url,
                    thumb_url=thumb,
                    original_url=ii.get("url"),
                    mime=mime,
                    original_mime=mime,
                    width=ii.get("thumbwidth") or ii.get("width"),
                    height=ii.get("thumbheight") or ii.get("height"),
                    size_bytes=ii.get("size"),
                    license=lic,
                    license_url=lic_url,
                    source_site="Wikimedia Commons",
                    # 文件描述页的真实文本：C 类「有来源依据的场所信息」与语音播报
                    # 只能复述来源自己提供的文字，这里取 Commons 的 ImageDescription。
                    snippet=_strip_html((meta.get("ImageDescription") or {}).get("value")),
                    extra={
                        "artist": _strip_html((meta.get("Artist") or {}).get("value")),
                        "page_title": title,
                    },
                )
            )
    return hits


def search_openverse(
    terms: list[str],
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> list[RawHit]:
    """Openverse（api.openverse.org）免密钥图片检索。

    只收录带明确开放许可的素材，返回的 license / license_url 来自来源方元数据；
    来源未声明格式（filetype 为空）时不猜 MIME，只把 URL 后缀作为提示交给下载环节核实。
    """
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms:
        if not term:
            continue
        params = {"q": term, "page_size": str(max(1, min(limit, 20)))}
        try:
            resp = _get_with_retry(
                OPENVERSE_IMAGE_API,
                params=params,
                headers={"User-Agent": user_agent(), "Accept": "application/json"},
                timeout=timeout,
                proxy=proxy,
                label="Openverse",
            )
        except ProviderError:
            if hits:
                break
            raise
        if resp.status_code != 200:
            if hits:
                break
            raise ProviderError(f"Openverse HTTP {resp.status_code}: {resp.text[:200]}")

        try:
            payload = resp.json()
        except ValueError as exc:
            if hits:
                break
            raise ProviderError(f"Openverse 响应不是合法 JSON：{exc}") from exc

        for item in payload.get("results") or []:
            original = str(item.get("url") or "").strip()
            page = str(item.get("foreign_landing_url") or item.get("detail_url") or "").strip()
            if not original:
                continue
            key = original
            if key in seen:
                continue
            seen.add(key)

            ext = str(item.get("filetype") or "").strip().lower().lstrip(".")
            mime = _OPENVERSE_MIME.get(ext)
            thumb = str(item.get("thumbnail") or "").strip() or None
            lic = str(item.get("license") or "").strip().lower() or None
            ver = str(item.get("license_version") or "").strip() or None
            license_name = f"{lic} {ver}".strip() if lic else None
            source = str(item.get("source") or item.get("provider") or "openverse").strip()
            hits.append(
                RawHit(
                    title=str(item.get("title") or original),
                    page_url=page or original,
                    thumb_url=thumb,
                    original_url=original,
                    mime=mime,
                    original_mime=mime,
                    width=item.get("width"),
                    height=item.get("height"),
                    size_bytes=item.get("filesize"),
                    license=license_name,
                    license_url=str(item.get("license_url") or "").strip() or None,
                    source_site=f"Openverse（{source}）",
                    extra={
                        "artist": str(item.get("creator") or "").strip() or None,
                        "attribution": str(item.get("attribution") or "").strip() or None,
                        # 来源未声明格式时，用 URL 后缀作为提示（下载环节仍会按真实
                        # Content-Type 校验，不作为已确认事实）。
                        "mime_hint_ext": _url_ext(original),
                    },
                )
            )
    return hits


def _url_ext(url: str) -> str | None:
    """从 URL 路径取图片后缀（仅用于提示，不作为格式结论）。"""
    path = urlparse(url).path.lower()
    for ext in _OPENVERSE_MIME:
        if path.endswith(f".{ext}"):
            return ext
    return None


def search_brave(
    terms: list[str],
    api_key: str,
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> list[RawHit]:
    """Brave Search 网页 + 图片检索（可选来源，需密钥）。

    网页结果只有页面地址（`hit_kind="page"`），图片结果才有图片地址；
    两者混在一起会让下游把 HTML 当图片下载，因此必须分开标记。
    """
    headers = {
        "Accept": "application/json",
        "X-Subscription-Token": api_key,
        "User-Agent": user_agent(),
    }
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms[:2]:
        for api, kind in ((BRAVE_WEB_API, "web"), (BRAVE_IMAGE_API, "image")):
            params = {"q": term, "count": str(limit)}
            try:
                with httpx.Client(timeout=timeout, proxy=proxy) as client:
                    resp = client.get(api, params=params, headers=headers)
            except httpx.HTTPError as exc:
                raise ProviderError(f"Brave 网络错误：{exc}") from exc
            if resp.status_code != 200:
                raise ProviderError(f"Brave HTTP {resp.status_code}: {resp.text[:200]}")
            data = _json_or_error(resp, "Brave")
            if kind == "web":
                results = (data.get("web") or {}).get("results") or []
            else:
                results = data.get("results") or []
            for r in results:
                if not isinstance(r, dict):
                    continue
                url = str(r.get("url") or "")
                if not url or url in seen:
                    continue
                seen.add(url)
                thumb = r.get("thumbnail")
                thumb_raw = thumb.get("src") if isinstance(thumb, dict) else None
                thumb_src = str(thumb_raw) if thumb_raw else None
                snippet = _strip_html(str(r.get("description") or ""))
                if kind == "web":
                    hits.append(
                        RawHit(
                            title=str(r.get("title") or url),
                            page_url=url,
                            thumb_url=thumb_src,
                            original_url=None,
                            mime=None,
                            original_mime=None,
                            width=None,
                            height=None,
                            size_bytes=None,
                            license=None,
                            license_url=None,
                            source_site="Brave Search",
                            extra={"description": str(r.get("description") or "")},
                            hit_kind="page",
                            snippet=snippet or None,
                            published=str(r.get("page_age") or "") or None,
                        )
                    )
                    continue
                page_url = str(r.get("page_url") or "") or url
                hits.append(
                    RawHit(
                        title=str(r.get("title") or url),
                        page_url=page_url,
                        thumb_url=thumb_src or url,
                        original_url=url,
                        mime=None,
                        original_mime=None,
                        width=r.get("width") if isinstance(r.get("width"), int) else None,
                        height=(
                            r.get("height") if isinstance(r.get("height"), int) else None
                        ),
                        size_bytes=None,
                        license=None,
                        license_url=None,
                        source_site="Brave Search",
                        extra={
                            "description": str(r.get("description") or ""),
                            "mime_hint_ext": _url_ext(url),
                        },
                        hit_kind="image",
                        snippet=snippet or None,
                    )
                )
    return hits


def search_tavily(
    terms: list[str],
    api_key: str,
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
) -> list[RawHit]:
    """Tavily 检索（可选来源，需密钥）。

    同时打开 `include_images` / `include_image_descriptions`：Tavily 默认只回网页，
    打开后 `results[].images` 与顶层 `images` 才带图片地址，才可能命中图纸。
    """
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms[:2]:
        payload = {
            "query": term,
            "max_results": limit,
            "search_depth": "advanced",
            "include_answer": False,
            "include_images": True,
            "include_image_descriptions": True,
            "include_raw_content": False,
        }
        resp = _post_with_retry(
            TAVILY_API,
            payload=payload,
            headers=headers,
            timeout=timeout,
            proxy=proxy,
            label="Tavily",
        )
        if resp.status_code != 200:
            raise ProviderError(f"Tavily HTTP {resp.status_code}: {resp.text[:200]}")
        data = _json_or_error(resp, "Tavily")
        for r in data.get("results") or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "")
            if not url:
                continue
            snippet = _strip_html(str(r.get("content") or ""))
            if url not in seen:
                seen.add(url)
                hits.append(
                    RawHit(
                        title=str(r.get("title") or url),
                        page_url=url,
                        thumb_url=None,
                        original_url=None,
                        mime=None,
                        original_mime=None,
                        width=None,
                        height=None,
                        size_bytes=None,
                        license=None,
                        license_url=None,
                        source_site="Tavily",
                        extra={"content": str(r.get("content") or "")},
                        hit_kind="page",
                        snippet=snippet or None,
                    )
                )
            for img in r.get("images") or []:
                img_url, desc = _tavily_image(img)
                if not img_url or img_url in seen:
                    continue
                seen.add(img_url)
                hits.append(
                    RawHit(
                        title=desc or str(r.get("title") or img_url),
                        page_url=url,
                        thumb_url=img_url,
                        original_url=img_url,
                        mime=None,
                        original_mime=None,
                        width=None,
                        height=None,
                        size_bytes=None,
                        license=None,
                        license_url=None,
                        source_site="Tavily",
                        extra={"mime_hint_ext": _url_ext(img_url)},
                        hit_kind="image",
                        snippet=desc or snippet or None,
                    )
                )
        for img in data.get("images") or []:
            img_url, desc = _tavily_image(img)
            if not img_url or img_url in seen:
                continue
            seen.add(img_url)
            hits.append(
                RawHit(
                    title=desc or img_url,
                    page_url=img_url,
                    thumb_url=img_url,
                    original_url=img_url,
                    mime=None,
                    original_mime=None,
                    width=None,
                    height=None,
                    size_bytes=None,
                    license=None,
                    license_url=None,
                    source_site="Tavily",
                    extra={"mime_hint_ext": _url_ext(img_url)},
                    hit_kind="image",
                    snippet=desc or None,
                )
            )
    return hits


def _tavily_image(img: Any) -> tuple[str | None, str | None]:
    """把 Tavily 图片项归一化为 (url, description)：可能是字符串或对象。"""
    if isinstance(img, str):
        return img.strip() or None, None
    if isinstance(img, dict):
        url = str(img.get("url") or img.get("image_url") or "").strip()
        desc = str(img.get("description") or img.get("title") or "").strip()
        return url or None, desc or None
    return None, None


def search_bocha(
    terms: list[str],
    api_key: str,
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
    *,
    include: str | None = None,
    exclude: str | None = None,
) -> list[RawHit]:
    """博查 Web Search（通用互联网检索，中文官网/政务/场馆覆盖好，需密钥）。

    官方接口 `POST https://api.bocha.cn/v1/web-search`，头
    `Authorization: Bearer {API KEY}`，返回结构兼容 Bing Search API：
    `data.webPages.value[]`（网页）与 `data.images.value[]`（图片）。

    - `freshness=noLimit`：官方建议不限时间，指定范围可能查不到结果；
    - `summary=true`：返回 `summary`，用于「有来源依据的信息介绍」；
    - `include`/`exclude`：站点白/黑名单。**默认不传 include**——白名单不可能
      穷举所有机构官网，传了反而把真正的官网挡掉；只用 exclude 去内容农场与
      素材图库。
    - 许可：博查不返回授权信息，`license` 一律 None（下游标 `license_known=false`），
      绝不臆造许可。
    """
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": user_agent(),
    }
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms[:2]:
        payload: dict[str, Any] = {
            "query": term,
            "count": max(1, min(50, limit)),
            "freshness": "noLimit",
            "summary": True,
        }
        if include:
            payload["include"] = include
        if exclude:
            payload["exclude"] = exclude
        resp = _post_with_retry(
            BOCHA_WEB_SEARCH_API,
            payload=payload,
            headers=headers,
            timeout=timeout,
            proxy=proxy,
            label="博查",
        )
        if resp.status_code != 200:
            raise ProviderError(f"博查 HTTP {resp.status_code}: {resp.text[:200]}")
        data = _json_or_error(resp, "博查")
        payload_data = data.get("data") if isinstance(data.get("data"), dict) else data
        for r in ((payload_data.get("webPages") or {}).get("value")) or []:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            snippet = _strip_html(str(r.get("summary") or r.get("snippet") or ""))
            hits.append(
                RawHit(
                    title=str(r.get("name") or url),
                    page_url=url,
                    thumb_url=None,
                    original_url=None,
                    mime=None,
                    original_mime=None,
                    width=None,
                    height=None,
                    size_bytes=None,
                    license=None,
                    license_url=None,
                    source_site=(str(r.get("siteName") or "").strip() or "博查 Web Search"),
                    extra={
                        "provider": "bocha",
                        "result_kind": "web",
                        "display_url": str(r.get("displayUrl") or ""),
                    },
                    hit_kind="page",
                    snippet=snippet or None,
                    published=str(r.get("datePublished") or "") or None,
                )
            )
        for r in ((payload_data.get("images") or {}).get("value")) or []:
            if not isinstance(r, dict):
                continue
            content_url = str(r.get("contentUrl") or "").strip()
            host_page = str(r.get("hostPageUrl") or "").strip()
            thumb = str(r.get("thumbnailUrl") or "").strip()
            img_url = content_url or thumb
            if not img_url or img_url in seen:
                continue
            seen.add(img_url)
            fmt = str(r.get("encodingFormat") or "").strip().lower()
            mime = fmt if fmt.startswith("image/") else None
            hits.append(
                RawHit(
                    title=str(r.get("name") or host_page or img_url),
                    page_url=host_page or img_url,
                    thumb_url=thumb or img_url,
                    original_url=img_url,
                    mime=mime,
                    original_mime=mime,
                    width=r.get("width") if isinstance(r.get("width"), int) else None,
                    height=r.get("height") if isinstance(r.get("height"), int) else None,
                    size_bytes=(
                        r.get("contentSize") if isinstance(r.get("contentSize"), int) else None
                    ),
                    license=None,
                    license_url=None,
                    source_site="博查 Web Search",
                    extra={
                        "provider": "bocha",
                        "result_kind": "image",
                        "host_page_url": host_page,
                        "mime_hint_ext": _url_ext(img_url),
                    },
                    hit_kind="image",
                    snippet=_strip_html(str(r.get("name") or "")) or None,
                    published=str(r.get("datePublished") or "") or None,
                )
            )
    return hits


def deepseek_search_api() -> str:
    """生效的 DeepSeek Search 地址：优先配置 DEEPSEEK_BASE_URL，否则官方默认值。"""
    from ..config import get_settings

    try:
        return get_settings().deepseek_search_api
    except Exception:  # 配置异常不应导致检索崩溃，回落官方地址
        return DEEPSEEK_SEARCH_API


def deepseek_fetch_api() -> str:
    """生效的 DeepSeek Fetch 地址：优先配置 DEEPSEEK_BASE_URL，否则官方默认值。"""
    from ..config import get_settings

    try:
        return get_settings().deepseek_fetch_api
    except Exception:
        return DEEPSEEK_FETCH_API


def _deepseek_headers(api_key: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": user_agent(),
    }


def search_deepseek(
    terms: list[str],
    api_key: str,
    limit: int = 8,
    timeout: float = 20.0,
    proxy: str | None = None,
    *,
    ori_question: str | None = None,
) -> list[RawHit]:
    """DeepSeek 官方 Search API（自研搜索引擎，需 `DEEPSEEK_API_KEY`）。

    官方接口 `POST https://api.deepseek.com/v1/tools/search`，头
    `Authorization: Bearer {DeepSeek API Key}`，请求体
    `{query, count, ori_question, localization, need_content}`；
    响应 `results[]` 每项含 `rerank_score`(0~3)、`title`、`url`、`snippet`、
    `summary`、`content`、`site_name`、`date`、`authority`(-1~4)。

    官方文档明确：**Search API 目前不支持图片检索**（图片检索只在 web tools 中提供），
    因此本来源**只产出网页命中**（`hit_kind="page"`），用途有二：

    1. 交给 `pageimages` 进页面提取真实图纸（含被 DeepSeek Fetch 兜底读取的正文）；
    2. 作为「有来源依据的场所信息」（C 组）与语音播报素材。

    红线：不臆造许可（`license=None`，下游标 `license_known=false`）；
    `rerank_score` / `authority` 原样透传，不换算、不夸大。
    """
    headers = _deepseek_headers(api_key)
    hits: list[RawHit] = []
    seen: set[str] = set()
    for term in terms[:2]:
        query = (term or "").strip()[:128]
        if not query:
            continue
        payload: dict[str, Any] = {
            "query": query,
            "count": max(1, min(50, limit)),
            "need_content": False,
        }
        oq = (ori_question or "").strip()[:128]
        if oq:
            payload["ori_question"] = oq
        resp = _post_with_retry(
            deepseek_search_api(),
            payload=payload,
            headers=headers,
            timeout=timeout,
            proxy=proxy,
            label="DeepSeek Search",
        )
        if resp.status_code != 200:
            raise ProviderError(f"DeepSeek Search HTTP {resp.status_code}: {resp.text[:200]}")
        data = _json_or_error(resp, "DeepSeek Search")
        rows = data.get("results")
        if not isinstance(rows, list):
            raise ProviderError("DeepSeek Search 响应缺少 results 数组")
        for r in rows:
            if not isinstance(r, dict):
                continue
            url = str(r.get("url") or "").strip()
            if not url or url in seen:
                continue
            seen.add(url)
            snippet = _strip_html(str(r.get("snippet") or "")) or _strip_html(
                str(r.get("summary") or "")
            )
            score = r.get("rerank_score")
            authority = r.get("authority")
            hits.append(
                RawHit(
                    title=str(r.get("title") or url),
                    page_url=url,
                    thumb_url=None,
                    original_url=None,
                    mime=None,
                    original_mime=None,
                    width=None,
                    height=None,
                    size_bytes=None,
                    license=None,
                    license_url=None,
                    source_site=(str(r.get("site_name") or "").strip() or "DeepSeek Search"),
                    extra={
                        "provider": "deepseek",
                        "result_kind": "web",
                        # 官方相关性/权威度信号原样保留，供排序与界面展示，不做换算
                        "rerank_score": score if isinstance(score, (int, float)) else None,
                        "authority": authority if isinstance(authority, int) else None,
                        "summary_chars": len(str(r.get("summary") or "")),
                    },
                    hit_kind="page",
                    snippet=snippet or None,
                    published=(str(r.get("date") or "").strip() or None),
                )
            )
    return hits


def fetch_deepseek_page(
    url: str,
    api_key: str,
    timeout: float = 25.0,
    proxy: str | None = None,
) -> tuple[str | None, str]:
    """DeepSeek 官方 Fetch API：读取单个网页并返回 Markdown 正文。

    官方接口 `POST {base}/v1/tools/fetch`，头 `Authorization: Bearer {key}`，
    请求体 `{url}`（≤8192 字符），响应 `{title, content}`（content 为 Markdown 文本）。

    **实测能力边界（2026-12-11，research/runs/s210c/fetch_probe.txt）**：
    返回的正文是**纯文本**，图片语法与图片地址被完全剥离
    （百度百科 24033 字符、travelchinaguide 8830 字符、bcia 245 字符，
    三者 `![` / `<img>` / `http` 计数均为 0）。因此本函数**只能用于取回资料正文**
    （给 C 组信息条目与语音播报当素材），**不能**用于提取图纸。
    图纸仍由 `pageimages` 直连 HTML 提取，图片本体仍走本项目 SSRF 安全下载器。
    """
    target = (url or "").strip()
    if not target or len(target) > 8192:
        raise ProviderError("DeepSeek Fetch：url 为空或超过 8192 字符")
    resp = _post_with_retry(
        deepseek_fetch_api(),
        payload={"url": target},
        headers=_deepseek_headers(api_key),
        timeout=timeout,
        proxy=proxy,
        label="DeepSeek Fetch",
    )
    if resp.status_code != 200:
        raise ProviderError(f"DeepSeek Fetch HTTP {resp.status_code}: {resp.text[:200]}")
    data = _json_or_error(resp, "DeepSeek Fetch")
    content = data.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ProviderError("DeepSeek Fetch 未返回正文内容")
    title = data.get("title")
    return (str(title).strip() or None if isinstance(title, str) else None), content
