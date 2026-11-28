"""测绘布点领域服务"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.endpoint_delivery import delivery_ledger


class SurveyPointService(BaseModuleService):
    MODULE = "survey_point"
    ENTITY = "测点档案"
    LIST_FIELDS = ["测点编号", "所属项目", "坐标X(m)", "坐标Y(m)", "高程(m)", "测点类型", "布设人", "备注说明"]
    REQUIRED_FIELDS = ["测点编号", "所属项目", "坐标X(m)"]
    # 坐标和高程是数值字段：真实负数按原值导出，不能加文字前缀。
    NUMERIC_FIELDS = ["坐标X(m)", "坐标Y(m)", "高程(m)"]
    STATUS_ORDER = ["待布设", "已布设", "已复测", "已废弃"]
    ACTION_RULES = {"确认测点": "已布设", "复测坐标": "已复测", "废弃测点": "已废弃"}
    NEGATIVE_ACTIONS = []

    def after_create(self, entry: dict[str, Any]) -> None:
        """新测点补报后，引用该编号的剖面会被标记为待重新交付。"""
        delivery_ledger.refresh_profiles_for_point(entry)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry, message = super().run_action(entry_id, action)
        if entry is not None and action in {"复测坐标", "废弃测点"}:
            delivery_ledger.refresh_profiles_for_point(entry)
        return entry, message