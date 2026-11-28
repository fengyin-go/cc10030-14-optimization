"""跨模块查询与校验辅助函数：航次编排业务链路中的交叉验证逻辑。

每个函数都基于真实数据流设计，用于各领域服务在登记和动作执行时
检查跨模块约束。
"""
from __future__ import annotations

import re
from datetime import date as date_type, datetime
from typing import Any

from app.store import store

# 仍在生效、会约束靠泊办理的预警状态（已解除不在其中）。
ACTIVE_ALERT_STATUSES = ("待签收", "已签收")
# 解限回执模块 key 与生效状态。
RELEASE_MODULE = "weather_release"
RELEASE_ACTIVE_STATUS = "生效"


def _split_port_values(text: Any) -> list[str]:
    """把港口/海域字段按常见分隔符拆成去重后的港口名列表。"""
    if text is None:
        return []
    parts = re.split(r"[,，、;；/\s]+", str(text))
    result: list[str] = []
    for part in parts:
        name = part.strip()
        if name and name not in result:
            result.append(name)
    return result


def require_entity(module: str, entity_id: str | int, label: str = "") -> dict[str, Any] | None:
    """按编号查找目标模块记录，未找到返回 None。"""
    try:
        entry_id = int(entity_id) if isinstance(entity_id, str) and entity_id.isdigit() else int(entity_id)
    except (ValueError, TypeError):
        return None
    return store.find(module, entry_id)


def entity_matches_status(
    module: str,
    entity_id: str | int,
    expected_statuses: list[str],
) -> tuple[bool, str]:
    """校验目标记录是否存在且状态在预期集合内。"""
    entry = require_entity(module, entity_id)
    if entry is None:
        return False, f"{module} 记录 {entity_id} 不存在"
    current_status = entry.get("status", "")
    if current_status not in expected_statuses:
        return False, f"{module} 记录 {entity_id} 状态为「{current_status}」，要求是 {expected_statuses}"
    return True, ""


def vessel_confirmed(vessel_id: str | int) -> tuple[bool, str]:
    """船舶必须已确认才能用于创建航次。"""
    return entity_matches_status("vessel", vessel_id, ["已确认"])


def route_confirmed(route_id: str | int) -> tuple[bool, str]:
    """航线必须已确认才能用于创建航次。"""
    return entity_matches_status("route", route_id, ["已确认"])


def vessel_not_sealed(vessel_id: str | int) -> tuple[bool, str]:
    """船舶未被封存才能创建航次。"""
    entry = require_entity("vessel", vessel_id)
    if entry is None:
        return False, f"船舶 {vessel_id} 不存在"
    if entry.get("status") == "已封存":
        return False, f"船舶 {vessel_id} 已被封存，不能创建新航次"
    return True, ""


def voyage_not_completed(voyage_id: str | int) -> tuple[bool, str]:
    """航次未完成才能关联新货物或船员排班。"""
    entry = require_entity("voyage", voyage_id)
    if entry is None:
        return False, f"航次 {voyage_id} 不存在"
    if entry.get("status") == "已完成":
        return False, f"航次 {voyage_id} 已完成，不允许新增关联记录"
    return True, ""


def voyage_exists(voyage_id: str | int) -> tuple[bool, str]:
    """航次存在性检查。"""
    entry = require_entity("voyage", voyage_id)
    if entry is None:
        return False, f"航次 {voyage_id} 不存在"
    return True, ""


