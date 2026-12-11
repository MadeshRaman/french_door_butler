"""Repeatable ROS 2 scenario runner for french_door_butler (Scenarios 1-7)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

import rclpy
from lifecycle_msgs.srv import GetState
from rclpy.node import Node
from rclpy.utilities import remove_ros_args
from std_msgs.msg import String

SUPPORTED_SCENARIOS: tuple[str, ...] = (
    "1",
    "2",
    "3a",
    "3b",
    "4a",
    "4b",
    "5",
    "6",
    "7",
)


@dataclass
class ScenarioResult:
    """Outcome record for a single scenario execution."""

    scenario: str
    passed: bool
    duration_sec: float
    details: str
    variant: str = ""
    started_at: float = 0.0
    ended_at: float = 0.0
    failure_reason: Optional[str] = None
    order_ids: list[str] = field(default_factory=list)
    events: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.variant:
            self.variant = self.scenario

    def to_record_dict(self) -> dict[str, Any]:
        """Serialize scenario outcome with genuinely observed events for audit/replay."""
        return {
            "scenario": self.scenario.rstrip("ab") if len(self.scenario) > 1 and self.scenario[-1] in ("a", "b") else self.scenario,
            "variant": self.variant,
            "passed": self.passed,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_sec": round(self.duration_sec, 3),
            "details": self.details,
            "failure_reason": self.failure_reason,
            "order_ids": list(self.order_ids),
            "events": list(self.events),
        }


class ScenarioRunnerNode(Node):
    """Drives butler_orchestrator via submit/confirm/cancel topics and verifies outcomes."""

    def __init__(
        self,
        *,
        submit_topic: str = "/butler/orders/submit",
        confirm_topic: str = "/butler/orders/confirm",
        cancel_topic: str = "/butler/orders/cancel",
        status_topic: str = "/butler/status",
        events_topic: str = "/butler/events",
        scenario_timeout_sec: float = 180.0,
    ) -> None:
        super().__init__("butler_scenario_runner")
        self._scenario_timeout_sec = scenario_timeout_sec

        self._submit_pub = self.create_publisher(String, submit_topic, 10)
        self._confirm_pub = self.create_publisher(String, confirm_topic, 10)
        self._cancel_pub = self.create_publisher(String, cancel_topic, 10)

        self.latest_status: Optional[dict[str, Any]] = None
        self.events: list[dict[str, Any]] = []

        self.create_subscription(String, status_topic, self._on_status, 10)
        self.create_subscription(String, events_topic, self._on_event, 50)
        self._bt_state_client = self.create_client(GetState, "/bt_navigator/get_state")

    def _on_status(self, msg: String) -> None:
        try:
            self.latest_status = json.loads(msg.data)
        except json.JSONDecodeError:
            pass

    def _on_event(self, msg: String) -> None:
        try:
            self.events.append(json.loads(msg.data))
        except json.JSONDecodeError:
            pass

    def _publish_json(self, pub: Any, payload: dict[str, Any]) -> None:
        msg = String()
        msg.data = json.dumps(payload)
        pub.publish(msg)

    def _spin_until(
        self,
        predicate: Callable[[], bool],
        timeout_sec: float,
        description: str,
    ) -> None:
        deadline = time.monotonic() + timeout_sec
        while rclpy.ok():
            if predicate():
                return
            if time.monotonic() >= deadline:
                state = (
                    self.latest_status.get("state")
                    if self.latest_status
                    else "unknown"
                )
                recent = [e.get("event_type") for e in self.events[-6:]]
                raise TimeoutError(
                    f"Timed out waiting for {description} "
                    f"(state={state}, recent_events={recent})"
                )
            rclpy.spin_once(self, timeout_sec=0.05)
        raise RuntimeError("ROS 2 shutdown while waiting")

    def wait_for_orchestrator_idle(self, timeout_sec: float = 45.0) -> None:
        """Wait until orchestrator is idle, subscribed, and Nav2 bt_navigator is active."""
        self._spin_until(
            lambda: (
                self.latest_status is not None
                and self.latest_status.get("state") == "idle"
                and self._submit_pub.get_subscription_count() > 0
            ),
            timeout_sec=timeout_sec,
            description="butler_orchestrator idle and subscribed",
        )
        # Ensure bt_navigator has finished lifecycle transition to ACTIVE (state id=3)
        deadline = time.monotonic() + timeout_sec
        while rclpy.ok() and time.monotonic() < deadline:
            if not self._bt_state_client.wait_for_service(timeout_sec=0.2):
                rclpy.spin_once(self, timeout_sec=0.05)
                continue
            future = self._bt_state_client.call_async(GetState.Request())
            req_deadline = time.monotonic() + 2.0
            while rclpy.ok() and not future.done() and time.monotonic() < req_deadline:
                rclpy.spin_once(self, timeout_sec=0.05)
            if future.done() and future.result() is not None:
                if future.result().current_state.id == 3:
                    return
            time.sleep(0.2)
        raise TimeoutError("Timed out waiting for /bt_navigator lifecycle state ACTIVE (3)")

    def _find_event(
        self,
        event_type: str,
        *,
        order_id: str,
        start_idx: int,
        target: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        for ev in self.events[start_idx:]:
            if ev.get("event_type") != event_type:
                continue
            if ev.get("order_id") != order_id:
                continue
            if target is not None and ev.get("target") != target:
                continue
            return ev
        return None

    def _wait_for_event(
        self,
        event_type: str,
        *,
        order_id: str,
        start_idx: int,
        target: Optional[str] = None,
        timeout_sec: Optional[float] = None,
    ) -> dict[str, Any]:
        limit = timeout_sec if timeout_sec is not None else self._scenario_timeout_sec
        matched: list[dict[str, Any]] = []

        def _check() -> bool:
            ev = self._find_event(
                event_type, order_id=order_id, start_idx=start_idx, target=target
            )
            if ev is not None:
                matched.append(ev)
                return True
            return False

        desc = f"event {event_type}" + (f"({target})" if target else "")
        self._spin_until(_check, timeout_sec=limit, description=desc)
        return matched[0]

    def _submit_order(
        self,
        tables: list[str],
        order_id: str,
        *,
        require_confirmation: bool,
    ) -> None:
        self._publish_json(
            self._submit_pub,
            {
                "tables": tables,
                "order_id": order_id,
                "require_confirmation": require_confirmation,
            },
        )

    def _confirm(self, location: str, order_id: str) -> None:
        self._publish_json(
            self._confirm_pub,
            {"location": location, "order_id": order_id},
        )

    def _cancel_order(self, order_id: str, reason: str) -> None:
        self._publish_json(
            self._cancel_pub,
            {"scope": "ORDER", "order_id": order_id, "reason": reason},
        )

    def _cancel_table(self, table_id: str, order_id: str, reason: str) -> None:
        self._publish_json(
            self._cancel_pub,
            {
                "scope": "TABLE",
                "table_id": table_id,
                "order_id": order_id,
                "reason": reason,
            },
        )

    def _wait_order_completed_and_idle(
        self, order_id: str, start_idx: int
    ) -> dict[str, Any]:
        completed_ev = self._wait_for_event(
            "ORDER_COMPLETED", order_id=order_id, start_idx=start_idx
        )
        self._spin_until(
            lambda: (
                self.latest_status is not None
                and self.latest_status.get("state") == "idle"
                and self.latest_status.get("current_order_id") is None
            ),
            timeout_sec=15.0,
            description="orchestrator return to idle",
        )
        return completed_ev

    def run_scenario(self, name: str) -> ScenarioResult:
        """Execute one named scenario and return PASS/FAIL result with observed events."""
        self.get_logger().info(f"=== Running Scenario {name} ===")
        started_wall = time.time()
        start_time = time.monotonic()
        start_idx = len(self.events)
        order_id: Optional[str] = None
        try:
            self.wait_for_orchestrator_idle()
            start_idx = len(self.events)
            order_id = f"scen_{name}_{int(time.time() * 1000)}"

            if name == "1":
                details = self._run_s1(order_id, start_idx)
            elif name == "2":
                details = self._run_s2(order_id, start_idx)
            elif name == "3a":
                details = self._run_s3a(order_id, start_idx)
            elif name == "3b":
                details = self._run_s3b(order_id, start_idx)
            elif name == "4a":
                details = self._run_s4a(order_id, start_idx)
            elif name == "4b":
                details = self._run_s4b(order_id, start_idx)
            elif name == "5":
                details = self._run_s5(order_id, start_idx)
            elif name == "6":
                details = self._run_s6(order_id, start_idx)
            elif name == "7":
                details = self._run_s7(order_id, start_idx)
            else:
                raise ValueError(f"Unknown scenario '{name}'")

            observed_events = self._collect_observed_events(start_idx, order_id)
            return ScenarioResult(
                scenario=name,
                variant=name,
                passed=True,
                duration_sec=time.monotonic() - start_time,
                details=details,
                started_at=started_wall,
                ended_at=time.time(),
                failure_reason=None,
                order_ids=[order_id],
                events=observed_events,
            )
        except Exception as exc:
            self.get_logger().error(f"Scenario {name} FAILED: {exc}")
            observed_events = (
                self._collect_observed_events(start_idx, order_id)
                if order_id is not None
                else []
            )
            return ScenarioResult(
                scenario=name,
                variant=name,
                passed=False,
                duration_sec=time.monotonic() - start_time,
                details=str(exc),
                started_at=started_wall,
                ended_at=time.time(),
                failure_reason=str(exc),
                order_ids=[order_id] if order_id is not None else [],
                events=observed_events,
            )

    def _collect_observed_events(
        self, start_idx: int, order_id: str
    ) -> list[dict[str, Any]]:
        """Return slice of genuinely observed ROS events for the scenario's order_id."""
        return [
            dict(ev)
            for ev in self.events[start_idx:]
            if ev.get("order_id") == order_id
        ]

    def _run_s1(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1"], order_id, require_confirmation=False)
        self._wait_for_event("KITCHEN_PICKUP_CONFIRMED", order_id=order_id, start_idx=start_idx)
        self._wait_for_event("TABLE_DELIVERED", order_id=order_id, start_idx=start_idx, target="table1")
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="home")
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "completed"
        return "home -> kitchen -> table1 -> home (no confirm)"

    def _run_s2(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        self._wait_for_event(
            "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target="table1"
        )
        self._confirm("table1", order_id)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="home")
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "completed"
        return "confirmed kitchen & table1 -> home"

    def _run_s3a(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table2"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._wait_for_event("KITCHEN_TIMEOUT", order_id=order_id, start_idx=start_idx)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="home")
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "cancelled"
        return "kitchen timeout (has_food=false) -> home"

    def _run_s3b(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        self._wait_for_event(
            "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target="table1"
        )
        self._wait_for_event("TABLE_TIMEOUT", order_id=order_id, start_idx=start_idx, target="table1")
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="kitchen")
        self._wait_for_event("KITCHEN_RETURN_UNLOADED", order_id=order_id, start_idx=start_idx)
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "cancelled"
        return "table1 timeout (has_food=true) -> kitchen -> home"

    def _run_s4a(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1"], order_id, require_confirmation=True)
        self._wait_for_event(
            "NAV_GOAL_ACCEPTED", order_id=order_id, start_idx=start_idx, target="kitchen"
        )
        self._cancel_order(order_id, "scenario_4a_cancel_kitchen")
        self._wait_for_event("ORDER_CANCELLED", order_id=order_id, start_idx=start_idx)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="home")
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "cancelled"
        return "canceled en route to kitchen -> home"

    def _run_s4b(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table2"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        self._wait_for_event(
            "NAV_GOAL_ACCEPTED", order_id=order_id, start_idx=start_idx, target="table2"
        )
        self._cancel_order(order_id, "scenario_4b_cancel_table")
        self._wait_for_event("ORDER_CANCELLED", order_id=order_id, start_idx=start_idx)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="kitchen")
        self._wait_for_event("KITCHEN_RETURN_UNLOADED", order_id=order_id, start_idx=start_idx)
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "cancelled"
        return "canceled en route to table2 -> kitchen -> home"

    def _run_s5(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1", "table2", "table3"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        for tbl in ("table1", "table2", "table3"):
            self._wait_for_event(
                "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target=tbl
            )
            self._confirm(tbl, order_id)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="home")
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "completed"
        assert comp["details"]["delivered_tables"] == ["table1", "table2", "table3"]
        return "batch [table1, table2, table3] -> home"

    def _run_s6(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1", "table2", "table3"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        self._wait_for_event(
            "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target="table1"
        )
        self._wait_for_event("TABLE_TIMEOUT", order_id=order_id, start_idx=start_idx, target="table1")
        for tbl in ("table2", "table3"):
            self._wait_for_event(
                "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target=tbl
            )
            self._confirm(tbl, order_id)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="kitchen")
        self._wait_for_event("KITCHEN_RETURN_UNLOADED", order_id=order_id, start_idx=start_idx)
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "partially_completed"
        assert comp["details"]["delivered_tables"] == ["table2", "table3"]
        assert comp["details"]["timed_out_tables"] == ["table1"]
        return "table1 timeout skipped -> table2, table3 -> kitchen -> home"

    def _run_s7(self, order_id: str, start_idx: int) -> str:
        self._submit_order(["table1", "table2", "table3"], order_id, require_confirmation=True)
        self._wait_for_event("WAITING_KITCHEN_CONFIRMATION", order_id=order_id, start_idx=start_idx)
        self._confirm("kitchen", order_id)
        self._wait_for_event(
            "NAV_GOAL_SENT", order_id=order_id, start_idx=start_idx, target="table1"
        )
        self._cancel_table("table2", order_id, "scenario_7_cancel_table2")
        self._wait_for_event("TABLE_CANCELLED", order_id=order_id, start_idx=start_idx, target="table2")
        for tbl in ("table1", "table3"):
            self._wait_for_event(
                "WAITING_TABLE_CONFIRMATION", order_id=order_id, start_idx=start_idx, target=tbl
            )
            self._confirm(tbl, order_id)
        self._wait_for_event("RETURN_ROUTED", order_id=order_id, start_idx=start_idx, target="kitchen")
        self._wait_for_event("KITCHEN_RETURN_UNLOADED", order_id=order_id, start_idx=start_idx)
        comp = self._wait_order_completed_and_idle(order_id, start_idx)
        assert comp["details"]["status"] == "partially_completed"
        assert comp["details"]["delivered_tables"] == ["table1", "table3"]
        assert comp["details"]["cancelled_tables"] == ["table2"]
        return "table2 canceled -> table1, table3 -> kitchen -> home"


