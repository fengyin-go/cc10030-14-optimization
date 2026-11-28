"""预警解限与靠泊恢复的状态一致性集成测试。

复现业务叙事：同一航次同时收到近海大雾（北港）和南港大风（南港）两份预警，
大雾提前解除后只能恢复北港办理；南港大风生效期间南港不得确认；
重复解除只产生一份生效解限；已确认挂靠长期保留当时依据。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.services.cross_module import (
    active_alerts_for_port,
    find_release_receipt,
    release_receipt_for_alert,
)
from app.services.port_call import PortCallService
from app.services.route import RouteService
from app.services.vessel import VesselService
from app.services.voyage import VoyageService
from app.services.weather_alert import WeatherAlertService
from app.store import store


client = TestClient(app)


def _prepare_voyage(name: str) -> tuple[int, int, int]:
    """建船舶、经停北港/南港的航线和航次，并完成首轮签认。"""
    vessel_svc = VesselService()
    vessel, _ = vessel_svc.create_entry({
        "船名": name, "总吨位": "30000", "载重吨": "50000",
    })
    assert vessel is not None
    vessel_svc.run_action(vessel["id"], "确认档案")

    route_svc = RouteService()
    route, _ = route_svc.create_entry({
        "起运港": "上海港",
        "目的港": "南港",
        "经停港口": "北港、南港",
    })
    assert route is not None
    route_svc.run_action(route["id"], "确认航线")

    voyage_svc = VoyageService()
    voyage, _ = voyage_svc.create_entry({
        "船舶编号": vessel["id"],
        "航线编号": route["id"],
        "计划离港": "2026-12-03",
    })
    assert voyage is not None
    voyage_svc.run_action(voyage["id"], "签认航次")
    return vessel["id"], route["id"], voyage["id"]


def _make_alert(svc: WeatherAlertService, voyage_id: int, sea_area: str, alert_type: str, ports: str) -> int:
    alert, _ = svc.create_entry({
        "预警海域": sea_area,
        "预警类型": alert_type,
        "预警等级": "黄色",
        "影响港口": ports,
        "关联航次": voyage_id,
        "签发单位": "海事局",
    })
    assert alert is not None
    svc.run_action(alert["id"], "签收预警")
    return alert["id"]


class TestAlertReleaseAndPortRecovery:
    def test_full_scenario_state_consistency(self):
        vessel_id, _route_id, voyage_id = _prepare_voyage("解限一致性测试船")
        alert_svc = WeatherAlertService()
        port_svc = PortCallService()
        voyage_svc = VoyageService()

        # 同一航次同时收到两份预警：近海大雾压北港，南港大风压南港。
        fog_id = _make_alert(alert_svc, voyage_id, "近海", "近海大雾", "北港")
        gale_id = _make_alert(alert_svc, voyage_id, "南港", "南港大风", "南港")

        # 两份预警各自独立生效，按港口互不替代。
        assert {a["id"] for a in active_alerts_for_port(voyage_id, "北港")} == {fog_id}
        assert {a["id"] for a in active_alerts_for_port(voyage_id, "南港")} == {gale_id}

        # 大雾未解除时，延误的北港靠泊请求可以登记但不能确认。
        beigang, msg = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "北港", "预计到港": "2026-12-04",
        })
        assert beigang is not None, msg
        result, msg = port_svc.run_action(beigang["id"], "确认挂靠")
        assert result is None and "预警" in msg

        # 近海大雾提前解除，生成一份北港解限回执；南港大风仍生效。
        # 解限前航次因延误已被推迟回待签认，首轮签认不能作为恢复依据。
        voyage_svc.run_action(voyage_id, "推迟离港")
        result, msg = alert_svc.run_action(fog_id, "解除预警")
        assert result is not None
        fog_receipt = release_receipt_for_alert(fog_id)
        assert fog_receipt is not None
        assert "北港" in fog_receipt["解限港口"]
        assert {a["id"] for a in active_alerts_for_port(voyage_id, "南港")} == {gale_id}, (
            "解除一份预警不能清掉同航次上其他港口的限制"
        )

        # 重提先前的北港申请：幂等复用原记录，不产生第二条挂靠。
        before = len([r for r in store.rows("port_call") if r.get("航次编号") == voyage_id])
        again, msg = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "北港", "预计到港": "2026-12-04",
        })
        after = len([r for r in store.rows("port_call") if r.get("航次编号") == voyage_id])
        assert again["id"] == beigang["id"] and before == after
        assert "未重复登记" in msg

        # 回执已生效但航次尚未在解限后重新签认：北港仍不能确认。
        clearance = port_svc.clearance_status(beigang["id"])
        assert clearance["can_confirm"] is False and "重新签认" in clearance["reason"]

        # 航程重新签认后，北港可以确认，依据冻结为大雾解限回执。
        voyage_svc.run_action(voyage_id, "推迟离港")
        voyage_svc.run_action(voyage_id, "签认航次")
        result, msg = port_svc.run_action(beigang["id"], "确认挂靠")
        assert result is not None, msg
        assert result["解限回执编号"] == fog_receipt["回执编号"]
        assert fog_receipt["回执编号"] in result["确认依据"]

        # 北港离港后才能登记南港挂靠（顺序约束保持不变）。
        port_svc.run_action(beigang["id"], "申报离港")
        nangang, msg = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "南港", "预计到港": "2026-12-06",
        })
        assert nangang is not None, msg

        # 南港大风仍生效：北港的大雾回执不覆盖南港，南港不得恢复确认。
        assert find_release_receipt(voyage_id, "南港") is None
        result, msg = port_svc.run_action(nangang["id"], "确认挂靠")
        assert result is None and "预警" in msg
        clearance = port_svc.clearance_status(nangang["id"])
        assert clearance["can_confirm"] is False
        assert clearance["blocking_alerts"][0]["预警编号"] == gale_id

        # 南港重提同样幂等。
        again, _ = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "南港", "预计到港": "2026-12-06",
        })
        assert again["id"] == nangang["id"]

        # 解除南港大风并重新签认后，南港凭自己的回执恢复确认。
        voyage_svc.run_action(voyage_id, "推迟离港")
        alert_svc.run_action(gale_id, "解除预警")
        gale_receipt = release_receipt_for_alert(gale_id)
        assert gale_receipt is not None and gale_receipt["id"] != fog_receipt["id"]
        result, msg = port_svc.run_action(nangang["id"], "确认挂靠")
        assert result is None and "重新签认" in msg
        voyage_svc.run_action(voyage_id, "签认航次")
        result, msg = port_svc.run_action(nangang["id"], "确认挂靠")
        assert result is not None, msg
        assert result["解限回执编号"] == gale_receipt["回执编号"]

    def test_duplicate_release_keeps_single_effective_receipt(self):
        _, _, voyage_id = _prepare_voyage("重复解限测试船")
        alert_svc = WeatherAlertService()
        alert_id = _make_alert(alert_svc, voyage_id, "近海", "近海大雾", "北港")

        alert_svc.run_action(alert_id, "解除预警")
        first = release_receipt_for_alert(alert_id)
        assert first is not None

        # 再次解除同一预警：状态保持已解除，回执仍只有一份生效。
        result, msg = alert_svc.run_action(alert_id, "解除预警")
        assert result is not None and "无需重复解除" in msg
        receipts = [
            r for r in store.rows("weather_release")
            if r.get("预警编号") == alert_id and r.get("status") == "生效"
        ]
        assert len(receipts) == 1 and receipts[0]["id"] == first["id"]

    def test_confirmed_port_call_keeps_frozen_basis(self):
        _, _, voyage_id = _prepare_voyage("依据留痕测试船")
        alert_svc = WeatherAlertService()
        port_svc = PortCallService()
        voyage_svc = VoyageService()

        alert_id = _make_alert(alert_svc, voyage_id, "近海", "近海大雾", "北港")
        call, _ = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "北港", "预计到港": "2026-12-05",
        })
        alert_svc.run_action(alert_id, "解除预警")
        receipt = release_receipt_for_alert(alert_id)
        voyage_svc.run_action(voyage_id, "推迟离港")
        voyage_svc.run_action(voyage_id, "签认航次")
        port_svc.run_action(call["id"], "确认挂靠")

        # 已确认挂靠随时能回查当时依据，且依据是确认瞬间的冻结快照。
        basis = port_svc.confirmation_basis(call["id"])
        assert basis["status"] == "已确认"
        assert basis["解限回执编号"] == receipt["回执编号"]
        assert basis["依据快照时间"]
        assert basis["确认依据"]

        # 即便回执后来被作废，历史依据仍保留原回执编号。
        receipt["status"] = "已作废"
        basis_after = port_svc.confirmation_basis(call["id"])
        assert basis_after["解限回执编号"] == receipt["回执编号"]
        receipt["status"] = "生效"

    def test_clearance_and_basis_http_endpoints(self):
        _, _, voyage_id = _prepare_voyage("接口联调测试船")
        alert_svc = WeatherAlertService()
        port_svc = PortCallService()
        alert_id = _make_alert(alert_svc, voyage_id, "南港", "南港大风", "南港")
        call, _ = port_svc.create_entry({
            "航次编号": voyage_id, "挂靠港口": "南港", "预计到港": "2026-12-07",
        })

        resp = client.get(f"/api/port_call/{call['id']}/clearance")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["can_confirm"] is False
        assert payload["blocking_alerts"][0]["预警编号"] == alert_id

        # 解限回执可通过统一资源接口按模块查询。
        alert_svc.run_action(alert_id, "解除预警")
        resp = client.get("/api/weather_release")
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert any(item["预警编号"] == alert_id and item["status"] == "生效" for item in items)

        # 未确认挂靠没有历史依据，接口仍返回结构化空依据而非报错。
        resp = client.get(f"/api/port_call/{call['id']}/basis")
        assert resp.status_code == 200
        assert resp.json()["port_call_id"] == call["id"]

    def test_manual_release_receipt_creation_rejected(self):
        resp = client.post("/api/weather_release", json={"values": {"回执编号": "FORGED"}})
        assert resp.status_code == 200
        assert resp.json()["ok"] is False
