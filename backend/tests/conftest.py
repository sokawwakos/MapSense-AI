"""pytest 公共配置：把项目根目录加入 sys.path，使 `import backend.app...` 可用。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from testdata import make_connector, make_doc, make_facility, make_space
from backend.app.spatial.model import FacilityKind, MapDocument, VerificationStatus

#: 付费检索来源的密钥变量。测试进程**绝不能**用本机 .env 里的真实密钥出站调用
#: 付费接口，因此下面的 autouse fixture 强制把它们置空（环境变量优先级高于 .env 文件）。
_PAID_KEY_ENVS = (
    "DEEPSEEK_API_KEY",
    "BOCHA_API_KEY",
    "BRAVE_SEARCH_API_KEY",
    "TAVILY_API_KEY",
)


@pytest.fixture(autouse=True)
def _no_paid_search_keys(monkeypatch: pytest.MonkeyPatch):
    """保证任何测试都不会真实调用付费检索 API。"""
    from backend.app.config import get_settings

    for name in _PAID_KEY_ENVS:
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def base_doc() -> MapDocument:
    """标准测试文档（f1 层四个房间，像素坐标，0.5 m/px，y 向下）：

    空间：
      s_a (0,0)-(4,4)      与 s_b 共墙（x=4, y 0..4）
      s_b (4,0)-(8,4)      与 s_a 共墙
      s_c (0,4)-(4,8)      与 s_a 共墙（y=4, x 0..4）
      s_d (10,10)-(12,12)   孤立，无连接体
    连接体：
      c1 门 s_a→s_b  可通行 + 无障碍（已核验）
      c2 门 s_a→s_c  可通行、无障碍未知（已核验）
      c3 门 s_b→s_d  通行条件未知（traversable=None）
    设施：
      f1 无障碍卫生间（已核验）
      f2 入口（accessible=True 但仅 AI 提出 → 应触发 UNVERIFIED_ACCESSIBLE）
    """
    return make_doc(
        spaces=[
            make_space("s_a", [(0, 0), (4, 0), (4, 4), (0, 4)]),
            make_space("s_b", [(4, 0), (8, 0), (8, 4), (4, 4)]),
            make_space("s_c", [(0, 4), (4, 4), (4, 8), (0, 8)]),
            make_space("s_d", [(10, 10), (12, 10), (12, 12), (10, 12)]),
        ],
        connectors=[
            make_connector("c1", "s_a", "s_b", accessible=True),
            make_connector("c2", "s_a", "s_c"),
            make_connector("c3", "s_b", "s_d", traversable=None),
        ],
        facilities=[
            make_facility(
                "f1", 1, 1,
                kind=FacilityKind.ACCESSIBLE_TOILET,
                accessible=True,
                space_id="s_a",
            ),
            make_facility(
                "f2", 5, 1,
                kind=FacilityKind.ENTRANCE,
                accessible=True,
                verification=VerificationStatus.AI_PROPOSED,
                space_id="s_b",
            ),
        ],
    )
