"""Unit & API integration tests for butler_web_bridge."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from french_door_butler.audit_store import AuditStore
from french_door_butler.butler_web_bridge import (
    BridgeState,
    create_app,
    load_static_map_payload,
    occupancy_grid_values_to_png_base64,
)
from french_door_butler.location_manager import LocationManager

PACKAGE_ROOT = Path(__file__).resolve().parent.parent
PARAMS_YAML = PACKAGE_ROOT / "config" / "butler_params.yaml"
MAP_YAML = PACKAGE_ROOT / "maps" / "cafe_map.yaml"


class _MockPublisher:
    """In-memory stand-in for ButlerWebBridgeROSNode."""

    def __init__(self, connected: bool = True) -> None:
        self.connected = connected
        self.published: list[tuple[str, str]] = []

    def is_connected(self) -> bool:
        return self.connected

    def publish_command(self, channel: str, payload_json: str) -> None:
        if not self.connected:
            raise RuntimeError("ROS 2 bridge node is disconnected")
        self.published.append((channel, payload_json))


def _build_client(
    *, connected: bool = True
) -> tuple[TestClient, BridgeState, _MockPublisher]:
    lm = LocationManager.from_yaml(PARAMS_YAML)
    map_payload = load_static_map_payload(MAP_YAML)
    state = BridgeState(location_manager=lm, static_map_payload=map_payload)
    state.set_ros_connected(connected)
    pub = _MockPublisher(connected=connected)
    app = create_app(state, pub)
    return TestClient(app), state, pub


class TestWebBridgeAPIAndMap:
    """Tests REST endpoints, command validation, 503 handling, and PGM map projection."""

    def test_map_endpoint_serves_valid_png_and_metadata(self) -> None:
        client, _, _ = _build_client()
        res = client.get("/api/map")
        assert res.status_code == 200
        body = res.json()
        assert body["width"] == 220
        assert body["height"] == 200
        assert body["resolution"] == pytest.approx(0.05)
        assert body["origin"] == pytest.approx([-2.5, -5.0, 0.0])
        assert body["source"] == "static_file"

        png_bytes = base64.b64decode(body["image_base64"])
        with Image.open(io.BytesIO(png_bytes)) as img:
            assert img.size == (220, 200)

    def test_occupancy_grid_flips_bottom_origin_to_top_down_png(self) -> None:
        # 2x2 grid: row 0 (bottom) has occupied [100, 100]; row 1 (top) has free [0, 0]
        encoded = occupancy_grid_values_to_png_base64(2, 2, [100, 100, 0, 0])
        with Image.open(io.BytesIO(base64.b64decode(encoded))) as img:
            assert img.getpixel((0, 0)) == 254  # top row is free
            assert img.getpixel((0, 1)) == 0    # bottom row is occupied

    def test_config_health_and_cached_status_events_endpoints(self) -> None:
        client, state, _ = _build_client(connected=True)
        cfg = client.get("/api/config").json()
        assert cfg["tables"] == ["table1", "table2", "table3"]
        assert "home" in cfg["locations"] and "kitchen" in cfg["locations"]

        state.update_status({"state": "idle", "has_food": False, "stats": {"total_orders": 1}})
        for i in range(210):
            state.append_event({"event_type": "TEST_EV", "seq": i, "timestamp": float(i)})

        health = client.get("/api/health").json()
        assert health["bridge_connected"] is True
        assert health["ros_connected"] is True
        assert health["orchestrator_connected"] is True
        assert health["buffered_events"] == 200

        status_res = client.get("/api/status").json()
        assert status_res["status"]["state"] == "idle"

        events_res = client.get("/api/events").json()
        assert len(events_res["events"]) == 200
        assert events_res["events"][0]["seq"] == 10
        assert events_res["events"][-1]["seq"] == 209

    def test_valid_commands_return_202_and_publish_to_allowlisted_topics(self) -> None:
        client, _, pub = _build_client(connected=True)

        r_sub = client.post(
            "/api/orders/submit",
            json={"tables": ["table1", "table3"], "order_id": "web_1", "require_confirmation": True},
        )
        assert r_sub.status_code == 202
        assert r_sub.json()["topic"] == "/butler/orders/submit"

        r_conf = client.post("/api/orders/confirm", json={"location": "kitchen", "order_id": "web_1"})
        assert r_conf.status_code == 202

        r_can = client.post("/api/orders/cancel", json={"scope": "TABLE", "table_id": "table3"})
        assert r_can.status_code == 202

        r_rec = client.post("/api/orders/recover", json={"action": "return_kitchen", "reason": "blocked"})
        assert r_rec.status_code == 202

        assert [ch for ch, _ in pub.published] == ["submit", "confirm", "cancel", "recover"]
        assert json.loads(pub.published[0][1])["tables"] == ["table1", "table3"]

    def test_malformed_requests_return_400_without_publishing(self) -> None:
        client, _, pub = _build_client(connected=True)

        bad_calls = [
            ("/api/orders/submit", ""),
            ("/api/orders/submit", "{bad_json"),
            ("/api/orders/submit", {"tables": ["table99"]}),
            ("/api/orders/submit", {"tables": ["table1", "table1"]}),
            ("/api/orders/submit", {"tables": ["table1"], "items_by_table": {"table1": "espresso"}}),
            ("/api/orders/confirm", {"location": "patio"}),
            ("/api/orders/cancel", {"scope": "TABLE", "table_id": "kitchen"}),
            ("/api/orders/recover", {"action": "teleport"}),
        ]
        for url, payload in bad_calls:
            if isinstance(payload, str):
                res = client.post(url, content=payload, headers={"Content-Type": "application/json"})
            else:
                res = client.post(url, json=payload)
            assert res.status_code == 400, f"Expected 400 for {url} {payload}, got {res.status_code}"

        assert pub.published == []

    def test_ros_offline_returns_503_for_all_command_endpoints(self) -> None:
        client, _, _ = _build_client(connected=False)

        assert client.get("/api/health").json()["ros_connected"] is False
        for url, payload in [
            ("/api/orders/submit", {"tables": ["table1"]}),
            ("/api/orders/confirm", {"location": "kitchen"}),
            ("/api/orders/cancel", {"scope": "ORDER"}),
            ("/api/orders/recover", {"action": "food_cleared"}),
        ]:
            res = client.post(url, json=payload)
            assert res.status_code == 503


class TestWebBridgeRealtimeStreaming:
    """Tests WebSocket snapshot delivery, pose throttling, path downsampling, and disconnect safety."""

    def test_pose_throttling_and_path_downsampling(self) -> None:
        _, state, _ = _build_client()
        assert state.update_pose(x=1.0, y=2.0, yaw=0.5, covariance_xy=0.01) is True
        # Immediate second pose within <100ms is throttled
        assert state.update_pose(x=1.1, y=2.0, yaw=0.5, covariance_xy=0.01) is False

        pts = [{"x": float(i), "y": 0.0} for i in range(250)]
        state.update_path(pts)
        snap = state.get_snapshot()
        assert len(snap["path"]) == 120
        assert snap["path"][0] == {"x": 0.0, "y": 0.0}
        assert snap["path"][-1] == {"x": 249.0, "y": 0.0}

    def test_websocket_snapshot_live_broadcast_and_disconnect_safety(self) -> None:
        client, state, _ = _build_client(connected=True)
        state.update_status({"state": "navigating_to_kitchen", "current_target": "kitchen"})
        state.append_event({"event_type": "ORDER_STARTED", "order_id": "ws_1", "timestamp": 1.0})

        with client.websocket_connect("/ws/live") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "snapshot"
            snap = msg["data"]
            assert snap["bridge_connected"] is True
            assert snap["ros_connected"] is True
            assert snap["status"]["state"] == "navigating_to_kitchen"
            assert len(snap["events"]) == 1
            assert snap["map_meta"]["width"] == 220

            # Live broadcast reaches connected client
            state.append_event({"event_type": "NAV_GOAL_SENT", "order_id": "ws_1", "timestamp": 2.0})
            ev_msg = ws.receive_json()
            assert ev_msg["type"] == "event"
            assert ev_msg["data"]["event_type"] == "NAV_GOAL_SENT"

        # Disconnecting WebSocket never breaks subsequent state updates or commands
        state.update_status({"state": "idle", "current_target": None})
        assert client.get("/api/status").json()["status"]["state"] == "idle"
        assert client.post("/api/orders/submit", json={"tables": ["table2"]}).status_code == 202

    def test_root_serves_built_react_dashboard_when_dist_present(self) -> None:
        dist_dir = PACKAGE_ROOT / "dashboard" / "dist"
        assert (dist_dir / "index.html").is_file()
        state = BridgeState(location_manager=LocationManager.default())
        app = create_app(state, _MockPublisher(connected=True), dashboard_dir=dist_dir)
        client = TestClient(app)
        res = client.get("/")
        assert res.status_code == 200
        assert "French Door Robotics" in res.text

    def test_favicon_and_audit_scenario_endpoints(self, tmp_path: Path) -> None:
        store = AuditStore(tmp_path / "bridge_audit.sqlite3")
        lm = LocationManager.default()
        state = BridgeState(location_manager=lm, audit_store=store)
        state.set_ros_connected(True)
        app = create_app(state, _MockPublisher(connected=True), audit_store=store)

        with TestClient(app) as client:
            fav = client.get("/favicon.ico")
            assert fav.status_code == 200
            assert "image/svg+xml" in fav.headers["content-type"]

            state.append_event(
                {
                    "timestamp": 100.0,
                    "event_type": "ORDER_STARTED",
                    "state": "navigating_to_kitchen",
                    "order_id": "bridge_ord_1",
                    "target": None,
                    "goal_generation_id": 1,
                    "details": {"tables": ["table1"]},
                }
            )
            state.append_event(
                {
                    "timestamp": 115.0,
                    "event_type": "ORDER_COMPLETED",
                    "state": "idle",
                    "order_id": "bridge_ord_1",
                    "target": None,
                    "goal_generation_id": 2,
                    "details": {"status": "completed", "delivered_tables": ["table1"]},
                }
            )
            assert store.flush(timeout=3.0) is True

            orders_res = client.get("/api/audit/orders")
            assert orders_res.status_code == 200
            orders = orders_res.json()["orders"]
            assert len(orders) == 1
            assert orders[0]["order_id"] == "bridge_ord_1"
            assert orders[0]["phase_durations_sec"]["total_duration"] == pytest.approx(15.0)

            analytics_res = client.get("/api/audit/analytics")
            assert analytics_res.status_code == 200
            assert analytics_res.json()["order_outcomes"]["completed"] == 1

            diag_res = client.get("/api/audit/diagnostics")
            assert diag_res.status_code == 200
            assert diag_res.json()["persistence"]["total_persisted_events"] == 2

            rec_res = client.post(
                "/api/scenarios/record",
                json={
                    "run_group_id": "grp_api",
                    "runs": [
                        {
                            "scenario": "1",
                            "variant": "1",
                            "passed": True,
                            "started_at": 100.0,
                            "ended_at": 115.0,
                            "duration_sec": 15.0,
                            "details": "ok",
                            "order_ids": ["bridge_ord_1"],
                        }
                    ],
                },
            )
            assert rec_res.status_code == 201
            assert rec_res.json()["recorded"] == 1

            scen_res = client.get("/api/scenarios")
            assert scen_res.status_code == 200
            scenarios = scen_res.json()["scenarios"]
            assert len(scenarios) == 1
            assert len(scenarios[0]["events"]) == 2

            bad_rec = client.post("/api/scenarios/record", json={"runs": []})
            assert bad_rec.status_code == 400
        store.close()
