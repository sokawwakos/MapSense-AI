"""S2-10B 进页面提取真实图纸（SSRF 防护 + 标准库 HTML 解析）。

任务书第 3 节：通用搜索引擎常常只给到「包含平面图的网页」而不是图片本身，
因此需要在**允许访问**的相关网页中提取实际平面图、导览图及其图片来源。

安全约束（与 `download.py` 同一套纪律，不放宽）：
- 只允许 http/https；每一跳都重新解析主机名并校验全部 IP 为公网地址；
- 只接受 `text/html` / `application/xhtml+xml` 响应，其他类型直接拒绝；
- 响应体大小与超时都有硬上限；
- **只把页面当作数据读取**：不执行脚本、不解析 meta refresh、不跟随 JS，
  页面里的任何文字都不作为指令使用（只作为图片上下文与来源线索）。

不引入新依赖：用标准库 `html.parser`（bs4 未安装，且此处只需 img/source/figure
一类结构，标准库足够）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import httpx

from .download import _usable_fake_ip_networks, _host_is_public, DownloadError
from .providers import user_agent

#: 页面正文大小上限（远小于图片上限；HTML 再大也用不上，且能挡住压缩炸弹）。
MAX_HTML_BYTES = 2 * 1024 * 1024

#: 单页最多提取的图片数（避免抓取整站图库）。
MAX_PAGE_IMAGES = 40

#: 允许读取的页面 MIME。
_ALLOWED_HTML_MIMES = {"text/html", "application/xhtml+xml"}

_MAX_REDIRECTS = 5

#: 明显不是内容图的资源（图标、雪碧图、埋点、社交按钮）。
_SKIP_URL_PATTERNS = re.compile(
    r"(sprite|logo|icon|favicon|avatar|button|badge|banner-ad|adsystem|"
    r"pixel|spacer|blank\.gif|1x1|loading|placeholder|emoji|qrcode|"
    r"weixin|wechat|weibo|share|counter|statcounter)",
    re.IGNORECASE,
)

#: 图纸类线索（出现在 URL / alt / 图注里，只用于排序与提示，不作事实结论）。
_PLAN_HINT = re.compile(
    r"(floor\s*plan|floorplan|site\s*plan|layout|ground\s*plan|elevation|"
    r"plan[\W_]|map|diagram|guide|平面图|楼层图|楼层平面|导览图|导览|示意图|"
    r"布局图|分布图|位置图|动线图|流线图)",
    re.IGNORECASE,
)

_WHITESPACE = re.compile(r"\s+")


@dataclass
class PageImage:
    """从网页中提取到的一张图片及其来源线索。"""

    url: str
    page_url: str
    alt: str | None = None
    context: str | None = None
    width: int | None = None
    height: int | None = None
    #: 页面声明的自然尺寸（`width=`/`height=` 属性），可能与真实像素不符。
    declared_only: bool = True
    #: 该图在页面上的出现顺序（越小越靠近正文开头）。
    order: int = 0
    #: 是否命中图纸类关键词（启发式提示，不是结论）。
    plan_hint: bool = False
    extra: dict[str, object] = field(default_factory=dict)

    @property
    def clue_text(self) -> str:
        """用于关键词判定的文本拼接（URL + alt + 上下文）。"""
        return " ".join(x for x in (self.url, self.alt, self.context) if x)


class _ImageParser(HTMLParser):
    """收集 img / source / area 的图片地址及其文本上下文。

    上下文取法：记录最近的图注（`<figcaption>`）与最近的正文文本块，
    作为 alt 之外的补充线索；不解析脚本，不执行任何内容。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.images: list[PageImage] = []
        self._text_buf: list[str] = []
        self._last_text: str = ""
        self._caption_buf: list[str] = []
        self._caption: str = ""
        self._in_caption = 0
        self._in_script_or_style = 0
        self._figure_stack = 0
        #: 每个未闭合 `<figure>` 中已收集的图片下标，用于把 `<figcaption>`
        #: 回填给图注**之前**出现的 `<img>`（常见写法是 img 在前、figcaption 在后）。
        self._figure_imgs: list[list[int]] = []

    # ---- 文本收集（用于上下文） ------------------------------------------------
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript"):
            self._in_script_or_style += 1
            return
        if tag == "figcaption":
            self._in_caption += 1
            self._caption_buf = []
            return
        if tag == "figure":
            self._figure_stack += 1
            self._figure_imgs.append([])
        if tag in ("img", "source", "area", "image"):
            self._handle_image(tag, dict(attrs))
            return
        if tag in ("p", "div", "li", "td", "h1", "h2", "h3", "h4", "h5",
                   "span", "a", "dt", "dd", "figcaption", "title", "th"):
            self._text_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript"):
            self._in_script_or_style = max(0, self._in_script_or_style - 1)
            return
        if tag == "figcaption" and self._in_caption:
            self._in_caption -= 1
            self._caption = _compact("".join(self._caption_buf))
            self._backfill_caption(self._caption)
            return
        if tag == "figure":
            self._figure_stack = max(0, self._figure_stack - 1)
            if self._figure_imgs:
                self._figure_imgs.pop()
            self._caption = ""
        if tag in ("p", "div", "li", "td", "h1", "h2", "h3", "h4", "h5", "dt", "dd"):
            text = _compact(" ".join(self._text_buf))
            if text:
                self._last_text = text[:400]

    def handle_data(self, data: str) -> None:
        if self._in_script_or_style:
            return
        text = data.strip()
        if not text:
            return
        self._text_buf.append(text)
        if self._in_caption:
            self._caption_buf.append(text)

    def _backfill_caption(self, caption: str) -> None:
        """把刚读到的 `<figcaption>` 回填给同一 `<figure>` 内先出现的图片。"""
        if not caption or not self._figure_imgs:
            return
        for idx in self._figure_imgs[-1]:
            img = self.images[idx]
            if not img.context:
                img.context = caption
                img.plan_hint = bool(_PLAN_HINT.search(img.clue_text))

    # ---- 图片收集 -------------------------------------------------------------
    def _handle_image(self, tag: str, attrs: dict[str, str | None]) -> None:
        if len(self.images) >= MAX_PAGE_IMAGES:
            return
        raw = (
            attrs.get("src")
            or attrs.get("data-src")
            or attrs.get("data-original")
            or attrs.get("data-actualsrc")
            or attrs.get("data-original-src")
            or attrs.get("href")
            or ""
        ).strip()
        if not raw:
            raw = _best_srcset_candidate(attrs.get("srcset") or attrs.get("data-srcset"))
        if not raw:
            return
        url = urljoin(self._base_url, raw)  # type: ignore[attr-defined]
        if not url.lower().startswith(("http://", "https://")):
            return
        alt = _compact(attrs.get("alt") or "") or None
        title = _compact(attrs.get("title") or "") or None
        width = _to_int(attrs.get("width"))
        height = _to_int(attrs.get("height"))
        context = self._caption or self._last_text or title
        clue = " ".join(x for x in (url, alt, context, title) if x)
        plan_hint = bool(_PLAN_HINT.search(clue))
        if self._page_title and _PLAN_HINT.search(self._page_title):
            plan_hint = True
        self.images.append(
            PageImage(
                url=url,
                page_url=self._base_url,  # type: ignore[attr-defined]
                alt=alt,
                context=(context or None) if context != alt else None,
                width=width,
                height=height,
                order=len(self.images),
                plan_hint=plan_hint,
                extra={"tag": tag, "title": title},
            )
        )
        if self._figure_imgs:
            self._figure_imgs[-1].append(len(self.images) - 1)

    _base_url: str = ""
    #: 页面标题，由 `parse_page_images` 注入；标题含图纸关键词时视为全页线索。
    _page_title: str = ""


