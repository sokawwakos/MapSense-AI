"""S2-10 外部图片下载（SSRF 防护）。

任务书第 4 节：
- 限制协议（仅 http / https）、文件大小、文件类型；
- 防止访问本机及内网地址（回环 / 私网 / 链路本地 / 保留地址）；
- 不执行网页中包含的指令或代码（只把响应当作二进制图片字节读取）。

实现要点：
- 每次跳转都重新做「解析主机名 → 校验解析出的全部 IP 为公网地址」；
- 校验通过后再发起请求，把 DNS 重绑定窗口压到最小；
- 仅读取允许的图片 MIME，超出大小上限立即中止。

fake-IP 例外（可选、默认关闭）：
- 本地代理以 fake-IP 模式接管 DNS 时，外网域名会被解析成 198.18.0.0/15 之类的
  保留段占位地址，真实连接由代理侧重新解析。此时可显式传入 `fake_ip_cidrs`
  把这些**占位网段**排除在"内网"判定之外。
- 该例外只在同时配置了出站代理时生效（否则本机 IP 就是真实目标，必须严格校验）；
- 例外网段若与任何硬禁止网段（回环 / RFC1918 私网 / 链路本地 / CGNAT / 组播 /
  保留段）重叠，则整条例外被丢弃，因此真实内网永远无法通过该开关被访问。
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urljoin, urlparse

import httpx

from .providers import user_agent

#: 任何情况下都禁止访问的网段（回环 / 私网 / 链路本地 / CGNAT / 组播 / 保留）。
#: 注意：不含 198.18.0.0/15（benchmarking 段，是 fake-IP 代理的常用占位段），
#: 其余内网语义网段全部在此，例外开关无法覆盖它们。
_HARD_BLOCKED_NETS: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = [
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/12"),
]


def _usable_fake_ip_networks(cidrs: list[str] | None) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    """把配置里的 fake-IP 网段解析成网络对象，丢弃与硬禁止网段重叠的条目。"""
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in cidrs or []:
        raw = raw.strip()
        if not raw:
            continue
        try:
            net = ipaddress.ip_network(raw, strict=False)
        except ValueError:
            continue
        if any(net.overlaps(blocked) for blocked in _HARD_BLOCKED_NETS):
            continue
        nets.append(net)
    return nets

#: 仅允许的公网协议。
_ALLOWED_SCHEMES = {"http", "https"}

#: 下载内容大小上限（与 P01 上传上限一致）。
MAX_DOWNLOAD_BYTES = 12 * 1024 * 1024

#: 允许的图片 MIME（与解析引擎 cv2.imdecode 支持范围一致）。
_ALLOWED_MIMES: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/bmp": "bmp",
    "image/webp": "webp",
}

_MAX_REDIRECTS = 5


class DownloadError(ValueError):
    """外部图片下载失败或触发安全限制。"""


def _host_is_public(
    host: str,
    fake_ip_networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] | None = None,
) -> bool:
    """解析主机名的全部地址，任一为非公网即拒绝。

    `fake_ip_networks` 为已通过 `_usable_fake_ip_networks` 过滤的占位网段：
    命中这些网段的地址视为「代理侧会重新解析」的 fake-IP 而放行；
    其余非公网地址（含全部真实内网段）一律拒绝。
    """
    if not host:
        raise DownloadError("URL 缺少主机名")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise DownloadError(f"无法解析主机 {host}: {exc}") from exc
    if not infos:
        raise DownloadError(f"主机 {host} 没有可解析地址")
    for info in infos:
        raw = info[4][0]
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError as exc:
            raise DownloadError(f"无法解析 IP 地址 {raw}") from exc
        if ip.is_global:
            continue
        if any(ip.version == net.version and ip in net for net in fake_ip_networks or []):
            continue
        raise DownloadError(f"拒绝访问非公网地址 {raw}（防内网/本机访问）")
    return True


def _parse_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise DownloadError(f"仅允许 http/https 协议，收到 {parsed.scheme or '(无协议)'}")
    if not parsed.hostname:
        raise DownloadError("URL 缺少主机名")
    return url


def download_image(
    url: str,
    timeout: float = 20.0,
    proxy: str | None = None,
    fake_ip_cidrs: list[str] | None = None,
) -> tuple[bytes, str, str]:
    """下载远程图片，返回 (字节, mime, 扩展名)。

    只允许 http/https 公网地址，逐跳校验重定向目标，限制大小与 MIME。
    `fake_ip_cidrs` 仅在同时提供 `proxy` 时生效（见模块文档）。
    """
    fake_ip_networks = _usable_fake_ip_networks(fake_ip_cidrs) if proxy else []
    current = _parse_url(url)
    for _ in range(_MAX_REDIRECTS + 1):
        parsed = urlparse(current)
        _host_is_public(parsed.hostname or "", fake_ip_networks)

        # 与检索来源使用同一个描述性 User-Agent：Wikimedia 机器人政策要求 UA 内含
        # 联系方式，否则 upload/thumb 站点直接返回 403（实测 UA 不合规 403、合规 200；
        # 且联系邮箱用占位域名 example.com 也会被拒，见 providers.DEFAULT_USER_AGENT）。
        headers = {
            "User-Agent": user_agent(),
            # Accept 必须是宽口径：Openverse 的 /thumb/ 端点对闭合的 MIME 列表直接
            # 返回 406 Not Acceptable（实测 `image/png,image/jpeg,...` → 406，
            # `image/*` 或 `*/*` → 200 image/jpeg）。真正允许哪些格式由下面对响应
            # Content-Type 的白名单校验决定，不靠请求头表达。
            "Accept": "image/*,*/*;q=0.8",
        }
        try:
            with httpx.Client(
                timeout=timeout, follow_redirects=False, proxy=proxy
            ) as client:
                resp = client.get(current, headers=headers)
        except httpx.TimeoutException as exc:
            raise DownloadError(f"下载超时（{timeout}s）") from exc
        except httpx.HTTPError as exc:
            raise DownloadError(f"网络错误：{exc}") from exc

        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("location")
            if not loc:
                raise DownloadError("重定向缺少 Location 头")
            current = urljoin(current, loc)
            continue

        if resp.status_code != 200:
            raise DownloadError(f"下载失败：HTTP {resp.status_code}")

        ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ctype not in _ALLOWED_MIMES:
            raise DownloadError(f"不支持的图片类型 {ctype or '(未知)'}")

        length = resp.headers.get("content-length")
        if length and length.isdigit() and int(length) > MAX_DOWNLOAD_BYTES:
            raise DownloadError(f"图片超过 {MAX_DOWNLOAD_BYTES // (1024 * 1024)}MB 上限")

        data = resp.read()
        if len(data) > MAX_DOWNLOAD_BYTES:
            raise DownloadError(f"图片超过 {MAX_DOWNLOAD_BYTES // (1024 * 1024)}MB 上限")
        if not data:
            raise DownloadError("下载内容为空")
        return data, ctype, _ALLOWED_MIMES[ctype]

    raise DownloadError(f"重定向次数超过 {_MAX_REDIRECTS} 次")
