"""Unit tests for AuditStore async SQLite persistence, analytics, diagnostics, and replay."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3

import pytest

from french_door_butler.audit_store import (
    AuditStore,
    compute_order_lifecycle,
    default_audit_db_path,
)
from french_door_butler.scenario_runner import ScenarioResult, export_results_json


class TestAuditStoreLifecycleAndAnalytics:
    """Tests non-blocking queue writes, duration reconstruction, analytics, and error safety."""

    def test_empty_analytics_reports_na_and_zero_counts(self, tmp_path: Path) -> None:
        db_file = tmp_path / "audit_empty.sqlite3"
        store = AuditStore(db_file)
        try:
            analytics = store.get_analytics()
            assert analytics["order_outcomes"]["total"] == 0
            assert analytics["durations"]["total_order"]["count"] == 0
            assert analytics["durations"]["total_order"]["avg_sec"] is None
            assert analytics["durations"]["total_order"]["avg_display"] == "N/A"
            assert analytics["durations"]["total_order"]["max_display"] == "N/A"
            assert analytics["retries"]["total"] == 0

            diag = store.get_diagnostics()
            assert diag["persistence"]["db_ready"] is True
            assert diag["persistence"]["writer_alive"] is True
            assert diag["persistence"]["total_persisted_events"] == 0
        finally:
            store.close()

    def test_async_event_and_status_persistence_computes_exact_phase_durations(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "audit_flow.sqlite3"
        store = AuditStore(db_file)
        try:
            events = [
                {
                    "timestamp": 1000.0,
                    "event_type": "ORDER_SUBMITTED",
                    "state": "navigating_to_kitchen",
                    "order_id": "ord_100",
                    "target": None,
                    "goal_generation_id": 1,
                    "details": {"tables": ["table1", "table2"], "queued": False},
                },
                {
                    "timestamp": 1000.0,
                    "event_type": "ORDER_STARTED",
                    "state": "navigating_to_kitchen",
                    "order_id": "ord_100",
                    "target": None,
                    "goal_generation_id": 1,
                    "details": {"tables": ["table1", "table2"]},
                },
                {
                    "timestamp": 1001.0,
                    "event_type": "NAV_GOAL_SENT",
                    "state": "navigating_to_kitchen",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 1,
                    "details": {},
                },
                {
                    "timestamp": 1009.5,
                    "event_type": "NAV_GOAL_SUCCEEDED",
                    "state": "waiting_kitchen_confirmation",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 1,
                    "details": {},
                },
                {
                    "timestamp": 1009.5,
                    "event_type": "WAITING_KITCHEN_CONFIRMATION",
                    "state": "waiting_kitchen_confirmation",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 1,
                    "details": {"timeout_sec": 15.0},
                },
                {
                    "timestamp": 1013.0,
                    "event_type": "KITCHEN_PICKUP_CONFIRMED",
                    "state": "navigating_to_table",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 2,
                    "details": {"has_food": True},
                },
                {
                    "timestamp": 1013.0,
                    "event_type": "NAV_GOAL_SENT",
                    "state": "navigating_to_table",
                    "order_id": "ord_100",
                    "target": "table1",
                    "goal_generation_id": 2,
                    "details": {},
                },
                {
                    "timestamp": 1017.0,
                    "event_type": "NAV_GOAL_RETRYING",
                    "state": "navigating_to_table",
                    "order_id": "ord_100",
                    "target": "table1",
                    "goal_generation_id": 3,
                    "details": {"attempt": 1},
                },
                {
                    "timestamp": 1025.0,
                    "event_type": "NAV_GOAL_SUCCEEDED",
                    "state": "waiting_table_confirmation",
                    "order_id": "ord_100",
                    "target": "table1",
                    "goal_generation_id": 3,
                    "details": {},
                },
                {
                    "timestamp": 1025.0,
                    "event_type": "WAITING_TABLE_CONFIRMATION",
                    "state": "waiting_table_confirmation",
                    "order_id": "ord_100",
                    "target": "table1",
                    "goal_generation_id": 3,
                    "details": {},
                },
                {
                    "timestamp": 1027.5,
                    "event_type": "TABLE_DELIVERED",
                    "state": "returning_to_kitchen",
                    "order_id": "ord_100",
                    "target": "table1",
                    "goal_generation_id": 4,
                    "details": {"has_food": True},
                },
                {
                    "timestamp": 1027.5,
                    "event_type": "NAV_GOAL_SENT",
                    "state": "returning_to_kitchen",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 4,
                    "details": {},
                },
                {
                    "timestamp": 1037.5,
                    "event_type": "NAV_GOAL_SUCCEEDED",
                    "state": "returning_home",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 5,
                    "details": {},
                },
                {
                    "timestamp": 1037.5,
                    "event_type": "KITCHEN_RETURN_UNLOADED",
                    "state": "returning_home",
                    "order_id": "ord_100",
                    "target": "kitchen",
                    "goal_generation_id": 5,
                    "details": {"has_food": False},
                },
                {
                    "timestamp": 1037.5,
                    "event_type": "NAV_GOAL_SENT",
                    "state": "returning_home",
                    "order_id": "ord_100",
                    "target": "home",
                    "goal_generation_id": 5,
                    "details": {},
                },
                {
                    "timestamp": 1044.5,
                    "event_type": "NAV_GOAL_SUCCEEDED",
                    "state": "idle",
                    "order_id": "ord_100",
                    "target": "home",
                    "goal_generation_id": 5,
                    "details": {},
                },
                {
                    "timestamp": 1044.5,
                    "event_type": "ORDER_COMPLETED",
                    "state": "idle",
                    "order_id": "ord_100",
                    "target": None,
                    "goal_generation_id": 5,
                    "details": {
                        "status": "partially_completed",
                        "delivered_tables": ["table1"],
                        "cancelled_tables": ["table2"],
                        "timed_out_tables": [],
                        "skipped_tables": [],
                    },
                },
            ]
            for ev in events:
                assert store.enqueue_event(ev) is True

            assert (
                store.enqueue_status(
                    {
                        "timestamp": 1045.0,
                        "state": "idle",
                        "current_order_id": None,
                        "last_completed_order": {
                            "order_id": "ord_100",
                            "status": "partially_completed",
                            "delivered_tables": ["table1"],
                            "cancelled_tables": ["table2"],
                            "timed_out_tables": [],
                            "skipped_tables": [],
                            "return_destination": "home",
                            "food_recovery_disposition": "returned_to_kitchen",
                        },
                        "stats": {"total_orders": 1, "partially_completed_orders": 1},
                    }
                )
                is True
            )
            assert store.flush(timeout=3.0) is True

            audits = store.get_order_audits(limit=10)
            assert len(audits) == 1
            ord_audit = audits[0]
            assert ord_audit["order_id"] == "ord_100"
            assert ord_audit["status"] == "partially_completed"
            assert ord_audit["food_recovery_disposition"] == "returned_to_kitchen"
            assert ord_audit["retries_by_target"] == {"table1": 1}

            pd = ord_audit["phase_durations_sec"]
            assert pd["kitchen_nav"] == pytest.approx(8.5)
            assert pd["kitchen_wait"] == pytest.approx(3.5)
            assert pd["table_phases"]["table1"]["nav_sec"] == pytest.approx(12.0)
            assert pd["table_phases"]["table1"]["wait_sec"] == pytest.approx(2.5)
            assert pd["return_to_kitchen_nav"] == pytest.approx(10.0)
            assert pd["return_home_nav"] == pytest.approx(7.0)
            assert pd["return_nav"] == pytest.approx(17.0)
            assert pd["total_duration"] == pytest.approx(44.5)

            analytics = store.get_analytics()
            assert analytics["order_outcomes"]["partially_completed"] == 1
            assert analytics["table_outcomes"]["delivered"] == 1
            assert analytics["table_outcomes"]["cancelled"] == 1
            assert analytics["food_recovery"]["kitchen_returns"] == 1
            assert analytics["food_recovery"]["manually_cleared_orders"] == 0
            assert analytics["retries"] == {"total": 1, "by_target": {"table1": 1}}
            assert analytics["durations"]["total_order"]["avg_sec"] == pytest.approx(44.5)
            assert analytics["durations"]["total_order"]["avg_display"] == "44.50s"

            diag = store.get_diagnostics()
            assert diag["persistence"]["total_persisted_events"] == len(events)
            assert diag["persistence"]["total_persisted_orders"] == 1
            assert len(diag["recent_alerts"]) == 1
            assert diag["recent_alerts"][0]["event_type"] == "NAV_GOAL_RETRYING"
        finally:
            store.close()

    def test_scenario_recording_associates_observed_events_without_fabrication(
        self, tmp_path: Path
    ) -> None:
        db_file = tmp_path / "audit_scen.sqlite3"
        store = AuditStore(db_file)
        try:
            # Scenario with no inline events but real persisted SQLite events -> associates only real DB events
            store.enqueue_event(
                {
                    "timestamp": 200.0,
                    "event_type": "ORDER_STARTED",
                    "state": "navigating_to_kitchen",
                    "order_id": "scen_1_200",
                    "target": None,
                    "goal_generation_id": 1,
                    "details": {"tables": ["table1"]},
                }
            )
            store.flush(timeout=3.0)

            saved = store.record_scenario_runs(
                [
                    {
                        "scenario": "1",
                        "variant": "1",
                        "passed": True,
                        "started_at": 199.0,
                        "ended_at": 230.0,
                        "duration_sec": 31.0,
                        "details": "home -> kitchen -> table1 -> home",
                        "order_ids": ["scen_1_200"],
                    },
                    {
                        "scenario": "6",
                        "variant": "6",
                        "passed": False,
                        "started_at": 240.0,
                        "ended_at": 265.0,
                        "duration_sec": 25.0,
                        "details": "timeout waiting for TABLE_TIMEOUT",
                        "failure_reason": "TimeoutError: TABLE_TIMEOUT",
                        "order_ids": ["scen_6_missing"],
                    },
                ],
                run_group_id="grp_1",
            )
            assert len(saved) == 2

            listed = store.get_scenarios(limit=10)
            assert len(listed) == 2
            by_var = {item["variant"]: item for item in listed}
            assert len(by_var["1"]["events"]) == 1
            assert by_var["1"]["events"][0]["event_type"] == "ORDER_STARTED"
            # Missing events for scen_6_missing are NOT fabricated -> empty list
            assert by_var["6"]["passed"] is False
            assert by_var["6"]["failure_reason"] == "TimeoutError: TABLE_TIMEOUT"
            assert by_var["6"]["events"] == []
        finally:
            store.close()

    def test_scenario_runner_json_export_schema_and_db_error_resilience(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        results = [
            ScenarioResult(
                scenario="3a",
                variant="3a",
                passed=True,
                duration_sec=28.4,
                details="kitchen timeout -> home",
                started_at=100.0,
                ended_at=128.4,
                order_ids=["scen_3a_1"],
                events=[
                    {
                        "timestamp": 115.0,
                        "event_type": "KITCHEN_TIMEOUT",
                        "state": "returning_home",
                        "order_id": "scen_3a_1",
                        "target": "kitchen",
                        "goal_generation_id": 2,
                        "details": {"has_food": False},
                    }
                ],
            )
        ]
        out_path = tmp_path / "runner_report.json"
        report = export_results_json(results, out_path, run_group_id="test_grp")
        assert out_path.is_file()
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        assert loaded["total"] == 1
        assert loaded["passed"] == 1
        assert loaded["runs"][0]["scenario"] == "3"
        assert loaded["runs"][0]["variant"] == "3a"
        assert loaded["runs"][0]["events"][0]["event_type"] == "KITCHEN_TIMEOUT"
        assert report["run_group_id"] == "test_grp"

        # Default audit path honors FDR_AUDIT_DB_PATH outside repo
        custom_db = tmp_path / "custom" / "audit.sqlite3"
        monkeypatch.setenv("FDR_AUDIT_DB_PATH", str(custom_db))
        assert default_audit_db_path() == custom_db

        # Simulated SQLite write error is captured gracefully without crashing thread
        store = AuditStore(tmp_path / "err.sqlite3")
        try:
            def _raise_write(_cur, _ev):  # type: ignore[no-untyped-def]
                raise sqlite3.OperationalError("simulated disk full")

            monkeypatch.setattr(store, "_write_event", _raise_write)
            assert store.enqueue_event({"timestamp": 1.0, "event_type": "TEST"}) is True
            assert store.flush(timeout=3.0) is True
            diag = store.get_diagnostics()
            assert diag["persistence"]["writer_alive"] is True
            assert "simulated disk full" in str(diag["persistence"]["last_db_error"])
        finally:
            store.close()

    def test_compute_order_lifecycle_without_completed_event_leaves_duration_none(self) -> None:
        lifecycle = compute_order_lifecycle(
            "partial_1",
            [
                {
                    "timestamp": 10.0,
                    "event_type": "ORDER_STARTED",
                    "state": "navigating_to_kitchen",
                    "order_id": "partial_1",
                    "target": None,
                    "details": {},
                }
            ],
        )
        assert lifecycle["phase_durations_sec"]["total_duration"] is None
        assert lifecycle["phase_durations_sec"]["kitchen_nav"] is None