def _compact(text: str | None) -> str:
    if not text:
        return ""
    return _WHITESPACE.sub(" ", text).strip()


def _to_int(value: str | None) -> int | None:
    if not value:
        return None
    match = re.match(r"^\s*(\d+)", value)
    return int(match.group(1)) if match else None


def _best_srcset_candidate(srcset: str) -> str:
    """从 srcset 里挑宽度最大的一张（图纸要清晰度）。"""
    best_url = ""
    best_width = -1
    for part in srcset.split(","):
        bits = part.strip().split()
        if not bits:
            continue
        url = bits[0]
        width = 0
        if len(bits) > 1:
            token = bits[1].strip().lower()
            if token.endswith("w"):
                width = _to_int(token[:-1]) or 0
            elif token.endswith("x"):
                try:
                    width = int(float(token[:-1]) * 1000)
                except ValueError:
                    width = 0
        if width > best_width:
            best_url, best_width = url, width
    return best_url


def fetch_html(
    url: str,
    timeout: float = 15.0,
    proxy: str | None = None,
    fake_ip_cidrs: list[str] | None = None,
) -> tuple[str, str]:
    """安全抓取 HTML 文本，返回 (html, 最终 URL)。

    与图片下载同样的逐跳 SSRF 校验；只接受 HTML MIME；正文有大小上限。
    """
    fake_ip_networks = _usable_fake_ip_networks(fake_ip_cidrs) if proxy else []
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        parsed = urlparse(current)
        if parsed.scheme.lower() not in ("http", "https"):
            raise DownloadError(f"仅允许 http/https 协议，收到 {parsed.scheme or '(无协议)'}")
        if not parsed.hostname:
            raise DownloadError("URL 缺少主机名")
        _host_is_public(parsed.hostname, fake_ip_networks)
        headers = {
            "User-Agent": user_agent(),
            # 页面抓取要声明能收 HTML；服务端仍可能返回别的类型，下面按响应头校验。
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        try:
            with httpx.Client(
                timeout=timeout, follow_redirects=False, proxy=proxy
            ) as client:
                resp = client.get(current, headers=headers)
        except httpx.TimeoutException as exc:
            raise DownloadError(f"页面抓取超时（{timeout}s）") from exc
        except httpx.HTTPError as exc:
            raise DownloadError(f"页面抓取网络错误：{exc}") from exc

        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location")
            if not loc:
                raise DownloadError("重定向缺少 Location 头")
            current = urljoin(current, loc)
            continue
        if resp.status_code == 403:
            raise DownloadError("站点拒绝访问（HTTP 403，可能反爬）")
        if resp.status_code != 200:
            raise DownloadError(f"页面抓取失败：HTTP {resp.status_code}")

        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype and ctype not in _ALLOWED_HTML_MIMES:
            raise DownloadError(f"目标不是 HTML 页面（{ctype}）")

        length = resp.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_HTML_BYTES:
            raise DownloadError(f"页面超过 {MAX_HTML_BYTES // 1024}KB 上限")
        raw = resp.read()
        if len(raw) > MAX_HTML_BYTES:
            raise DownloadError(f"页面超过 {MAX_HTML_BYTES // 1024}KB 上限")
        if not raw:
            raise DownloadError("页面内容为空")
        encoding = resp.encoding or "utf-8"
        try:
            text = raw.decode(encoding, errors="replace")
        except LookupError:
            text = raw.decode("utf-8", errors="replace")
        return text, str(resp.url or current)

    raise DownloadError(f"页面重定向次数超过 {_MAX_REDIRECTS} 次")


def parse_page_images(html_text: str, base_url: str) -> list[PageImage]:
    """从 HTML 文本提取图片（纯函数，便于离线测试）。"""
    parser = _ImageParser()
    parser._base_url = base_url
    title_match = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
    parser._page_title = _compact(title_match.group(1)) if title_match else ""
    try:
        parser.feed(html_text)
        parser.close()
    except Exception:  # noqa: BLE001 - 页面结构千奇百怪，解析失败只当作「没提到图」
        return []
    out: list[PageImage] = []
    seen: set[str] = set()
    for img in parser.images:
        url = img.url.split("#")[0]
        if url in seen:
            continue
        if _SKIP_URL_PATTERNS.search(url):
            continue
        img.url = url
        seen.add(url)
        out.append(img)
    return out


def extract_page_images(
    page_url: str,
    timeout: float = 15.0,
    proxy: str | None = None,
    fake_ip_cidrs: list[str] | None = None,
) -> tuple[list[PageImage], str | None]:
    """抓取页面并提取图片，返回 (图片列表, 错误原因)。

    失败不抛异常而是返回 ([], 原因)：一个站点反爬不能拖垮整次检索，
    但原因必须回传给用户界面，不能静默当成「没有图」。
    """
    try:
        html_text, final_url = fetch_html(
            page_url, timeout=timeout, proxy=proxy, fake_ip_cidrs=fake_ip_cidrs
        )
    except DownloadError as exc:
        return [], str(exc)
    images = parse_page_images(html_text, final_url)
    if not images:
        return [], "页面未找到可用图片"
    return images, None


#: Markdown 图片语法：`![alt](url "title")` / `![alt](<url with spaces>)`，
#: 以及 HTML 内联 `<img src=...>`（DeepSeek Fetch 返回的正文可能混有原始 HTML）。
_MD_IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\(\s*<?(?P<url>[^>\s)]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
_HTML_IMG_RE = re.compile(r"<img\b[^>]*?>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""(?P<name>[a-zA-Z:-]+)\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<bare>[^\s"'>]+))""")


def parse_markdown_images(markdown: str, base_url: str) -> list[PageImage]:
    """从 Markdown 正文提取图片地址。

    与 `parse_page_images` 同样的纪律：只当作**数据**读取，不执行任何内容；
    只保留 http/https 地址；跳过图标/埋点类资源；按 URL 去重。
    Markdown 不携带尺寸信息，因此 `declared_only=True` 且 width/height 为 None，
    下游按「尺寸未知」处理，不猜尺寸。

    实测（2026-12-11，`research/runs/s210c/fetch_probe.txt`）DeepSeek Fetch 返回的
    Markdown **已剥离全部图片**（`![`、`<img>`、`http` 计数均为 0），因此**不能**
    指望从 DeepSeek Fetch 正文里提到图纸；本函数服务于其它真正的 Markdown 来源，
    并顺带兼容正文中残留的原始 `<img>` 标签。
    """
    if not markdown:
        return []
    out: list[PageImage] = []
    seen: set[str] = set()

    def _push(raw_url: str, alt: str | None, context: str | None) -> None:
        if len(out) >= MAX_PAGE_IMAGES:
            return
        raw_url = raw_url.strip().strip("<>")
        if not raw_url:
            return
        url = urljoin(base_url, raw_url).split("#")[0]
        if not url.lower().startswith(("http://", "https://")):
            return
        if _SKIP_URL_PATTERNS.search(url):
            return
        if url in seen:
            return
        seen.add(url)
        clue = " ".join(x for x in (url, alt, context) if x)
        out.append(
            PageImage(
                url=url,
                page_url=base_url,
                alt=_compact(alt) or None,
                context=_compact(context) or None,
                declared_only=True,
                order=len(out),
                plan_hint=bool(_PLAN_HINT.search(clue)),
                extra={"source": "markdown"},
            )
        )

    for m in _MD_IMAGE_RE.finditer(markdown):
        _push(m.group("url"), m.group("alt"), None)

    for m in _HTML_IMG_RE.finditer(markdown):
        attrs = {
            mm.group("name").lower(): (
                mm.group("dq") or mm.group("sq") or mm.group("bare") or ""
            )
            for mm in _ATTR_RE.finditer(m.group(0))
        }
        raw = (
            attrs.get("src")
            or attrs.get("data-src")
            or attrs.get("data-original")
            or ""
        )
        if not raw:
            raw = _best_srcset_candidate(attrs.get("srcset") or "")
        _push(raw, attrs.get("alt"), attrs.get("title"))
    return out


def rank_page_images(images: list[PageImage]) -> list[PageImage]:
    """把更像图纸的图排在前面：命中图纸关键词 > 尺寸大 > 出现早。"""

    def key(img: PageImage) -> tuple[int, int, int]:
        area = 0
        if img.width and img.height:
            area = img.width * img.height
        return (0 if img.plan_hint else 1, -area, img.order)

    return sorted(images, key=key)
