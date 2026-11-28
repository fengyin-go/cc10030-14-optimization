"""港口挂靠领域服务：跨模块业务链路（航次→挂靠、挂靠→通关、预警解限→恢复办理）校验。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.services.cross_module import (
    active_alerts_for_port,
    find_release_receipt,
    port_call_clearance_status,
    port_call_confirmation_basis,
    port_call_in_sequence,
    voyage_exists,
)
from app.store import store


class PortCallService(BaseModuleService):
    MODULE = "port_call"
    ENTITY = "挂靠记录"
    OPERATION_TERM = "确认挂靠"
    LIST_FIELDS = [
        "航次编号", "挂靠港口", "预计到港", "实际到港", "离港时间",
        "停留原因", "代理人员", "解限回执编号", "确认依据", "备注说明",
    ]
    REQUIRED_FIELDS = ["航次编号", "挂靠港口", "预计到港"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已离港"]
    ACTION_RULES = {"确认挂靠": "已确认", "延长停留": "待确认", "申报离港": "已离港"}
    NEGATIVE_ACTIONS = []

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]] | tuple[dict[str, Any] | None, str]:
        # 跨模块校验必须在创建条目之前执行，避免自身条目影响顺序判断

        # 跨模块校验：航次必须存在
        voyage_id = values.get("航次编号", "")
        if voyage_id:
            ok, msg = voyage_exists(voyage_id)
            if not ok:
                return None, f"挂靠登记失败：{msg}"

        # 跨模块校验：前一个挂靠必须已离港
        if voyage_id:
            ok, msg = port_call_in_sequence(voyage_id)
            if not ok:
                return None, f"挂靠登记失败：{msg}"

        # 幂等重提：同一航次同一港口已有未完结的挂靠申请时直接复用，
        # 预警解除后重提先前的北港申请不会再产生第二条记录。
        port_name = str(values.get("挂靠港口", "") or "").strip()
        if voyage_id and port_name:
            for existing in store.rows(self.MODULE):
                if (
                    str(existing.get("航次编号", "")) == str(voyage_id)
                    and str(existing.get("挂靠港口", "")).strip() == port_name
                    and existing.get("status") in ("草稿", "待确认")
                ):
                    return existing, f"挂靠申请已存在（编号{existing['id']}），恢复原申请继续办理，未重复登记"

        # 基础必填校验和创建
        entry, missing = super().create_entry(values)
        if entry is None:
            return None, missing
        return entry, []

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        if action == "确认挂靠":
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"

            # 按解限回执关联的港口逐港校验：南港大风仍生效时南港不得恢复确认，
            # 解除北港大雾不会连带放开南港。
            voyage_id = entry.get("航次编号", "")
            port_name = str(entry.get("挂靠港口", "")).strip()
            clearance = port_call_clearance_status(voyage_id, port_name)
            if not clearance.get("can_confirm"):
                return None, f"挂靠确认失败：{clearance.get('reason', '本港暂不具备确认条件')}"

            result, msg = super().run_action(entry_id, action)
            if result is None:
                return result, msg

            # 确认瞬间冻结办理依据：之后预警再变化也不影响已确认挂靠可追溯。
            receipt = clearance.get("receipt")
            active_snapshot = [
                {
                    "预警编号": alert.get("id"),
                    "预警类型": alert.get("预警类型", ""),
                    "预警海域": alert.get("预警海域", ""),
                    "解限回执编号": (find_release_receipt(voyage_id, port_name, alert.get("id")) or {}).get("回执编号", ""),
                }
                for alert in active_alerts_for_port(voyage_id, port_name)
            ]
            if receipt is not None:
                basis = f"凭解限回执{receipt.get('回执编号', '')}恢复办理（{receipt.get('预警类型', '')}已解除）"
                result["解限回执编号"] = receipt.get("回执编号", "")
            else:
                basis = "本港无生效气象预警，按常规流程确认挂靠"
                result["解限回执编号"] = ""
            result["确认依据"] = basis
            result["依据快照时间"] = datetime.now().isoformat(timespec="seconds")
            result["生效预警快照"] = active_snapshot
            return result, f"挂靠已确认，依据：{basis}"

        return super().run_action(entry_id, action)

    def clearance_status(self, entry_id: int) -> dict[str, Any] | None:
        """供调度员查询：这条挂靠现在可以确认，还是要等航次重新签认。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        status = port_call_clearance_status(entry.get("航次编号", ""), str(entry.get("挂靠港口", "")).strip())
        receipt = status.get("receipt")
        return {
            "port_call_id": entry_id,
            "挂靠港口": entry.get("挂靠港口", ""),
            "当前状态": entry.get("status", ""),
            "can_confirm": status.get("can_confirm", False),
            "reason": status.get("reason", ""),
            "blocking_alerts": status.get("blocking_alerts", []),
            "解限回执编号": receipt.get("回执编号", "") if receipt else "",
        }

    def confirmation_basis(self, entry_id: int) -> dict[str, Any] | None:
        """已确认挂靠回查当时依据（含解限回执编号与生效预警快照）。"""
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None
        return port_call_confirmation_basis(entry)
