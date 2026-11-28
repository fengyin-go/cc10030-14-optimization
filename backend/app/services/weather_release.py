"""解限回执领域服务：只读承载气象预警解除后冻结的生效回执。

回执由气象预警解除动作在 app.services.cross_module.ensure_release_receipt
中统一生成，本服务不开放登记，避免绕过预警直接制造解限凭证；
重复解除同一预警也只会有一份生效回执。
"""
from __future__ import annotations

from app.services.base import BaseModuleService


class WeatherReleaseService(BaseModuleService):
    MODULE = "weather_release"
    ENTITY = "解限回执"
    OPERATION_TERM = "查验收据"
    LIST_FIELDS = [
        "回执编号", "预警编号", "预警类型", "预警等级", "解限港口",
        "关联航次", "签发单位", "解除时间", "备注说明",
    ]
    REQUIRED_FIELDS: list[str] = []
    STATUS_ORDER = ["生效", "已作废"]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def create_entry(self, values):  # type: ignore[override]
        return None, "解限回执只能由气象预警解除动作生成，不支持手工登记"
