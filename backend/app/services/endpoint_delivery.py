"""端点坐标交付表：把剖面的起终点解析为测点坐标，生成带回执的交付记录。

设计要点
========
* 交付表按“端点行”记录每次实际交付的坐标；坐标原文（例如 ``-12.5``）原样保留，
  不把数值改写成文字，也不给真实负数加前缀。
* 一端坐标无效时，整份回执是“部分交付”，已成功的端点行照常保留；
  重试生成时优先沿用上一笔实际交付的行，避免把部分失败当成全部核验。
* 回执是剖面“开始编绘”和“提交剖面”的端点坐标依据：正式剖面只能采用
  回执里可计算、有效，且在同一张回执里通过核对的端点。
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone
from typing import Any

from app.services.coordinates import csv_safe_value, parse_number
from app.store import store

ENDPOINT_FIELDS = (("起点", "剖面起点"), ("终点", "剖面终点"))


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _coordinates_computable(row: dict[str, Any]) -> bool:
    return (
        parse_number(row.get("坐标X(m)")) is not None
        and parse_number(row.get("坐标Y(m)")) is not None
    )


def _preference(row: dict[str, Any]) -> tuple[bool, bool, int]:
    """同编号重复登记时：优先有效、可计算且 id 最新的记录。"""
    active = str(row.get("status", "")) != "已废弃"
    return (active and _coordinates_computable(row), active, int(row.get("id", 0)))


def resolve_survey_point(reference: Any) -> dict[str, Any] | None:
    """把剖面里的起终点标识解析到测点档案。

    支持测点编号、测点 id、以及备注中登记过的钻孔编号（示例数据里的
    ``ZK-A1`` 对应测点 ``CP-A1``）。同一测点编号重复登记时取最新的有效记录，
    这样测绘员补报后剖面能沿用到补正后的坐标。
    """
    text = "" if reference is None else str(reference).strip()
    if not text:
        return None

    rows = store.rows("survey_point")
    exact = [row for row in rows if str(row.get("测点编号", "")).strip() == text]
    if exact:
        return max(exact, key=_preference)

    if text.lstrip("-").isdigit():
        wanted = int(text)
        for row in rows:
            if int(row.get("id", 0)) == wanted:
                return row

    matches = [
        row for row in rows
        if text.casefold() in str(row.get("备注说明", "")).casefold()
    ]
    if matches:
        # 备注里的钻孔编号必须唯一指向一个测点，避免把端点交付到别的孔位。
        codes = {str(row.get("测点编号", "")) for row in matches}
        if len(codes) > 1:
            return None
        return max(matches, key=_preference)
    return None


def coordinate_snapshot(point: dict[str, Any] | None) -> dict[str, Any]:
    """返回测点当前的坐标快照：原文、可计算标记和有效标记。"""
    if point is None:
        return {
            "测点": None,
            "测点编号": "",
            "测点ID": None,
            "坐标X(m)": "",
            "坐标Y(m)": "",
            "X可计算": False,
            "Y可计算": False,
            "可计算": False,
            "有效": False,
            "错误": "未找到对应测点",
            "X数值": None,
            "Y数值": None,
            "status": "",
        }

    x_raw = "" if point.get("坐标X(m)") is None else str(point.get("坐标X(m)")).strip()
    y_raw = "" if point.get("坐标Y(m)") is None else str(point.get("坐标Y(m)")).strip()
    x_number = parse_number(x_raw)
    y_number = parse_number(y_raw)
    # 平面剖面需要两个坐标轴都能计算；空值或夹杂其他字符都不可参与距离。
    x_computable = x_number is not None
    y_computable = y_number is not None
    status = str(point.get("status", ""))
    active = status != "已废弃"

    errors: list[str] = []
    if not x_computable:
        errors.append("坐标X为空" if not x_raw else "坐标X含非数值字符")
    if not y_computable:
        errors.append("坐标Y为空" if not y_raw else "坐标Y含非数值字符")
    if not active:
        errors.append("测点已废弃")

    return {
        "测点": point,
        "测点编号": str(point.get("测点编号", "")),
        "测点ID": int(point.get("id", 0)),
        "坐标X(m)": x_raw,
        "坐标Y(m)": y_raw,
        "X可计算": x_computable,
        "Y可计算": y_computable,
        "可计算": x_computable and y_computable,
        "有效": active,
        "错误": "；".join(errors),
        "X数值": x_number,
        "Y数值": y_number,
        "status": status,
    }


def endpoint_position(row: dict[str, Any]) -> dict[str, Any]:
    """从回执行生成“初步定位/正式采用端点”所需的精简坐标。"""
    return {
        "端点": row.get("端点", ""),
        "测点编号": row.get("测点编号", ""),
        "坐标X(m)": row.get("坐标X(m)", ""),
        "坐标Y(m)": row.get("坐标Y(m)", ""),
        "回执编号": row.get("回执编号", ""),
        "交付时间": row.get("交付时间", ""),
        "沿用上次交付": bool(row.get("沿用上次交付")),
        "来源回执编号": row.get("来源回执编号", ""),
    }


class EndpointDeliveryLedger:
    """按剖面登记端点坐标交付回执；内存实现，与数据仓库同生命周期。"""

    def __init__(self) -> None:
        self._receipts: dict[int, list[dict[str, Any]]] = {}
        # 端点级实际交付缓存：生成中途被打断时，已成功的端点仍可查到上一笔坐标。
        self._delivered: dict[tuple[int, str], dict[str, Any]] = {}
        # 被新交付覆盖掉的上一笔端点坐标，供回执/审计查询。
        self._previous: dict[tuple[int, str], list[dict[str, Any]]] = {}
        self._next_id = 1

    # ------------------------------------------------------------------ 查询
    def receipts(self, profile_id: int) -> list[dict[str, Any]]:
        return list(self._receipts.get(int(profile_id), []))

    def latest(self, profile_id: int) -> dict[str, Any] | None:
        history = self._receipts.get(int(profile_id), [])
        return history[-1] if history else None

    def last_delivered(self, profile_id: int, endpoint: str) -> dict[str, Any] | None:
        """返回该端点最近一次实际交付（可计算）的坐标行。

        先查端点级缓存：即使回执生成中断、整张回执尚未落账，也能拿到
        上一笔真正交付成功的坐标，重试时不会被部分失败覆盖。
        """
        cached = self._delivered.get((int(profile_id), endpoint))
        if cached is not None:
            return copy.deepcopy(cached)
        for receipt in reversed(self._receipts.get(int(profile_id), [])):
            for row in receipt.get("行", []):
                if row.get("端点") == endpoint and row.get("可计算"):
                    return copy.deepcopy(row)
        return None

    def delivered_positions(
        self, profile_id: int, profile: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """列出该剖面所有端点最近一次实际交付的坐标。

        传入剖面时，额外标记该坐标是否仍与当前登记值一致、是否可用于正式剖面；
        “上一笔实际交付”不等于“当前仍有效”，避免把旧坐标误当核验结果。
        被覆盖的上一笔坐标保留在 ``上一笔交付`` 里，生成中断重试后仍能追溯到。
        """
        order = {endpoint: index for index, (endpoint, _) in enumerate(ENDPOINT_FIELDS)}
        items = [
            copy.deepcopy(row) for (pid, _), row in self._delivered.items()
            if pid == int(profile_id)
        ]
        items.sort(key=lambda row: order.get(row.get("端点"), 99))
        for item in items:
            history = self._previous.get((int(profile_id), item.get("端点", "")), [])
            item["上一笔交付"] = copy.deepcopy(history[-1]) if history else None
            if profile is None:
                continue
            field = dict(ENDPOINT_FIELDS).get(item.get("端点", ""), "")
            snapshot = coordinate_snapshot(resolve_survey_point(profile.get(field)))
            current = bool(
                snapshot["可计算"]
                and snapshot["有效"]
                and snapshot["测点编号"] == item.get("测点编号")
                and snapshot["坐标X(m)"] == item.get("坐标X(m)")
                and snapshot["坐标Y(m)"] == item.get("坐标Y(m)")
            )
            item["当前登记仍一致"] = current
            item["可用于正式剖面"] = current
        return items

    # ------------------------------------------------------------------ 登记联动
    def refresh_profiles_for_point(self, point: dict[str, Any]) -> None:
        """测点补报/变动后，把引用它的剖面标记为待重新交付。

        这一笔不直接改写交付表：交付只由剖面动作或显式重试触发，
        旧回执与上一笔实际交付坐标保持可查。
        """
        code = str(point.get("测点编号", "")).strip()
        point_id = str(point.get("id", ""))
        if not code and not point_id:
            return
        for profile in store.rows("profile_section"):
            refs = {
                str(profile.get("剖面起点", "")).strip(),
                str(profile.get("剖面终点", "")).strip(),
            }
            if code not in refs and point_id not in refs:
                continue
            profile["交付状态"] = "待重新交付"
            profile["交付变更"] = f"测点{code}于{_now()}更新，重新编绘前须重新交付端点坐标"

    # ------------------------------------------------------------------ 生成
    def _build(self, profile: dict[str, Any]) -> dict[str, Any]:
        profile_id = int(profile["id"])
        received_at = _now()
        receipt_id = self._next_id
        self._next_id += 1
        receipt_code = f"RCPT-{receipt_id:06d}"

        rows: list[dict[str, Any]] = []
        returned: list[dict[str, Any]] = []

        for endpoint, field in ENDPOINT_FIELDS:
            reference = profile.get(field)
            point = resolve_survey_point(reference)
            snapshot = coordinate_snapshot(point)
            if snapshot["可计算"] and snapshot["有效"]:
                # 未确认的端点只登记、不交付：真正写入交付表的只有通过核对的一行。
                prior = self.last_delivered(profile_id, endpoint)
                reused = bool(
                    prior
                    and prior.get("测点编号") == snapshot["测点编号"]
                    and prior.get("坐标X(m)") == snapshot["坐标X(m)"]
                    and prior.get("坐标Y(m)") == snapshot["坐标Y(m)"]
                )
                first_delivered = prior.get("首次交付时间", received_at) if reused else received_at
                source = prior.get("回执编号", "") if reused else ""
                # 仅当整张回执成功落账后才算“实际交付”，见下方统一入缓存。
                rows.append({
                    "回执编号": receipt_code,
                    "回执ID": receipt_id,
                    "端点": endpoint,
                    "测点编号": snapshot["测点编号"],
                    "测点ID": snapshot["测点ID"],
                    "坐标X(m)": snapshot["坐标X(m)"],
                    "坐标Y(m)": snapshot["坐标Y(m)"],
                    "X可计算": snapshot["X可计算"],
                    "Y可计算": snapshot["Y可计算"],
                    "可计算": True,
                    "有效": True,
                    "交付时间": received_at,
                    "首次交付时间": first_delivered,
                    "来源回执编号": source,
                    "沿用上次交付": reused,
                    "错误": "",
                })
            else:
                returned.append({
                    "端点": endpoint,
                    "引用值": "" if reference is None else str(reference),
                    "测点编号": snapshot["测点编号"],
                    "测点ID": snapshot["测点ID"],
                    "坐标X(m)": snapshot["坐标X(m)"],
                    "坐标Y(m)": snapshot["坐标Y(m)"],
                    "X可计算": snapshot["X可计算"],
                    "Y可计算": snapshot["Y可计算"],
                    "可计算": False,
                    "有效": snapshot["有效"],
                    "错误": snapshot["错误"] or "端点坐标无法参与距离计算",
                })

        receipt = {
            "回执ID": receipt_id,
            "回执编号": receipt_code,
            "剖面ID": profile_id,
            "剖面编号": str(profile.get("剖面编号", "")),
            "所属项目": str(profile.get("所属项目", "")),
            "生成时间": received_at,
            "更新时间": received_at,
            "状态": "已交付" if not returned else "部分交付",
            "全部核验": not returned,
            "部分失败": bool(returned),
            "行": rows,
            "退回": returned,
            "重试": False,
            "上一笔回执编号": "",
        }
        # 回执与端点缓存成对写入：中断发生在写入前时，上一笔实际交付仍然可查；
        # 写入后则两者一致，不会出现“有坐标却没有回执”的假交付。
        for row in rows:
            key = (profile_id, row["端点"])
            existing = self._delivered.get(key)
            if existing is not None and (
                existing.get("回执编号") != receipt_code
                and (
                    existing.get("坐标X(m)") != row["坐标X(m)"]
                    or existing.get("坐标Y(m)") != row["坐标Y(m)"]
                )
            ):
                self._previous.setdefault(key, []).append(copy.deepcopy(existing))
            self._delivered[key] = copy.deepcopy(row)
        self._receipts.setdefault(profile_id, []).append(receipt)
        return receipt

    def generate(self, profile: dict[str, Any]) -> dict[str, Any]:
        """重新生成一份交付回执（重试入口）。已成功端点的首次交付时间会沿用。"""
        receipt = self._build(profile)
        history = self._receipts.get(int(profile["id"]), [])
        if len(history) >= 2:
            receipt["重试"] = True
            receipt["上一笔回执编号"] = history[-2]["回执编号"]
        return receipt

    def ensure_current(self, profile: dict[str, Any]) -> dict[str, Any]:
        """返回与当前登记值一致的最近回执；不一致或不存在时重新交付。"""
        latest = self.latest(int(profile["id"]))
        if latest is not None and self._matches_current(latest, profile):
            return latest
        return self.generate(profile)

    def _matches_current(self, receipt: dict[str, Any], profile: dict[str, Any]) -> bool:
        if int(receipt.get("剖面ID", -1)) != int(profile["id"]):
            return False
        rows_by_endpoint = {row["端点"]: row for row in receipt.get("行", [])}
        returned_endpoints = {item["端点"] for item in receipt.get("退回", [])}
        for endpoint, field in ENDPOINT_FIELDS:
            snapshot = coordinate_snapshot(resolve_survey_point(profile.get(field)))
            valid = snapshot["可计算"] and snapshot["有效"]
            if valid:
                # 端点已补正但旧回执没有它的交付行 → 必须重新交付。
                row = rows_by_endpoint.get(endpoint)
                if row is None or (
                    row.get("测点编号") != snapshot["测点编号"]
                    or row.get("坐标X(m)") != snapshot["坐标X(m)"]
                    or row.get("坐标Y(m)") != snapshot["坐标Y(m)"]
                ):
                    return False
            elif endpoint in returned_endpoints:
                # 仍不可计算：只有引用值没变过才可沿用这份退回结论。
                returned = next(
                    item for item in receipt["退回"] if item["端点"] == endpoint
                )
                if returned.get("引用值") != ("" if profile.get(field) is None else str(profile.get(field))):
                    return False
            else:
                # 曾交付过的端点现在不可计算/已废弃，也必须重新交付并退回。
                return False
        return True

    # ------------------------------------------------------------------ 导出
    RECEIPT_CSV_COLUMNS = [
        "回执编号", "端点", "测点编号", "坐标X(m)", "坐标Y(m)",
        "可计算", "有效", "交付时间", "首次交付时间", "来源回执编号", "错误",
    ]
    RECEIPT_CSV_NUMERIC_COLUMNS = {"坐标X(m)", "坐标Y(m)"}

    @classmethod
    def receipt_rows_for_csv(cls, receipt: dict[str, Any]) -> list[list[Any]]:
        output: list[list[Any]] = []
        for kind in ("行", "退回"):
            for row in receipt.get(kind, []):
                cells: list[Any] = []
                for column in cls.RECEIPT_CSV_COLUMNS:
                    if column in ("可计算", "有效"):
                        cells.append("是" if row.get(column) else "否")
                    elif column == "回执编号" and kind == "退回":
                        cells.append(receipt.get("回执编号", ""))
                    else:
                        cells.append(csv_safe_value(
                            row.get(column, ""),
                            numeric=column in cls.RECEIPT_CSV_NUMERIC_COLUMNS,
                        ))
                output.append(cells)
        return output


delivery_ledger = EndpointDeliveryLedger()
