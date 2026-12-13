"""P01 地图解析工作台：上传 → 解析（异步）→ 预览 → 导入统一空间数据模型。

状态机（持久化在 data/maps/uploads/<map_id>/job.json，进程重启后可读回）：

    uploaded  已上传，等待解析
    parsing   解析中（后台线程）
    parsed    几何解析完成，可预览几何结果与问题清单
    imported  已导入统一空间数据模型并登记为可编辑地图
    failed    解析失败（保留错误原因，不静默丢弃）

红线：
- 解析阶段只产出几何（name=None / kind=unknown / verification=ai_proposed），
  用途由语义层提案 + 人工逐项确认，绝不自动命名。
- 无比例尺 ⇒ meters_per_unit=None；无指北针 ⇒ north_reference=unknown。
- 上传文件只落在项目内 data/maps/uploads/，文件名一律重新生成，不接受客户端路径。
"""

from __future__ import annotations

import json
import multiprocessing
import time
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..config import get_settings
from .converters.color_region import ParseResult, parse_image
from .model import MapDocument, SourceKind
from . import maps_store, parse_prep

#: 允许上传的图片格式（与解析引擎 cv2.imdecode 支持范围一致）
ALLOWED_SUFFIXES = {".png", ".jpg", ".jpeg", ".bmp", ".webp"}

#: 单个上传文件大小上限（字节）
MAX_UPLOAD_BYTES = 12 * 1024 * 1024

_STATUSES = ("uploaded", "parsing", "parsed", "imported", "failed")

_JOB_LOCK = threading.RLock()
_CANCEL_EVENTS: dict[str, threading.Event] = {}

#: 并发解析上限的占位信号量（首次使用时按配置创建）。
_PARSE_SLOTS: threading.BoundedSemaphore | None = None


def _parse_slots() -> threading.BoundedSemaphore:
    global _PARSE_SLOTS
    if _PARSE_SLOTS is None:
        limit = max(1, int(get_settings().parse_max_concurrency))
        _PARSE_SLOTS = threading.BoundedSemaphore(limit)
    return _PARSE_SLOTS


