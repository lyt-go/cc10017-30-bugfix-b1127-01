"""坐标数值与 CSV 交付值的统一处理。

坐标只有在完整匹配数值文法时才算“可计算”：
  - 允许首尾空白、正负号、小数点和科学计数法；
  - 不允许单位后缀、千分位、下划线、NaN/Infinity 等字符。

CSV 导出时，真正的负数（如 ``-12.5``）必须原样写出，不能加 ``'`` 前缀；
只有以公式起始字符开头、但不是合法数值的文字字段才做原有的防注入转义。
"""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, localcontext

# 严格数值文法：可选符号 + 十进制数字（可带小数）+ 可选指数。
_NUMBER_RE = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?")


def parse_number(value: object) -> Decimal | None:
    """把登记值解析成有限十进制数；任何夹杂其他字符的输入都返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            number = Decimal(str(value))
        except (InvalidOperation, ValueError):
            return None
    elif isinstance(value, str):
        text = value.strip()
        if not text or _NUMBER_RE.fullmatch(text) is None:
            return None
        try:
            number = Decimal(text)
        except InvalidOperation:
            return None
    else:
        return None
    if not number.is_finite():
        return None
    return number


def planar_distance(x1: object, y1: object, x2: object, y2: object) -> Decimal | None:
    """平面端点距离；任一坐标不是可计算数值时返回 None。"""
    first_x = parse_number(x1)
    first_y = parse_number(y1)
    second_x = parse_number(x2)
    second_y = parse_number(y2)
    if None in (first_x, first_y, second_x, second_y):
        return None
    dx = second_x - first_x  # type: ignore[operator]
    dy = second_y - first_y  # type: ignore[operator]
    with localcontext() as context:
        context.prec = 28
        return (dx * dx + dy * dy).sqrt()


def distance_as_float(distance: Decimal | None, digits: int = 3) -> float | None:
    if distance is None:
        return None
    return round(float(distance), digits)


def distance_as_text(distance: Decimal | None, digits: int = 3) -> str:
    if distance is None:
        return ""
    return format(
        distance.quantize(Decimal("1." + "0" * digits) if digits else Decimal("1")), "f"
    )


def csv_safe_value(value: object, *, numeric: bool = False) -> object:
    """CSV 单元格的防公式注入处理。

    原有规则：文字值以 ``=``、``+``、``-``、``@`` 开头时加单引号前缀，
    列名和顺序不变。坐标等数值列额外按 ``numeric=True`` 调用：
    只要整个值本身是合法数值（含 -12.5、+25、1e3），就按原值写出，
    不能当文字加前缀，否则文件值与登记值不一致，剖面距离也无法计算。
    """
    text = "" if value is None else str(value)
    if numeric and parse_number(value) is not None:
        return value
    if text.startswith(("=", "+", "-", "@")):
        return "'" + text
    return value
