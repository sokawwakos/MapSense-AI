"""FastAPI 应用入口（阶段一：健康检查 + 空间计算 + AI 连通性探测）。

启动：
    .venv\\Scripts\\python.exe -m uvicorn backend.app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from collections.abc import AsyncIterator

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .ai.client import AIClient, AIConfigError, AIError
from .ai.spatial_qa import QaIntentResult
from .ai import decision as decision_mod
from .ai import spatial_qa
from .config import get_settings
from .spatial import maps_store
from .spatial import parse_service
from .spatial.accessible import (
    PROFILE_DESCRIPTIONS,
    PROFILE_LABELS,
    PROFILES,
    transform_map,
)
from .spatial.connectivity import (
    adjacency_report,
    derive_connectors,
    path_report,
    topology_payload,
)
from .spatial.model import MapDocument
from .spatial import sensory
from .spatial.tactile_export import export_tactile_stl, export_tactile_svg
from .spatial.topology import check_consistency, describe_relation
from .search import service as search_service
from .search.schemas import SearchImportRequest, SearchResponse

settings = get_settings()
logging.basicConfig(level=settings.log_level)
logger = logging.getLogger("mapsense")

@asynccontextmanager
async def _app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """启动时回收上一次进程遗留的"解析中"任务（后台线程不会跨进程存活）。"""
    try:
        n = parse_service.recover_orphan_jobs()
        if n:
            logger.warning("启动回收：%s 个解析任务因进程重启被置为 failed", n)
    except Exception:  # noqa: BLE001 —— 回收失败不得阻止服务启动
        logger.exception("解析任务回收失败")
    yield


app = FastAPI(
    title="MapSense AI / 万图可感",
    version="0.1.0",
    description="面向视障人群的 AI 空间信息无障碍转换与交互平台（阶段一骨架）",
    lifespan=_app_lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查。不返回任何密钥信息，只报告是否已配置。"""
    return {
        "status": "ok",
        "version": app.version,
        "env": settings.app_env,
        "ai_key_configured": settings.has_api_key,
        "primary_model": settings.whu_ai_primary_model,
        "fallback_model": settings.whu_ai_fallback_model,
    }


class RelationRequest(BaseModel):
    document: MapDocument
    from_id: str
    to_id: str