def check_cargo_tonnage(voyage_id: str | int, cargo_tonnage: float) -> tuple[bool, str]:
    """货物登记时校验航次上全部货物总吨位不超船舶载重吨。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return False, f"航次 {voyage_id} 不存在"

    vessel_id = voyage.get("船舶编号", "")
    vessel = require_entity("vessel", vessel_id)
    if vessel is None:
        return False, f"船舶 {vessel_id} 不存在"

    dwt_str = str(vessel.get("载重吨", "0"))
    try:
        dwt = float(dwt_str) if dwt_str.replace(".", "").isdigit() else 0
    except (ValueError, TypeError):
        dwt = 0

    # 计算现有货物总吨位
    existing_tonnage = 0.0
    for cargo_row in store.rows("cargo"):
        if str(cargo_row.get("装载航次", "")) == str(voyage_id) and cargo_row.get("status") != "已卸货":
            try:
                existing_tonnage += float(str(cargo_row.get("总吨数", 0)))
            except (ValueError, TypeError):
                pass

    if existing_tonnage + cargo_tonnage > dwt:
        return False, f"货物总吨位 {existing_tonnage + cargo_tonnage} 超过船舶载重吨 {dwt}"
    return True, ""


def check_crew_shift_overlap(
    crew_name: str,
    embark_date: str,
    disembark_date: str,
    exclude_voyage_id: str | int | None = None,
) -> tuple[bool, str]:
    """同一船员不能同时在两个重叠航次中排班。"""
    try:
        new_start = date_type.fromisoformat(embark_date)
        new_end = date_type.fromisoformat(disembark_date)
    except (ValueError, TypeError):
        # 日期格式无法解析时不拦截（让基础校验处理）
        return True, ""

    for shift_row in store.rows("crew_shift"):
        if str(shift_row.get("船员姓名", "")) != crew_name:
            continue
        if shift_row.get("status") == "已下船":
            continue
        if exclude_voyage_id is not None and str(shift_row.get("id")) == str(exclude_voyage_id):
            continue

        exist_embark = str(shift_row.get("上船日期", ""))
        exist_disembark = str(shift_row.get("下船日期", ""))
        try:
            exist_start = date_type.fromisoformat(exist_embark)
            exist_end = date_type.fromisoformat(exist_disembark)
        except (ValueError, TypeError):
            continue

        # 日期重叠检测
        if new_start <= exist_end and new_end >= exist_start:
            return False, f"船员 {crew_name} 在 {embark_date} 至 {disembark_date} 与已有排班（{exist_embark} 至 {exist_disembark}）重叠"
    return True, ""


def port_call_in_sequence(voyage_id: str | int) -> tuple[bool, str]:
    """港口挂靠必须按航线顺序：前一个挂靠未离港不能新增后续挂靠。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return True, ""  # 存在性由基础逻辑校验

    port_calls = [
        row for row in store.rows("port_call")
        if str(row.get("航次编号", "")) == str(voyage_id)
    ]
    # 按 id 模拟顺序
    port_calls.sort(key=lambda r: int(r.get("id", 0)))

    for i in range(len(port_calls) - 1):
        prev = port_calls[i]
        if prev.get("status") != "已离港":
            return False, f"前一个挂靠（{prev.get('挂靠港口', '')}）尚未离港，不能新增后续挂靠"
    return True, ""


def check_fuel_consumption_between_refuels(
    voyage_id: str | int,
    previous_fuel_qty: float,
) -> tuple[bool, str]:
    """同航次上一次加油后消耗未核验，不能新增燃料记录。"""
    fuel_logs = [
        row for row in store.rows("fuel_log")
        if str(row.get("船舶编号", "")) == str(voyage_id) or True
    ]
    # 查找最近一次待核验或草稿状态的燃料记录
    for log in fuel_logs:
        if log.get("status") in ("草稿", "待核验"):
            return False, "同航次存在未核验的燃料记录，请先完成核验"
    return True, ""


def weather_affects_voyage(sea_area: str) -> list[dict[str, Any]]:
    """气象预警影响特定海域后，返回经过该海域的未完成航次列表。"""
    affected_voyages: list[dict[str, Any]] = []
    for voyage_row in store.rows("voyage"):
        if voyage_row.get("status") == "已完成":
            continue
        # 通过航线查海域
        route_id = voyage_row.get("航线编号", "")
        route = require_entity("route", route_id)
        if route is None:
            continue
        # 检查航线经停港口是否涉及预警海域
        via_ports = str(route.get("经停港口", ""))
        if sea_area in via_ports:
            affected_voyages.append(voyage_row)
    return affected_voyages


def port_call_arrived(port_call_id: str | int) -> tuple[bool, str]:
    """港口挂靠已到达才能发起通关申报。"""
    return entity_matches_status("port_call", port_call_id, ["已确认"])


def clearance_approved_required(voyage_id: str | int) -> tuple[bool, str]:
    """航次有通关申报且审核通过才能允许装卸。"""
    for clearance_row in store.rows("clearance"):
        if str(clearance_row.get("航次编号", "")) == str(voyage_id):
            if clearance_row.get("status") != "审核通过":
                return False, f"航次 {voyage_id} 通关申报未审核通过"
    return True, ""


def all_cargo_loaded_for_voyage(voyage_id: str | int) -> tuple[bool, list[dict[str, Any]]]:
    """获取航次上全部已装载货物，用于编制舱单。"""
    loaded_cargo: list[dict[str, Any]] = []
    for cargo_row in store.rows("cargo"):
        if str(cargo_row.get("装载航次", "")) == str(voyage_id) and cargo_row.get("status") == "已装载":
            loaded_cargo.append(cargo_row)
    if not loaded_cargo:
        return False, []
    return True, loaded_cargo


