"""剖面图编绘领域服务。

“开始编绘”会关联端点坐标交付表：
  * 已通过交付核对的端点，可直接作为初步定位（起点优先，单端也能定位）；
  * 坐标无效的端点进入“退回端点”，等测绘员补报后重新交付；
  * 回执会写明是否能沿用上一次的定位，还是必须等一对端点核齐。

“提交剖面”只接受同一份回执里两个端点都通过核对、且坐标可计算的结果，
同时记录实际采用的起终点坐标与计算出的水平距离。
"""
from __future__ import annotations

import copy
from typing import Any

from app.services.base import BaseModuleService
from app.services.coordinates import distance_as_float, distance_as_text, planar_distance
from app.services.endpoint_delivery import (
    delivery_ledger,
    endpoint_position,
)
from app.store import store


class ProfileSectionService(BaseModuleService):
    MODULE = "profile_section"
    ENTITY = "剖面资料"
    LIST_FIELDS = ["剖面编号", "所属项目", "剖面起点", "剖面终点", "水平比例尺", "垂直比例尺", "编绘人", "备注说明"]
    REQUIRED_FIELDS = ["剖面编号", "所属项目", "剖面起点"]
    STATUS_ORDER = ["待编绘", "编绘中", "已提交", "已审核"]
    ACTION_RULES = {"开始编绘": "编绘中", "提交剖面": "已提交", "审核通过": "已审核"}
    RETRY_ACTIONS = {"重新交付", "重试交付", "生成交付表"}
    NEGATIVE_ACTIONS = []

    # ------------------------------------------------------------------ 动作
    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action in self.RETRY_ACTIONS:
            return self.redeliver(entry_id)
        if action not in self.ACTION_RULES:
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        if action == "开始编绘":
            return self._start_drafting(entry)
        if action == "提交剖面":
            return self._submit_profile(entry)
        return super().run_action(entry_id, action)

    def _start_drafting(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        receipt = delivery_ledger.ensure_current(entry)

        delivery = entry.get("端点交付")
        if not isinstance(delivery, dict):
            delivery = {}
            entry["端点交付"] = delivery
        delivery["最近回执编号"] = receipt["回执编号"]
        delivery["回执状态"] = receipt["状态"]
        delivery["全部核验"] = receipt["全部核验"]
        delivery["部分失败"] = receipt["部分失败"]

        # 初步定位：优先用起点；起点未交付时，已交付的终点也能先定位。
        start_position = next(
            (endpoint_position(row) for row in receipt["行"] if row["端点"] == "起点"),
            None,
        )
        end_position = next(
            (endpoint_position(row) for row in receipt["行"] if row["端点"] == "终点"),
            None,
        )
        positions = [position for position in (start_position, end_position) if position]
        entry["初步定位"] = positions[:1]
        entry["可定位端点"] = positions
        entry["已交付端点"] = positions
        entry["初步定位起点"] = start_position
        entry["初步定位终点"] = end_position
        entry["初步定位端点"] = positions[0] if positions else None
        entry["初步定位坐标"] = (
            f"{positions[0]['测点编号']}({positions[0]['坐标X(m)']}, {positions[0]['坐标Y(m)']})"
            if positions else ""
        )
        entry["初步定位说明"] = (
            f"可按已交付的{positions[0]['端点']}先做初步定位"
            if positions else "暂无可用于初步定位的端点"
        )

        returned = [
            {
                "端点": item["端点"],
                "引用值": item["引用值"],
                "测点编号": item["测点编号"],
                "错误": item["错误"],
            }
            for item in receipt["退回"]
        ]
        entry["退回端点"] = returned

        # 回执：另一端更正到达时，能否沿用第一次定位？
        reuse = self._reuse_decision(receipt, positions, returned)
        entry["回执"] = {
            "回执编号": receipt["回执编号"],
            **reuse,
            # 同义键，便于制图员按不同入口读取同一结论。
            "能否沿用第一次定位": reuse["可沿用上次定位"],
            "必须等端点核齐": reuse["是否需等端点核齐"],
            "已交付端点": positions,
            "初步定位": entry["初步定位"],
            "退回端点": returned,
        }
        entry["交付回执"] = entry["回执"]

        entry["status"] = "编绘中"
        entry["pending"] = True
        entry["abnormal"] = False
        entry["交付状态"] = receipt["状态"]

        if receipt["全部核验"]:
            message = f"{self.ENTITY}已开始编绘，起终点坐标均已通过交付核对"
        elif positions:
            primary = positions[0]["测点编号"] or positions[0]["端点"]
            message = (
                f"{self.ENTITY}已开始编绘，可先用{primary}做初步定位；"
                f"退回端点：{'、'.join(item['端点'] for item in returned)}"
            )
        else:
            message = f"{self.ENTITY}已开始编绘，但起终点均未通过交付核对，暂无法定位"
        return entry, message

    def _reuse_decision(
        self,
        receipt: dict[str, Any],
        positions: list[dict[str, Any]],
        returned: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not positions:
            return {
                "可沿用上次定位": False,
                "是否需等端点核齐": True,
                "说明": "没有通过核对的端点，必须等端点坐标补正后重新交付",
            }

        if receipt["全部核验"]:
            return {
                "可沿用上次定位": True,
                "是否需等端点核齐": False,
                "说明": "一对端点已全部核验，可直接按本回执定位",
            }

        delivered_endpoints = {item["端点"] for item in positions}
        waiting = [item["端点"] for item in returned if item["端点"] not in delivered_endpoints]
        if not waiting:
            return {
                "可沿用上次定位": True,
                "是否需等端点核齐": False,
                "说明": "已交付的端点可沿用；其余端点尚未参与定位",
            }

        return {
            "可沿用上次定位": True,
            "可沿用的端点": positions[0]["端点"],
            "需重新交付的端点": waiting,
            "是否需等端点核齐": True,
            "说明": (
                f"{positions[0]['端点']}可沿用本次实际交付的坐标做初步定位；"
                f"{'、'.join(waiting)}补正后必须重新交付，正式剖面须等一对端点核齐"
            ),
        }

    def _submit_profile(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
        receipt = delivery_ledger.ensure_current(entry)
        if receipt["部分失败"]:
            missing = "、".join(
                f"{item['端点']}（{item['错误']}）" for item in receipt["退回"]
            )
            return None, (
                f"无法提交剖面：回执 {receipt['回执编号']} 仍有端点未通过数值核对：{missing}；"
                "请补正后重新交付，一对端点核齐后再提交"
            )

        rows = {row["端点"]: row for row in receipt["行"]}
        start = rows.get("起点")
        end = rows.get("终点")
        if start is None or end is None:
            return None, "无法提交剖面：回执缺少起点或终点的交付坐标"

        distance = planar_distance(
            start["坐标X(m)"], start["坐标Y(m)"],
            end["坐标X(m)"], end["坐标Y(m)"],
        )
        if distance is None:
            return None, "无法提交剖面：交付坐标无法参与距离计算"

        entry["status"] = "已提交"
        entry["pending"] = False
        entry["abnormal"] = False
        entry["交付状态"] = receipt["状态"]
        delivery = entry.get("端点交付")
        if not isinstance(delivery, dict):
            delivery = {}
            entry["端点交付"] = delivery
        delivery["最近回执编号"] = receipt["回执编号"]
        delivery["回执状态"] = receipt["状态"]
        delivery["全部核验"] = True
        delivery["部分失败"] = False
        entry["正式端点"] = [endpoint_position(start), endpoint_position(end)]
        entry["实际采用端点"] = entry["正式端点"]
        entry["采用端点"] = entry["正式端点"]
        entry["采用起点"] = entry["正式端点"][0]
        entry["采用终点"] = entry["正式端点"][1]
        entry["采用起点坐标"] = {
            "测点编号": start["测点编号"],
            "坐标X(m)": start["坐标X(m)"],
            "坐标Y(m)": start["坐标Y(m)"],
        }
        entry["采用终点坐标"] = {
            "测点编号": end["测点编号"],
            "坐标X(m)": end["坐标X(m)"],
            "坐标Y(m)": end["坐标Y(m)"],
        }
        entry["采用回执编号"] = receipt["回执编号"]
        entry["水平距离(m)"] = distance_as_float(distance)
        entry["计算距离(m)"] = entry["水平距离(m)"]
        entry["剖面距离(m)"] = entry["水平距离(m)"]
        entry["距离"] = entry["水平距离(m)"]
        entry["水平距离文本"] = distance_as_text(distance)
        return entry, (
            f"{self.ENTITY}已提交；实际采用{start['测点编号']}"
            f"({start['坐标X(m)']}, {start['坐标Y(m)']}) → "
            f"{end['测点编号']}({end['坐标X(m)']}, {end['坐标Y(m)']})，"
            f"水平距离 {distance_as_text(distance)} m"
        )

    # ------------------------------------------------------------------ 查询扩展
    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        entry = super().get_entry(entry_id)
        return copy.deepcopy(entry) if entry is not None else None

    def delivery_receipts(self, entry_id: int) -> dict[str, Any] | None:
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        latest = delivery_ledger.latest(entry_id)
        return {
            "剖面ID": entry_id,
            "剖面编号": entry.get("剖面编号", ""),
            "回执": copy.deepcopy(delivery_ledger.receipts(entry_id)),
            "最新回执": copy.deepcopy(latest),
            "交付表": copy.deepcopy(latest["行"] if latest else []),
            "实际交付坐标": copy.deepcopy(delivery_ledger.delivered_positions(entry_id, entry)),
            "初步定位": copy.deepcopy(entry.get("初步定位", [])),
            "正式端点": copy.deepcopy(entry.get("正式端点", [])),
            "采用回执编号": entry.get("采用回执编号", ""),
            "水平距离(m)": entry.get("水平距离(m)"),
        }

    def redeliver(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """重试生成端点坐标交付回执；上一笔实际交付成功的坐标沿用。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        receipt = delivery_ledger.generate(entry)
        if receipt["全部核验"]:
            message = f"交付表已重新生成：{receipt['回执编号']}，起终点均已核验"
        else:
            waiting = "、".join(item["端点"] for item in receipt["退回"])
            message = (
                f"交付表已重新生成：{receipt['回执编号']}，部分交付；"
                f"{waiting}仍待补正，已交付端点沿用上一笔实际坐标"
            )
        payload = self.delivery_receipts(entry_id) or {}
        payload["最新回执"] = copy.deepcopy(receipt)
        return payload, message