def print_summary_table(results: list[ScenarioResult]) -> None:
    """Print a clean summary table of all executed scenarios."""
    print("\n" + "=" * 78)
    print("FRENCH DOOR BUTLER — SCENARIO RUNNER SUMMARY")
    print("=" * 78)
    print(f"{'Scenario':<10} {'Result':<8} {'Duration(s)':<12} Details")
    print("-" * 78)
    for res in results:
        status_str = "PASS" if res.passed else "FAIL"
        print(
            f"{res.scenario:<10} {status_str:<8} {res.duration_sec:<12.2f} {res.details}"
        )
    print("=" * 78)
    passed_count = sum(1 for r in results if r.passed)
    print(f"Total: {passed_count}/{len(results)} passed")


def build_json_report(
    results: list[ScenarioResult], *, run_group_id: Optional[str] = None
) -> dict[str, Any]:
    """Build structured JSON report payload compatible with /api/scenarios/record."""
    passed_count = sum(1 for r in results if r.passed)
    return {
        "run_group_id": run_group_id or f"runner_{int(time.time() * 1000)}",
        "generated_at": time.time(),
        "total": len(results),
        "passed": passed_count,
        "failed": len(results) - passed_count,
        "runs": [r.to_record_dict() for r in results],
    }


def export_results_json(
    results: list[ScenarioResult],
    output_path: str | Path,
    *,
    run_group_id: Optional[str] = None,
) -> dict[str, Any]:
    """Write structured scenario report JSON to disk without altering CLI stdout behavior."""
    report = build_json_report(results, run_group_id=run_group_id)
    dest = Path(output_path).expanduser()
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report


