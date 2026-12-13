"""地图文档存储：基础文档（由解析输出转换）+ 人工纠错日志重放。

设计：
- 基础文档每次从原始解析输出重新转换（不修改原始预测数据）。
- 人工纠错追加到 data/maps/<id>_corrections.json，读取时按序重放。
- 被纠错的对象 verification 置为 MANUAL（人工核验）。
- 支持撤销最近一次纠错（revert）。
- 注册表 = 内置样例 + data/maps/registry.json（P01 上传的真实地图持久化在此）。
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .connectivity import derive_connectors
from .converters.cubi_bim import convert_a01
from .model import (
    Connector,
    Facility,
    FacilityKind,
    Geometry,
    GeometryKind,
    MapDocument,
    Opening,
    OpeningKind,
    Point,
    SpaceKind,
    SpaceUnit,
    VerificationStatus,
    Wall,
)

# 项目根目录（backend/app/spatial/maps_store.py → 上溯 3 级）
_PROJECT_ROOT = Path(__file__).resolve().parents[3]

# 纠错日志目录（测试中可 monkeypatch）
_DATA_DIR: Path = _PROJECT_ROOT / "data" / "maps"

# 内置样例地图（随仓库提供，不写入 registry.json）
_BUILTIN_REGISTRY: dict[str, dict[str, Any]] = {
    "DEMO01": {
        "engine": "color_region",
        "source": _PROJECT_ROOT / "examples" / "library.json",
        "title": "模拟图书馆（合成示例）",
        "building": "模拟图书馆",
        "level": 1,
        "floor_name": "一层",
    },

}

# 解析引擎：cubi_bim=读结构化 JSON；color_region=读 P01 上传解析产物 document.json
_ENGINES = ("cubi_bim", "color_region")

# 真实楼层归属（S2-05 F08）。
# 解析引擎只能证明"单张平面图对应单个楼层"，无法知道这是第几层、属于哪栋楼，
# 因此统一在此登记**已人工核对**的楼层标签与建筑归属，避免六张图全部落在 level=0。
# 依据：原图标题本身即来自武汉大学图书馆官网平面图页（一层…六层平面布置图），
# British Library 原图为地面层导览图。
# 边界：这里核对的是"楼层标签 + 建筑归属"，**不是**几何/用途；
# 跨层连接体（楼梯、电梯）没有任何图纸证据，因此不生成，跨层通行条件仍为 unknown。
_FLOOR_ATTRIBUTION: dict[str, dict[str, Any]] = {
    "B02F1": {"level": 1, "floor_name": "一层", "building": "武汉大学图书馆总馆"},
    "B02F2": {"level": 2, "floor_name": "二层", "building": "武汉大学图书馆总馆"},
    "B02F3": {"level": 3, "floor_name": "三层", "building": "武汉大学图书馆总馆"},
    "B02F4": {"level": 4, "floor_name": "四层", "building": "武汉大学图书馆总馆"},
    "B02F5": {"level": 5, "floor_name": "五层", "building": "武汉大学图书馆总馆"},
    "B02F6": {"level": 6, "floor_name": "六层", "building": "武汉大学图书馆总馆"},
    "BLG01": {"level": 0, "floor_name": "地面层", "building": "British Library"},
}

# 主案例入口（S2-05 F13）：默认落在正式参赛主案例的演示楼层，备用案例保留在列表中。
PRIMARY_MAP_ID = "B02F2"


def _attribution_for(map_id: str) -> dict[str, Any] | None:
    """已核对的楼层归属：内置登记表优先，其次 P01 导入时人工填写的注册表字段。"""
    attr = _FLOOR_ATTRIBUTION.get(map_id)
    if not attr:
        entry = _MAP_REGISTRY.get(map_id) or {}
        if entry.get("level") is None:
            return None
        attr = {
            "level": entry.get("level"),
            "floor_name": entry.get("floor_name") or f"{entry.get('level')} 层",
            "building": entry.get("building") or "",
        }
    return {
        "level": int(attr["level"]),
        "floor_name": str(attr["floor_name"]),
        "building": str(attr["building"]),
    }


def floor_attribution(map_id: str) -> dict[str, Any] | None:
    """已人工核对的楼层归属（level / 楼层名 / 建筑归属）；未登记则为 None。

    `cross_floor_verified` 恒为 False：没有任何楼梯/电梯图纸证据，
    跨层通行条件不得声称已核验。
    """
    attr = _attribution_for(map_id)
    if not attr:
        return None
    return {**attr, "cross_floor_verified": False}


def _apply_floor_attribution(map_id: str, doc: MapDocument) -> MapDocument:
    """把已核对的楼层标签/建筑归属写入文档（不改动任何几何与语义）。"""
    attr = _attribution_for(map_id)
    if not attr:
        return doc
    for floor in doc.floors:
        floor.level = attr["level"]
        floor.name = attr["floor_name"]
        floor.verification = VerificationStatus.MANUAL
        floor.provenance.note = (
            f"{floor.provenance.note}；楼层标签「{attr['floor_name']}」与建筑归属"
            f"「{attr['building']}」已人工核对（S2-05 F08），"
            "几何与房间用途未据此核验；无楼梯/电梯证据，跨层通行条件仍为 unknown"
        )
    return doc


def _registry_path() -> Path:
    return _DATA_DIR / "registry.json"


def _project_relative(path: Path) -> str:
    """能表示成项目内相对路径就用相对路径，便于仓库迁移。"""
    try:
        return path.resolve().relative_to(_PROJECT_ROOT.resolve()).as_posix()
    except ValueError:
        return str(path.resolve())


def _resolve_path(raw: Any) -> Path:
    p = Path(str(raw))
    return p if p.is_absolute() else (_PROJECT_ROOT / p)


def _load_registered() -> dict[str, dict[str, Any]]:
    """P01 上传并导入的地图（data/maps/registry.json）。"""
    p = _registry_path()
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for map_id, entry in (data.get("maps") or {}).items():
        if map_id in _BUILTIN_REGISTRY or not isinstance(entry, dict):
            continue
        engine = str(entry.get("engine") or "")
        if engine not in _ENGINES:
            continue
        out[map_id] = {
            "engine": engine,
            "source": _resolve_path(entry["source"]),
            "title": str(entry.get("title") or map_id),
            "image": _resolve_path(entry["image"]) if entry.get("image") else None,
            "original_image": _resolve_path(entry["original_image"]) if entry.get("original_image") else None,
            "parse": _resolve_path(entry["parse"]) if entry.get("parse") else None,
            "created_at": str(entry.get("created_at") or ""),
            "level": entry.get("level"),
            "floor_name": entry.get("floor_name"),
            "building": entry.get("building"),
        }
    return out


def _save_registered(maps: dict[str, dict[str, Any]]) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    serialisable = {
        map_id: {
            "engine": entry["engine"],
            "source": _project_relative(Path(entry["source"])),
            "title": entry.get("title", map_id),
            "image": _project_relative(Path(entry["image"])) if entry.get("image") else None,
            "original_image": _project_relative(Path(entry["original_image"])) if entry.get("original_image") else None,
            "parse": _project_relative(Path(entry["parse"])) if entry.get("parse") else None,
            "created_at": entry.get("created_at", ""),
            "level": entry.get("level"),
            "floor_name": entry.get("floor_name"),
            "building": entry.get("building"),
        }
        for map_id, entry in maps.items()
    }
    _registry_path().write_text(
        json.dumps(
            {"updated_at": _now(), "maps": serialisable},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _all_maps() -> dict[str, dict[str, Any]]:
    """内置样例 + 上传地图。内置项优先，上传项不得覆盖内置 id。"""
    merged = dict(_load_registered())
    merged.update(_BUILTIN_REGISTRY)
    return merged


# 兼容既有调用与测试：动态视图，上传后立即可见
class _MapRegistryView(dict[str, dict[str, Any]]):
    """只读的 dict 视图：内容来自内置注册表 + registry.json。

    每次访问都重新读盘，因此 P01 导入后立即可见。迭代类方法必须返回**快照**，
    否则调用方在遍历过程中再次访问注册表（如 list_maps 内部取文档）会触发
    重新装载，导致 "dictionary changed size during iteration"。
    """

    def __init__(self) -> None:
        super().__init__()

    def _snapshot(self) -> dict[str, dict[str, Any]]:
        return _all_maps()

    def __getitem__(self, key: str) -> dict[str, Any]:
        return self._snapshot()[key]

    def __contains__(self, key: object) -> bool:
        return key in self._snapshot()

    def __iter__(self):
        return iter(self._snapshot())

    def __len__(self) -> int:
        return len(self._snapshot())

    def items(self):  # type: ignore[override]
        return self._snapshot().items()

    def keys(self):  # type: ignore[override]
        return self._snapshot().keys()

    def values(self):  # type: ignore[override]
        return self._snapshot().values()

    def get(self, key: str, default: Any = None) -> Any:  # type: ignore[override]
        return self._snapshot().get(key, default)


_MAP_REGISTRY = _MapRegistryView()

# 可纠错的目标类型 → 对象类
_TARGET_TYPES = {
    "space": SpaceUnit,
    "wall": Wall,
    "opening": Opening,
    "facility": Facility,
    "connector": Connector,
}

# 纠错日志中"作用在对象上"的类型；连接体是派生对象，需在校正后重新推导再叠加
_OBJECT_TARGETS = ("space", "wall", "opening", "facility")
_DERIVED_TARGETS = ("connector",)


class MapNotFoundError(KeyError):
    """未知地图 id。"""


class CorrectionError(ValueError):
    """纠错载荷非法（目标不存在 / 字段不支持）。"""


def _corrections_path(map_id: str) -> Path:
    return _DATA_DIR / f"{map_id}_corrections.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_corrections(map_id: str) -> list[dict[str, Any]]:
    p = _corrections_path(map_id)
    if not p.exists():
        return []
    data = json.loads(p.read_text(encoding="utf-8"))
    return data.get("corrections", [])


def _save_corrections(map_id: str, corrections: list[dict[str, Any]]) -> None:
    _DATA_DIR.mkdir(parents=True, exist_ok=True)
    _corrections_path(map_id).write_text(
        json.dumps(
            {
                "map_id": map_id,
                "updated_at": _now(),
                "corrections": corrections,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def _within_project(candidate: Path) -> bool:
    """原图只能来自服务端自己控制的目录：项目根目录或地图数据目录。

    客户端无法影响这两个根，因此不构成越权；解析 JSON 里的任意
    相对/绝对路径则必须落在项目根目录内。
    """
    if not candidate.is_file():
        return False
    resolved = candidate.resolve()
    for root in (_PROJECT_ROOT.resolve(), _DATA_DIR.resolve()):
        if root in resolved.parents:
            return True
    return False


def _base_document(map_id: str) -> MapDocument:
    entry = _MAP_REGISTRY[map_id]
    source: Path = entry["source"]
    if not source.exists():
        raise MapNotFoundError(f"解析输出缺失: {source}")
    if entry.get("engine") == "color_region":
        # P01 上传地图：解析阶段已生成完整 MapDocument，直接读回
        doc = MapDocument.model_validate_json(source.read_text(encoding="utf-8"))
    else:
        doc = convert_a01(source)
    return _apply_floor_attribution(map_id, doc)


def source_image_path(map_id: str) -> Path | None:
    """解析输出对应的原图路径（用于前端原图叠加比对）。

    上传地图直接取注册表中的 `image`；内置样例取解析 JSON 的
    `source_image` 字段（相对项目根目录）。两条路径都必须仍位于
    项目根目录内，防止越权读取任意文件。
    """
    if map_id not in _MAP_REGISTRY:
        raise MapNotFoundError(map_id)
    entry = _MAP_REGISTRY[map_id]
    if entry.get("image"):
        candidate = Path(entry["image"])
        return candidate if _within_project(candidate) else None
    src: Path = entry["source"]
    if not src.exists() or src.suffix.lower() != ".json":
        return None
    try:
        raw = json.loads(src.read_text(encoding="utf-8")).get("source_image")
    except (json.JSONDecodeError, OSError):
        return None
    if not raw:
        return None
    candidate = _resolve_path(raw)
    return candidate if _within_project(candidate) else None


def _geom_from_points(payload: Any) -> Geometry:
    """纠错几何载荷：{"kind":"polygon","points":[{x,y}...]} 或裸点列 [{x,y}...]。"""
    if isinstance(payload, dict):
        kind = GeometryKind(payload.get("kind", "polygon"))
        raw_pts = payload["points"]
    else:
        kind = GeometryKind.POLYGON
        raw_pts = payload
    points = [Point(x=float(p["x"]), y=float(p["y"])) for p in raw_pts]
    return Geometry(kind=kind, points=points)


def _editable_fields(obj: Any) -> list[str]:
    """决定该对象核验状态的可核验字段。

    与纠错支持的字段一致：连接体的类别由门洞推导，人工核验的是通行属性，
    墙体在界面上只有几何可编辑。
    """
    if isinstance(obj, Connector):
        return ["traversable", "accessible"]
    if isinstance(obj, Facility):
        return ["name", "kind", "geometry"]
    if isinstance(obj, Wall):
        return ["geometry"]
    return ["name", "kind", "geometry"]


def _refresh_verification(obj: Any, base: VerificationStatus) -> None:
    """按字段级核验情况重算对象级核验状态。

    只改过名称的对象不能显示"人工确认"：只有全部可编辑字段都已核验，
    对象级才是「人工确认」；否则保持「AI 提议（未核验）」，由前端逐项列出
    已核验字段。基础来源本身已核验/人工绘制的对象不被降级。
    """
    if base in (VerificationStatus.VERIFIED, VerificationStatus.MANUAL):
        return
    fields = _editable_fields(obj)
    verified = set(obj.verified_fields)
    obj.verification = (
        VerificationStatus.MANUAL
        if fields and verified >= set(fields)
        else VerificationStatus.AI_PROPOSED
    )


def _apply_one(
    doc: MapDocument,
    correction: dict[str, Any],
    base_verification: dict[tuple[str, str], VerificationStatus] | None = None,
) -> None:
    """把单条纠错应用到文档（原地修改）。"""
    target = correction["target"]
    fields: dict[str, Any] = correction.get("fields", {})
    obj = _find_object(doc, target["type"], target["id"])
    if obj is None:
        raise CorrectionError(f"纠错目标不存在: {target['type']}:{target['id']}")

    for key, value in fields.items():
        if key == "geometry":
            if isinstance(obj, Facility):
                # 设施是点对象：几何纠错取多边形质心作为新位置
                geom = _geom_from_points(value)
                n = len(geom.points)
                obj.position = Point(
                    x=sum(p.x for p in geom.points) / n,
                    y=sum(p.y for p in geom.points) / n,
                )
            else:
                obj.geometry = _geom_from_points(value)
        elif key == "kind":
            enum_cls = type(obj.kind)
            obj.kind = enum_cls(value)
        elif key == "name":
            obj.name = value
        elif key == "suppressed":
            # S2-05 F09：伪空间抑制开关（仅空间有此字段）。
            # 它是显示/参与计算的开关，不是「字段已人工核验」的语义，
            # 因此不写入 verified_fields，避免把名称/几何的核验状态带偏。
            if not isinstance(obj, SpaceUnit):
                raise CorrectionError(
                    f"对象类型 {type(obj).__name__} 不支持字段 suppressed"
                )
            if not isinstance(value, bool):
                raise CorrectionError("字段 suppressed 只接受 true / false")
            obj.suppressed = value
            continue
        elif key in ("traversable", "accessible"):
            # 仅连接体有这两个三态字段（None = 未知）
            if not isinstance(obj, Connector):
                raise CorrectionError(f"对象类型 {type(obj).__name__} 不支持字段 {key}")
            if value is not None and not isinstance(value, bool):
                raise CorrectionError(f"字段 {key} 只接受 true / false / null")
            setattr(obj, key, value)
        else:
            raise CorrectionError(f"不支持的纠错字段: {key}")
        # 字段级核验：一次纠错只确认它真正改过的字段
        if key not in obj.verified_fields:
            obj.verified_fields.append(key)
    base = (base_verification or {}).get((target["type"], target["id"]))
    if base is not None:
        _refresh_verification(obj, base)
    else:
        obj.verification = VerificationStatus.MANUAL


def _find_object(doc: MapDocument, target_type: str, target_id: str) -> Any:
    if target_type not in _TARGET_TYPES:
        raise CorrectionError(f"不支持的纠错目标类型: {target_type}")
    collection = {
        "space": doc.spaces,
        "wall": doc.walls,
        "opening": doc.openings,
        "facility": doc.facilities,
        "connector": doc.connectors,
    }[target_type]
    return next((o for o in collection if o.id == target_id), None)


def _base_verification_map(doc: MapDocument) -> dict[tuple[str, str], VerificationStatus]:
    """记录基础文档（未叠加人工纠错）中每个对象的核验状态。

    重放纠错后要据此判断"对象本身是否本来就人工核验过"，
    避免把人工绘制的对象因为只改了一个字段而降级。
    """
    out: dict[tuple[str, str], VerificationStatus] = {}
    for tname, col in (
        ("space", doc.spaces),
        ("wall", doc.walls),
        ("opening", doc.openings),
        ("facility", doc.facilities),
        ("connector", doc.connectors),
    ):
        for o in col:
            out[(tname, o.id)] = o.verification
    return out


def _prune_suppressed(doc: MapDocument) -> set[str]:
    """S2-05 F09：把人工判定为伪空间的空间从对外文档中剔除。

    剔除发生在连接体重新推导之前，因此拓扑、路径规划、感官探索与 AI 问答
    都看不到这些伪空间；同时清掉指向被剔除空间的既有连接体与设施引用，
    避免产生悬空引用。伪空间记录仍保留在解析产物与纠错文件中，
    撤销纠错（suppressed=false）即可恢复。
    """
    hidden = {s.id for s in doc.spaces if s.suppressed}
    if not hidden:
        return set()
    doc.spaces = [s for s in doc.spaces if not s.suppressed]
    doc.connectors = [
        c
        for c in doc.connectors
        if c.from_space_id not in hidden and c.to_space_id not in hidden
    ]
    doc.facilities = [f for f in doc.facilities if f.space_id not in hidden]
    return hidden


def _replay(map_id: str, prune_suppressed: bool = True) -> MapDocument:
    """基础文档 → 对象纠错 → 剔除伪空间 → 重新推导连接体 → 连接体纠错。

    连接体是门洞几何的派生物：人工改了门/墙/空间几何后必须重新推导，
    否则拓扑会与几何脱节。人工对连接体本身（可通行/无障碍）的判定
    在重新推导之后叠加，因此不会被覆盖。

    `prune_suppressed=False` 用于「对已被抑制的对象再次纠错」（如撤销抑制），
    此时保留伪空间记录，否则找不到目标。
    """
    doc = _base_document(map_id)
    base_ver = _base_verification_map(doc)
    # 连接体在纠错后重新推导，先记录基础推导结果的核验状态作为基线
    base_conn_ver = {
        ("connector", c.id): c.verification
        for c in derive_connectors(doc).connectors
    }
    base_ver.update(base_conn_ver)
    corrections = _load_corrections(map_id)
    for c in corrections:
        if c["target"]["type"] in _OBJECT_TARGETS:
            _apply_one(doc, c, base_ver)
    # S2-05 F09：人工抑制的伪空间在推导拓扑之前剔除
    if prune_suppressed:
        _prune_suppressed(doc)
    # 人工可能改了门/墙/空间几何 → 重新推导，保证拓扑与几何一致；
    # 人工对连接体本身（traversable / accessible）的判定在下面重新叠加。
    doc.connectors = derive_connectors(doc).connectors
    for c in corrections:
        if c["target"]["type"] not in _DERIVED_TARGETS:
            continue
        # 端点被抑制的连接体已不存在，对应的历史判定随之失效，跳过而不是报错
        if _find_object(doc, c["target"]["type"], c["target"]["id"]) is None:
            continue
        _apply_one(doc, c, base_ver)
    return doc


def suppressed_space_ids(map_id: str) -> list[str]:
    """该地图被人工抑制的伪空间 id（S2-05 F09，用于对外说明口径）。"""
    doc = _replay(map_id, prune_suppressed=False)
    return sorted(s.id for s in doc.spaces if s.suppressed)


def register_parsed_map(
    *,
    map_id: str,
    title: str,
    document_path: Path,
    image_path: Path,
    parse_path: Path | None = None,
    engine: str = "color_region",
    level: int | None = None,
    floor_name: str | None = None,
    building: str | None = None,
    original_image_path: Path | None = None,
) -> dict[str, Any]:
    """把 P01 解析产物登记为可编辑地图（持久化到 data/maps/registry.json）。

    登记前必须已生成合法 MapDocument，登记失败不会留下半条记录。
    `level` / `floor_name` / `building` 为人工填写的真实楼层归属（S2-05 F08），
    留空表示未知，前端与后端均不得推测。
    `image_path` 必须是**与文档坐标同一像素坐标系**的那张图（降采样时即派生解析图），
    否则二维叠加会错位；上传原图通过 `original_image_path` 另行登记备查。
    """
    if map_id in _BUILTIN_REGISTRY:
        raise ValueError(f"地图 id 与内置样例冲突: {map_id}")
    if engine not in _ENGINES:
        raise ValueError(f"未知解析引擎: {engine}")
    if not document_path.is_file():
        raise ValueError(f"解析文档缺失: {document_path}")
    # 先验证可解析为统一空间数据模型，避免登记坏数据
    MapDocument.model_validate_json(document_path.read_text(encoding="utf-8"))
    maps = _load_registered()
    maps[map_id] = {
        "engine": engine,
        "source": document_path,
        "title": title,
        "image": image_path,
        "parse": parse_path,
        "created_at": _now(),
        "level": level,
        "floor_name": floor_name,
        "building": building,
    }
    if original_image_path is not None:
        maps[map_id]["original_image"] = original_image_path
    _save_registered(maps)
    return {k: str(v) if isinstance(v, Path) else v for k, v in maps[map_id].items()}


def space_group(map_id: str) -> str:
    """S2-09 空间库分组口径（后端统一判定，前端不猜测）。

    - ``official``：已人工核对建筑/楼层归属的正式案例（武大六层、British Library）。
    - ``upload``：P01 真实上传并登记、但归属尚未人工核对的本机空间。
    - ``test``：内置开发测试数据（A01），只在专业工作台显示。
    """
    if map_id == "DEMO01":
        return "upload"
    if map_id in _BUILTIN_REGISTRY:
        return "test"
    if map_id in _FLOOR_ATTRIBUTION:
        return "official"
    return "upload"


def list_maps() -> list[dict[str, Any]]:
    """地图摘要列表（含真实楼层归属）。主案例排在最前（S2-05 F13）。"""
    out: list[dict[str, Any]] = []
    for map_id, entry in _MAP_REGISTRY.items():
        corrections = _load_corrections(map_id)
        doc = _replay(map_id)
        attr = floor_attribution(map_id)
        out.append(
            {
                "id": map_id,
                "title": entry["title"],
                "name": doc.name,
                "engine": entry.get("engine", "cubi_bim"),
                "is_real_place": doc.is_real_place,
                "space_group": space_group(map_id),
                "source_kind": doc.provenance.kind,
                "license": doc.provenance.license,
                "building": (attr or {}).get("building") or None,
                "level": (attr or {}).get("level"),
                "floor_name": (attr or {}).get("floor_name") or None,
                "cross_floor_verified": False,
                "is_primary": map_id == PRIMARY_MAP_ID,
                "counts": {
                    "spaces": len(doc.spaces),
                    "walls": len(doc.walls),
                    "openings": len(doc.openings),
                    "facilities": len(doc.facilities),
                    "connectors": len(doc.connectors),
                },
                "corrections": len(corrections),
            }
        )
    # 主案例置顶，其余保持登记顺序（Python 排序稳定）
    out.sort(key=lambda m: 0 if m["is_primary"] else 1)
    return out


_REPLAY_CACHE: dict[tuple, MapDocument] = {}
_REPLAY_CACHE_LOCK = threading.RLock()


def get_map(map_id: str) -> MapDocument:
    """按原文档/纠错文件版本重放；每次返回独立副本，纠错立即失效缓存。"""
    if map_id not in _MAP_REGISTRY:
        raise MapNotFoundError(f"未知地图: {map_id}")
    entry = _MAP_REGISTRY[map_id]
    source = Path(entry["source"])
    corrections = _corrections_path(map_id)
    def stamp(path):
        if not path.exists():
            return (str(path), None)
        stat = path.stat()
        return (str(path), stat.st_mtime_ns, stat.st_size)
    key = (map_id, repr(entry), stamp(source), stamp(corrections))
    with _REPLAY_CACHE_LOCK:
        cached = _REPLAY_CACHE.get(key)
        if cached is None:
            cached = _replay(map_id)
            if len(_REPLAY_CACHE) >= 32:
                _REPLAY_CACHE.clear()
            _REPLAY_CACHE[key] = cached
        return cached.model_copy(deep=True)


def apply_correction(
    map_id: str, target: dict[str, str], fields: dict[str, Any], note: str | None = None
) -> MapDocument:
    """追加一条人工纠错并返回更新后的文档。"""
    if map_id not in _MAP_REGISTRY:
        raise MapNotFoundError(f"未知地图: {map_id}")
    if target.get("type") not in _TARGET_TYPES:
        raise CorrectionError(f"不支持的纠错目标类型: {target.get('type')}")
    # 先验证目标存在且字段合法（在重放后的文档上试应用）。
    # 不剔除伪空间，否则「撤销抑制」这类纠错找不到目标。
    probe = _replay(map_id, prune_suppressed=False)
    _apply_one(probe, {"target": target, "fields": fields})

    corrections = _load_corrections(map_id)
    record: dict[str, Any] = {
        "target": {"type": target["type"], "id": target["id"]},
        "fields": fields,
        "applied_at": _now(),
        "verification": "manual",
    }
    if note:
        # 人工判读依据，只用于追溯，不参与重放
        record["note"] = note
    corrections.append(record)
    _save_corrections(map_id, corrections)
    return get_map(map_id)


def revert_last_correction(map_id: str) -> MapDocument:
    """撤销最近一次人工纠错并返回更新后的文档。"""
    if map_id not in _MAP_REGISTRY:
        raise MapNotFoundError(f"未知地图: {map_id}")
    corrections = _load_corrections(map_id)
    if not corrections:
        raise ValueError("没有可撤销的纠错")
    corrections.pop()
    _save_corrections(map_id, corrections)
    return get_map(map_id)