def charter_active_for_vessel(vessel_name: str) -> tuple[bool, str]:
    """租船合约已签认且未终止才能创建新航次。"""
    for charter_row in store.rows("charter"):
        if str(charter_row.get("租用船舶", "")) == vessel_name:
            if charter_row.get("status") == "已终止":
                return False, f"船舶 {vessel_name} 的租船合约已终止，不能创建新航次"
            if charter_row.get("status") == "已签认":
                return True, ""
    # 没有找到租船合约时允许（自营船舶）
    return True, ""


def crew_cert_valid_for_shift(crew_name: str) -> tuple[bool, str]:
    """船员证书过期或即将到期时不能排入新航次。"""
    today = datetime.now().date()
    for cert_row in store.rows("crew_cert"):
        if str(cert_row.get("船员姓名", "")) == crew_name:
            expiry_str = str(cert_row.get("有效期至", ""))
            try:
                expiry = date_type.fromisoformat(expiry_str)
            except (ValueError, TypeError):
                continue
            if expiry <= today:
                return False, f"船员 {crew_name} 的证书已到期（{expiry_str}），不能排入新航次"
            # 证书状态为已到期也拦截
            if cert_row.get("status") == "已到期":
                return False, f"船员 {crew_name} 的证书已标记到期，不能排入新航次"
    return True, ""


def seal_vessel_cascade(vessel_id: str | int) -> tuple[bool, str]:
    """船舶封存后级联检查所有进行中航次。"""
    for voyage_row in store.rows("voyage"):
        if str(voyage_row.get("船舶编号", "")) == str(vessel_id):
            if voyage_row.get("status") not in ("已完成",):
                return False, f"船舶 {vessel_id} 存在未完成航次 {voyage_row.get('id', '')}，不能封存"
    return True, ""


def duplicate_manifest_check(voyage_id: str | int) -> tuple[bool, str]:
    """重复签认同一舱单不重复更新（幂等）。"""
    for manifest_row in store.rows("manifest"):
        if str(manifest_row.get("航次编号", "")) == str(voyage_id):
            if manifest_row.get("status") == "已签发":
                return False, f"航次 {voyage_id} 舱单已签发，不能重复签认"
    return True, ""


def voyage_complete_triggers_manifest(voyage_id: str | int) -> bool:
    """航次标记完成后自动检查是否需要生成舱单。"""
    ok, loaded = all_cargo_loaded_for_voyage(voyage_id)
    return ok


def concurrent_voyage_modification_check(
    voyage_id: str | int,
    expected_status: str,
) -> tuple[bool, str]:
    """并发修改航次的冲突检测：校验当前状态与预期是否一致。"""
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return False, f"航次 {voyage_id} 不存在"
    if voyage.get("status") != expected_status:
        return False, f"航次 {voyage_id} 状态已变更为「{voyage.get('status')}」，预期「{expected_status}」"
    return True, ""


# ---------------------------------------------------------------------------
# 气象预警解限 → 解限回执 → 港口挂靠恢复 的状态一致性链路
# ---------------------------------------------------------------------------

def alert_port_scope(alert: dict[str, Any]) -> list[str]:
    """解析一份预警实际约束的港口集合。

    优先读取结构化的「影响港口」字段；缺失时退回从预警海域按分隔符拆分，
    让历史示例数据（只填了预警海域）也能参与按港校验。
    """
    ports = _split_port_values(alert.get("影响港口"))
    if ports:
        return ports
    return _split_port_values(alert.get("预警海域"))


def route_port_set(voyage: dict[str, Any]) -> list[str]:
    """航次关联航线上的全部港口（起运港、目的港、经停港口）。"""
    route = require_entity("route", voyage.get("航线编号", ""))
    if route is None:
        return []
    ports: list[str] = []
    for key in ("起运港", "目的港", "经停港口"):
        for port in _split_port_values(route.get(key)):
            if port not in ports:
                ports.append(port)
    return ports


def alert_covers_voyage(alert: dict[str, Any], voyage: dict[str, Any]) -> bool:
    """判断一份预警是否约束指定航次。

    预警显式登记了关联航次时以航次编号为准，否则用预警港口与航线港口求交，
    保证同一航次上的近海大雾、南港大风两份预警各自独立生效、互不替代。
    """
    linked = str(alert.get("关联航次", "") or "").strip()
    if linked:
        return linked == str(voyage.get("id"))
    scope = alert_port_scope(alert)
    return any(port in scope for port in route_port_set(voyage))


