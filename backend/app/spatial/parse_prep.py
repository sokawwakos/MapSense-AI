"""S2-10C 解析输入预处理：尺寸检查 + 等比例降采样 + 坐标回映射。

背景（为什么必须有这一层）
----------------------------------------
色彩连通域解析器（`converters/color_region.py`）在**原始分辨率**上整图解码，
且它的全部判据都是**像素绝对值**（`MIN_REGION_AREA=700`、`MAX_APPROX_DEVIATION=1.6`、
`MIN_PALETTE_SHARE=0.0015` 等）。实测一张 12MP 的公开车站图纸解析超过 8 小时仍未结束。

本机实测耗时曲线（同一张 3000x4000 公开 CC0 车站图纸，`research/runs/s210c/hh_scale.json`）：

| 输入像素 | 尺寸 | 耗时 | 色块数 |
|---|---|---|---|
| 0.25MP | 433x577 | 2.8s | 0（`TOO_FEW_REGIONS`） |
| 0.5MP | 612x816 | 10.5s | 1 |
| 1MP | 866x1155 | 56.5s | 2 |
| 2MP | 1225x1633 | 607s | 19 |
| 4MP | 1732x2309 | 1149s | 35 |
| 12MP（原图） | 3000x4000 | >600s 未完成 | — |

耗时随像素**超线性**增长，且降采样会改变像素绝对阈值下的结果（色块数随尺寸变化），
因此上限取值必须在「能解析出足够色块」与「能在可接受时间内完成」之间权衡：
过低（≤1MP）会把真实图纸判成 `TOO_FEW_REGIONS`，过高则回到小时级等待。

红线（与 AGENTS.md / 验收口径一致）
----------------------------------------
1. **原图永远保留**，降采样只产生一份派生文件，绝不覆盖原图。
2. 降采样会改变像素绝对阈值下的结果，因此它是一次**必须被记录的显式变换**：
   原图尺寸、解析图尺寸、缩放系数、插值方式全部写进任务记录与 parse.json。
3. 解析结果的坐标位于**解析图像素坐标系**。回映射到原图只需除以 `scale`
   （等比例、y 轴同向），本模块提供该函数，任何调用方都不得自行猜测比例。
4. 降采样**不产生比例尺**：`meters_per_unit` 仍由原有逻辑保持 None，
   绝不因为知道原图尺寸就推断真实米制距离。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import cv2
import numpy as np

#: 降采样使用的插值方式。INTER_AREA 在缩小图像时不会伪造新的色块边缘，
#: 比 INTER_LINEAR 更接近"把色块整体缩小"，对连通域判据更友好。
RESIZE_INTERPOLATION = cv2.INTER_AREA


class PrepError(ValueError):
    """输入图片无法读取或无法写出派生文件。"""


def read_image(path: str | Path) -> np.ndarray:
    """按项目内路径读取图片（与解析器同一套 imdecode 口径，支持中文路径）。"""
    img = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise PrepError(f"无法读取图片：{Path(path).name}")
    return img


def imwrite(path: str | Path, img: np.ndarray) -> None:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise PrepError(f"派生解析图写出失败：{Path(path).name}")
    buf.tofile(str(path))


def plan_resize(width: int, height: int, max_parse_pixels: int) -> tuple[float, int, int]:
    """按像素总数上限算出等比例缩放系数与目标尺寸。

    返回 `(scale, target_w, target_h)`。`max_parse_pixels <= 0` 表示不降采样。
    只缩小不放大；目标尺寸至少 1px。
    """
    if width <= 0 or height <= 0:
        raise PrepError(f"图片尺寸非法：{width}x{height}")
    total = width * height
    if max_parse_pixels <= 0 or total <= max_parse_pixels:
        return 1.0, width, height
    scale = (max_parse_pixels / total) ** 0.5
    return scale, max(1, int(width * scale)), max(1, int(height * scale))


def prepare(
    original: str | Path,
    *,
    max_parse_pixels: int,
    dest_dir: str | Path,
) -> dict[str, Any]:
    """准备一次解析的输入，返回输入处置记录。

    记录字段（写入 job["input"] 与 parse.json["input"]）：
    - `original_path` / `original_width` / `original_height` / `original_pixels`
    - `parse_path`：真正交给解析器的文件（未降采样时就是原图）
    - `parse_width` / `parse_height` / `parse_pixels`
    - `downscaled`：是否发生降采样
    - `scale`：`parse / original` 的线性比例（等比例，x 与 y 相同）
    - `interpolation`：降采样插值方式名
    - `max_parse_pixels`：本次生效的上限（口径可追溯）
    - `coordinate_note`：坐标系结论（解析坐标在哪个像素空间、如何回原图）

    绝不修改原图文件。
    """
    src = Path(original)
    img = read_image(src)
    h, w = img.shape[:2]
    scale, tw, th = plan_resize(w, h, max_parse_pixels)

    record: dict[str, Any] = {
        "original_path": str(src),
        "original_width": int(w),
        "original_height": int(h),
        "original_pixels": int(w * h),
        "max_parse_pixels": int(max_parse_pixels),
        "downscaled": False,
        "scale": 1.0,
        "scale_x": 1.0,
        "scale_y": 1.0,
        "interpolation": None,
        "parse_path": str(src),
        "parse_width": int(w),
        "parse_height": int(h),
        "parse_pixels": int(w * h),
        "coordinate_note": "解析坐标即原图像素坐标，无需换算。",
    }

    if (tw, th) == (w, h):
        return record

    small = cv2.resize(img, (tw, th), interpolation=RESIZE_INTERPOLATION)
    dest = Path(dest_dir) / f"parse-{src.stem.split('-')[-1]}.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    imwrite(dest, small)

    record.update(
        {
            "downscaled": True,
            # 记录实际生效比例（整数目标尺寸会带来极小偏差），回映射必须用它而不是理论值
            "scale": tw / w,
            "scale_x": tw / w,
            "scale_y": th / h,
            "interpolation": "INTER_AREA",
            "parse_path": str(dest),
            "parse_width": int(tw),
            "parse_height": int(th),
            "parse_pixels": int(tw * th),
            "coordinate_note": (
                f"解析坐标位于 {tw}x{th} 的降采样图像素坐标系；"
                f"回原图坐标 = 解析坐标 / {round(tw / w, 6):.6f}；y 回映射 = 解析 y / {th / h:.9f}（整数取整后的两轴比例分别记录，y 轴同向）。"
                "原图已完整保留。降采样不产生比例尺，meters_per_unit 仍为 null。"
            ),
        }
    )
    return record


def to_original(value: float, scale: float) -> float:
    """把解析图坐标轴上的一个值换算回原图像素坐标。

    `scale` 必须是 `prepare()` 记录的**实际**比例（不是理论值），
    否则会产生可感知的累积错位。
    """
    if scale <= 0:
        raise PrepError(f"缩放系数非法：{scale}")
    return float(value) / scale


def ring_to_original(ring: list[dict[str, float]], scale: float, scale_y: float | None = None) -> list[dict[str, float]]:
    """把空间/墙体轮廓（`[{x, y}, ...]`）整体映射回原图像素坐标。"""
    return [
        {"x": round(to_original(float(p["x"]), scale), 3), "y": round(to_original(float(p["y"]), scale if scale_y is None else scale_y), 3)}
        for p in ring
    ]