@app.post("/api/spatial/relation")
def spatial_relation(req: RelationRequest) -> dict[str, object]:
    """计算两个空间单元的确定性关系（距离/方位/相邻/连通）。"""
    try:
        rel = describe_relation(req.document, req.from_id, req.to_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return rel.__dict__


class ConsistencyRequest(BaseModel):
    document: MapDocument


@app.post("/api/spatial/consistency")
def spatial_consistency(req: ConsistencyRequest) -> dict[str, object]:
    """检查空间几何与拓扑矛盾。"""
    issues = check_consistency(req.document)
    return {
        "issue_count": len(issues),
        "errors": sum(1 for i in issues if i.severity == "error"),
        "warnings": sum(1 for i in issues if i.severity == "warning"),
        "issues": [i.__dict__ for i in issues],
    }


@app.get("/api/maps")
def maps_list() -> list[dict[str, object]]:
    """地图摘要列表（含纠错计数）。"""
    return maps_store.list_maps()


# ---------------------------------------------------------------------------
# S2-10 真实互联网空间检索（本地 → 互联网 → 候选确认 → 解析导入）
# ---------------------------------------------------------------------------


class SearchQuery(BaseModel):
    q: str = Field(min_length=1, max_length=200, description="建筑名或自然语言需求")
    web: bool = Field(default=True, description="是否启用互联网检索")


@app.get("/api/search/capabilities")
def search_capabilities() -> dict[str, object]:
    """各检索来源可用性（不含密钥值，仅供前端展示真实启用状态）。"""
    return search_service.capabilities(settings)


@app.post("/api/search", response_model=SearchResponse)
def search_create(req: SearchQuery) -> SearchResponse:
    """检索：本地空间库优先，同时/随后进行互联网检索。"""
    return search_service.search(req.q, settings, web=req.web)


@app.get("/api/search/thumb")
def search_thumb(url: str) -> Response:
    """代理候选图预览（SSRF 安全：仅公网 http/https，限制大小与类型）。"""
    from .search.download import DownloadError, download_image

    try:
        data, mime, _suffix = download_image(
            url,
            timeout=15.0,
            proxy=settings.httpx_proxy,
            fake_ip_cidrs=settings.fake_ip_cidrs,
        )
    except DownloadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return Response(content=data, media_type=mime)


@app.post("/api/search/import")
def search_import(req: SearchImportRequest) -> dict[str, object]:
    """把选定候选平面图下载并送入已有 P01 解析链路（SSRF 安全下载）。"""
    try:
        return search_service.import_candidate(
            download_url=req.download_url,
            title=req.title,
            building=req.building,
            floor=req.floor,
            floor_level=req.floor_level,
            license_name=req.license_name,
            source_url=req.source_url,
            source_site=req.source_site,
            source_kind=req.source_kind,
            proxy=settings.httpx_proxy,
            fake_ip_cidrs=settings.fake_ip_cidrs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# P01 地图解析工作台（上传 → 解析 → 预览 → 导入）
# 注意：这些 /api/maps/parse* 路由必须注册在 /api/maps/{map_id} 之前
# ---------------------------------------------------------------------------


@app.get("/api/maps/parse")
def parse_list() -> list[dict[str, object]]:
    """全部解析任务及状态。"""
    return parse_service.list_jobs()


@app.post("/api/maps/parse", status_code=202)
async def parse_create(
    file: UploadFile = File(description="平面图图片（png/jpg/jpeg/bmp/webp）"),
    title: str = Form(""),
    map_id: str = Form(""),
    is_real_place: bool = Form(True),
    source_kind: str = Form("third_party"),
    source_url: str | None = Form(None),
    license_name: str | None = Form(None),
    retrieved_at: str | None = Form(None),
    note: str = Form("通过 P01 工作台上传，来源与许可由上传者声明"),
    level: int | None = Form(None, description="真实楼层序号（人工核对，留空表示未知）"),
    floor_name: str | None = Form(None, description="楼层名称，如「三层」"),
    building: str | None = Form(None, description="建筑归属，如「武汉大学图书馆总馆」"),
) -> dict[str, object]:
    """上传一张平面图并启动后台几何解析（立即返回，不阻塞）。"""
    content = await file.read()
    try:
        job = parse_service.create_job(
            title=title,
            map_id=map_id or None,
            is_real_place=is_real_place,
            source_kind=source_kind,
            source_url=source_url,
            license_name=license_name,
            retrieved_at=retrieved_at,
            note=note,
            content=content,
            filename=file.filename or "",
            level=level,
            floor_name=(floor_name or "").strip() or None,
            building=(building or "").strip() or None,
        )
        return parse_service.start_parse(job["map_id"])
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/maps/parse/{map_id}")
def parse_status(map_id: str) -> dict[str, object]:
    """解析任务状态（uploaded/parsing/parsed/imported/failed）。"""
    try:
        return parse_service.get_job(map_id)
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/maps/parse/{map_id}/cancel")
def parse_cancel(map_id: str) -> dict[str, object]:
    try:
        return parse_service.cancel_parse(map_id)
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/maps/parse/{map_id}/result")
def parse_result(map_id: str) -> dict[str, object]:
    """几何解析结果：统计 + 问题清单（不虚构，未知项显式列出）。"""
    try:
        return parse_service.parse_payload(map_id)
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/maps/parse/{map_id}/original")
def parse_original(map_id: str) -> FileResponse:
    """上传的原图预览。"""
    try:
        return FileResponse(parse_service.original_path(map_id))
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/maps/parse/{map_id}/preview/{name}")
def parse_preview(map_id: str, name: str) -> FileResponse:
    """几何结果预览图：regions（色块/墙/开口叠加）、separators、page。"""
    try:
        return FileResponse(parse_service.preview_path(map_id, name))
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/maps/parse/{map_id}/document")
def parse_build_document(map_id: str) -> dict[str, object]:
    """装配 MapDocument 草案（语义预览：全对象 name=None / kind=unknown）。"""
    try:
        return parse_service.build_document(map_id)
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/maps/parse/{map_id}/import")
def parse_import(map_id: str, allow_empty: bool = False) -> dict[str, object]:
    """导入统一空间数据模型，登记为可编辑地图（P02—P05 立即可用）。

    S2-05 F11：解析结果为 0 个有效空间时返回 409 `IMPORT_BLOCKED_NO_SPACES`，
    草案保留但不得报告"导入成功"。
    """
    try:
        return parse_service.import_map(map_id, allow_empty=allow_empty)
    except parse_service.ParseError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/maps/{map_id}")
def maps_get(map_id: str) -> MapDocument:
    """完整地图文档（基础解析结果 + 人工纠错重放）。"""
    try:
        return maps_store.get_map(map_id)
    except maps_store.MapNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


class CorrectionRequest(BaseModel):
    target: dict[str, str] = Field(
        description='{"type": "space|wall|opening|facility", "id": "..."}'
    )
    fields: dict[str, object] = Field(
        description='可纠错字段：name / kind / geometry（{"kind":"polygon","points":[{x,y}...]} 或裸点列）'
    )


@app.post("/api/maps/{map_id}/corrections")
def maps_apply_correction(map_id: str, req: CorrectionRequest) -> MapDocument:
    """追加一条人工纠错（名称/类别/几何），返回更新后的文档。"""
    try:
        return maps_store.apply_correction(map_id, req.target, req.fields)
    except maps_store.MapNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except maps_store.CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/maps/{map_id}/corrections/revert")
def maps_revert_correction(map_id: str) -> MapDocument:
    """撤销最近一次人工纠错，返回更新后的文档。"""
    try:
        return maps_store.revert_last_correction(map_id)
    except maps_store.MapNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# P03 空间语义与拓扑分析
# ---------------------------------------------------------------------------


def _load(map_id: str) -> MapDocument:
    try:
        return maps_store.get_map(map_id)
    except maps_store.MapNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/maps/{map_id}/topology")
def map_topology(map_id: str) -> dict[str, object]:
    """拓扑节点/边 + 邻接关系图 + 孤立空间，供二维↔拓扑联动渲染。"""
    return topology_payload(_load(map_id))


@app.get("/api/maps/{map_id}/connectivity-diagnosis")
def map_connectivity_diagnosis(map_id: str) -> dict[str, object]:
    """门洞→连接体推导诊断：窗户排除、无法判定两侧空间的开口等。"""
    doc = _load(map_id)
    res = derive_connectors(doc)
    # 已生成连接体的门洞也算"已解释"，此处只列未生成边的开口
    return {
        "connector_count": len(doc.connectors),
        "derived_count": len(res.connectors),
        "diagnoses": [d.__dict__ for d in res.diagnoses],
        "window_count": sum(1 for d in res.diagnoses if d.code == "WINDOW_EXCLUDED"),
        "unresolved_count": sum(1 for d in res.diagnoses if d.code != "WINDOW_EXCLUDED"),
    }


@app.get("/api/maps/{map_id}/adjacency")
def map_adjacency(map_id: str, floor_id: str | None = None) -> dict[str, object]:
    """邻接关系图：共墙相邻 ≠ 可通行，二者分别给出结论。"""
    doc = _load(map_id)
    reports = adjacency_report(doc, floor_id)
    return {
        "has_scale": doc.coordinate_system.has_scale,
        "floors": [
            {
                "floor_id": r.floor_id,
                "summary": r.summary(),
                "pairs": [
                    {
                        "from": p.from_id,
                        "to": p.to_id,
                        "shared_boundary": round(p.shared_boundary, 2),
                        "adjacent": p.adjacent,
                        "connector_ids": p.connector_ids,
                        "relation": p.relation,
                        "traversable": p.traversable,
                        "candidate_connected": p.candidate_connected,
                        "note": p.note,
                    }
                    for p in r.pairs
                    if p.relation != "separated"
                ],
            }
            for r in reports
        ],
    }


@app.get("/api/maps/{map_id}/path")
def map_path(
    map_id: str,
    from_id: str,
    to_id: str,
    require_accessible: bool = False,
    require_verified: bool = False,
) -> dict[str, object]:
    """有依据的路径计算：只走连接体，逐跳标注核验状态。

    `require_verified=true` 时改用严格口径（只走已人工核验可通行的边）。
    """
    doc = _load(map_id)
    try:
        return path_report(
            doc, from_id, to_id, require_accessible, require_verified=require_verified
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/maps/{map_id}/relation")
def map_relation(map_id: str, from_id: str, to_id: str) -> dict[str, object]:
    """两个空间的确定性关系（距离/方位/相邻/连通）。"""
    doc = _load(map_id)
    try:
        rel = describe_relation(doc, from_id, to_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return rel.__dict__


@app.get("/api/maps/{map_id}/issues")
def map_issues(map_id: str) -> dict[str, object]:
    """几何与拓扑一致性检查。

    含 `UNVERIFIED_TRAVERSABLE`：真实通行属性被写成 True 却无人工核验记录的连接体
    （S2-07 F02 口径：候选连通不是可通行，真实通行属性只能来自人工核验）。
    """
    issues = check_consistency(_load(map_id))
    return {
        "issue_count": len(issues),
        "errors": sum(1 for i in issues if i.severity == "error"),
        "warnings": sum(1 for i in issues if i.severity == "warning"),
        "issues": [i.__dict__ for i in issues],
    }


@app.get("/api/maps/{map_id}/source-image")
def map_source_image(map_id: str) -> FileResponse:
    """原图（供二维地图叠加比对与显隐/透明度控制）。"""
    path = maps_store.source_image_path(map_id)
    if path is None:
        raise HTTPException(status_code=404, detail="该地图没有可用的原图文件")
    return FileResponse(path)


# ---------------------------------------------------------------------------
# P04 无障碍地图转换
# ---------------------------------------------------------------------------


@app.get("/api/maps/{map_id}/accessible/profiles")
def accessible_profiles(map_id: str) -> dict[str, object]:
    """列出可用的无障碍表达方式（用于前端切换）。"""
    _load(map_id)
    return {
        "profiles": [
            {"id": p, "label": PROFILE_LABELS[p], "description": PROFILE_DESCRIPTIONS[p]}
            for p in PROFILES
        ]
    }


@app.get("/api/maps/{map_id}/accessible")
def map_accessible(
    map_id: str,
    profile: str = "standard",
    floor_id: str | None = None,
    reference_space_id: str | None = None,
) -> dict[str, object]:
    """把同一套空间数据转换成某种无障碍表达（真正改变信息组织，不是只换背景色）。"""
    doc = _load(map_id)
    try:
        plan = transform_map(doc, profile, floor_id, reference_space_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return plan.to_dict()


@app.get("/api/maps/{map_id}/accessible/tactile.svg")
def map_accessible_tactile_svg(map_id: str, floor_id: str | None = None) -> Response:
    """可导出的触觉地图 SVG（毫米真实制版尺寸，盲文为真实凸点圆）。"""
    doc = _load(map_id)
    plan = transform_map(doc, "tactile", floor_id)
    svg = export_tactile_svg(plan)
    filename = f"mapsense_{map_id}_tactile_schematic.svg"
    return Response(
        content=svg,
        media_type="image/svg+xml",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Tactile-Scale-Is-Real": "false",
        },
    )


@app.get("/api/maps/{map_id}/accessible/tactile.stl/validity")
def map_accessible_tactile_stl_validity(
    map_id: str,
    floor_id: str | None = None,
) -> dict[str, Any]:
    """触觉 STL 的几何有效性预检（只返回指标，不传输模型本体）。

    F07：前端据此在下载前提示模型是否可作为有效实体交付，避免把带表面破洞的
    模型当成可打印成品。自交与切片器验证未实现，``printable`` 恒为 unknown。
    """
    doc = _load(map_id)
    plan = transform_map(doc, "tactile", floor_id)
    try:
        _stl, meta = export_tactile_stl(plan)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    stats = meta["mesh_stats"]
    return {
        "map_id": map_id,
        "floor_id": floor_id,
        "mesh_valid": bool(meta.get("mesh_valid")),
        "validity_blockers": meta.get("validity_blockers", []),
        "validity_rules": meta.get("validity_rules", []),
        "triangle_count": meta["triangle_count"],
        "vertex_count": meta["vertex_count"],
        "open_edges": stats.get("open_edges"),
        "over_shared_edges": stats.get("over_shared_edges"),
        "winding_consistent": stats.get("winding_consistent"),
        "degenerate_triangles": stats.get("degenerate_triangles"),
        "isolated_vertices": stats.get("isolated_vertices"),
        "connected_components": stats.get("connected_components"),
        "watertight": stats.get("watertight"),
        "self_intersection": stats.get("self_intersection"),
        "printable": stats.get("printable"),
        "scale_is_real": bool(meta["scale_is_real"]),
        "bounding_box_mm": meta["bounding_box_mm"],
        "fallback_svg": f"/api/maps/{map_id}/accessible/tactile.svg",
    }


@app.get("/api/maps/{map_id}/accessible/tactile.stl")
def map_accessible_tactile_stl(
    map_id: str,
    floor_id: str | None = None,
    allow_invalid: bool = False,
) -> Response:
    """可导出的触觉地图 STL（示意模型；无比例尺时不代表真实建筑尺寸）。

    F07：只有几何有效性检查（开边/多边共用/绕向/孤立顶点/单连通分量/退化面片）
    全部通过的模型才作为有效实体交付。未通过的请求返回 409 并说明原因，
    避免把带表面破洞的模型当成可打印成品下载。诊断可用 ``allow_invalid=true``。
    """
    doc = _load(map_id)
    plan = transform_map(doc, "tactile", floor_id)
    try:
        stl, meta = export_tactile_stl(plan)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    stats = meta["mesh_stats"]
    valid = bool(meta.get("mesh_valid"))
    if not valid and not allow_invalid:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "tactile_mesh_invalid",
                "message": "触觉 STL 未通过几何有效性检查，不能作为有效实体模型下载。"
                           "请改用 SVG 制版文件，或选择已通过校验的楼层。",
                "validity_blockers": meta.get("validity_blockers", []),
                "open_edges": stats.get("open_edges"),
                "over_shared_edges": stats.get("over_shared_edges"),
                "connected_components": stats.get("connected_components"),
                "fallback_svg": f"/api/maps/{map_id}/accessible/tactile.svg",
            },
        )
    filename = f"mapsense_{map_id}_tactile_schematic.stl"
    return Response(
        content=stl,
        media_type="model/stl",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "X-Tactile-Triangles": str(meta["triangle_count"]),
            "X-Tactile-Scale-Is-Real": str(bool(meta["scale_is_real"])).lower(),
            "X-Tactile-Mesh-Valid": str(valid).lower(),
            "X-Tactile-Open-Edges": str(stats.get("open_edges")),
            "X-Tactile-Connected-Components": str(stats.get("connected_components")),
        },
    )


class PingRequest(BaseModel):
    model: str | None = Field(default=None, description="留空则用主模型")
    prompt: str = "只回复两个字：可用"


@app.post("/api/ai/ping")
def ai_ping(req: PingRequest) -> dict[str, object]:
    """最小 AI 连通性探测。需要已配置 API Key。"""
    client = AIClient(settings)
    try:
        result = client.chat(
            [{"role": "user", "content": req.prompt}],
            model=req.model,
            max_tokens=32,
        )
    except AIConfigError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except AIError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "model": result.model,
        "content": result.content,
        "elapsed_ms": round(result.elapsed_ms, 1),
        "attempts": result.attempts,
        "fallback_used": result.fallback_used,
        "usage": result.usage.__dict__,
    }