def main(argv: Optional[list[str]] = None) -> int:
    """CLI entry point for scenario_runner."""
    cli_args = remove_ros_args(args=argv if argv is not None else sys.argv)
    parser = argparse.ArgumentParser(
        description="Run repeatable French Door Butler scenarios against butler_orchestrator_node."
    )
    parser.add_argument(
        "--scenario",
        default="all",
        choices=[*SUPPORTED_SCENARIOS, "all"],
        help="Scenario ID to execute (1, 2, 3a, 3b, 4a, 4b, 5, 6, 7, or all)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180.0,
        help="Per-scenario timeout in seconds (default: 180.0)",
    )
    parser.add_argument(
        "--json-out",
        default=None,
        help="Optional output JSON path capturing timestamps, order IDs, and observed events",
    )
    parsed = parser.parse_args(cli_args[1:])

    scenarios_to_run = (
        list(SUPPORTED_SCENARIOS) if parsed.scenario == "all" else [parsed.scenario]
    )

    rclpy.init(args=argv)
    runner = ScenarioRunnerNode(scenario_timeout_sec=parsed.timeout)
    results: list[ScenarioResult] = []
    try:
        for scenario_name in scenarios_to_run:
            results.append(runner.run_scenario(scenario_name))
    except KeyboardInterrupt:
        pass
    finally:
        runner.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()

    if results:
        print_summary_table(results)
        if parsed.json_out:
            export_results_json(results, parsed.json_out)
            print(f"Scenario JSON report written to: {parsed.json_out}")
    return 0 if results and all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
