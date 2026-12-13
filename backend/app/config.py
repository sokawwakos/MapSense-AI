"""安全配置：只从环境变量 / 本地 .env 读取密钥。

安全约束（任务书第 5 节）：
- 密钥绝不硬编码、绝不进前端、绝不进日志、绝不进 Git。
- 本模块是唯一读取密钥的地方，其他模块只能拿到 `Settings` 对象。
- `Settings.__repr__` 已屏蔽密钥，避免意外打印。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """应用配置。字段名与 .env.example 中的变量名一一对应。"""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    whu_ai_base_url: str = "https://maas.whu.edu.cn/v1"
    whu_ai_api_key: SecretStr | None = None
    whu_ai_primary_model: str = "deepseek-flash"
    whu_ai_fallback_model: str = "qwen-flash"

    # S2-10 互联网检索密钥（可选；未配置时仅 Wikimedia Commons / Openverse 可用）
    brave_search_api_key: SecretStr | None = None
    tavily_api_key: SecretStr | None = None
    # S2-10B 博查 Web Search（通用中文互联网检索，补齐开放图片库覆盖不到的
    # 官网/政务/场馆导览类来源）。密钥由用户自行配置，代码不读取也不输出其值。
    bocha_api_key: SecretStr | None = None
    # S2-10C DeepSeek 官方 Tool APIs（Search + Fetch，自研搜索引擎 + 网页正文读取）。
    # 与对话模型密钥相互独立：这里的 key 只用于 /v1/tools/search 与 /v1/tools/fetch，
    # 不影响 WHU AI 开发模型（仍为 WHU Qwen Flash / deepseek-flash）。
    deepseek_model_enabled: bool = False
    external_model_rules_confirmed: bool = False
    deepseek_model: str = "deepseek-flash"
    deepseek_tools_enabled: bool = False
    deepseek_api_key: SecretStr | None = None
    # DeepSeek 出站基址（可选，默认官方 https://api.deepseek.com）。
    # 只影响 /v1/tools/search 与 /v1/tools/fetch 两个官方 Tool API 的地址前缀，
    # 不改变鉴权方式、响应解析或任何安全校验。
    deepseek_base_url: str = "https://api.deepseek.com"
    # S2-10 出站 User-Agent（可选）。留空用 providers.DEFAULT_USER_AGENT。
    # Wikimedia 机器人政策要求 UA 描述用途并含可回拨的联系方式，部署时应填团队真实邮箱；
    # 注意 UA 中不要出现 example.com 之类的占位域名（Wikimedia 会直接 403）。
    search_user_agent: str = ""
    # 出站代理（可选）。部分网络环境直接访问国外 CDN（Wikimedia/Brave/Tavily）
    # 会触发 SSL EOF，需经本地代理出站；留空则直连。
    outbound_proxy: str | None = None
    # S2-10 可选：本地代理以 fake-IP 模式接管 DNS 时（如 Clash TUN），本机解析外网
    # 域名会得到 198.18.0.0/15 之类的保留段地址，SSRF 校验会误判为"内网地址"而拒绝
    # 一切外网图片。此处显式列出**仅属于 fake-IP 池**的网段作为例外。
    # 默认空字符串 = 完全不例外，行为与旧版一致；且只有配置了 OUTBOUND_PROXY 时例外才生效
    # （因为真实连接由代理侧重新解析域名，本机 IP 只是占位）。绝不允许填写私网/回环段。
    ssrf_fake_ip_cidrs: str = ""

    ai_request_timeout: float = 60.0
    ai_max_retries: int = 2
    ai_retry_backoff: float = 1.5
    ai_enable_fallback: bool = True

    # ---- S2-10C 解析性能保护 -------------------------------------------------
    # 色彩连通域解析器的全部阈值都是**像素绝对值**（MIN_REGION_AREA 等），
    # 因此降采样会改变结果，必须作为一次显式、可回溯的变换记录，而不是偷偷做。
    # 4 MP 是本轮**待验证**的解析像素上限（见 docs/PROGRESS.md 的降采样对照），
    # 不是永久固定标准；设为 0 表示不降采样。
    max_parse_pixels: int = 4_000_000
    #: 单次解析的墙钟超时（秒）。超时后任务置 failed 并如实反馈，避免后台无限运行。
    # 实测（香港紅磡站公开 CC0 图纸 3000x4000，本机）：0.25MP 2.8s / 0.5MP 10.5s /
    # 1MP 56.5s / 2MP 607s / 4MP 1149s，耗时随像素超线性增长。
    # 因此上限 4MP 时超时必须高于 ~1150s，否则会把「能算完」的图纸误判为失败。
    parse_timeout_seconds: float = 1800.0
    #: 同时进行的解析任务数上限（防止并发上传把 CPU 打满后所有任务都出不来）。
    parse_max_concurrency: int = 2

    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_env: str = "development"
    app_cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    log_level: str = "INFO"
    log_request_body: bool = False

    @property
    def has_api_key(self) -> bool:
        return self.whu_ai_api_key is not None and bool(
            self.whu_ai_api_key.get_secret_value().strip()
        )

    @property
    def has_brave_key(self) -> bool:
        return self.brave_search_api_key is not None and bool(
            self.brave_search_api_key.get_secret_value().strip()
        )

    @property
    def has_tavily_key(self) -> bool:
        return self.tavily_api_key is not None and bool(
            self.tavily_api_key.get_secret_value().strip()
        )

    @property
    def has_bocha_key(self) -> bool:
        return self.bocha_api_key is not None and bool(
            self.bocha_api_key.get_secret_value().strip()
        )

    @property
    def has_deepseek_key(self) -> bool:
        return self.deepseek_tools_enabled and self.deepseek_api_key is not None and bool(
            self.deepseek_api_key.get_secret_value().strip()
        )

    @property
    def deepseek_search_api(self) -> str:
        """DeepSeek Search Tool API 完整地址（由 DEEPSEEK_BASE_URL 拼出）。"""
        return self.deepseek_base_url.rstrip("/") + "/v1/tools/search"

    @property
    def deepseek_fetch_api(self) -> str:
        """DeepSeek Fetch Tool API 完整地址（由 DEEPSEEK_BASE_URL 拼出）。"""
        return self.deepseek_base_url.rstrip("/") + "/v1/tools/fetch"

    def search_provider_key(self, provider: str) -> str | None:
        """取检索来源的密钥明文（仅用于当场构造出站请求头）。

        未配置返回 None。调用方不得把返回值写入日志、响应或持久化数据。
        """
        if provider == "deepseek" and not self.deepseek_tools_enabled:
            return None
        raw = {
            "brave": self.brave_search_api_key,
            "tavily": self.tavily_api_key,
            "bocha": self.bocha_api_key,
            "deepseek": self.deepseek_api_key,
        }.get(provider)
        if raw is None:
            return None
        value = raw.get_secret_value().strip()
        return value or None

    @property
    def httpx_proxy(self) -> str | None:
        """httpx 出站代理 URL（供搜索/下载客户端使用；httpx 0.26+ 用 proxy=）。"""
        proxy = (self.outbound_proxy or "").strip()
        return proxy or None

    @property
    def fake_ip_cidrs(self) -> list[str]:
        """SSRF 校验的 fake-IP 例外网段原文（仅在配置了出站代理时交给下载器使用）。

        安全不变式（拒绝回环/私网/链路本地/保留段）由 `search.download` 单点实现，
        这里只负责把配置拆成列表，不做任何放行判断。
        """
        if not self.httpx_proxy:
            return []
        return [c.strip() for c in self.ssrf_fake_ip_cidrs.split(",") if c.strip()]

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.app_cors_origins.split(",") if o.strip()]

    def __repr__(self) -> str:  # 防止密钥被意外打印
        key_state = "SET" if self.has_api_key else "MISSING"
        ds_state = "SET" if self.has_deepseek_key else "MISSING"
        return (
            f"Settings(base_url={self.whu_ai_base_url!r}, api_key={key_state}, "
            f"primary={self.whu_ai_primary_model!r}, "
            f"fallback={self.whu_ai_fallback_model!r}, "
            f"deepseek_key={ds_state}, env={self.app_env!r})"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
