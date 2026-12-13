"""S2-10C 解析性能保护：尺寸检查、等比例降采样、坐标回映射、超时与孤儿回收。

全部离线：不联网，不跑真实大图（用合成小图 + monkeypatch 模拟慢解析）。
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np
import pytest

from backend.app.spatial import parse_prep, parse_service


# ---------------------------------------------------------------------------
# 尺寸检查与缩放计划
# ---------------------------------------------------------------------------


def test_plan_resize_no_downscale_when_within_limit() -> None:
    assert parse_prep.plan_resize(1000, 800, 4_000_000) == (1.0, 1000, 800)
    # 恰好等于上限不缩放
    assert parse_prep.plan_resize(2000, 2000, 4_000_000) == (1.0, 2000, 2000)
    # max_parse_pixels <= 0 = 显式关闭降采样
    assert parse_prep.plan_resize(6000, 4000, 0) == (1.0, 6000, 4000)


def test_plan_resize_is_proportional_and_within_budget() -> None:
    scale, w, h = parse_prep.plan_resize(6000, 4000, 4_000_000)
    assert w * h <= 4_000_000
    assert abs(w / 6000 - h / 4000) < 1e-3  # 等比例，不拉伸
    assert abs(scale - (4_000_000 / 24_000_000) ** 0.5) < 1e-6


def test_plan_resize_rejects_bad_dimensions() -> None:
    with pytest.raises(parse_prep.PrepError):
        parse_prep.plan_resize(0, 100, 1000)


def test_to_original_maps_back_proportionally() -> None:
    scale, w, _h = parse_prep.plan_resize(4000, 2000, 2_000_000)
    assert parse_prep.to_original(100, scale) == pytest.approx(100 / scale)
    ring = parse_prep.ring_to_original([{"x": 10.0, "y": 20.0}], scale)
    assert ring[0]["x"] == pytest.approx(10.0 / scale)
    assert ring[0]["y"] == pytest.approx(20.0 / scale)
    with pytest.raises(parse_prep.PrepError):
        parse_prep.to_original(1.0, 0.0)


# ---------------------------------------------------------------------------
# prepare()：原图必须保留，派生图另存
# ---------------------------------------------------------------------------


def _write_png(path: Path, w: int, h: int) -> None:
    img = np.zeros((h, w, 3), dtype=np.uint8)
    img[:, :] = (255, 255, 255)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    buf.tofile(str(path))


def test_prepare_keeps_original_and_records_mapping(tmp_path: Path) -> None:
    src = tmp_path / "original-big.png"
    _write_png(src, 3000, 2000)
    before = src.read_bytes()

    rec = parse_prep.prepare(src, max_parse_pixels=1_000_000, dest_dir=tmp_path / "job")

    assert src.read_bytes() == before  # 原图逐字节不变
    assert rec["downscaled"] is True
    assert rec["original_width"] == 3000 and rec["original_height"] == 2000
    assert rec["parse_pixels"] <= 1_000_000
    assert rec["parse_path"] != str(src)
    assert Path(rec["parse_path"]).is_file()
    assert rec["interpolation"] == "INTER_AREA"
    # 回映射口径写进记录，任何调用方都能据此换算
    assert "回原图坐标" in rec["coordinate_note"]
    assert f"{rec['scale']:.6f}" in rec["coordinate_note"]
    assert "meters_per_unit 仍为 null" in rec["coordinate_note"]


def test_prepare_no_downscale_returns_original_path(tmp_path: Path) -> None:
    src = tmp_path / "original-small.png"
    _write_png(src, 400, 300)
    rec = parse_prep.prepare(src, max_parse_pixels=4_000_000, dest_dir=tmp_path)
    assert rec["downscaled"] is False
    assert rec["scale"] == 1.0
    assert rec["parse_path"] == str(src)
    assert rec["coordinate_note"] == "解析坐标即原图像素坐标，无需换算。"


def test_prepare_rejects_unreadable_file(tmp_path: Path) -> None:
    bad = tmp_path / "not-an-image.png"
    bad.write_bytes(b"not a png")
    with pytest.raises(parse_prep.PrepError):
        parse_prep.prepare(bad, max_parse_pixels=1000, dest_dir=tmp_path)


# ---------------------------------------------------------------------------
# 超时：不得让任务永远停在 parsing
# ---------------------------------------------------------------------------


def test_parse_with_timeout_reports_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _slow(path, *a, **k):  # noqa: ANN001, ANN003
        time.sleep(2.0)
        raise AssertionError("不该走到这里")

    monkeypatch.setattr(parse_service, "parse_image", _slow)
    with pytest.raises(parse_service.ParseError) as ei:
        parse_service._parse_with_timeout("x.png", 0.2)
    assert "PARSE_TIMEOUT" in str(ei.value)


def test_parse_with_timeout_propagates_real_error(tmp_path: Path) -> None:
    # Windows spawn does not inherit monkeypatches: use a real unreadable image.
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"invalid")
    with pytest.raises(parse_service.ParseError, match="无法|None|image|图片|解码"):
        parse_service._parse_with_timeout(str(bad), 10.0)


def test_cancel_stops_and_reaps_worker() -> None:
    import multiprocessing
    import threading
    before = {p.pid for p in multiprocessing.active_children()}
    event = threading.Event()
    event.set()
    with pytest.raises(parse_service.ParseError, match="PARSE_CANCELLED"):
        parse_service._parse_with_timeout("not-used.png", 10, cancel_event=event)
    assert {p.pid for p in multiprocessing.active_children()} <= before


def test_timeout_reaps_worker() -> None:
    import multiprocessing
    before = {p.pid for p in multiprocessing.active_children()}
    with pytest.raises(parse_service.ParseError, match="PARSE_TIMEOUT"):
        parse_service._parse_with_timeout("not-used.png", 0.001)
    assert {p.pid for p in multiprocessing.active_children()} <= before


# ---------------------------------------------------------------------------
# 孤儿任务回收
# ---------------------------------------------------------------------------


def _fake_job(map_id: str, status: str) -> None:
    d = parse_service.job_dir(map_id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "job.json").write_text(
        json.dumps(
            {
                "map_id": map_id,
                "title": map_id,
                "status": status,
                "stages": [],
                "created_at": parse_service._now(),
                "image": str(d / "original-x.png"),
                "suffix": ".png",
                "attribution": {},
                "meta": {},
                "parse": None,
                "document": None,
                "previews": {},
                "error": None,
                "imported": False,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def test_recover_orphan_jobs_flips_stale_parsing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(parse_service, "uploads_dir", lambda: tmp_path)
    _fake_job("P01ORPHAN", "parsing")
    _fake_job("P01DONE", "parsed")

    assert parse_service.recover_orphan_jobs() == 1
    assert parse_service.get_job("P01ORPHAN")["status"] == "failed"
    assert "PARSE_INTERRUPTED" in (parse_service.get_job("P01ORPHAN")["error"] or "")
    assert parse_service.get_job("P01DONE")["status"] == "parsed"
    # 幂等：再跑一次不会重复处理
    assert parse_service.recover_orphan_jobs() == 0
    # 被回收的任务允许重新发起解析（start_parse 只接受 uploaded/failed）
    monkeypatch.setattr(
        parse_service.threading, "Thread", lambda *a, **k: type("T", (), {"start": lambda self: None})()
    )
    assert parse_service.start_parse("P01ORPHAN")["status"] == "parsing"


def test_run_parse_records_input_and_fails_honestly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """降采样记录必须落进 job 与 parse.json；解析失败必须如实置 failed。"""
    monkeypatch.setattr(parse_service, "uploads_dir", lambda: tmp_path)
    src = tmp_path / "P01INPUT" / "original-x.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    _write_png(src, 3000, 2000)
    _fake_job("P01INPUT", "uploaded")

    seen: dict[str, object] = {}

    class _Res:
        width = 1500
        height = 1000
        stats: dict[str, object] = {"region_count": 3}
        debug: dict[str, object] = {}

        def problem_dict(self) -> dict[str, object]:
            return {"width": self.width, "height": self.height, "stats": self.stats, "problems": []}

    def _fake_parse(path, *a, **k):  # noqa: ANN001, ANN003
        seen["path"] = path
        return _Res()

    monkeypatch.setattr(parse_service, "_parse_with_timeout", _fake_parse)
    monkeypatch.setattr(parse_service, "_parse_slots", lambda: type(
        "S", (), {"__enter__": lambda s: None, "__exit__": lambda s, *e: False})())

    parse_service._run_parse("P01INPUT")

    job = parse_service.get_job("P01INPUT")
    assert job["status"] == "parsed"
    assert job["input"]["downscaled"] is True
    assert job["input"]["parse_pixels"] <= parse_service.get_settings().max_parse_pixels
    # 解析器收到的是降采样后的派生图，不是原图
    assert seen["path"] == job["input"]["parse_path"]
    payload = json.loads((parse_service.job_dir("P01INPUT") / "parse.json").read_text(encoding="utf-8"))
    assert payload["input"]["downscaled"] is True

    # 失败路径
    fail_src = tmp_path / "P01FAIL" / "original-x.png"
    fail_src.parent.mkdir(parents=True, exist_ok=True)
    _write_png(fail_src, 500, 400)
    _fake_job("P01FAIL", "uploaded")
    monkeypatch.setattr(
        parse_service,
        "_parse_with_timeout",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("TOO_FEW_REGIONS：仅识别到 0 个色块区域")),
    )
    parse_service._run_parse("P01FAIL")
    failed = parse_service.get_job("P01FAIL")
    assert failed["status"] == "failed"
    assert "TOO_FEW_REGIONS" in failed["error"]


def test_resize_never_exceeds_budget_and_exact_axes(tmp_path):
    for w, h, budget in [(101, 97, 1000), (99, 99, 10), (6000, 4000, 4000000)]:
        _, tw, th = parse_prep.plan_resize(w, h, budget)
        assert tw * th <= budget
    src = tmp_path / "axes.png"
    _write_png(src, 1001, 803)
    rec = parse_prep.prepare(src, max_parse_pixels=100000, dest_dir=tmp_path)
    ring = parse_prep.ring_to_original([{"x":rec["parse_width"], "y":rec["parse_height"]}], rec["scale_x"], rec["scale_y"])
    assert ring == [{"x":1001.0, "y":803.0}]
