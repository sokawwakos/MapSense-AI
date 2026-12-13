"""盲文（Unicode Braille Patterns）点位转换。

红线约束
--------
本项目只实现**国际通用盲文（Grade 1 单字盲文）**对拉丁字母、阿拉伯数字与
少量标点的确定性转写。中文盲文需按《汉语盲文方案》以音节逐字转写，
本模块**未实现**，遇到无法转写的字符时返回 `supported=False` 并给出原因，
**绝不虚构盲文点位**。
"""

from __future__ import annotations

# 6 点盲文字符：点位编号 1=左上 2=左中 3=左下 4=右上 5=右中 6=右下
_LETTER_DOTS: dict[str, tuple[int, ...]] = {
    "a": (1,), "b": (1, 2), "c": (1, 4), "d": (1, 4, 5), "e": (1, 5),
    "f": (1, 2, 4), "g": (1, 2, 4, 5), "h": (1, 2, 5), "i": (2, 4),
    "j": (2, 4, 5), "k": (1, 3), "l": (1, 2, 3), "m": (1, 3, 4),
    "n": (1, 3, 4, 5), "o": (1, 3, 5), "p": (1, 2, 3, 4),
    "q": (1, 2, 3, 4, 5), "r": (1, 2, 3, 5), "s": (2, 3, 4),
    "t": (2, 3, 4, 5), "u": (1, 3, 6), "v": (1, 2, 3, 6),
    "w": (2, 4, 5, 6), "x": (1, 3, 4, 6), "y": (1, 3, 4, 5, 6),
    "z": (1, 3, 5, 6),
}
# 数字前缀 ⠼（点位 3,4,5,6）后接 a..j 表示 1..0
_NUMBER_SIGN = (3, 4, 5, 6)
_DIGIT_LETTER = {
    "1": "a", "2": "b", "3": "c", "4": "d", "5": "e",
    "6": "f", "7": "g", "8": "h", "9": "i", "0": "j",
}
_PUNCT: dict[str, tuple[int, ...]] = {
    ",": (2,), ";": (2, 3), ":": (2, 5), ".": (2, 5, 6),
    "?": (2, 6), "!": (2, 3, 5), "-": (3, 6), "/": (3, 4),
    "(": (2, 3, 6), ")": (3, 5, 6), "'": (3,),
}

_CHAR_TO_DOTS: dict[str, tuple[int, ...]] = {**_LETTER_DOTS, **_PUNCT}


def char_to_dots(ch: str) -> tuple[int, ...] | None:
    """单字符 → 盲文点位。空格返回空元组；无法转写返回 None。"""
    if ch == " ":
        return ()
    return _CHAR_TO_DOTS.get(ch.lower())


def text_to_braille(text: str) -> dict[str, object]:
    """把文本转写为盲文。

    返回：
      - ``braille``   盲文点字串；含不可转写字符时为 ``None``
      - ``supported`` 是否全部字符可转写
      - ``cells``     逐字符点位（含空格），供 SVG 逐点绘制
      - ``note``      不可转写时的原因说明（不虚构替代内容）
    """
    cells: list[dict[str, object]] = []
    out: list[str] = []
    unsupported: list[str] = []
    in_number = False

    for ch in text:
        if ch.isdigit():
            if not in_number:
                out.append(_dots_to_char(_NUMBER_SIGN))
                cells.append({"char": "#", "dots": list(_NUMBER_SIGN), "is_prefix": True})
                in_number = True
            dots = _CHAR_TO_DOTS[_DIGIT_LETTER[ch]]
        else:
            in_number = False
            if ch.isspace():
                cells.append({"char": " ", "dots": [], "is_prefix": False})
                out.append(" ")
                continue
            dots = char_to_dots(ch)
            if dots is None:
                unsupported.append(ch)
                cells.append({"char": ch, "dots": [], "is_prefix": False})
                out.append("?")
                continue
        cells.append({"char": ch.lower(), "dots": list(dots), "is_prefix": False})
        out.append(_dots_to_char(dots))

    if unsupported:
        uniq = "".join(dict.fromkeys(unsupported))
        return {
            "braille": None,
            "supported": False,
            "cells": cells,
            "note": (
                f"字符「{uniq}」无法用国际盲文转写"
                "（中文盲文需按《汉语盲文方案》逐音节转写，当前未实现），"
                "不虚构盲文点位"
            ),
        }
    return {
        "braille": "".join(out),
        "supported": True,
        "cells": cells,
        "note": None,
    }


def _dots_to_char(dots: tuple[int, ...] | list[int]) -> str:
    """点位 → Unicode Braille Pattern（U+2800 + 位掩码）。"""
    # Unicode 盲文位掩码：点 1..6 依次对应 bit0..bit5（低位=左列，从下往上为 3,2,1）
    mask = 0
    for d in dots:
        if 1 <= d <= 6:
            mask |= 1 << (d - 1)
    return chr(0x2800 + mask)