class ParseError(ValueError):
    """上传载荷非法或解析失败。"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uploads_dir() -> Path:
    return maps_store._DATA_DIR / "uploads"


def job_dir(map_id: str) -> Path:
    return uploads_dir() / map_id


def _job_path(map_id: str) -> Path:
    return job_dir(map_id) / "job.json"


def _safe_id(raw: str) -> str:
    """地图 id 只允许字母数字与 - _，且不得含点号或斜杠，避免路径穿越与注册表注入。"""
    text = str(raw or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", text):
        raise ParseError("地图 id 需为 3~32 位字母、数字、下划线或短横线（不含点号或斜杠）")
    return text


def _read_job(map_id: str) -> dict[str, Any]:
    p = _job_path(map_id)
    if not p.exists():
        raise ParseError(f"未知解析任务: {map_id}")
    return json.loads(p.read_text(encoding="utf-8"))


def _write_job(job: dict[str, Any]) -> None:
    p = _job_path(job["map_id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
    # Windows readers / antivirus can briefly hold the destination open.
    for attempt in range(8):
        try:
            tmp.replace(p)
            break
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.025 * (attempt + 1))


def save_upload(content: bytes, filename: str) -> tuple[Path, str]:
    """把上传的图片落到项目内，返回（路径, 规范化扩展名）。"""
    if not content:
        raise ParseError("上传内容为空")
    if len(content) > MAX_UPLOAD_BYTES:
        raise ParseError(f"图片超过 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB 上限")
    suffix = Path(str(filename or "")).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ParseError(f"不支持的图片格式 {suffix or '(无扩展名)'}，支持 {'/'.join(sorted(ALLOWED_SUFFIXES))}")
    digest = uuid.uuid4().hex[:12]
    name = f"original-{digest}{suffix}"
    return uploads_dir() / name, suffix


def create_job(
    *,
    title: str,
    map_id: str | None,
    is_real_place: bool,
    source_kind: str,
    source_url: str | None,
    license_name: str | None,
    retrieved_at: str | None,
    note: str,
    content: bytes,
    filename: str,
    level: int | None = None,
    floor_name: str | None = None,
    building: str | None = None,
) -> dict[str, Any]:
    """登记一次上传（状态 uploaded），不落解析结果——解析由后台线程执行。"""
    ident = _safe_id(map_id or f"M{uuid.uuid4().hex[:6].upper()}")
    if ident in maps_store._BUILTIN_REGISTRY:
        raise ParseError(f"地图 id 与内置样例冲突: {ident}")
    if _job_path(ident).exists():
        raise ParseError(f"解析任务 id 已存在: {ident}")
    try:
        kind = SourceKind(source_kind)
    except ValueError as exc:
        raise ParseError(f"未知来源类型: {source_kind}") from exc
    if kind is SourceKind.OFFICIAL_DOCUMENT and not source_url:
        raise ParseError("official_document 必须提供 source_url（来源可追溯）")

    dest, suffix = save_upload(content, filename)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(content)

    job: dict[str, Any] = {
        "map_id": ident,
        "title": (title or ident).strip()[:120],
        "status": "uploaded",
        "stages": [{"stage": "uploaded", "at": _now()}],
        "created_at": _now(),
        "image": str(dest),
        "image_name": dest.name,
        "suffix": suffix,
        # 人工填写的真实楼层归属（S2-05 F08）；不进入解析 meta（meta 是 build_document 的关键字参数）
        "attribution": {
            "level": level,
            "floor_name": floor_name,
            "building": building,
        },
        "meta": {
            "map_id": ident,
            "title": (title or ident).strip()[:120],
            "is_real_place": bool(is_real_place),
            "source_kind": kind.value,
            "source_url": source_url,
            "license_name": license_name,
            "retrieved_at": retrieved_at,
            "note": note,
        },
        "parse": None,
        "document": None,
        "previews": {},
        "error": None,
        "imported": False,
    }
    with _JOB_LOCK:
        _write_job(job)
    return job


def _stage(job: dict[str, Any], stage: str) -> None:
    job["stages"].append({"stage": stage, "at": _now()})


def _imwrite(path: Path, img: Any) -> None:
    import cv2
    import numpy as np  # noqa: F401  (img 已是 ndarray)

    ok, buf = cv2.imencode(".png", img)
    if ok:
        buf.tofile(str(path))


def _parse_worker(conn, parse_path: str, doc_meta: dict | None) -> None:
    """独立进程只计算，通过管道返回结果；不写任务状态。"""
    try:
        conn.send((True, parse_image(parse_path, doc_meta=doc_meta)))
    except Exception as exc:
        conn.send((False, f"{type(exc).__name__}: {exc}"))
    finally:
        conn.close()


def _parse_with_timeout(parse_path: str, timeout: float, doc_meta: dict | None = None,
                        cancel_event: threading.Event | None = None):
    """超时/取消后终止并回收专属子进程，防止残留计算占用资源。"""
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe(duplex=False)
    proc = ctx.Process(target=_parse_worker, args=(child, parse_path, doc_meta), daemon=True)
    proc.start()
    child.close()
    deadline = time.monotonic() + timeout
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise ParseError("PARSE_CANCELLED：用户取消解析，计算进程已终止，原图保留")
            if time.monotonic() >= deadline:
                raise ParseError(f"PARSE_TIMEOUT：解析超过 {timeout:g} 秒，计算进程已终止；请降低分辨率或更换图纸")
            if parent.poll(0.05):
                try:
                    ok, value = parent.recv()
                except EOFError as exc:
                    raise ParseError("PARSE_WORKER_EXIT：解析进程意外退出") from exc
                if not ok:
                    raise ParseError(value)
                return value
            if not proc.is_alive():
                raise ParseError("PARSE_WORKER_EXIT：解析进程未返回结果")
    finally:
        if proc.is_alive():
            proc.terminate()
        proc.join(5)
        if proc.is_alive():
            proc.kill()
            proc.join()
        parent.close()
        proc.close()


def cancel_parse(map_id: str) -> dict[str, Any]:
    with _JOB_LOCK:
        job = _read_job(_safe_id(map_id))
        if job["status"] == "cancelled":
            return job
        if job["status"] not in ("uploaded", "parsing", "building"):
            raise ParseError("当前任务没有正在执行的解析或草案计算")
        event = _CANCEL_EVENTS.get(map_id)
        if event is not None:
            event.set()
        job["status"] = "cancelled"
        job["error"] = "PARSE_CANCELLED：用户已取消，原图保留"
        _stage(job, "cancelled")
        _write_job(job)
        return job


def _run_parse(map_id: str, cancel_event: threading.Event | None = None) -> None:
    """后台线程体：输入处置 → 解析（带超时）→ 写预览图与统计 → parsed / failed。"""
    with _JOB_LOCK:
        job = _read_job(map_id)
        cancel_event = cancel_event or _CANCEL_EVENTS.setdefault(map_id, threading.Event())
        if cancel_event.is_set() or job["status"] == "cancelled":
            return
        job["status"] = "parsing"
        _stage(job, "parsing")
        _write_job(job)

    out = job_dir(map_id)
    out.mkdir(parents=True, exist_ok=True)
    settings = get_settings()

    with _parse_slots():
        try:
            if cancel_event.is_set():
                return
            # 输入处置：超过上限的图纸等比例降采样，原图完整保留，坐标映射如实记录
            input_record = parse_prep.prepare(
                job["image"],
                max_parse_pixels=settings.max_parse_pixels,
                dest_dir=out,
            )
            with _JOB_LOCK:
                job = _read_job(map_id)
                if cancel_event.is_set() or job["status"] == "cancelled":
                    return
                job["input"] = input_record
                _stage(job, "prepared")
                _write_job(job)

            result: ParseResult = _parse_with_timeout(
                input_record["parse_path"], settings.parse_timeout_seconds, cancel_event=cancel_event
            )
        except Exception as exc:  # noqa: BLE001 —— 后台线程必须兜底并留痕
            with _JOB_LOCK:
                job = _read_job(map_id)
                if cancel_event.is_set() or job["status"] == "cancelled":
                    return
                job["status"] = "failed"
                job["error"] = f"{type(exc).__name__}: {exc}"
                _stage(job, "failed")
                _write_job(job)
            return

    if cancel_event.is_set():
        return
    problem = result.problem_dict()
    problem["input"] = input_record
    (out / "parse.json").write_text(
        json.dumps(problem, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    previews: dict[str, str] = {}
    for name in ("regions", "separators", "page"):
        arr = result.debug.get(name)
        if arr is None:
            continue
        png = out / f"preview-{name}.png"
        try:
            _imwrite(png, arr)
            previews[name] = png.name
        except Exception:  # noqa: BLE001 —— 预览图失败不影响解析结论
            continue

    with _JOB_LOCK:
        job = _read_job(map_id)
        if cancel_event.is_set() or job["status"] == "cancelled":
            return
        job["status"] = "parsed"
        job["parse"] = "parse.json"
        job["previews"] = previews
        job["stats"] = problem["stats"]
        job["problems"] = problem["problems"]
        job["width"] = problem["width"]
        job["height"] = problem["height"]
        _stage(job, "parsed")
        _write_job(job)


def start_parse(map_id: str) -> dict[str, Any]:
    """启动后台解析线程并立即返回当前状态。"""
    with _JOB_LOCK:
        job = _read_job(_safe_id(map_id))
        if job["status"] in ("uploaded", "failed", "cancelled"):
            _CANCEL_EVENTS[map_id] = threading.Event()
            job["status"] = "parsing"
            job["error"] = None
            _write_job(job)
            threading.Thread(target=_run_parse, args=(map_id, _CANCEL_EVENTS[map_id]), daemon=True).start()
        return job


def recover_orphan_jobs() -> int:
    """进程启动时回收"孤儿"解析任务，返回被回收的数量。

    解析线程是守护线程，进程退出（重启、崩溃）时它会直接消失，
    但 job.json 里仍停在 `parsing`。若不回收，这些任务永远显示"解析中"，
    既误导用户，也会让 `start_parse` 拒绝重新解析。这里如实置为 failed，
    并说明原因，用户可以重新发起解析。
    """
    root = uploads_dir()
    if not root.exists():
        return 0
    recovered = 0
    for p in sorted(root.glob("*/job.json")):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if job.get("status") not in ("parsing", "building"):
            continue
        map_id = job.get("map_id")
        if not map_id:
            continue
        with _JOB_LOCK:
            try:
                fresh = _read_job(map_id)
            except ParseError:
                continue
            if fresh.get("status") not in ("parsing", "building"):
                continue
            fresh["status"] = "failed"
            fresh["error"] = (
                "PARSE_INTERRUPTED：后端进程在解析过程中重启，后台任务已中断，"
                "本次解析没有结果。请重新发起解析"
            )
            _stage(fresh, "failed")
            _write_job(fresh)
        recovered += 1
    return recovered


def get_job(map_id: str) -> dict[str, Any]:
    return _read_job(map_id)


def list_jobs() -> list[dict[str, Any]]:
    root = uploads_dir()
    if not root.exists():
        return []
    out: list[dict[str, Any]] = []
    for p in sorted(root.glob("*/job.json")):
        try:
            job = json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        out.append(
            {
                "map_id": job.get("map_id"),
                "title": job.get("title"),
                "status": job.get("status"),
                "created_at": job.get("created_at"),
                "imported": bool(job.get("imported")),
                "diagnostic_only": bool(job.get("diagnostic_only")),
                "error": job.get("error"),
            }
        )
    return out


def parse_payload(map_id: str) -> dict[str, Any]:
    """几何解析结果（统计 + 问题清单），供 P01「解析状态/几何预览」面板。"""
    job = _read_job(map_id)
    if not job.get("parse"):
        raise ParseError(f"任务 {map_id} 尚未完成几何解析（当前状态 {job['status']}）")
    return json.loads((job_dir(map_id) / job["parse"]).read_text(encoding="utf-8"))


def preview_path(map_id: str, name: str) -> Path:
    job = _read_job(map_id)
    fname = (job.get("previews") or {}).get(name)
    if not fname:
        raise ParseError(f"任务 {map_id} 没有 {name} 预览图")
    path = job_dir(map_id) / fname
    if not path.is_file():
        raise ParseError(f"预览图文件缺失: {fname}")
    return path


def original_path(map_id: str) -> Path:
    job = _read_job(map_id)
    path = Path(job["image"])
    if not path.is_file():
        raise ParseError(f"原图文件缺失: {path.name}")
    return path


def build_document(map_id: str) -> dict[str, Any]:
    """把几何解析结果装配为 MapDocument 草案并落盘（尚未登记为可编辑地图）。"""
    job = _read_job(map_id)
    if job["status"] != "parsed":
        raise ParseError(f"任务 {map_id} 当前状态为 {job['status']}，需先完成几何解析")
    meta = dict(job["meta"])
    meta["source_kind"] = SourceKind(meta["source_kind"])
    settings = get_settings()
    # 与几何解析阶段使用同一份输入（降采样后的派生图），否则两次解析坐标不一致
    input_record = job.get("input") or parse_prep.prepare(
        job["image"],
        max_parse_pixels=settings.max_parse_pixels,
        dest_dir=job_dir(map_id),
    )
    with _JOB_LOCK:
        fresh = _read_job(map_id)
        if fresh["status"] != "parsed":
            raise ParseError("任务状态已改变，请刷新后重试")
        event = _CANCEL_EVENTS[map_id] = threading.Event()
        fresh["status"] = "building"
        _write_job(fresh)
    try:
        with _parse_slots():
            result = _parse_with_timeout(
                input_record["parse_path"], settings.parse_timeout_seconds,
                doc_meta=meta, cancel_event=event,
            )
        with _JOB_LOCK:
            fresh = _read_job(map_id)
            if event.is_set() or fresh["status"] == "cancelled":
                raise ParseError("PARSE_CANCELLED：草案生成已取消")
    except Exception:
        with _JOB_LOCK:
            fresh = _read_job(map_id)
            if fresh["status"] == "building":
                fresh["status"] = "parsed"
                _write_job(fresh)
        raise
    doc = result.document
    if doc is None:
        raise ParseError("解析未产出 MapDocument")
    out = job_dir(map_id) / "document.json"
    out.write_text(doc.model_dump_json(indent=2, exclude_none=False), encoding="utf-8")

    problem = result.problem_dict()
    problem["input"] = input_record
    (job_dir(map_id) / "parse.json").write_text(
        json.dumps(problem, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with _JOB_LOCK:
        job = _read_job(map_id)
        if job["status"] == "cancelled":
            raise ParseError("PARSE_CANCELLED：草案生成已取消")
        job["status"] = "parsed"
        job["document"] = "document.json"
        job["input"] = input_record
        job["stats"] = problem["stats"]
        job["problems"] = problem["problems"]
        _stage(job, "document_built")
        _write_job(job)
    return {
        "counts": {
            "spaces": len(doc.spaces),
            "walls": len(doc.walls),
            "openings": len(doc.openings),
            "facilities": len(doc.facilities),
            "connectors": len(doc.connectors),
        },
        "stats": problem["stats"],
        "problems": problem["problems"],
        "input": input_record,
    }


def import_map(map_id: str, allow_empty: bool = False) -> dict[str, Any]:
    """导入统一空间数据模型：登记为可编辑地图，P02—P05 立即可用。

    S2-05 F11：解析失败（0 个有效空间）时**不得**报告导入成功。
    草案与问题清单始终保留供诊断；只有显式 `allow_empty=True`
    才允许把空结果登记为"诊断用途"地图，并在返回中明确标注。
    """
    job = _read_job(map_id)
    if job["status"] not in ("parsed", "imported"):
        raise ParseError("需先完成解析与草案生成")
    if not job.get("document"):
        build_document(map_id)
        job = _read_job(map_id)
    doc_path = job_dir(map_id) / "document.json"
    doc = MapDocument.model_validate_json(doc_path.read_text(encoding="utf-8"))
    if not doc.spaces and not allow_empty:
        raise ParseError(
            f"IMPORT_BLOCKED_NO_SPACES：解析未得到任何有效空间单元（墙 {len(doc.walls)} 条），"
            "不能登记为可用地图。草案与问题清单已保留，可作为失败诊断任务查看；"
            "如确需登记为诊断用途，请显式指定 allow_empty=true"
        )
    maps_store.register_parsed_map(
        map_id=job["map_id"],
        title=job["title"],
        document_path=doc_path,
        # 叠加底图必须与文档坐标同一像素坐标系：降采样时用派生图，避免二维叠加错位
        image_path=Path((job.get("input") or {}).get("parse_path") or job["image"]),
        parse_path=job_dir(map_id) / "parse.json",
        level=(job.get("attribution") or {}).get("level"),
        floor_name=(job.get("attribution") or {}).get("floor_name"),
        building=(job.get("attribution") or {}).get("building"),
        original_image_path=Path(job["image"]),
    )
    with _JOB_LOCK:
        job = _read_job(map_id)
        job["imported"] = True
        job["status"] = "imported"
        job["diagnostic_only"] = not bool(doc.spaces)
        _stage(job, "imported")
        _write_job(job)
    return {
        "map_id": job["map_id"],
        "title": job["title"],
        "diagnostic_only": not bool(doc.spaces),
        "counts": {
            "spaces": len(doc.spaces),
            "walls": len(doc.walls),
            "openings": len(doc.openings),
            "facilities": len(doc.facilities),
            "connectors": len(doc.connectors),
        },
    }
