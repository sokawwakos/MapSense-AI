"""S2-10 检索服务的数据结构。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class IntentExtraction(BaseModel):
    """模型对用户查询的意图解析结果（结构化校验，绝不编造）。

    模型只负责把用户话术转成「建筑 / 楼层 / 检索词」，事实仍由检索服务获取。
    """

    building: str | None = Field(default=None, description="建筑名称，无法确定填 null")
    floor: str | None = Field(default=None, description="识别的楼层，如「二层」，无法确定填 null")
    floor_level: int | None = Field(default=None, description="楼层序号，地下为负，无法确定填 null")
    search_terms: list[str] = Field(
        default_factory=list,
        description="最可能找到公开平面图的检索词（中英混合，中文在前）",
    )
    terms_zh: list[str] = Field(
        default_factory=list,
        description="中文检索词：站内平面图、楼层导览图、候车大厅布局、进出站示意图等",
    )
    terms_en: list[str] = Field(
        default_factory=list,
        description="英文检索词：floor plan / level map / wayfinding / concourse layout 等",
    )
    building_en: str | None = Field(
        default=None,
        description="建筑的官方英文名（英文图库检索与跨语言相关性判定用），无法确定填 null",
    )


class SearchIntent(BaseModel):
    """返回给前端的意图解析结果。"""

    building: str | None = None
    floor: str | None = None
    floor_level: int | None = None
    search_terms: list[str] = Field(default_factory=list)
    #: 中文/英文分维度检索词（多语言扩展），便于界面展示「用了哪些词去搜」。
    terms_zh: list[str] = Field(default_factory=list)
    terms_en: list[str] = Field(default_factory=list)
    #: 建筑英文名：图库按名称检索与跨语言相关性判定都依赖它。
    building_en: str | None = None
    source: str = "heuristic"  # ai | heuristic


class LocalMatch(BaseModel):
    """本地空间库命中项。"""

    map_id: str
    title: str
    building: str | None = None
    floor_name: str | None = None
    level: int | None = None


class SearchCandidate(BaseModel):
    """一条互联网候选平面图。

    红线：建筑 / 楼层 / 许可 / 格式无法确认时显式标记未知（None / false），
    绝不编造。original_url 为原始来源链接，thumb 为后端代理的预览图地址。
    """

    id: str
    title: str
    building: str | None = None
    floor: str | None = None
    floor_level: int | None = None
    thumb_url: str | None = None
    original_url: str
    source_site: str
    license: str | None = None
    license_url: str | None = None
    license_known: bool = False
    mime: str | None = None
    original_mime: str | None = None
    format_supported: bool = False
    #: 格式是否由来源元数据确认（true）；false 时 format_supported 只来自链接后缀推断，
    #: 下载环节仍会按真实 Content-Type 二次校验，不作为已确认事实展示。
    format_confirmed: bool = False
    #: 来源未声明格式时的后缀提示（如 "jpg"），仅用于展示与导入判定。
    format_hint: str | None = None
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None
    relevance: float = 0.0
    note: str | None = None

    # ---- S2-10B 多源增强字段 -------------------------------------------------
    #: 命中来源：wikimedia / openverse / brave / tavily / bocha / page_extract。
    provider: str = "unknown"
    #: 结果所在网页地址（进页面提取的入口）；来源直接给图片时也可能有。
    page_url: str | None = None
    #: 结果本身是图片还是网页（image / page）。
    hit_kind: str = "image"
    #: 来源域名类别（official / government / venue / design / news / open_media / unknown）。
    source_category: str = "unknown"
    #: 图片/资料类型（floor_plan / site_plan / guide_map / location_map /
    #: exterior_photo / interior_photo / document / unknown）。
    image_type: str = "unknown"
    #: 类型判定依据：keyword = 有关键词依据；unknown = 无法判定（不猜）。
    image_type_confidence: str = "unknown"
    image_type_matched: str | None = None
    #: 是否已核实「确实指向目标建筑」。false 时不得进入空间解析。
    relevance_verified: bool = False
    relevance_basis: str | None = None
    #: A/B/C 分组（见 `classify.group_of`）。
    group: str = "C"
    #: 来源提供的摘要/片段（用于有来源依据的信息介绍），无则 None。
    snippet: str | None = None
    published: str | None = None
    #: 该图是否由「进页面提取」得到（而非搜索引擎直接提供）。
    from_page_extraction: bool = False
    #: 提取来源页面（from_page_extraction 为 true 时有值）。
    extracted_from: str | None = None


class InfoItem(BaseModel):
    """C 类：有可信来源的场所信息条目（用于信息介绍与语音播报）。

    只承载来源真实提供的文本片段，不做任何推断性描述。
    """

    title: str
    url: str
    source_site: str
    source_category: str = "unknown"
    snippet: str | None = None
    published: str | None = None
    provider: str = "unknown"
    #: 网页正文摘要（DeepSeek 官方 Fetch 取回的**第三方网页原文**，已去格式并截断）。
    #: 只作转述素材，原文事实归原页面负责；未读取时为 None，不用推测填充。
    content: str | None = None
    #: 正文页面标题（来自 Fetch 响应的 title，可能与搜索标题不同）。
    content_title: str | None = None
    #: 正文读取方式（当前只有 `deepseek_fetch`），便于界面如实标注来源链路。
    content_reader: str | None = None


class ProviderStat(BaseModel):
    """单个检索来源的启用状态与调用结果（交付要求：记录启用状态、耗时与失败原因）。"""

    provider: str
    enabled: bool
    queried: bool
    #: 调用是否成功返回（false = 调用了但失败，原因见 error）。
    succeeded: bool = False
    elapsed_ms: int | None = None
    hits: int = 0
    #: 本次检索对该来源实际发出的 HTTP 请求次数（付费来源的调用成本口径）。
    #: 例如 DeepSeek Search 每次检索最多 2 次 search 调用，Fetch 兜底每页 1 次。
    calls: int = 0
    image_hits: int = 0
    page_hits: int = 0
    #: 有可下载图片地址且格式受解析引擎支持的数量。
    downloadable: int = 0
    #: 归入 A 类（可进入空间解析）的数量。
    usable_for_parse: int = 0
    #: 进页面提取的补充命中数。
    extracted_hits: int = 0
    error: str | None = None
    note: str | None = None


class SearchResponse(BaseModel):
    """一次检索的完整结果。"""

    query: str
    intent: SearchIntent
    providers_queried: list[str] = Field(default_factory=list)
    providers_available: dict[str, bool] = Field(default_factory=dict)
    local_matches: list[LocalMatch] = Field(default_factory=list)
    results: list[SearchCandidate] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    error: str | None = None

    # ---- S2-10B 多源增强字段 -------------------------------------------------
    #: 各来源启用状态、耗时、命中数与失败原因。
    provider_stats: list[ProviderStat] = Field(default_factory=list)
    #: C 类信息条目（有来源依据的场所信息）。
    info_items: list[InfoItem] = Field(default_factory=list)
    #: 语音播报文本（仅由真实来源摘要拼成；无依据时为空，不编造）。
    broadcast_text: str | None = None
    #: 是否存在可用于空间解析的几何依据（A 类非空）。
    geometry_available: bool = False
    #: 几何依据结论说明；false 时明确「不生成二维/三维地图、拓扑与通行路径」。
    geometry_note: str = ""
    #: 本次检索总耗时（毫秒）。
    elapsed_ms: int = 0
    #: 实际使用的检索词（多语言扩展后的最终列表）。
    terms_used: list[str] = Field(default_factory=list)


class SearchImportRequest(BaseModel):
    """把选定候选图下载并送入已有 P01 解析链路。"""

    download_url: str = Field(description="要下载的平面图 URL（外部地址，后端做 SSRF 校验）")
    title: str
    building: str | None = None
    floor: str | None = None
    floor_level: int | None = None
    license_name: str | None = None
    source_url: str = Field(description="原始来源链接（文件页 / 来源网站）")
    source_site: str = Field(default="互联网检索")
    source_kind: str = "third_party"
