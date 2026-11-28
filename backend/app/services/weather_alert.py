"""气象预警领域服务：跨模块业务链路（预警→海域→航次→解限回执）校验。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import (
    ensure_release_receipt,
    release_receipt_for_alert,
    weather_affects_voyage,
)
from app.store import store


class WeatherAlertService(BaseModuleService):
    MODULE = "weather_alert"
    ENTITY = "预警通知"
    OPERATION_TERM = "签收预警"
    LIST_FIELDS = [
        "预警海域", "预警类型", "预警等级", "影响港口", "关联航次",
        "生效时间", "预计持续", "影响航线", "签发单位", "备注说明",
    ]
    REQUIRED_FIELDS = ["预警海域", "预警类型", "预警等级"]
    STATUS_ORDER = ["草稿", "待签收", "已签收", "已解除"]
    ACTION_RULES = {"签收预警": "已签收", "调整航次": "已签收", "解除预警": "已解除"}
    NEGATIVE_ACTIONS = []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 解除幂等：重复解除同一预警只保留一份生效解限回执，
        # 已经处于「已解除」的预警不再重复流转、不再生成新回执。
        if action == "解除预警":
            alert = store.find(self.MODULE, entry_id)
            if alert is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            existing_receipt = release_receipt_for_alert(entry_id)
            if alert.get("status") == "已解除" and existing_receipt is not None:
                return alert, (
                    f"预警已解除，解限回执{existing_receipt.get('回执编号', '')}仍为唯一生效回执，"
                    "无需重复解除"
                )

        result, msg = super().run_action(entry_id, action)

        # 签收预警时自动标记受影响航次
        if result is not None and action == "签收预警":
            alert = store.find(self.MODULE, entry_id)
            if alert:
                sea_area = alert.get("预警海域", "")
                affected = weather_affects_voyage(sea_area)
                if affected:
                    voyage_ids = [str(v.get("id", "")) for v in affected]
                    msg = f"预警已签收，影响航次：{', '.join(voyage_ids)}"

        # 解除预警时生成（或复用）按港口关联的解限回执
        if result is not None and action == "解除预警":
            alert = store.find(self.MODULE, entry_id)
            if alert is not None:
                receipt, created = ensure_release_receipt(alert)
                if created:
                    msg = (
                        f"预警已解除，生成解限回执{receipt['回执编号']}，"
                        f"解限港口：{receipt['解限港口'] or '未登记'}"
                    )
                else:
                    msg = f"解限回执{receipt['回执编号']}已生效，本次解除未重复生成回执"
        return result, msg