# ---------------------------------------------------------------------------
# P05 多感官空间探索
# ---------------------------------------------------------------------------


class ExploreRequest(BaseModel):
    space_id: str | None = Field(default=None, description="观察者所在空间，留空用默认起点")
    heading_deg: float = Field(default=0.0, description="朝向角，正北 0°，顺时针")
    floor_id: str | None = None


class ExploreActionRequest(ExploreRequest):
    action: str = Field(description="forward|left|back|right|turn_left|turn_right|turn_back|goto")
    target_space_id: str | None = None


def _observer_from(doc: MapDocument, req: ExploreRequest) -> sensory.Observer:
    if req.space_id:
        if doc.space_by_id(req.space_id) is None:
            raise HTTPException(status_code=404, detail=f"空间 {req.space_id} 不存在")
        return sensory.Observer(space_id=req.space_id, heading=req.heading_deg % 360.0, trail=[req.space_id])
    try:
        return sensory.default_observer(doc, req.floor_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/maps/{map_id}/sensory/summary")
def sensory_summary(map_id: str) -> dict[str, object]:
    """多感官探索概览：可探索空间、连接体三态、是否有比例尺、免责说明。"""
    doc = _load(map_id)
    try:
        ob = sensory.default_observer(doc)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    p = sensory.perceive(doc, ob)
    states = [c["connection_state"] for c in sensory.answerable_index(doc)["connectors"]]
    return {
        "map_id": doc.id,
        "map_name": doc.name,
        "is_real_place": doc.is_real_place,
        "has_scale": doc.coordinate_system.has_scale,
        "space_count": len(doc.spaces),
        "connector_count": len(doc.connectors),
        "verified_connectors": states.count("verified"),
        "unverified_connectors": states.count("unverified"),
        "unknown_connectors": states.count("unknown"),
        "isolated_spaces": [
            s.id
            for s in doc.spaces
            if not any(
                c.from_space_id == s.id or c.to_space_id == s.id for c in doc.connectors
            )
        ],
        "start_space_id": ob.space_id,
        "start_speech": sensory.narrate(p, "full"),
        "disclaimer": sensory.DISCLAIMER,
    }


@app.post("/api/maps/{map_id}/sensory/perceive")
def sensory_perceive(map_id: str, req: ExploreRequest) -> dict[str, object]:
    """观察者视角感知结果：位置、朝向、可通行方向、设施、相邻不可通行、告警。"""
    doc = _load(map_id)
    ob = _observer_from(doc, req)
    p = sensory.perceive(doc, ob)
    p["speech"] = sensory.narrate(p, "full")
    return p


@app.post("/api/maps/{map_id}/sensory/action")
def sensory_action(map_id: str, req: ExploreActionRequest) -> dict[str, object]:
    """键盘空间探索：移动 / 转向 / 跳到邻接空间。

    只沿连接体移动；通行条件未知的连接体一律拒绝，并在播报中说明原因。
    """
    doc = _load(map_id)
    ob = _observer_from(doc, req)
    action = req.action.strip().lower()
    try:
        if action in sensory.DIRECTIONS:
            ob, p, act = sensory.move(doc, ob, action)
        elif action.startswith("turn_"):
            ob = sensory.turn(ob, action[5:])
            p = sensory.perceive(doc, ob)
            act = {"moved": False, "turned": True, "heading_deg": ob.heading}
        elif action == "goto":
            if not req.target_space_id:
                raise HTTPException(status_code=400, detail="goto 需要 target_space_id")
            ob, p, act = sensory.goto_space(doc, ob, req.target_space_id)
        else:
            raise HTTPException(status_code=400, detail=f"未知动作: {req.action}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    p = dict(p)
    p["speech"] = sensory.narrate(p, "brief" if act.get("moved") else "full")
    return {"action": act, "perception": p}


@app.post("/api/maps/{map_id}/sensory/rehearse")
def sensory_rehearse(
    map_id: str,
    from_id: str,
    to_id: str,
    require_accessible: bool = False,
) -> dict[str, object]:
    """任务预演：把有依据的路径转成逐步语音脚本；不可达时如实说明。"""
    doc = _load(map_id)
    try:
        return sensory.rehearse(doc, from_id, to_id, require_accessible=require_accessible)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class SensoryAskRequest(ExploreRequest):
    question: str = Field(min_length=1, max_length=500)


def _ai_error_status(exc: AIError) -> str:
    """把 AI 异常分成前端可区分的状态（F12）。"""
    from .ai.client import AIRequestError, AIResponseFormatError

    if isinstance(exc, AIRequestError):
        return "request_failed"
    if isinstance(exc, AIResponseFormatError):
        return "bad_model_output"
    return "unavailable"


@app.post("/api/maps/{map_id}/sensory/ask")
def sensory_ask(map_id: str, req: SensoryAskRequest) -> dict[str, object]:
    """AI 空间问答：模型只解析意图并挑选真实 id，事实文案由后端生成。

    模型输出的 id 若不在真实数据中，直接判为不可回答（防虚构）。
    """
    if not settings.has_api_key and not (settings.deepseek_model_enabled and settings.external_model_rules_confirmed and settings.deepseek_api_key):
        return _map_answer(map_id,req)
    return _answer_with_client(map_id, req, AIClient(settings))


def _map_answer(map_id: str, req: SensoryAskRequest):
    import re
    doc = _load(map_id)
    p = sensory.perceive(doc,_observer_from(doc,req))
    rooms = [s for s in doc.spaces if s.name]
    q = req.question.strip().rstrip("？?")
    hits = [s for s in rooms if s.name in q]
    room = hits[0].id if len(hits)==1 else None
    intent = "unsupported"
    if re.fullmatch(r"(我|这里|当前位置)?(在哪里|在哪|是什么位置|是什么地方|是哪里)",q):
        intent = "current"
    elif re.fullmatch(r"(我|这里|我的|这儿)?(附近|周围|旁边|相邻)(有什么|有哪些空间|有哪些房间|是什么)",q):
        intent = "neighbors"
    elif room and re.search(r"预演|怎么去|怎么走|如何去|路线",q):
        intent = "path"
    elif room and re.search(r"在哪|方向|方位",q):
        intent = "direction"
    elif room and q in (hits[0].name,"介绍"+hits[0].name):
        intent = "describe"
    parsed = QaIntentResult(intent=intent,space_id=room if intent!="path" else None,
                            to_space_id=room if intent=="path" else None)
    result = spatial_qa.answer(doc,parsed,p,q)
    if re.fullmatch(r"(这里|这层|这一层|本层|图书馆)?(有哪些房间|有哪些空间|有什么房间|有什么空间)",q):
        result.update(grounded=True,intent="list",reason=None,speech="地图记录的空间有"+"、".join(s.name for s in rooms[:40])+"。" if rooms else "没有命名空间。")
    result.update(ai_available=False,ai_status="local",perception=p)
    return result


@app.post("/api/voice/maps/{map_id}/ask")
def guide_question(map_id: str, req: SensoryAskRequest) -> dict[str, object]:
    return _answer_with_client(map_id, req, AIClient(_guide_settings()))


def _answer_with_client(map_id: str, req: SensoryAskRequest, client: AIClient) -> dict[str, object]:
    doc = _load(map_id)
    ob = _observer_from(doc, req)
    perception = sensory.perceive(doc, ob)
    index = sensory.answerable_index(doc)

    try:
        parsed, result = client.chat_structured(
            [
                {"role": "system", "content": spatial_qa.SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": spatial_qa.build_user_prompt(index, perception, req.question),
                },
            ],
            QaIntentResult,
            max_tokens=300,
        )
    except AIConfigError as exc:
        return {
            "grounded": False,
            "intent": "unsupported",
            "speech": (
                "AI 服务未配置，本次问题没有经过模型解析，与地图里有没有该要素无关。"
                "可以先用「方向与相邻空间」列表和「任务预演」，或在后端 .env 配置 AI 服务后重试。"
                f"{sensory.DISCLAIMER}"
            ),
            "reason": str(exc),
            "focus_space_id": None,
            "focus_connector_ids": [],
            "path_space_ids": [],
            "ai_available": False,
            "ai_status": "unconfigured",
        }
    except AIError as exc:
        return {
            "grounded": False,
            "intent": "unsupported",
            "speech": (
                "AI 服务本次调用失败（超时/网络/模型返回异常），不是地图数据缺失，"
                "也没有生成任何答案。请稍后重试，或改用「方向与相邻空间」列表和「任务预演」。"
                f"{sensory.DISCLAIMER}"
            ),
            "reason": str(exc),
            "focus_space_id": None,
            "focus_connector_ids": [],
            "path_space_ids": [],
            "ai_available": False,
            "ai_status": _ai_error_status(exc),
        }

    # ②确定性工具执行（固定第 12 条的第 2 段）
    tool_name = (
        "sensory.rehearse" if parsed.intent == spatial_qa.QaIntent.PATH else "sensory.perceive"
    )
    chain: list[dict[str, object]] = [
        {
            "stage": "model_intent_parse",
            "model": result.model,
            "elapsed_ms": round(result.elapsed_ms, 1),
            "intent": parsed.model_dump(mode="json"),
        },
        {
            "stage": "deterministic_tool_execution",
            "tool": tool_name,
            "tool_input": {
                "map_id": map_id,
                "observer_space_id": perception["observer"]["space_id"],
                "space_id": parsed.space_id,
                "to_space_id": parsed.to_space_id,
                "facility_id": parsed.facility_id,
            },
        },
    ]

    out = dict(spatial_qa.answer(doc, parsed, perception, req.question))
    chain[1]["tool_result"] = decision_mod._compact_tool_result(out)

    # ③④ 工具结果与 unknown 回传模型 → 模型再决策（交付 / 换目标重试一次 / 退出）
    unknown = decision_mod.collect_unknown_fields(out, perception)
    chain.append({"stage": "tool_result_feedback_to_model", "unknown_fields": unknown})
    d, dec_evidence = decision_mod.decide(
        client, req.question, parsed, tool_name, out, index, unknown
    )
    chain.append(dec_evidence)

    retried = False
    if d is not None and d.action == decision_mod.DecisionAction.RETRY_OTHER_SPACE:
        valid_ids = {s["id"] for s in index.get("spaces", [])}
        if d.space_id and d.space_id in valid_ids:
            retry_intent = parsed.model_copy(update={"space_id": d.space_id})
            out = dict(spatial_qa.answer(doc, retry_intent, perception, req.question))
            parsed = retry_intent
            retried = True
            unknown = decision_mod.collect_unknown_fields(out, perception)
            chain.append(
                {
                    "stage": "deterministic_tool_re_execution",
                    "tool": tool_name,
                    "reason": d.reason,
                    "tool_input": {"space_id": d.space_id},
                    "tool_result": decision_mod._compact_tool_result(out),
                    "unknown_fields": unknown,
                }
            )
        else:
            chain.append(
                {
                    "stage": "redecision_rejected",
                    "reason": f"再决策给出的 space_id {d.space_id} 不在候选清单，拒绝重试",
                }
            )
    if d is not None and d.action == decision_mod.DecisionAction.EXIT_NO_ANSWER:
        out = {
            **out,
            "grounded": False,
            "speech": (
                f"确定性工具已执行，但结果不足以回答这个问题（{d.reason}）。"
                "我不会把未核验或缺失的信息说成确定事实。 " + sensory.DISCLAIMER
            ),
            "exit_reason": d.reason,
        }

    out["ai_available"] = True
    out["ai_status"] = "answered" if out.get("grounded") else "insufficient_data"
    out["model"] = result.model
    out["elapsed_ms"] = round(result.elapsed_ms, 1)
    out["parsed_intent"] = parsed.model_dump(mode="json")
    out["question"] = req.question
    out["unknown_fields"] = unknown
    out["agent_chain"] = chain
    out["redecision"] = (
        None if d is None else {"action": d.action.value, "space_id": d.space_id, "reason": d.reason}
    )
    out["redecision_used"] = d is not None
    out["tool_retried"] = retried
    return out

class GuideRequest(BaseModel):
    text: str = Field(min_length=1, max_length=160)


@app.post("/api/voice/intent")
def guide_intent(body: GuideRequest) -> dict[str, str]:
    """Only extract a place mentioned by the user. Never execute model output."""
    import json
    cfg = _guide_settings()
    try:
        answer = AIClient(cfg).chat([
            {"role":"system","content":'仅提取用户明确要求浏览的场所名和楼层，逐字复制原文。只返回 JSON {"place":"场所名","floor":"二楼"}。缺失字段用空字符串。不得推测、执行操作或返回网址。'},
            {"role":"user","content":body.text}], max_tokens=160)
        obj = json.loads(answer.content)
        place, floor = obj["place"], obj["floor"]
        if not isinstance(place,str) or not isinstance(floor,str) or not place.strip() or place not in body.text or floor not in body.text:
            raise ValueError()
        return {"query":place.strip()+floor.strip()}
    except Exception:
        raise HTTPException(502, "未能理解指令，请直接输入场所和楼层。") from None


def _guide_settings():
    import os
    if not ((settings.deepseek_model_enabled or os.getenv("MAPSENSE_GUIDE_OPT_IN") == "1") and settings.external_model_rules_confirmed
            and settings.deepseek_api_key and settings.deepseek_api_key.get_secret_value().strip()):
        raise HTTPException(403, "个人模型未启用，请直接输入场所和楼层。")
    cfg = settings.model_copy(update={
        "whu_ai_base_url": "https://api.deepseek.com",
        "whu_ai_api_key": settings.deepseek_api_key,
        "whu_ai_primary_model": settings.deepseek_model,
        "ai_enable_fallback": False, "ai_max_retries": 0,
        "deepseek_model_enabled": False, "ai_request_timeout": 12,
    })
    return cfg

class VerifiedQuery(SensoryAskRequest):
    parsed: QaIntentResult


@app.post("/api/maps/{map_id}/sensory/resolve")
def resolve_query(map_id: str, req: VerifiedQuery) -> dict[str, object]:
    """Treat every browser-provided intent as untrusted. Only return map evidence."""
    doc = _load(map_id)
    p = sensory.perceive(doc, _observer_from(doc, req))
    parsed = req.parsed.model_copy(update={"reason": None})
    return spatial_qa.answer(doc, parsed, p, req.question)