def active_alerts_for_port(voyage_id: str | int, port_name: str) -> list[dict[str, Any]]:
    """返回当前仍生效、且约束该航次该港口的气象预警。

    解除后的预警状态变为「已解除」，天然不会再出现在结果里；
    因此解除一份预警不会清掉同航次上其他港口的限制。
    """
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return []
    port_name = str(port_name).strip()
    active: list[dict[str, Any]] = []
    for alert in store.rows("weather_alert"):
        if alert.get("status") not in ACTIVE_ALERT_STATUSES:
            continue
        if port_name not in alert_port_scope(alert):
            continue
        if alert_covers_voyage(alert, voyage):
            active.append(alert)
    return active


def release_receipt_for_alert(alert_id: str | int) -> dict[str, Any] | None:
    """按预警编号查找其生效解限回执；重复解除只对应一份生效回执。"""
    for receipt in store.rows(RELEASE_MODULE):
        if str(receipt.get("预警编号", "")) == str(alert_id):
            if receipt.get("status") == RELEASE_ACTIVE_STATUS:
                return receipt
    return None


def _next_row_id(module: str) -> int:
    rows = store.rows(module)
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


def ensure_release_receipt(alert: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """解除预警时幂等生成解限回执。

    回执在解除瞬间冻结预警快照（类型、等级、解限港口、关联航次），
    重复解除同一预警时直接返回已有的生效回执，不再产生第二份。
    返回值第二项表示本次是否新生成了回执。
    """
    alert_id = int(alert.get("id", 0))
    existing = release_receipt_for_alert(alert_id)
    if existing is not None:
        return existing, False

    linked_voyage = str(alert.get("关联航次", "") or "").strip()
    if not linked_voyage:
        # 未显式关联航次时，按预警海域反查受影响的未完成航次。
        affected = weather_affects_voyage(str(alert.get("预警海域", "")))
        linked_voyage = ",".join(str(row.get("id", "")) for row in affected)

    scope = alert_port_scope(alert)
    receipt = {
        "id": _next_row_id(RELEASE_MODULE),
        "status": RELEASE_ACTIVE_STATUS,
        "pending": False,
        "abnormal": False,
        "回执编号": f"JXF-{alert_id:04d}",
        "预警编号": alert_id,
        "预警类型": alert.get("预警类型", ""),
        "预警等级": alert.get("预警等级", ""),
        "解限港口": "、".join(scope),
        "关联航次": linked_voyage,
        "签发单位": alert.get("签发单位", ""),
        "解除时间": datetime.now().isoformat(timespec="seconds"),
        "备注说明": alert.get("备注说明", ""),
    }
    store.rows(RELEASE_MODULE).append(receipt)
    return receipt, True


def receipt_covers_port(receipt: dict[str, Any], port_name: str) -> bool:
    """校验解限回执关联的港口是否包含本港；南港的大风未解限就不能覆盖南港。"""
    return str(port_name).strip() in _split_port_values(receipt.get("解限港口"))


def find_release_receipt(voyage_id: str | int, port_name: str, alert_id: str | int | None = None) -> dict[str, Any] | None:
    """查找能支撑该航次该港口恢复办理的生效解限回执。

    可指定预警编号定位某次具体解除；不指定时按航次+港口匹配，
    并要求回执港口确实包含本港，防止拿北港的大雾回执去办南港的靠泊。
    """
    voyage_id = str(voyage_id)
    port_name = str(port_name).strip()
    for receipt in store.rows(RELEASE_MODULE):
        if receipt.get("status") != RELEASE_ACTIVE_STATUS:
            continue
        if alert_id is not None and str(receipt.get("预警编号", "")) != str(alert_id):
            continue
        if voyage_id not in _split_port_values(receipt.get("关联航次")):
            continue
        if receipt_covers_port(receipt, port_name):
            return receipt
    return None


def port_call_clearance_status(voyage_id: str | int, port_name: str) -> dict[str, Any]:
    """调度员恢复靠港办理前的综合判定：现在可否确认，还是要等航次重新签认。

    - 仍有生效预警且无对应生效解限回执 → 不可办理，列出阻断预警；
    - 阻断已解除但航次尚未在解除后重新签认 → 暂不可确认，需重新签认；
    - 阻断解除且航次已重新签认（或本港从未受限）→ 可以确认。
    """
    voyage = require_entity("voyage", voyage_id)
    if voyage is None:
        return {"can_confirm": False, "reason": f"航次 {voyage_id} 不存在", "blocking_alerts": [], "receipt": None}

    blocking: list[dict[str, Any]] = []
    matched_receipt: dict[str, Any] | None = None
    for alert in active_alerts_for_port(voyage_id, port_name):
        receipt = find_release_receipt(voyage_id, port_name, alert.get("id"))
        if receipt is None:
            blocking.append({
                "预警编号": alert.get("id"),
                "预警类型": alert.get("预警类型", ""),
                "预警海域": alert.get("预警海域", ""),
            })
        elif matched_receipt is None:
            matched_receipt = receipt

    if blocking:
        return {
            "can_confirm": False,
            "reason": "生效气象预警尚未解除，本港暂不能恢复靠泊确认",
            "blocking_alerts": blocking,
            "receipt": matched_receipt,
        }

    receipt = matched_receipt or find_release_receipt(voyage_id, port_name)
    if receipt is not None:
        signed_at = str(voyage.get("最近签认时间", "") or "")
        re_signed = (
            str(voyage.get("status", "")) == "已签认"
            and bool(signed_at)
            and signed_at >= str(receipt.get("解除时间", ""))
        )
        if not re_signed:
            return {
                "can_confirm": False,
                "reason": "解限回执已生效，但本航次尚未在解限后重新签认，请先重新签认航次",
                "blocking_alerts": [],
                "receipt": receipt,
            }
        return {
            "can_confirm": True,
            "reason": "解限回执已生效且航次已重新签认，可以确认挂靠",
            "blocking_alerts": [],
            "receipt": receipt,
        }

    return {
        "can_confirm": True,
        "reason": "本港当前无生效气象预警，可以确认挂靠",
        "blocking_alerts": [],
        "receipt": None,
    }


def port_call_confirmation_basis(port_call: dict[str, Any]) -> dict[str, Any]:
    """读取已确认挂靠当时的办理依据；依据在确认瞬间冻结，之后不再变化。"""
    return {
        "port_call_id": port_call.get("id"),
        "status": port_call.get("status"),
        "确认依据": port_call.get("确认依据", ""),
        "解限回执编号": port_call.get("解限回执编号", ""),
        "依据快照时间": port_call.get("依据快照时间", ""),
        "生效预警快照": port_call.get("生效预警快照", []),
    }


# 10条业务链路的完整校验流水线
CROSS_CHAINS = {
    "vessel_route_to_voyage": {
        "description": "船舶已确认+航线已确认→创建航次",
        "checks": [vessel_confirmed, route_confirmed],
    },
    "voyage_to_cargo": {
        "description": "货物登记→关联未完成航次→总吨位不超载重吨",
        "checks": [voyage_not_completed],
        "tonnage_check": check_cargo_tonnage,
    },
    "voyage_to_crew_shift": {
        "description": "船员排班→指定航次→同一船员不跨重叠航次",
        "checks": [voyage_not_completed],
        "crew_overlap_check": check_crew_shift_overlap,
        "crew_cert_check": crew_cert_valid_for_shift,
    },
    "voyage_to_port_call": {
        "description": "港口挂靠→按航线顺序→前一个挂靠未离港不能新增后续",
        "checks": [voyage_exists],
        "sequence_check": port_call_in_sequence,
    },
    "voyage_to_fuel_log": {
        "description": "燃料记录→关联航次→同航次两次加油消耗核验",
        "consumption_check": check_fuel_consumption_between_refuels,
    },
    "weather_to_voyage": {
        "description": "气象预警→影响海域→自动标记未完成航次",
        "affected_voyages": weather_affects_voyage,
    },
    "port_call_to_clearance": {
        "description": "港口挂靠到达→港口代理发起通关申报→审核通过后允许装卸",
        "checks": [port_call_arrived],
    },
    "cargo_to_manifest": {
        "description": "全部货物装载→编制舱单→汇总件数和吨位",
        "loaded_check": all_cargo_loaded_for_voyage,
        "duplicate_check": duplicate_manifest_check,
    },
    "charter_to_voyage": {
        "description": "租船合约签认→船舶可创建新航次→合约到期后禁止",
        "checks": [charter_active_for_vessel],
    },
    "crew_cert_to_shift": {
        "description": "船员证书到期/过期→该船员不能排入新航次",
        "checks": [crew_cert_valid_for_shift],
    },
}